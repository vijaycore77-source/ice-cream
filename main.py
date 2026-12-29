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
    return users.setdefault(str(tg_id), {"accounts": {}})


# ---------------- UI ----------------
def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Account Add", callback_data="add"),
         InlineKeyboardButton("📋 My Accounts", callback_data="accounts")],
        [InlineKeyboardButton("▶️ Play Now (10)", callback_data="playnow"),
         InlineKeyboardButton("⏱ Auto Status", callback_data="status")],
        [InlineKeyboardButton("🗑 Remove Account", callback_data="remove_menu"),
         InlineKeyboardButton("🔄 Refresh", callback_data="home")],
    ])


def back_menu():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data="home")]])


def join_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=CHANNEL_LINK)],
        [InlineKeyboardButton("✅ Joined, Check", callback_data="home")],
    ])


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
        "Pehle channel join karo, phir bot use kar paoge.\n\n"
        f"Channel: {CHANNEL_LINK}\n"
        "Join karke 'Joined, Check' dabao."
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
def play_games_for_account(account, games=GAMES_PER_HOUR, progress_cb=None):
    """Sync function: plays `games` rounds for one account. Returns summary dict."""
    s = make_session(account)
    wins = 0
    fails = 0
    total_points = 0.0
    extra_wait = 0.0
    last_error = ""

    for i in range(1, games + 1):
        try:
            d = api(s, "games/santa-catch/start/", "POST", {})
        except ApiError as e:
            fails += 1
            last_error = f"{e.code}: {e.message}"
            if e.status in (401, 403) or e.code == "token_invalid":
                return {"ok": False, "wins": wins, "fails": fails, "points": total_points,
                        "error": "login_expired", "message": "Login expire ho gaya. Account dubara add karo."}
            if e.status == 429 or e.code == "rate_limited":
                last_error = "rate_limited"
                if progress_cb:
                    progress_cb(i, games, "rate limit, 60s wait...")
                time.sleep(60)
                # don't count this as a played game; retry same slot
                # but keep simple: move on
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

        time.sleep(wait)

        payload = dict(sim)
        payload["session"] = session_tok
        payload["device_id"] = account["device_id"]

        try:
            res = api(s, "games/santa-catch/play/", "POST", payload)
            wins += 1
            pts = 0
            if isinstance(res, dict):
                pts = float(res.get("points") or 0)
            total_points += pts if pts else 100.0
            if progress_cb:
                progress_cb(i, games, f"done +{int(pts) if pts else 100} pts")
        except ApiError as e:
            last_error = f"{e.code}: {e.message}"
            if e.code in ("already_played", "rate_limited") or e.status == 429:
                # limit hit for this hour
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
                        "error": "login_expired", "message": "Login expire ho gaya. Account dubara add karo."}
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

    status_msg = None
    try:
        status_msg = await app.bot.send_message(
            tg_id,
            f"▶️ {phone} ke liye {'manual' if manual else 'auto'} play shuru...\n0/{games} done",
        )
    except Exception:
        pass

    last_edit = [0.0]
    last_text = [""]

    def progress(i, total, note):
        now = time.time()
        text = f"▶️ {phone}\nProgress: {i}/{total}\nStatus: {note}"
        if now - last_edit[0] < 4 and i < total:
            return
        last_edit[0] = now
        last_text[0] = text
        if status_msg:
            try:
                asyncio.get_running_loop()
            except Exception:
                return

    # Run sync play in thread; use a queue-like approach via simple callback
    loop = asyncio.get_running_loop()
    progress_state = {"i": 0, "total": games, "note": "starting..."}

    def cb(i, total, note):
        progress_state["i"] = i
        progress_state["total"] = total
        progress_state["note"] = note

    async def reporter():
        while not reporter_task_done["done"]:
            await asyncio.sleep(4)
            if not status_msg:
                continue
            text = f"▶️ {phone}\nProgress: {progress_state['i']}/{progress_state['total']}\nStatus: {progress_state['note']}"
            if text == last_text[0]:
                continue
            last_text[0] = text
            try:
                await status_msg.edit_text(text)
            except Exception:
                pass

    reporter_task_done = {"done": False}
    rep = asyncio.create_task(reporter())
    try:
        result = await loop.run_in_executor(None, lambda: play_games_for_account(acc, games, cb))
    finally:
        reporter_task_done["done"] = True
        try:
            await rep
        except Exception:
            pass

    # Save back (token may have been unchanged; but keep)
    db = load_db()
    user = get_user(db, tg_id)
    if phone in user["accounts"]:
        # keep enabled flag
        user["accounts"][phone].update({"last_run": datetime.now().isoformat(timespec="seconds"),
                                        "last_result": result})
        save_db(db)

    summary = (
        f"✅ {phone} complete\n"
        f"Games OK: {result.get('wins', 0)}/{games}\n"
        f"Fail/Skip: {result.get('fails', 0)}\n"
        f"Points: {int(result.get('points', 0))}\n"
    )
    if result.get("error") == "login_expired":
        summary += "\n⚠️ Login expire ho gaya. Is account ko Remove karke dubara Add karo."
    elif result.get("error"):
        summary += f"\nNote: {result.get('error')}"

    try:
        if status_msg:
            await status_msg.edit_text(summary)
        else:
            await app.bot.send_message(tg_id, summary)
    except Exception:
        try:
            await app.bot.send_message(tg_id, summary)
        except Exception:
            pass


# ---------------- Auto scheduler ----------------
async def hourly_job(app: Application):
    log.info("Hourly job triggered")
    db = load_db()
    for tg_id, user in (db.get("users") or {}).items():
        accounts = (user or {}).get("accounts") or {}
        enabled = [p for p, a in accounts.items() if a.get("enabled", True) and a.get("token")]
        if not enabled:
            continue
        try:
            await app.bot.send_message(int(tg_id), f"⏰ Hourly auto run start ({len(enabled)} account)")
        except Exception:
            pass
        for phone in enabled:
            try:
                await run_account_games(app, int(tg_id), phone, GAMES_PER_HOUR, manual=False)
            except Exception as e:
                log.exception("Auto run failed for %s %s: %s", tg_id, phone, e)
            await asyncio.sleep(2)


# ---------------- Handlers ----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    name = update.effective_user.first_name if update.effective_user else "bhai"
    text = (
        f"Namaste {name}!\n\n"
        "Naturals Santa Catch Auto Bot\n"
        f"• Har ghante {GAMES_PER_HOUR} games auto\n"
        "• Multiple accounts add kar sakte ho\n"
        "• Session save rehta hai (OTP baar baar nahi)\n\n"
        "Neeche button se start karo."
    )
    await update.message.reply_text(text, reply_markup=main_menu())


async def menu_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    acc_count = len((user.get("accounts") or {}))
    now = datetime.now()
    next_hour = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    mins = int((next_hour - now).total_seconds() // 60)
    text = (
        "🍦 Naturals Santa Catch Bot\n\n"
        f"Accounts: {acc_count}\n"
        f"Auto: har ghante {GAMES_PER_HOUR} games / account\n"
        f"Next run: {next_hour.strftime('%I:%M %p')} ({mins} min)\n\n"
        "Neeche button use karo."
    )
    await q.edit_message_text(text, reply_markup=main_menu())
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
        "⏱ Bot Status",
        f"Time: {now.strftime('%d-%m-%Y %I:%M %p')}",
        f"Next auto run: {next_hour.strftime('%I:%M %p')} ({mins} min baaki)",
        f"Accounts: {len(accounts)}",
        "",
    ]
    if accounts:
        for phone, acc in accounts.items():
            lr = (acc.get('last_result') or {})
            lines.append(f"• {phone} | last: {acc.get('last_run','-')} | ok:{lr.get('wins','-')} pts:{int(lr.get('points',0))}")
    else:
        lines.append("Koi account nahi hai. 'Add Account' dabao.")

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
        await q.edit_message_text("Koi account saved nahi hai.", reply_markup=back_menu())
        return
    lines = ["📋 Saved Accounts\n"]
    for phone, acc in accounts.items():
        status = "ON" if acc.get("enabled", True) else "OFF"
        lines.append(f"• {phone}  [{status}]")
    await q.edit_message_text("\n".join(lines), reply_markup=back_menu())


# ----- Add account conversation -----
async def add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    q = update.callback_query
    await q.answer()
    context.user_data["add"] = {}
    await q.edit_message_text(
        "Apna 10 digit mobile number bhejo:\n\nExample: 9876543210\n\n/cancel likh kar band kar sakte ho.",
        reply_markup=back_menu(),
    )
    return WAIT_PHONE


async def add_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    phone = clean_phone(update.message.text)
    if len(phone) != 10:
        await update.message.reply_text("Galat number. 10 digit number bhejo (example: 9876543210).")
        return WAIT_PHONE

    account = {"phone": phone, "device_id": str(uuid.uuid4()), "enabled": True}
    s = make_session(account)
    try:
        await asyncio.get_running_loop().run_in_executor(None, lambda: api(s, "otp/", "POST", {"phone": phone}))
    except ApiError as e:
        await update.message.reply_text(f"OTP bhejne mein error: {e.message}\nDobara number bhejo ya /cancel karo.")
        return WAIT_PHONE

    context.user_data["add"] = {"phone": phone, "device_id": account["device_id"]}
    await update.message.reply_text(f"OTP bhej diya gaya ({phone}).\nAb OTP bhejo:")
    return WAIT_OTP


async def add_otp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return ConversationHandler.END
    otp = "".join(c for c in (update.message.text or "") if c.isdigit())
    if len(otp) != 4:
        await update.message.reply_text("4 digit OTP bhejo.")
        return WAIT_OTP

    data = context.user_data.get("add") or {}
    phone = data.get("phone")
    device_id = data.get("device_id")
    if not phone or not device_id:
        await update.message.reply_text("Session miss ho gaya. /start dabao.")
        return ConversationHandler.END

    account = {"phone": phone, "device_id": device_id, "enabled": True}
    s = make_session(account)
    try:
        res = await asyncio.get_running_loop().run_in_executor(
            None, lambda: api(s, "verify/", "POST", {"phone": phone, "otp": otp, "consent": True})
        )
    except ApiError as e:
        await update.message.reply_text(f"Login fail: {e.message}\nOTP dobara bhejo ya /cancel karo.")
        return WAIT_OTP

    token = res.get("token") if isinstance(res, dict) else None
    if not token:
        await update.message.reply_text("Token nahi mila. Dobara try karo /start")
        return ConversationHandler.END

    account["token"] = token
    db = load_db()
    user = get_user(db, update.effective_user.id)
    user.setdefault("accounts", {})[phone] = account
    save_db(db)
    context.user_data.pop("add", None)

    await update.message.reply_text(
        f"✅ Account add ho gaya: {phone}\nSession save ho gaya. Ab auto hourly run mein ye account bhi chalega.",
        reply_markup=main_menu(),
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("add", None)
    await update.message.reply_text("Cancel ho gaya.", reply_markup=main_menu())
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
        await q.edit_message_text("Koi account nahi hai.", reply_markup=back_menu())
        return
    rows = [[InlineKeyboardButton(f"❌ {p}", callback_data=f"rm:{p}")] for p in accounts.keys()]
    rows.append([InlineKeyboardButton("⬅️ Back", callback_data="home")])
    await q.edit_message_text("Kaunsa account remove karna hai?", reply_markup=InlineKeyboardMarkup(rows))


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
        await q.edit_message_text(f"✅ Removed: {phone}", reply_markup=back_menu())
    else:
        await q.edit_message_text("Account nahi mila.", reply_markup=back_menu())


# ----- Play now -----
async def play_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_joined(update, context):
        return
    q = update.callback_query
    await q.answer()
    db = load_db()
    user = get_user(db, update.effective_user.id)
    accounts = [p for p, a in (user.get("accounts") or {}).items() if a.get("enabled", True) and a.get("token")]
    if not accounts:
        await q.edit_message_text("Koi account nahi hai. Pehle Add Account karo.", reply_markup=back_menu())
        return
    await q.edit_message_text(f"▶️ {len(accounts)} account(s) ke liye 10-10 games start kar raha hoon...", reply_markup=back_menu())

    async def _run():
        for phone in accounts:
            try:
                await run_account_games(context.application, update.effective_user.id, phone, GAMES_PER_HOUR, manual=True)
            except Exception as e:
                log.exception("Play now error: %s", e)
            await asyncio.sleep(2)

    asyncio.create_task(_run())


# ---------------- Main ----------------
async def post_init(app: Application):
    scheduler = AsyncIOScheduler(timezone=os.environ.get("TZ", "Asia/Kolkata"))
    scheduler.add_job(hourly_job, CronTrigger(minute=0), args=[app], id="hourly", replace_existing=True)
    scheduler.start()
    app.bot_data["scheduler"] = scheduler
    log.info("Scheduler started (hourly at :00)")


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN env var missing. BotFather se token set karo.")

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    add_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(add_start, pattern="^add$")],
        states={
            WAIT_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_phone)],
            WAIT_OTP: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_otp)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CallbackQueryHandler(menu_home, pattern="^home$")],
        per_message=False,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(add_conv)
    app.add_handler(CallbackQueryHandler(menu_home, pattern="^home$"))
    app.add_handler(CallbackQueryHandler(status_cmd, pattern="^status$"))
    app.add_handler(CallbackQueryHandler(accounts_cmd, pattern="^accounts$"))
    app.add_handler(CallbackQueryHandler(remove_menu_cmd, pattern="^remove_menu$"))
    app.add_handler(CallbackQueryHandler(remove_account, pattern="^rm:"))
    app.add_handler(CallbackQueryHandler(play_now, pattern="^playnow$"))

    print("Bot started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
