import asyncio
import logging
import os
import re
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

BOT_TOKEN = os.getenv("9040486312:AAF9WArTwi6sqWxA9YKHEORdiMEFgbsIra8", "").strip()
# လိုအပ်ရင် Render Environment Variables မှာ CHECK_API_URL ထည့်နိုင်ပါတယ်
CHECK_API_URL = os.getenv(
    "CHECK_API_URL", "https://api.isan.eu.org/nickname/ml"
).strip()
PORT = int(os.getenv("PORT", "10000"))

# ဥပမာ - "757307827 (12040)" သို့မဟုတ် "757307827 12040" ကို ဖမ်းယူခြင်း
ID_ZONE_PATTERN = re.compile(r"(\d{5,15})\s*[\(\/\-]?\s*(\d{3,6})\)?")


def lookup_mlbb_id(user_id: str, zone_id: str) -> dict:
  """External API ကို ခေါ်ပြီး nickname နဲ့ region ပြန်ထုတ်ခြင်း"""
  try:
    resp = requests.get(
        CHECK_API_URL,
        params={"id": user_id, "zone": zone_id},
        timeout=12,
    )
    resp.raise_for_status()
    data = resp.json()

    # API response structure အလိုက် key များ ညှိယူခြင်း
    nickname = (
        data.get("nickname")
        or data.get("name")
        or (data.get("data", {}) if isinstance(data.get("data"), dict) else {}).get("nickname")
    )
    region = (
        data.get("region")
        or data.get("country")
        or (data.get("data", {}) if isinstance(data.get("data"), dict) else {}).get("region")
        or "Unknown"
    )

    if nickname:
      return {
          "found": True,
          "nickname": str(nickname).strip(),
          "region": str(region).strip(),
      }
    return {"found": False, "message": "Account not found"}

  except requests.exceptions.RequestException as e:
    logger.error("API request error: %s", e)
    return {"found": False, "message": "Check service temporarily unavailable"}
  except ValueError:
    return {"found": False, "message": "Invalid response from check service"}


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
  await update.message.reply_text(
      "🎮 MLBB ID Checker Bot Ready!\n\n"
      "ID နှင့် Zone ကို ဒီလို ပို့ပေးပါ —\n"
      "`757307827 (12040)`",
      parse_mode="Markdown",
  )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
  if not update.message or not update.message.text:
    return

  text = update.message.text.strip()
  match = ID_ZONE_PATTERN.search(text)
  if not match:
    return  # ID + Zone ပုံစံ မဟုတ်ရင် လျစ်လျူရှုထားမယ်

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
        [InlineKeyboardButton(text=formatted_id, switch_inline_query_current_chat=formatted_id)]
    ])
    await status_msg.edit_text(reply_text, parse_mode="Markdown", reply_markup=keyboard)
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
  if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing!")

  await run_web_server()

  tg_app = ApplicationBuilder().token(BOT_TOKEN).build()
  tg_app.add_handler(CommandHandler("start", start_command))
  tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

  await tg_app.initialize()
  await tg_app.start()
  await tg_app.updater.start_polling(drop_pending_updates=True)
  logger.info("Telegram Bot polling started.")

  # Render Web Service မှာ ဆက်လက် Run နေစေရန်
  while True:
    await asyncio.sleep(3600)


if __name__ == "__main__":
  asyncio.run(main())
