import asyncio
import logging
import os
import re
import time
from pymongo import MongoClient
from telegram import LinkPreviewOptions
from telegram.constants import ChatMemberStatus, ParseMode
from telegram.error import BadRequest

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MovieProBot")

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

# Purana Database bilkul same rakha gaya hai (Zero Data Loss)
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
flood_tracker = {}      # (chat_id, user_id) -> [timestamps]
spam_msg_tracker = {}   # (chat_id, user_id) -> {"text": str, "count": int, "ts": float}
conflict_count = 0


# ================= CONFIG & DB HELPERS =================
def get_global_cfg():
    doc = bot_cfg_col.find_one({"_id": "global"}) or {}
    return {
        "update_channel_id": doc.get("update_channel_id"),
        "update_channel_link": doc.get("update_channel_link", ""),
        "auth_mode": doc.get("auth_mode", True),
        "gemini_key": doc.get("gemini_key", "") or ENV_GEMINI_KEY,
        "gemini_model": doc.get("gemini_model", "gemini-2.5-flash"),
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
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
    client.admin.command("ping")
    return client


def is_user_authorized(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    if not get_global_cfg()["auth_mode"]:
        return True
    return auth_users_col.find_one({"_id": user_id}) is not None


def get_group_delay(cfg: dict) -> int:
    raw = cfg.get("delete_time")
    return 300 if raw is None else int(raw)


# ================= FORMATTING & TELEGRAM HELPERS =================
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


async def _delete_task(bot, chat_id: int, message_ids: list[int], delay: int):
    await asyncio.sleep(delay)
    for mid in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass
        try:
            delete_queue_col.delete_one({"_id": f"{chat_id}:{mid}"})
        except Exception:
            pass


def schedule_delete(bot, chat_id: int, message_ids: list[int], delay: int):
    """Restart-Proof Auto-Delete: Memory + MongoDB dono mein schedule karta hai"""
    if delay <= 0 or not message_ids:
        return
    delete_at = time.time() + delay
    for mid in message_ids:
        try:
            delete_queue_col.update_one(
                {"_id": f"{chat_id}:{mid}"},
                {"$set": {"chat_id": chat_id, "msg_id": mid, "delete_at": delete_at}},
                upsert=True,
            )
        except Exception:
            pass
    asyncio.create_task(_delete_task(bot, chat_id, message_ids, delay))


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
    if tdb is None:
        return []
    clean_query = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    words = [w for w in clean_query.split() if len(w) >= 1][:7]
    if not words:
        return []
    query_filter = {
        "channel_id": channel_id,
        "$and": [{"title": {"$regex": re.escape(w), "$options": "i"}} for w in words],
    }
    return list(tdb["posts"].find(query_filter).sort("msg_id", -1).limit(limit))
