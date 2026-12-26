import asyncio
import html
import json
import logging
import os
import random
import re
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote_plus
from pymongo import MongoClient
from telegram import (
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
logger = logging.getLogger(__name__)

# ================= ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
OWNER_ID = int(os.environ["OWNER_ID"].strip())
MONGO_URI = os.environ["MONGO_URI"].strip()
PORT = int(os.environ.get("PORT", 8000))
# =========================================================

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
DEFAULT_PAID_MSG = (
    "💎 <b>High Quality (HD / 720p / 1080p / 4K)</b> मूवीज़ हमारे <b>Paid Membership</b> में उपलब्ध हैं!\n"
    "कृपया हाई-क्वालिटी के लिए हमारे <b>Admin</b> से रिक्वेस्ट करें।"
)

main_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
main_db = main_client["movie_search_bot_v2"]
bot_cfg_col = main_db["bot_config"]
auth_users_col = main_db["authorized_users"]
user_dbs_col = main_db["user_dbs"]
group_routes_col = main_db["group_routes"]
channel_routes_col = main_db["channel_routes"]

db_clients = {OWNER_ID: main_client}
user_input_state = {}
import_states = {}
index_states = {}
conflict_count = 0

# ================= SMART HINGLISH DICTIONARIES =================
GREETING_WORDS = {
    "hi", "hii", "hiii", "hello", "helo", "hey", "namaste", "namaskar",
    "good", "morning", "night", "evening", "afternoon", "kaise", "kaisa",
    "haal", "hal", "wassup", "sup", "hlo"
}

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
    "please", "pls", "plz", "plzz", "plzzz", "kindly", "help",
    "movie", "movies", "film", "films", "cinema", "picture", "pic", "series", "webseries", "web",
    "do", "de", "dedo", "dijiye", "dena", "bhejo", "bhej", "send", "upload", "add", "daalo", "dalo", "diye",
    "chahiye", "chiye", "cahiye", "chaie", "chahie", "mujhe", "mujhko", "hame", "humko", "koi", "ek",
    "me", "mein", "main", "m", "ke", "ka", "ki", "ko", "se", "pe", "par", "aur", "or", "ya", "wo", "woh", "ye", "yeh",
    "hai", "hain", "ho", "h", "na", "kya", "kaise", "aise", "vaise", "waisi", "aisi", "jaisa", "jaise",
    "karo", "krdo", "kardo", "kar", "kr", "jaldi", "fast", "abhi", "turant", "link", "links",
    "wala", "wali", "wale", "batao", "btao", "milegi", "milega", "mil", "skti", "sakti", "sakta", "kuch", "kuchh", "sab",
    "nahi", "nhi", "aa", "rhi", "rahi", "raha", "rha", "diya", "bhi", "to", "iss", "is", "poster"
}

EXTRA_LANG_QUALITY = {
    "hindi", "hindie", "hind", "dubbed", "dub", "dual", "audio", "english", "eng", "south",
    "tamil", "telugu", "malayalam", "kannada", "punjabi", "bhojpuri", "marathi",
    "hd", "full", "480p", "720p", "720", "1080p", "1080", "4k", "2k", "uhd", "cam", "hdcam",
    "print", "original", "part", "quality", "fhd", "fullhd", "bluray"
}


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"A-to-Z Smart Movie Bot is Alive!")

    def log_message(self, format, *args):
        return


def start_health_server():
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()


# ================= CONFIG & DB HELPERS =================
def get_global_cfg():
    doc = bot_cfg_col.find_one({"_id": "global"}) or {}
    return {
        "update_channel_id": doc.get("update_channel_id"),
        "update_channel_link": doc.get("update_channel_link", ""),
        "auth_mode": doc.get("auth_mode", True),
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


def _test_mongo_sync(uri: str):
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
    client.admin.command("ping")
    return client


def is_user_authorized(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    if not get_global_cfg()["auth_mode"]:
        return True
    return auth_users_col.find_one({"_id": user_id}) is not None


def format_seconds(sec) -> str:
    sec = int(sec or 0)
    if sec <= 0:
        return "बंद (OFF)"
    if sec < 60:
        return f"{sec} सेकंड"
    if sec < 3600:
        m, r = divmod(sec, 60)
        return f"{m} मिनट" + (f" {r} सेकंड" if r else "")
    h, r = divmod(sec, 3600)
    return f"{h} घंटे" + (f" {r // 60} मिनट" if r // 60 else "")


def parse_time_arg(arg: str) -> int:
    arg = arg.strip().lower()
    if arg.endswith("s"):
        return int(arg[:-1])
    if arg.endswith("m"):
        return int(arg[:-1]) * 60
    if arg.endswith("h"):
        return int(arg[:-1]) * 3600
    return int(arg)


def get_post_link(chat, msg_id: int) -> str:
    if getattr(chat, "username", None):
        return f"https://t.me/{chat.username}/{msg_id}"
    clean_id = str(chat.id).replace("-100", "", 1)
    return f"https://t.me/c/{clean_id}/{msg_id}"


def extract_post_text(post) -> str:
    text = (post.text or post.caption or "").strip()
    file_name = ""
    if post.document and post.document.file_name:
        file_name = post.document.file_name.strip()
    elif post.video and post.video.file_name:
        file_name = post.video.file_name.strip()
    if text and file_name and file_name.lower() not in text.lower():
        return f"{text}\n{file_name}"
    return text or file_name


async def delete_later(bot, chat_id: int, message_ids: list[int], delay: int):
    await asyncio.sleep(delay)
    for mid in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass


async def safe_edit(target, text: str, markup=None):
    try:
        await target.edit_text(
            text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
        )
    except BadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return
        await target.chat.send_message(
            text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
        )


async def is_user_joined(bot, channel_id: int, user_id: int) -> bool:
    if not channel_id:
        return True
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        return member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return True


async def is_chat_admin(bot, chat_id: int, user_id: int, sender_chat=None) -> bool:
    if user_id == OWNER_ID:
        return True
    if user_id == 1087968824 or (sender_chat and sender_chat.id == chat_id):
        return True
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False


def smart_search(tdb, channel_id: int, query: str, limit: int = 8):
    clean_query = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    words = [w for w in clean_query.split() if len(w) >= 1][:7]
    if not words:
        return []
    query_filter = {
        "channel_id": channel_id,
        "$and": [{"title": {"$regex": re.escape(w), "$options": "i"}} for w in words],
    }
    return list(tdb["posts"].find(query_filter).sort("msg_id", -1).limit(limit))


def _fetch_google_suggestions_sync(query: str) -> list[str]:
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&q={quote_plus(query)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=3) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
            return [str(s).strip() for s in data[1] if str(s).strip().lower() != query.lower()][:3]
    return []


async def get_google_suggestions(query: str) -> list[str]:
    try:
        return await asyncio.to_thread(_fetch_google_suggestions_sync, query)
    except Exception:
        return []


# ================= GROUP ASSISTANT REPLY =================
async def reply_assistant_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    text = (
        "🤖 <b>मैं एक Movie/Series Assistant Bot हूँ!</b>\n\n"
        "यहाँ आप किसी भी <b>Movie या Series का नाम</b> लिखकर रिक्वेस्ट कर सकते हैं।\n"
        "🚫 कृपया ग्रुप में कमांड (<code>/</code>) न भेजें।"
    )
    sent_msg = await msg.reply_text(text, parse_mode=ParseMode.HTML)
    asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], 20))


# ================= PM PANEL BUILDERS =================
def build_main_menu(user_id: int, user_name: str):
    has_db = (user_id == OWNER_ID) or (user_dbs_col.find_one({"_id": user_id}) is not None)
    my_groups = list(group_routes_col.find({} if user_id == OWNER_ID else {"owner_id": user_id}))

    role = "👑 Bot Owner" if user_id == OWNER_ID else "✅ Approved User"
    db_txt = "✅ Connected" if has_db else "❌ सेट नहीं है"

    text = (
        f"👋 नमस्ते <b>{html.escape(user_name)}</b>!\n\n"
        f"🎛️ <b>Bot Control Panel (PM)</b>\n"
        f"• स्टेटस: <b>{role}</b>\n"
        f"• Database: <b>{db_txt}</b>\n"
        f"• जुड़े हुए Groups: <b>{len(my_groups)}</b>\n\n"
        f"👇 नीचे दिए गए बटन से सब कुछ कंट्रोल करें:"
    )

    buttons = []
    if user_id == OWNER_ID:
        buttons.append([InlineKeyboardButton("👑 Owner Control Panel", callback_data="own:menu")])

    buttons.append([InlineKeyboardButton(f"⚙️ My Group Settings ({len(my_groups)})", callback_data="dm:groups")])

    if user_id != OWNER_ID:
        buttons.append([InlineKeyboardButton("🗄️ Set / Change My Database", callback_data="dm:setdb")])

    buttons.append([
        InlineKeyboardButton("➕ Connect Group", callback_data="dm:connecthelp"),
        InlineKeyboardButton("📖 Guide / Help", callback_data="dm:guide"),
    ])
    return text, InlineKeyboardMarkup(buttons)


def build_group_panel(tdb, cfg: dict):
    gid = cfg["_id"]
    cid = cfg["channel_id"]
    total_posts = tdb["posts"].count_documents({"channel_id": cid})
    fsub_on = bool(cfg.get("force_sub", False)) and bool(cfg.get("channel_link"))
    del_nf = bool(cfg.get("del_notfound", False))
    notice_on = bool(cfg.get("notice_on", True))
    smart_talk = bool(cfg.get("smart_talk", True))
    raw_time = cfg.get("delete_time")
    dtime = format_seconds(300 if raw_time is None else raw_time)
    ad_txt = str(cfg.get("ad_text") or "").strip()
    paid_txt = str(cfg.get("paid_msg") or "").strip()
    adm_cnt = len(cfg.get("admins") or [])

    text = (
        f"⚙️ <b>Group Settings: {html.escape(str(cfg.get('title') or 'Group'))}</b>\n\n"
        f"🆔 Group ID: <code>{gid}</code>\n"
        f"📢 Channel ID: <code>{cid}</code>\n"
        f"🎬 कुल Movies/Series: <b>{total_posts}</b>\n"
        f"⏱️ Auto-Delete: <b>{dtime}</b>\n"
        f"🔒 Force-Join: <b>{'ON ✅' if fsub_on else 'OFF ❌'}</b>\n"
        f"🔗 Join Link: {html.escape(str(cfg.get('channel_link') or 'सेट नहीं'))}\n"
        f"🗑️ Not-Found Delete: <b>{'ON ✅' if del_nf else 'OFF ❌'}</b>\n"
        f"📢 New Movie Notice: <b>{'ON ✅' if notice_on else 'OFF ❌'}</b>\n"
        f"🤖 Smart Talk: <b>{'ON ✅' if smart_talk else 'OFF ❌'}</b>\n"
        f"💎 Paid Msg: {'Custom सेट ✅' if paid_txt else 'Default सेट ✅'}\n"
        f"📣 Ad/Promo: {html.escape(ad_txt[:40]) if ad_txt else 'कोई नहीं'}\n"
        f"👮 DM Alert Admins: <b>{adm_cnt}</b>"
    )

    buttons = [
        [
            InlineKeyboardButton("⏱️ Auto-Delete Time", callback_data=f"gset:time:{gid}"),
            InlineKeyboardButton(f"🔒 Force-Join: {'ON' if cfg.get('force_sub') else 'OFF'}", callback_data=f"gtog:fsub:{gid}"),
        ],
        [
            InlineKeyboardButton("🔗 Channel Join Link", callback_data=f"gset:link:{gid}"),
            InlineKeyboardButton(f"🗑️ Not-Found Del: {'ON' if del_nf else 'OFF'}", callback_data=f"gtog:nf:{gid}"),
        ],
        [
            InlineKeyboardButton(f"📢 Movie Notice: {'ON' if notice_on else 'OFF'}", callback_data=f"gtog:not:{gid}"),
            InlineKeyboardButton(f"🤖 Smart Talk: {'ON' if smart_talk else 'OFF'}", callback_data=f"gtog:talk:{gid}"),
        ],
        [
            InlineKeyboardButton("💎 Paid Membership", callback_data=f"gset:paid:{gid}"),
            InlineKeyboardButton("📣 Set Ad / Promo", callback_data=f"gset:ad:{gid}"),
        ],
        [
            InlineKeyboardButton(f"👮 Manage Admins ({adm_cnt})", callback_data=f"gadm:list:{gid}"),
            InlineKeyboardButton("📥 Index Old Movies", callback_data=f"gidx:ask:{gid}"),
        ],
        [
            InlineKeyboardButton("🔄 Refresh", callback_data=f"grp:{gid}"),
            InlineKeyboardButton("🔌 Disconnect", callback_data=f"gdis:ask:{gid}"),
        ],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")],
    ]
    return text, InlineKeyboardMarkup(buttons)


def build_owner_panel():
    g_cfg = get_global_cfg()
    uchan = g_cfg.get("update_channel_id")
    ulink = g_cfg.get("update_channel_link") or "सेट नहीं"
    auth_on = g_cfg.get("auth_mode", True)

    text = (
        f"👑 <b>Owner Control Panel</b>\n\n"
        f"🔐 <b>Permission Lock (AuthMode):</b> {'ON ✅ (सिर्फ Allowed यूज़र्स)' if auth_on else 'OFF ❌ (कोई भी यूज़ कर सकता है)'}\n"
        f"📢 <b>Update Channel (DM Lock):</b> <code>{uchan or 'सेट नहीं'}</code>\n"
        f"🔗 <b>Update Link:</b> {html.escape(str(ulink))}\n\n"
        f"📊 <b>Global Stats:</b>\n"
        f"• कुल Groups: <b>{group_routes_col.count_documents({})}</b>\n"
        f"• Approved Users: <b>{auth_users_col.count_documents({})}</b>\n"
        f"• Custom DB Users: <b>{user_dbs_col.count_documents({})}</b>\n"
        f"• आपकी Main DB Posts: <b>{main_db['posts'].count_documents({})}</b>"
    )

    buttons = [
        [InlineKeyboardButton(f"🔐 Permission Lock: {'ON ✅' if auth_on else 'OFF ❌'}", callback_data="own:togauth")],
        [
            InlineKeyboardButton("✅ Allow User", callback_data="own:allow"),
            InlineKeyboardButton("❌ Remove User", callback_data="own:disallow"),
        ],
        [InlineKeyboardButton("👥 Allowed Users List", callback_data="own:list")],
        [
            InlineKeyboardButton("📢 Set Update Channel", callback_data="own:setupd"),
            InlineKeyboardButton("🗑️ Clear Update", callback_data="own:clrupd"),
        ],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")],
    ]
    return text, InlineKeyboardMarkup(buttons)


async def check_dm_access(target_msg, user, bot) -> bool:
    if user.id == OWNER_ID:
        return True

    g_cfg = get_global_cfg()
    uchan_id = g_cfg.get("update_channel_id")
    ulink = g_cfg.get("update_channel_link")

    if uchan_id and ulink and not await is_user_joined(bot, uchan_id, user.id):
        buttons = [
            [InlineKeyboardButton("📢 Join Update Channel", url=ulink)],
            [InlineKeyboardButton("🔄 Join कर लिया, आगे बढ़ें", callback_data="dm:fsub")],
        ]
        await target_msg.reply_text(
            f"🔒 <b>{html.escape(user.first_name)}</b>, इस बॉट को इस्तेमाल करने के लिए पहले हमारा <b>Update Channel Join</b> करें!",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode=ParseMode.HTML,
        )
        return False

    if not is_user_authorized(user.id):
        buttons = [[InlineKeyboardButton("🔄 Permission Check करें", callback_data="dm:authcheck")]]
        await target_msg.reply_text(
            f"🔐 <b>Permission ज़रूरी है!</b>\n\n"
            f"इस बॉट को अपने ग्रुप और चैनल में इस्तेमाल करने के लिए पहले <b>Bot Owner</b> से Permission लें।\n"
            f"🆔 आपकी User ID: <code>{user.id}</code>\n\n"
            f"<i>Owner द्वारा आपकी ID Allow करने के बाद नीचे वाला बटन दबाएं।</i>",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode=ParseMode.HTML,
        )
        return False

    return True


# ================= ENTRY COMMANDS =================
async def start_or_help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    user_input_state.pop(user.id, None)

    if msg.chat.type != "private":
        if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
            await reply_assistant_only(update, context)
            return
        sent = await msg.reply_text(
            "🎛️ सभी Settings और Buttons बॉट के <b>Personal DM</b> में हैं—वहाँ जाकर <code>/start</code> दबाएं!",
            parse_mode=ParseMode.HTML,
        )
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    if not await check_dm_access(msg, user, context.bot):
        return

    text, markup = build_main_menu(user.id, user.first_name or "User")
    await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    if msg.chat.type == "private":
        await start_or_help_cmd(update, context)
        return

    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return

    route = group_routes_col.find_one({"_id": msg.chat.id})
    bot_adm = "✅ Admin" if await is_chat_admin(context.bot, msg.chat.id, context.bot.id) else "❌ Admin नहीं है"
    if not route:
        txt = (
            f"📊 <b>Group Status:</b>\n"
            f"• Group ID: <code>{msg.chat.id}</code>\n"
            f"• Bot Status: {bot_adm}\n"
            f"• Channel Connection: ❌ <b>Connected नहीं है!</b>\n\n"
            f"👉 जोड़ने के लिए अपने Channel से 1 पोस्ट यहाँ Forward करके Reply में <code>/connect</code> लिखें।"
        )
    else:
        tdb = get_tenant_db(route["owner_id"])
        cnt = tdb["posts"].count_documents({"channel_id": route["channel_id"]}) if tdb is not None else 0
        txt = (
            f"📊 <b>Group Status:</b>\n"
            f"• Group ID: <code>{msg.chat.id}</code>\n"
            f"• Connected Channel: <code>{route['channel_id']}</code>\n"
            f"• Bot Status: {bot_adm}\n"
            f"• Channel Movies: <b>{cnt}</b>"
        )
    sent = await msg.reply_text(txt, parse_mode=ParseMode.HTML)
    asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 25))


async def connect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user

    if msg.chat.type == "private":
        if not await check_dm_access(msg, user, context.bot):
            return
        await msg.reply_text(
            "📌 <b>Group और Channel Connect करने के लिए:</b>\n"
            "1. अपने Group और Channel में बॉट को Admin बनाएं।\n"
            "2. अपने Channel से 1 पोस्ट Group में Forward करें और उस पर Reply करके लिखें: <code>/connect</code>\n"
            "3. फिर यहाँ PM में आकर <b>My Group Settings</b> बटन से सब सेट करें!",
            parse_mode=ParseMode.HTML,
        )
        return

    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return

    if user.id == 1087968824:
        sent = await msg.reply_text("⚠️ कृपया Group में <b>Anonymous Mode</b> बंद करके अपने असली अकाउंट से <code>/connect</code> चलाएं।", parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    if not is_user_authorized(user.id):
        sent = await msg.reply_text("🔐 पहले Bot Owner से बॉट यूज़ करने की Permission लें (DM में /start दबाकर अपनी ID देखें)।")
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    tdb = get_tenant_db(user.id)
    if tdb is None:
        sent = await msg.reply_text("⚠️ पहले बॉट के Personal DM में जाकर <b>Set My Database</b> बटन से अपना MongoDB Database जोड़ें!", parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    channel_id = None
    replied = msg.reply_to_message
    if replied and isinstance(replied.forward_origin, MessageOriginChannel):
        channel_id = replied.forward_origin.chat.id
    elif context.args:
        try:
            channel_id = int(context.args[0])
        except ValueError:
            pass

    if not channel_id:
        sent = await msg.reply_text(
            "📌 अपने Channel से 1 पोस्ट इस ग्रुप में Forward करें और उस पर Reply में <code>/connect</code> लिखें (या <code>/connect -100ChannelID</code>)।",
            parse_mode=ParseMode.HTML,
        )
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20))
        return

    existing_c = channel_routes_col.find_one({"_id": channel_id})
    if existing_c and existing_c["owner_id"] != user.id and user.id != OWNER_ID:
        sent = await msg.reply_text("❌ यह चैनल पहले से किसी दूसरे यूज़र के Database से जुड़ा है।")
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    try:
        bot_member = await context.bot.get_chat_member(channel_id, context.bot.id)
        if bot_member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            sent = await msg.reply_text("❌ पहले मुझे उस चैनल में <b>Admin</b> बनाएं!", parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
            return
    except Exception:
        sent = await msg.reply_text("❌ मैं उस चैनल तक नहीं पहुँच पा रहा हूँ। पक्का करें कि मैं वहाँ Admin हूँ।")
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    if not await is_chat_admin(context.bot, channel_id, user.id):
        sent = await msg.reply_text("❌ सुरक्षा नियम: आप खुद भी उस चैनल के Admin होने चाहिए।")
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))
        return

    existing_g = tdb["groups"].find_one({"_id": msg.chat.id})
    admins = (existing_g.get("admins") or []) if existing_g else []
    if not any(a["user_id"] == user.id for a in admins):
        admins.append({"user_id": user.id, "name": user.first_name or "Admin"})

    group_routes_col.update_one({"_id": msg.chat.id}, {"$set": {"owner_id": user.id, "channel_id": channel_id}}, upsert=True)
    channel_routes_col.update_one({"_id": channel_id}, {"$set": {"owner_id": user.id}}, upsert=True)

    tdb["groups"].update_one(
        {"_id": msg.chat.id},
        {
            "$set": {
                "title": msg.chat.title or "Group",
                "owner_id": user.id,
                "channel_id": channel_id,
                "admins": admins,
            },
            "$setOnInsert": {
                "channel_link": "",
                "force_sub": False,
                "delete_time": 300,
                "del_notfound": True,
                "notice_on": True,
                "smart_talk": True,
                "paid_msg": "",
                "ad_text": "",
            },
        },
        upsert=True,
    )
    sent = await msg.reply_text(
        "✅ <b>चैनल सफलतापूर्वक जुड़ गया है!</b>\n\nअब बॉट के <b>Personal DM</b> में जाकर <code>/start</code> दबाएं—वहाँ सारे Settings Buttons खुल जाएंगे!",
        parse_mode=ParseMode.HTML,
    )
    asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20))


# ================= INDEXING WORKER =================
async def run_index_job(bot, tdb, user_id: int, dm_chat_id: int, gid: int, channel_id: int, status_msg_id: int, start_id: int, end_id: int):
    checked = saved = skipped = 0
    total = (end_id - start_id) + 1
    state = index_states[user_id]
    stop_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🛑 Indexing रोकें", callback_data="gidx:stop")]])

    try:
        chan_chat = await bot.get_chat(channel_id)
        mid = start_id
        while mid <= end_id and state["running"]:
            try:
                fwd = await bot.forward_message(chat_id=dm_chat_id, from_chat_id=channel_id, message_id=mid, disable_notification=True)
                text = extract_post_text(fwd)
                if text:
                    link = get_post_link(chan_chat, mid)
                    tdb["posts"].update_one(
                        {"_id": f"{channel_id}:{mid}"},
                        {"$set": {"channel_id": channel_id, "msg_id": mid, "title": text, "link": link}},
                        upsert=True,
                    )
                    saved += 1
                else:
                    skipped += 1
                try:
                    await bot.delete_message(chat_id=dm_chat_id, message_id=fwd.message_id)
                except Exception:
                    pass
                checked += 1
                mid += 1
                await asyncio.sleep(1.2)
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                continue
            except BadRequest:
                skipped += 1
                checked += 1
                mid += 1
                await asyncio.sleep(0.35)
            except Exception:
                skipped += 1
                checked += 1
                mid += 1
                await asyncio.sleep(0.5)

            if checked % 15 == 0 or mid > end_id:
                try:
                    await bot.edit_message_text(
                        chat_id=dm_chat_id,
                        message_id=status_msg_id,
                        text=(
                            f"⏳ <b>Indexing चल रही है...</b>\n\n"
                            f"📊 Checked: <b>{checked} / {total}</b>\n"
                            f"✅ Saved: <b>{saved}</b>\n"
                            f"⚠️ Skipped: <b>{skipped}</b>"
                        ),
                        reply_markup=stop_markup,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        total_db = tdb["posts"].count_documents({"channel_id": channel_id})
        title_txt = "✅ Indexing पूरी हुई!" if state["running"] else "🛑 Indexing रोक दी गई!"
        done_markup = InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Group Settings में जाएं", callback_data=f"grp:{gid}")]])
        await bot.edit_message_text(
            chat_id=dm_chat_id,
            message_id=status_msg_id,
            text=f"<b>{title_txt}</b>\n\n📊 Checked: <b>{checked}</b>\n✅ Saved: <b>{saved}</b>\n🎬 कुल Movies/Series: <b>{total_db}</b>",
            reply_markup=done_markup,
            parse_mode=ParseMode.HTML,
        )
    finally:
        state["running"] = False
        state["task"] = None


# ================= DM INPUT & BATCH FORWARD =================
async def send_import_summary(bot, user_id: int):
    await asyncio.sleep(3)
    st = import_states.get(user_id)
    if not st or st["count"] <= 0:
        return
    count, chat_id = st["count"], st["chat_id"]
    st["count"] = 0
    st["task"] = None
    await bot.send_message(chat_id=chat_id, text=f"✅ <b>{count} पुरानी Posts</b> आपके Database में सेव हो गईं!", parse_mode=ParseMode.HTML)


async def handle_pm_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    if not msg or msg.from_user.is_bot:
        return

    if not await check_dm_access(msg, user, context.bot):
        return

    st = user_input_state.get(user.id)

    if st:
        action = st["action"]
        gid = st.get("gid")
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="dm:cancel")]])

        if action == "setdb":
            uri = (msg.text or "").strip()
            if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")):
                await msg.reply_text("⚠️ सही MongoDB URI भेजें (जो `mongodb+srv://` से शुरू हो)।", reply_markup=cancel_btn)
                return
            wait_msg = await msg.reply_text("⏳ आपके Database से कनेक्शन चेक किया जा रहा है...")
            try:
                new_client = await asyncio.to_thread(_test_mongo_sync, uri)
            except Exception as e:
                await wait_msg.edit_text(
                    f"❌ कनेक्ट नहीं हो पाया! Username/Password और Network Access (<code>0.0.0.0/0</code>) जांचें।\n"
                    f"Error: <code>{html.escape(str(e)[:120])}</code>",
                    reply_markup=cancel_btn,
                    parse_mode=ParseMode.HTML,
                )
                return

            old_c = db_clients.get(user.id)
            if old_c is not None and old_c is not main_client:
                try:
                    old_c.close()
                except Exception:
                    pass
            db_clients[user.id] = new_client
            user_dbs_col.update_one({"_id": user.id}, {"$set": {"mongo_uri": uri}}, upsert=True)
            user_input_state.pop(user.id, None)
            await wait_msg.edit_text(
                "✅ <b>आपका MongoDB Database सफलतापूर्वक जुड़ गया!</b>",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]),
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "own_allow" and user.id == OWNER_ID:
            uid = None
            if isinstance(msg.forward_origin, MessageOriginUser):
                uid = msg.forward_origin.sender_user.id
            elif msg.text:
                try:
                    uid = int(msg.text.strip())
                except ValueError:
                    pass
            if not uid:
                await msg.reply_text("⚠️ सही User ID भेजें या उस यूज़र का मैसेज यहाँ Forward करें।", reply_markup=cancel_btn)
                return
            auth_users_col.update_one({"_id": uid}, {"$set": {"allowed": True}}, upsert=True)
            user_input_state.pop(user.id, None)
            await msg.reply_text(
                f"✅ User <code>{uid}</code> को Permission दे दी गई है!",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👑 Owner Panel", callback_data="own:menu")]]),
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "own_disallow" and user.id == OWNER_ID:
            try:
                uid = int((msg.text or "").strip())
            except ValueError:
                await msg.reply_text("⚠️ सही User ID नंबर भेजें।", reply_markup=cancel_btn)
                return
            auth_users_col.delete_one({"_id": uid})
            user_input_state.pop(user.id, None)
            await msg.reply_text(
                f"🗑️ User <code>{uid}</code> की Permission हटा दी गई है।",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👑 Owner Panel", callback_data="own:menu")]]),
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "own_setupd" and user.id == OWNER_ID:
            parts = (msg.text or "").strip().split()
            if len(parts) < 2:
                await msg.reply_text("⚠️ इस फॉर्मेट में भेजें:\n<code>-100ChannelID https://t.me/Link</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML)
                return
            try:
                uchan_id = int(parts[0])
                ulink = parts[1]
                if ulink.startswith("@"):
                    ulink = f"https://t.me/{ulink[1:]}"
            except ValueError:
                await msg.reply_text("⚠️ सही Channel ID और Link भेजें।", reply_markup=cancel_btn)
                return
            bot_cfg_col.update_one({"_id": "global"}, {"$set": {"update_channel_id": uchan_id, "update_channel_link": ulink}}, upsert=True)
            user_input_state.pop(user.id, None)
            await msg.reply_text(
                f"✅ Update Channel सेट हो गया!\n🔗 {html.escape(ulink)}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👑 Owner Panel", callback_data="own:menu")]]),
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            )
            return

        route = group_routes_col.find_one({"_id": gid}) if gid is not None else None
        if not route or (route["owner_id"] != user.id and user.id != OWNER_ID):
            user_input_state.pop(user.id, None)
            return
        tdb = get_tenant_db(route["owner_id"])
        cfg = tdb["groups"].find_one({"_id": gid}) if tdb is not None else None
        if not cfg:
            user_input_state.pop(user.id, None)
            return

        back_btn = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Group Settings", callback_data=f"grp:{gid}")]])

        if action == "g_link":
            link = (msg.text or "").strip()
            if link.startswith("@"):
                link = f"https://t.me/{link[1:]}"
            if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")):
                await msg.reply_text("⚠️ सही Telegram Link या @Username भेजें।", reply_markup=cancel_btn)
                return
            tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ Join Link सेट हो गया और Force-Join ON कर दिया गया!", reply_markup=back_btn)
            return

        if action == "g_time":
            try:
                sec = parse_time_arg(msg.text or "")
                if sec < 0:
                    raise ValueError
            except ValueError:
                await msg.reply_text("⚠️ सही समय लिखें (जैसे: `30`, `5m`, `1h`, या `0` बंद करने के लिए)।", reply_markup=cancel_btn)
                return
            tdb["groups"].update_one({"_id": gid}, {"$set": {"delete_time": sec}})
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ Auto-Delete Time अब <b>{format_seconds(sec)}</b> सेट हो गया!", reply_markup=back_btn, parse_mode=ParseMode.HTML)
            return

        if action == "g_ad":
            ad = (msg.text or "").strip()
            tdb["groups"].update_one({"_id": gid}, {"$set": {"ad_text": ad}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ आपका Ad/Promo मैसेज सेट हो गया!", reply_markup=back_btn)
            return

        if action == "g_paid":
            pmsg = (msg.text or "").strip()
            tdb["groups"].update_one({"_id": gid}, {"$set": {"paid_msg": pmsg}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ आपका Paid Membership मैसेज सेट हो गया!", reply_markup=back_btn)
            return

        if action == "g_addadmin":
            uid, name = None, "Admin"
            if isinstance(msg.forward_origin, MessageOriginUser):
                u = msg.forward_origin.sender_user
                uid, name = u.id, u.first_name or "Admin"
            elif msg.text:
                parts = msg.text.strip().split()
                try:
                    uid = int(parts[0])
                    name = " ".join(parts[1:]) if len(parts) > 1 else "Admin"
                except ValueError:
                    pass
            if not uid:
                await msg.reply_text("⚠️ सही `UserID Name` भेजें (जैसे `987654321 Rahul`) या उनका मैसेज Forward करें।", reply_markup=cancel_btn)
                return
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != uid]
            admins.append({"user_id": uid, "name": name})
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}})
            user_input_state.pop(user.id, None)
            await msg.reply_text(
                f"✅ <b>{html.escape(name)}</b> (<code>{uid}</code>) को DM Alert Admin में जोड़ दिया गया!\n"
                f"<i>(ध्यान रहे: इन्हें Personal DM पाने के लिए एक बार इस बॉट में /start दबाना होगा।)</i>",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👮 Admins List देखें", callback_data=f"gadm:list:{gid}")]]),
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "g_index":
            if index_states.get(user.id, {}).get("running"):
                await msg.reply_text("⚠️ एक Indexing पहले से चल रही है!", reply_markup=back_btn)
                user_input_state.pop(user.id, None)
                return
            cid = cfg["channel_id"]
            end_id = None
            if isinstance(msg.forward_origin, MessageOriginChannel) and msg.forward_origin.chat.id == cid:
                end_id = msg.forward_origin.message_id
            elif msg.text:
                m = re.search(r"/(\d+)(?:\?.*)?$", msg.text.strip())
                if m:
                    end_id = int(m.group(1))
                else:
                    try:
                        end_id = int(msg.text.strip())
                    except ValueError:
                        pass
            if not end_id or end_id < 1:
                await msg.reply_text("⚠️ अपने चैनल की आख़िरी पोस्ट का Link भेजें या आख़िरी पोस्ट यहाँ Forward करें।", reply_markup=cancel_btn)
                return

            user_input_state.pop(user.id, None)
            status_msg = await msg.reply_text(f"🚀 <b>Indexing शुरू हो रही है...</b> (ID <code>1</code> से <code>{end_id}</code> तक)", parse_mode=ParseMode.HTML)
            index_states[user.id] = {"running": True, "task": None}
            index_states[user.id]["task"] = asyncio.create_task(
                run_index_job(context.bot, tdb, user.id, msg.chat_id, gid, cid, status_msg.message_id, 1, end_id)
            )
            return

    if isinstance(msg.forward_origin, MessageOriginChannel):
        chan_id = msg.forward_origin.chat.id
        c_route = channel_routes_col.find_one({"_id": chan_id})
        if not c_route or (c_route["owner_id"] != user.id and user.id != OWNER_ID):
            return
        if not await is_chat_admin(context.bot, chan_id, user.id):
            return
        tdb = get_tenant_db(c_route["owner_id"])
        if tdb is None:
            return
        text = extract_post_text(msg)
        if not text:
            return
        link = get_post_link(msg.forward_origin.chat, msg.forward_origin.message_id)
        tdb["posts"].update_one(
            {"_id": f"{chan_id}:{msg.forward_origin.message_id}"},
            {"$set": {"channel_id": chan_id, "msg_id": msg.forward_origin.message_id, "title": text, "link": link}},
            upsert=True,
        )
        st_imp = import_states.setdefault(user.id, {"count": 0, "task": None, "chat_id": msg.chat_id})
        st_imp["count"] += 1
        st_imp["chat_id"] = msg.chat_id
        if st_imp["task"] and not st_imp["task"].done():
            st_imp["task"].cancel()
        st_imp["task"] = asyncio.create_task(send_import_summary(context.bot, user.id))
        return

    text, markup = build_main_menu(user.id, user.first_name or "User")
    await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


# ================= CHANNEL UPDATES & ADMIN DM ALERTS =================
async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    is_new = update.channel_post is not None
    post = update.channel_post or update.edited_channel_post
    if not post:
        return
    c_route = channel_routes_col.find_one({"_id": post.chat.id})
    if not c_route:
        return
    tdb = get_tenant_db(c_route["owner_id"])
    if tdb is None:
        return
    connected_groups = list(tdb["groups"].find({"channel_id": post.chat.id}))
    if not connected_groups:
        return
    text = extract_post_text(post)
    if not text:
        return
    link = get_post_link(post.chat, post.message_id)
    tdb["posts"].update_one(
        {"_id": f"{post.chat.id}:{post.message_id}"},
        {"$set": {"channel_id": post.chat.id, "msg_id": post.message_id, "title": text, "link": link}},
        upsert=True,
    )
    if is_new:
        preview = "\n".join(text.split("\n")[:2]).strip()[:180]
        base_notice = (
            f"📢 <b>नया अपडेट (New Added)!</b>\n\n"
            f"🎬 <b>{html.escape(preview)}</b>\n\n"
            f"✅ <i>यह Post हमारे चैनल में Add हो चुकी है!</i>"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=link)]])
        for grp in connected_groups:
            if grp.get("notice_on", True):
                try:
                    raw_t = grp.get("delete_time")
                    g_delay = 300 if raw_t is None else int(raw_t)
                    notice_text = base_notice
                    if g_delay > 0:
                        notice_text += f"\n\n⏳ <i>यह नोटिस {format_seconds(g_delay)} में अपने आप डिलीट हो जाएगा।</i>"
                    sent_notice = await context.bot.send_message(
                        chat_id=grp["_id"],
                        text=notice_text,
                        reply_markup=markup,
                        parse_mode=ParseMode.HTML,
                    )
                    if g_delay > 0:
                        asyncio.create_task(delete_later(context.bot, grp["_id"], [sent_notice.message_id], g_delay))
                except Exception:
                    pass


async def notify_admins_dm(bot, group_cfg: dict, query: str, requester, photo_file_id: str = None):
    admins = group_cfg.get("admins") or []
    if not admins and group_cfg.get("owner_id"):
        admins = [{"user_id": group_cfg["owner_id"], "name": "Admin"}]

    g_title = html.escape(str(group_cfg.get("title") or "Group"))
    req_link = f"<a href='tg://user?id={requester.id}'>{html.escape(requester.first_name or 'User')}</a>"

    if photo_file_id:
        dm_text = (
            f"📸 <b>नया Google Poster / Screenshot Request!</b>\n\n"
            f"👥 <b>ग्रुप:</b> {g_title}\n"
            f"👤 <b>यूज़र:</b> {req_link}\n"
            f"💬 <b>कैप्शन:</b> {html.escape(query or 'कोई नाम नहीं लिखा')}\n\n"
            f"कृपया इस पोस्टर की मूवी चैनल में Add कर दें!"
        )
    else:
        dm_text = (
            f"📩 <b>नई Movie/Series Request!</b>\n\n"
            f"🎬 <b>नाम:</b> <code>{html.escape(query)}</code>\n"
            f"👥 <b>ग्रुप:</b> {g_title}\n"
            f"👤 <b>यूज़र:</b> {req_link}\n\n"
            f"❌ यह अभी चैनल में उपलब्ध नहीं है। कृपया इसे चैनल में Add कर दें!"
        )

    for adm in admins:
        try:
            if photo_file_id:
                await bot.send_photo(chat_id=adm["user_id"], photo=photo_file_id, caption=dm_text, parse_mode=ParseMode.HTML)
            else:
                await bot.send_message(chat_id=adm["user_id"], text=dm_text, parse_mode=ParseMode.HTML)
        except Exception:
            pass


def get_paid_text(group_cfg: dict) -> str:
    custom = str(group_cfg.get("paid_msg") or "").strip()
    return html.escape(custom) if custom else DEFAULT_PAID_MSG


def build_found_response(query: str, results: list, group_cfg: dict, smart_tip: bool = False, ask_quality: bool = False):
    raw_time = group_cfg.get("delete_time")
    delay = 300 if raw_time is None else int(raw_time)
    ad_text = str(group_cfg.get("ad_text") or "").strip()
    buttons = []
    for item in results:
        first_line = item["title"].split("\n")[0].strip()
        buttons.append([InlineKeyboardButton(text=f"🎬 {first_line[:45]}{'...' if len(first_line) > 45 else ''}", url=item["link"])])

    if smart_tip:
        text = (
            f"💡 <i>दोस्त, अगली बार सिर्फ मूवी का नाम लिखें (जैसे: <code>{html.escape(query)}</code>)—'दो/भेजो/हिंदी में' मत लिखें!</i>\n\n"
            f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे रिजल्ट मिले हैं 👇"
        )
    else:
        text = f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे दिए गए रिजल्ट मिले हैं 👇"

    if ask_quality:
        text += f"\n\n{get_paid_text(group_cfg)}"
    if ad_text:
        text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0:
        text += f"\n\n⏳ <i>यह मैसेज {format_seconds(delay)} में अपने आप डिलीट हो जाएगा।</i>"
    return text, InlineKeyboardMarkup(buttons)


async def build_not_found_response(tdb, group_id: int, user_id: int, user_msg_id: int, query: str, group_cfg: dict, ask_quality: bool = False):
    suggestions = await get_google_suggestions(query)
    key = f"s:{group_id}:{user_id}:{user_msg_id}"
    if suggestions:
        tdb["pending_searches"].update_one(
            {"_id": key},
            {"$set": {"group_id": group_id, "user_id": user_id, "user_msg_id": user_msg_id, "suggestions": suggestions}},
            upsert=True,
        )

    buttons = []
    for idx, sug in enumerate(suggestions[:2]):
        buttons.append([InlineKeyboardButton(f"✨ क्या आपका मतलब '{sug[:30]}' था?", callback_data=f"sug:{group_id}:{user_id}:{user_msg_id}:{idx}")])
    buttons.append([InlineKeyboardButton("🔍 Google पर सही Spelling देखें", url=f"https://www.google.com/search?q={quote_plus(query + ' movie')}")])

    raw_time = group_cfg.get("delete_time")
    delay = 300 if raw_time is None else int(raw_time)
    ad_text = str(group_cfg.get("ad_text") or "").strip()

    text = (
        f"😔 माफ़ कीजिए, <b>'{html.escape(query)}'</b> अभी चैनल पर उपलब्ध नहीं है।\n\n"
        f"📌 <b>कृपया एक बार Spelling और नाम सही से जांच लें:</b>\n"
        f"• ऊपर <b>Google Suggestion</b> या नीचे Google बटन से सही नाम चेक करें।\n"
        f"• Movie/Series का नाम <b>Year (साल)</b> के साथ लिखें (जैसे: <i>Pushpa 2 2024</i>)।\n"
        f"• या इस मूवी का <b>Google Poster / Screenshot</b> यहाँ भेज दें।\n\n"
        f"📩 <i>आपकी रिक्वेस्ट हमारे एडमिन्स को पर्सनल में भेज दी गई है!</i>"
    )
    if ask_quality:
        text += f"\n\n{get_paid_text(group_cfg)}"
    if ad_text:
        text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0 and group_cfg.get("del_notfound", False):
        text += f"\n⏳ <i>यह मैसेज {format_seconds(delay)} में डिलीट हो जाएगा।</i>"
    return text, InlineKeyboardMarkup(buttons)


async def unknown_group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    if not await is_chat_admin(context.bot, msg.chat.id, update.effective_user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
    else:
        sent = await msg.reply_text("🎛️ सभी Settings बॉट के <b>Personal DM</b> (<code>/start</code>) में बटन से कंट्रोल करें!", parse_mode=ParseMode.HTML)
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15))


# ================= SMART GROUP HANDLER (A-TO-Z) =================
async def search_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    if msg.from_user and msg.from_user.is_bot and msg.from_user.id != 1087968824:
        return

    route = group_routes_col.find_one({"_id": msg.chat_id})
    if not route:
        return
    tdb = get_tenant_db(route["owner_id"])
    if tdb is None:
        return
    cfg = tdb["groups"].find_one({"_id": msg.chat_id})
    if not cfg:
        return

    raw_time = cfg.get("delete_time")
    delay = 300 if raw_time is None else int(raw_time)
    auto_del_chat = delay if delay > 0 else 45
    smart_talk = bool(cfg.get("smart_talk", True))
    chan_id = cfg["channel_id"]
    uid = msg.from_user.id if msg.from_user else 0
    uname = html.escape(msg.from_user.first_name if msg.from_user else "दोस्त")

    query = (msg.text or msg.caption or "").strip()

    # 1. Google Poster / Screenshot Photo Handler
    if msg.photo:
        photo_id = msg.photo[-1].file_id
        clean_words = re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split()
        core_words = [w for w in clean_words if w not in REQUEST_FILLERS]
        non_lang_words = [w for w in core_words if w not in EXTRA_LANG_QUALITY]

        # Agar photo ke caption mein movie ka naam likha hai to pehle search karein
        if non_lang_words:
            for q_try in (query, " ".join(core_words), " ".join(non_lang_words)):
                if q_try and len(q_try) >= 2:
                    results = smart_search(tdb, chan_id, q_try)
                    if results:
                        text, markup = build_found_response(q_try, results, cfg)
                        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                        if delay > 0:
                            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
                        return

        # Poster/Screenshot ko sidha Admins ke DM mein bhejna + User ko reply
        if msg.from_user:
            asyncio.create_task(notify_admins_dm(context.bot, cfg, query, msg.from_user, photo_file_id=photo_id))

        poster_replies = [
            f"📸 <b>{uname}</b>, आपका Google Poster / Screenshot मिल गया है!\n✅ इसे हमारे <b>Admins</b> को भेज दिया गया है—जल्द ही मूवी चैनल में Add हो जाएगी।",
            f"🖼️ बढ़िया <b>{uname}</b>! पोस्टर देखने के बाद हमारे Admins मूवी अपलोड कर देंगे। जैसे ही आएगी, ग्रुप में अपने आप नोटिस आ जाएगा!",
        ]
        reply_txt = random.choice(poster_replies)
        if not non_lang_words:
            reply_txt += "\n\n💡 <i>अगर आपको इस मूवी का नाम भी पता है, तो कृपया नाम लिखकर भी भेज दें!</i>"
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel Join रखें", url=cfg["channel_link"])]]) if cfg.get("channel_link") else None
        sent_msg = await msg.reply_text(reply_txt, reply_markup=markup, parse_mode=ParseMode.HTML)
        if delay > 0:
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
        return

    if not query:
        return

    clean_words = re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split()
    if not clean_words:
        return
    word_set = set(clean_words)

    # 2. Conversational Greetings / Thanks / Casual Chat (Varied Replies!)
    if smart_talk:
        if len(clean_words) <= 4 and (word_set & THANKS_WORDS) and all(w in (THANKS_WORDS | REQUEST_FILLERS | GREETING_WORDS | CASUAL_WORDS) for w in clean_words):
            replies = [
                f"😊 आपका बहुत-बहुत स्वागत है <b>{uname}</b>! कोई और Movie/Series चाहिए तो बस नाम लिख दें।",
                f"🙌 मोस्ट वेलकम <b>{uname}</b>! एन्जॉय कीजिए और अगली मूवी के लिए बस नाम भेज दीजिए।",
                f"❤️ खुशी हुई सुनकर <b>{uname}</b>! कभी भी कोई मूवी चाहिए हो तो मुझे बताएं।",
            ]
            sent = await msg.reply_text(random.choice(replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], min(auto_del_chat, 20)))
            return

        if len(clean_words) <= 4 and all(w in (GREETING_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & GREETING_WORDS):
            replies = [
                f"👋 नमस्ते <b>{uname}</b>! बताइए आज कौन-सी Movie या Series देखनी है?",
                f"😊 हेलो <b>{uname}</b>! मैं एकदम बढ़िया हूँ—आपको जो Movie चाहिए उसका नाम + Year लिख दीजिए!",
                f"🎬 स्वागत है <b>{uname}</b>! अपनी पसंदीदा Movie या Web Series का नाम लिखें, मैं तुरंत लिंक लाता हूँ।",
            ]
            sent = await msg.reply_text(random.choice(replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], min(auto_del_chat, 25)))
            return

        if len(clean_words) <= 3 and all(w in (CASUAL_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & CASUAL_WORDS):
            replies = [
                f"👍 जी <b>{uname}</b>! कोई Movie या Series चाहिए तो बस उसका नाम लिखें।",
                f"😊 बिल्कुल <b>{uname}</b>! किसी मूवी का इंतज़ार हो या नाम ढूँढना हो तो मुझे बताएं।",
                f"🎬 ठीक है दोस्त <b>{uname}</b>! जब भी कोई मूवी देखनी हो, नाम यहाँ लिख दीजिएगा।",
            ]
            sent = await msg.reply_text(random.choice(replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent.message_id], min(auto_del_chat, 20)))
            return

    # 3. Force-Sub Check
    if cfg.get("force_sub") and cfg.get("channel_link") and uid != 1087968824:
        if not await is_user_joined(context.bot, chan_id, uid):
            key = f"f:{msg.chat_id}:{uid}:{msg.message_id}"
            tdb["pending_searches"].update_one({"_id": key}, {"$set": {"query": query, "group_id": msg.chat_id, "user_msg_id": msg.message_id}}, upsert=True)
            buttons = [
                [InlineKeyboardButton("📢 Join Channel (यहाँ जुड़ें)", url=cfg["channel_link"])],
                [InlineKeyboardButton("🔄 Join कर लिया, Link दो", callback_data=f"fsub:{msg.chat_id}:{uid}:{msg.message_id}")],
            ]
            sent_msg = await msg.reply_text(
                f"🔒 <b>{uname}</b>, Movie/Series के लिंक या मदद पाने के लिए पहले हमारा <b>Main Channel Join</b> करना ज़रूरी है!",
                reply_markup=InlineKeyboardMarkup(buttons),
                parse_mode=ParseMode.HTML,
            )
            if delay > 0:
                asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
            return

    asked_quality = bool(word_set & QUALITY_KEYWORDS)

    # 4. Pass 1: Direct Search
    results = smart_search(tdb, chan_id, query)
    if results:
        text, markup = build_found_response(query, results, cfg, smart_tip=False, ask_quality=asked_quality)
        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        if delay > 0:
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
        return

    # 5. Pass 2: Smart Filler Stripping
    core_words = [w for w in clean_words if w not in REQUEST_FILLERS]
    non_lang_words = [w for w in core_words if w not in EXTRA_LANG_QUALITY]

    if smart_talk:
        for candidate_words in (core_words, non_lang_words):
            cand = " ".join(candidate_words).strip()
            if cand and len(cand) >= 2 and cand != query.lower():
                results = smart_search(tdb, chan_id, cand)
                if results:
                    text, markup = build_found_response(cand, results, cfg, smart_tip=True, ask_quality=asked_quality)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    if delay > 0:
                        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
                    return

        # 6. Smart Help Intents (Audio/Voice, Video Play, Download, Quality/Paid, Hurry, Suggest, Junk)

        # 6A. Audio / Voice / Language Problem
        if word_set & AUDIO_KEYWORDS:
            audio_replies = [
                (
                    f"🎧 <b>{uname}</b>, अगर वीडियो में <b>आवाज़ (Audio/Voice) नहीं आ रही</b> या भाषा बदलनी है:\n\n"
                    f"1️⃣ Telegram के प्लेयर की जगह वीडियो को <b>MX Player</b> या <b>VLC Player</b> में चलाएं।\n"
                    f"2️⃣ प्लेयर में ऊपर बने <b>Audio (🎵)</b> बटन पर टैप करके <b>Hindi</b> चुनें।\n"
                    f"3️⃣ MKV फाइलों में आवाज़ न आए तो <b>VLC Media Player</b> का इस्तेमाल करें—100% आवाज़ आएगी!"
                ),
                (
                    f"🔊 <b>{uname}</b>, आवाज़/भाषा की दिक्कत के लिए:\n\n"
                    f"• फ़ाइल को पूरा डाउनलोड करके <b>VLC Player</b> या <b>MX Player</b> से खोलें।\n"
                    f"• Audio Track ऑप्शन में जाकर अपनी भाषा (<b>Hindi / English</b>) सेलेक्ट करें।"
                ),
            ]
            sent_msg = await msg.reply_text(random.choice(audio_replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6B. Video Not Playing / Buffering Problem
        if (word_set & VIDEO_KEYWORDS) and (word_set & {"nahi", "nhi", "problem", "issue", "error", "kaise", "play", "vlc", "mx", "ruk", "black", "corrupt"}):
            vid_replies = [
                (
                    f"▶️ <b>{uname}</b>, अगर <b>वीडियो चल नहीं रही है</b> या अटक रही है:\n\n"
                    f"1️⃣ वीडियो को पहले पूरा डाउनलोड होने दें (आधी डाउनलोड फ़ाइल नहीं चलती)।\n"
                    f"2️⃣ <b>Play Store</b> से <b>VLC Player</b> या <b>MX Player</b> इंस्टॉल करके उसमें चलाएं।\n"
                    f"3️⃣ इंटरनेट स्लो होने पर Telegram में वीडियो बफर हो सकता है—फ़ाइल Save करके प्लेयर में खोलें!"
                ),
            ]
            sent_msg = await msg.reply_text(vid_replies[0], parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6C. Download / Link Issue
        if (word_set & DOWNLOAD_KEYWORDS) and len(non_lang_words) <= 2:
            dl_replies = [
                (
                    f"📥 <b>{uname}</b>, मूवी डाउनलोड करने का आसान तरीका:\n\n"
                    f"1️⃣ सबसे पहले हमारे <b>Main Channel</b> को Join करें।\n"
                    f"2️⃣ ग्रुप में सिर्फ मूवी का नाम लिखें -> जो बटन आएगा उस पर क्लिक करें।\n"
                    f"3️⃣ सीधे चैनल की पोस्ट खुल जाएगी, वहां डाउनलोड आइकन (⬇️) दबाएं!"
                ),
                (
                    f"🔗 <b>{uname}</b>, अगर लिंक नहीं खुल रही तो पहले चेक करें कि आपने हमारा <b>Main Channel Join</b> किया है या नहीं—Join करने के बाद लिंक तुरंत खुलेगी!"
                ),
            ]
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel Join करें", url=cfg["channel_link"])]]) if cfg.get("channel_link") else None
            sent_msg = await msg.reply_text(random.choice(dl_replies), reply_markup=markup, parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6D. Quality Only Demand (HD / 720p / 1080p / 4K without movie name) -> Paid Membership
        if asked_quality and len(non_lang_words) == 0:
            sent_msg = await msg.reply_text(f"👋 <b>{uname}</b>,\n\n{get_paid_text(cfg)}", parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6E. Hurry / "Jaldi bhejo" / Waiting
        if (word_set & HURRY_KEYWORDS) and len(non_lang_words) <= 1:
            hurry_replies = [
                f"⏳ थोड़ा सब्र रखें <b>{uname}</b>! आपकी रिक्वेस्ट Admins तक पहुँच चुकी है—जैसे ही अच्छी फाइल अपलोड होगी, ग्रुप में अपने आप नोटिस आ जाएगा!",
                f"🚀 <b>{uname}</b>, हमारे Admins नई मूवी अपलोड करने में लगे हुए हैं! थोड़ा इंतज़ार करें, अपलोड होते ही आपको ग्रुप में लिंक मिल जाएगा।",
                f"😊 बिल्कुल <b>{uname}</b>! बस थोड़ा-सा इंतज़ार कीजिए—Admin फ्री होते ही आपकी मूवी चैनल में Add कर देंगे।",
            ]
            sent_msg = await msg.reply_text(random.choice(hurry_replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6F. Movie Suggestion ("koi achhi movie batao")
        if (word_set & SUGGEST_KEYWORDS) and len(non_lang_words) <= 1:
            sug_replies = [
                f"🎬 <b>{uname}</b>, हमारे चैनल पर रोज़ नई-नई Movies और Series आती हैं! नीचे चैनल खोलकर अपनी पसंद की मूवी चुन लें, या नाम लिखकर पूछें।",
                f"🍿 दोस्त <b>{uname}</b>, आप चैनल में जाकर लेटेस्ट रिलीज़ देख सकते हैं! या किसी खास मूवी का नाम लिखें, मैं तुरंत दे दूँगा।",
            ]
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Channel में Movies देखें", url=cfg["channel_link"])]]) if cfg.get("channel_link") else None
            sent_msg = await msg.reply_text(random.choice(sug_replies), reply_markup=markup, parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

        # 6G. Pure Junk / No Movie Name (Varied Friendly Guidance!)
        if len(non_lang_words) == 0:
            junk_replies = [
                (
                    f"🤖 अरे <b>{uname}</b>, ऐसे नहीं दोस्त! 😅\n"
                    f"आपने <i>'{html.escape(query)}'</i> लिखा है—पर <b>Movie का नाम</b> तो बताया ही नहीं!\n\n"
                    f"📌 <b>सही तरीका:</b> सिर्फ मूवी का नाम + Year लिखें (जैसे: <code>Pushpa 2 2024</code>) या उसका <b>Google Poster</b> भेजें!"
                ),
                (
                    f"😊 <b>{uname}</b>, मुझे समझ नहीं आया कि आपको कौन-सी मूवी चाहिए!\n\n"
                    f"✅ कृपया <i>'ये मूवी दो / हिंदी में दो'</i> की जगह सिर्फ <b>Movie या Series का नाम</b> लिखें (जैसे: <code>Mirzapur Season 3</code>)।"
                ),
                (
                    f"🎬 हेलो <b>{uname}</b>! अगर आपको कोई मूवी चाहिए तो उसका <b>सही नाम</b> या <b>Google Screenshot/Poster</b> यहाँ भेज दें—मैं और हमारे एडमिन्स तुरंत मदद करेंगे!"
                ),
            ]
            sent_msg = await msg.reply_text(random.choice(junk_replies), parse_mode=ParseMode.HTML)
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat))
            return

    # 7. Genuine Movie Not Found -> Google Suggestions + Paid Note (if quality asked) + Admin DM
    clean_req = " ".join(core_words) if (smart_talk and core_words) else query
    if len(clean_req) < 2:
        return

    text, markup = await build_not_found_response(tdb, msg.chat_id, uid, msg.message_id, clean_req, cfg, ask_quality=asked_quality)
    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    if msg.from_user:
        asyncio.create_task(notify_admins_dm(context.bot, cfg, clean_req, msg.from_user))
    if delay > 0 and cfg.get("del_notfound", False):
        asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))


# ================= ALL BUTTON CALLBACKS =================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cb = update.callback_query
    if not cb:
        return
    user = cb.from_user
    data = cb.data or ""
    answered = False
    logger.info("CALLBACK: data=%s user=%s chat=%s", data, user.id, cb.message.chat_id if cb.message else None)

    async def answer_once(txt=None, alert=False):
        nonlocal answered
        if not answered:
            answered = True
            try:
                await cb.answer(txt, show_alert=alert)
            except Exception:
                pass

    try:
        if data.startswith("fsub:") or data.startswith("sug:"):
            parts = data.split(":")
            action = parts[0]
            group_id, target_uid, user_msg_id = int(parts[1]), int(parts[2]), int(parts[3])
            if user.id != target_uid:
                await answer_once("⚠️ यह बटन आपके लिए नहीं है! खुद Movie का नाम लिखें।", True)
                return
            route = group_routes_col.find_one({"_id": group_id})
            tdb = get_tenant_db(route["owner_id"]) if route is not None else None
            cfg = tdb["groups"].find_one({"_id": group_id}) if tdb is not None else None
            if not cfg:
                await answer_once("⚠️ ग्रुप डेटा नहीं मिला।", True)
                return
            raw_time = cfg.get("delete_time")
            delay = 300 if raw_time is None else int(raw_time)

            if action == "fsub":
                if not await is_user_joined(context.bot, cfg["channel_id"], user.id):
                    await answer_once("❌ आपने अभी तक चैनल Join नहीं किया है! पहले Join करें।", True)
                    return
                key = f"f:{group_id}:{target_uid}:{user_msg_id}"
                doc = tdb["pending_searches"].find_one({"_id": key})
                if not doc:
                    await answer_once("⏳ यह रिक्वेस्ट पुरानी हो चुकी है।", True)
                    return
                tdb["pending_searches"].delete_one({"_id": key})
                await answer_once("✅ चैनल Join करने के लिए धन्यवाद!")
                results = smart_search(tdb, cfg["channel_id"], doc["query"])
                if results:
                    text, markup = build_found_response(doc["query"], results, cfg)
                    await safe_edit(cb.message, text, markup)
                    if delay > 0:
                        asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))
                else:
                    text, markup = await build_not_found_response(tdb, group_id, target_uid, user_msg_id, doc["query"], cfg)
                    await safe_edit(cb.message, text, markup)
                    asyncio.create_task(notify_admins_dm(context.bot, cfg, doc["query"], user))
                    if delay > 0 and cfg.get("del_notfound", False):
                        asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))
            else:
                idx = int(parts[4])
                key = f"s:{group_id}:{target_uid}:{user_msg_id}"
                doc = tdb["pending_searches"].find_one({"_id": key})
                if not doc or idx >= len(doc.get("suggestions", [])):
                    await answer_once("⏳ यह बटन पुराना हो चुका है।", True)
                    return
                sug_query = doc["suggestions"][idx]
                results = smart_search(tdb, cfg["channel_id"], sug_query)
                if results:
                    tdb["pending_searches"].delete_one({"_id": key})
                    await answer_once("✅ सही स्पेलिंग मिल गई!")
                    text, markup = build_found_response(sug_query, results, cfg)
                    await safe_edit(cb.message, text, markup)
                    if delay > 0:
                        asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))
                else:
                    await answer_once(f"😔 '{sug_query}' भी अभी चैनल में उपलब्ध नहीं है।", True)
            return

        if data == "dm:fsub":
            g_cfg = get_global_cfg()
            if await is_user_joined(context.bot, g_cfg.get("update_channel_id"), user.id):
                await answer_once("✅ Update Channel Join हो गया!")
                if is_user_authorized(user.id):
                    text, markup = build_main_menu(user.id, user.first_name or "User")
                    await safe_edit(cb.message, text, markup)
                else:
                    await safe_edit(
                        cb.message,
                        f"🔐 अब Bot Owner से Permission लें!\n🆔 आपकी ID: <code>{user.id}</code>",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Permission Check करें", callback_data="dm:authcheck")]]),
                    )
            else:
                await answer_once("❌ आपने अभी तक Update Channel Join नहीं किया है!", True)
            return

        if data == "dm:authcheck":
            if is_user_authorized(user.id):
                await answer_once("✅ Permission मिल गई!")
                text, markup = build_main_menu(user.id, user.first_name or "User")
                await safe_edit(cb.message, text, markup)
            else:
                await answer_once("⏳ अभी तक Owner ने आपकी ID को Permission नहीं दी है।", True)
            return

        if not is_user_authorized(user.id):
            await answer_once("🔐 पहले Owner से Permission लें!", True)
            return

        if data in ("dm:home", "dm:cancel"):
            user_input_state.pop(user.id, None)
            await answer_once()
            text, markup = build_main_menu(user.id, user.first_name or "User")
            await safe_edit(cb.message, text, markup)
            return

        if data == "dm:guide":
            await answer_once()
            guide = (
                "📖 <b>Bot इस्तेमाल करने की आसान Guide:</b>\n\n"
                "<b>1️⃣ Database जोड़ें:</b> 'Set My Database' बटन से अपना Free MongoDB Atlas लिंक पेस्ट करें।\n"
                "<b>2️⃣ Bot को Admin बनाएं:</b> अपने Movie Channel और Group दोनों में बॉट को Admin बनाएं (Group में Delete Messages की परमिशन दें)।\n"
                "<b>3️⃣ Connect करें:</b> अपने Channel की 1 पोस्ट Group में Forward करके Reply में <code>/connect</code> लिखें।\n"
                "<b>4️⃣ बाकी सब Buttons से सेट करें:</b> यहाँ 'My Group Settings' खोलें और 1-टैप में सब कुछ कंट्रोल करें!"
            )
            await safe_edit(cb.message, guide, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
            return

        if data == "dm:connecthelp":
            await answer_once()
            txt = (
                "➕ <b>नया Group और Channel कैसे जोड़ें?</b>\n\n"
                "1️⃣ अपने Movie Channel और Group दोनों में इस Bot को <b>Admin</b> बनाएं।\n"
                "2️⃣ अपने Channel की कोई एक पोस्ट Group में Forward करें और उस पर Reply करके लिखें: <code>/connect</code>\n"
                "3️⃣ बस! वापस यहाँ आकर <b>My Group Settings</b> बटन दबाएं।"
            )
            await safe_edit(cb.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
            return

        if data == "dm:setdb":
            await answer_once()
            user_input_state[user.id] = {"action": "setdb"}
            await safe_edit(
                cb.message,
                "🗄️ <b>अपना MongoDB Connection String यहाँ लिखकर भेजें:</b>\n\n"
                "उदाहरण: <code>mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="dm:cancel")]]),
            )
            return

        if data == "dm:groups":
            await answer_once()
            my_groups = list(group_routes_col.find({} if user.id == OWNER_ID else {"owner_id": user.id}))
            if not my_groups:
                await safe_edit(
                    cb.message,
                    "📭 अभी आपका कोई भी Group जुड़ा नहीं है! पहले 'Connect Group' के स्टेप्स फॉलो करें।",
                    InlineKeyboardMarkup([[InlineKeyboardButton("➕ Connect Group", callback_data="dm:connecthelp")], [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]),
                )
                return

            if len(my_groups) == 1:
                gr = my_groups[0]
                tdb = get_tenant_db(gr["owner_id"])
                if tdb is None:
                    await safe_edit(
                        cb.message,
                        "⚠️ इस ग्रुप के मालिक का MongoDB Database कनेक्ट नहीं हो रहा है। कृपया <b>Set My Database</b> चेक करें।",
                        InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]),
                    )
                    return
                cfg = tdb["groups"].find_one({"_id": gr["_id"]})
                if not cfg:
                    await safe_edit(
                        cb.message,
                        "⚠️ ग्रुप डेटा अधूरा है। कृपया ग्रुप में जाकर दोबारा <code>/connect</code> चलाएं।",
                        InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]),
                    )
                    return
                text, markup = build_group_panel(tdb, cfg)
                await safe_edit(cb.message, text, markup)
                return

            btns = []
            for gr in my_groups:
                tdb = get_tenant_db(gr["owner_id"])
                gdoc = tdb["groups"].find_one({"_id": gr["_id"]}) if tdb is not None else None
                gname = str(gdoc.get("title") or gr["_id"]) if gdoc else str(gr["_id"])
                btns.append([InlineKeyboardButton(f"⚙️ {gname}", callback_data=f"grp:{gr['_id']}")])
            btns.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")])
            await safe_edit(cb.message, "👥 <b>अपना Group चुनें:</b>", InlineKeyboardMarkup(btns))
            return

        if data.startswith("own:"):
            if user.id != OWNER_ID:
                await answer_once("❌ यह सिर्फ Owner के लिए है!", True)
                return
            if data == "own:menu":
                await answer_once()
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:togauth":
                cur = get_global_cfg()["auth_mode"]
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"auth_mode": not cur}}, upsert=True)
                await answer_once(f"Permission Lock {'OFF' if cur else 'ON'} हो गया!")
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:allow":
                await answer_once()
                user_input_state[user.id] = {"action": "own_allow"}
                await safe_edit(cb.message, "✅ उस User की <b>User ID</b> भेजें (या उनका मैसेज यहाँ Forward करें) जिसे एक्सेस देना है:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:disallow":
                await answer_once()
                user_input_state[user.id] = {"action": "own_disallow"}
                await safe_edit(cb.message, "❌ उस User की <b>User ID</b> भेजें जिसका एक्सेस हटाना है:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:list":
                await answer_once()
                users = list(auth_users_col.find())
                txt = "👥 <b>Allowed Users List:</b>\n\n" + ("\n".join([f"• <code>{u['_id']}</code>" for u in users]) if users else "कोई नहीं।")
                await safe_edit(cb.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Owner Panel", callback_data="own:menu")]]))
            elif data == "own:setupd":
                await answer_once()
                user_input_state[user.id] = {"action": "own_setupd"}
                await safe_edit(
                    cb.message,
                    "📢 अपने Update Channel की ID और Link इस तरह भेजें:\n<code>-1001234567890 https://t.me/YourUpdateChannel</code>",
                    InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]),
                )
            elif data == "own:clrupd":
                bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"update_channel_id": "", "update_channel_link": ""}})
                await answer_once("🗑️ Update Channel हटा दिया गया!")
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            return

        if data == "gidx:stop":
            if index_states.get(user.id, {}).get("running"):
                index_states[user.id]["running"] = False
                await answer_once("🛑 Indexing रोकी जा रही है...")
            else:
                await answer_once("कोई Indexing नहीं चल रही।")
            return

        parts = data.split(":")
        gid = int(parts[-1]) if parts[-1].lstrip("-").isdigit() else None
        if gid is None:
            await answer_once()
            return

        route = group_routes_col.find_one({"_id": gid})
        if not route or (route["owner_id"] != user.id and user.id != OWNER_ID):
            await answer_once("❌ एक्सेस नहीं है।", True)
            return
        tdb = get_tenant_db(route["owner_id"])
        cfg = tdb["groups"].find_one({"_id": gid}) if tdb is not None else None
        if not cfg:
            await answer_once("❌ ग्रुप डेटा नहीं मिला।", True)
            return

        if data.startswith("grp:"):
            user_input_state.pop(user.id, None)
            await answer_once()
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gtog:"):
            field_map = {"fsub": "force_sub", "nf": "del_notfound", "not": "notice_on", "talk": "smart_talk"}
            f = field_map[parts[1]]
            default_v = True if f in ("notice_on", "smart_talk") else False
            new_v = not bool(cfg.get(f, default_v))
            tdb["groups"].update_one({"_id": gid}, {"$set": {f: new_v}})
            cfg[f] = new_v
            await answer_once(f"✅ {'ON' if new_v else 'OFF'} कर दिया गया!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:time:"):
            await answer_once()
            raw_t = cfg.get("delete_time")
            cur_t = format_seconds(300 if raw_t is None else raw_t)
            btns = [
                [InlineKeyboardButton("30 सेकंड", callback_data=f"gtime:30:{gid}"), InlineKeyboardButton("1 मिनट", callback_data=f"gtime:60:{gid}")],
                [InlineKeyboardButton("5 मिनट", callback_data=f"gtime:300:{gid}"), InlineKeyboardButton("10 मिनट", callback_data=f"gtime:600:{gid}")],
                [InlineKeyboardButton("1 घंटा", callback_data=f"gtime:3600:{gid}"), InlineKeyboardButton("बंद (OFF)", callback_data=f"gtime:0:{gid}")],
                [InlineKeyboardButton("✏️ Custom Time लिखें", callback_data=f"gtime:cust:{gid}")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
            ]
            await safe_edit(cb.message, f"⏱️ <b>Auto-Delete Time चुनें:</b>\nअभी: <b>{cur_t}</b>", InlineKeyboardMarkup(btns))

        elif data.startswith("gtime:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_time", "gid": gid}
            await safe_edit(cb.message, "✏️ समय लिखकर भेजें (जैसे `30`, `5m`, `1h`, या `0` बंद करने के लिए):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gtime:"):
            sec = int(parts[1])
            tdb["groups"].update_one({"_id": gid}, {"$set": {"delete_time": sec}})
            cfg["delete_time"] = sec
            await answer_once(f"⏱️ {format_seconds(sec)} सेट हो गया!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:link:"):
            await answer_once()
            btns = [
                [InlineKeyboardButton("⚡ Auto Link बनाएं", callback_data=f"glink:auto:{gid}")],
                [InlineKeyboardButton("✏️ Custom Link भेजें", callback_data=f"glink:cust:{gid}")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
            ]
            await safe_edit(cb.message, f"🔗 <b>Channel Join Link:</b>\nअभी: {html.escape(str(cfg.get('channel_link') or 'सेट नहीं'))}", InlineKeyboardMarkup(btns))

        elif data.startswith("glink:auto:"):
            try:
                chat = await context.bot.get_chat(cfg["channel_id"])
                link = f"https://t.me/{chat.username}" if chat.username else await context.bot.export_chat_invite_link(cfg["channel_id"])
                tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
                cfg["channel_link"], cfg["force_sub"] = link, True
                await answer_once("✅ Auto Link सेट हो गया!")
                text, markup = build_group_panel(tdb, cfg)
                await safe_edit(cb.message, text, markup)
            except Exception as e:
                await answer_once(f"❌ Error: {str(e)[:80]}", True)

        elif data.startswith("glink:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_link", "gid": gid}
            await safe_edit(cb.message, "✏️ अपने चैनल का Invite Link या `@Username` भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gset:ad:"):
            await answer_once()
            btns = [
                [InlineKeyboardButton("✏️ नया Ad / Promo लिखें", callback_data=f"gad:cust:{gid}")],
                [InlineKeyboardButton("🗑️ Ad हटाएं", callback_data=f"gad:off:{gid}")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
            ]
            await safe_edit(cb.message, f"📣 <b>Ad / Promo:</b>\nअभी: {html.escape(str(cfg.get('ad_text') or 'कोई नहीं'))}", InlineKeyboardMarkup(btns))

        elif data.startswith("gad:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_ad", "gid": gid}
            await safe_edit(cb.message, "✏️ अपना Ad/Promo मैसेज लिखकर भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gad:off:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"ad_text": ""}})
            cfg["ad_text"] = ""
            await answer_once("🗑️ Ad हटा दिया गया!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:paid:"):
            await answer_once()
            cur_p = str(cfg.get("paid_msg") or "").strip()
            btns = [
                [InlineKeyboardButton("✏️ Custom Paid Msg लिखें", callback_data=f"gpaid:cust:{gid}")],
                [InlineKeyboardButton("🔄 Default Msg लगाएं", callback_data=f"gpaid:def:{gid}")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
            ]
            await safe_edit(
                cb.message,
                f"💎 <b>Paid Membership Message (HD/720p/1080p/4K मांगने पर दिखेगा):</b>\n\n{html.escape(cur_p) if cur_p else DEFAULT_PAID_MSG}",
                InlineKeyboardMarkup(btns),
            )

        elif data.startswith("gpaid:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_paid", "gid": gid}
            await safe_edit(cb.message, "💎 अपना Paid Membership मैसेज लिखकर भेजें (जैसे रेट, Admin @username या जानकारी):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gpaid:def:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"paid_msg": ""}})
            cfg["paid_msg"] = ""
            await answer_once("🔄 Default Paid Message सेट हो गया!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gadm:list:"):
            await answer_once()
            admins = cfg.get("admins") or []
            txt = "👮 <b>DM Alert Admins:</b>\n<i>(Movie न मिलने पर और Poster भेजने पर इन्हें Personal DM जाएगा। हर Admin को एक बार बॉट में /start दबाना ज़रूरी है।)</i>\n\n"
            btns = [[InlineKeyboardButton("➕ नया Admin जोड़ें", callback_data=f"gadm:add:{gid}")]]
            if admins:
                for a in admins:
                    aname = str(a.get("name") or "Admin")
                    txt += f"• {html.escape(aname)} — <code>{a['user_id']}</code>\n"
                    btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {aname[:20]}", callback_data=f"gadm:del:{a['user_id']}:{gid}")])
            else:
                txt += "कोई Admin नहीं जुड़ा।"
            btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
            await safe_edit(cb.message, txt, InlineKeyboardMarkup(btns))

        elif data.startswith("gadm:add:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_addadmin", "gid": gid}
            await safe_edit(cb.message, "👮 नए Admin की <code>UserID Name</code> भेजें (जैसे `987654321 Rahul`) या उनका कोई मैसेज यहाँ Forward करें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gadm:list:{gid}")]]))

        elif data.startswith("gadm:del:"):
            uid_del = int(parts[2])
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != uid_del]
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}})
            cfg["admins"] = admins
            await answer_once("🗑️ Admin हटा दिया गया!")
            txt = "👮 <b>DM Alert Admins:</b>\n\n"
            btns = [[InlineKeyboardButton("➕ नया Admin जोड़ें", callback_data=f"gadm:add:{gid}")]]
            for a in admins:
                aname = str(a.get("name") or "Admin")
                txt += f"• {html.escape(aname)} — <code>{a['user_id']}</code>\n"
                btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {aname[:20]}", callback_data=f"gadm:del:{a['user_id']}:{gid}")])
            btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
            await safe_edit(cb.message, txt, InlineKeyboardMarkup(btns))

        elif data.startswith("gidx:ask:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_index", "gid": gid}
            await safe_edit(
                cb.message,
                "📥 <b>पुरानी Movies Index करें:</b>\n\nअपने Movie चैनल की <b>सबसे आख़िरी (Latest) पोस्ट</b> का Link कॉपी करके यहाँ भेजें या आख़िरी पोस्ट को यहाँ Forward करें:",
                InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]),
            )

        elif data.startswith("gdis:ask:"):
            await answer_once()
            await safe_edit(
                cb.message,
                "⚠️ क्या आप वाकई इस ग्रुप को बॉट से <b>Disconnect</b> करना चाहते हैं?",
                InlineKeyboardMarkup([[InlineKeyboardButton("✅ हाँ, Disconnect करें", callback_data=f"gdis:yes:{gid}"), InlineKeyboardButton("❌ नहीं", callback_data=f"grp:{gid}")]]),
            )

        elif data.startswith("gdis:yes:"):
            cid = cfg["channel_id"]
            tdb["groups"].delete_one({"_id": gid})
            group_routes_col.delete_one({"_id": gid})
            if tdb["groups"].count_documents({"channel_id": cid}) == 0:
                channel_routes_col.delete_one({"_id": cid})
            await answer_once("🔌 Group Disconnect हो गया!")
            text, markup = build_main_menu(user.id, user.first_name or "User")
            await safe_edit(cb.message, text, markup)

    except Exception as e:
        logger.exception("Callback Error")
        if not answered:
            await answer_once(f"⚠️ Error: {str(e)[:100]}", True)
        elif cb.message:
            try:
                await cb.message.reply_text(f"⚠️ <b>Button Error:</b> <code>{html.escape(str(e)[:250])}</code>", parse_mode=ParseMode.HTML)
            except Exception:
                pass


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    global conflict_count
    err = context.error

    if isinstance(err, Conflict):
        conflict_count += 1
        logger.warning("Conflict error (%s): %s", conflict_count, err)
        return

    if isinstance(err, NetworkError):
        logger.warning("Network error: %s", err)
        return

    logger.error("Exception while handling an update:", exc_info=err)
    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=f"⚠️ <b>Bot Error Log:</b>\n<code>{html.escape(str(err)[:300])}</code>",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_error_handler(global_error_handler)

    app.add_handler(CommandHandler(["start", "help"], start_or_help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("connect", connect_cmd))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, unknown_group_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST, handle_channel_post))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_pm_input))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, search_in_group))

    print("🚀 A-to-Z Smart Pro Bot chalu ho gaya hai!")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
