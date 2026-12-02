import asyncio
import logging
import os
import re
import time
from urllib.parse import urlparse
from aiohttp import web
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
