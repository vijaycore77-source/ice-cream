# Naturals Santa Catch Telegram Bot

Telegram bot jo Naturals Rewards (Santa Catch) game har ghante auto play karta hai.
- 1 account / multiple accounts add kar sakte ho
- Har ghante 10 games auto (Railway pe 24/7)
- Force join channel: https://t.me/viediet
- Simple button UI

## Railway deploy (recommended)

1. Is folder ko GitHub repo mein daalo.
2. Railway pe New Project -> Deploy from GitHub repo.
3. Variables set karo:
   - `BOT_TOKEN` = BotFather se mila token
   - `CHANNEL` = `@viediet` (default yahi hai)
   - `ADMIN_ID` = tumhara Telegram numeric user id (optional, status logs ke liye)
4. Deploy. Worker process chalega (`Procfile`).

> Note: Railway free plan par disk ephemeral ho sakti hai. Accounts/tokens `data.json` mein save hote hain.
> Stable storage ke liye Railway Volume mount karke `DATA_FILE=/data/data.json` set karo.

## Local / Termux run

```bash
pip install -r requirements.txt
export BOT_TOKEN="your_bot_token"
python bot.py
```

Windows PowerShell:
```powershell
pip install -r requirements.txt
$env:BOT_TOKEN="your_bot_token"
python bot.py
```

## BotFather setup

- `/newbot` se bot banao, token lo.
- Bot ko channel `@viediet` ka **admin** banao (force-join check ke liye zaroori).

## Commands / Buttons

- Start: menu dikhta hai
- Add Account: number -> OTP -> login save
- My Accounts: saved accounts
- Play Now: turant 10 games (ya saved accounts ke liye)
- Auto Status: next hourly run info
- Remove Account: account hatao
