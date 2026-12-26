import html
from datetime import datetime, timedelta, timezone
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from config import (
    DEFAULT_PAID_MSG,
    OWNER_ID,
    auth_users_col,
    dm_users_col,
    format_seconds,
    get_global_cfg,
    get_group_delay,
    group_routes_col,
    main_db,
    user_dbs_col,
)
from moderation import get_active_vips, get_top_trending


def build_main_menu(user_id: int, user_name: str):
    has_db = (user_id == OWNER_ID) or (user_dbs_col.find_one({"_id": user_id}) is not None)
    my_groups = list(group_routes_col.find({} if user_id == OWNER_ID else {"owner_id": user_id}))

    role = "👑 Bot Owner" if user_id == OWNER_ID else "✅ Approved User"
    db_txt = "✅ Connected" if has_db else "❌ सेट नहीं है"

    text = (
        f"👋 नमस्ते <b>{html.escape(user_name)}</b>!\n\n"
        f"🎛️ <b>A-to-Z Pro Bot Control Panel</b>\n"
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
    total_posts = tdb["posts"].count_documents({"channel_id": cid}) if tdb is not None else 0

    fsub_on = bool(cfg.get("force_sub", False)) and bool(cfg.get("channel_link"))
    del_nf = bool(cfg.get("del_notfound", True))
    notice_on = bool(cfg.get("notice_on", True))
    smart_talk = bool(cfg.get("smart_talk", True))
    anti_spam = bool(cfg.get("anti_spam", True))
    nsfw_guard = bool(cfg.get("nsfw_guard", True))
    captcha_on = bool(cfg.get("captcha_on", False))
    night_mode = bool(cfg.get("night_mode", False))

    dtime = format_seconds(get_group_delay(cfg))
    ad_txt = str(cfg.get("ad_text") or "").strip()
    paid_txt = str(cfg.get("paid_msg") or "").strip()
    adm_cnt = len(cfg.get("admins") or [])
    vip_cnt = len(get_active_vips(tdb, gid)) if tdb is not None else 0

    text = (
        f"⚙️ <b>Group Settings: {html.escape(str(cfg.get('title') or 'Group'))}</b>\n\n"
        f"🆔 Group ID: <code>{gid}</code> | 📢 Channel: <code>{cid}</code>\n"
        f"🎬 कुल Movies/Series: <b>{total_posts}</b> | ⏱️ Auto-Delete: <b>{dtime}</b>\n"
        f"🔒 Force-Join: <b>{'ON ✅' if fsub_on else 'OFF ❌'}</b> | 🔗 Link: {html.escape(str(cfg.get('channel_link') or 'सेट नहीं'))}\n"
        f"🗑️ Not-Found Del: <b>{'ON ✅' if del_nf else 'OFF ❌'}</b> | 📢 Notice: <b>{'ON ✅' if notice_on else 'OFF ❌'}</b>\n"
        f"🤖 Smart Talk: <b>{'ON ✅' if smart_talk else 'OFF ❌'}</b> | 🛡️ Anti-Spam: <b>{'ON ✅' if anti_spam else 'OFF ❌'}</b>\n"
        f"🔞 AI Photo Guard: <b>{'ON ✅' if nsfw_guard else 'OFF ❌'}</b> | 🧩 Captcha: <b>{'ON ✅' if captcha_on else 'OFF ❌'}</b>\n"
        f"🌙 Night Mode (12-6 AM): <b>{'ON ✅' if night_mode else 'OFF ❌'}</b>\n"
        f"💎 Paid Msg: {'Custom ✅' if paid_txt else 'Default ✅'} | 👑 VIPs: <b>{vip_cnt}</b>\n"
        f"📣 Ad/Promo: {html.escape(ad_txt[:35]) if ad_txt else 'कोई नहीं'} | 👮 Admins: <b>{adm_cnt}</b>"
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
            InlineKeyboardButton(f"🛡️ Anti-Spam: {'ON' if anti_spam else 'OFF'}", callback_data=f"gtog:spam:{gid}"),
            InlineKeyboardButton(f"🔞 AI Photo Guard: {'ON' if nsfw_guard else 'OFF'}", callback_data=f"gtog:nsfw:{gid}"),
        ],
        [
            InlineKeyboardButton(f"🧩 Captcha: {'ON' if captcha_on else 'OFF'}", callback_data=f"gtog:cap:{gid}"),
            InlineKeyboardButton(f"🌙 Night Mode: {'ON' if night_mode else 'OFF'}", callback_data=f"gtog:night:{gid}"),
        ],
        [
            InlineKeyboardButton("💎 Paid Membership", callback_data=f"gset:paid:{gid}"),
            InlineKeyboardButton(f"👑 VIP Expiry ({vip_cnt})", callback_data=f"gvip:list:{gid}"),
        ],
        [
            InlineKeyboardButton("📈 Trending Movies", callback_data=f"gtrend:list:{gid}"),
            InlineKeyboardButton("📣 Set Ad / Promo", callback_data=f"gset:ad:{gid}"),
        ],
        [
            InlineKeyboardButton(f"👮 Admins ({adm_cnt})", callback_data=f"gadm:list:{gid}"),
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
    has_ai = bool(g_cfg.get("gemini_key"))

    text = (
        f"👑 <b>Owner Control Panel</b>\n\n"
        f"🔐 <b>Permission Lock (AuthMode):</b> {'ON ✅' if auth_on else 'OFF ❌'}\n"
        f"🤖 <b>Human AI (Gemini Key):</b> {'Connected ✅' if has_ai else 'Not Set ❌ (Built-in Mode ON)'}\n"
        f"📢 <b>Update Channel (DM Lock):</b> <code>{uchan or 'सेट नहीं'}</code>\n"
        f"🔗 <b>Update Link:</b> {html.escape(str(ulink))}\n\n"
        f"📊 <b>Global Stats:</b>\n"
        f"• कुल Groups: <b>{group_routes_col.count_documents({})}</b>\n"
        f"• DM Users: <b>{dm_users_col.count_documents({})}</b>\n"
        f"• Approved Users: <b>{auth_users_col.count_documents({})}</b>\n"
        f"• Custom DB Users: <b>{user_dbs_col.count_documents({})}</b>\n"
        f"• Main DB Posts: <b>{main_db['posts'].count_documents({})}</b>"
    )

    buttons = [
        [InlineKeyboardButton(f"🔐 Permission Lock: {'ON ✅' if auth_on else 'OFF ❌'}", callback_data="own:togauth")],
        [
            InlineKeyboardButton("✅ Allow User", callback_data="own:allow"),
            InlineKeyboardButton("❌ Remove User", callback_data="own:disallow"),
        ],
        [InlineKeyboardButton("👥 Allowed Users List", callback_data="own:list")],
        [
            InlineKeyboardButton("🤖 Set Gemini AI Key", callback_data="own:setai"),
            InlineKeyboardButton("🗑️ Clear AI Key", callback_data="own:clrai"),
        ],
        [
            InlineKeyboardButton("📢 Set Update Channel", callback_data="own:setupd"),
            InlineKeyboardButton("🗑️ Clear Update", callback_data="own:clrupd"),
        ],
        [InlineKeyboardButton("📣 Broadcast (All Users & Groups)", callback_data="own:bcast")],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data="dm:home")],
    ]
    return text, InlineKeyboardMarkup(buttons)


def build_admins_panel(cfg: dict):
    gid = cfg["_id"]
    admins = cfg.get("admins") or []
    txt = "👮 <b>DM Alert Admins:</b>\n<i>(Movie न मिलने, Poster भेजने और Spam होने पर इन्हें Personal DM जाएगा। हर Admin को एक बार बॉट में /start दबाना ज़रूरी है।)</i>\n\n"
    btns = [[InlineKeyboardButton("➕ नया Admin जोड़ें", callback_data=f"gadm:add:{gid}")]]
    if admins:
        for a in admins:
            aname = str(a.get("name") or "Admin")
            txt += f"• {html.escape(aname)} — <code>{a['user_id']}</code>\n"
            btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {aname[:20]}", callback_data=f"gadm:del:{a['user_id']}:{gid}")])
    else:
        txt += "कोई Admin नहीं जुड़ा।"
    btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
    return txt, InlineKeyboardMarkup(btns)


def build_trending_panel(tdb, cfg: dict):
    gid = cfg["_id"]
    cid = cfg["channel_id"]
    top = get_top_trending(tdb, cid, 10)
    txt = "📈 <b>Top 10 Trending / Most Requested Movies:</b>\n\n"
    if not top:
        txt += "अभी तक कोई रिकॉर्ड नहीं है।"
    else:
        for idx, item in enumerate(top, start=1):
            txt += f"{idx}. <b>{html.escape(item.get('query', ''))}</b> — 🔥 <b>{item.get('count', 1)}</b> बार\n"
    btns = [
        [InlineKeyboardButton("🗑️ Trending Reset करें", callback_data=f"gtrend:clr:{gid}")],
        [InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")],
    ]
    return txt, InlineKeyboardMarkup(btns)


def build_vip_panel(tdb, cfg: dict):
    gid = cfg["_id"]
    vips = get_active_vips(tdb, gid)
    txt = "👑 <b>Active VIP / Paid Members:</b>\n<i>(तारीख खत्म होने पर बॉट खुद आपको और VIP यूज़र को रिमाइंडर भेजेगा।)</i>\n\n"
    btns = [[InlineKeyboardButton("➕ नया VIP जोड़ें", callback_data=f"gvip:add:{gid}")]]
    if not vips:
        txt += "अभी कोई Active VIP नहीं है।"
    else:
        for v in vips:
            vname = str(v.get("name") or "VIP")
            exp_dt = datetime.fromtimestamp(v["expires_at"], tz=timezone.utc) + timedelta(hours=5, minutes=30)
            txt += f"• <b>{html.escape(vname)}</b> (<code>{v['user_id']}</code>) — Exp: <b>{exp_dt.strftime('%d-%b-%Y')}</b>\n"
            btns.append([InlineKeyboardButton(f"🗑️ हटाएं: {vname[:20]}", callback_data=f"gvip:del:{v['user_id']}:{gid}")])
    btns.append([InlineKeyboardButton("⬅️ Back", callback_data=f"grp:{gid}")])
    return txt, InlineKeyboardMarkup(btns)
