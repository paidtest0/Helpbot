import asyncio
import html
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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
CHANNEL_ID = int(os.environ["CHANNEL_ID"].strip())
MONGO_URI = os.environ["MONGO_URI"].strip()
PORT = int(os.environ.get("PORT", 8000))
# =========================================================

# MongoDB Connection
mongo_client = MongoClient(MONGO_URI)
db = mongo_client["movie_search_bot"]
posts_col = db["posts"]
admins_col = db["admins"]
settings_col = db["settings"]
pending_col = db["pending_searches"]

IGNORE_WORDS = {
    "hi", "hii", "hello", "hey", "ok", "okay", "hmm", "hm", "yes", "no",
    "thanks", "thank you", "thnx", "bhai", "bro", "good morning", "good night",
    "kaise ho", "kya hal hai", "send", "please", "pls", "plz"
}

import_state = {"count": 0, "task": None, "chat_id": None}
index_state = {"running": False, "task": None}


# Koyeb Health Check Server
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running alive!")

    def log_message(self, format, *args):
        return


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    server.serve_forever()


def get_settings():
    doc = settings_col.find_one({"_id": "config"}) or {}
    return {
        "delete_time": doc.get("delete_time", 300),
        "del_notfound": doc.get("del_notfound", False),
        "channel_link": doc.get("channel_link", ""),
        "force_sub": doc.get("force_sub", True),
    }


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


def smart_search(query: str, limit: int = 8):
    clean_query = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    words = [w for w in clean_query.split() if len(w) >= 1][:7]
    if not words:
        return []

    query_filter = {
        "$and": [{"title": {"$regex": re.escape(w), "$options": "i"}} for w in words]
    }
    return list(posts_col.find(query_filter).sort("_id", -1).limit(limit))


async def is_user_joined(bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        )
    except Exception:
        return True  # Agar bot channel mein admin nahi hai to crash na ho


def build_result_response(query: str, delay: int):
    results = smart_search(query)
    if results:
        buttons = []
        for item in results:
            first_line = item["title"].split("\n")[0].strip()
            btn_text = f"🎬 {first_line[:45]}{'...' if len(first_line) > 45 else ''}"
            buttons.append([InlineKeyboardButton(text=btn_text, url=item["link"])])

        text = f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे दिए गए रिजल्ट मिले हैं 👇"
        if delay > 0:
            text += f"\n\n⏳ <i>यह मैसेज {format_seconds(delay)} में अपने आप डिलीट हो जाएगा।</i>"
        return True, text, InlineKeyboardMarkup(buttons)

    admins = list(admins_col.find())
    if admins:
        admin_tags = " ".join(
            [f"<a href='tg://user?id={a['_id']}'>@{html.escape(a.get('name', 'Admin'))}</a>" for a in admins]
        )
    else:
        admin_tags = f"<a href='tg://user?id={OWNER_ID}'>@Admin</a>"

    not_found_msg = (
        f"😔 माफ़ कीजिए, <b>'{html.escape(query)}'</b> हमारे चैनल पर अभी उपलब्ध नहीं है।\n\n"
        f"📌 <b>कृपया सही जानकारी के साथ दोबारा अनुरोध करें:</b>\n"
        f"• <b>Google Screenshot</b> या <b>Google Poster</b> भेजें,\n"
        f"• या <b>Movie/Series का नाम Year (साल)</b> के साथ लिखें (जैसे: <i>Kalki 2024</i>)\n"
        f"• और हमारे एडमिन्स को टैग करें।\n\n"
        f"🔔 <b>Admins Alert:</b> {admin_tags}"
    )
    return False, not_found_msg, None


# 1. /start aur /id
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    cfg = get_settings()
    text = (
        f"👋 नमस्ते <b>{html.escape(user.first_name)}</b>!\n\n"
        f"मैं एक Advanced Auto-Filter Movie/Series Bot हूँ।\n"
        f"ग्रुप में किसी भी Movie/Series का नाम लिखें, मैं चैनल से लिंक दे दूँगा।\n\n"
        f"⏱️ Auto-Delete: <b>{format_seconds(cfg['delete_time'])}</b>\n"
        f"🔒 Force-Join: <b>{'ON' if (cfg['force_sub'] and cfg['channel_link']) else 'OFF'}</b>\n"
        f"🆔 आपकी ID: <code>{user.id}</code>\n"
        f"💬 Chat ID: <code>{update.effective_chat.id}</code>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# 2. /setlink - Apne Channel ka Invite Link Set karna
async def set_link_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text("❌ यह कमांड सिर्फ बॉट के Owner के लिए है।")
        return

    if not context.args:
        cfg = get_settings()
        curr = cfg["channel_link"] or "अभी सेट नहीं है"
        await update.message.reply_text(
            f"🔗 <b>अभी का Channel Link:</b> {html.escape(curr)}\n\n"
            f"<b>सेट करने के तरीके:</b>\n"
            f"• <code>/setlink https://t.me/+AbCdEfGh</code>\n"
            f"• <code>/setlink @MyChannelUsername</code>\n"
            f"• <code>/setlink auto</code> (बॉट खुद चैनल का Invite Link बना लेगा)",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    arg = context.args[0].strip()
    if arg.lower() == "auto":
        try:
            chat = await context.bot.get_chat(CHANNEL_ID)
            if chat.username:
                link = f"https://t.me/{chat.username}"
            else:
                link = await context.bot.export_chat_invite_link(CHANNEL_ID)
        except Exception as e:
            await update.message.reply_text(f"❌ Auto link नहीं बन सका: <code>{html.escape(str(e))}</code>\nकृपया खुद <code>/setlink https://t.me/+...</code> भेजें।", parse_mode=ParseMode.HTML)
            return
    elif arg.startswith("@"):
        link = f"https://t.me/{arg[1:]}"
    elif arg.startswith("https://t.me/") or arg.startswith("http://t.me/"):
        link = arg
    else:
        await update.message.reply_text("⚠️ सही Telegram Link या @Username डालें।")
        return

    settings_col.update_one(
        {"_id": "config"},
        {"$set": {"channel_link": link, "force_sub": True}},
        upsert=True,
    )
    await update.message.reply_text(
        f"✅ Channel Link सेट हो गया है और **Force-Join ON** कर दिया गया है!\n🔗 {html.escape(link)}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# 3. /forcesub on/off
async def force_sub_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    if not context.args or context.args[0].lower() not in {"on", "off"}:
        cfg = get_settings()
        await update.message.reply_text(
            f"🔒 Force-Join अभी <b>{'ON ✅' if cfg['force_sub'] else 'OFF ❌'}</b> है।\n"
            f"बदलने के लिए भेजें: <code>/forcesub on</code> या <code>/forcesub off</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    val = context.args[0].lower() == "on"
    settings_col.update_one({"_id": "config"}, {"$set": {"force_sub": val}}, upsert=True)
    await update.message.reply_text(
        f"✅ Force-Join अब <b>{'ON' if val else 'OFF'}</b> कर दिया गया है।",
        parse_mode=ParseMode.HTML,
    )


# 4. /index - Purani saari posts automatic scan karke save karna
async def run_index_job(bot, chat_id: int, status_msg_id: int, start_id: int, end_id: int):
    checked = 0
    saved = 0
    skipped = 0
    total = (end_id - start_id) + 1

    try:
        chan_chat = await bot.get_chat(CHANNEL_ID)
        mid = start_id
        while mid <= end_id and index_state["running"]:
            try:
                fwd = await bot.forward_message(
                    chat_id=chat_id,
                    from_chat_id=CHANNEL_ID,
                    message_id=mid,
                    disable_notification=True,
                )
                text = extract_post_text(fwd)
                if text:
                    link = get_post_link(chan_chat, mid)
                    posts_col.update_one(
                        {"_id": mid},
                        {"$set": {"title": text, "link": link}},
                        upsert=True,
                    )
                    saved += 1
                else:
                    skipped += 1

                try:
                    await bot.delete_message(chat_id=chat_id, message_id=fwd.message_id)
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
                        chat_id=chat_id,
                        message_id=status_msg_id,
                        text=(
                            f"⏳ <b>Indexing चल रही है...</b>\n\n"
                            f"📊 Checked: <b>{checked} / {total}</b>\n"
                            f"✅ Saved: <b>{saved}</b>\n"
                            f"⚠️ Skipped (Empty/Deleted): <b>{skipped}</b>\n\n"
                            f"रोकने के लिए <code>/stopindex</code> भेजें।"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        total_db = posts_col.count_documents({})
        state_title = "✅ Indexing पूरी हुई!" if index_state["running"] else "🛑 Indexing रोक दी गई!"
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=status_msg_id,
            text=(
                f"<b>{state_title}</b>\n\n"
                f"📊 कुल Checked: <b>{checked}</b>\n"
                f"✅ नई/अपडेटेड Saved Posts: <b>{saved}</b>\n"
                f"⚠️ Skipped: <b>{skipped}</b>\n"
                f"🎬 डेटाबेस में कुल Movies/Series: <b>{total_db}</b>"
            ),
            parse_mode=ParseMode.HTML,
        )
    finally:
        index_state["running"] = False
        index_state["task"] = None


async def index_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text("❌ यह कमांड सिर्फ बॉट के Owner के लिए है।")
        return

    if update.effective_chat.type != "private":
        await update.message.reply_text("ℹ️ कृपया <code>/index</code> कमांड बॉट के Inbox (DM) में चलाएं।", parse_mode=ParseMode.HTML)
        return

    if index_state["running"]:
        await update.message.reply_text("⚠️ एक Indexing पहले से चल रही है! रोकने के लिए <code>/stopindex</code> भेजें।", parse_mode=ParseMode.HTML)
        return

    start_id = 1
    end_id = None
    replied = update.message.reply_to_message

    if replied and isinstance(replied.forward_origin, MessageOriginChannel):
        if replied.forward_origin.chat.id != CHANNEL_ID:
            await update.message.reply_text("⚠️ यह पोस्ट आपके सेट किए गए चैनल की नहीं है।")
            return
        end_id = replied.forward_origin.message_id
        if context.args:
            try:
                start_id = int(context.args[0])
            except ValueError:
                pass
    elif context.args:
        if len(context.args) == 1:
            m = re.search(r"/(\d+)$", context.args[0].strip())
            if m:
                end_id = int(m.group(1))
            else:
                try:
                    end_id = int(context.args[0])
                except ValueError:
                    pass
        elif len(context.args) >= 2:
            try:
                start_id = int(context.args[0])
                m = re.search(r"/(\d+)$", context.args[1].strip())
                end_id = int(m.group(1)) if m else int(context.args[1])
            except ValueError:
                pass

    if not end_id or start_id < 1 or start_id > end_id:
        await update.message.reply_text(
            "📌 <b>/index चलाने के आसान तरीके:</b>\n\n"
            "1️⃣ अपने चैनल की सबसे <b>आख़िरी पोस्ट का Link</b> कॉपी करके भेजें:\n"
            "<code>/index https://t.me/c/123456789/500</code>\n\n"
            "2️⃣ या चैनल की आख़िरी पोस्ट को यहाँ Forward करें और उस पर <b>Reply</b> करके लिखें:\n"
            "<code>/index</code>\n\n"
            "3️⃣ या नंबर से रेंज दें:\n"
            "<code>/index 1 500</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await update.message.reply_text(
        f"🚀 <b>Indexing शुरू हो रही है...</b> (ID <code>{start_id}</code> से <code>{end_id}</code> तक)",
        parse_mode=ParseMode.HTML,
    )
    index_state["running"] = True
    index_state["task"] = asyncio.create_task(
        run_index_job(context.bot, update.effective_chat.id, status_msg.message_id, start_id, end_id)
    )


async def stop_index_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not index_state["running"]:
        await update.message.reply_text("ℹ️ अभी कोई Indexing नहीं चल रही है।")
        return
    index_state["running"] = False
    await update.message.reply_text("🛑 Indexing को रोका जा रहा है, कुछ सेकंड रुकें...")


# 5. Auto-Delete Time & Not-Found Commands
async def set_time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    if not context.args:
        cfg = get_settings()
        await update.message.reply_text(
            f"⏱️ अभी का Auto-Delete Time: <b>{format_seconds(cfg['delete_time'])}</b>\n\n"
            f"उदाहरण: <code>/settime 30</code> | <code>/settime 5m</code> | <code>/settime 0</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    try:
        seconds = parse_time_arg(context.args[0])
        if seconds < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ सही समय लिखें (जैसे: <code>/settime 5m</code>)", parse_mode=ParseMode.HTML)
        return

    settings_col.update_one({"_id": "config"}, {"$set": {"delete_time": seconds}}, upsert=True)
    await update.message.reply_text(
        f"✅ Auto-Delete Time अब <b>{format_seconds(seconds)}</b> सेट हो गया है।",
        parse_mode=ParseMode.HTML,
    )


async def del_notfound_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    if not context.args or context.args[0].lower() not in {"on", "off"}:
        cfg = get_settings()
        await update.message.reply_text(
            f"ℹ️ Not-Found Auto-Delete अभी <b>{'ON ✅' if cfg['del_notfound'] else 'OFF ❌'}</b> है।\n"
            f"बदलने के लिए: <code>/delnotfound on</code> या <code>/delnotfound off</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    val = context.args[0].lower() == "on"
    settings_col.update_one({"_id": "config"}, {"$set": {"del_notfound": val}}, upsert=True)
    await update.message.reply_text(f"✅ Not-Found Auto-Delete अब <b>{'ON' if val else 'OFF'}</b> कर दिया गया है।", parse_mode=ParseMode.HTML)


# 6. Channel Posts Save + Forward Batch Import
async def save_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    post = update.channel_post or update.edited_channel_post
    if not post:
        return
    text = extract_post_text(post)
    if not text:
        return
    link = get_post_link(post.chat, post.message_id)
    posts_col.update_one({"_id": post.message_id}, {"$set": {"title": text, "link": link}}, upsert=True)


async def send_import_summary(bot):
    await asyncio.sleep(3)
    count = import_state["count"]
    chat_id = import_state["chat_id"]
    import_state["count"] = 0
    import_state["task"] = None
    if count > 0 and chat_id:
        total = posts_col.count_documents({})
        await bot.send_message(
            chat_id=chat_id,
            text=f"✅ <b>{count} पुरानी Posts</b> सेव हो गईं!\n🎬 डेटाबेस में कुल <b>{total}</b> Movies/Series हैं।",
            parse_mode=ParseMode.HTML,
        )


async def import_forwarded_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or update.effective_user.id != OWNER_ID:
        return
    origin = msg.forward_origin
    if not isinstance(origin, MessageOriginChannel) or origin.chat.id != CHANNEL_ID:
        return
    text = extract_post_text(msg)
    if not text:
        return

    link = get_post_link(origin.chat, origin.message_id)
    posts_col.update_one({"_id": origin.message_id}, {"$set": {"title": text, "link": link}}, upsert=True)

    import_state["count"] += 1
    import_state["chat_id"] = msg.chat_id
    if import_state["task"] and not import_state["task"].done():
        import_state["task"].cancel()
    import_state["task"] = asyncio.create_task(send_import_summary(context.bot))


# 7. Admin Management & Stats
async def add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if update.message.reply_to_message:
        target = update.message.reply_to_message.from_user
        uid, name = target.id, target.first_name or "Admin"
    elif context.args:
        try:
            uid = int(context.args[0])
            name = " ".join(context.args[1:]) if len(context.args) > 1 else "Admin"
        except ValueError:
            await update.message.reply_text("⚠️ सही User ID डालें।")
            return
    else:
        await update.message.reply_text("ℹ️ Reply में <code>/addadmin</code> लिखें या <code>/addadmin ID Name</code> भेजें।", parse_mode=ParseMode.HTML)
        return

    admins_col.update_one({"_id": uid}, {"$set": {"name": name}}, upsert=True)
    await update.message.reply_text(f"✅ <b>{html.escape(name)}</b> (<code>{uid}</code>) को Admin लिस्ट में जोड़ दिया गया है।", parse_mode=ParseMode.HTML)


async def remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if update.message.reply_to_message:
        uid = update.message.reply_to_message.from_user.id
    elif context.args:
        try:
            uid = int(context.args[0])
        except ValueError:
            return
    else:
        return
    admins_col.delete_one({"_id": uid})
    await update.message.reply_text(f"🗑️ User ID <code>{uid}</code> को हटा दिया गया है।", parse_mode=ParseMode.HTML)


async def list_admins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    admins = list(admins_col.find())
    if not admins:
        await update.message.reply_text("📭 अभी कोई अलग Admin सेट नहीं है।")
        return
    msg = "👮 <b>बॉट के सभी Admins:</b>\n\n"
    for a in admins:
        msg += f"• <a href='tg://user?id={a['_id']}'>{html.escape(a.get('name', 'Admin'))}</a> — <code>{a['_id']}</code>\n"
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    cfg = get_settings()
    await update.message.reply_text(
        f"📊 <b>Bot Stats:</b>\n"
        f"🎬 कुल Posts: <b>{posts_col.count_documents({})}</b>\n"
        f"👮 कुल Admins: <b>{admins_col.count_documents({})}</b>\n"
        f"⏱️ Auto-Delete: <b>{format_seconds(cfg['delete_time'])}</b>\n"
        f"🗑️ Not-Found Delete: <b>{'ON' if cfg['del_notfound'] else 'OFF'}</b>\n"
        f"🔒 Force-Join: <b>{'ON' if (cfg['force_sub'] and cfg['channel_link']) else 'OFF'}</b>\n"
        f"🔗 Channel Link: {html.escape(cfg['channel_link'] or 'सेट नहीं है')}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# 8. Group Search + Force-Sub Gate + Auto-Delete
async def search_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or msg.from_user.is_bot:
        return

    query = (msg.text or msg.caption or "").strip()
    if not query or len(query) < 3 or query.lower() in IGNORE_WORDS:
        return

    cfg = get_settings()
    delay = cfg["delete_time"]

    # Force-Sub Check
    if cfg["force_sub"] and cfg["channel_link"]:
        joined = await is_user_joined(context.bot, msg.from_user.id)
        if not joined:
            key = f"{msg.from_user.id}:{msg.message_id}"
            pending_col.update_one(
                {"_id": key},
                {"$set": {"query": query, "chat_id": msg.chat_id, "user_msg_id": msg.message_id}},
                upsert=True,
            )
            buttons = [
                [InlineKeyboardButton("📢 Join Channel (यहाँ जुड़ें)", url=cfg["channel_link"])],
                [InlineKeyboardButton("🔄 Join कर लिया, Link दो", callback_data=f"fsub:{key}")],
            ]
            sent_msg = await msg.reply_text(
                f"🔒 <b>{html.escape(msg.from_user.first_name)}</b>, Movie/Series के लिंक देखने के लिए पहले हमारा <b>Main Channel Join</b> करना ज़रूरी है!\n\n"
                f"1️⃣ ऊपर <b>'Join Channel'</b> बटन दबाकर चैनल Join करें।\n"
                f"2️⃣ फिर <b>'Join कर लिया, Link दो'</b> पर क्लिक करें।",
                reply_markup=InlineKeyboardMarkup(buttons),
                parse_mode=ParseMode.HTML,
            )
            if delay > 0:
                asyncio.create_task(
                    delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
                )
            return

    found, text, markup = build_result_response(query, delay)
    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)

    if delay > 0 and (found or cfg["del_notfound"]):
        asyncio.create_task(
            delete_later(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
        )


# 9. Force-Sub "Try Again" Button Callback
async def fsub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cb = update.callback_query
    parts = cb.data.split(":")
    if len(parts) != 3:
        await cb.answer()
        return

    target_uid = int(parts[1])
    user_msg_id = int(parts[2])

    if cb.from_user.id != target_uid:
        await cb.answer("⚠️ यह बटन आपके लिए नहीं है! ग्रुप में खुद Movie का नाम लिखें।", show_alert=True)
        return

    if not await is_user_joined(context.bot, cb.from_user.id):
        await cb.answer("❌ आपने अभी तक चैनल Join नहीं किया है! पहले 'Join Channel' दबाकर जुड़ें।", show_alert=True)
        return

    key = f"{target_uid}:{user_msg_id}"
    doc = pending_col.find_one({"_id": key})
    if not doc:
        await cb.answer("⏳ यह रिक्वेस्ट पुरानी हो चुकी है, कृपया दोबारा नाम लिखें।", show_alert=True)
        return

    pending_col.delete_one({"_id": key})
    await cb.answer("✅ चैनल Join करने के लिए धन्यवाद!")

    cfg = get_settings()
    delay = cfg["delete_time"]
    found, text, markup = build_result_response(doc["query"], delay)
    await cb.message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)

    if delay > 0 and (found or cfg["del_notfound"]):
        asyncio.create_task(
            delete_later(context.bot, cb.message.chat_id, [user_msg_id, cb.message.message_id], delay)
        )


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", start_cmd))
    app.add_handler(CommandHandler("setlink", set_link_cmd))
    app.add_handler(CommandHandler("forcesub", force_sub_cmd))
    app.add_handler(CommandHandler("index", index_cmd))
    app.add_handler(CommandHandler("stopindex", stop_index_cmd))
    app.add_handler(CommandHandler("settime", set_time_cmd))
    app.add_handler(CommandHandler("delnotfound", del_notfound_cmd))
    app.add_handler(CommandHandler("addadmin", add_admin))
    app.add_handler(CommandHandler("removeadmin", remove_admin))
    app.add_handler(CommandHandler("admins", list_admins))
    app.add_handler(CommandHandler("stats", stats_cmd))

    app.add_handler(CallbackQueryHandler(fsub_callback, pattern=r"^fsub:"))

    app.add_handler(
        MessageHandler(
            filters.Chat(chat_id=CHANNEL_ID)
            & (filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST),
            save_channel_post,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.FORWARDED,
            import_forwarded_post,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.COMMAND,
            search_in_group,
        )
    )

    print("🚀 Pro Movie Bot Koyeb par chalu ho gaya hai!")
    app.run_polling()
