import asyncio
import html
import json
import os
import re
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote_plus
from pymongo import MongoClient
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageOriginChannel, Update
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ================= ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
OWNER_ID = int(os.environ["OWNER_ID"].strip())
MONGO_URI = os.environ["MONGO_URI"].strip()
PORT = int(os.environ.get("PORT", 8000))
# =========================================================

# Main MongoDB (Bot Owner + Routing ke liye)
main_client = MongoClient(MONGO_URI)
main_db = main_client["movie_search_bot_v2"]
bot_cfg_col = main_db["bot_config"]
auth_users_col = main_db["authorized_users"]
user_dbs_col = main_db["user_dbs"]
group_routes_col = main_db["group_routes"]      # _id: group_id -> owner_id, channel_id
channel_routes_col = main_db["channel_routes"]  # _id: channel_id -> owner_id

# Active MongoDB Clients Cache (user_id -> MongoClient)
db_clients = {OWNER_ID: main_client}

IGNORE_WORDS = {
    "hi", "hii", "hello", "hey", "ok", "okay", "hmm", "hm", "yes", "no",
    "thanks", "thank you", "thnx", "bhai", "bro", "good morning", "good night",
    "kaise ho", "kya hal hai", "send", "please", "pls", "plz"
}

import_states = {}
index_states = {}


# Koyeb Health Check Server
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Multi-Tenant Pro Movie Bot is Alive!")

    def log_message(self, format, *args):
        return


def start_health_server():
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()


# ================= DATABASE & CONFIG HELPERS =================
def get_global_cfg():
    doc = bot_cfg_col.find_one({"_id": "global"}) or {}
    return {
        "update_channel_id": doc.get("update_channel_id"),
        "update_channel_link": doc.get("update_channel_link", ""),
        "owner_username": doc.get("owner_username", ""),
        "auth_mode": doc.get("auth_mode", False),
    }


def save_owner_username_if_needed(user):
    if user and user.id == OWNER_ID and user.username:
        bot_cfg_col.update_one(
            {"_id": "global"},
            {"$set": {"owner_username": user.username}},
            upsert=True,
        )


def get_tenant_db(tenant_owner_id: int):
    """Owner ke liye Main DB aur doosre users ke liye unka khud ka MongoDB deta hai"""
    if tenant_owner_id == OWNER_ID:
        return main_db

    client = db_clients.get(tenant_owner_id)
    if client:
        return client["movie_search_bot_user"]

    doc = user_dbs_col.find_one({"_id": tenant_owner_id})
    if not doc or not doc.get("mongo_uri"):
        return None

    try:
        client = MongoClient(doc["mongo_uri"], serverSelectionTimeoutMS=5000)
        db_clients[tenant_owner_id] = client
        return client["movie_search_bot_user"]
    except Exception:
        return None


def _test_mongo_sync(uri: str):
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    return client


def is_user_authorized(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    g_cfg = get_global_cfg()
    if not g_cfg.get("auth_mode", False):
        return True
    return auth_users_col.find_one({"_id": user_id}) is not None


# ================= GENERAL HELPERS =================
def format_seconds(sec: int) -> str:
    if sec <= 0:
        return "बंद (OFF)"
    if sec < 60:
        return f"{sec} सेकंड"
    if sec < 3600:
        mins, rem = divmod(sec, 60)
        return f"{mins} मिनट" + (f" {rem} सेकंड" if rem else "")
    hrs, rem = divmod(sec, 3600)
    rem_mins = rem // 60
    return f"{hrs} घंटे" + (f" {rem_mins} मिनट" if rem_mins else "")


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


async def is_user_joined(bot, channel_id: int, user_id: int) -> bool:
    if not channel_id:
        return True
    try:
        member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        )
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


# ================= RESTRICTED COMMAND REPLY IN GROUP =================
async def reply_assistant_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Faltu ke users group mein koi bhi /command bheje to Assistant Bot reply + Owner contact"""
    msg = update.message
    if not msg:
        return

    g_cfg = get_global_cfg()
    owner_uname = g_cfg.get("owner_username", "").strip()
    owner_link = f"<a href='tg://user?id={OWNER_ID}'>Owner</a>"

    markup = None
    if owner_uname:
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("👑 Owner से संपर्क करें", url=f"https://t.me/{owner_uname}")]
        ])

    text = (
        f"🤖 <b>मैं एक Movie/Series Assistant Bot हूँ!</b>\n\n"
        f"यहाँ आप किसी भी <b>Movie या Series का नाम</b> लिखकर रिक्वेस्ट कर सकते हैं।\n"
        f"🚫 कृपया ग्रुप में Commands (<code>/</code>) न भेजें।\n\n"
        f"🔐 अगर आपको बॉट के Commands का एक्सेस चाहिए या अपने ग्रुप के लिए यह बॉट यूज़ करना है, तो कृपया हमारे {owner_link} को मैसेज करें।"
    )
    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], 25))


# ================= DM NOTIFICATIONS & RESPONSES =================
async def notify_admins_dm(bot, group_cfg: dict, query: str, requester):
    admins = group_cfg.get("admins", [])
    if not admins and group_cfg.get("owner_id"):
        admins = [{"user_id": group_cfg["owner_id"], "name": "Admin"}]

    group_title = html.escape(group_cfg.get("title", "Group"))
    req_name = html.escape(requester.first_name or "User")
    req_mention = f"<a href='tg://user?id={requester.id}'>{req_name}</a>"

    dm_text = (
        f"📩 <b>नई Movie/Series Request!</b>\n\n"
        f"🎬 <b>नाम:</b> <code>{html.escape(query)}</code>\n"
        f"👥 <b>ग्रुप:</b> {group_title}\n"
        f"👤 <b>यूज़र:</b> {req_mention}\n\n"
        f"❌ यह अभी आपके चैनल में उपलब्ध नहीं है। कृपया इसे चैनल में Add कर दें!"
    )

    for adm in admins:
        try:
            await bot.send_message(chat_id=adm["user_id"], text=dm_text, parse_mode=ParseMode.HTML)
        except Exception:
            pass


def build_found_response(query: str, results: list, group_cfg: dict):
    delay = group_cfg.get("delete_time", 300)
    ad_text = group_cfg.get("ad_text", "").strip()

    buttons = []
    for item in results:
        first_line = item["title"].split("\n")[0].strip()
        btn_text = f"🎬 {first_line[:45]}{'...' if len(first_line) > 45 else ''}"
        buttons.append([InlineKeyboardButton(text=btn_text, url=item["link"])])

    text = f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे दिए गए रिजल्ट मिले हैं 👇"
    if ad_text:
        text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0:
        text += f"\n\n⏳ <i>यह मैसेज {format_seconds(delay)} में अपने आप डिलीट हो जाएगा।</i>"

    return text, InlineKeyboardMarkup(buttons)


async def build_not_found_response(tdb, group_id: int, user_id: int, user_msg_id: int, query: str, group_cfg: dict):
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
        buttons.append([
            InlineKeyboardButton(
                f"✨ क्या आपका मतलब '{sug[:30]}' था?",
                callback_data=f"sug:{group_id}:{user_id}:{user_msg_id}:{idx}",
            )
        ])

    google_url = f"https://www.google.com/search?q={quote_plus(query + ' movie')}"
    buttons.append([InlineKeyboardButton("🔍 Google पर सही Spelling देखें", url=google_url)])

    delay = group_cfg.get("delete_time", 300)
    ad_text = group_cfg.get("ad_text", "").strip()

    text = (
        f"😔 माफ़ कीजिए, <b>'{html.escape(query)}'</b> अभी चैनल पर उपलब्ध नहीं है।\n\n"
        f"📌 <b>कृपया एक बार Spelling और नाम सही से जांच लें:</b>\n"
        f"• ऊपर <b>Google Suggestion</b> या नीचे Google बटन से सही नाम चेक करें।\n"
        f"• Movie/Series का नाम <b>Year (साल)</b> के साथ लिखें (जैसे: <i>Pushpa 2 2024</i>)।\n\n"
        f"📩 <i>आपकी रिक्वेस्ट हमारे एडमिन्स को पर्सनल में भेज दी गई है। जैसे ही यह चैनल में जुड़ेगी, ग्रुप में अपने आप नोटिस आ जाएगा!</i>"
    )
    if ad_text:
        text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0 and group_cfg.get("del_notfound", False):
        text += f"\n⏳ <i>यह मैसेज {format_seconds(delay)} में डिलीट हो जाएगा।</i>"

    return text, InlineKeyboardMarkup(buttons)


def get_dm_guide_text(user_name: str, user_id: int) -> str:
    has_db = (user_id == OWNER_ID) or (user_dbs_col.find_one({"_id": user_id}) is not None)
    db_status = "✅ आपका खुद का Database सेट है!" if has_db else "❌ अभी आपका Database सेट नहीं है!"

    return (
        f"👋 नमस्ते <b>{html.escape(user_name)}</b>!\n\n"
        f"🗄️ <b>Database Status:</b> {db_status}\n\n"
        f"🤖 <b>अपने ग्रुप और चैनल के लिए इस Bot को इस्तेमाल करने की पूरी Guide:</b>\n\n"
        f"<b>1️⃣ सबसे पहले अपना खुद का MongoDB Database जोड़ें (ज़रूरी):</b>\n"
        f"• <a href='https://www.mongodb.com/cloud/atlas'>MongoDB Atlas</a> पर Free अकाउंट बनाकर M0 क्लस्टर बनाएं (Network Access में <code>0.0.0.0/0</code> Allow करें)।\n"
        f"• अपनी Connection String यहाँ भेजें:\n"
        f"<code>/setdb mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true</code>\n\n"
        f"<b>2️⃣ अपने Channel और Group में Bot को Admin बनाएं:</b>\n"
        f"• चैनल में Post & Invite की और ग्रुप में <b>Delete Messages</b> की परमिशन दें।\n\n"
        f"<b>3️⃣ अपने ग्रुप में जाकर चैनल को Connect करें:</b>\n"
        f"• चैनल से 1 पोस्ट अपने ग्रुप में Forward करें और उस पर Reply करके लिखें: <code>/connect</code>\n\n"
        f"<b>4️⃣ ग्रुप के अंदर ये Commands इस्तेमाल करें:</b>\n"
        f"• <code>/setlink auto</code> (या लिंक) — अपने चैनल का Join लिंक सेट करें।\n"
        f"• <code>/forcesub on</code> / <code>off</code> — Force-Join चालू/बंद करें।\n"
        f"• <code>/settime 5m</code> — Auto-Delete टाइम सेट करें (<code>0</code> = बंद)।\n"
        f"• <code>/delnotfound on</code> / <code>off</code> — Not-Found डिलीट करें या नहीं।\n"
        f"• <code>/notice on</code> / <code>off</code> — नई मूवी आने पर ग्रुप नोटिस।\n"
        f"• <code>/setad आपका संदेश</code> — अपने चैनल का Ad/Promo सेट करें।\n"
        f"• <code>/addadmin</code> — जिन एडमिन्स को DM अलर्ट जाना चाहिए, उन्हें जोड़ें।\n\n"
        f"<b>5️⃣ पुरानी Movies Save करने के लिए (यहाँ DM में):</b>\n"
        f"<code>/index https://t.me/c/123456789/500</code>\n\n"
        f"🆔 आपकी ID: <code>{user_id}</code>"
    )


async def check_dm_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    save_owner_username_if_needed(user)
    if user.id == OWNER_ID:
        return True

    g_cfg = get_global_cfg()
    uchan_id = g_cfg.get("update_channel_id")
    ulink = g_cfg.get("update_channel_link")

    # 1. Update Channel Force-Join Check (Sirf DM mein)
    if uchan_id and ulink and not await is_user_joined(context.bot, uchan_id, user.id):
        buttons = [
            [InlineKeyboardButton("📢 Join Update Channel", url=ulink)],
            [InlineKeyboardButton("🔄 Join कर लिया, आगे बढ़ें", callback_data="dmfsub")],
        ]
        await update.message.reply_text(
            f"🔒 <b>{html.escape(user.first_name)}</b>, इस बॉट को इस्तेमाल करने और Setup Guide देखने के लिए पहले हमारा <b>Update Channel Join</b> करें!",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode=ParseMode.HTML,
        )
        return False

    # 2. Optional Owner Approval Check (Agar /authmode on ho)
    if not is_user_authorized(user.id):
        owner_uname = g_cfg.get("owner_username", "").strip()
        markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("👑 Owner को मैसेज करें", url=f"https://t.me/{owner_uname}")]])
            if owner_uname
            else None
        )
        await update.message.reply_text(
            f"🔐 इस बॉट के Commands इस्तेमाल करने के लिए हमारे <a href='tg://user?id={OWNER_ID}'>Owner</a> की अनुमति (Approval) ज़रूरी है।\n"
            f"कृपया अपनी ID (<code>{user.id}</code>) Owner को भेजकर एक्सेस मांगें।",
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
        )
        return False

    return True


# ================= BOT OWNER COMMANDS (ONLY OWNER_ID) =================
async def set_update_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private" and not await is_chat_admin(context.bot, update.effective_chat.id, update.effective_user.id, update.message.sender_chat):
        await reply_assistant_only(update, context)
        return
    if update.effective_user.id != OWNER_ID:
        return
    save_owner_username_if_needed(update.effective_user)

    replied = update.message.reply_to_message
    uchan_id, ulink = None, None
    if replied and isinstance(replied.forward_origin, MessageOriginChannel) and context.args:
        uchan_id = replied.forward_origin.chat.id
        ulink = context.args[0].strip()
    elif len(context.args) >= 2:
        try:
            uchan_id = int(context.args[0])
            ulink = context.args[1].strip()
        except ValueError:
            pass

    if not uchan_id or not ulink:
        g_cfg = get_global_cfg()
        await update.message.reply_text(
            f"⚙️ <b>Update Channel (सिर्फ DM के लिए):</b>\n"
            f"• ID: <code>{g_cfg.get('update_channel_id') or 'सेट नहीं'}</code>\n"
            f"• Link: {html.escape(g_cfg.get('update_channel_link') or 'सेट नहीं')}\n\n"
            f"सेट करने के लिए:\n<code>/setupdate -1001234567890 https://t.me/YourUpdateChannel</code>",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    if ulink.startswith("@"):
        ulink = f"https://t.me/{ulink[1:]}"
    bot_cfg_col.update_one(
        {"_id": "global"},
        {"$set": {"update_channel_id": uchan_id, "update_channel_link": ulink}},
        upsert=True,
    )
    await update.message.reply_text(f"✅ Update Channel सेट हो गया!\n🔗 {html.escape(ulink)}", parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def set_owner_username_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("ℹ️ उदाहरण: <code>/setowner @YourUsername</code>", parse_mode=ParseMode.HTML)
        return
    uname = context.args[0].strip().lstrip("@")
    bot_cfg_col.update_one({"_id": "global"}, {"$set": {"owner_username": uname}}, upsert=True)
    await update.message.reply_text(f"✅ Owner Username <b>@{html.escape(uname)}</b> सेट हो गया! अब बटन में आपका लिंक दिखेगा।", parse_mode=ParseMode.HTML)


async def auth_mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args or context.args[0].lower() not in {"on", "off"}:
        g_cfg = get_global_cfg()
        await update.message.reply_text(
            f"🔐 Owner Approval Mode अभी <b>{'ON ✅' if g_cfg['auth_mode'] else 'OFF ❌'}</b> है।\n"
            f"<code>/authmode on</code> (सिर्फ आपके Allow किए लोग यूज़ कर पाएंगे)\n"
            f"<code>/authmode off</code> (कोई भी अपना DB लगाकर यूज़ कर पाएगा)",
            parse_mode=ParseMode.HTML,
        )
        return
    val = context.args[0].lower() == "on"
    bot_cfg_col.update_one({"_id": "global"}, {"$set": {"auth_mode": val}}, upsert=True)
    await update.message.reply_text(f"✅ Auth Mode अब <b>{'ON' if val else 'OFF'}</b> है।", parse_mode=ParseMode.HTML)


async def allow_user_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("ℹ️ उदाहरण: <code>/allow 987654321</code>", parse_mode=ParseMode.HTML)
        return
    try:
        uid = int(context.args[0])
    except ValueError:
        return
    auth_users_col.update_one({"_id": uid}, {"$set": {"allowed": True}}, upsert=True)
    await update.message.reply_text(f"✅ User <code>{uid}</code> को बॉट इस्तेमाल करने का एक्सेस दे दिया गया है।", parse_mode=ParseMode.HTML)


async def disallow_user_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        return
    try:
        uid = int(context.args[0])
    except ValueError:
        return
    auth_users_col.delete_one({"_id": uid})
    await update.message.reply_text(f"🗑️ User <code>{uid}</code> का एक्सेस हटा दिया गया है।", parse_mode=ParseMode.HTML)


async def clear_update_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"update_channel_id": "", "update_channel_link": ""}})
    await update.message.reply_text("🗑️ Update Channel लॉक हटा दिया गया है।")


async def all_stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    await update.message.reply_text(
        f"👑 <b>Bot Owner Global Stats:</b>\n\n"
        f"👥 कुल जुड़े हुए Groups: <b>{group_routes_col.count_documents({})}</b>\n"
        f"🗄️ Custom DB Users: <b>{user_dbs_col.count_documents({})}</b>\n"
        f"🎬 आपके अपने DB की Posts: <b>{main_db['posts'].count_documents({})}</b>",
        parse_mode=ParseMode.HTML,
    )


# ================= USER DB SETUP (/setdb) =================
async def set_db_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    if msg.chat.type != "private":
        if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
            await reply_assistant_only(update, context)
            return
        await msg.reply_text("🔒 सुरक्षा के लिए अपना MongoDB Link बॉट के <b>Personal DM</b> में भेजें।", parse_mode=ParseMode.HTML)
        return

    if not await check_dm_access(update, context):
        return

    if user.id == OWNER_ID:
        await msg.reply_text("👑 आप Bot Owner हैं—आपका मेन MongoDB पहले से Koyeb से जुड़ा हुआ है!")
        return

    if not context.args:
        has_db = user_dbs_col.find_one({"_id": user.id}) is not None
        await msg.reply_text(
            f"🗄️ <b>अपना खुद का MongoDB Database सेट करें:</b>\n"
            f"स्थिति: <b>{'जुड़ा हुआ है ✅' if has_db else 'सेट नहीं है ❌'}</b>\n\n"
            f"अपना MongoDB Connection String ऐसे भेजें:\n"
            f"<code>/setdb mongodb+srv://user:password@cluster.mongodb.net/?retryWrites=true</code>\n\n"
            f"<i>(ध्यान रहे: MongoDB Atlas में Network Access के अंदर <code>0.0.0.0/0</code> Allow होना चाहिए।)</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    uri = context.args[0].strip()
    if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")):
        await msg.reply_text("⚠️ सही MongoDB URI डालें (जो `mongodb+srv://` या `mongodb://` से शुरू होता हो)।")
        return

    wait_msg = await msg.reply_text("⏳ आपके MongoDB Database से कनेक्शन चेक किया जा रहा है...")
    try:
        new_client = await asyncio.to_thread(_test_mongo_sync, uri)
    except Exception as e:
        await wait_msg.edit_text(
            f"❌ <b>Database से कनेक्ट नहीं हो पाया!</b>\n"
            f"कृपया जांचें:\n"
            f"1. Username और Password सही है।\n"
            f"2. MongoDB Atlas -> Network Access में <code>0.0.0.0/0</code> Allow है।\n\n"
            f"Error: <code>{html.escape(str(e)[:150])}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    old_client = db_clients.get(user.id)
    if old_client and old_client is not main_client:
        try:
            old_client.close()
        except Exception:
            pass

    db_clients[user.id] = new_client
    user_dbs_col.update_one({"_id": user.id}, {"$set": {"mongo_uri": uri}}, upsert=True)
    await wait_msg.edit_text(
        "✅ <b>आपका खुद का MongoDB Database सफलतापूर्वक जुड़ गया है!</b>\n\n"
        "अब आप अपने ग्रुप में जाकर बॉट को Admin बनाएं और <code>/connect</code> चलाएं।",
        parse_mode=ParseMode.HTML,
    )


# ================= GENERAL & GROUP COMMANDS =================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    save_owner_username_if_needed(user)

    if msg.chat.type == "private":
        if not await check_dm_access(update, context):
            return
        await msg.reply_text(
            get_dm_guide_text(user.first_name, user.id),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    else:
        if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
            await reply_assistant_only(update, context)
            return
        await msg.reply_text(
            f"👋 बॉट यहाँ एक्टिव है!\n"
            f"🆔 आपकी ID: <code>{user.id}</code>\n"
            f"💬 Group ID: <code>{msg.chat.id}</code>\n\n"
            f"<i>पूरी गाइड देखने के लिए बॉट के Personal DM में /start दबाएं।</i>",
            parse_mode=ParseMode.HTML,
        )


async def connect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    save_owner_username_if_needed(user)

    if msg.chat.type == "private":
        if not await check_dm_access(update, context):
            return
        await msg.reply_text("ℹ️ कृपया <code>/connect</code> कमांड अपने <b>Group</b> के अंदर चलाएं।", parse_mode=ParseMode.HTML)
        return

    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return

    if not is_user_authorized(user.id):
        await msg.reply_text(f"🔐 इस बॉट को अपने ग्रुप में जोड़ने के लिए पहले <a href='tg://user?id={OWNER_ID}'>Owner</a> से अनुमति लें।", parse_mode=ParseMode.HTML)
        return

    # Check if user has their own DB (if not OWNER_ID)
    tdb = get_tenant_db(user.id)
    if tdb is None:
        await msg.reply_text(
            "⚠️ <b>अपना खुद का Database सेट करें!</b>\n\n"
            "इस बॉट को अपने ग्रुप में यूज़ करने के लिए पहले बॉट के <b>Personal DM</b> में जाएं और <code>/setdb</code> से अपना MongoDB Database जोड़ें।",
            parse_mode=ParseMode.HTML,
        )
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
        await msg.reply_text(
            "📌 <b>चैनल Connect करने के 2 तरीके:</b>\n\n"
            "1️⃣ अपने Movie चैनल से 1 पोस्ट इस ग्रुप में Forward करें और उस पर Reply में <code>/connect</code> लिखें।\n"
            "2️⃣ या लिखें: <code>/connect -100ChannelID</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    existing_c = channel_routes_col.find_one({"_id": channel_id})
    if existing_c and existing_c["owner_id"] != user.id and user.id != OWNER_ID:
        await msg.reply_text("❌ यह चैनल पहले से किसी दूसरे यूज़र के Database से जुड़ा हुआ है।")
        return

    try:
        bot_member = await context.bot.get_chat_member(channel_id, context.bot.id)
        if bot_member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            await msg.reply_text("❌ पहले मुझे (Bot को) अपने उस चैनल में <b>Admin</b> बनाएं!", parse_mode=ParseMode.HTML)
            return
    except Exception:
        await msg.reply_text("❌ मैं उस चैनल तक नहीं पहुँच पा रहा हूँ। पक्का करें कि मैं वहाँ Admin हूँ।")
        return

    if not await is_chat_admin(context.bot, channel_id, user.id):
        await msg.reply_text("❌ सुरक्षा नियम: आप खुद भी उस चैनल के Admin होने चाहिए।")
        return

    existing_g = tdb["groups"].find_one({"_id": msg.chat.id})
    admins = existing_g.get("admins", []) if existing_g else []
    if user.id != 1087968824 and not any(a["user_id"] == user.id for a in admins):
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
                "del_notfound": False,
                "notice_on": True,
                "ad_text": "",
            },
        },
        upsert=True,
    )
    await msg.reply_text(
        f"✅ <b>चैनल सफलतापूर्वक जुड़ गया है! (आपके अपने Database के साथ)</b>\n\n"
        f"• Channel ID: <code>{channel_id}</code>\n"
        f"• Group ID: <code>{msg.chat.id}</code>\n\n"
        f"👉 अब आप <code>/setlink auto</code>, <code>/settime 5m</code>, <code>/setad</code> सेट कर सकते हैं।",
        parse_mode=ParseMode.HTML,
    )


async def ensure_group_admin_and_tdb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    save_owner_username_if_needed(user)

    if msg.chat.type == "private":
        await msg.reply_text("ℹ️ कृपया यह कमांड अपने <b>Group</b> के अंदर चलाएं।", parse_mode=ParseMode.HTML)
        return None, None

    if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
        return None, None

    route = group_routes_col.find_one({"_id": msg.chat.id})
    if not route:
        await msg.reply_text("⚠️ इस ग्रुप से कोई चैनल जुड़ा नहीं है! पहले <code>/connect</code> चलाएं।", parse_mode=ParseMode.HTML)
        return None, None

    tdb = get_tenant_db(route["owner_id"])
    if tdb is None:
        await msg.reply_text("❌ इस ग्रुप का MongoDB Database कनेक्ट नहीं हो पा रहा है। कृपया <code>/setdb</code> चेक करें।", parse_mode=ParseMode.HTML)
        return None, None

    cfg = tdb["groups"].find_one({"_id": msg.chat.id})
    if not cfg:
        await msg.reply_text("⚠️ ग्रुप डेटा नहीं मिला। कृपया दोबारा <code>/connect</code> करें।", parse_mode=ParseMode.HTML)
        return None, None

    return tdb, cfg


async def disconnect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    gid = update.message.chat.id
    cid = cfg["channel_id"]
    tdb["groups"].delete_one({"_id": gid})
    group_routes_col.delete_one({"_id": gid})
    if tdb["groups"].count_documents({"channel_id": cid}) == 0:
        channel_routes_col.delete_one({"_id": cid})
    await update.message.reply_text("🔌 इस ग्रुप का कनेक्शन हटा दिया गया है।")


async def set_link_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args:
        await update.message.reply_text(
            f"🔗 अभी का लिंक: {html.escape(cfg.get('channel_link') or 'सेट नहीं')}\n"
            f"सेट करने के लिए: <code>/setlink auto</code> या <code>/setlink https://t.me/+...</code>",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    arg = context.args[0].strip()
    if arg.lower() == "auto":
        try:
            chat = await context.bot.get_chat(cfg["channel_id"])
            link = f"https://t.me/{chat.username}" if chat.username else await context.bot.export_chat_invite_link(cfg["channel_id"])
        except Exception as e:
            await update.message.reply_text(f"❌ Auto link नहीं बन सका: <code>{html.escape(str(e))}</code>", parse_mode=ParseMode.HTML)
            return
    elif arg.startswith("@"):
        link = f"https://t.me/{arg[1:]}"
    elif arg.startswith("https://t.me/") or arg.startswith("http://t.me/"):
        link = arg
    else:
        await update.message.reply_text("⚠️ सही Telegram Link या @Username डालें।")
        return

    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"channel_link": link, "force_sub": True}})
    await update.message.reply_text(
        f"✅ Channel Join लिंक सेट हो गया और **Force-Join ON** कर दिया गया है!\n🔗 {html.escape(link)}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def force_sub_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args or context.args[0].lower() not in {"on", "off"}:
        await update.message.reply_text(
            f"🔒 Force-Join अभी <b>{'ON ✅' if cfg.get('force_sub') else 'OFF ❌'}</b> है।\n"
            f"<code>/forcesub on</code> या <code>/forcesub off</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    val = context.args[0].lower() == "on"
    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"force_sub": val}})
    await update.message.reply_text(f"✅ Force-Join अब <b>{'ON' if val else 'OFF'}</b> है।", parse_mode=ParseMode.HTML)


async def set_time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args:
        await update.message.reply_text(
            f"⏱️ अभी का Auto-Delete: <b>{format_seconds(cfg.get('delete_time', 300))}</b>\n"
            f"उदाहरण: <code>/settime 30</code> | <code>/settime 5m</code> | <code>/settime 0</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        sec = parse_time_arg(context.args[0])
        if sec < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ सही समय लिखें (जैसे <code>/settime 5m</code>)", parse_mode=ParseMode.HTML)
        return
    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"delete_time": sec}})
    await update.message.reply_text(f"✅ Auto-Delete टाइम अब <b>{format_seconds(sec)}</b> सेट हो गया है।", parse_mode=ParseMode.HTML)


async def del_notfound_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args or context.args[0].lower() not in {"on", "off"}:
        await update.message.reply_text(f"ℹ️ Not-Found Delete: <b>{'ON ✅' if cfg.get('del_notfound') else 'OFF ❌'}</b>", parse_mode=ParseMode.HTML)
        return
    val = context.args[0].lower() == "on"
    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"del_notfound": val}})
    await update.message.reply_text(f"✅ Not-Found Auto-Delete अब <b>{'ON' if val else 'OFF'}</b> है।", parse_mode=ParseMode.HTML)


async def notice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args or context.args[0].lower() not in {"on", "off"}:
        await update.message.reply_text(f"📢 New Movie Notice: <b>{'ON ✅' if cfg.get('notice_on', True) else 'OFF ❌'}</b>", parse_mode=ParseMode.HTML)
        return
    val = context.args[0].lower() == "on"
    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"notice_on": val}})
    await update.message.reply_text(f"✅ New Movie Notice अब <b>{'ON' if val else 'OFF'}</b> है।", parse_mode=ParseMode.HTML)


async def set_ad_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    if not context.args:
        await update.message.reply_text(
            f"📣 <b>अभी का Ad/Promo:</b> {html.escape(cfg.get('ad_text') or 'सेट नहीं')}\n\n"
            f"उदाहरण: <code>/setad हमारे बैकअप चैनल से जुड़ें @MyBackup</code>\nहटाने के लिए: <code>/setad off</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    ad = " ".join(context.args).strip()
    if ad.lower() == "off":
        ad = ""
    tdb["groups"].update_one({"_id": update.message.chat.id}, {"$set": {"ad_text": ad}})
    await update.message.reply_text("✅ Ad/Promo अपडेट हो गया!" if ad else "🗑️ Ad/Promo हटा दिया गया।")


async def add_admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    msg = update.message
    if msg.reply_to_message:
        t = msg.reply_to_message.from_user
        uid, name = t.id, t.first_name or "Admin"
    elif context.args:
        try:
            uid = int(context.args[0])
            name = " ".join(context.args[1:]) if len(context.args) > 1 else "Admin"
        except ValueError:
            await msg.reply_text("⚠️ सही User ID डालें।")
            return
    else:
        await msg.reply_text("ℹ️ Reply में <code>/addadmin</code> लिखें या <code>/addadmin UserID Name</code> भेजें।", parse_mode=ParseMode.HTML)
        return

    admins = [a for a in cfg.get("admins", []) if a["user_id"] != uid]
    admins.append({"user_id": uid, "name": name})
    tdb["groups"].update_one({"_id": msg.chat.id}, {"$set": {"admins": admins}})
    await msg.reply_text(
        f"✅ <b>{html.escape(name)}</b> (<code>{uid}</code>) को DM Request Admin में जोड़ दिया गया है!\n"
        f"<i>(ध्यान रहे: इन्हें Personal DM पाने के लिए एक बार इस बॉट में /start दबाना होगा।)</i>",
        parse_mode=ParseMode.HTML,
    )


async def remove_admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    msg = update.message
    if msg.reply_to_message:
        uid = msg.reply_to_message.from_user.id
    elif context.args:
        try:
            uid = int(context.args[0])
        except ValueError:
            return
    else:
        return
    admins = [a for a in cfg.get("admins", []) if a["user_id"] != uid]
    tdb["groups"].update_one({"_id": msg.chat.id}, {"$set": {"admins": admins}})
    await msg.reply_text(f"🗑️ User ID <code>{uid}</code> को हटा दिया गया है।", parse_mode=ParseMode.HTML)


async def list_admins_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    admins = cfg.get("admins", [])
    if not admins:
        await update.message.reply_text("📭 कोई Admin सेट नहीं है।")
        return
    txt = "👮 <b>इस ग्रुप के DM Request Admins:</b>\n\n"
    for a in admins:
        txt += f"• <a href='tg://user?id={a['user_id']}'>{html.escape(a['name'])}</a> — <code>{a['user_id']}</code>\n"
    await update.message.reply_text(txt, parse_mode=ParseMode.HTML)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tdb, cfg = await ensure_group_admin_and_tdb(update, context)
    if not cfg:
        return
    chan_id = cfg["channel_id"]
    await update.message.reply_text(
        f"📊 <b>Group & Channel Stats:</b>\n\n"
        f"🎬 इस चैनल की कुल Posts: <b>{tdb['posts'].count_documents({'channel_id': chan_id})}</b>\n"
        f"👮 DM Request Admins: <b>{len(cfg.get('admins', []))}</b>\n"
        f"⏱️ Auto-Delete: <b>{format_seconds(cfg.get('delete_time', 300))}</b>\n"
        f"🗑️ Not-Found Delete: <b>{'ON' if cfg.get('del_notfound') else 'OFF'}</b>\n"
        f"📢 New Movie Notice: <b>{'ON' if cfg.get('notice_on', True) else 'OFF'}</b>\n"
        f"🔒 Force-Join: <b>{'ON' if (cfg.get('force_sub') and cfg.get('channel_link')) else 'OFF'}</b>\n"
        f"🔗 Channel Link: {html.escape(cfg.get('channel_link') or 'सेट नहीं')}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# ================= INDEXING & CHANNEL UPDATES =================
async def run_index_job(bot, tdb, user_id: int, dm_chat_id: int, channel_id: int, status_msg_id: int, start_id: int, end_id: int):
    checked = saved = skipped = 0
    total = (end_id - start_id) + 1
    state = index_states[user_id]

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
                            f"⚠️ Skipped: <b>{skipped}</b>\n\n"
                            f"रोकने के लिए <code>/stopindex</code> भेजें।"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        total_db = tdb["posts"].count_documents({"channel_id": channel_id})
        title_txt = "✅ Indexing पूरी हुई!" if state["running"] else "🛑 Indexing रोक दी गई!"
        await bot.edit_message_text(
            chat_id=dm_chat_id,
            message_id=status_msg_id,
            text=f"<b>{title_txt}</b>\n\n📊 Checked: <b>{checked}</b>\n✅ Saved: <b>{saved}</b>\n🎬 कुल Movies/Series: <b>{total_db}</b>",
            parse_mode=ParseMode.HTML,
        )
    finally:
        state["running"] = False
        state["task"] = None


async def index_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    if msg.chat.type != "private":
        if not await is_chat_admin(context.bot, msg.chat.id, user.id, msg.sender_chat):
            await reply_assistant_only(update, context)
            return
        await msg.reply_text("ℹ️ कृपया <code>/index</code> बॉट के Personal DM में चलाएं।", parse_mode=ParseMode.HTML)
        return

    if not await check_dm_access(update, context):
        return

    if index_states.get(user.id, {}).get("running"):
        await msg.reply_text("⚠️ Indexing पहले से चल रही है! रोकने के लिए <code>/stopindex</code> भेजें।", parse_mode=ParseMode.HTML)
        return

    channel_id, start_id, end_id = None, 1, None
    replied = msg.reply_to_message
    if replied and isinstance(replied.forward_origin, MessageOriginChannel):
        channel_id = replied.forward_origin.chat.id
        end_id = replied.forward_origin.message_id
        if context.args:
            try:
                start_id = int(context.args[0])
            except ValueError:
                pass
    elif context.args:
        arg = context.args[0].strip()
        m_priv = re.search(r"t\.me/c/(\d+)/(\d+)", arg)
        m_pub = re.search(r"t\.me/([A-Za-z0-9_]+)/(\d+)", arg)
        if m_priv:
            channel_id = int(f"-100{m_priv.group(1)}")
            end_id = int(m_priv.group(2))
        elif m_pub:
            try:
                ch = await context.bot.get_chat(f"@{m_pub.group(1)}")
                channel_id, end_id = ch.id, int(m_pub.group(2))
            except Exception:
                pass

    if not channel_id or not end_id or start_id < 1 or start_id > end_id:
        await msg.reply_text(
            "📌 <b>/index चलाने के तरीके:</b>\n\n"
            "1️⃣ चैनल की आख़िरी पोस्ट का Link भेजें:\n<code>/index https://t.me/c/123456789/500</code>\n\n"
            "2️⃣ या आख़िरी पोस्ट Forward करके Reply में <code>/index</code> लिखें।",
            parse_mode=ParseMode.HTML,
        )
        return

    c_route = channel_routes_col.find_one({"_id": channel_id})
    if not c_route:
        await msg.reply_text("⚠️ यह चैनल किसी ग्रुप से Connected नहीं है! पहले अपने ग्रुप में <code>/connect</code> चलाएं।", parse_mode=ParseMode.HTML)
        return
    if c_route["owner_id"] != user.id and user.id != OWNER_ID:
        await msg.reply_text("❌ यह चैनल किसी अन्य एडमिन के Database से जुड़ा है।")
        return
    if not await is_chat_admin(context.bot, channel_id, user.id):
        await msg.reply_text("❌ आप इस चैनल के Admin नहीं हैं।")
        return

    tdb = get_tenant_db(c_route["owner_id"])
    if tdb is None:
        await msg.reply_text("❌ आपका MongoDB Database कनेक्ट नहीं है। पहले <code>/setdb</code> सेट करें।", parse_mode=ParseMode.HTML)
        return

    status_msg = await msg.reply_text(f"🚀 <b>Indexing शुरू हो रही है...</b> (ID <code>{start_id}</code> से <code>{end_id}</code> तक)", parse_mode=ParseMode.HTML)
    index_states[user.id] = {"running": True, "task": None}
    index_states[user.id]["task"] = asyncio.create_task(
        run_index_job(context.bot, tdb, user.id, msg.chat.id, channel_id, status_msg.message_id, start_id, end_id)
    )


async def stop_index_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private" and not await is_chat_admin(context.bot, update.effective_chat.id, update.effective_user.id, update.message.sender_chat):
        await reply_assistant_only(update, context)
        return
    user = update.effective_user
    if not index_states.get(user.id, {}).get("running"):
        await update.message.reply_text("ℹ️ अभी कोई Indexing नहीं चल रही है।")
        return
    index_states[user.id]["running"] = False
    await update.message.reply_text("🛑 Indexing रोकी जा रही है...")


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
        notice_text = (
            f"📢 <b>नया अपडेट (New Added)!</b>\n\n"
            f"🎬 <b>{html.escape(preview)}</b>\n\n"
            f"✅ <i>यह Movie/Series हमारे चैनल में Add हो चुकी है!</i>"
        )
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=link)]])
        for grp in connected_groups:
            if grp.get("notice_on", True):
                try:
                    await context.bot.send_message(chat_id=grp["_id"], text=notice_text, reply_markup=markup, parse_mode=ParseMode.HTML)
                except Exception:
                    pass


async def send_import_summary(bot, user_id: int):
    await asyncio.sleep(3)
    st = import_states.get(user_id)
    if not st or st["count"] <= 0:
        return
    count, chat_id = st["count"], st["chat_id"]
    st["count"] = 0
    st["task"] = None
    await bot.send_message(chat_id=chat_id, text=f"✅ <b>{count} पुरानी Posts</b> आपके Database में सेव हो गईं!", parse_mode=ParseMode.HTML)


async def import_forwarded_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    if not msg or not await check_dm_access(update, context):
        return

    origin = msg.forward_origin
    if not isinstance(origin, MessageOriginChannel):
        return

    chan_id = origin.chat.id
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

    link = get_post_link(origin.chat, origin.message_id)
    tdb["posts"].update_one(
        {"_id": f"{chan_id}:{origin.message_id}"},
        {"$set": {"channel_id": chan_id, "msg_id": origin.message_id, "title": text, "link": link}},
        upsert=True,
    )

    st = import_states.setdefault(user.id, {"count": 0, "task": None, "chat_id": msg.chat_id})
    st["count"] += 1
    st["chat_id"] = msg.chat_id
    if st["task"] and not st["task"].done():
        st["task"].cancel()
    st["task"] = asyncio.create_task(send_import_summary(context.bot, user.id))


# ================= GROUP SEARCH, COMMAND GUARD & CALLBACKS =================
async def unknown_group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Agar koi normal user group mein koi bhi /command (known/unknown) bheje"""
    msg = update.message
    if not msg:
        return
    if not await is_chat_admin(context.bot, msg.chat.id, update.effective_user.id, msg.sender_chat):
        await reply_assistant_only(update, context)


async def search_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or msg.from_user.is_bot:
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

    query = (msg.text or msg.caption or "").strip()
    if not query or len(query) < 3 or query.lower() in IGNORE_WORDS:
        return

    delay = cfg.get("delete_time", 300)
    chan_id = cfg["channel_id"]

    # Group Force-Sub Check
    if cfg.get("force_sub") and cfg.get("channel_link"):
        if not await is_user_joined(context.bot, chan_id, msg.from_user.id):
            key = f"f:{msg.chat_id}:{msg.from_user.id}:{msg.message_id}"
            tdb["pending_searches"].update_one(
                {"_id": key},
                {"$set": {"query": query, "group_id": msg.chat_id, "user_msg_id": msg.message_id}},
                upsert=True,
            )
            buttons = [
                [InlineKeyboardButton("📢 Join Channel (यहाँ जुड़ें)", url=cfg["channel_link"])],
                [InlineKeyboardButton("🔄 Join कर लिया, Link दो", callback_data=f"fsub:{msg.chat_id}:{msg.from_user.id}:{msg.message_id}")],
            ]
            sent_msg = await msg.reply_text(
                f"🔒 <b>{html.escape(msg.from_user.first_name)}</b>, Movie/Series के लिंक देखने के लिए पहले हमारा <b>Main Channel Join</b> करना ज़रूरी है!",
                reply_markup=InlineKeyboardMarkup(buttons),
                parse_mode=ParseMode.HTML,
            )
            if delay > 0:
                asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
            return

    results = smart_search(tdb, chan_id, query)
    if results:
        text, markup = build_found_response(query, results, cfg)
        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        if delay > 0:
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))
    else:
        text, markup = await build_not_found_response(tdb, msg.chat_id, msg.from_user.id, msg.message_id, query, cfg)
        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        asyncio.create_task(notify_admins_dm(context.bot, cfg, query, msg.from_user))
        if delay > 0 and cfg.get("del_notfound", False):
            asyncio.create_task(delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay))


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cb = update.callback_query
    data = cb.data

    if data == "dmfsub":
        g_cfg = get_global_cfg()
        if await is_user_joined(context.bot, g_cfg.get("update_channel_id"), cb.from_user.id):
            await cb.answer("✅ Update Channel Join करने के लिए धन्यवाद!")
            if is_user_authorized(cb.from_user.id):
                await cb.message.edit_text(
                    get_dm_guide_text(cb.from_user.first_name, cb.from_user.id),
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            else:
                await cb.message.edit_text(
                    f"🔐 अब बॉट के Commands यूज़ करने के लिए हमारे <a href='tg://user?id={OWNER_ID}'>Owner</a> को अपनी ID (<code>{cb.from_user.id}</code>) भेजकर Approval लें।",
                    parse_mode=ParseMode.HTML,
                )
        else:
            await cb.answer("❌ आपने अभी तक हमारा Update Channel Join नहीं किया है!", show_alert=True)
        return

    parts = data.split(":")
    if len(parts) < 4:
        await cb.answer()
        return

    action = parts[0]
    group_id, target_uid, user_msg_id = int(parts[1]), int(parts[2]), int(parts[3])

    if cb.from_user.id != target_uid:
        await cb.answer("⚠️ यह बटन आपके लिए नहीं है! खुद Movie का नाम लिखें।", show_alert=True)
        return

    route = group_routes_col.find_one({"_id": group_id})
    if not route:
        await cb.answer()
        return
    tdb = get_tenant_db(route["owner_id"])
    if tdb is None:
        await cb.answer()
        return
    cfg = tdb["groups"].find_one({"_id": group_id})
    if not cfg:
        await cb.answer()
        return

    if action == "fsub":
        if not await is_user_joined(context.bot, cfg["channel_id"], cb.from_user.id):
            await cb.answer("❌ आपने अभी तक चैनल Join नहीं किया है! पहले Join करें।", show_alert=True)
            return

        key = f"f:{group_id}:{target_uid}:{user_msg_id}"
        doc = tdb["pending_searches"].find_one({"_id": key})
        if not doc:
            await cb.answer("⏳ यह रिक्वेस्ट पुरानी हो चुकी है, दोबारा नाम लिखें।", show_alert=True)
            return

        tdb["pending_searches"].delete_one({"_id": key})
        await cb.answer("✅ चैनल Join करने के लिए धन्यवाद!")

        query = doc["query"]
        delay = cfg.get("delete_time", 300)
        results = smart_search(tdb, cfg["channel_id"], query)

        if results:
            text, markup = build_found_response(query, results, cfg)
            await cb.message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
            if delay > 0:
                asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))
        else:
            text, markup = await build_not_found_response(tdb, group_id, target_uid, user_msg_id, query, cfg)
            await cb.message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
            asyncio.create_task(notify_admins_dm(context.bot, cfg, query, cb.from_user))
            if delay > 0 and cfg.get("del_notfound", False):
                asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))

    elif action == "sug" and len(parts) == 5:
        idx = int(parts[4])
        key = f"s:{group_id}:{target_uid}:{user_msg_id}"
        doc = tdb["pending_searches"].find_one({"_id": key})
        if not doc or idx >= len(doc.get("suggestions", [])):
            await cb.answer("⏳ यह बटन पुराना हो चुका है।", show_alert=True)
            return

        sug_query = doc["suggestions"][idx]
        results = smart_search(tdb, cfg["channel_id"], sug_query)
        delay = cfg.get("delete_time", 300)

        if results:
            tdb["pending_searches"].delete_one({"_id": key})
            await cb.answer("✅ सही स्पेलिंग मिल गई!")
            text, markup = build_found_response(sug_query, results, cfg)
            await cb.message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
            if delay > 0:
                asyncio.create_task(delete_later(context.bot, group_id, [user_msg_id, cb.message.message_id], delay))
        else:
            await cb.answer(f"😔 '{sug_query}' भी अभी चैनल में उपलब्ध नहीं है। एडमिन को रिक्वेस्ट भेज दी गई है!", show_alert=True)


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    # Bot Owner Commands
    app.add_handler(CommandHandler("setupdate", set_update_cmd))
    app.add_handler(CommandHandler("clearupdate", clear_update_cmd))
    app.add_handler(CommandHandler("setowner", set_owner_username_cmd))
    app.add_handler(CommandHandler("authmode", auth_mode_cmd))
    app.add_handler(CommandHandler("allow", allow_user_cmd))
    app.add_handler(CommandHandler("disallow", disallow_user_cmd))
    app.add_handler(CommandHandler("allstats", all_stats_cmd))

    # User & Group Commands
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", start_cmd))
    app.add_handler(CommandHandler("id", start_cmd))
    app.add_handler(CommandHandler("setdb", set_db_cmd))
    app.add_handler(CommandHandler("connect", connect_cmd))
    app.add_handler(CommandHandler("disconnect", disconnect_cmd))
    app.add_handler(CommandHandler("setlink", set_link_cmd))
    app.add_handler(CommandHandler("forcesub", force_sub_cmd))
    app.add_handler(CommandHandler("settime", set_time_cmd))
    app.add_handler(CommandHandler("delnotfound", del_notfound_cmd))
    app.add_handler(CommandHandler("notice", notice_cmd))
    app.add_handler(CommandHandler("setad", set_ad_cmd))
    app.add_handler(CommandHandler("addadmin", add_admin_cmd))
    app.add_handler(CommandHandler("removeadmin", remove_admin_cmd))
    app.add_handler(CommandHandler("admins", list_admins_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("index", index_cmd))
    app.add_handler(CommandHandler("stopindex", stop_index_cmd))

    # Group mein koi bhi anjaan command aaye (Non-Admin ke liye Assistant Reply)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, unknown_group_cmd))

    # Callbacks
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Channel Posts
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST, handle_channel_post))

    # DM Batch Forward Import
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.FORWARDED, import_forwarded_post))

    # Group Search
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, search_in_group))

    print("🚀 Final Multi-Tenant Pro Bot chalu ho gaya hai!")
    app.run_polling()
