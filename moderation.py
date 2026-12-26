import asyncio
import html
import re
import time
from datetime import datetime, timedelta, timezone
from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from config import (
    flood_tracker,
    logger,
    schedule_delete,
    spam_msg_tracker,
)

# ================= BAD WORDS & SPAM PATTERNS =================
BAD_WORDS = {
    "madarchod", "bhenchod", "behenchod", "bhosdike", "bhosdi", "chutiya", "chutiye",
    "gandu", "randi", "harami", "kamina", "kamine", "chut", "lund", "lauda", "lawda",
    "mc", "bc", "mkc", "bkl", "fuck", "fucker", "fucking", "bitch", "asshole",
    "dick", "pussy", "porn", "pornhub", "xxx", "xnxx", "xvideos", "brazzers", "nude", "nudes"
}

BAD_WORD_REGEX = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in BAD_WORDS) + r")\b",
    flags=re.IGNORECASE,
)

URL_REGEX = re.compile(
    r"(https?://\S+|t\.me/\S+|telegram\.me/\S+|telegram\.dog/\S+|wa\.me/\S+|bit\.ly/\S+|www\.\S+)",
    flags=re.IGNORECASE,
)

MUTE_PERMS = ChatPermissions(can_send_messages=False)
UNMUTE_PERMS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    add_web_page_previews=True,
)


# ================= NIGHT MODE CHECK =================
def is_night_locked(cfg: dict) -> bool:
    """Raat 12:00 AM se subah 6:00 AM IST tak group lock check"""
    if not cfg.get("night_mode", False):
        return False
    now_ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    return 0 <= now_ist.hour < 6


# ================= SPAM / LINK / ABUSE DETECTOR =================
def detect_violation(msg, bot_username: str = "") -> str | None:
    """
    Check karta hai:
    1) Forwarded external ad/spam
    2) External Links / URLs
    3) Gaali-Galoch / Bad words
    4) Flood / Repeat Spam
    """
    text = (msg.text or msg.caption or "").strip()

    # 1. Forwarded message spam (non-admin)
    if msg.forward_origin is not None:
        return "Forwarded Spam / Promotion"

    # 2. URL / Telegram Channel Link check
    if text and URL_REGEX.search(text):
        return "External Link / Spam URL"

    for ent_list in (msg.entities or [], msg.caption_entities or []):
        for ent in ent_list:
            if ent.type in ("url", "text_link"):
                return "Hidden Link / Spam URL"
            if ent.type == "mention" and text:
                m_txt = text[ent.offset: ent.offset + ent.length].lower()
                if bot_username and m_txt == f"@{bot_username.lower()}":
                    continue
                if any(k in m_txt for k in ("channel", "movie", "bot", "official", "backup", "join")):
                    return f"Channel Promotion ({m_txt})"

    # 3. Bad Words / Gaali check
    if text and BAD_WORD_REGEX.search(text):
        return "गाली / अश्लील भाषा (Abuse)"

    # 4. Flood Control (5+ msgs in 6 seconds OR 3 identical msgs in 20s)
    uid = msg.from_user.id if msg.from_user else 0
    if uid and uid != 1087968824:
        now = time.time()
        key = (msg.chat_id, uid)
        ts_list = [t for t in flood_tracker.get(key, []) if now - t < 6.0]
        ts_list.append(now)
        flood_tracker[key] = ts_list
        if len(ts_list) >= 5:
            flood_tracker[key] = []
            return "Flood Spam (लगातार तेज़ मैसेज)"

        if text:
            prev = spam_msg_tracker.get(key)
            if prev and prev["text"] == text.lower() and (now - prev["ts"] < 20.0):
                prev["count"] += 1
                prev["ts"] = now
                if prev["count"] >= 3:
                    spam_msg_tracker.pop(key, None)
                    return "Repeat Spam (एक ही मैसेज बार-बार)"
            else:
                spam_msg_tracker[key] = {"text": text.lower(), "count": 1, "ts": now}

    return None


# ================= PUNISH (DELETE + 10 MIN MUTE + ADMIN DM) =================
async def punish_and_alert(bot, msg, cfg: dict, reason: str):
    chat_id = msg.chat_id
    user = msg.from_user
    uid = user.id if user else 0
    uname = html.escape((user.first_name or "User") if user else "User")
    content_preview = (msg.text or msg.caption or "[Photo / Media]")[:150]

    # 1. Turant message delete
    try:
        await msg.delete()
    except Exception:
        pass

    if not uid or uid == 1087968824:
        return

    # 2. 10 Minutes Mute
    muted_ok = False
    try:
        until = datetime.now(timezone.utc) + timedelta(minutes=10)
        await bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=uid,
            permissions=MUTE_PERMS,
            until_date=until,
        )
        muted_ok = True
    except Exception as e:
        logger.warning("Mute failed in %s: %s", chat_id, e)

    # 3. Group mein chhoti warning (15 sec mein auto-delete)
    mute_line = "🔇 आपको <b>10 मिनट के लिए Mute (Block)</b> कर दिया गया है!" if muted_ok else "⚠️ कृपया नियम न तोड़ें!"
    warn_txt = (
        f"🚫 <b>{uname}</b>, आपका मैसेज हटा दिया गया!\n"
        f"📌 कारण: <b>{html.escape(reason)}</b>\n"
        f"{mute_line}"
    )
    try:
        warn_msg = await bot.send_message(chat_id=chat_id, text=warn_txt, parse_mode=ParseMode.HTML)
        schedule_delete(bot, chat_id, [warn_msg.message_id], 15)
    except Exception:
        pass

    # 4. Admins ko Personal DM Alert (Unmute / Ban buttons ke sath)
    admins = cfg.get("admins") or []
    if not admins and cfg.get("owner_id"):
        admins = [{"user_id": cfg["owner_id"], "name": "Admin"}]

    dm_txt = (
        f"🚨 <b>Security Alert (Group Moderation)</b>\n\n"
        f"👥 <b>ग्रुप:</b> {html.escape(str(cfg.get('title') or 'Group'))}\n"
        f"👤 <b>यूज़र:</b> <a href='tg://user?id={uid}'>{uname}</a> (<code>{uid}</code>)\n"
        f"⚠️ <b>कारण:</b> {html.escape(reason)}\n"
        f"🛡️ <b>एक्शन:</b> {'Delete + 10 Min Mute' if muted_ok else 'Message Deleted'}\n"
        f"💬 <b>मैसेज:</b> <code>{html.escape(content_preview)}</code>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔓 Unmute करें", callback_data=f"mod:unmute:{chat_id}:{uid}"),
            InlineKeyboardButton("🚫 Permanent Ban", callback_data=f"mod:ban:{chat_id}:{uid}"),
        ]
    ])

    for adm in admins:
        try:
            await bot.send_message(chat_id=adm["user_id"], text=dm_txt, reply_markup=markup, parse_mode=ParseMode.HTML)
        except Exception:
            pass


# ================= TRENDING & AUTO-WAITLIST =================
def log_trending_request(tdb, channel_id: int, query: str):
    if tdb is None or not query:
        return
    norm = re.sub(r"[^\w\s]|_", " ", query.lower()).strip()
    if len(norm) < 3:
        return
    tdb["trending"].update_one(
        {"_id": f"{channel_id}:{norm}"},
        {
            "$set": {"channel_id": channel_id, "query": query.strip()[:60], "last_at": time.time()},
            "$inc": {"count": 1},
        },
        upsert=True,
    )


def get_top_trending(tdb, channel_id: int, limit: int = 10) -> list:
    if tdb is None:
        return []
    return list(tdb["trending"].find({"channel_id": channel_id}).sort("count", -1).limit(limit))


def add_to_waitlist(tdb, group_id: int, channel_id: int, user_id: int, first_name: str, query: str):
    if tdb is None or not user_id or user_id == 1087968824:
        return
    words = [w for w in re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split() if len(w) >= 2][:6]
    if not words:
        return
    tdb["waitlist"].update_one(
        {"_id": f"{group_id}:{user_id}:{'_'.join(words)}"},
        {
            "$set": {
                "group_id": group_id,
                "channel_id": channel_id,
                "user_id": user_id,
                "first_name": first_name or "User",
                "query": query.strip()[:60],
                "words": words,
                "created_at": time.time(),
            }
        },
        upsert=True,
    )


async def notify_waitlist_on_upload(bot, tdb, group_id: int, channel_id: int, post_title: str, post_link: str):
    if tdb is None:
        return []
    title_low = re.sub(r"[^\w\s]|_", " ", post_title.lower())
    waiting = list(tdb["waitlist"].find({"group_id": group_id, "channel_id": channel_id}))
    matched_mentions = []

    for item in waiting:
        words = item.get("words") or []
        if words and all(w in title_low for w in words):
            uid = item["user_id"]
            uname = html.escape(item.get("first_name") or "User")
            matched_mentions.append(f"<a href='tg://user?id={uid}'>{uname}</a>")

            # Personal DM mein bhi notify karne ki koshish karein
            try:
                await bot.send_message(
                    chat_id=uid,
                    text=(
                        f"🎉 <b>खुशखबरी {uname}!</b>\n\n"
                        f"आपने जो <b>'{html.escape(item['query'])}'</b> मांगी थी, वह अभी चैनल में <b>Upload</b> हो चुकी है! 👇"
                    ),
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 यहाँ से देखें / Download करें", url=post_link)]]),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

            tdb["waitlist"].delete_one({"_id": item["_id"]})

    return matched_mentions


# ================= VIP / PAID MEMBERSHIP TRACKER =================
def add_vip_member(tdb, group_id: int, user_id: int, name: str, days: int):
    if tdb is None:
        return
    expires_at = time.time() + (days * 86400)
    tdb["vips"].update_one(
        {"_id": f"{group_id}:{user_id}"},
        {
            "$set": {
                "group_id": group_id,
                "user_id": user_id,
                "name": name or "VIP User",
                "expires_at": expires_at,
                "notified_expired": False,
            }
        },
        upsert=True,
    )


def get_active_vips(tdb, group_id: int) -> list:
    if tdb is None:
        return []
    now = time.time()
    return list(tdb["vips"].find({"group_id": group_id, "expires_at": {"$gt": now}}).sort("expires_at", 1))
