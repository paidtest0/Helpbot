
import asyncio
import base64
import html
import json
import logging
import os
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote_plus
import httpx
from pymongo import MongoClient
from telegram import (
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    MessageOriginChannel,
    MessageOriginUser,
    Update,
)
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import BadRequest, Conflict, NetworkError, RetryAfter
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("UltimateHumanBot")

# ================= ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
OWNER_ID = int(os.environ["OWNER_ID"].strip())
MONGO_URI = os.environ["MONGO_URI"].strip()
PORT = int(os.environ.get("PORT", 8000))
ENV_GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
# =========================================================

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
DEFAULT_PAID_MSG = (
    "💎 <b>High Quality (HD / 720p / 1080p / 4K)</b> मूवीज़ हमारे <b>Paid Membership</b> में उपलब्ध हैं!\n"
    "कृपया हाई-क्वालिटी के लिए हमारे <b>Admin</b> से संपर्क करें।"
)

MUTE_PERMS = ChatPermissions(can_send_messages=False)
UNMUTE_PERMS = ChatPermissions(
    can_send_messages=True, can_send_audios=True, can_send_documents=True,
    can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
    can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
    can_add_web_page_previews=True,
)

# Same v2 Database - Old Data 100% Safe
main_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
main_db = main_client["movie_search_bot_v2"]
bot_cfg_col = main_db["bot_config"]
auth_users_col = main_db["authorized_users"]
user_dbs_col = main_db["user_dbs"]
group_routes_col = main_db["group_routes"]
channel_routes_col = main_db["channel_routes"]
dm_users_col = main_db["dm_users"]
delete_queue_col = main_db["delete_queue"]

db_clients = {OWNER_ID: main_client}
user_input_state = {}
import_states = {}
index_states = {}
flood_tracker = {}
spam_msg_tracker = {}
chat_memory = {}  # (chat_id, user_id) -> list of short recent messages

# ================= DICTIONARIES & REGEX =================
GREETING_WORDS = {"hi", "hii", "hiii", "hello", "helo", "hey", "namaste", "namaskar", "good", "morning", "night", "evening", "afternoon", "kaise", "kaisa", "haal", "hal", "wassup", "sup", "hlo"}
CASUAL_WORDS = {"ok", "okay", "hmm", "hm", "yes", "no", "haa", "haan", "ji", "acha", "achha", "thik", "theek", "fine", "sahi"}
THANKS_WORDS = {"thanks", "thank", "thnx", "tq", "tqs", "shukriya", "dhanyawad", "mast", "nice", "awesome", "badhiya", "op", "love"}
AUDIO_KEYWORDS = {"awaz", "aawaz", "avaaz", "voice", "sound", "audio", "volume", "sunai", "mute", "language", "bhasha", "track", "dual"}
VIDEO_KEYWORDS = {"chal", "play", "player", "video", "buffering", "buffer", "ruk", "black", "corrupt", "format", "vlc", "mx", "chalti", "chl"}
DOWNLOAD_KEYWORDS = {"download", "kaise", "open", "khul", "problem", "error", "kaam", "issue", "join"}
HURRY_KEYWORDS = {"jaldi", "fast", "kab", "late", "wait", "waiting", "aayegi", "aayega", "abhi", "kitna"}
QUALITY_KEYWORDS = {"hd", "720", "720p", "1080", "1080p", "4k", "2k", "uhd", "bluray", "quality", "print", "fhd", "fullhd"}
SUGGEST_KEYWORDS = {"batao", "btao", "suggest", "achhi", "acchi", "best", "konsi", "kaunsi"}

REQUEST_FILLERS = {
    "bhai", "bro", "bhaiya", "yaar", "yrr", "yr", "dost", "sir", "ji", "admin", "owner", "bot",
    "please", "pls", "plz", "plzz", "plzzz", "kindly", "help", "movie", "movies", "film", "films",
    "cinema", "picture", "pic", "series", "webseries", "web", "do", "de", "dedo", "dijiye", "dena",
    "bhejo", "bhej", "send", "upload", "add", "daalo", "dalo", "diye", "chahiye", "chiye", "cahiye",
    "chaie", "chahie", "mujhe", "mujhko", "hame", "humko", "koi", "ek", "me", "mein", "main", "m",
    "ke", "ka", "ki", "ko", "se", "pe", "par", "aur", "or", "ya", "wo", "woh", "ye", "yeh", "hai",
    "hain", "ho", "h", "na", "kya", "kaise", "aise", "vaise", "waisi", "aisi", "jaisa", "jaise",
    "karo", "krdo", "kardo", "kar", "kr", "jaldi", "fast", "abhi", "turant", "link", "links",
    "wala", "wali", "wale", "batao", "btao", "milegi", "milega", "mil", "skti", "sakti", "sakta",
    "kuch", "kuchh", "sab", "nahi", "nhi", "aa", "rhi", "rahi", "raha", "rha", "diya", "bhi", "to", "iss", "is", "poster"
}
EXTRA_LANG_QUALITY = {
    "hindi", "hindie", "hind", "dubbed", "dub", "dual", "audio", "english", "eng", "south",
    "tamil", "telugu", "malayalam", "kannada", "punjabi", "bhojpuri", "marathi", "hd", "full",
    "480p", "720p", "720", "1080p", "1080", "4k", "2k", "uhd", "cam", "hdcam", "print", "original", "part", "quality", "fhd", "fullhd", "bluray"
}
BAD_WORDS = {
    "madarchod", "bhenchod", "behenchod", "bhosdike", "bhosdi", "chutiya", "chutiye",
    "gandu", "randi", "harami", "kamina", "kamine", "chut", "lund", "lauda", "lawda",
    "mc", "bc", "mkc", "bkl", "fuck", "fucker", "fucking", "bitch", "asshole",
    "dick", "pussy", "porn", "pornhub", "xxx", "xnxx", "xvideos", "brazzers", "nude", "nudes"
}
BAD_WORD_REGEX = re.compile(r"\b(" + "|".join(re.escape(w) for w in BAD_WORDS) + r")\b", flags=re.IGNORECASE)
URL_REGEX = re.compile(r"(https?://\S+|t\.me/\S+|telegram\.me/\S+|telegram\.dog/\S+|wa\.me/\S+|bit\.ly/\S+|www\.\S+)", flags=re.IGNORECASE)

TIME_KEYS = {
    "del_found": ("🎬 Movie Result", 300),
    "del_nf": ("😔 Not-Found", 120),
    "del_notice": ("📢 New Movie Notice", 300),
    "del_chat": ("🤖 AI / Smart Chat", 45),
    "del_warn": ("⚠️ Warnings / ForceSub", 60),
    "del_wait": ("🎉 Waitlist Tag Notice", 0),  # 0 = Jab tak user dekh na le
}


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Ultimate Human Movie Bot is Alive!")
    def log_message(self, format, *args):
        return


def start_health_server():
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()


# ================= CORE HELPERS =================
def get_global_cfg():
    doc = bot_cfg_col.find_one({"_id": "global"}) or {}
    return {
        "update_channel_id": doc.get("update_channel_id"),
        "update_channel_link": doc.get("update_channel_link", ""),
        "auth_mode": doc.get("auth_mode", True),
        "gemini_key": doc.get("gemini_key", "") or ENV_GEMINI_KEY,
        "gemini_model": doc.get("gemini_model", "gemini-3.8-flash"),
    }


def get_tenant_db(tenant_owner_id: int):
    if tenant_owner_id == OWNER_ID:
        return main_db
    client = db_clients.get(tenant_owner_id)
    if client is not None:
        return client["movie_search_bot_user"]
    doc = user_dbs_col.find_one({"_id": tenant_owner_id})
    if not doc or not doc.get("mongo_uri"):
        return None
    try:
        client = MongoClient(doc["mongo_uri"], serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
        db_clients[tenant_owner_id] = client
        return client["movie_search_bot_user"]
    except Exception:
        return None


def test_mongo_sync(uri: str):
    c = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
    c.admin.command("ping")
    return c


def is_user_authorized(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    if not get_global_cfg()["auth_mode"]:
        return True
    return auth_users_col.find_one({"_id": user_id}) is not None


def get_del_time(cfg: dict, key: str) -> int:
    if key == "del_wait":
        v = cfg.get("del_wait")
        return 0 if v is None else int(v)
    if key == "del_nf" and not cfg.get("del_notfound", True):
        return 0
    v = cfg.get(key)
    if v is not None:
        return int(v)
    leg = cfg.get("delete_time")
    if leg is not None:
        return int(leg)
    return TIME_KEYS[key][1]


def format_seconds(sec) -> str:
    sec = int(sec or 0)
    if sec <= 0: return "बंद (OFF)"
    if sec < 60: return f"{sec} सेकंड"
    if sec < 3600:
        m, r = divmod(sec, 60)
        return f"{m} मिनट" + (f" {r} सेकंड" if r else "")
    h, r = divmod(sec, 3600)
    return f"{h} घंटे" + (f" {r // 60} मिनट" if r // 60 else "")


def parse_time_arg(arg: str) -> int:
    arg = arg.strip().lower()
    if arg.endswith("s"): return int(arg[:-1])
    if arg.endswith("m"): return int(arg[:-1]) * 60
    if arg.endswith("h"): return int(arg[:-1]) * 3600
    return int(arg)


def get_post_link(chat, msg_id: int) -> str:
    if getattr(chat, "username", None):
        return f"https://t.me/{chat.username}/{msg_id}"
    return f"https://t.me/c/{str(chat.id).replace('-100', '', 1)}/{msg_id}"


def extract_post_text(post) -> str:
    text = (post.text or post.caption or "").strip()
    fn = ""
    if post.document and post.document.file_name: fn = post.document.file_name.strip()
    elif post.video and post.video.file_name: fn = post.video.file_name.strip()
    if text and fn and fn.lower() not in text.lower():
        return f"{text}\n{fn}"
    return text or fn


async def _delete_task(bot, chat_id: int, message_ids: list[int], delay: int):
    await asyncio.sleep(delay)
    for mid in message_ids:
        try: await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception: pass
        try: delete_queue_col.delete_one({"_id": f"{chat_id}:{mid}"})
        except Exception: pass


def schedule_delete(bot, chat_id: int, message_ids: list[int], delay: int):
    if delay <= 0 or not message_ids:
        return
    delete_at = time.time() + delay
    for mid in message_ids:
        try: delete_queue_col.update_one({"_id": f"{chat_id}:{mid}"}, {"$set": {"chat_id": chat_id, "msg_id": mid, "delete_at": delete_at}}, upsert=True)
        except Exception: pass
    asyncio.create_task(_delete_task(bot, chat_id, message_ids, delay))


async def safe_edit(target, text: str, markup=None):
    try:
        await target.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        await target.chat.send_message(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


async def is_user_joined(bot, channel_id: int, user_id: int) -> bool:
    if not channel_id: return True
    try:
        m = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        return m.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception: return True


async def is_chat_admin(bot, chat_id: int, user_id: int, sender_chat=None) -> bool:
    if user_id == OWNER_ID: return True
    if user_id == 1087968824 or (sender_chat and sender_chat.id == chat_id): return True
    try:
        m = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception: return False


def smart_search(tdb, source_ids: list[int], query: str, limit: int = 8):
    if tdb is None: return []
    clean_q = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    words = [w for w in clean_q.split() if len(w) >= 1][:7]
    if not words: return []
    q_filter = {"channel_id": {"$in": source_ids}, "$and": [{"title": {"$regex": re.escape(w), "$options": "i"}} for w in words]}
    return list(tdb["posts"].find(q_filter).sort("msg_id", -1).limit(limit))


# ================= GEMINI AI (2026 ACTIVE FREE MODELS) =================
async def get_google_suggestions(query: str) -> list[str]:
    try:
        async with httpx.AsyncClient(timeout=3.5) as client:
            resp = await client.get(f"https://suggestqueries.google.com/complete/search?client=firefox&q={quote_plus(query)}", headers={"User-Agent": "Mozilla/5.0"})
            data = resp.json()
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
                return [str(s).strip() for s in data[1] if str(s).strip().lower() != query.lower()][:3]
    except Exception: pass
    return []


async def _call_gemini(contents: list, system_instruction: str = "", max_tokens: int = 1000) -> dict | None:
    g_cfg = get_global_cfg()
    api_key = g_cfg.get("gemini_key", "").strip()
    if not api_key:
        return None
    models_to_try = [
        g_cfg.get("gemini_model", "gemini-3.8-flash"),
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-4-hydrogen",
        "gemini-2.5-flash",
    ]
    payload = {"contents": contents, "generationConfig": {"temperature": 0.6, "maxOutputTokens": max_tokens}}
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    last_err = ""
    async with httpx.AsyncClient(timeout=12.0) as client:
        for model in dict.fromkeys(models_to_try):
            try:
                resp = await client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", headers=headers, json=payload)
                if resp.status_code == 404:
                    last_err = f"404 {model}"
                    continue
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:180]}"
                    logger.warning("Gemini %s failed: %s", model, last_err)
                    return {"error": last_err}
                data = resp.json()
                if data.get("promptFeedback", {}).get("blockReason") in ("SEXUALLY_EXPLICIT", "SAFETY", "PROHIBITED_CONTENT"):
                    return {"blocked_safety": True, "text": "", "model": model}
                cands = data.get("candidates", [])
                if not cands:
                    continue
                if cands[0].get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT"):
                    return {"blocked_safety": True, "text": "", "model": model}
                raw = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", [])).strip()
                if model != g_cfg.get("gemini_model"):
                    bot_cfg_col.update_one({"_id": "global"}, {"$set": {"gemini_model": model}}, upsert=True)
                return {"blocked_safety": False, "text": raw, "model": model}
            except Exception as e:
                last_err = str(e)
    return {"error": last_err} if last_err else None


def _parse_json_safe(raw: str) -> dict | None:
    if not raw: return None
    cleaned = re.sub(r"^```json\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    try: return json.loads(m.group(0) if m else cleaned)
    except Exception: return None


async def analyze_photo_with_ai(bot, photo_file_id: str) -> dict:
    if not get_global_cfg().get("gemini_key"):
        return {"is_nsfw": False, "movie_name": ""}
    try:
        tg_file = await bot.get_file(photo_file_id)
        b64_img = base64.b64encode(bytes(await tg_file.download_as_bytearray())).decode("utf-8")
    except Exception:
        return {"is_nsfw": False, "movie_name": ""}

    prompt = 'Analyze image & reply ONLY JSON: {"is_nsfw": true/false, "movie_name": "movie/series title if poster/screenshot else empty"}'
    res = await _call_gemini([{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": b64_img}}, {"text": prompt}]}], max_tokens=500)
    if not res or res.get("error"):
        return {"is_nsfw": False, "movie_name": ""}
    if res.get("blocked_safety"):
        return {"is_nsfw": True, "movie_name": ""}
    parsed = _parse_json_safe(res.get("text", ""))
    return {"is_nsfw": bool(parsed.get("is_nsfw", False)), "movie_name": str(parsed.get("movie_name") or "").strip()} if parsed else {"is_nsfw": False, "movie_name": ""}


async def ai_human_assistant(chat_id: int, user_id: int, query: str, user_name: str, cfg: dict) -> dict | None:
    if not get_global_cfg().get("gemini_key"):
        return None

    paid_info = str(cfg.get("paid_msg") or "").strip() or "HD/720p/1080p/4K Paid Membership mein available hai (Admin se request karein)."
    mem_key = (chat_id, user_id)
    history = chat_memory.get(mem_key, [])
    hist_txt = "\n".join(history[-4:])

    sys_prompt = (
        "You are a warm, witty, friendly human-like Indian Telegram Movie Group Assistant. "
        "Talk naturally in Hinglish/Hindi like a real helpful friend (2-3 crisp lines max, varied tone, never robotic). "
        "Help with: movie requests, suggesting movies, explaining audio/video fixes (MX Player / VLC Player / Audio Track -> Hindi), "
        f"download steps (Join Main Channel first then click movie button), and Paid Membership info: {paid_info}. "
        "Output ONLY valid JSON:\n"
        '{"type": "movie_guess" | "nsfw_or_abuse" | "chat", "movie_query": "clean English movie/series title if user asked/described a specific movie or sequel, else empty", "reply": "your natural human-like Hinglish/Hindi reply"}'
    )
    user_msg = f"Recent chat:\n{hist_txt}\n\nNow '{user_name}' says: {query}" if hist_txt else f"'{user_name}' says in group: {query}"
    res = await _call_gemini([{"parts": [{"text": user_msg}]}], system_instruction=sys_prompt, max_tokens=1000)

    if not res or res.get("error"):
        return None
    if res.get("blocked_safety"):
        return {"type": "nsfw_or_abuse", "movie_query": "", "reply": ""}

    raw_text = res.get("text", "")
    parsed = _parse_json_safe(raw_text)
    if parsed and parsed.get("reply"):
        out = {"type": str(parsed.get("type", "chat")), "movie_query": str(parsed.get("movie_query") or "").strip(), "reply": str(parsed.get("reply") or "").strip()}
    elif raw_text:
        out = {"type": "chat", "movie_query": "", "reply": raw_text[:350]}
    else:
        return None

    history.append(f"User: {query[:80]}")
    history.append(f"Bot: {out['reply'][:100]}")
    chat_memory[mem_key] = history[-6:]
    return out


# ================= BUILT-IN HINGLISH FALLBACK =================
def get_paid_text(group_cfg: dict) -> str:
    custom = str(group_cfg.get("paid_msg") or "").strip()
    return html.escape(custom) if custom else DEFAULT_PAID_MSG


def extract_clean_candidates(query: str):
    clean_words = re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split()
    core_words = [w for w in clean_words if w not in REQUEST_FILLERS]
    non_lang_words = [w for w in core_words if w not in EXTRA_LANG_QUALITY]
    return clean_words, core_words, non_lang_words


def check_conversational_reply(query: str, uname: str, cfg: dict):
    clean_words, _, non_lang_words = extract_clean_candidates(query)
    if not clean_words: return None, None, False
    word_set = set(clean_words)

    if len(clean_words) <= 4 and (word_set & THANKS_WORDS) and all(w in (THANKS_WORDS | REQUEST_FILLERS | GREETING_WORDS | CASUAL_WORDS) for w in clean_words):
        return random.choice([f"😊 स्वागत है <b>{uname}</b>! कोई और Movie/Series चाहिए तो नाम लिखें।", f"🙌 मोस्ट वेलकम <b>{uname}</b>! एन्जॉय कीजिए।"]), None, True
    if len(clean_words) <= 4 and all(w in (GREETING_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & GREETING_WORDS):
        return random.choice([f"👋 नमस्ते <b>{uname}</b>! बताइए आज कौन-सी Movie देखनी है?", f"😊 हेलो <b>{uname}</b>! Movie का नाम + Year लिख दीजिए!"]), None, True
    if len(clean_words) <= 3 and all(w in (CASUAL_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & CASUAL_WORDS):
        return random.choice([f"👍 जी <b>{uname}</b>! कोई मूवी चाहिए तो बस नाम लिखें।", f"🎬 ठीक है <b>{uname}</b>!"]), None, True
    if word_set & AUDIO_KEYWORDS:
        return f"🎧 <b>{uname}</b>, आवाज़/भाषा की दिक्कत के लिए फ़ाइल को <b>MX Player</b> या <b>VLC Player</b> में चलाएं और Audio (🎵) बटन से <b>Hindi</b> चुनें!", None, False
    if (word_set & VIDEO_KEYWORDS) and (word_set & {"nahi", "nhi", "problem", "issue", "error", "kaise", "play", "vlc", "mx", "ruk", "black", "corrupt"}):
        return f"▶️ <b>{uname}</b>, फ़ाइल पूरा डाउनलोड करके <b>VLC Player</b> या <b>MX Player</b> में चलाएं—बिल्कुल स्मूथ चलेगी!", None, False
    if (word_set & DOWNLOAD_KEYWORDS) and len(non_lang_words) <= 2:
        return f"📥 <b>{uname}</b>, पहले <b>Main Channel</b> Join करें, फिर Movie बटन पर क्लिक करके चैनल से डाउनलोड कर लें!", "channel", False
    if (word_set & QUALITY_KEYWORDS) and len(non_lang_words) == 0:
        return f"👋 <b>{uname}</b>,\n\n{get_paid_text(cfg)}", None, False
    if (word_set & HURRY_KEYWORDS) and len(non_lang_words) <= 1:
        return random.choice([f"⏳ थोड़ा इंतज़ार करें <b>{uname}</b>! Admins फाइल अपलोड कर रहे हैं—आते ही ग्रुप में नोटिस मिल जाएगा।", f"🚀 बस कुछ देर रुकिए <b>{uname}</b>, अपलोड होते ही आपको Tag कर दिया जाएगा!"]), None, False
    if (word_set & SUGGEST_KEYWORDS) and len(non_lang_words) <= 1:
        return f"🎬 <b>{uname}</b>, हमारे चैनल पर रोज़ नई Movies आती हैं—नीचे चैनल खोलकर देख लें या किसी मूवी का नाम लिखें!", "channel", False
    return None, None, False


# ================= MODERATION, WAITLIST, TRENDING & VIPS =================
def is_night_locked(cfg: dict) -> bool:
    if not cfg.get("night_mode", False): return False
    now_ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    return 0 <= now_ist.hour < 6


def detect_violation(msg, bot_username: str = "") -> str | None:
    text = (msg.text or msg.caption or "").strip()
    if msg.forward_origin is not None: return "Forwarded Spam / Promotion"
    if text and URL_REGEX.search(text): return "External Link / Spam URL"
    for ent_list in (msg.entities or [], msg.caption_entities or []):
        for ent in ent_list:
            if ent.type in ("url", "text_link"): return "Hidden Link / Spam URL"
            if ent.type == "mention" and text:
                m_txt = text[ent.offset: ent.offset + ent.length].lower()
                if bot_username and m_txt == f"@{bot_username.lower()}": continue
                if any(k in m_txt for k in ("channel", "movie", "bot", "official", "backup", "join")):
                    return f"Channel Promotion ({m_txt})"
    if text and BAD_WORD_REGEX.search(text): return "गाली / अश्लील भाषा"
    uid = msg.from_user.id if msg.from_user else 0
    if uid and uid != 1087968824:
        now, key = time.time(), (msg.chat_id, uid)
        ts_list = [t for t in flood_tracker.get(key, []) if now - t < 6.0] + [now]
        flood_tracker[key] = ts_list
        if len(ts_list) >= 5:
            flood_tracker[key] = []
            return "Flood Spam"
        if text:
            prev = spam_msg_tracker.get(key)
            if prev and prev["text"] == text.lower() and (now - prev["ts"] < 20.0):
                prev["count"] += 1; prev["ts"] = now
                if prev["count"] >= 3:
                    spam_msg_tracker.pop(key, None)
                    return "Repeat Spam"
            else:
                spam_msg_tracker[key] = {"text": text.lower(), "count": 1, "ts": now}
    return None


async def punish_and_alert(bot, msg, cfg: dict, reason: str):
    chat_id, user = msg.chat_id, msg.from_user
    uid = user.id if user else 0
    uname = html.escape((user.first_name or "User") if user else "User")
    preview = (msg.text or msg.caption or "[Photo / Media]")[:150]
    try: await msg.delete()
    except Exception: pass
    if not uid or uid == 1087968824: return

    muted_ok = False
    try:
        await bot.restrict_chat_member(chat_id=chat_id, user_id=uid, permissions=MUTE_PERMS, until_date=datetime.now(timezone.utc) + timedelta(minutes=10))
        muted_ok = True
    except Exception: pass

    warn_del = get_del_time(cfg, "del_warn") or 15
    try:
        warn = await bot.send_message(chat_id, f"🚫 <b>{uname}</b>, आपका मैसेज हटा दिया गया!\n📌 कारण: <b>{html.escape(reason)}</b>\n{'🔇 <b>10 मिनट Mute</b>' if muted_ok else ''}", parse_mode=ParseMode.HTML)
        schedule_delete(bot, chat_id, [warn.message_id], min(warn_del, 20))
    except Exception: pass

    admins = cfg.get("admins") or ([{"user_id": cfg["owner_id"], "name": "Admin"}] if cfg.get("owner_id") else [])
    dm_txt = (
        f"🚨 <b>Security Alert</b>\n👥 ग्रुप: {html.escape(str(cfg.get('title') or 'Group'))}\n"
        f"👤 यूज़र: <a href='tg://user?id={uid}'>{uname}</a> (<code>{uid}</code>)\n⚠️ कारण: {html.escape(reason)}\n"
        f"🛡️ एक्शन: {'Delete + 10m Mute' if muted_ok else 'Deleted'}\n💬 <code>{html.escape(preview)}</code>"
    )
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔓 Unmute करें", callback_data=f"mod:unmute:{chat_id}:{uid}"), InlineKeyboardButton("🚫 Ban करें", callback_data=f"mod:ban:{chat_id}:{uid}")]])
    for adm in admins:
        try: await bot.send_message(adm["user_id"], dm_txt, reply_markup=markup, parse_mode=ParseMode.HTML)
        except Exception: pass


def log_trending_request(tdb, channel_id: int, query: str):
    if tdb is None or not query: return
    norm = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    if len(norm) >= 3:
        tdb["trending"].update_one({"_id": f"{channel_id}:{norm}"}, {"$set": {"channel_id": channel_id, "query": query.strip()[:60], "last_at": time.time()}, "$inc": {"count": 1}}, upsert=True)


def add_to_waitlist(tdb, group_id: int, channel_id: int, user_id: int, first_name: str, query: str):
    if tdb is None or not user_id or user_id == 1087968824: return
    words = [w for w in re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split() if len(w) >= 2][:6]
    if words:
        tdb["waitlist"].update_one(
            {"_id": f"{group_id}:{user_id}:{'_'.join(words)}"},
            {"$set": {"group_id": group_id, "channel_id": channel_id, "user_id": user_id, "first_name": first_name or "User", "query": query.strip()[:60], "words": words, "created_at": time.time()}},
            upsert=True,
        )


async def notify_waitlist_on_upload(bot, tdb, group_id: int, channel_id: int, post_title: str, post_link: str):
    if tdb is None: return [], []
    title_low = re.sub(r"[^\w\s]|_", " ", post_title.lower())
    mentions, waiter_uids = [], []
    for item in list(tdb["waitlist"].find({"group_id": group_id, "channel_id": channel_id})):
        words = item.get("words") or []
        if words and all(w in title_low for w in words):
            uid, uname = item["user_id"], html.escape(item.get("first_name") or "User")
            mentions.append(f"<a href='tg://user?id={uid}'>{uname}</a>")
            waiter_uids.append(uid)
            try:
                await bot.send_message(
                    uid,
                    f"🎉 <b>खुशखबरी {uname}!</b>\nआपने जो <b>'{html.escape(item['query'])}'</b> मांगी थी, वह चैनल में <b>Upload</b> हो चुकी है! 👇",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=post_link)]]),
                    parse_mode=ParseMode.HTML,
                )
            except Exception: pass
            tdb["waitlist"].delete_one({"_id": item["_id"]})
    return mentions, list(set(waiter_uids))


def get_active_vips(tdb, group_id: int) -> list:
    if tdb is None: return []
    return list(tdb["vips"].find({"group_id": group_id, "expires_at": {"$gt": time.time()}}).sort("expires_at", 1))


# ================= BUTTON PANELS =================
def build_main_menu(user_id: int, user_name: str):
    has_db = (user_id == OWNER_ID) or (user_dbs_col.find_one({"_id": user_id}) is not None)
    my_groups = list(group_routes_col.find({} if user_id == OWNER_ID else {"owner_id": user_id}))
    text = (
        f"👋 नमस्ते <b>{html.escape(user_name)}</b>!\n\n"
        f"🎛️ <b>A-to-Z Pro Bot Control Panel</b>\n"
        f"• स्टेटस: <b>{'👑 Bot Owner' if user_id == OWNER_ID else '✅ Approved User'}</b>\n"
        f"• Database: <b>{'✅ Connected' if has_db else '❌ सेट नहीं है'}</b>\n"
        f"• जुड़े हुए Groups: <b>{len(my_groups)}</b>\n\n👇 नीचे दिए गए बटन से सब कुछ कंट्रोल करें:"
    )
    buttons = []
    if user_id == OWNER_ID: buttons.append([InlineKeyboardButton("👑 Owner Control Panel", callback_data="own:menu")])
    buttons.append([InlineKeyboardButton(f"⚙️ My Group Settings ({len(my_groups)})", callback_data="dm:groups")])
    if user_id != OWNER_ID: buttons.append([InlineKeyboardButton("🗄️ Set / Change My Database", callback_data="dm:setdb")])
    buttons.append([InlineKeyboardButton("➕ Connect Group", callback_data="dm:connecthelp"), InlineKeyboardButton("📖 Guide / Help", callback_data="dm:guide")])
    return text, InlineKeyboardMarkup(buttons)


def build_group_panel(tdb, cfg: dict):
    gid, cid = cfg["_id"], cfg["channel_id"]
    ch_posts = tdb["posts"].count_documents({"channel_id": cid}) if tdb is not None else 0
    grp_posts = tdb["posts"].count_documents({"channel_id": gid}) if tdb is not None else 0
    fsub_on = bool(cfg.get("force_sub", False)) and bool(cfg.get("channel_link"))
    del_nf = bool(cfg.get("del_notfound", True))
    notice_on = bool(cfg.get("notice_on", True))
    smart_talk = bool(cfg.get("smart_talk", True))
    anti_spam = bool(cfg.get("anti_spam", True))
    nsfw_guard = bool(cfg.get("nsfw_guard", True))
    captcha_on = bool(cfg.get("captcha_on", False))
    night_mode = bool(cfg.get("night_mode", False))
    adm_cnt = len(cfg.get("admins") or [])
    vip_cnt = len(get_active_vips(tdb, gid)) if tdb is not None else 0

    text = (
        f"⚙️ <b>Group Settings: {html.escape(str(cfg.get('title') or 'Group'))}</b>\n\n"
        f"🆔 Group: <code>{gid}</code> | 📢 Channel: <code>{cid}</code>\n"
        f"🎬 Channel Movies: <b>{ch_posts}</b> | 💬 Group Media: <b>{grp_posts}</b>\n"
        f"🔒 Force-Join: <b>{'ON ✅' if fsub_on else 'OFF ❌'}</b> | 🗑️ Not-Found Del: <b>{'ON ✅' if del_nf else 'OFF ❌'}</b>\n"
        f"📢 Notice: <b>{'ON ✅' if notice_on else 'OFF ❌'}</b> | 🤖 Smart AI: <b>{'ON ✅' if smart_talk else 'OFF ❌'}</b>\n"
        f"🛡️ Anti-Spam: <b>{'ON ✅' if anti_spam else 'OFF ❌'}</b> | 🔞 Photo Guard: <b>{'ON ✅' if nsfw_guard else 'OFF ❌'}</b>\n"
        f"🧩 Captcha: <b>{'ON ✅' if captcha_on else 'OFF ❌'}</b> | 🌙 Night Mode: <b>{'ON ✅' if night_mode else 'OFF ❌'}</b>\n"
        f"⏱️ Times -> Result: <b>{format_seconds(get_del_time(cfg, 'del_found'))}</b> | Waitlist: <b>{'जब तक देखे न' if get_del_time(cfg, 'del_wait') == 0 else format_seconds(get_del_time(cfg, 'del_wait'))}</b>"
    )
    buttons = [
        [InlineKeyboardButton("⏱️ Auto-Delete Settings (6 Times)", callback_data=f"gset:dtmenu:{gid}")],
        [InlineKeyboardButton(f"🔒 Force-Join: {'ON' if cfg.get('force_sub') else 'OFF'}", callback_data=f"gtog:fsub:{gid}"), InlineKeyboardButton("🔗 Channel Join Link", callback_data=f"gset:link:{gid}")],
        [InlineKeyboardButton(f"🗑️ Not-Found Del: {'ON' if del_nf else 'OFF'}", callback_data=f"gtog:nf:{gid}"), InlineKeyboardButton(f"📢 Movie Notice: {'ON' if notice_on else 'OFF'}", callback_data=f"gtog:not:{gid}")],
        [InlineKeyboardButton(f"🤖 Smart AI Talk: {'ON' if smart_talk else 'OFF'}", callback_data=f"gtog:talk:{gid}"), InlineKeyboardButton(f"🛡️ Anti-Spam: {'ON' if anti_spam else 'OFF'}", callback_data=f"gtog:spam:{gid}")],
        [InlineKeyboardButton(f"🔞 Photo Guard: {'ON' if nsfw_guard else 'OFF'}", callback_data=f"gtog:nsfw:{gid}"), InlineKeyboardButton(f"🧩 Captcha: {'ON' if captcha_on else 'OFF'}", callback_data=f"gtog:cap:{gid}")],
        [InlineKeyboardButton(f"🌙 Night Mode: {'ON' if night_mode else 'OFF'}", callback_data=f"gtog:night:{gid}"), InlineKeyboardButton("💎 Paid Membership", callback_data=f"gset:paid:{gid}")],
        [InlineKeyboardButton(f"👑 VIP Expiry ({vip_cnt})", callback_data=f"gvip:list:{gid}"), InlineKeyboardButton("📈 Trending Movies", callback_data=f"gtrend:list:{gid}")],
        [InlineKeyboardButton("📣 Set Ad / Promo", callback_data=f"gset:ad:{gid}"), InlineKeyboardButton(f"👮 Admins ({adm_cnt})", callback_data=f"gadm:list:{gid}")],
        [InlineKeyboardButton("📥 Index Channel", callback_data=f"gidx:ask:{gid}"), InlineKeyboardButton("📂 Index Group Media", callback_data=f"gidx:gask:{gid}")],
        [InlineKeyboardButton("🔄 Refresh", callback_data=f"grp:{gid}"), InlineKeyboardButton("🔌 Disconnect", callback_data=f"gdis:ask:{gid}")],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")],
    ]
    return text, InlineKeyboardMarkup(buttons)


def build_time_menu(cfg: dict):
    gid = cfg["_id"]
    txt = "⏱️ <b>हर चीज़ का अलग Auto-Delete Time सेट करें:</b>\n\n"
    btns = []
    for k, (label, _) in TIME_KEYS.items():
        cur = get_del_time(cfg, k)
        val_txt = "जब तक देखे न (OFF)" if (k == "del_wait" and cur == 0) else format_seconds(cur)
        txt += f"• {label}: <b>{val_txt}</b>\n"
        btns.append([InlineKeyboardButton(f"{label}: {val_txt}", callback_data=f"gset:dt:{k}:{gid}")])
    btns.append([InlineKeyboardButton("⬅️ Group Settings", callback_data=f"grp:{gid}")])
    return txt, InlineKeyboardMarkup(btns)


def build_owner_panel():
    g_cfg = get_global_cfg()
    auth_on = g_cfg.get("auth_mode", True)
    text = (
        f"👑 <b>Owner Control Panel</b>\n\n"
        f"🔐 <b>Permission Lock:</b> {'ON ✅' if auth_on else 'OFF ❌'}\n"
        f"🤖 <b>Human AI (Gemini):</b> {'Connected ✅ (' + g_cfg.get('gemini_model', '') + ')' if g_cfg.get('gemini_key') else 'Not Set ❌'}\n"
        f"📢 <b>Update Channel:</b> <code>{g_cfg.get('update_channel_id') or 'सेट नहीं'}</code>\n"
        f"🔗 <b>Update Link:</b> {html.escape(str(g_cfg.get('update_channel_link') or 'सेट नहीं'))}\n\n"
        f"📊 <b>Stats:</b> Groups: <b>{group_routes_col.count_documents({})}</b> | DM Users: <b>{dm_users_col.count_documents({})}</b> | Posts: <b>{main_db['posts'].count_documents({})}</b>"
    )
    buttons = [
        [InlineKeyboardButton(f"🔐 Permission Lock: {'ON ✅' if auth_on else 'OFF ❌'}", callback_data="own:togauth")],
        [InlineKeyboardButton("✅ Allow User", callback_data="own:allow"), InlineKeyboardButton("❌ Remove User", callback_data="own:disallow")],
        [InlineKeyboardButton("👥 Allowed Users List", callback_data="own:list")],
        [InlineKeyboardButton("🤖 Set Gemini AI Key", callback_data="own:setai"), InlineKeyboardButton("🧪 Test AI Key", callback_data="own:testai")],
        [InlineKeyboardButton("🗑️ Clear AI Key", callback_data="own:clrai"), InlineKeyboardButton("📢 Set Update Channel", callback_data="own:setupd")],
        [InlineKeyboardButton("🗑️ Clear Update", callback_data="own:clrupd"), InlineKeyboardButton("📣 Broadcast All", callback_data="own:bcast")],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")],
    ]
    return text, InlineKeyboardMarkup(buttons)


def build_admins_panel(cfg: dict):
    gid, admins = cfg["_id"], cfg.get("admins") or []
    txt = "👮 <b>DM Alert Admins:</b>\n<i>(हर Admin को एक बार बॉट में /start दबाना ज़रूरी है।)</i>\n\n"
    btns = [[InlineKeyboardButton("➕ नया Admin जोड़ें", callback_data=f"gadm:add:{gid}")]]
    for a in admins:
        aname = str(a.get("name") or "Admin")
        txt += f"• {html.escape(aname)} — <code>{a['user_id']}</code>\n"
        btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {aname[:20]}", callback_data=f"gadm:del:{a['user_id']}:{gid}")])
    if not admins: txt += "कोई Admin नहीं जुड़ा।"
    btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
    return txt, InlineKeyboardMarkup(btns)


def build_trending_panel(tdb, cfg: dict):
    gid, cid = cfg["_id"], cfg["channel_id"]
    top = list(tdb["trending"].find({"channel_id": cid}).sort("count", -1).limit(10)) if tdb is not None else []
    txt = "📈 <b>Top 10 Trending Movies:</b>\n\n" + ("\n".join([f"{i}. <b>{html.escape(x.get('query', ''))}</b> — 🔥 <b>{x.get('count', 1)}</b>" for i, x in enumerate(top, 1)]) if top else "कोई रिकॉर्ड नहीं।")
    return txt, InlineKeyboardMarkup([[InlineKeyboardButton("🗑️ Reset", callback_data=f"gtrend:clr:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]])


def build_vip_panel(tdb, cfg: dict):
    gid, vips = cfg["_id"], get_active_vips(tdb, cfg["_id"])
    txt = "👑 <b>Active VIP / Paid Members:</b>\n\n"
    btns = [[InlineKeyboardButton("➕ नया VIP जोड़ें", callback_data=f"gvip:add:{gid}")]]
    for v in vips:
        vname = str(v.get("name") or "VIP")
        exp = (datetime.fromtimestamp(v["expires_at"], tz=timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%d-%b-%Y")
        txt += f"• <b>{html.escape(vname)}</b> (<code>{v['user_id']}</code>) — Exp: <b>{exp}</b>\n"
        btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {vname[:20]}", callback_data=f"gvip:del:{v['user_id']}:{gid}")])
    if not vips: txt += "अभी कोई Active VIP नहीं है।"
    btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
    return txt, InlineKeyboardMarkup(btns)


# ================= BACKGROUND WORKERS =================
async def restart_proof_delete_worker(bot):
    while True:
        await asyncio.sleep(15)
        try:
            for doc in list(delete_queue_col.find({"delete_at": {"$lte": time.time()}}).limit(50)):
                try: await bot.delete_message(chat_id=doc["chat_id"], message_id=doc["msg_id"])
                except Exception: pass
                delete_queue_col.delete_one({"_id": doc["_id"]})
        except Exception: pass


async def vip_expiry_worker(bot):
    while True:
        await asyncio.sleep(1800)
        try:
            now = time.time()
            for route in group_routes_col.find({}):
                tdb = get_tenant_db(route["owner_id"])
                if tdb is None: continue
                gid = route["_id"]
                cfg = tdb["groups"].find_one({"_id": gid})
                if not cfg: continue
                for v in list(tdb["vips"].find({"group_id": gid, "expires_at": {"$lte": now}, "notified_expired": {"$ne": True}})):
                    tdb["vips"].update_one({"_id": v["_id"]}, {"$set": {"notified_expired": True}})
                    vname = html.escape(str(v.get("name") or "VIP"))
                    try: await bot.send_message(v["user_id"], f"⏳ <b>{vname}</b>, आपका <b>Paid Membership</b> समाप्त हो गया है! रिन्यू करने के लिए Admin से संपर्क करें।", parse_mode=ParseMode.HTML)
                    except Exception: pass
                    for adm in (cfg.get("admins") or []):
                        try: await bot.send_message(adm["user_id"], f"👑 <b>VIP Expired:</b> {html.escape(str(cfg.get('title') or 'Group'))}\nयूज़र: <b>{vname}</b> (<code>{v['user_id']}</code>)", parse_mode=ParseMode.HTML)
                        except Exception: pass
        except Exception: pass


async def on_startup(app):
    asyncio.create_task(restart_proof_delete_worker(app.bot))
    asyncio.create_task(vip_expiry_worker(app.bot))


# ================= ACCESS & MESSAGE BUILDERS =================
async def check_dm_access(target_msg, user, bot) -> bool:
    dm_users_col.update_one({"_id": user.id}, {"$set": {"name": user.first_name or "User", "last_at": time.time()}}, upsert=True)
    if user.id == OWNER_ID: return True
    g_cfg = get_global_cfg()
    uchan_id, ulink = g_cfg.get("update_channel_id"), g_cfg.get("update_channel_link")
    if uchan_id and ulink and not await is_user_joined(bot, uchan_id, user.id):
        await target_msg.reply_text(
            f"🔒 <b>{html.escape(user.first_name)}</b>, बॉट यूज़ करने के लिए पहले हमारा <b>Update Channel Join</b> करें!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📢 Join Update Channel", url=ulink)], [InlineKeyboardButton("🔄 Join कर लिया, आगे बढ़ें", callback_data="dm:fsub")]]),
            parse_mode=ParseMode.HTML,
        )
        return False
    if not is_user_authorized(user.id):
        await target_msg.reply_text(
            f"🔐 <b>Permission ज़रूरी है!</b>\nपहले <b>Bot Owner</b> से Permission लें।\n🆔 आपकी ID: <code>{user.id}</code>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Permission Check करें", callback_data="dm:authcheck")]]),
            parse_mode=ParseMode.HTML,
        )
        return False
    return True


async def reply_assistant_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg: return
    sent = await msg.reply_text("🤖 <b>मैं Movie/Series Assistant Bot हूँ!</b>\nयहाँ सिर्फ मूवी/सीरीज़ का नाम लिखें, ग्रुप में <code>/</code> कमांड न भेजें।", parse_mode=ParseMode.HTML)
    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)


async def notify_admins_dm(bot, group_cfg: dict, query: str, requester, photo_file_id: str = None):
    admins = group_cfg.get("admins") or ([{"user_id": group_cfg["owner_id"], "name": "Admin"}] if group_cfg.get("owner_id") else [])
    g_title = html.escape(str(group_cfg.get("title") or "Group"))
    req_link = f"<a href='tg://user?id={requester.id}'>{html.escape(requester.first_name or 'User')}</a>"
    dm_text = (
        f"📸 <b>नया Poster / Screenshot Request!</b>\n👥 ग्रुप: {g_title}\n👤 यूज़र: {req_link}\n💬 कैप्शन: {html.escape(query or 'कोई नाम नहीं')}"
        if photo_file_id else
        f"📩 <b>नई Movie/Series Request!</b>\n🎬 नाम: <code>{html.escape(query)}</code>\n👥 ग्रुप: {g_title}\n👤 यूज़र: {req_link}\n❌ चैनल में उपलब्ध नहीं है!"
    )
    for adm in admins:
        try:
            if photo_file_id: await bot.send_photo(adm["user_id"], photo=photo_file_id, caption=dm_text, parse_mode=ParseMode.HTML)
            else: await bot.send_message(adm["user_id"], dm_text, parse_mode=ParseMode.HTML)
        except Exception: pass


def build_found_response(query: str, results: list, group_cfg: dict, intro: str = "", ask_quality: bool = False):
    delay = get_del_time(group_cfg, "del_found")
    ad_text = str(group_cfg.get("ad_text") or "").strip()
    gid = group_cfg["_id"]
    buttons = []
    for item in results:
        prefix = "💬 Group: " if item.get("channel_id") == gid else "🎬 "
        buttons.append([InlineKeyboardButton(f"{prefix}{item['title'].splitlines()[0].strip()[:40]}", url=item["link"])])
    text = f"{intro}\n\n" if intro else ""
    text += f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे रिजल्ट मिले हैं 👇"
    if ask_quality: text += f"\n\n{get_paid_text(group_cfg)}"
    if ad_text: text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0: text += f"\n\n⏳ <i>यह मैसेज {format_seconds(delay)} में अपने आप डिलीट हो जाएगा।</i>"
    return text, InlineKeyboardMarkup(buttons)


async def build_not_found_response(tdb, group_id: int, user_id: int, user_msg_id: int, query: str, group_cfg: dict, ask_quality: bool = False):
    suggestions = await get_google_suggestions(query)
    if suggestions and tdb is not None:
        tdb["pending_searches"].update_one({"_id": f"s:{group_id}:{user_id}:{user_msg_id}"}, {"$set": {"group_id": group_id, "user_id": user_id, "user_msg_id": user_msg_id, "suggestions": suggestions}}, upsert=True)
    buttons = [[InlineKeyboardButton(f"✨ क्या आपका मतलब '{sug[:30]}' था?", callback_data=f"sug:{group_id}:{user_id}:{user_msg_id}:{idx}")] for idx, sug in enumerate(suggestions[:2])]
    buttons.append([InlineKeyboardButton("🔍 Google पर सही Spelling देखें", url=f"https://www.google.com/search?q={quote_plus(query + ' movie')}")])

    delay = get_del_time(group_cfg, "del_nf")
    ad_text = str(group_cfg.get("ad_text") or "").strip()
    text = (
        f"😔 माफ़ कीजिए, <b>'{html.escape(query)}'</b> अभी उपलब्ध नहीं है।\n\n"
        f"📌 ऊपर <b>Google Suggestion</b> चेक करें या सही नाम + Year लिखें (या <b>Google Poster</b> भेजें)।\n"
        f"🔔 <i>आपकी रिक्वेस्ट Admins को भेज दी गई है—Upload होते ही आपको Tag करके बता दिया जाएगा (और जब तक आप देख न लें, मैसेज डिलीट नहीं होगा)!</i>"
    )
    if ask_quality: text += f"\n\n{get_paid_text(group_cfg)}"
    if ad_text: text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0: text += f"\n⏳ <i>यह मैसेज {format_seconds(delay)} में डिलीट हो जाएगा।</i>"
    return text, InlineKeyboardMarkup(buttons)


# ================= ENTRY COMMANDS =================
async def start_or_help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.message, update.effective_user
    user_input_state.pop(user.id, None)
    if msg.chat.type != "private":
        if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
            await reply_assistant_only(update, context)
            return
        sent = await msg.reply_text("🎛️ सभी Settings बॉट के <b>Personal DM</b> (<code>/start</code>) में हैं!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return
    if not await check_dm_access(msg, user, context.bot): return
    text, markup = build_main_menu(user.id, user.first_name or "User")
    await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.message, update.effective_user
    if msg.chat.type == "private":
        await start_or_help_cmd(update, context)
        return
    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return
    route = group_routes_col.find_one({"_id": msg.chat.id})
    bot_adm = "✅ Admin" if await is_chat_admin(context.bot, msg.chat.id, context.bot.id) else "❌ Admin नहीं"
    if not route:
        txt = f"📊 Group: <code>{msg.chat.id}</code>\n• Bot: {bot_adm}\n• Status: ❌ Connected नहीं (/connect चलाएं)"
    else:
        tdb = get_tenant_db(route["owner_id"])
        ch_cnt = tdb["posts"].count_documents({"channel_id": route["channel_id"]}) if tdb is not None else 0
        gr_cnt = tdb["posts"].count_documents({"channel_id": msg.chat.id}) if tdb is not None else 0
        txt = f"📊 Group: <code>{msg.chat.id}</code>\n• Channel: <code>{route['channel_id']}</code>\n• Bot: {bot_adm}\n• Channel Movies: <b>{ch_cnt}</b> | Group Media: <b>{gr_cnt}</b>"
    sent = await msg.reply_text(txt, parse_mode=ParseMode.HTML)
    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)


async def connect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.message, update.effective_user
    if msg.chat.type == "private":
        if await check_dm_access(msg, user, context.bot):
            await msg.reply_text("📌 अपने Channel की 1 पोस्ट Group में Forward करके Reply में <code>/connect</code> लिखें!", parse_mode=ParseMode.HTML)
        return
    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return
    if user.id == 1087968824:
        sent = await msg.reply_text("⚠️ Anonymous Mode बंद करके अपने असली अकाउंट से <code>/connect</code> चलाएं।", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return
    if not is_user_authorized(user.id):
        sent = await msg.reply_text("🔐 पहले Bot Owner से Permission लें।")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return
    tdb = get_tenant_db(user.id)
    if tdb is None:
        sent = await msg.reply_text("⚠️ पहले DM में <b>Set My Database</b> से अपना MongoDB जोड़ें!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return

    channel_id = None
    replied = msg.reply_to_message
    if replied and isinstance(replied.forward_origin, MessageOriginChannel): channel_id = replied.forward_origin.chat.id
    elif context.args:
        try: channel_id = int(context.args[0])
        except ValueError: pass
    if not channel_id:
        sent = await msg.reply_text("📌 Channel की 1 पोस्ट Forward करके Reply में <code>/connect</code> लिखें।", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)
        return

    existing_c = channel_routes_col.find_one({"_id": channel_id})
    if existing_c and existing_c["owner_id"] != user.id and user.id != OWNER_ID:
        sent = await msg.reply_text("❌ यह चैनल पहले से किसी दूसरे यूज़र से जुड़ा है।")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return
    try:
        bm = await context.bot.get_chat_member(channel_id, context.bot.id)
        if bm.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER): raise ValueError
    except Exception:
        sent = await msg.reply_text("❌ मुझे उस चैनल में Admin बनाएं और सही ID दें!")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return
    if not await is_chat_admin(context.bot, channel_id, user.id):
        sent = await msg.reply_text("❌ आप खुद भी उस चैनल के Admin होने चाहिए।")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return

    ex_g = tdb["groups"].find_one({"_id": msg.chat.id})
    admins = (ex_g.get("admins") or []) if ex_g else []
    if not any(a["user_id"] == user.id for a in admins):
        admins.append({"user_id": user.id, "name": user.first_name or "Admin"})

    group_routes_col.update_one({"_id": msg.chat.id}, {"$set": {"owner_id": user.id, "channel_id": channel_id}}, upsert=True)
    channel_routes_col.update_one({"_id": channel_id}, {"$set": {"owner_id": user.id}}, upsert=True)
    tdb["groups"].update_one(
        {"_id": msg.chat.id},
        {
            "$set": {"title": msg.chat.title or "Group", "owner_id": user.id, "channel_id": channel_id, "admins": admins},
            "$setOnInsert": {
                "channel_link": "", "force_sub": False, "delete_time": 300,
                "del_notfound": True, "notice_on": True, "smart_talk": True,
                "anti_spam": True, "nsfw_guard": True, "captcha_on": False,
                "night_mode": False, "paid_msg": "", "ad_text": "",
            },
        },
        upsert=True,
    )
    sent = await msg.reply_text("✅ <b>चैनल जुड़ गया!</b> अब बॉट के Personal DM में <code>/start</code> दबाकर सारे Buttons इस्तेमाल करें।", parse_mode=ParseMode.HTML)
    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)


# ================= INDEXING (CHANNEL + GROUP MEDIA) =================
async def run_index_job(bot, tdb, user_id: int, dm_chat_id: int, gid: int, target_id: int, status_msg_id: int, start_id: int, end_id: int, is_group: bool = False):
    checked = saved = skipped = 0
    total = (end_id - start_id) + 1
    state = index_states[user_id]
    stop_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🛑 Indexing रोकें", callback_data="gidx:stop")]])

    try:
        target_chat = await bot.get_chat(target_id)
        mid = start_id
        while mid <= end_id and state["running"]:
            try:
                fwd = await bot.forward_message(chat_id=dm_chat_id, from_chat_id=target_id, message_id=mid, disable_notification=True)
                has_media = bool(fwd.video or fwd.document or (fwd.photo and fwd.caption))
                text = extract_post_text(fwd) if (not is_group or has_media) else ""
                if text:
                    tdb["posts"].update_one({"_id": f"{target_id}:{mid}"}, {"$set": {"channel_id": target_id, "msg_id": mid, "title": text, "link": get_post_link(target_chat, mid)}}, upsert=True)
                    saved += 1
                else:
                    skipped += 1
                try: await bot.delete_message(chat_id=dm_chat_id, message_id=fwd.message_id)
                except Exception: pass
                checked += 1; mid += 1; await asyncio.sleep(1.2)
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except BadRequest:
                skipped += 1; checked += 1; mid += 1; await asyncio.sleep(0.35)
            except Exception:
                skipped += 1; checked += 1; mid += 1; await asyncio.sleep(0.5)

            if checked % 15 == 0 or mid > end_id:
                try:
                    await bot.edit_message_text(chat_id=dm_chat_id, message_id=status_msg_id, text=f"⏳ <b>{'Group Media' if is_group else 'Channel'} Indexing:</b> {checked}/{total}\n✅ Saved: <b>{saved}</b> | ⚠️ Skipped: <b>{skipped}</b>", reply_markup=stop_markup, parse_mode=ParseMode.HTML)
                except Exception: pass

        total_db = tdb["posts"].count_documents({"channel_id": target_id})
        await bot.edit_message_text(
            chat_id=dm_chat_id, message_id=status_msg_id,
            text=f"<b>{'✅ Indexing पूरी हुई!' if state['running'] else '🛑 Indexing रोकी गई!'}</b>\n\n✅ Saved: <b>{saved}</b>\n🎬 कुल {'Group Media' if is_group else 'Channel Movies'}: <b>{total_db}</b>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Group Settings", callback_data=f"grp:{gid}")]]),
            parse_mode=ParseMode.HTML,
        )
    finally:
        state["running"] = False; state["task"] = None


async def send_import_summary(bot, user_id: int):
    await asyncio.sleep(3)
    st = import_states.get(user_id)
    if not st or st["count"] <= 0: return
    count, chat_id = st["count"], st["chat_id"]
    st["count"] = 0; st["task"] = None
    await bot.send_message(chat_id, f"✅ <b>{count} पुरानी Posts</b> सेव हो गईं!", parse_mode=ParseMode.HTML)


async def handle_pm_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.message, update.effective_user
    if not msg or msg.from_user.is_bot: return
    if not await check_dm_access(msg, user, context.bot): return

    st = user_input_state.get(user.id)
    if st:
        action, gid = st["action"], st.get("gid")
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="dm:cancel")]])

        if action == "setdb":
            uri = (msg.text or "").strip()
            if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")):
                await msg.reply_text("⚠️ सही MongoDB URI भेजें।", reply_markup=cancel_btn); return
            w = await msg.reply_text("⏳ कनेक्शन चेक हो रहा है...")
            try: nc = await asyncio.to_thread(test_mongo_sync, uri)
            except Exception as e:
                await w.edit_text(f"❌ Error: <code>{html.escape(str(e)[:120])}</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML); return
            old_c = db_clients.get(user.id)
            if old_c is not None and old_c is not main_client:
                try: old_c.close()
                except Exception: pass
            db_clients[user.id] = nc
            user_dbs_col.update_one({"_id": user.id}, {"$set": {"mongo_uri": uri}}, upsert=True)
            user_input_state.pop(user.id, None)
            await w.edit_text("✅ <b>Database जुड़ गया!</b>", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]), parse_mode=ParseMode.HTML)
            return

        if user.id == OWNER_ID and action.startswith("own_"):
            own_back = InlineKeyboardMarkup([[InlineKeyboardButton("👑 Owner Panel", callback_data="own:menu")]])
            if action == "own_allow":
                uid = msg.forward_origin.sender_user.id if isinstance(msg.forward_origin, MessageOriginUser) else None
                if not uid and msg.text:
                    try: uid = int(msg.text.strip())
                    except ValueError: pass
                if not uid: await msg.reply_text("⚠️ सही User ID भेजें या मैसेज Forward करें।", reply_markup=cancel_btn); return
                auth_users_col.update_one({"_id": uid}, {"$set": {"allowed": True}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text(f"✅ User <code>{uid}</code> Allowed!", reply_markup=own_back, parse_mode=ParseMode.HTML); return
            if action == "own_disallow":
                try: uid = int((msg.text or "").strip())
                except ValueError: await msg.reply_text("⚠️ सही User ID भेजें।", reply_markup=cancel_btn); return
                auth_users_col.delete_one({"_id": uid})
                user_input_state.pop(user.id, None)
                await msg.reply_text(f"🗑️ User <code>{uid}</code> Removed!", reply_markup=own_back, parse_mode=ParseMode.HTML); return
            if action == "own_setupd":
                parts = (msg.text or "").strip().split()
                if len(parts) < 2: await msg.reply_text("⚠️ फॉर्मेट: <code>-100ChannelID https://t.me/Link</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML); return
                try:
                    uchan_id = int(parts[0])
                    ulink = f"https://t.me/{parts[1][1:]}" if parts[1].startswith("@") else parts[1]
                except ValueError: await msg.reply_text("⚠️ सही ID व Link भेजें।", reply_markup=cancel_btn); return
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"update_channel_id": uchan_id, "update_channel_link": ulink}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text("✅ Update Channel सेट हो गया!", reply_markup=own_back); return
            if action == "own_setai":
                key = (msg.text or "").strip()
                if len(key) < 15: await msg.reply_text("⚠️ सही Gemini API Key पेस्ट करें।", reply_markup=cancel_btn); return
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"gemini_key": key, "gemini_model": "gemini-3.8-flash"}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text("✅ <b>Gemini AI Key सेट हो गई!</b> अब 'Test AI Key' दबाकर टेस्ट कर लें।", reply_markup=own_back, parse_mode=ParseMode.HTML); return
            if action == "own_bcast":
                user_input_state.pop(user.id, None)
                targets = [d["_id"] for d in dm_users_col.find({})] + [g["_id"] for g in group_routes_col.find({})]
                sent_cnt = 0
                status = await msg.reply_text(f"📣 Broadcast भेजा जा रहा है ({len(set(targets))} चैट्स)...")
                for tid in set(targets):
                    try: await msg.copy(chat_id=tid); sent_cnt += 1; await asyncio.sleep(0.05)
                    except Exception: pass
                await status.edit_text(f"✅ <b>Broadcast पूरा!</b> कुल भेजे गए: <b>{sent_cnt}</b>", reply_markup=own_back, parse_mode=ParseMode.HTML); return

        route = group_routes_col.find_one({"_id": gid}) if gid is not None else None
        if not route or (route["owner_id"] != user.id and user.id != OWNER_ID):
            user_input_state.pop(user.id, None); return
        tdb = get_tenant_db(route["owner_id"])
        cfg = tdb["groups"].find_one({"_id": gid}) if tdb is not None else None
        if not cfg:
            user_input_state.pop(user.id, None); return
        back_btn = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Group Settings", callback_data=f"grp:{gid}")]])

        if action == "g_link":
            link = (msg.text or "").strip()
            if link.startswith("@"): link = f"https://t.me/{link[1:]}"
            if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")):
                await msg.reply_text("⚠️ सही लिंक भेजें।", reply_markup=cancel_btn); return
            tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ Join Link सेट और Force-Join ON!", reply_markup=back_btn); return

        if action.startswith("g_dt:"):
            dt_key = action.split(":")[1]
            try:
                sec = parse_time_arg(msg.text or "")
                if sec < 0: raise ValueError
            except ValueError:
                await msg.reply_text("⚠️ सही समय लिखें (`30`, `5m`, `1h`, `0`)।", reply_markup=cancel_btn); return
            upd = {dt_key: sec}
            if dt_key == "del_nf": upd["del_notfound"] = (sec > 0)
            tdb["groups"].update_one({"_id": gid}, {"$set": upd})
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ {TIME_KEYS[dt_key][0]} Time: <b>{format_seconds(sec)}</b>", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏱️ Time Settings", callback_data=f"gset:dtmenu:{gid}")]]), parse_mode=ParseMode.HTML); return

        if action in ("g_ad", "g_paid"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"ad_text" if action == "g_ad" else "paid_msg": (msg.text or "").strip()}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ मैसेज अपडेट हो गया!", reply_markup=back_btn); return

        if action == "g_addadmin":
            uid, name = None, "Admin"
            if isinstance(msg.forward_origin, MessageOriginUser):
                u = msg.forward_origin.sender_user
                uid, name = u.id, u.first_name or "Admin"
            elif msg.text:
                p = msg.text.strip().split()
                try: uid, name = int(p[0]), (" ".join(p[1:]) if len(p) > 1 else "Admin")
                except ValueError: pass
            if not uid: await msg.reply_text("⚠️ सही `UserID Name` भेजें।", reply_markup=cancel_btn); return
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != uid] + [{"user_id": uid, "name": name}]
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}})
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ <b>{html.escape(name)}</b> जुड़ गए!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👮 Admins List", callback_data=f"gadm:list:{gid}")]]), parse_mode=ParseMode.HTML); return

        if action == "g_addvip":
            p = (msg.text or "").strip().split()
            try:
                uid, days = int(p[0]), int(p[1])
                name = " ".join(p[2:]) if len(p) > 2 else "VIP"
                if days < 1: raise ValueError
            except Exception:
                await msg.reply_text("⚠️ फॉर्मेट: <code>UserID Days Name</code>\nउदाहरण: <code>987654321 30 Rahul</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML); return
            tdb["vips"].update_one({"_id": f"{gid}:{uid}"}, {"$set": {"group_id": gid, "user_id": uid, "name": name, "expires_at": time.time() + (days * 86400), "notified_expired": False}}, upsert=True)
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ <b>{html.escape(name)}</b> को <b>{days} दिन</b> के लिए VIP जोड़ दिया गया!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👑 VIP List", callback_data=f"gvip:list:{gid}")]]), parse_mode=ParseMode.HTML); return

        if action in ("g_index", "g_index_grp"):
            if index_states.get(user.id, {}).get("running"):
                await msg.reply_text("⚠️ Indexing पहले से चल रही है!", reply_markup=back_btn); user_input_state.pop(user.id, None); return
            is_grp = (action == "g_index_grp")
            target_id = gid if is_grp else cfg["channel_id"]
            end_id = None
            if not is_grp and isinstance(msg.forward_origin, MessageOriginChannel) and msg.forward_origin.chat.id == target_id:
                end_id = msg.forward_origin.message_id
            elif msg.text:
                m = re.search(r"/(\d+)(?:\?.*)?$", msg.text.strip())
                end_id = int(m.group(1)) if m else (int(msg.text.strip()) if msg.text.strip().isdigit() else None)
            if not end_id or end_id < 1:
                await msg.reply_text(f"⚠️ {'ग्रुप' if is_grp else 'चैनल'} की आख़िरी पोस्ट का Link (या नंबर) भेजें।", reply_markup=cancel_btn); return
            user_input_state.pop(user.id, None)
            s_msg = await msg.reply_text(f"🚀 {'Group Media' if is_grp else 'Channel'} Indexing शुरू (1 से {end_id})...")
            index_states[user.id] = {"running": True, "task": None}
            index_states[user.id]["task"] = asyncio.create_task(run_index_job(context.bot, tdb, user.id, msg.chat_id, gid, target_id, s_msg.message_id, 1, end_id, is_group=is_grp))
            return

    if isinstance(msg.forward_origin, MessageOriginChannel):
        chan_id = msg.forward_origin.chat.id
        c_route = channel_routes_col.find_one({"_id": chan_id})
        if not c_route or (c_route["owner_id"] != user.id and user.id != OWNER_ID): return
        if not await is_chat_admin(context.bot, chan_id, user.id): return
        tdb = get_tenant_db(c_route["owner_id"])
        if tdb is None: return
        text = extract_post_text(msg)
        if not text: return
        tdb["posts"].update_one({"_id": f"{chan_id}:{msg.forward_origin.message_id}"}, {"$set": {"channel_id": chan_id, "msg_id": msg.forward_origin.message_id, "title": text, "link": get_post_link(msg.forward_origin.chat, msg.forward_origin.message_id)}}, upsert=True)
        st_imp = import_states.setdefault(user.id, {"count": 0, "task": None, "chat_id": msg.chat_id})
        st_imp["count"] += 1; st_imp["chat_id"] = msg.chat_id
        if st_imp["task"] and not st_imp["task"].done(): st_imp["task"].cancel()
        st_imp["task"] = asyncio.create_task(send_import_summary(context.bot, user.id))
        return

    text, markup = build_main_menu(user.id, user.first_name or "User")
    await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


# ================= CHANNEL UPDATES, CAPTCHA & GROUP HANDLER =================
async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    is_new = update.channel_post is not None
    post = update.channel_post or update.edited_channel_post
    if not post: return
    c_route = channel_routes_col.find_one({"_id": post.chat.id})
    if not c_route: return
    tdb = get_tenant_db(c_route["owner_id"])
    if tdb is None: return
    connected_groups = list(tdb["groups"].find({"channel_id": post.chat.id}))
    if not connected_groups: return
    text = extract_post_text(post)
    if not text: return
    link = get_post_link(post.chat, post.message_id)
    tdb["posts"].update_one({"_id": f"{post.chat.id}:{post.message_id}"}, {"$set": {"channel_id": post.chat.id, "msg_id": post.message_id, "title": text, "link": link}}, upsert=True)

    if is_new:
        preview = "\n".join(text.split("\n")[:2]).strip()[:180]
        for grp in connected_groups:
            gid = grp["_id"]
            mentions, waiter_uids = await notify_waitlist_on_upload(context.bot, tdb, gid, post.chat.id, text, link)

            if mentions:
                # Waitlist notice: Tab tak delete nahi hoga jab tak user "Maine Dekh Liya" button na dabaye (ya del_wait > 0 ho)
                w_delay = get_del_time(grp, "del_wait")
                w_text = (
                    f"🎉 <b>आपकी माँगी हुई Movie/Series आ चुकी है!</b>\n\n"
                    f"🔔 {' '.join(mentions[:10])}\n"
                    f"🎬 <b>{html.escape(preview)}</b>"
                )
                if w_delay == 0:
                    w_text += "\n\n👀 <i>देखने के बाद नीचे '✅ देख लिया' बटन दबा दें।</i>"
                else:
                    w_text += f"\n\n⏳ <i>{format_seconds(w_delay)} में डिलीट हो जाएगा।</i>"
                w_markup = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=link)],
                    [InlineKeyboardButton("✅ मैंने देख लिया (Delete)", callback_data=f"seen:{gid}")],
                ])
                try:
                    sent = await context.bot.send_message(gid, w_text, reply_markup=w_markup, parse_mode=ParseMode.HTML)
                    tdb["seen_notices"].update_one({"_id": f"{gid}:{sent.message_id}"}, {"$set": {"waiters": waiter_uids}}, upsert=True)
                    if w_delay > 0:
                        schedule_delete(context.bot, gid, [sent.message_id], w_delay)
                except Exception: pass
            elif grp.get("notice_on", True):
                try:
                    n_delay = get_del_time(grp, "del_notice")
                    n_text = f"📢 <b>नया अपडेट (New Added)!</b>\n\n🎬 <b>{html.escape(preview)}</b>\n\n✅ <i>यह Movie/Series चैनल में Add हो चुकी है!</i>"
                    if n_delay > 0: n_text += f"\n\n⏳ <i>यह नोटिस {format_seconds(n_delay)} में डिलीट हो जाएगा।</i>"
                    sent = await context.bot.send_message(gid, n_text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=link)]]), parse_mode=ParseMode.HTML)
                    if n_delay > 0: schedule_delete(context.bot, gid, [sent.message_id], n_delay)
                except Exception: pass


async def handle_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.new_chat_members: return
    route = group_routes_col.find_one({"_id": msg.chat_id})
    if not route: return
    tdb = get_tenant_db(route["owner_id"])
    cfg = tdb["groups"].find_one({"_id": msg.chat_id}) if tdb is not None else None
    if not cfg or not cfg.get("captcha_on", False): return
    for member in msg.new_chat_members:
        if member.is_bot or member.id == OWNER_ID: continue
        try:
            await context.bot.restrict_chat_member(chat_id=msg.chat_id, user_id=member.id, permissions=MUTE_PERMS)
            sent = await msg.reply_text(
                f"👋 स्वागत है <b>{html.escape(member.first_name or 'Dost')}</b>!\nग्रुप में बात करने के लिए नीचे <b>Verify</b> बटन दबाएं:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ मैं इंसान हूँ (Verify)", callback_data=f"cap:{msg.chat_id}:{member.id}")]]),
                parse_mode=ParseMode.HTML,
            )
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 120)
        except Exception: pass


async def unknown_group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg: return
    if not await is_chat_admin(context.bot, msg.chat.id, update.effective_user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
    else:
        sent = await msg.reply_text("🎛️ सभी Settings बॉट के <b>Personal DM</b> (<code>/start</code>) में हैं!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)


async def search_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or (msg.from_user and msg.from_user.is_bot and msg.from_user.id != 1087968824):
        return
    route = group_routes_col.find_one({"_id": msg.chat_id})
    if not route: return
    tdb = get_tenant_db(route["owner_id"])
    if tdb is None: return
    cfg = tdb["groups"].find_one({"_id": msg.chat_id})
    if not cfg: return

    uid = msg.from_user.id if msg.from_user else 0
    is_adm = await is_chat_admin(context.bot, msg.chat_id, uid, msg.sender_chat)

    # Live Auto-Save agar Group Admin group mein koi Movie Video/Document/Poster post kare
    if is_adm and (msg.video or msg.document or (msg.photo and msg.caption)):
        g_text = extract_post_text(msg)
        if g_text:
            tdb["posts"].update_one(
                {"_id": f"{msg.chat_id}:{msg.message_id}"},
                {"$set": {"channel_id": msg.chat_id, "msg_id": msg.message_id, "title": g_text, "link": get_post_link(msg.chat, msg.message_id)}},
                upsert=True,
            )
            if not msg.photo:
                return  # Admin ki movie file save ho gayi, us par search reply nahi karna

    if not is_adm and is_night_locked(cfg):
        try: await msg.delete()
        except Exception: pass
        sent = await context.bot.send_message(msg.chat_id, "🌙 अभी <b>Night Mode</b> (रात 12 से सुबह 6 बजे) चालू है—कृपया सुबह रिक्वेस्ट करें!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [sent.message_id], 12)
        return

    if not is_adm and cfg.get("anti_spam", True):
        reason = detect_violation(msg, context.bot.username or "")
        if reason:
            await punish_and_alert(context.bot, msg, cfg, reason)
            return

    del_found = get_del_time(cfg, "del_found")
    del_nf = get_del_time(cfg, "del_nf")
    del_chat = get_del_time(cfg, "del_chat")
    del_warn = get_del_time(cfg, "del_warn")
    smart_talk = bool(cfg.get("smart_talk", True))
    chan_id = cfg["channel_id"]
    search_sources = [chan_id, msg.chat_id]  # Channel + Group Media dono search honge!
    uname = html.escape(msg.from_user.first_name if msg.from_user else "दोस्त")
    query = (msg.text or msg.caption or "").strip()

    if msg.photo:
        photo_id = msg.photo[-1].file_id
        ai_res = await analyze_photo_with_ai(context.bot, photo_id) if (cfg.get("nsfw_guard", True) or smart_talk) else {"is_nsfw": False, "movie_name": ""}
        if not is_adm and cfg.get("nsfw_guard", True) and ai_res.get("is_nsfw"):
            await punish_and_alert(context.bot, msg, cfg, "18+ / गंदी Photo")
            return

        _, core_words, non_lang_words = extract_clean_candidates(query)
        ai_title = ai_res.get("movie_name", "").strip()
        for q_try in (query, " ".join(core_words), " ".join(non_lang_words), ai_title):
            if q_try and len(q_try) >= 2:
                results = smart_search(tdb, search_sources, q_try)
                if results:
                    intro = f"🖼️ <i>मैंने आपके Poster से <b>'{html.escape(q_try)}'</b> पहचान लिया!</i>" if q_try == ai_title else ""
                    text, markup = build_found_response(q_try, results, cfg, intro=intro)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_found)
                    return

        req_label = ai_title or query
        if msg.from_user:
            asyncio.create_task(notify_admins_dm(context.bot, cfg, req_label, msg.from_user, photo_file_id=photo_id))
            if req_label: add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, req_label)
        reply_txt = random.choice([f"📸 <b>{uname}</b>, आपका Poster मिल गया है! Admins को भेज दिया गया है—अपलोड होते ही आपको Tag कर दिया जाएगा।", f"🖼️ बढ़िया <b>{uname}</b>! पोस्टर Admins तक पहुँच गया है—मूवी आते ही नोटिस आ जाएगा!"])
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel Join रखें", url=cfg["channel_link"])]]) if cfg.get("channel_link") else None
        sent_msg = await msg.reply_text(reply_txt, reply_markup=markup, parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_nf if del_nf > 0 else del_found)
        return

    if not query: return
    clean_words, core_words, non_lang_words = extract_clean_candidates(query)
    if not clean_words: return

    has_ai = bool(get_global_cfg().get("gemini_key"))

    # Agar AI OFF hai ya key nahi hai to fast built-in greetings
    if smart_talk and not has_ai:
        conv_reply, _, is_greet = check_conversational_reply(query, uname, cfg)
        if conv_reply and is_greet:
            sent = await msg.reply_text(conv_reply, parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], del_chat or 25)
            return

    # Force-Sub Check (Greetings par skip agar key hai? Nahi, movie search par force-sub zaroori)
    if cfg.get("force_sub") and cfg.get("channel_link") and uid != 1087968824:
        if not await is_user_joined(context.bot, chan_id, uid):
            tdb["pending_searches"].update_one({"_id": f"f:{msg.chat_id}:{uid}:{msg.message_id}"}, {"$set": {"query": query, "group_id": msg.chat_id, "user_msg_id": msg.message_id}}, upsert=True)
            sent_msg = await msg.reply_text(
                f"🔒 <b>{uname}</b>, Movie/Series के लिंक या मदद पाने के लिए पहले हमारा <b>Main Channel Join</b> करना ज़रूरी है!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📢 Join Channel", url=cfg["channel_link"])], [InlineKeyboardButton("🔄 Join कर लिया, Link दो", callback_data=f"fsub:{msg.chat_id}:{uid}:{msg.message_id}")]]),
                parse_mode=ParseMode.HTML,
            )
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_warn)
            return

    asked_quality = bool(set(clean_words) & QUALITY_KEYWORDS)

    # Pass 1: Direct Search (Channel + Group Media)
    results = smart_search(tdb, search_sources, query)
    if results:
        text, markup = build_found_response(query, results, cfg, ask_quality=asked_quality)
        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_found)
        return

    # Pass 2: Hinglish Filler Cleaning
    if smart_talk:
        for cand_words in (core_words, non_lang_words):
            cand = " ".join(cand_words).strip()
            if cand and len(cand) >= 2 and cand != query.lower():
                results = smart_search(tdb, search_sources, cand)
                if results:
                    text, markup = build_found_response(cand, results, cfg, intro=f"💡 <i>अगली बार सिर्फ मूवी का नाम लिखें (जैसे: <code>{html.escape(cand)}</code>)!</i>", ask_quality=asked_quality)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_found)
                    return

        # Pass 3: Real Human Gemini AI (Jab AI Key set ho, pehle AI insaan ki tarah baat kare!)
        if has_ai:
            ai_res = await ai_human_assistant(msg.chat_id, uid, query, msg.from_user.first_name if msg.from_user else "Dost", cfg)
            if ai_res:
                if ai_res["type"] == "nsfw_or_abuse" and not is_adm and cfg.get("anti_spam", True):
                    await punish_and_alert(context.bot, msg, cfg, "AI: अश्लील / गंदी भाषा")
                    return
                if ai_res["type"] == "movie_guess" and ai_res["movie_query"]:
                    m_q = ai_res["movie_query"]
                    results = smart_search(tdb, search_sources, m_q)
                    if results:
                        text, markup = build_found_response(m_q, results, cfg, intro=f"🤖 <i>{html.escape(ai_res['reply'])}</i>", ask_quality=asked_quality)
                        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_found)
                        return
                    log_trending_request(tdb, chan_id, m_q)
                    if msg.from_user:
                        add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, m_q)
                        asyncio.create_task(notify_admins_dm(context.bot, cfg, m_q, msg.from_user))
                    text, markup = await build_not_found_response(tdb, msg.chat_id, uid, msg.message_id, m_q, cfg, ask_quality=asked_quality)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_nf)
                    return
                if ai_res["reply"]:
                    sent_msg = await msg.reply_text(f"🤖 {html.escape(ai_res['reply'])}", parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_chat)
                    return

        # Pass 4: Built-in Conversational Fallback
        conv_reply, btn_type, _ = check_conversational_reply(query, uname, cfg)
        if conv_reply:
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel खोलें", url=cfg["channel_link"])]]) if (btn_type == "channel" and cfg.get("channel_link")) else None
            sent_msg = await msg.reply_text(conv_reply, reply_markup=markup, parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_chat)
            return

        if len(non_lang_words) == 0:
            sent_msg = await msg.reply_text(random.choice([
                f"🤖 अरे <b>{uname}</b>! आपने <i>'{html.escape(query)}'</i> लिखा है—पर <b>Movie का नाम</b> तो बताया ही नहीं! कृपया नाम + Year लिखें (जैसे: <code>Pushpa 2 2024</code>)।",
                f"😊 <b>{uname}</b>, कृपया सिर्फ <b>Movie या Series का नाम</b> लिखें या <b>Google Poster</b> भेजें!",
            ]), parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_chat)
            return

    # Pass 5: Genuine Movie Not Found
    clean_req = " ".join(core_words) if (smart_talk and core_words) else query
    if len(clean_req) < 2: return
    log_trending_request(tdb, chan_id, clean_req)
    if msg.from_user:
        add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, clean_req)
        asyncio.create_task(notify_admins_dm(context.bot, cfg, clean_req, msg.from_user))

    text, markup = await build_not_found_response(tdb, msg.chat_id, uid, msg.message_id, clean_req, cfg, ask_quality=asked_quality)
    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], del_nf)


# ================= ALL BUTTON CALLBACKS =================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cb = update.callback_query
    if not cb: return
    user, data, answered = cb.from_user, cb.data or "", False

    async def answer_once(txt=None, alert=False):
        nonlocal answered
        if not answered:
            answered = True
            try: await cb.answer(txt, show_alert=alert)
            except Exception: pass

    try:
        # Seen Notice Dismiss Button
        if data.startswith("seen:"):
            gid = int(data.split(":")[1])
            route = group_routes_col.find_one({"_id": gid})
            tdb = get_tenant_db(route["owner_id"]) if route is not None else None
            if tdb is not None:
                key = f"{gid}:{cb.message.message_id}"
                doc = tdb["seen_notices"].find_one({"_id": key})
                is_adm = await is_chat_admin(context.bot, gid, user.id)
                waiters = (doc.get("waiters") or []) if doc else []
                if not is_adm and waiters and user.id not in waiters:
                    await answer_once("⚠️ यह बटन सिर्फ जिसने मूवी माँगी थी उसके लिए है!", True)
                    return
                if not is_adm and waiters:
                    waiters = [w for w in waiters if w != user.id]
                    if waiters:
                        tdb["seen_notices"].update_one({"_id": key}, {"$set": {"waiters": waiters}})
                        await answer_once("✅ आपका नाम हट गया! बाकी लोगों के देखने के बाद मैसेज डिलीट होगा।", True)
                        return
                tdb["seen_notices"].delete_one({"_id": key})
            await answer_once("✅ धन्यवाद! मैसेज डिलीट किया जा रहा है।")
            try: await cb.message.delete()
            except Exception: pass
            return

        if data.startswith("mod:"):
            _, act, cid_s, uid_s = data.split(":")
            cid, tid = int(cid_s), int(uid_s)
            if not await is_chat_admin(context.bot, cid, user.id):
                await answer_once("❌ आप इस ग्रुप के Admin नहीं हैं।", True); return
            if act == "unmute":
                await context.bot.restrict_chat_member(cid, tid, permissions=UNMUTE_PERMS)
                await answer_once("🔓 Unmuted!")
                await safe_edit(cb.message, cb.message.text_html + "\n\n✅ <b>Action: Unmuted</b>")
            elif act == "ban":
                await context.bot.ban_chat_member(cid, tid)
                await answer_once("🚫 Banned!")
                await safe_edit(cb.message, cb.message.text_html + "\n\n🚫 <b>Action: Banned</b>")
            return

        if data.startswith("cap:"):
            _, gid_s, uid_s = data.split(":")
            gid, tid = int(gid_s), int(uid_s)
            if user.id != tid:
                await answer_once("⚠️ यह Verify बटन आपके लिए नहीं है!", True); return
            await context.bot.restrict_chat_member(gid, tid, permissions=UNMUTE_PERMS)
            await answer_once("✅ Verify हो गया!", True)
            await safe_edit(cb.message, f"✅ <b>{html.escape(user.first_name or 'User')}</b> Verified!")
            schedule_delete(context.bot, gid, [cb.message.message_id], 10)
            return

        if data.startswith("fsub:") or data.startswith("sug:"):
            parts = data.split(":")
            action, group_id, target_uid, user_msg_id = parts[0], int(parts[1]), int(parts[2]), int(parts[3])
            if user.id != target_uid:
                await answer_once("⚠️ यह बटन आपके लिए नहीं है!", True); return
            route = group_routes_col.find_one({"_id": group_id})
            tdb = get_tenant_db(route["owner_id"]) if route is not None else None
            cfg = tdb["groups"].find_one({"_id": group_id}) if tdb is not None else None
            if not cfg: await answer_once("⚠️ ग्रुप डेटा नहीं मिला।", True); return
            del_found, del_nf = get_del_time(cfg, "del_found"), get_del_time(cfg, "del_nf")
            sources = [cfg["channel_id"], group_id]

            if action == "fsub":
                if not await is_user_joined(context.bot, cfg["channel_id"], user.id):
                    await answer_once("❌ आपने अभी तक चैनल Join नहीं किया है!", True); return
                key = f"f:{group_id}:{target_uid}:{user_msg_id}"
                doc = tdb["pending_searches"].find_one({"_id": key})
                if not doc: await answer_once("⏳ यह रिक्वेस्ट पुरानी हो चुकी है।", True); return
                tdb["pending_searches"].delete_one({"_id": key})
                await answer_once("✅ धन्यवाद!")
                results = smart_search(tdb, sources, doc["query"])
                if results:
                    text, markup = build_found_response(doc["query"], results, cfg)
                    await safe_edit(cb.message, text, markup)
                    schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], del_found)
                else:
                    log_trending_request(tdb, cfg["channel_id"], doc["query"])
                    add_to_waitlist(tdb, group_id, cfg["channel_id"], target_uid, user.first_name, doc["query"])
                    text, markup = await build_not_found_response(tdb, group_id, target_uid, user_msg_id, doc["query"], cfg)
                    await safe_edit(cb.message, text, markup)
                    asyncio.create_task(notify_admins_dm(context.bot, cfg, doc["query"], user))
                    schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], del_nf)
            else:
                idx = int(parts[4])
                key = f"s:{group_id}:{target_uid}:{user_msg_id}"
                doc = tdb["pending_searches"].find_one({"_id": key})
                if not doc or idx >= len(doc.get("suggestions", [])):
                    await answer_once("⏳ यह बटन पुराना हो चुका है।", True); return
                sug_q = doc["suggestions"][idx]
                results = smart_search(tdb, sources, sug_q)
                if results:
                    tdb["pending_searches"].delete_one({"_id": key})
                    await answer_once("✅ सही स्पेलिंग मिल गई!")
                    text, markup = build_found_response(sug_q, results, cfg)
                    await safe_edit(cb.message, text, markup)
                    schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], del_found)
                else:
                    await answer_once(f"😔 '{sug_q}' भी अभी उपलब्ध नहीं है।", True)
            return

        if data == "dm:fsub":
            g_cfg = get_global_cfg()
            if await is_user_joined(context.bot, g_cfg.get("update_channel_id"), user.id):
                await answer_once("✅ Update Channel Join हो गया!")
                if is_user_authorized(user.id):
                    text, markup = build_main_menu(user.id, user.first_name or "User")
                    await safe_edit(cb.message, text, markup)
                else:
                    await safe_edit(cb.message, f"🔐 अब Owner से Permission लें!\n🆔 ID: <code>{user.id}</code>", InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Permission Check करें", callback_data="dm:authcheck")]]))
            else:
                await answer_once("❌ आपने अभी तक Update Channel Join नहीं किया है!", True)
            return

        if data == "dm:authcheck":
            if is_user_authorized(user.id):
                await answer_once("✅ Permission मिल गई!")
                text, markup = build_main_menu(user.id, user.first_name or "User")
                await safe_edit(cb.message, text, markup)
            else:
                await answer_once("⏳ अभी तक Owner ने Permission नहीं दी है।", True)
            return

        if not is_user_authorized(user.id):
            await answer_once("🔐 पहले Owner से Permission लें!", True); return

        if data in ("dm:home", "dm:cancel"):
            user_input_state.pop(user.id, None); await answer_once()
            text, markup = build_main_menu(user.id, user.first_name or "User")
            await safe_edit(cb.message, text, markup); return

        if data == "dm:guide":
            await answer_once()
            await safe_edit(cb.message, "📖 <b>A-to-Z Bot Guide:</b>\n1️⃣ 'Set My Database' से MongoDB जोड़ें।\n2️⃣ चैनल व ग्रुप में बॉट को Admin बनाएं (Delete व Ban Users परमिशन दें)।\n3️⃣ चैनल से 1 पोस्ट ग्रुप में Forward कर Reply में <code>/connect</code> लिखें।\n4️⃣ बाकी सब यहीं Buttons से कंट्रोल करें!", InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
            return

        if data == "dm:connecthelp":
            await answer_once()
            await safe_edit(cb.message, "➕ <b>Group Connect करने के 2 कदम:</b>\n1. बॉट को Group व Channel में Admin बनाएं।\n2. Channel से 1 पोस्ट Group में Forward कर Reply में <code>/connect</code> लिखें।", InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
            return

        if data == "dm:setdb":
            await answer_once()
            user_input_state[user.id] = {"action": "setdb"}
            await safe_edit(cb.message, "🗄️ <b>अपना MongoDB Connection String भेजें:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="dm:cancel")]]))
            return

        if data == "dm:groups":
            await answer_once()
            my_groups = list(group_routes_col.find({} if user.id == OWNER_ID else {"owner_id": user.id}))
            if not my_groups:
                await safe_edit(cb.message, "📭 अभी कोई Group जुड़ा नहीं है!", InlineKeyboardMarkup([[InlineKeyboardButton("➕ Connect Group", callback_data="dm:connecthelp")], [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
                return
            if len(my_groups) == 1:
                gr = my_groups[0]
                tdb = get_tenant_db(gr["owner_id"])
                cfg = tdb["groups"].find_one({"_id": gr["_id"]}) if tdb is not None else None
                if cfg:
                    text, markup = build_group_panel(tdb, cfg)
                    await safe_edit(cb.message, text, markup)
                    return
            btns = []
            for gr in my_groups:
                tdb = get_tenant_db(gr["owner_id"])
                gdoc = tdb["groups"].find_one({"_id": gr["_id"]}) if tdb is not None else None
                btns.append([InlineKeyboardButton(f"⚙️ {str(gdoc.get('title') or gr['_id']) if gdoc else gr['_id']}", callback_data=f"grp:{gr['_id']}")])
            btns.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")])
            await safe_edit(cb.message, "👥 <b>अपना Group चुनें:</b>", InlineKeyboardMarkup(btns))
            return

        if data.startswith("own:"):
            if user.id != OWNER_ID:
                await answer_once("❌ सिर्फ Owner के लिए!", True); return
            if data == "own:menu":
                await answer_once(); text, markup = build_owner_panel(); await safe_edit(cb.message, text, markup)
            elif data == "own:togauth":
                cur = get_global_cfg()["auth_mode"]
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"auth_mode": not cur}}, upsert=True)
                await answer_once(f"Permission Lock {'OFF' if cur else 'ON'}!")
                text, markup = build_owner_panel(); await safe_edit(cb.message, text, markup)
            elif data == "own:allow":
                await answer_once(); user_input_state[user.id] = {"action": "own_allow"}
                await safe_edit(cb.message, "✅ User की <b>ID</b> भेजें (या उनका मैसेज Forward करें):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:disallow":
                await answer_once(); user_input_state[user.id] = {"action": "own_disallow"}
                await safe_edit(cb.message, "❌ User की <b>ID</b> भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:list":
                await answer_once(); users = list(auth_users_col.find())
                await safe_edit(cb.message, "👥 <b>Allowed Users:</b>\n\n" + ("\n".join([f"• <code>{u['_id']}</code>" for u in users]) if users else "कोई नहीं।"), InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Owner Panel", callback_data="own:menu")]]))
            elif data == "own:setupd":
                await answer_once(); user_input_state[user.id] = {"action": "own_setupd"}
                await safe_edit(cb.message, "📢 भेजें: <code>-100ChannelID https://t.me/Link</code>", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:clrupd":
                bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"update_channel_id": "", "update_channel_link": ""}})
                await answer_once("🗑️ Update Channel हटाया गया!"); text, markup = build_owner_panel(); await safe_edit(cb.message, text, markup)
            elif data == "own:setai":
                await answer_once(); user_input_state[user.id] = {"action": "own_setai"}
                await safe_edit(cb.message, "🤖 अपनी <b>Google Gemini API Key</b> यहाँ भेजें (aistudio.google.com/apikey से Free मिलती है):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:testai":
                await answer_once("🧪 AI Key टेस्ट हो रही है...")
                res = await _call_gemini([{"parts": [{"text": "Say hello in 1 short Hinglish line."}]}], max_tokens=200)
                if not res:
                    msg_t = "❌ कोई AI Key सेट नहीं है! पहले 'Set Gemini AI Key' दबाएं।"
                elif res.get("error"):
                    msg_t = f"❌ <b>Gemini AI Error:</b>\n<code>{html.escape(res['error'])}</code>"
                else:
                    msg_t = f"✅ <b>AI बिल्कुल सही काम कर रहा है!</b>\n\n🤖 Model: <code>{res.get('model')}</code>\n💬 Reply: <i>{html.escape(res.get('text', ''))}</i>"
                await safe_edit(cb.message, msg_t, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Owner Panel", callback_data="own:menu")]]))
            elif data == "own:clrai":
                bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"gemini_key": ""}})
                await answer_once("🗑️ AI Key हटा दी गई!"); text, markup = build_owner_panel(); await safe_edit(cb.message, text, markup)
            elif data == "own:bcast":
                await answer_once(); user_input_state[user.id] = {"action": "own_bcast"}
                await safe_edit(cb.message, "📣 वह <b>Message / Photo / Post</b> भेजें जिसे सभी में Broadcast करना है:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            return

        if data == "gidx:stop":
            if index_states.get(user.id, {}).get("running"):
                index_states[user.id]["running"] = False; await answer_once("🛑 रोकी जा रही है...")
            else: await answer_once("कोई Indexing नहीं चल रही।")
            return

        parts = data.split(":")
        gid = int(parts[-1]) if parts[-1].lstrip("-").isdigit() else None
        if gid is None: await answer_once(); return

        route = group_routes_col.find_one({"_id": gid})
        if not route or (route["owner_id"] != user.id and user.id != OWNER_ID):
            await answer_once("❌ एक्सेस नहीं है।", True); return
        tdb = get_tenant_db(route["owner_id"])
        cfg = tdb["groups"].find_one({"_id": gid}) if tdb is not None else None
        if not cfg: await answer_once("❌ ग्रुप डेटा नहीं मिला।", True); return

        if data.startswith("grp:"):
            user_input_state.pop(user.id, None); await answer_once()
            text, markup = build_group_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gtog:"):
            fmap = {"fsub": ("force_sub", False), "nf": ("del_notfound", True), "not": ("notice_on", True), "talk": ("smart_talk", True), "spam": ("anti_spam", True), "nsfw": ("nsfw_guard", True), "cap": ("captcha_on", False), "night": ("night_mode", False)}
            field, dflt = fmap[parts[1]]
            new_v = not bool(cfg.get(field, dflt))
            tdb["groups"].update_one({"_id": gid}, {"$set": {field: new_v}}); cfg[field] = new_v
            await answer_once(f"✅ {'ON' if new_v else 'OFF'}!")
            text, markup = build_group_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:dtmenu:"):
            await answer_once()
            text, markup = build_time_menu(cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:dt:"):
            dt_key = parts[2]; await answer_once()
            label = TIME_KEYS[dt_key][0]
            cur = get_del_time(cfg, dt_key)
            btns = [
                [InlineKeyboardButton("15 सेकंड", callback_data=f"gdt:{dt_key}:15:{gid}"), InlineKeyboardButton("30 सेकंड", callback_data=f"gdt:{dt_key}:30:{gid}")],
                [InlineKeyboardButton("1 मिनट", callback_data=f"gdt:{dt_key}:60:{gid}"), InlineKeyboardButton("2 मिनट", callback_data=f"gdt:{dt_key}:120:{gid}")],
                [InlineKeyboardButton("5 मिनट", callback_data=f"gdt:{dt_key}:300:{gid}"), InlineKeyboardButton("10 मिनट", callback_data=f"gdt:{dt_key}:600:{gid}")],
                [InlineKeyboardButton("1 घंटा", callback_data=f"gdt:{dt_key}:3600:{gid}"), InlineKeyboardButton("बंद (OFF)", callback_data=f"gdt:{dt_key}:0:{gid}")],
                [InlineKeyboardButton("✏️ Custom Time", callback_data=f"gdt:cust:{dt_key}:{gid}"), InlineKeyboardButton("⬅️ Back", callback_data=f"gset:dtmenu:{gid}")],
            ]
            await safe_edit(cb.message, f"⏱️ <b>{label} का समय चुनें:</b>\nअभी: <b>{format_seconds(cur)}</b>", InlineKeyboardMarkup(btns))

        elif data.startswith("gdt:cust:"):
            dt_key = parts[2]; await answer_once()
            user_input_state[user.id] = {"action": f"g_dt:{dt_key}", "gid": gid}
            await safe_edit(cb.message, f"✏️ <b>{TIME_KEYS[dt_key][0]}</b> के लिए समय भेजें (`30`, `5m`, `1h`, `0`):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gset:dtmenu:{gid}")]]))

        elif data.startswith("gdt:"):
            dt_key, sec = parts[1], int(parts[2])
            upd = {dt_key: sec}
            if dt_key == "del_nf": upd["del_notfound"] = (sec > 0)
            tdb["groups"].update_one({"_id": gid}, {"$set": upd}); cfg.update(upd)
            await answer_once(f"⏱️ {format_seconds(sec)} सेट!")
            text, markup = build_time_menu(cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:link:"):
            await answer_once()
            await safe_edit(cb.message, f"🔗 <b>Join Link:</b> {html.escape(str(cfg.get('channel_link') or 'सेट नहीं'))}", InlineKeyboardMarkup([[InlineKeyboardButton("⚡ Auto Link", callback_data=f"glink:auto:{gid}"), InlineKeyboardButton("✏️ Custom Link", callback_data=f"glink:cust:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]))

        elif data.startswith("glink:auto:"):
            try:
                ch = await context.bot.get_chat(cfg["channel_id"])
                link = f"https://t.me/{ch.username}" if ch.username else await context.bot.export_chat_invite_link(cfg["channel_id"])
                tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
                cfg["channel_link"], cfg["force_sub"] = link, True
                await answer_once("✅ Auto Link सेट!"); text, markup = build_group_panel(tdb, cfg); await safe_edit(cb.message, text, markup)
            except Exception as e:
                await answer_once(f"❌ Error: {str(e)[:80]}", True)

        elif data.startswith("glink:cust:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_link", "gid": gid}
            await safe_edit(cb.message, "✏️ चैनल का Invite Link या @Username भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gset:ad:"):
            await answer_once()
            await safe_edit(cb.message, f"📣 <b>Ad/Promo:</b> {html.escape(str(cfg.get('ad_text') or 'कोई नहीं'))}", InlineKeyboardMarkup([[InlineKeyboardButton("✏️ नया Ad लिखें", callback_data=f"gad:cust:{gid}"), InlineKeyboardButton("🗑️ Ad हटाएं", callback_data=f"gad:off:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gad:cust:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_ad", "gid": gid}
            await safe_edit(cb.message, "✏️ अपना Ad/Promo मैसेज भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gad:off:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"ad_text": ""}}); cfg["ad_text"] = ""
            await answer_once("🗑️ Ad हटाया गया!"); text, markup = build_group_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:paid:"):
            await answer_once(); cur_p = str(cfg.get("paid_msg") or "").strip()
            await safe_edit(cb.message, f"💎 <b>Paid Msg:</b>\n\n{html.escape(cur_p) if cur_p else DEFAULT_PAID_MSG}", InlineKeyboardMarkup([[InlineKeyboardButton("✏️ Custom Paid Msg", callback_data=f"gpaid:cust:{gid}"), InlineKeyboardButton("🔄 Default Msg", callback_data=f"gpaid:def:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gpaid:cust:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_paid", "gid": gid}
            await safe_edit(cb.message, "💎 अपना Paid Membership मैसेज भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gpaid:def:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"paid_msg": ""}}); cfg["paid_msg"] = ""
            await answer_once("🔄 Default सेट!"); text, markup = build_group_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gtrend:list:"):
            await answer_once(); text, markup = build_trending_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gtrend:clr:"):
            tdb["trending"].delete_many({"channel_id": cfg["channel_id"]})
            await answer_once("🗑️ Trending Reset हो गया!"); text, markup = build_trending_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gvip:list:"):
            await answer_once(); text, markup = build_vip_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gvip:add:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_addvip", "gid": gid}
            await safe_edit(cb.message, "👑 भेजें: <code>UserID Days Name</code>\nउदाहरण: <code>987654321 30 Rahul</code>", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gvip:list:{gid}")]]))

        elif data.startswith("gvip:del:"):
            tdb["vips"].delete_one({"_id": f"{gid}:{int(parts[2])}"})
            await answer_once("🗑️ VIP हटाया गया!"); text, markup = build_vip_panel(tdb, cfg); await safe_edit(cb.message, text, markup)

        elif data.startswith("gadm:list:"):
            await answer_once(); txt, markup = build_admins_panel(cfg); await safe_edit(cb.message, txt, markup)

        elif data.startswith("gadm:add:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_addadmin", "gid": gid}
            await safe_edit(cb.message, "👮 भेजें <code>UserID Name</code> (या उनका मैसेज Forward करें):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gadm:list:{gid}")]]))

        elif data.startswith("gadm:del:"):
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != int(parts[2])]
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}}); cfg["admins"] = admins
            await answer_once("🗑️ Admin हटाया गया!"); txt, markup = build_admins_panel(cfg); await safe_edit(cb.message, txt, markup)

        elif data.startswith("gidx:ask:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_index", "gid": gid}
            await safe_edit(cb.message, "📥 अपने <b>Channel</b> की आख़िरी पोस्ट का Link भेजें या Forward करें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gidx:gask:"):
            await answer_once(); user_input_state[user.id] = {"action": "g_index_grp", "gid": gid}
            await safe_edit(cb.message, "📂 अपने <b>Group</b> की आख़िरी Movie/Media पोस्ट का Link कॉपी करके यहाँ भेजें (उदाहरण: <code>https://t.me/c/6019449200/500</code>):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gdis:ask:"):
            await answer_once()
            await safe_edit(cb.message, "⚠️ क्या इस ग्रुप को <b>Disconnect</b> करें?", InlineKeyboardMarkup([[InlineKeyboardButton("✅ हाँ", callback_data=f"gdis:yes:{gid}"), InlineKeyboardButton("❌ नहीं", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gdis:yes:"):
            cid = cfg["channel_id"]
            tdb["groups"].delete_one({"_id": gid}); group_routes_col.delete_one({"_id": gid})
            if tdb["groups"].count_documents({"channel_id": cid}) == 0: channel_routes_col.delete_one({"_id": cid})
            await answer_once("🔌 Disconnected!"); text, markup = build_main_menu(user.id, user.first_name or "User"); await safe_edit(cb.message, text, markup)

    except Exception as e:
        logger.exception("Callback Error")
        if not answered: await answer_once(f"⚠️ Error: {str(e)[:100]}", True)
        elif cb.message:
            try: await cb.message.reply_text(f"⚠️ <b>Button Error:</b> <code>{html.escape(str(e)[:250])}</code>", parse_mode=ParseMode.HTML)
            except Exception: pass


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    if isinstance(err, (Conflict, NetworkError)):
        logger.warning("Transient error: %s", err); return
    logger.error("Unhandled error:", exc_info=err)
    try: await context.bot.send_message(OWNER_ID, f"⚠️ <b>Error:</b> <code>{html.escape(str(err)[:300])}</code>", parse_mode=ParseMode.HTML)
    except Exception: pass


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    app = ApplicationBuilder().token(BOT_TOKEN).post_init(on_startup).build()
    app.add_error_handler(global_error_handler)
    app.add_handler(CommandHandler(["start", "help"], start_or_help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("connect", connect_cmd))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_members))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, unknown_group_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST, handle_channel_post))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_pm_input))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, search_in_group))
    print("🚀 Ultimate Human A-to-Z Bot chalu ho gaya hai!")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
