import asyncio
import logging
import os
import re
import time
from urllib.parse import urlparse
from aiohttp import ClientSession, ClientTimeout, web
import requests
from telegram import (
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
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
DEFAULT_KEEPALIVE_URL = "https://justin-check.onrender.com/health"
CACHE_TTL_SECONDS = 600  # 10 minutes
KEEPALIVE_INTERVAL_SECONDS = 300  # 5 minutes


def clean_url(raw_url: str | None, fallback: str) -> str:
  if not raw_url:
    return fallback
  text = raw_url.strip()
  md_match = re.search(r"\((https?://[^\s\)]+)\)", text)
  if md_match:
    text = md_match.group(1).strip()
  text = text.strip("[]()\"' \t\r\n")
  parsed = urlparse(text)
  if parsed.scheme in ("http", "https") and parsed.netloc:
    return text
  return fallback


def resolve_keepalive_url() -> str:
  explicit = os.getenv("KEEPALIVE_URL")
  if explicit:
    return clean_url(explicit, DEFAULT_KEEPALIVE_URL)
  render_url = os.getenv("RENDER_EXTERNAL_URL")
  if render_url:
    cleaned = clean_url(render_url, DEFAULT_KEEPALIVE_URL).rstrip("/")
    return cleaned if cleaned.endswith("/health") else f"{cleaned}/health"
  return DEFAULT_KEEPALIVE_URL


BOT_TOKEN = (os.getenv("BOT_TOKEN") or FALLBACK_BOT_TOKEN).strip()
CHECK_API_URL = clean_url(os.getenv("CHECK_API_URL"), DEFAULT_CHECK_API_URL)
KEEPALIVE_URL = resolve_keepalive_url()
PORT = int(os.getenv("PORT", "10000"))

ID_ZONE_PATTERN = re.compile(r"(\d{5,15})\s*[\(\/\-]?\s*(\d{3,6})\)?")
_LOOKUP_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


def escape_md(value: str) -> str:
  return re.sub(r"([_*`\[])", r"\\\1", value)


def get_cached_result(user_id: str, zone_id: str) -> dict | None:
  key = (user_id, zone_id)
  entry = _LOOKUP_CACHE.get(key)
  if not entry:
    return None
  expires_at, data = entry
  if time.monotonic() > expires_at:
    _LOOKUP_CACHE.pop(key, None)
    return None
  return data


def set_cached_result(user_id: str, zone_id: str, data: dict) -> None:
  if not data.get("found"):
    return
  if len(_LOOKUP_CACHE) > 1000:
    _LOOKUP_CACHE.clear()
  _LOOKUP_CACHE[(user_id, zone_id)] = (
      time.monotonic() + CACHE_TTL_SECONDS,
      data,
  )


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
  cached = get_cached_result(user_id, zone_id)
  if cached is not None:
    return cached

  headers = {
      "User-Agent": "Mozilla/5.0",
      "Accept": "application/json, text/plain, */*",
  }

  for attempt in range(2):
    try:
      resp = requests.get(
          CHECK_API_URL,
          params={"id": user_id, "server": zone_id},
          headers=headers,
          timeout=10,
      )
      resp.raise_for_status()

      try:
        data = resp.json()
      except ValueError:
        raw_text = resp.text.strip()
        if raw_text and len(raw_text) < 120 and "error" not in raw_text.lower():
          result = {
              "found": True,
              "nickname": raw_text,
              "region": "Unknown",
          }
          set_cached_result(user_id, zone_id, result)
          return result
        return {"found": False, "message": "Invalid response format"}

      if isinstance(data, dict) and data.get("success") is False:
        msg = data.get("message") or data.get("error") or "Account not found"
        return {"found": False, "message": str(msg)}

      nickname, region = extract_fields(data if isinstance(data, dict) else {})
      if nickname:
        result = {
            "found": True,
            "nickname": nickname,
            "region": region or "Unknown",
        }
        set_cached_result(user_id, zone_id, result)
        return result

      err_msg = (
          data.get("message") or data.get("error") or "Account not found"
          if isinstance(data, dict)
          else "Account not found"
      )
      return {"found": False, "message": str(err_msg)}

    except requests.exceptions.Timeout:
      if attempt == 0:
        time.sleep(0.5)
        continue
      return {"found": False, "message": "Request timed out"}
    except requests.exceptions.HTTPError as e:
      status_code = e.response.status_code if e.response is not None else "HTTP"
      if attempt == 0 and isinstance(status_code, int) and status_code >= 500:
        time.sleep(0.5)
        continue
      logger.error("HTTP error from API: %s", e)
      return {"found": False, "message": f"API error ({status_code})"}
    except requests.exceptions.RequestException as e:
      if attempt == 0:
        time.sleep(0.5)
        continue
      logger.error("Network error calling API: %s", e)
      return {"found": False, "message": "Check service unavailable"}

  return {"found": False, "message": "Check service unavailable"}


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
  if not update.message:
    return
  await update.message.reply_text(
      "🎮 *MLBB ID Checker Bot Ready!*\n\n"
      "ID နဲ့ Zone ကို ဒီလို ပို့ပေးပါ —\n"
      "*1503905015 16299*",
      parse_mode="Markdown",
  )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
  if not update.message:
    return

  raw_text = update.message.text or update.message.caption
  if not raw_text:
    return

  text = raw_text.strip()
  match = ID_ZONE_PATTERN.search(text)
  if not match:
    return

  user_id = match.group(1)
  zone_id = match.group(2)
  formatted_id = f"{user_id} ({zone_id})"

  status_msg = await update.message.reply_text(
      f"🔎 Checking *{escape_md(formatted_id)}*...",
      parse_mode="Markdown",
  )

  result = await asyncio.to_thread(lookup_mlbb_id, user_id, zone_id)

  if result.get("found"):
    nickname = escape_md(str(result["nickname"]))
    region = escape_md(str(result["region"]))
    safe_id = escape_md(formatted_id)
    reply_text = (
        "🎮 *MLBB ACCOUNT FOUND*\n\n"
        f"👤 *NAME* » *{nickname}*\n"
        f"🆔 *ID* » *{safe_id}*\n"
        f"🌍 *REGION* » *{region}*\n\n"
        "✅ *Checked Successfully*"
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                text=formatted_id,
                copy_text=CopyTextButton(text=formatted_id),
            )
        ]
    ])
    await status_msg.edit_text(
        reply_text,
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
  else:
    err_msg = escape_md(str(result.get("message", "Account not found")))
    safe_id = escape_md(formatted_id)
    await status_msg.edit_text(
        f"❌ *Check Failed*\n🆔 *ID:* *{safe_id}*\n📌 *Reason:* *{err_msg}*",
        parse_mode="Markdown",
    )


async def health_handler(request: web.Request) -> web.Response:
  return web.Response(text="OK")


async def run_web_server():
  app = web.Application()
  for path in ("/", "/health"):
    app.router.add_get(path, health_handler)
  runner = web.AppRunner(app)
  await runner.setup()
  site = web.TCPSite(runner, "0.0.0.0", PORT)
  await site.start()
  logger.info("Web server listening on port %s", PORT)


async def keepalive_loop(url: str, interval_seconds: int):
  logger.info(
      "Keep-alive task started for %s every %ss", url, interval_seconds
  )
  await asyncio.sleep(30)
  timeout = ClientTimeout(total=8)
  async with ClientSession(timeout=timeout) as session:
    while True:
      try:
        async with session.get(url) as resp:
          logger.info("Keep-alive ping %s -> HTTP %s", url, resp.status)
      except Exception as e:
        logger.warning("Keep-alive ping skipped/failed for %s: %s", url, e)
      await asyncio.sleep(interval_seconds)


async def main():
  if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
    raise RuntimeError(
        "BOT_TOKEN is missing! Set BOT_TOKEN env var or FALLBACK_BOT_TOKEN."
    )

  await run_web_server()

  tg_app = ApplicationBuilder().token(BOT_TOKEN).build()
  tg_app.add_handler(CommandHandler("start", start_command))
  tg_app.add_handler(
      MessageHandler(
          (filters.TEXT | filters.PHOTO) & ~filters.COMMAND,
          handle_message,
      )
  )

  await tg_app.initialize()
  await tg_app.start()
  await tg_app.updater.start_polling(drop_pending_updates=True)
  logger.info("Telegram Bot polling started using API: %s", CHECK_API_URL)

  asyncio.create_task(keepalive_loop(KEEPALIVE_URL, KEEPALIVE_INTERVAL_SECONDS))

  while True:
    await asyncio.sleep(3600)


if __name__ == "__main__":
  asyncio.run(main())
