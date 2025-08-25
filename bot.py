import os, sqlite3, json, logging, requests
from datetime import time
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CommandHandler, ContextTypes
)

# ---------- Config ----------
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

SOURCE_TYPE = os.getenv("SOURCE_TYPE", "env").lower()  # env | http | sheet

# ENV source
PALPITE_TEXT = os.getenv("PALPITE_TEXT", "")
PICKS_TEXT = os.getenv("PICKS_TEXT", "")
BONUS_TEXT = os.getenv("BONUS_TEXT", "")

# HTTP source
PALPITE_URL = os.getenv("PALPITE_URL", "")

# SHEET source
SHEET_ID = os.getenv("SHEET_ID", "")
SHEET_RANGE = os.getenv("SHEET_RANGE", "Página1!A2:D2")
GOOGLE_CREDS_PATH = os.getenv("GOOGLE_CREDS_PATH", "./service_account.json")

TZ = ZoneInfo("Europe/Lisbon")
DAILY_HOUR = int(os.getenv("DAILY_HOUR", "11"))
DAILY_MINUTE = int(os.getenv("DAILY_MINUTE", "0"))

DB_PATH = "subscribers.db"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("palpite-bot")

# ---------- DB ----------
def init_db():
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS subscribers(
        chat_id INTEGER PRIMARY KEY,
        first_seen TEXT
    )
    """)
    con.commit()
    con.close()

def add_subscriber(chat_id: int):
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("INSERT OR IGNORE INTO subscribers(chat_id, first_seen) VALUES(?, datetime('now'))", (chat_id,))
    con.commit()
    con.close()

def remove_subscriber(chat_id: int):
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("DELETE FROM subscribers WHERE chat_id=?", (chat_id,))
    con.commit()
    con.close()

def list_subscribers():
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("SELECT chat_id FROM subscribers")
    rows = [r[0] for r in cur.fetchall()]
    con.close()
    return rows

# ---------- Helpers ----------
MDV2_ESCAPE = r"\_*[]()~`>#+-=|{}.!$"

def esc(s: str) -> str:
    for ch in MDV2_ESCAPE:
        s = s.replace(ch, f"\\{ch}")
    return s

def format_message(content: dict) -> str:
    palpite = content.get("palpite") or "Sem palpite hoje."
    picks = content.get("picks") or []
    bonus = content.get("bonus") or ""

    parts = []
    parts.append(f"🎯 *Palpite do Dia*\n{esc(palpite)}")
    if picks:
        parts.append("📅 *Picks de hoje:*")
        for p in picks[:3]:
            parts.append(f"• {esc(p)}")
    if bonus:
        parts.append(f"🎁 {esc(bonus)}")
    return "\n".join(parts)

# ---------- Sources ----------
def get_from_env() -> dict:
    picks = [p.strip() for p in PICKS_TEXT.split(";") if p.strip()] if PICKS_TEXT else []
    return {"palpite": PALPITE_TEXT, "picks": picks, "bonus": BONUS_TEXT}

def get_from_http() -> dict:
    if not PALPITE_URL:
        return {}
    try:
        r = requests.get(PALPITE_URL, timeout=10)
        r.raise_for_status()
        data = r.json()
        # normaliza
        return {
            "palpite": data.get("palpite", ""),
            "picks": data.get("picks", []) or [],
            "bonus": data.get("bonus", "")
        }
    except Exception as e:
        log.exception("HTTP source error: %s", e)
        return {}

def get_from_sheet() -> dict:
    try:
        import gspread
        from google.oauth2.service_account import Credentials
        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        creds = Credentials.from_service_account_file(GOOGLE_CREDS_PATH, scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(SHEET_ID)
        ws = sh.worksheet(SHEET_RANGE.split("!")[0])
        rng = ws.get(SHEET_RANGE.split("!")[1])
        # Espera-se [[palpite, picks_semicol, bonus, updated_at]]
        if rng and rng[0]:
            row = rng[0]
            palpite = row[0] if len(row) > 0 else ""
            picks_semicol = row[1] if len(row) > 1 else ""
            bonus = row[2] if len(row) > 2 else ""
            picks = [p.strip() for p in picks_semicol.split(";") if p.strip()]
            return {"palpite": palpite, "picks": picks, "bonus": bonus}
    except Exception as e:
        log.exception("Sheets source error: %s", e)
    return {}

def get_content() -> dict:
    if SOURCE_TYPE == "http":
        data = get_from_http()
    elif SOURCE_TYPE == "sheet":
        data = get_from_sheet()
    else:
        data = get_from_env()
    # fallback mínimo
    return data or {"palpite": "Sem dados no momento.", "picks": [], "bonus": ""}

# ---------- Handlers ----------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (
        "👋 Bem-vindo!\n\n"
        "Comandos:\n"
        "• /palpite — palpite do dia\n"
        "• /hoje — picks (até 3)\n"
        "• /bonus — bónus/afiliado\n"
        "• /subscribe — receber push diário\n"
        "• /unsubscribe — parar push diário\n"
    )
    await update.message.reply_text(txt)

async def cmd_palpite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = format_message(get_content())
    await update.message.reply_markdown_v2(msg, disable_web_page_preview=True)

async def cmd_hoje(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_content()
    picks = data.get("picks") or []
    if not picks:
        await update.message.reply_text("Sem picks no momento.")
        return
    lines = "\n".join(f"• {p}" for p in picks[:3])
    await update.message.reply_text(f"📅 Picks de hoje:\n{lines}")

async def cmd_bonus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bonus = get_content().get("bonus")
    await update.message.reply_text(f"🎁 {bonus or 'Sem bónus no momento.'}")

async def cmd_subscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    add_subscriber(chat_id)
    await update.message.reply_text("✅ Subscreveste o push diário. Podes sair com /unsubscribe.")

async def cmd_unsubscribe(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    remove_subscriber(chat_id)
    await update.message.reply_text("🛑 Cancelada a subscrição diária.")

async def cmd_senddaily(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # admin only
    if update.effective_user and update.effective_user.id == ADMIN_ID:
        await send_daily(context)
        await update.message.reply_text("✅ Daily enviado (manual).")
    else:
        await update.message.reply_text("Sem permissão.")

async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (update.effective_user and update.effective_user.id == ADMIN_ID):
        await update.message.reply_text("Sem permissão.")
        return
    if not context.args:
        await update.message.reply_text("Uso: /broadcast <mensagem>")
        return
    text = "📣 " + " ".join(context.args)
    failures = 0
    for chat_id in list_subscribers():
        try:
            await context.bot.send_message(chat_id=chat_id, text=text)
        except Exception:
            failures += 1
    await update.message.reply_text(f"Broadcast concluído. Falhas: {failures}")

# ---------- Jobs ----------
async def send_daily(context: ContextTypes.DEFAULT_TYPE):
    data = get_content()
    msg = format_message(data)
    fails = 0
    for chat_id in list_subscribers():
        try:
            await context.bot.send_message(chat_id=chat_id, text=msg, parse_mode=ParseMode.MARKDOWN_V2, disable_web_page_preview=True)
        except Exception:
            fails += 1
    log.info("Daily push concluído. Falhas: %s", fails)

def main():
    if not BOT_TOKEN:
        raise RuntimeError("Define BOT_TOKEN no ambiente.")
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("palpite", cmd_palpite))
    app.add_handler(CommandHandler("hoje", cmd_hoje))
    app.add_handler(CommandHandler("bonus", cmd_bonus))
    app.add_handler(CommandHandler("subscribe", cmd_subscribe))
    app.add_handler(CommandHandler("unsubscribe", cmd_unsubscribe))
    app.add_handler(CommandHandler("senddaily", cmd_senddaily))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))

    # agenda envio diário
    app.job_queue.run_daily(
        send_daily,
        time=time(hour=DAILY_HOUR, minute=DAILY_MINUTE, tzinfo=TZ),
        name="daily_push"
    )

    app.run_polling()

if __name__ == "__main__":
    main()
