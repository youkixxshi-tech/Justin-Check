import asyncio
import logging
import os
import re
from urllib.parse import urlparse
from aiohttp import web
import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Render Environment က ဖတ်မရရင် fallback အနေနဲ့ ယာယီသုံးရန် (အဆင်ပြေရင် token ကို ပြန်ဖျက်ပြီး ENV မှာပဲ ထားပါ)
FALLBACK_BOT_TOKEN = "9040486312:AAF9WArTwi6sqWxA9YKHEORdiMEFgbsIra8"
DEFAULT_CHECK_API_URL = "https://api.isan.eu.org/nickname/ml"


def clean_url(raw_url: str | None, fallback: str) -> str:
  if not raw_url:
    return fallback
  text = raw_url.strip()
  # Markdown link format [label](url) ဆိုရင် url ကိုပဲ ထုတ်ယူရန်
  md_match = re.search(r"\((https?://[^\s\)]+)\)", text)
  if md_match:
    text = md_match.group(1).strip()
  # ဘေးနားက [, ], (, ), ", ' တွေ ဖယ်ထုတ်ရန်
  text = text.strip("[]()\"' \t\r\n")
  parsed = urlparse(text)
  if parsed.scheme in ("http", "https") and parsed.netloc:
    return text
  return fallback


BOT_TOKEN = (os.getenv("BOT_TOKEN") or FALLBACK_BOT_TOKEN).strip()
CHECK_API_URL = clean_url(os.getenv("CHECK_API_URL"), DEFAULT_CHECK_API_URL)
PORT = int(os.getenv("PORT", "10000"))

ID_ZONE_PATTERN = re.compile(r"(\d{5,15})\s*[\(\/\-]?\s*(\d{3,6})\)?")


def extract_fields(payload: dict) -> tuple[str | None, str | None]:
  if not isinstance(payload, dict):
    return None, None

  nested = payload.get("data") if isinstance(payload.get("data"), dict) else {}

  nickname = (
      payload.get("name")
      or payload.get("nickname")
      or payload.get("username")
      or nested.get("name")
      or nested.get("nickname")
      or nested.get("username")
  )
  region = (
      payload.get("region")
      or payload.get("country")
      or payload.get("server_region")
      or nested.get("region")
      or nested.get("country")
      or nested.get("server_region")
  )
  return (
      str(nickname).strip() if nickname else None,
      str(region).strip() if region else None,
  )


def lookup_mlbb_id(user_id: str, zone_id: str) -> dict:
  headers = {
      "User-Agent": "Mozilla/5.0",
      "Accept": "application/json, text/plain, */*",
  }
  try:
    resp = requests.get(
        CHECK_API_URL,
        params={"id": user_id, "server": zone_id},
        headers=headers,
        timeout=15,
    )
    resp.raise_for_status()

    try:
      data = resp.json()
    except ValueError:
      raw_text = resp.text.strip()
      if raw_text and len(raw_text) < 120 and "error" not in raw_text.lower():
        return {"found": True, "nickname": raw_text, "region": "Unknown"}
      return {"found": False, "message": "Invalid response format"}

    if isinstance(data, dict) and data.get("success") is False:
      msg = data.get("message") or data.get("error") or "Account not found"
      return {"found": False, "message": str(msg)}

    nickname, region = extract_fields(data if isinstance(data, dict) else {})
    if nickname:
      return {
          "found": True,
          "nickname": nickname,
          "region": region or "Unknown",
      }

    err_msg = (
        data.get("message") or data.get("error") or "Account not found"
        if isinstance(data, dict)
        else "Account not found"
    )
    return {"found": False, "message": str(err_msg)}

  except requests.exceptions.Timeout:
    return {"found": False, "message": "Request timed out"}
  except requests.exceptions.HTTPError as e:
    status_code = e.response.status_code if e.response is not None else "HTTP"
    logger.error("HTTP error from API: %s", e)
    return {"found": False, "message": f"API error ({status_code})"}
  except requests.exceptions.RequestException as e:
    logger.error("Network error calling API: %s", e)
    return {"found": False, "message": "Check service unavailable"}


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
  if not update.message:
    return
  await update.message.reply_text(
      "🎮 *MLBB ID Checker Bot Ready!*\n\n"
      "ID နဲ့ Zone ကို ဒီလို ပို့ပေးပါ —\n"
      "`1503905015 16299`",
      parse_mode="Markdown",
  )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
  if not update.message or not update.message.text:
    return

  text = update.message.text.strip()
  match = ID_ZONE_PATTERN.search(text)
  if not match:
    return

  user_id = match.group(1)
  zone_id = match.group(2)
  formatted_id = f"{user_id} ({zone_id})"

  status_msg = await update.message.reply_text(
      f"🔎 Checking `{formatted_id}`...",
      parse_mode="Markdown",
  )

  result = await asyncio.to_thread(lookup_mlbb_id, user_id, zone_id)

  if result.get("found"):
    nickname = result["nickname"]
    region = result["region"]
    reply_text = (
        "🎮 *MLBB ACCOUNT FOUND*\n\n"
        f"👤 *NAME* » `{nickname}`\n"
        f"🆔 *ID* » `{formatted_id}`\n"
        f"🌍 *REGION* » `{region}`\n\n"
        "✅ *Checked Successfully*"
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                text=formatted_id,
                switch_inline_query_current_chat=formatted_id,
            )
        ]
    ])
    await status_msg.edit_text(
        reply_text,
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
  else:
    err_msg = result.get("message", "Account not found")
    await status_msg.edit_text(
        f"❌ *Check Failed*\n🆔 ID: `{formatted_id}`\n📌 Reason: {err_msg}",
        parse_mode="Markdown",
    )


async def health_handler(request: web.Request) -> web.Response:
  return web.Response(text="OK")


async def run_web_server():
  app = web.Application()
  app.router.add_get("/", health_handler)
  app.router.add_get("/health", health_handler)
  runner = web.AppRunner(app)
  await runner.setup()
  site = web.TCPSite(runner, "0.0.0.0", PORT)
  await site.start()
  logger.info("Web server listening on port %s", PORT)


async def main():
  if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
    raise RuntimeError(
        "BOT_TOKEN is missing! Set BOT_TOKEN env var or FALLBACK_BOT_TOKEN."
    )

  await run_web_server()

  tg_app = ApplicationBuilder().token(BOT_TOKEN).build()
  tg_app.add_handler(CommandHandler("start", start_command))
  tg_app.add_handler(
      MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
  )

  await tg_app.initialize()
  await tg_app.start()
  await tg_app.updater.start_polling(drop_pending_updates=True)
  logger.info("Telegram Bot polling started using API: %s", CHECK_API_URL)

  while True:
    await asyncio.sleep(3600)


if __name__ == "__main__":
  asyncio.run(main())
