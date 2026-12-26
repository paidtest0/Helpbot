import asyncio
import html
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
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

from config import (
    BOT_TOKEN,
    DEFAULT_PAID_MSG,
    NO_PREVIEW,
    OWNER_ID,
    PORT,
    auth_users_col,
    bot_cfg_col,
    channel_routes_col,
    db_clients,
    delete_queue_col,
    dm_users_col,
    extract_post_text,
    format_seconds,
    get_global_cfg,
    get_group_delay,
    get_post_link,
    get_tenant_db,
    group_routes_col,
    import_states,
    index_states,
    is_chat_admin,
    is_user_authorized,
    is_user_joined,
    logger,
    main_client,
    parse_time_arg,
    safe_edit,
    schedule_delete,
    smart_search,
    test_mongo_sync,
    user_dbs_col,
    user_input_state,
)
from ai_helper import (
    QUALITY_KEYWORDS,
    ai_human_assistant,
    analyze_photo_with_ai,
    check_conversational_reply,
    extract_clean_candidates,
    get_google_suggestions,
    get_paid_text,
)
from moderation import (
    MUTE_PERMS,
    UNMUTE_PERMS,
    add_to_waitlist,
    add_vip_member,
    detect_violation,
    is_night_locked,
    log_trending_request,
    notify_waitlist_on_upload,
    punish_and_alert,
)
from panels import (
    build_admins_panel,
    build_group_panel,
    build_main_menu,
    build_owner_panel,
    build_trending_panel,
    build_vip_panel,
)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"A-to-Z Ultimate Movie Bot is Alive!")

    def log_message(self, format, *args):
        return


def start_health_server():
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()


# ================= BACKGROUND WORKERS (RESTART-PROOF) =================
async def restart_proof_delete_worker(bot):
    while True:
        await asyncio.sleep(15)
        try:
            now = time.time()
            due = list(delete_queue_col.find({"delete_at": {"$lte": now}}).limit(50))
            for doc in due:
                try:
                    await bot.delete_message(chat_id=doc["chat_id"], message_id=doc["msg_id"])
                except Exception:
                    pass
                delete_queue_col.delete_one({"_id": doc["_id"]})
        except Exception as e:
            logger.warning("Delete worker error: %s", e)


async def vip_expiry_worker(bot):
    while True:
        await asyncio.sleep(1800)
        try:
            now = time.time()
            for route in group_routes_col.find({}):
                tdb = get_tenant_db(route["owner_id"])
                if tdb is None:
                    continue
                gid = route["_id"]
                cfg = tdb["groups"].find_one({"_id": gid})
                if not cfg:
                    continue
                expired = list(tdb["vips"].find({"group_id": gid, "expires_at": {"$lte": now}, "notified_expired": {"$ne": True}}))
                for v in expired:
                    tdb["vips"].update_one({"_id": v["_id"]}, {"$set": {"notified_expired": True}})
                    vname = html.escape(str(v.get("name") or "VIP"))
                    try:
                        await bot.send_message(
                            chat_id=v["user_id"],
                            text=f"⏳ <b>{vname}</b>, आपका <b>Paid Membership</b> समाप्त हो गया है! रिन्यू करने के लिए Admin से संपर्क करें।",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass
                    for adm in (cfg.get("admins") or []):
                        try:
                            await bot.send_message(
                                chat_id=adm["user_id"],
                                text=f"👑 <b>VIP Expired Alert:</b>\nग्रुप: {html.escape(str(cfg.get('title') or 'Group'))}\nयूज़र: <b>{vname}</b> (<code>{v['user_id']}</code>)",
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception:
                            pass
        except Exception as e:
            logger.warning("VIP worker error: %s", e)


async def on_startup(app):
    asyncio.create_task(restart_proof_delete_worker(app.bot))
    asyncio.create_task(vip_expiry_worker(app.bot))


# ================= ACCESS & RESPONSE HELPERS =================
async def check_dm_access(target_msg, user, bot) -> bool:
    dm_users_col.update_one({"_id": user.id}, {"$set": {"name": user.first_name or "User", "last_at": time.time()}}, upsert=True)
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
            f"🔐 <b>Permission ज़रूरी है!</b>\n\nइस बॉट को इस्तेमाल करने के लिए पहले <b>Bot Owner</b> से Permission लें।\n🆔 आपकी User ID: <code>{user.id}</code>",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode=ParseMode.HTML,
        )
        return False
    return True


async def reply_assistant_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    sent = await msg.reply_text(
        "🤖 <b>मैं एक Movie/Series Assistant Bot हूँ!</b>\nयहाँ सिर्फ मूवी/सीरीज़ का नाम लिखें, ग्रुप में <code>/</code> कमांड न भेजें।",
        parse_mode=ParseMode.HTML,
    )
    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)


async def notify_admins_dm(bot, group_cfg: dict, query: str, requester, photo_file_id: str = None):
    admins = group_cfg.get("admins") or []
    if not admins and group_cfg.get("owner_id"):
        admins = [{"user_id": group_cfg["owner_id"], "name": "Admin"}]

    g_title = html.escape(str(group_cfg.get("title") or "Group"))
    req_link = f"<a href='tg://user?id={requester.id}'>{html.escape(requester.first_name or 'User')}</a>"

    if photo_file_id:
        dm_text = (
            f"📸 <b>नया Google Poster / Screenshot Request!</b>\n\n"
            f"👥 <b>ग्रुप:</b> {g_title}\n👤 <b>यूज़र:</b> {req_link}\n"
            f"💬 <b>नाम/कैप्शन:</b> {html.escape(query or 'कोई नाम नहीं')}\n\nकृपया इसे चैनल में Add कर दें!"
        )
    else:
        dm_text = (
            f"📩 <b>नई Movie/Series Request!</b>\n\n"
            f"🎬 <b>नाम:</b> <code>{html.escape(query)}</code>\n"
            f"👥 <b>ग्रुप:</b> {g_title}\n👤 <b>यूज़र:</b> {req_link}\n\n❌ चैनल में उपलब्ध नहीं है, कृपया Add कर दें!"
        )

    for adm in admins:
        try:
            if photo_file_id:
                await bot.send_photo(chat_id=adm["user_id"], photo=photo_file_id, caption=dm_text, parse_mode=ParseMode.HTML)
            else:
                await bot.send_message(chat_id=adm["user_id"], text=dm_text, parse_mode=ParseMode.HTML)
        except Exception:
            pass


def build_found_response(query: str, results: list, group_cfg: dict, intro: str = "", ask_quality: bool = False):
    delay = get_group_delay(group_cfg)
    ad_text = str(group_cfg.get("ad_text") or "").strip()
    buttons = [[InlineKeyboardButton(f"🎬 {item['title'].splitlines()[0].strip()[:45]}", url=item["link"])] for item in results]

    text = f"{intro}\n\n" if intro else ""
    text += f"✅ <b>'{html.escape(query)}'</b> के लिए नीचे रिजल्ट मिले हैं 👇"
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
    if suggestions and tdb is not None:
        tdb["pending_searches"].update_one(
            {"_id": key},
            {"$set": {"group_id": group_id, "user_id": user_id, "user_msg_id": user_msg_id, "suggestions": suggestions}},
            upsert=True,
        )

    buttons = [
        [InlineKeyboardButton(f"✨ क्या आपका मतलब '{sug[:30]}' था?", callback_data=f"sug:{group_id}:{user_id}:{user_msg_id}:{idx}")]
        for idx, sug in enumerate(suggestions[:2])
    ]
    buttons.append([InlineKeyboardButton("🔍 Google पर सही Spelling देखें", url=f"https://www.google.com/search?q={query.replace(' ', '+')}+movie")])

    delay = get_group_delay(group_cfg)
    ad_text = str(group_cfg.get("ad_text") or "").strip()
    text = (
        f"😔 माफ़ कीजिए, <b>'{html.escape(query)}'</b> अभी चैनल पर उपलब्ध नहीं है।\n\n"
        f"📌 ऊपर <b>Google Suggestion</b> चेक करें या सही नाम + Year लिखें (या <b>Google Poster</b> भेजें)।\n"
        f"🔔 <i>आपकी रिक्वेस्ट Admins को भेज दी गई है—जैसे ही Upload होगी, आपको Tag करके बता दिया जाएगा!</i>"
    )
    if ask_quality:
        text += f"\n\n{get_paid_text(group_cfg)}"
    if ad_text:
        text += f"\n\n📢 {html.escape(ad_text)}"
    if delay > 0 and group_cfg.get("del_notfound", True):
        text += f"\n⏳ <i>यह मैसेज {format_seconds(delay)} में डिलीट हो जाएगा।</i>"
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

    if not await check_dm_access(msg, user, context.bot):
        return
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
        txt = f"📊 Group ID: <code>{msg.chat.id}</code>\n• Bot: {bot_adm}\n• Status: ❌ Connected नहीं है (/connect चलाएं)"
    else:
        tdb = get_tenant_db(route["owner_id"])
        cnt = tdb["posts"].count_documents({"channel_id": route["channel_id"]}) if tdb is not None else 0
        txt = f"📊 Group ID: <code>{msg.chat.id}</code>\n• Channel: <code>{route['channel_id']}</code>\n• Bot: {bot_adm}\n• Movies: <b>{cnt}</b>"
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
        sent = await msg.reply_text("🔐 पहले Bot Owner से Permission लें (DM में /start दबाएं)।")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return

    tdb = get_tenant_db(user.id)
    if tdb is None:
        sent = await msg.reply_text("⚠️ पहले DM में <b>Set My Database</b> से अपना MongoDB Database जोड़ें!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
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
        sent = await msg.reply_text("📌 Channel की 1 पोस्ट Forward करके Reply में <code>/connect</code> लिखें (या <code>/connect -100ID</code>)।", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 20)
        return

    existing_c = channel_routes_col.find_one({"_id": channel_id})
    if existing_c and existing_c["owner_id"] != user.id and user.id != OWNER_ID:
        sent = await msg.reply_text("❌ यह चैनल पहले से किसी दूसरे यूज़र से जुड़ा है।")
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)
        return

    try:
        bm = await context.bot.get_chat_member(channel_id, context.bot.id)
        if bm.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
            raise ValueError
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


# ================= INDEXING & DM INPUT =================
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
                    tdb["posts"].update_one(
                        {"_id": f"{channel_id}:{mid}"},
                        {"$set": {"channel_id": channel_id, "msg_id": mid, "title": text, "link": get_post_link(chan_chat, mid)}},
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
            except BadRequest:
                skipped += 1; checked += 1; mid += 1; await asyncio.sleep(0.35)
            except Exception:
                skipped += 1; checked += 1; mid += 1; await asyncio.sleep(0.5)

            if checked % 15 == 0 or mid > end_id:
                try:
                    await bot.edit_message_text(
                        chat_id=dm_chat_id, message_id=status_msg_id,
                        text=f"⏳ <b>Indexing:</b> {checked}/{total}\n✅ Saved: <b>{saved}</b> | ⚠️ Skipped: <b>{skipped}</b>",
                        reply_markup=stop_markup, parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        total_db = tdb["posts"].count_documents({"channel_id": channel_id})
        title_txt = "✅ Indexing पूरी हुई!" if state["running"] else "🛑 Indexing रोकी गई!"
        await bot.edit_message_text(
            chat_id=dm_chat_id, message_id=status_msg_id,
            text=f"<b>{title_txt}</b>\n\n✅ Saved: <b>{saved}</b>\n🎬 कुल Movies/Series: <b>{total_db}</b>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ Group Settings", callback_data=f"grp:{gid}")]]),
            parse_mode=ParseMode.HTML,
        )
    finally:
        state["running"] = False
        state["task"] = None


async def send_import_summary(bot, user_id: int):
    await asyncio.sleep(3)
    st = import_states.get(user_id)
    if not st or st["count"] <= 0:
        return
    count, chat_id = st["count"], st["chat_id"]
    st["count"] = 0
    st["task"] = None
    await bot.send_message(chat_id=chat_id, text=f"✅ <b>{count} पुरानी Posts</b> सेव हो गईं!", parse_mode=ParseMode.HTML)


async def handle_pm_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.message, update.effective_user
    if not msg or msg.from_user.is_bot:
        return
    if not await check_dm_access(msg, user, context.bot):
        return

    st = user_input_state.get(user.id)
    if st:
        action, gid = st["action"], st.get("gid")
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="dm:cancel")]])

        if action == "setdb":
            uri = (msg.text or "").strip()
            if not (uri.startswith("mongodb://") or uri.startswith("mongodb+srv://")):
                await msg.reply_text("⚠️ सही MongoDB URI भेजें।", reply_markup=cancel_btn)
                return
            w = await msg.reply_text("⏳ कनेक्शन चेक हो रहा है...")
            try:
                nc = await asyncio.to_thread(test_mongo_sync, uri)
            except Exception as e:
                await w.edit_text(f"❌ Error: <code>{html.escape(str(e)[:120])}</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML)
                return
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
                if not uid:
                    await msg.reply_text("⚠️ सही User ID भेजें या मैसेज Forward करें।", reply_markup=cancel_btn)
                    return
                auth_users_col.update_one({"_id": uid}, {"$set": {"allowed": True}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text(f"✅ User <code>{uid}</code> Allowed!", reply_markup=own_back, parse_mode=ParseMode.HTML)
                return
            if action == "own_disallow":
                try: uid = int((msg.text or "").strip())
                except ValueError:
                    await msg.reply_text("⚠️ सही User ID भेजें।", reply_markup=cancel_btn)
                    return
                auth_users_col.delete_one({"_id": uid})
                user_input_state.pop(user.id, None)
                await msg.reply_text(f"🗑️ User <code>{uid}</code> Removed!", reply_markup=own_back, parse_mode=ParseMode.HTML)
                return
            if action == "own_setupd":
                parts = (msg.text or "").strip().split()
                if len(parts) < 2:
                    await msg.reply_text("⚠️ फॉर्मेट: <code>-100ChannelID https://t.me/Link</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML)
                    return
                try:
                    uchan_id = int(parts[0])
                    ulink = f"https://t.me/{parts[1][1:]}" if parts[1].startswith("@") else parts[1]
                except ValueError:
                    await msg.reply_text("⚠️ सही ID व Link भेजें।", reply_markup=cancel_btn)
                    return
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"update_channel_id": uchan_id, "update_channel_link": ulink}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text("✅ Update Channel सेट हो गया!", reply_markup=own_back)
                return
            if action == "own_setai":
                key = (msg.text or "").strip()
                if len(key) < 15:
                    await msg.reply_text("⚠️ सही Gemini API Key पेस्ट करें।", reply_markup=cancel_btn)
                    return
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"gemini_key": key}}, upsert=True)
                user_input_state.pop(user.id, None)
                await msg.reply_text("✅ <b>Gemini AI Key सेट हो गई!</b> अब AI Photo Guard और Human Chat ON हैं।", reply_markup=own_back, parse_mode=ParseMode.HTML)
                return
            if action == "own_bcast":
                user_input_state.pop(user.id, None)
                targets = [d["_id"] for d in dm_users_col.find({})] + [g["_id"] for g in group_routes_col.find({})]
                sent_cnt = 0
                status = await msg.reply_text(f"📣 Broadcast भेजा जा रहा है ({len(targets)} चैट्स)...")
                for tid in set(targets):
                    try:
                        await msg.copy(chat_id=tid)
                        sent_cnt += 1
                        await asyncio.sleep(0.05)
                    except Exception:
                        pass
                await status.edit_text(f"✅ <b>Broadcast पूरा हुआ!</b>\nकुल भेजे गए: <b>{sent_cnt}</b>", reply_markup=own_back, parse_mode=ParseMode.HTML)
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
            if link.startswith("@"): link = f"https://t.me/{link[1:]}"
            if not (link.startswith("https://t.me/") or link.startswith("http://t.me/")):
                await msg.reply_text("⚠️ सही लिंक भेजें।", reply_markup=cancel_btn)
                return
            tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ Join Link सेट और Force-Join ON!", reply_markup=back_btn)
            return

        if action == "g_time":
            try:
                sec = parse_time_arg(msg.text or "")
                if sec < 0: raise ValueError
            except ValueError:
                await msg.reply_text("⚠️ सही समय लिखें (`30`, `5m`, `1h`, `0`)।", reply_markup=cancel_btn)
                return
            tdb["groups"].update_one({"_id": gid}, {"$set": {"delete_time": sec}})
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ Auto-Delete: <b>{format_seconds(sec)}</b>", reply_markup=back_btn, parse_mode=ParseMode.HTML)
            return

        if action in ("g_ad", "g_paid"):
            field = "ad_text" if action == "g_ad" else "paid_msg"
            tdb["groups"].update_one({"_id": gid}, {"$set": {field: (msg.text or "").strip()}})
            user_input_state.pop(user.id, None)
            await msg.reply_text("✅ मैसेज अपडेट हो गया!", reply_markup=back_btn)
            return

        if action == "g_addadmin":
            uid, name = None, "Admin"
            if isinstance(msg.forward_origin, MessageOriginUser):
                u = msg.forward_origin.sender_user
                uid, name = u.id, u.first_name or "Admin"
            elif msg.text:
                p = msg.text.strip().split()
                try:
                    uid = int(p[0])
                    name = " ".join(p[1:]) if len(p) > 1 else "Admin"
                except ValueError:
                    pass
            if not uid:
                await msg.reply_text("⚠️ सही `UserID Name` भेजें।", reply_markup=cancel_btn)
                return
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != uid]
            admins.append({"user_id": uid, "name": name})
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}})
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ <b>{html.escape(name)}</b> जुड़ गए! (DM पाने हेतु इन्हें 1 बार /start दबाना होगा)", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👮 Admins List", callback_data=f"gadm:list:{gid}")]]), parse_mode=ParseMode.HTML)
            return

        if action == "g_addvip":
            p = (msg.text or "").strip().split()
            try:
                uid = int(p[0])
                days = int(p[1])
                name = " ".join(p[2:]) if len(p) > 2 else "VIP"
                if days < 1: raise ValueError
            except Exception:
                await msg.reply_text("⚠️ फॉर्मेट: <code>UserID Days Name</code>\nउदाहरण: <code>987654321 30 Rahul</code>", reply_markup=cancel_btn, parse_mode=ParseMode.HTML)
                return
            add_vip_member(tdb, gid, uid, name, days)
            user_input_state.pop(user.id, None)
            await msg.reply_text(f"✅ <b>{html.escape(name)}</b> को <b>{days} दिन</b> के लिए VIP जोड़ दिया गया!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("👑 VIP List", callback_data=f"gvip:list:{gid}")]]), parse_mode=ParseMode.HTML)
            return

        if action == "g_index":
            if index_states.get(user.id, {}).get("running"):
                await msg.reply_text("⚠️ Indexing पहले से चल रही है!", reply_markup=back_btn)
                user_input_state.pop(user.id, None)
                return
            cid = cfg["channel_id"]
            end_id = None
            if isinstance(msg.forward_origin, MessageOriginChannel) and msg.forward_origin.chat.id == cid:
                end_id = msg.forward_origin.message_id
            elif msg.text:
                m = re.search(r"/(\d+)(?:\?.*)?$", msg.text.strip())
                end_id = int(m.group(1)) if m else (int(msg.text.strip()) if msg.text.strip().isdigit() else None)
            if not end_id or end_id < 1:
                await msg.reply_text("⚠️ चैनल की आख़िरी पोस्ट का Link भेजें या Forward करें।", reply_markup=cancel_btn)
                return
            user_input_state.pop(user.id, None)
            s_msg = await msg.reply_text(f"🚀 Indexing शुरू (1 से {end_id})...")
            index_states[user.id] = {"running": True, "task": None}
            index_states[user.id]["task"] = asyncio.create_task(run_index_job(context.bot, tdb, user.id, msg.chat_id, gid, cid, s_msg.message_id, 1, end_id))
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
        tdb["posts"].update_one(
            {"_id": f"{chan_id}:{msg.forward_origin.message_id}"},
            {"$set": {"channel_id": chan_id, "msg_id": msg.forward_origin.message_id, "title": text, "link": get_post_link(msg.forward_origin.chat, msg.forward_origin.message_id)}},
            upsert=True,
        )
        st_imp = import_states.setdefault(user.id, {"count": 0, "task": None, "chat_id": msg.chat_id})
        st_imp["count"] += 1; st_imp["chat_id"] = msg.chat_id
        if st_imp["task"] and not st_imp["task"].done(): st_imp["task"].cancel()
        st_imp["task"] = asyncio.create_task(send_import_summary(context.bot, user.id))
        return

    text, markup = build_main_menu(user.id, user.first_name or "User")
    await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)


# ================= CHANNEL UPDATES + WAITLIST =================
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
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=link)]])
        for grp in connected_groups:
            mentions = await notify_waitlist_on_upload(context.bot, tdb, grp["_id"], post.chat.id, text, link)
            if grp.get("notice_on", True) or mentions:
                try:
                    g_delay = get_group_delay(grp)
                    notice_text = f"📢 <b>नया अपडेट (New Added)!</b>\n\n🎬 <b>{html.escape(preview)}</b>\n\n✅ <i>यह Movie/Series चैनल में Add हो चुकी है!</i>"
                    if mentions:
                        notice_text += f"\n\n🎉 <b>आपकी रिक्वेस्ट पूरी हुई:</b> {' '.join(mentions[:10])}"
                    if g_delay > 0:
                        notice_text += f"\n\n⏳ <i>यह नोटिस {format_seconds(g_delay)} में अपने आप डिलीट हो जाएगा।</i>"
                    sent = await context.bot.send_message(chat_id=grp["_id"], text=notice_text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    if g_delay > 0:
                        schedule_delete(context.bot, grp["_id"], [sent.message_id], g_delay)
                except Exception:
                    pass


# ================= NEW MEMBER CAPTCHA =================
async def handle_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.new_chat_members:
        return
    route = group_routes_col.find_one({"_id": msg.chat_id})
    if not route:
        return
    tdb = get_tenant_db(route["owner_id"])
    cfg = tdb["groups"].find_one({"_id": msg.chat_id}) if tdb is not None else None
    if not cfg or not cfg.get("captcha_on", False):
        return

    for member in msg.new_chat_members:
        if member.is_bot or member.id == OWNER_ID:
            continue
        try:
            await context.bot.restrict_chat_member(chat_id=msg.chat_id, user_id=member.id, permissions=MUTE_PERMS)
            btn = InlineKeyboardMarkup([[InlineKeyboardButton("✅ मैं इंसान हूँ (Verify)", callback_data=f"cap:{msg.chat_id}:{member.id}")]])
            sent = await msg.reply_text(
                f"👋 स्वागत है <b>{html.escape(member.first_name or 'Dost')}</b>!\nग्रुप में बात करने के लिए नीचे <b>Verify</b> बटन दबाएं:",
                reply_markup=btn, parse_mode=ParseMode.HTML,
            )
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 120)
        except Exception:
            pass


# ================= GROUP SEARCH, MODERATION & AI =================
async def unknown_group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    if not await is_chat_admin(context.bot, msg.chat.id, update.effective_user.id, msg.sender_chat):
        await reply_assistant_only(update, context)
    else:
        sent = await msg.reply_text("🎛️ सभी Settings बॉट के <b>Personal DM</b> (<code>/start</code>) में हैं!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], 15)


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

    uid = msg.from_user.id if msg.from_user else 0
    is_adm = await is_chat_admin(context.bot, msg.chat_id, uid, msg.sender_chat)

    # 1. Night Mode Lock
    if not is_adm and is_night_locked(cfg):
        try: await msg.delete()
        except Exception: pass
        sent = await context.bot.send_message(msg.chat_id, "🌙 अभी <b>Night Mode</b> (रात 12 से सुबह 6 बजे) चालू है—कृपया सुबह रिक्वेस्ट करें!", parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [sent.message_id], 12)
        return

    # 2. Anti-Spam / Links / Gaali / Forwarded Ads / Flood
    if not is_adm and cfg.get("anti_spam", True):
        reason = detect_violation(msg, context.bot.username or "")
        if reason:
            await punish_and_alert(context.bot, msg, cfg, reason)
            return

    delay = get_group_delay(cfg)
    auto_del_chat = delay if delay > 0 else 45
    smart_talk = bool(cfg.get("smart_talk", True))
    chan_id = cfg["channel_id"]
    uname = html.escape(msg.from_user.first_name if msg.from_user else "दोस्त")
    query = (msg.text or msg.caption or "").strip()

    # 3. Photo / Google Poster + AI 18+ NSFW Guard
    if msg.photo:
        photo_id = msg.photo[-1].file_id
        ai_res = await analyze_photo_with_ai(context.bot, photo_id) if (cfg.get("nsfw_guard", True) or smart_talk) else {"is_nsfw": False, "movie_name": ""}

        if not is_adm and cfg.get("nsfw_guard", True) and ai_res.get("is_nsfw"):
            await punish_and_alert(context.bot, msg, cfg, "18+ / गंदी Photo")
            return

        clean_words, core_words, non_lang_words = extract_clean_candidates(query)
        ai_title = ai_res.get("movie_name", "").strip()
        for q_try in (query, " ".join(core_words), " ".join(non_lang_words), ai_title):
            if q_try and len(q_try) >= 2:
                results = smart_search(tdb, chan_id, q_try)
                if results:
                    intro = f"🖼️ <i>मैंने आपके Poster से <b>'{html.escape(q_try)}'</b> पहचान लिया!</i>" if q_try == ai_title else ""
                    text, markup = build_found_response(q_try, results, cfg, intro=intro)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
                    return

        req_label = ai_title or query
        if msg.from_user:
            asyncio.create_task(notify_admins_dm(context.bot, cfg, req_label, msg.from_user, photo_file_id=photo_id))
            if req_label:
                add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, req_label)

        reply_txt = random.choice([
            f"📸 <b>{uname}</b>, आपका Poster मिल गया है!\n✅ इसे <b>Admins</b> को भेज दिया गया है—अपलोड होते ही ग्रुप में नोटिस आ जाएगा।",
            f"🖼️ बढ़िया <b>{uname}</b>! पोस्टर Admins तक पहुँच गया है। थोड़ा इंतज़ार करें, मूवी आते ही आपको Tag कर दिया जाएगा!",
        ])
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel Join रखें", url=cfg["channel_link"])]]) if cfg.get("channel_link") else None
        sent_msg = await msg.reply_text(reply_txt, reply_markup=markup, parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
        return

    if not query:
        return

    clean_words, core_words, non_lang_words = extract_clean_candidates(query)
    if not clean_words:
        return

    # 4. Conversational Greetings / Audio / Video / Download / Quality / Hurry (Before Force-Sub for Greetings/Thanks/Casual)
    if smart_talk:
        conv_reply, btn_type, custom_del = check_conversational_reply(query, uname, cfg)
        if conv_reply and custom_del > 0:  # Greetings, Thanks, Casual
            sent = await msg.reply_text(conv_reply, parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent.message_id], min(auto_del_chat, custom_del))
            return

    # 5. Force-Sub Check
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
                reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML,
            )
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
            return

    asked_quality = bool(set(clean_words) & QUALITY_KEYWORDS)

    # 6. Pass 1: Direct Search
    results = smart_search(tdb, chan_id, query)
    if results:
        text, markup = build_found_response(query, results, cfg, ask_quality=asked_quality)
        sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
        return

    # 7. Pass 2: Smart Filler Stripping + Help Intents
    if smart_talk:
        for candidate_words in (core_words, non_lang_words):
            cand = " ".join(candidate_words).strip()
            if cand and len(cand) >= 2 and cand != query.lower():
                results = smart_search(tdb, chan_id, cand)
                if results:
                    intro = f"💡 <i>अगली बार सिर्फ मूवी का नाम लिखें (जैसे: <code>{html.escape(cand)}</code>)!</i>"
                    text, markup = build_found_response(cand, results, cfg, intro=intro, ask_quality=asked_quality)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
                    return

        conv_reply, btn_type, _ = check_conversational_reply(query, uname, cfg)
        if conv_reply:
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("📢 Main Channel खोलें", url=cfg["channel_link"])]]) if (btn_type == "channel" and cfg.get("channel_link")) else None
            sent_msg = await msg.reply_text(conv_reply, reply_markup=markup, parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat)
            return

        # 8. Human-like Gemini AI Fallback (if key set)
        ai_res = await ai_human_assistant(query, msg.from_user.first_name if msg.from_user else "Dost", cfg)
        if ai_res:
            if ai_res["type"] == "nsfw_or_abuse" and not is_adm and cfg.get("anti_spam", True):
                await punish_and_alert(context.bot, msg, cfg, "AI: अश्लील / गंदी भाषा")
                return
            if ai_res["type"] == "movie_guess" and ai_res["movie_query"]:
                m_q = ai_res["movie_query"]
                results = smart_search(tdb, chan_id, m_q)
                if results:
                    text, markup = build_found_response(m_q, results, cfg, intro=f"🤖 <i>{html.escape(ai_res['reply'])}</i>", ask_quality=asked_quality)
                    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
                    return
                log_trending_request(tdb, chan_id, m_q)
                if msg.from_user:
                    add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, m_q)
                    asyncio.create_task(notify_admins_dm(context.bot, cfg, m_q, msg.from_user))
                text, markup = await build_not_found_response(tdb, msg.chat_id, uid, msg.message_id, m_q, cfg, ask_quality=asked_quality)
                sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
                if delay > 0 and cfg.get("del_notfound", True):
                    schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)
                return
            if ai_res["reply"]:
                sent_msg = await msg.reply_text(f"🤖 {html.escape(ai_res['reply'])}", parse_mode=ParseMode.HTML)
                schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat)
                return

        if len(non_lang_words) == 0:
            junk_replies = [
                f"🤖 अरे <b>{uname}</b>! आपने <i>'{html.escape(query)}'</i> लिखा है—पर <b>Movie का नाम</b> तो बताया ही नहीं! कृपया सिर्फ नाम + Year लिखें (जैसे: <code>Pushpa 2 2024</code>)।",
                f"😊 <b>{uname}</b>, कृपया <i>'ये मूवी दो / हिंदी में दो'</i> की जगह सिर्फ <b>Movie या Series का नाम</b> लिखें या <b>Google Poster</b> भेजें!",
            ]
            sent_msg = await msg.reply_text(random.choice(junk_replies), parse_mode=ParseMode.HTML)
            schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], auto_del_chat)
            return

    # 9. Genuine Movie Not Found -> Trending + Waitlist + Google + Admin DM
    clean_req = " ".join(core_words) if (smart_talk and core_words) else query
    if len(clean_req) < 2:
        return

    log_trending_request(tdb, chan_id, clean_req)
    if msg.from_user:
        add_to_waitlist(tdb, msg.chat_id, chan_id, uid, msg.from_user.first_name, clean_req)
        asyncio.create_task(notify_admins_dm(context.bot, cfg, clean_req, msg.from_user))

    text, markup = await build_not_found_response(tdb, msg.chat_id, uid, msg.message_id, clean_req, cfg, ask_quality=asked_quality)
    sent_msg = await msg.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    if delay > 0 and cfg.get("del_notfound", True):
        schedule_delete(context.bot, msg.chat_id, [msg.message_id, sent_msg.message_id], delay)


# ================= ALL BUTTON CALLBACKS =================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cb = update.callback_query
    if not cb:
        return
    user, data, answered = cb.from_user, cb.data or "", False

    async def answer_once(txt=None, alert=False):
        nonlocal answered
        if not answered:
            answered = True
            try: await cb.answer(txt, show_alert=alert)
            except Exception: pass

    try:
        # 1. Moderation Unmute / Ban Buttons (in Admin DM)
        if data.startswith("mod:"):
            _, act, cid_s, uid_s = data.split(":")
            cid, tid = int(cid_s), int(uid_s)
            if not await is_chat_admin(context.bot, cid, user.id):
                await answer_once("❌ आप इस ग्रुप के Admin नहीं हैं।", True)
                return
            if act == "unmute":
                await context.bot.restrict_chat_member(chat_id=cid, user_id=tid, permissions=UNMUTE_PERMS)
                await answer_once("🔓 User Unmute कर दिया गया!")
                await safe_edit(cb.message, cb.message.text_html + "\n\n✅ <b>Action: Unmuted by Admin</b>")
            elif act == "ban":
                await context.bot.ban_chat_member(chat_id=cid, user_id=tid)
                await answer_once("🚫 User Permanently Ban हो गया!")
                await safe_edit(cb.message, cb.message.text_html + "\n\n🚫 <b>Action: Banned by Admin</b>")
            return

        # 2. Captcha Verification Button
        if data.startswith("cap:"):
            _, gid_s, uid_s = data.split(":")
            gid, tid = int(gid_s), int(uid_s)
            if user.id != tid:
                await answer_once("⚠️ यह Verify बटन आपके लिए नहीं है!", True)
                return
            await context.bot.restrict_chat_member(chat_id=gid, user_id=tid, permissions=UNMUTE_PERMS)
            await answer_once("✅ Verify हो गया! अब आप मूवी मांग सकते हैं।", True)
            await safe_edit(cb.message, f"✅ <b>{html.escape(user.first_name or 'User')}</b> Verified! अब आप कोई भी मूवी मांग सकते हैं।")
            schedule_delete(context.bot, gid, [cb.message.message_id], 10)
            return

        # 3. Group Force-Sub & Google Spelling Suggestion Callbacks
        if data.startswith("fsub:") or data.startswith("sug:"):
            parts = data.split(":")
            action, group_id, target_uid, user_msg_id = parts[0], int(parts[1]), int(parts[2]), int(parts[3])
            if user.id != target_uid:
                await answer_once("⚠️ यह बटन आपके लिए नहीं है!", True)
                return
            route = group_routes_col.find_one({"_id": group_id})
            tdb = get_tenant_db(route["owner_id"]) if route is not None else None
            cfg = tdb["groups"].find_one({"_id": group_id}) if tdb is not None else None
            if not cfg:
                await answer_once("⚠️ ग्रुप डेटा नहीं मिला।", True)
                return
            delay = get_group_delay(cfg)

            if action == "fsub":
                if not await is_user_joined(context.bot, cfg["channel_id"], user.id):
                    await answer_once("❌ आपने अभी तक चैनल Join नहीं किया है!", True)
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
                    schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], delay)
                else:
                    log_trending_request(tdb, cfg["channel_id"], doc["query"])
                    add_to_waitlist(tdb, group_id, cfg["channel_id"], target_uid, user.first_name, doc["query"])
                    text, markup = await build_not_found_response(tdb, group_id, target_uid, user_msg_id, doc["query"], cfg)
                    await safe_edit(cb.message, text, markup)
                    asyncio.create_task(notify_admins_dm(context.bot, cfg, doc["query"], user))
                    if delay > 0 and cfg.get("del_notfound", True):
                        schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], delay)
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
                    schedule_delete(context.bot, group_id, [user_msg_id, cb.message.message_id], delay)
                else:
                    await answer_once(f"😔 '{sug_query}' भी अभी चैनल में उपलब्ध नहीं है।", True)
            return

        # 4. DM Access Checks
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
            await answer_once("🔐 पहले Owner से Permission लें!", True)
            return

        # 5. Main Menu & Guide
        if data in ("dm:home", "dm:cancel"):
            user_input_state.pop(user.id, None)
            await answer_once()
            text, markup = build_main_menu(user.id, user.first_name or "User")
            await safe_edit(cb.message, text, markup)
            return

        if data == "dm:guide":
            await answer_once()
            guide = (
                "📖 <b>A-to-Z Bot Guide:</b>\n\n"
                "1️⃣ <b>Database:</b> 'Set My Database' से MongoDB Atlas लिंक डालें।\n"
                "2️⃣ <b>Admin:</b> चैनल व ग्रुप दोनों में बॉट को Admin बनाएं (ग्रुप में Delete व Ban Users परमिशन दें)।\n"
                "3️⃣ <b>Connect:</b> चैनल से 1 पोस्ट ग्रुप में Forward करके Reply में <code>/connect</code> लिखें।\n"
                "4️⃣ <b>कंट्रोल:</b> बाकी सब कुछ यहीं Buttons से कंट्रोल करें!"
            )
            await safe_edit(cb.message, guide, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]))
            return

        if data == "dm:connecthelp":
            await answer_once()
            await safe_edit(
                cb.message,
                "➕ <b>Group Connect करने के 2 कदम:</b>\n1. बॉट को Group व Channel में Admin बनाएं।\n2. Channel से 1 पोस्ट Group में Forward कर Reply में <code>/connect</code> लिखें।",
                InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")]]),
            )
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

        # 6. Owner Panel
        if data.startswith("own:"):
            if user.id != OWNER_ID:
                await answer_once("❌ सिर्फ Owner के लिए!", True)
                return
            if data == "own:menu":
                await answer_once()
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:togauth":
                cur = get_global_cfg()["auth_mode"]
                bot_cfg_col.update_one({"_id": "global"}, {"$set": {"auth_mode": not cur}}, upsert=True)
                await answer_once(f"Permission Lock {'OFF' if cur else 'ON'}!")
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:allow":
                await answer_once()
                user_input_state[user.id] = {"action": "own_allow"}
                await safe_edit(cb.message, "✅ User की <b>ID</b> भेजें (या उनका मैसेज Forward करें):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:disallow":
                await answer_once()
                user_input_state[user.id] = {"action": "own_disallow"}
                await safe_edit(cb.message, "❌ User की <b>ID</b> भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:list":
                await answer_once()
                users = list(auth_users_col.find())
                txt = "👥 <b>Allowed Users:</b>\n\n" + ("\n".join([f"• <code>{u['_id']}</code>" for u in users]) if users else "कोई नहीं।")
                await safe_edit(cb.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Owner Panel", callback_data="own:menu")]]))
            elif data == "own:setupd":
                await answer_once()
                user_input_state[user.id] = {"action": "own_setupd"}
                await safe_edit(cb.message, "📢 भेजें: <code>-100ChannelID https://t.me/Link</code>", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:clrupd":
                bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"update_channel_id": "", "update_channel_link": ""}})
                await answer_once("🗑️ Update Channel हटाया गया!")
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:setai":
                await answer_once()
                user_input_state[user.id] = {"action": "own_setai"}
                await safe_edit(cb.message, "🤖 अपनी <b>Google Gemini API Key</b> यहाँ भेजें (aistudio.google.com से Free मिलती है):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            elif data == "own:clrai":
                bot_cfg_col.update_one({"_id": "global"}, {"$unset": {"gemini_key": ""}})
                await answer_once("🗑️ AI Key हटा दी गई!")
                text, markup = build_owner_panel()
                await safe_edit(cb.message, text, markup)
            elif data == "own:bcast":
                await answer_once()
                user_input_state[user.id] = {"action": "own_bcast"}
                await safe_edit(cb.message, "📣 वह <b>Message / Photo / Post</b> भेजें जिसे सभी Users और Groups में Broadcast करना है:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="own:menu")]]))
            return

        if data == "gidx:stop":
            if index_states.get(user.id, {}).get("running"):
                index_states[user.id]["running"] = False
                await answer_once("🛑 रोकी जा रही है...")
            else:
                await answer_once("कोई Indexing नहीं चल रही।")
            return

        # 7. Group Control Callbacks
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
            fmap = {
                "fsub": ("force_sub", False), "nf": ("del_notfound", True),
                "not": ("notice_on", True), "talk": ("smart_talk", True),
                "spam": ("anti_spam", True), "nsfw": ("nsfw_guard", True),
                "cap": ("captcha_on", False), "night": ("night_mode", False),
            }
            field, dflt = fmap[parts[1]]
            new_v = not bool(cfg.get(field, dflt))
            tdb["groups"].update_one({"_id": gid}, {"$set": {field: new_v}})
            cfg[field] = new_v
            await answer_once(f"✅ {'ON' if new_v else 'OFF'}!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:time:"):
            await answer_once()
            btns = [
                [InlineKeyboardButton("30 सेकंड", callback_data=f"gtime:30:{gid}"), InlineKeyboardButton("1 मिनट", callback_data=f"gtime:60:{gid}")],
                [InlineKeyboardButton("5 मिनट", callback_data=f"gtime:300:{gid}"), InlineKeyboardButton("10 मिनट", callback_data=f"gtime:600:{gid}")],
                [InlineKeyboardButton("1 घंटा", callback_data=f"gtime:3600:{gid}"), InlineKeyboardButton("बंद (OFF)", callback_data=f"gtime:0:{gid}")],
                [InlineKeyboardButton("✏️ Custom Time", callback_data=f"gtime:cust:{gid}"), InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
            ]
            await safe_edit(cb.message, f"⏱️ <b>Auto-Delete:</b> {format_seconds(get_group_delay(cfg))}", InlineKeyboardMarkup(btns))

        elif data.startswith("gtime:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_time", "gid": gid}
            await safe_edit(cb.message, "✏️ समय भेजें (`30`, `5m`, `1h`, `0`):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gtime:"):
            sec = int(parts[1])
            tdb["groups"].update_one({"_id": gid}, {"$set": {"delete_time": sec}})
            cfg["delete_time"] = sec
            await answer_once(f"⏱️ {format_seconds(sec)} सेट!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:link:"):
            await answer_once()
            btns = [[InlineKeyboardButton("⚡ Auto Link", callback_data=f"glink:auto:{gid}"), InlineKeyboardButton("✏️ Custom Link", callback_data=f"glink:cust:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]
            await safe_edit(cb.message, f"🔗 <b>Join Link:</b> {html.escape(str(cfg.get('channel_link') or 'सेट नहीं'))}", InlineKeyboardMarkup(btns))

        elif data.startswith("glink:auto:"):
            try:
                ch = await context.bot.get_chat(cfg["channel_id"])
                link = f"https://t.me/{ch.username}" if ch.username else await context.bot.export_chat_invite_link(cfg["channel_id"])
                tdb["groups"].update_one({"_id": gid}, {"$set": {"channel_link": link, "force_sub": True}})
                cfg["channel_link"], cfg["force_sub"] = link, True
                await answer_once("✅ Auto Link सेट!")
                text, markup = build_group_panel(tdb, cfg)
                await safe_edit(cb.message, text, markup)
            except Exception as e:
                await answer_once(f"❌ Error: {str(e)[:80]}", True)

        elif data.startswith("glink:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_link", "gid": gid}
            await safe_edit(cb.message, "✏️ चैनल का Invite Link या @Username भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gset:ad:"):
            await answer_once()
            btns = [[InlineKeyboardButton("✏️ नया Ad लिखें", callback_data=f"gad:cust:{gid}"), InlineKeyboardButton("🗑️ Ad हटाएं", callback_data=f"gad:off:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]
            await safe_edit(cb.message, f"📣 <b>Ad/Promo:</b> {html.escape(str(cfg.get('ad_text') or 'कोई नहीं'))}", InlineKeyboardMarkup(btns))

        elif data.startswith("gad:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_ad", "gid": gid}
            await safe_edit(cb.message, "✏️ अपना Ad/Promo मैसेज भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gad:off:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"ad_text": ""}})
            cfg["ad_text"] = ""
            await answer_once("🗑️ Ad हटाया गया!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gset:paid:"):
            await answer_once()
            cur_p = str(cfg.get("paid_msg") or "").strip()
            btns = [[InlineKeyboardButton("✏️ Custom Paid Msg", callback_data=f"gpaid:cust:{gid}"), InlineKeyboardButton("🔄 Default Msg", callback_data=f"gpaid:def:{gid}")], [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")]]
            await safe_edit(cb.message, f"💎 <b>Paid Msg:</b>\n\n{html.escape(cur_p) if cur_p else DEFAULT_PAID_MSG}", InlineKeyboardMarkup(btns))

        elif data.startswith("gpaid:cust:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_paid", "gid": gid}
            await safe_edit(cb.message, "💎 अपना Paid Membership मैसेज भेजें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gpaid:def:"):
            tdb["groups"].update_one({"_id": gid}, {"$set": {"paid_msg": ""}})
            cfg["paid_msg"] = ""
            await answer_once("🔄 Default सेट!")
            text, markup = build_group_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gtrend:list:"):
            await answer_once()
            text, markup = build_trending_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gtrend:clr:"):
            tdb["trending"].delete_many({"channel_id": cfg["channel_id"]})
            await answer_once("🗑️ Trending Reset हो गया!")
            text, markup = build_trending_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gvip:list:"):
            await answer_once()
            text, markup = build_vip_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gvip:add:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_addvip", "gid": gid}
            await safe_edit(cb.message, "👑 भेजें: <code>UserID Days Name</code>\nउदाहरण: <code>987654321 30 Rahul</code>", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gvip:list:{gid}")]]))

        elif data.startswith("gvip:del:"):
            uid_del = int(parts[2])
            tdb["vips"].delete_one({"_id": f"{gid}:{uid_del}"})
            await answer_once("🗑️ VIP हटाया गया!")
            text, markup = build_vip_panel(tdb, cfg)
            await safe_edit(cb.message, text, markup)

        elif data.startswith("gadm:list:"):
            await answer_once()
            txt, markup = build_admins_panel(cfg)
            await safe_edit(cb.message, txt, markup)

        elif data.startswith("gadm:add:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_addadmin", "gid": gid}
            await safe_edit(cb.message, "👮 भेजें <code>UserID Name</code> (या उनका मैसेज Forward करें):", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"gadm:list:{gid}")]]))

        elif data.startswith("gadm:del:"):
            uid_del = int(parts[2])
            admins = [a for a in (cfg.get("admins") or []) if a["user_id"] != uid_del]
            tdb["groups"].update_one({"_id": gid}, {"$set": {"admins": admins}})
            cfg["admins"] = admins
            await answer_once("🗑️ Admin हटाया गया!")
            txt, markup = build_admins_panel(cfg)
            await safe_edit(cb.message, txt, markup)

        elif data.startswith("gidx:ask:"):
            await answer_once()
            user_input_state[user.id] = {"action": "g_index", "gid": gid}
            await safe_edit(cb.message, "📥 अपने चैनल की आख़िरी पोस्ट का Link भेजें या Forward करें:", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gdis:ask:"):
            await answer_once()
            await safe_edit(cb.message, "⚠️ क्या इस ग्रुप को <b>Disconnect</b> करें?", InlineKeyboardMarkup([[InlineKeyboardButton("✅ हाँ", callback_data=f"gdis:yes:{gid}"), InlineKeyboardButton("❌ नहीं", callback_data=f"grp:{gid}")]]))

        elif data.startswith("gdis:yes:"):
            cid = cfg["channel_id"]
            tdb["groups"].delete_one({"_id": gid})
            group_routes_col.delete_one({"_id": gid})
            if tdb["groups"].count_documents({"channel_id": cid}) == 0:
                channel_routes_col.delete_one({"_id": cid})
            await answer_once("🔌 Disconnected!")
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
    err = context.error
    if isinstance(err, (Conflict, NetworkError)):
        logger.warning("Transient error: %s", err)
        return
    logger.error("Unhandled error:", exc_info=err)
    try:
        await context.bot.send_message(OWNER_ID, f"⚠️ <b>Error:</b> <code>{html.escape(str(err)[:300])}</code>", parse_mode=ParseMode.HTML)
    except Exception:
        pass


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

    print("🚀 A-to-Z Ultimate Pro Bot chalu ho gaya hai!")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
