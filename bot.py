import html
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pymongo import MongoClient
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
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

IGNORE_WORDS = {
    "hi", "hii", "hello", "hey", "ok", "okay", "hmm", "hm", "yes", "no",
    "thanks", "thank you", "thnx", "bhai", "bro", "good morning", "good night",
    "kaise ho", "kya hal hai", "send", "please", "pls", "plz"
}


# Koyeb Health Check ke liye chhota HTTP Server
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running alive!")

    def log_message(self, format, *args):
        return  # Logs ko saaf rakhne ke liye


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    server.serve_forever()


def get_post_link(chat, msg_id: int) -> str:
    if chat.username:
        return f"https://t.me/{chat.username}/{msg_id}"
    clean_id = str(chat.id).replace("-100", "", 1)
    return f"https://t.me/c/{clean_id}/{msg_id}"


def smart_search(query: str, limit: int = 8):
    clean_query = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    words = [w for w in clean_query.split() if len(w) >= 1][:7]
    if not words:
        return []

    query_filter = {
        "$and": [{"title": {"$regex": re.escape(w), "$options": "i"}} for w in words]
    }
    return list(posts_col.find(query_filter).sort("_id", -1).limit(limit))


# 1. /start aur /id command
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (
        f"👋 नमस्ते <b>{html.escape(user.first_name)}</b>!\n\n"
        f"मैं एक Movie/Series Search Bot हूँ।\n"
        f"ग्रुप में किसी भी Movie या Series का नाम लिखें, मैं अपने चैनल से उसका लिंक दे दूँगा।\n\n"
        f"🆔 आपकी User ID: <code>{user.id}</code>\n"
        f"💬 इस Chat की ID: <code>{update.effective_chat.id}</code>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# 2. Channel Post Save / Update
async def save_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    post = update.channel_post or update.edited_channel_post
    if not post:
        return

    text = post.text or post.caption
    if not text:
        return

    link = get_post_link(post.chat, post.message_id)
    posts_col.update_one(
        {"_id": post.message_id},
        {"$set": {"title": text.strip(), "link": link}},
        upsert=True,
    )


# 3. Multiple Admins Add Command (Owner only)
async def add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text("❌ यह कमांड सिर्फ बॉट के Owner के लिए है।")
        return

    if update.message.reply_to_message:
        target = update.message.reply_to_message.from_user
        uid = target.id
        name = target.first_name or "Admin"
    elif context.args:
        try:
            uid = int(context.args[0])
            name = " ".join(context.args[1:]) if len(context.args) > 1 else "Admin"
        except ValueError:
            await update.message.reply_text(
                "⚠️ सही User ID डालें। उदाहरण:\n<code>/addadmin 987654321 Rahul</code>",
                parse_mode=ParseMode.HTML,
            )
            return
    else:
        await update.message.reply_text(
            "ℹ️ Admin जोड़ने के 2 तरीके:\n"
            "1. किसी के मैसेज पर Reply करके <code>/addadmin</code> लिखें।\n"
            "2. या लिखें: <code>/addadmin 987654321 Rahul</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    admins_col.update_one({"_id": uid}, {"$set": {"name": name}}, upsert=True)
    await update.message.reply_text(
        f"✅ <b>{html.escape(name)}</b> (<code>{uid}</code>) को Admin लिस्ट में जोड़ दिया गया है।",
        parse_mode=ParseMode.HTML,
    )


# 4. Remove Admin Command
async def remove_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    if update.message.reply_to_message:
        uid = update.message.reply_to_message.from_user.id
    elif context.args:
        try:
            uid = int(context.args[0])
        except ValueError:
            await update.message.reply_text("⚠️ सही User ID डालें।")
            return
    else:
        await update.message.reply_text(
            "ℹ️ हटाने के लिए लिखें: <code>/removeadmin 987654321</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    admins_col.delete_one({"_id": uid})
    await update.message.reply_text(
        f"🗑️ User ID <code>{uid}</code> को Admin लिस्ट से हटा दिया गया है।",
        parse_mode=ParseMode.HTML,
    )


# 5. List Admins Command
async def list_admins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    admins = list(admins_col.find())
    if not admins:
        await update.message.reply_text("📭 अभी कोई अलग Admin सेट नहीं है।")
        return

    msg = "👮 <b>बॉट के सभी Admins:</b>\n\n"
    for adm in admins:
        uid = adm["_id"]
        name = adm.get("name", "Admin")
        msg += f"• <a href='tg://user?id={uid}'>{html.escape(name)}</a> — <code>{uid}</code>\n"
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


# 6. Stats Command
async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    total_posts = posts_col.count_documents({})
    total_admins = admins_col.count_documents({})
    await update.message.reply_text(
        f"📊 <b>Bot Stats:</b>\n"
        f"🎬 कुल सेव की गई Posts: <b>{total_posts}</b>\n"
        f"👮 कुल Admins: <b>{total_admins}</b>",
        parse_mode=ParseMode.HTML,
    )


# 7. Group Search & Reply
async def search_in_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or msg.from_user.is_bot:
        return

    query = (msg.text or msg.caption or "").strip()
    if not query or len(query) < 3 or query.lower() in IGNORE_WORDS:
        return

    results = smart_search(query)

    if results:
        buttons = []
        for item in results:
            first_line = item["title"].split("\n")[0].strip()
            btn_text = f"🎬 {first_line[:45]}{'...' if len(first_line) > 45 else ''}"
            buttons.append([InlineKeyboardButton(text=btn_text, url=item["link"])])

        await msg.reply_text(
            f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे दिए गए रिजल्ट मिले हैं 👇",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode=ParseMode.HTML,
        )
    else:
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
        await msg.reply_text(not_found_msg, parse_mode=ParseMode.HTML)


if __name__ == "__main__":
    # Health check server ko background thread mein chalu karein
    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("id", start_cmd))
    app.add_handler(CommandHandler("addadmin", add_admin))
    app.add_handler(CommandHandler("removeadmin", remove_admin))
    app.add_handler(CommandHandler("admins", list_admins))
    app.add_handler(CommandHandler("stats", stats_cmd))

    app.add_handler(
        MessageHandler(
            filters.Chat(chat_id=CHANNEL_ID)
            & (filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST),
            save_channel_post,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.COMMAND,
            search_in_group,
        )
    )

    print("🚀 Bot Koyeb par chalu ho gaya hai!")
    app.run_polling()
