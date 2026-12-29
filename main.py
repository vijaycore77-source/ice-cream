#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Naturals Santa Catch Telegram Bot
- Force join: @viediet
- Add multiple accounts (OTP login)
- Auto play 10 games every hour
- Railway/Termux ready
"""

import asyncio
import base64
import json
import logging
import os
import random
import time
import uuid
import warnings
from datetime import datetime, timedelta
from pathlib import Path

import requests
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# ---------------- Config ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHANNEL = os.environ.get("CHANNEL", "@viediet").strip() or "@viediet"
CHANNEL_LINK = os.environ.get("CHANNEL_LINK", "https://t.me/viediet").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0") or "0")
DATA_FILE = Path(os.environ.get("DATA_FILE", str(Path(__file__).resolve().parent / "data.json")))
GAMES_PER_HOUR = int(os.environ.get("GAMES_PER_HOUR", "10") or "10")
TARGET_SCORE = float(os.environ.get("TARGET_SCORE", "1000") or "1000")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "Viedietbypass_bot").strip().lstrip("@")
WEBSITE_URL = os.environ.get("WEBSITE_URL", "https://rewards.naturalicecreams.in").strip()
POINT_VALUE_RS = float(os.environ.get("POINT_VALUE_RS", "0.01") or "0.01")  # 100 points = Rs 1

BASE = "https://api.famepilot.com/loyalty/public/"
DOMAIN = "rewards.naturalicecreams.in"
TIMEOUT = 20

DEFAULT_CFG = {
    "points": {"scoop": 1, "gold": 2, "coal": -1.5, "serve": 10},
    "combo_step": 4,
    "max_multiplier": 5,
    "max_stack": 4,
    "coal_floors_at_zero": True,
    "spawn": {"coal_chance": 0.15, "coal_from_s": 3, "gold_chance": 0.1, "gold_from_s": 5},
}

WAIT_PHONE, WAIT_OTP = range(2)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("natural-bot")


# ---------------- Storage ----------------
def _empty_db():
    return {"users": {}}


def load_db():
    try:
        if DATA_FILE.exists():
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("DB load failed: %s", e)
    return _empty_db()


def save_db(db):
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(DATA_FILE)


def get_user(db, tg_id):
    users = db.setdefault("users", {})
    u = users.setdefault(str(tg_id), {"accounts": {}})
    u.setdefault("accounts", {})
    u.setdefault("referrals", [])      # list of referred tg_ids (as strings)
    u.setdefault("referred_by", None)
    return u


def referral_count(user):
    refs = user.get("referrals") or []
    # unique only
    return len(set(str(x) for x in refs))


def allowed_slots(user, tg_id):
    if is_admin(tg_id):
        return 9999
    # 1 free slot. 5 referrals unlock unlimited accounts.
    if referral_count(user) >= 5:
        return 9999
    return 1


def used_slots(user):
    return len((user.get("accounts") or {}))


# ---------------- UI ----------------
def btn(text, callback_data=None, url=None, style=None, icon=None):
    kwargs = {}
    if style:
        kwargs["style"] = style
    if icon:
        kwargs["icon_custom_emoji_id"] = icon
    return InlineKeyboardButton(text, callback_data=callback_data, url=url, api_kwargs=kwargs if kwargs else None)


def main_menu(is_admin=False):
    rows = [
        [btn("🎮 Add Account", "add", style="primary", icon="5359664288241829619"),
         btn("👤 My Accounts", "accounts", style="primary", icon="5373141891321699086")],
        [btn("▶️ Play Now", "playnow", style="success", icon="5891063600885273198"),
         btn("⏹️ Stop Run", "stoprun", style="danger", icon="5382224089295365367")],
        [btn("🎁 Referral", "referral", style="success", icon="5471984997361523302"),
         btn("🌐 Website", "website", style="primary", icon="5359664288241829619")],
        [btn("📊 Auto Status", "status", style="success", icon="5471984997361523302"),
         btn("🗑️ Remove Account", "remove_menu", style="danger", icon="5382224089295365367")],
        [btn("🔄 Refresh", "home", style="primary", icon="5359664288241829619")],
    ]
    if is_admin:
        rows.insert(4, [btn("🛠️ Admin Panel", "admin", style="primary", icon="5359664288241829619")])
    return InlineKeyboardMarkup(rows)


def back_menu():
    return InlineKeyboardMarkup([[btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")]])


def join_menu():
    return InlineKeyboardMarkup([
        [btn("📢 Join Channel", url=CHANNEL_LINK, style="primary", icon="5359664288241829619")],
        [btn("✅ I Joined", "home", style="success", icon="5891063600885273198")],
    ])


def mask_phone(phone):
    p = clean_phone(phone)
    if len(p) >= 10:
        return p[:2] + "******" + p[-2:]
    if len(p) >= 4:
        return p[:2] + "*" * (len(p) - 4) + p[-2:]
    return "****"


# ---------------- Force Join ----------------
async def is_joined(app: Application, user_id: int) -> bool:
    # If no channel configured, allow.
    if not CHANNEL:
        return True
    try:
        member = await app.bot.get_chat_member(chat_id=CHANNEL, user_id=user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.OWNER,
            ChatMemberStatus.ADMINISTRATOR,
        )
    except TelegramError as e:
        # Bot must be admin in channel for reliable check.
        log.warning("Join check failed (%s). Allowing user to avoid lockout.", e)
        return True
    except Exception as e:
        log.warning("Join check error: %s", e)
        return True


async def ensure_joined(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user:
        return False
    ok = await is_joined(context.application, user.id)
    if ok:
        return True
    msg = (
        "🚫 Join the channel to use this bot.\n\n"
        f"Channel: {CHANNEL_LINK}\n"
        "After joining, tap the button below."
    )
    if update.callback_query:
        await update.callback_query.answer("Channel join required", show_alert=True)
        try:
            await update.callback_query.edit_message_text(msg, reply_markup=join_menu())
        except Exception:
            await update.callback_query.message.reply_text(msg, reply_markup=join_menu())
    else:
        await update.message.reply_text(msg, reply_markup=join_menu())
    return False


# ---------------- Naturals API ----------------
class ApiError(Exception):
    def __init__(self, code, message, status=0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def clean_phone(raw):
    d = "".join(c for c in str(raw) if c.isdigit())
    if d.startswith("91") and len(d) == 12:
        d = d[2:]
    return d


def make_session(account):
    s = requests.Session()
    s.headers.update({
        "Content-Type": "application/json",
        "X-Loyalty-Domain": DOMAIN,
        "Accept": "application/json",
        "Origin": "https://" + DOMAIN,
        "Referer": "https://" + DOMAIN + "/",
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
        "X-Device-Id": account["device_id"],
    })
    if account.get("token"):
        s.headers["Authorization"] = "Bearer " + account["token"]
    return s


def api(s, path, method="GET", body=None, retries=3):
    url = BASE + path.lstrip("/")
    last = None
    for attempt in range(retries):
        try:
            r = s.request(method, url, json=body if body is not None else None, timeout=TIMEOUT)
        except requests.RequestException as e:
            last = ApiError("network", str(e), 0)
            time.sleep(1.2 * (attempt + 1))
            continue
        if r.status_code == 429:
            raise ApiError("rate_limited", "429", 429)
        try:
            data = r.json()
        except Exception:
            if r.status_code >= 500 and attempt < retries - 1:
                time.sleep(1.2 * (attempt + 1))
                last = ApiError("server", "HTTP %d" % r.status_code, r.status_code)
                continue
            raise ApiError("bad_response", "HTTP %d" % r.status_code, r.status_code)
        if not isinstance(data, dict) or not data.get("success"):
            code = (data or {}).get("code") or "error"
            msg = (data or {}).get("message") or "unknown error"
            raise ApiError(code, msg, r.status_code)
        return data.get("data")
    raise last or ApiError("unknown", "request failed")


def fetch_home(s):
    try:
        r = s.get(BASE + "home/", timeout=TIMEOUT)
        try:
            data = r.json()
        except Exception:
            data = json.loads(base64.b64decode(r.text.strip()).decode("utf-8"))
        if isinstance(data, dict) and data.get("success"):
            return data.get("data")
    except Exception:
        return None
    return None


def _merge_cfg(remote):
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    if isinstance(remote, dict):
        for k, v in remote.items():
            if k in ("points", "spawn") and isinstance(v, dict):
                cfg[k].update(v)
            elif v is not None:
                cfg[k] = v
    return cfg


def simulate_round(cfg, seconds=30, catch_prob=0.92, seed=None, coal_prob=None):
    rnd = random.Random(seed)
    pts = cfg["points"]
    step = max(1, int(cfg.get("combo_step", 4)))
    max_mult = int(cfg.get("max_multiplier", 5))
    max_stack = int(cfg.get("max_stack", 4))
    sp = cfg.get("spawn", {})
    coal_chance = float(sp.get("coal_chance", 0.15))
    coal_from = float(sp.get("coal_from_s", 3))
    gold_chance = float(sp.get("gold_chance", 0.1))
    gold_from = float(sp.get("gold_from_s", 5))

    def r2(x):
        return round(x * 100) / 100

    t = 0.0
    spawn_t = 0.6
    combo = score = top = 0.0
    scoops = golds = coals = serves = misses = 0
    stack = 0
    while True:
        t += spawn_t
        if t >= seconds:
            break
        e = t / seconds
        spawn_t = (0.85 + (0.36 - 0.85) * e) * (0.8 + rnd.random() * 0.4)
        n = 2 if (t > 10 and rnd.random() < 0.18) else 1
        for _ in range(n):
            r = rnd.random()
            if t > coal_from and r < coal_chance:
                typ = "coal"
            elif t > gold_from and r > 1 - gold_chance:
                typ = "gold"
            else:
                typ = "scoop"
            if typ == "coal":
                if rnd.random() < (catch_prob if coal_prob is None else coal_prob):
                    score = r2(score + pts["coal"])
                    if cfg.get("coal_floors_at_zero", True) and score < 0:
                        score = 0
                    combo = 0
                    coals += 1
                    if stack > 0:
                        stack -= 1
                continue
            if rnd.random() >= catch_prob:
                misses += 1
                combo = 0
                continue
            combo += 1
            mult = min(1 + combo // step, max_mult)
            score = r2(score + pts[typ] * mult)
            top = max(top, combo)
            if typ == "scoop":
                scoops += 1
            else:
                golds += 1
            stack += 1
            if stack >= max_stack:
                serves += 1
                score = r2(score + pts["serve"])
                stack = 0
    return {"score": score, "scoops": int(scoops), "golds": int(golds),
            "coal_hits": int(coals), "serves": int(serves),
            "top_streak": int(top), "misses": int(misses)}


def pick_round(cfg, seconds, target, tries=900):
    best = None
    best_diff = None
    for _ in range(tries):
        p = random.choice([0.88, 0.92, 0.95, 0.98, 1.0])
        coal_p = random.choice([None, None, 0.0, 0.2])
        sim = simulate_round(cfg, seconds=seconds, catch_prob=p,
                             seed=random.randrange(1 << 30), coal_prob=coal_p)
        if sim["score"] < 100:
            continue
        diff = abs(sim["score"] - target)
        if best is None or diff < best_diff:
            best, best_diff = sim, diff
        if sim["score"] >= target and diff <= max(2.0, target * 0.03):
            break
    if best is None:
        best = max((simulate_round(cfg, seconds=seconds, catch_prob=1.0, coal_prob=0.0,
                                   seed=random.randrange(1 << 30)) for _ in range(120)),
                   key=lambda x: x["score"])
    return best


def session_start_ts(token):
    try:
        first = token.split(":")[0]
        pad = "=" * (-len(first) % 4)
        obj = json.loads(base64.urlsafe_b64decode(first + pad).decode("utf-8"))
        return float(obj.get("t")), int(obj.get("s") or 30)
    except Exception:
        return None, None


# ---------------- Game runner ----------------
def play_games_for_account(account, games=GAMES_PER_HOUR, progress_cb=None, stop_check=None):
    """Sync function: plays `games` rounds for one account. Returns summary dict."""
    s = make_session(account)
    wins = 0
    fails = 0
    total_points = 0.0
    extra_wait = 0.0
    last_error = ""

    for i in range(1, games + 1):
        if stop_check and stop_check():
            return {"ok": True, "wins": wins, "fails": fails, "points": total_points,
                    "error": "stopped", "message": "User ne stop kiya."}

        try:
            d = api(s, "games/santa-catch/start/", "POST", {})
        except ApiError as e:
            fails += 1
            last_error = f"{e.code}: {e.message}"
            if e.status in (401, 403) or e.code == "token_invalid":
                return {"ok": False, "wins": wins, "fails": fails, "points": total_points,
                        "error": "login_expired", "message": "Login expired. Remove and add this account again."}
            if e.status == 429 or e.code == "rate_limited":
                last_error = "rate_limited"
                if progress_cb:
                    progress_cb(i, games, "rate limit, 60s wait...")
                # sleep in chunks so stop works
                for _ in range(60):
                    if stop_check and stop_check():
                        return {"ok": True, "wins": wins, "fails": fails, "points": total_points,
                                "error": "stopped", "message": "User ne stop kiya."}
                    time.sleep(1)
                continue
            time.sleep(3)
            continue

        session_tok = d.get("session")
        seconds = int(d.get("seconds") or 30)
        cfg = _merge_cfg(d.get("config"))
        if not session_tok:
            fails += 1
            last_error = "session missing"
            continue

        st_ts, st_sec = session_start_ts(session_tok)
        real_sec = int(st_sec or seconds or 30)
        wait = max(real_sec + 1.5 + extra_wait, 0.0)
        if st_ts:
            wait = max(wait, (st_ts + real_sec + 1.8 + extra_wait) - time.time(), 0.0)

        sim = pick_round(cfg, real_sec, TARGET_SCORE)
        if progress_cb:
            progress_cb(i, games, f"playing ({real_sec}s)...")

        # sleep in chunks so stop works
        end_at = time.time() + wait
        while time.time() < end_at:
            if stop_check and stop_check():
                return {"ok": True, "wins": wins, "fails": fails, "points": total_points,
                        "error": "stopped", "message": "User ne stop kiya."}
            time.sleep(min(1.0, end_at - time.time()))

        if stop_check and stop_check():
            return {"ok": True, "wins": wins, "fails": fails, "points": total_points,
                    "error": "stopped", "message": "User ne stop kiya."}

        payload = dict(sim)
        payload["session"] = session_tok
        payload["device_id"] = account["device_id"]

        try:
            res = api(s, "games/santa-catch/play/", "POST", payload)
            wins += 1
            pts = 0
            if isinstance(res, dict):
                pts = float(res.get("points") or 0)
            got = pts if pts else 100.0
            total_points += got
            if progress_cb:
                progress_cb(i, games, f"done +{int(got)} pts")
        except ApiError as e:
            last_error = f"{e.code}: {e.message}"
            if e.code in ("already_played", "rate_limited") or e.status == 429:
                if progress_cb:
                    progress_cb(i, games, f"limit: {e.message}")
                break
            if e.code == "session_invalid":
                fails += 1
                if progress_cb:
                    progress_cb(i, games, "session invalid, skip")
                continue
            if e.code == "too_fast":
                extra_wait += 5.0
                fails += 1
                if progress_cb:
                    progress_cb(i, games, f"too_fast, wait +{extra_wait:g}s")
                continue
            if e.status in (401, 403) or e.code == "token_invalid":
                return {"ok": False, "wins": wins, "fails": fails, "points": total_points,
                        "error": "login_expired", "message": "Login expired. Remove and add this account again."}
            fails += 1
            if progress_cb:
                progress_cb(i, games, f"error: {e.code}")
            time.sleep(2)

    return {"ok": True, "wins": wins, "fails": fails, "points": total_points, "error": last_error}


async def run_account_games(app: Application, tg_id: int, phone: str, games=GAMES_PER_HOUR, manual=False):
    db = load_db()
    user = get_user(db, tg_id)
    acc = user["accounts"].get(phone)
    if not acc:
        return

    if is_running(app, tg_id, phone):
        try:
            await app.bot.send_message(tg_id, f"⏸️ {mask_phone(phone)} is already running.")
        except Exception:
            pass
        return

    set_running(app, tg_id, phone, True)
    status_msg = None
    mode = "Manual" if manual else "Auto"
    try:
        status_msg = await app.bot.send_message(
            tg_id,
            f"{mode} run started for {mask_phone(phone)}\nProgress: 0/{games}",
            reply_markup=InlineKeyboardMarkup([[btn("🛑 Stop This", f"stop:{phone}", style="danger", icon="5382224089295365367")]]),
        )
    except Exception:
        pass

    last_text = [""]
    loop = asyncio.get_running_loop()
    progress_state = {"i": 0, "total": games, "note": "starting..."}

    def cb(i, total, note):
        progress_state["i"] = i
        progress_state["total"] = total
        progress_state["note"] = note

    reporter_task_done = {"done": False}

    async def reporter():
        while not reporter_task_done["done"]:
            await asyncio.sleep(4)
            if not status_msg:
                continue
            text = (
                f"{mode} run: {mask_phone(phone)}\n"
                f"Progress: {progress_state['i']}/{progress_state['total']}\n"
                f"Status: {progress_state['note']}"
            )
            if text == last_text[0]:
                continue
            last_text[0] = text
            try:
                await status_msg.edit_text(
                    text,
                    reply_markup=InlineKeyboardMarkup([[btn("🛑 Stop This", f"stop:{phone}", style="danger", icon="5382224089295365367")]]),
                )
            except Exception:
                pass

    rep = asyncio.create_task(reporter())
    try:
        result = await loop.run_in_executor(
            None,
            lambda: play_games_for_account(
                acc, games, cb, stop_check=lambda: should_stop(app, tg_id, phone)
            ),
        )
    finally:
        reporter_task_done["done"] = True
        try:
            await rep
        except Exception:
            pass
        set_running(app, tg_id, phone, False)

    # Save stats
    db = load_db()
    user = get_user(db, tg_id)
    if phone in user.get("accounts", {}):
        a = user["accounts"][phone]
        a["last_run"] = datetime.now().isoformat(timespec="seconds")
        a["last_result"] = result
        a["total_points"] = float(a.get("total_points", 0)) + float(result.get("points", 0))
        a["total_wins"] = int(a.get("total_wins", 0)) + int(result.get("wins", 0))
        a["total_runs"] = int(a.get("total_runs", 0)) + 1
        a["last_status"] = "stopped" if result.get("error") == "stopped" else ("ok" if result.get("ok") else result.get("error", "error"))
        save_db(db)

    summary = (
        f"Completed: {mask_phone(phone)}\n"
        f"Games OK: {result.get('wins', 0)}/{games}\n"
        f"Failed/Skipped: {result.get('fails', 0)}\n"
        f"Points this run: {int(result.get('points', 0))}\n"
    )
    if result.get("error") == "login_expired":
        summary += "\n🔑 Login expired. Remove this account and add it again."
    elif result.get("error") == "stopped":
        summary += "\n⏹️ Run stopped by user."
    elif result.get("error"):
        summary += f"\nNote: {result.get('error')}"

    try:
        if status_msg:
            await status_msg.edit_text(summary, reply_markup=back_menu())
        else:
            await app.bot.send_message(tg_id, summary, reply_markup=back_menu())
    except Exception:
        try:
            await app.bot.send_message(tg_id, summary, reply_markup=back_menu())
        except Exception:
            pass


# ---------------- Running control ----------------
def _running_map(app: Application):
    return app.bot_data.setdefault("running", {})


def get_running_count(app: Application, tg_id: int) -> int:
    m = _running_map(app)
    return sum(1 for (uid, _), v in m.items() if uid == tg_id and v.get("active"))


def is_running(app: Application, tg_id: int, phone: str) -> bool:
    return bool(_running_map(app).get((tg_id, phone), {}).get("active"))


def set_running(app: Application, tg_id: int, phone: str, active: bool):
    m = _running_map(app)
    key = (tg_id, phone)
    if active:
        m[key] = {"active": True, "stop": False, "started": datetime.now().isoformat(timespec="seconds")}
    else:
        if key in m:
            m[key]["active"] = False
            m[key]["stop"] = False


def request_stop(app: Application, tg_id: int, phone: str = None):
    m = _running_map(app)
    stopped = []
    for (uid, ph), v in m.items():
        if uid != tg_id:
            continue
        if phone and ph != phone:
            continue
        if v.get("active"):
            v["stop"] = True
            stopped.append(ph)
    return stopped


def should_stop(app: Application, tg_id: int, phone: str) -> bool:
    return bool(_running_map(app).get((tg_id, phone), {}).get("stop"))


# ---------------- Auto scheduler ----------------
async def hourly_job(app: Application):
    log.info("Hourly job triggered")
    now = datetime.now().strftime("%d-%m-%Y %I:%M %p")
    db = load_db()
    total_accounts = 0
    ran_users = 0

    # notify admin
    if ADMIN_ID:
        try:
            await app.bot.send_message(ADMIN_ID, f"Hourly auto run started at {now}.")
        except Exception as e:
            log.warning("Admin notify failed: %s", e)

    for tg_id, user in (db.get("users") or {}).items():
        accounts = (user or {}).get("accounts") or {}
        enabled = [p for p, a in accounts.items() if a.get("enabled", True) and a.get("token")]
        if not enabled:
            continue
        ran_users += 1
        total_accounts += len(enabled)
        try:
            await app.bot.send_message(int(tg_id), f"Hourly auto run started at {now} ({len(enabled)} account(s)).")
        except Exception as e:
            log.warning("User notify failed %s: %s", tg_id, e)
        for phone in enabled:
            try:
                await run_account_games(app, int(tg_id), phone, GAMES_PER_HOUR, manual=False)
            except Exception as e:
                log.exception("Auto run failed for %s %s: %s", tg_id, phone, e)
            await asyncio.sleep(2)

    if ADMIN_ID:
        try:
            await app.bot.send_message(ADMIN_ID, f"Hourly auto run finished. Users: {ran_users}, Accounts: {total_accounts}.")
        except Exception:
            pass


# ---------------- Handlers ----------------
def is_admin(user_id):
    return bool(ADMIN_ID) and int(user_id) == int(ADMIN_ID)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Referral capture
    tg_id = update.effective_user.id
    args = context.args or []
    if args:
        arg = str(args[0]).strip()
        if arg.startswith("ref_"):
            ref_id = arg.replace("ref_", "", 1).strip()
            if ref_id.isdigit() and str(ref_id) != str(tg_id):
                db = load_db()
                new_user = get_user(db, tg_id)
                # only count on first-ever start (no referred_by and no accounts yet)
                if not new_user.get("referred_by") and not new_user.get("ref_counted"):
                    ref_user = get_user(db, ref_id)
                    refs = set(str(x) for x in (ref_user.get("referrals") or []))
                    refs.add(str(tg_id))
                    ref_user["referrals"] = sorted(refs)
                    new_user["referred_by"] = str(ref_id)
                    new_user["ref_counted"] = True
                    save_db(db)

    if not await ensure_joined(update, context):
        return
    name = update.effective_user.first_name if update.effective_user else "User"
    db = load_db()
    user = get_user(db, tg_id)
    slots = allowed_slots(user, tg_id)
    used = used_slots(user)
    refs = referral_count(user)
    slot_text = "Unlimited" if slots >= 9999 else str(slots)
    text = (
        f"Hello {name}\n\n"
        "🧸 Naturals Santa Catch Bot\n\n"
        f"- Auto play: {GAMES_PER_HOUR} games every hour\n"
        f"- Accounts: {used}/{slot_text}\n"
        f"- Referrals: {refs}/5 (5 referrals = unlimited accounts)\n"
        "- Session stays saved\n\n"
        "Choose an option below."
    )
    await update.message.reply_text(text, reply_markup=main_menu(is_admin=is_admin(tg_id)))


async def menu_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    acc_count = used_slots(user)
    slots = allowed_slots(user, update.effective_user.id)
    refs = referral_count(user)
    now = datetime.now()
    next_hour = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    mins = int((next_hour - now).total_seconds() // 60)
    running = get_running_count(context.application, update.effective_user.id)
    slot_text = "Unlimited" if slots >= 9999 else str(slots)
    text = (
        "🧸 Naturals Santa Catch Bot\n\n"
        f"Accounts: {acc_count}/{slot_text}\n"
        f"Referrals: {refs}/5\n"
        f"Running now: {running}\n"
        f"Auto play: {GAMES_PER_HOUR} games/hour per account\n"
        f"Next auto run: {next_hour.strftime('%I:%M %p')} ({mins} min)\n\n"
        "Choose an option below."
    )
    await q.edit_message_text(text, reply_markup=main_menu(is_admin=is_admin(update.effective_user.id)))
    return ConversationHandler.END


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    if q:
        await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    accounts = user.get("accounts") or {}
    now = datetime.now()
    next_hour = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    mins = int((next_hour - now).total_seconds() // 60)

    lines = [
        "📊 Bot Status",
        f"Time: {now.strftime('%d-%m-%Y %I:%M %p')}",
        f"Next auto run: {next_hour.strftime('%I:%M %p')} (in {mins} min)",
        f"Accounts: {len(accounts)}",
        "",
    ]
    if accounts:
        for phone, acc in accounts.items():
            lr = (acc.get('last_result') or {})
            lines.append(
                f"- {mask_phone(phone)} | last: {acc.get('last_run','-')} | ok: {lr.get('wins','-')} | pts: {int(lr.get('points',0))}"
            )
    else:
        lines.append("No accounts added yet.")

    text = "\n".join(lines)
    if q:
        await q.edit_message_text(text, reply_markup=back_menu())
    else:
        await update.message.reply_text(text, reply_markup=back_menu())


async def accounts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    accounts = user.get("accounts") or {}
    if not accounts:
        await q.edit_message_text("📭 No accounts saved.", reply_markup=back_menu())
        return
    lines = ["Saved Accounts\n"]
    for phone, acc in accounts.items():
        status = "ON" if acc.get("enabled", True) else "OFF"
        pts = int(float(acc.get("total_points", 0)))
        lines.append(f"- {mask_phone(phone)}  [{status}]  |  points: {pts}")
    await q.edit_message_text("\n".join(lines), reply_markup=back_menu())


# ----- Add account conversation -----
async def add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    slots = allowed_slots(user, update.effective_user.id)
    used = used_slots(user)
    if used >= slots:
        refs = referral_count(user)
        need = max(0, 5 - refs)
        await q.edit_message_text(
            "🚫 No account slot available.\n\n"
            f"Accounts used: {used}/{slots}\n"
            f"Your referrals: {refs}/5\n\n"
            "You get 1 free account slot.\n"
            "Complete 5 referrals to unlock unlimited account slots.\n"
            f"Refer {need} more user(s) to unlock unlimited slots.",
            reply_markup=InlineKeyboardMarkup([
                [btn("🎁 Get Referral Link", "referral", style="success", icon="5471984997361523302")],
                [btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")],
            ]),
        )
        return ConversationHandler.END

    context.user_data["add"] = {}
    await q.edit_message_text(
        "📱 Send your 10-digit mobile number.\n\nExample: 9876543210\n\nType /cancel to stop.",
        reply_markup=back_menu(),
    )
    return WAIT_PHONE


async def add_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    phone = clean_phone(update.message.text)
    if len(phone) != 10:
        await update.message.reply_text("📵 Invalid number. Send a 10-digit mobile number.")
        return WAIT_PHONE

    account = {"phone": phone, "device_id": str(uuid.uuid4()), "enabled": True}
    s = make_session(account)
    try:
        await asyncio.get_running_loop().run_in_executor(None, lambda: api(s, "otp/", "POST", {"phone": phone}))
    except ApiError as e:
        await update.message.reply_text(f"Could not send OTP: {e.message}\nSend the number again or type /cancel.")
        return WAIT_PHONE

    context.user_data["add"] = {"phone": phone, "device_id": account["device_id"]}
    await update.message.reply_text(f"OTP sent to {mask_phone(phone)}.\nEnter the OTP:")
    return WAIT_OTP


async def add_otp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    otp = "".join(c for c in (update.message.text or "") if c.isdigit())
    if len(otp) != 4:
        await update.message.reply_text("🔢 Enter a valid 4-digit OTP.")
        return WAIT_OTP

    data = context.user_data.get("add") or {}
    phone = data.get("phone")
    device_id = data.get("device_id")
    if not phone or not device_id:
        await update.message.reply_text("⏳ Session expired. Press /start.")
        return ConversationHandler.END

    account = {"phone": phone, "device_id": device_id, "enabled": True}
    s = make_session(account)
    try:
        res = await asyncio.get_running_loop().run_in_executor(
            None, lambda: api(s, "verify/", "POST", {"phone": phone, "otp": otp, "consent": True})
        )
    except ApiError as e:
        await update.message.reply_text(f"🔑 Login failed: {e.message}\nSend OTP again or type /cancel.")
        return WAIT_OTP

    token = res.get("token") if isinstance(res, dict) else None
    if not token:
        await update.message.reply_text("🔑 Login failed. Try again with /start.")
        return ConversationHandler.END

    account["token"] = token
    db = load_db()
    user = get_user(db, update.effective_user.id)
    # slot check again (safe)
    if phone not in (user.get("accounts") or {}) and used_slots(user) >= allowed_slots(user, update.effective_user.id):
        await update.message.reply_text("🚫 No slot available. Refer more users to unlock slots.", reply_markup=main_menu(is_admin=is_admin(update.effective_user.id)))
        return ConversationHandler.END
    user.setdefault("accounts", {})[phone] = account
    save_db(db)
    context.user_data.pop("add", None)

    slots = allowed_slots(user, update.effective_user.id)
    used = used_slots(user)
    slot_text = "Unlimited" if slots >= 9999 else str(slots)
    await update.message.reply_text(
        f"✅ Account added: {mask_phone(phone)}\nSession saved. This account will run in hourly auto play.\n\nAccounts: {used}/{slot_text}",
        reply_markup=main_menu(is_admin=is_admin(update.effective_user.id)),
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("add", None)
    await update.message.reply_text("🚫 Cancelled.", reply_markup=main_menu(is_admin=is_admin(update.effective_user.id)))
    return ConversationHandler.END


# ----- Remove account -----
async def remove_menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    accounts = user.get("accounts") or {}
    if not accounts:
        await q.edit_message_text("🗑️ No accounts to remove.", reply_markup=back_menu())
        return
    rows = [[btn(f"🗑️ Remove {mask_phone(p)}", f"rm:{p}", style="danger", icon="5382224089295365367")] for p in accounts.keys()]
    rows.append([btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")])
    await q.edit_message_text("Select an account to remove.", reply_markup=InlineKeyboardMarkup(rows))


async def remove_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    phone = q.data.split(":", 1)[1]
    db = load_db()
    user = get_user(db, update.effective_user.id)
    if phone in user.get("accounts", {}):
        del user["accounts"][phone]
        save_db(db)
        await q.edit_message_text(f"✅ Removed: {mask_phone(phone)}", reply_markup=back_menu())
    else:
        await q.edit_message_text("❌ Account not found.", reply_markup=back_menu())


# ----- Play now / stop -----
async def play_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    accounts = [p for p, a in (user.get("accounts") or {}).items() if a.get("enabled", True) and a.get("token")]
    if not accounts:
        await q.edit_message_text("📭 No accounts found. Add an account first.", reply_markup=back_menu())
        return
    await q.edit_message_text(f"Starting {len(accounts)} account(s)...", reply_markup=back_menu())

    async def _run():
        for phone in accounts:
            if should_stop(context.application, update.effective_user.id, phone):
                continue
            try:
                await run_account_games(context.application, update.effective_user.id, phone, GAMES_PER_HOUR, manual=True)
            except Exception as e:
                log.exception("Play now error: %s", e)
            await asyncio.sleep(2)

    asyncio.create_task(_run())


async def stop_run(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    stopped = request_stop(context.application, update.effective_user.id)
    if stopped:
        names = ", ".join(mask_phone(p) for p in stopped)
        await q.edit_message_text(f"Stop requested for: {names}", reply_markup=back_menu())
    else:
        await q.edit_message_text("ℹ️ No active run right now.", reply_markup=back_menu())


async def stop_one(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer("Stop requested")
    phone = q.data.split(":", 1)[1]
    request_stop(context.application, update.effective_user.id, phone=phone)
    try:
        await q.edit_message_text(f"Stop requested for: {mask_phone(phone)}", reply_markup=back_menu())
    except Exception:
        pass


# ----- Referral / Website -----
async def referral_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    refs = referral_count(user)
    slots = allowed_slots(user, update.effective_user.id)
    used = used_slots(user)
    link = f"https://t.me/{BOT_USERNAME}?start=ref_{update.effective_user.id}"
    need = max(0, 5 - refs)
    slot_text = "Unlimited" if slots >= 9999 else str(slots)
    text = (
        "Referral System\n\n"
        f"Your link:\n{link}\n\n"
        f"Referrals: {refs}/5\n"
        f"Accounts: {used}/{slot_text}\n\n"
        "Rules:\n"
        "- 1 free account slot for everyone\n"
        "- Complete 5 referrals to unlock unlimited accounts\n"
    )
    if slots >= 9999 and not is_admin(update.effective_user.id):
        text += "- Status: Unlimited unlocked\n"
    elif not is_admin(update.effective_user.id):
        text += f"- Need {need} more referral(s) for unlimited\n"
    if is_admin(update.effective_user.id):
        text += "\nAdmin access: unlimited slots."
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([
        [btn("🌐 Open Website", url=WEBSITE_URL, style="primary", icon="5359664288241829619")],
        [btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")],
    ]))


async def website_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    # 100 points = Rs 1; each successful game gives 100 points.
    rs_per_100 = 100 * POINT_VALUE_RS
    rs_per_hour = rs_per_100 * GAMES_PER_HOUR
    text = (
        "Website & Points Info\n\n"
        f"Website: {WEBSITE_URL}\n\n"
        "How it works:\n"
        "- Login with your mobile number\n"
        "- Play Santa Catch game\n"
        f"- Auto play: {GAMES_PER_HOUR} games every hour\n\n"
        "Points & Money:\n"
        "- Each successful game = 100 points\n"
        f"- 100 points = Rs {rs_per_100:g}\n"
        f"- {GAMES_PER_HOUR} games/hour = {GAMES_PER_HOUR * 100} points = Rs {rs_per_hour:g}/hour\n\n"
        "Check points and rewards on the website."
    )
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup([
        [btn("🌐 Open Website", url=WEBSITE_URL, style="success", icon="5891063600885273198")],
        [btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")],
    ]))


# ----- Admin panel -----
def _admin_page(app: Application, page: int = 0):
    db = load_db()
    users = list((db.get("users") or {}).items())
    total_points = 0.0
    total_wins = 0
    total_accounts = 0
    for tg_id, u in users:
        for _, acc in ((u or {}).get("accounts") or {}).items():
            total_accounts += 1
            total_points += float(acc.get("total_points", 0))
            total_wins += int(acc.get("total_wins", 0))

    per_page = 1  # one user per page
    total_pages = max(1, (len(users) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))

    lines = ["ADMIN PANEL"]
    lines.append(f"Users: {len(users)} | Accounts: {total_accounts}")
    lines.append(f"Total points: {int(total_points)} | Total wins: {total_wins}")
    lines.append(f"Page: {page + 1}/{total_pages}")
    lines.append("")

    if users:
        tg_id, u = users[page]
        accounts = (u or {}).get("accounts") or {}
        refs = referral_count(u or {})
        lines.append(f"User: {tg_id}")
        lines.append(f"Referrals: {refs} | Slots: {allowed_slots(u or {}, int(tg_id))}")
        if not accounts:
            lines.append("No accounts")
        for phone, acc in accounts.items():
            pts = int(float(acc.get("total_points", 0)))
            wins = int(acc.get("total_wins", 0))
            runs = int(acc.get("total_runs", 0))
            last_status = acc.get("last_status", "-")
            last_run = acc.get("last_run", "-")
            enabled = "ON" if acc.get("enabled", True) else "OFF"
            running = "RUNNING" if is_running(app, int(tg_id), phone) else "IDLE"
            lines.append("")
            lines.append(f"{mask_phone(phone)}")
            lines.append(f"Points: {pts} | Wins: {wins} | Runs: {runs}")
            lines.append(f"Status: {enabled} | {running}")
            lines.append(f"Last: {last_run}")
            lines.append(f"Result: {last_status}")
    else:
        lines.append("No users yet.")

    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3800] + "\n...(truncated)"

    nav = []
    if page > 0:
        nav.append(btn("⏪ Prev", f"admin:{page-1}", style="primary", icon="5373141891321699086"))
    if page < total_pages - 1:
        nav.append(btn("⏭️ Next", f"admin:{page+1}", style="primary", icon="5373141891321699086"))
    rows = []
    if nav:
        rows.append(nav)
    rows.append([btn("⚡ Run Auto Now", "admin_run_now", style="success", icon="5891063600885273198")])
    rows.append([btn("⬅️ Back", "home", style="primary", icon="5373141891321699086")])
    return text, InlineKeyboardMarkup(rows)


async def admin_panel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("🛠️ Admin only.")
        return
    text, markup = _admin_page(context.application, 0)
    await update.message.reply_text(text, reply_markup=markup)


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    if not is_admin(update.effective_user.id):
        await q.edit_message_text("🛠️ Admin only.", reply_markup=back_menu())
        return
    page = 0
    if q.data.startswith("admin:"):
        try:
            page = int(q.data.split(":", 1)[1])
        except Exception:
            page = 0
    text, markup = _admin_page(context.application, page)
    await q.edit_message_text(text, reply_markup=markup)


async def admin_run_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer("Started")
    if not is_admin(update.effective_user.id):
        await q.edit_message_text("🛠️ Admin only.", reply_markup=back_menu())
        return
    await q.edit_message_text("Manual auto-run started for all accounts.", reply_markup=back_menu())
    asyncio.create_task(hourly_job(context.application))


# ---------------- Main ----------------
async def post_init(app: Application):
    tz = os.environ.get("TZ", "Asia/Kolkata")
    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        hourly_job,
        CronTrigger(minute=0, timezone=tz),
        args=[app],
        id="hourly",
        replace_existing=True,
        misfire_grace_time=300,
        coalesce=True,
    )
    scheduler.start()
    app.bot_data["scheduler"] = scheduler
    next_run = None
    job = scheduler.get_job("hourly")
    if job and job.next_run_time:
        next_run = job.next_run_time.strftime("%d-%m-%Y %I:%M %p %Z")
    log.info("Scheduler started. Next run: %s", next_run)

    # Startup notify to admin
    if ADMIN_ID:
        try:
            await app.bot.send_message(
                ADMIN_ID,
                f"Bot started.\nAuto play: every hour at :00 ({tz})\nNext run: {next_run or '-'}",
            )
        except Exception as e:
            log.warning("Startup notify failed: %s", e)


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Set it from BotFather.")

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    with warnings.catch_warnings():
        # PTB warns for CallbackQueryHandler + per_message=False (unavoidable here:
        # the add flow mixes a button callback with text input states).
        warnings.filterwarnings("ignore", message=".*per_message=False.*")
        add_conv = ConversationHandler(
            entry_points=[CallbackQueryHandler(add_start, pattern="^add$")],
            states={
                WAIT_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_phone)],
                WAIT_OTP: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_otp)],
            },
            fallbacks=[CommandHandler("cancel", cancel), CallbackQueryHandler(menu_home, pattern="^home$")],
        )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel_cmd))
    app.add_handler(add_conv)
    app.add_handler(CallbackQueryHandler(menu_home, pattern="^home$"))
    app.add_handler(CallbackQueryHandler(status_cmd, pattern="^status$"))
    app.add_handler(CallbackQueryHandler(accounts_cmd, pattern="^accounts$"))
    app.add_handler(CallbackQueryHandler(remove_menu_cmd, pattern="^remove_menu$"))
    app.add_handler(CallbackQueryHandler(remove_account, pattern="^rm:"))
    app.add_handler(CallbackQueryHandler(play_now, pattern="^playnow$"))
    app.add_handler(CallbackQueryHandler(stop_run, pattern="^stoprun$"))
    app.add_handler(CallbackQueryHandler(stop_one, pattern="^stop:"))
    app.add_handler(CallbackQueryHandler(referral_cmd, pattern="^referral$"))
    app.add_handler(CallbackQueryHandler(website_cmd, pattern="^website$"))
    app.add_handler(CallbackQueryHandler(admin_run_now, pattern="^admin_run_now$"))
    app.add_handler(CallbackQueryHandler(admin_panel, pattern="^admin($|:)"))

    print("Bot started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
