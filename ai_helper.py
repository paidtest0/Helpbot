import base64
import html
import json
import random
import re
from urllib.parse import quote_plus
import httpx
from config import DEFAULT_PAID_MSG, get_global_cfg, logger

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


# ================= GOOGLE SUGGESTIONS =================
async def get_google_suggestions(query: str) -> list[str]:
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&q={quote_plus(query)}"
    try:
        async with httpx.AsyncClient(timeout=3.5) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            data = resp.json()
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
                return [str(s).strip() for s in data[1] if str(s).strip().lower() != query.lower()][:3]
    except Exception:
        pass
    return []


# ================= GEMINI AI ENGINE (OPTIONAL FREE TIER) =================
async def _call_gemini(contents: list, system_instruction: str = "", max_tokens: int = 250) -> dict | None:
    g_cfg = get_global_cfg()
    api_key = g_cfg.get("gemini_key", "").strip()
    if not api_key:
        return None

    primary_model = g_cfg.get("gemini_model", "gemini-2.5-flash")
    models_to_try = [primary_model]
    for fallback in ("gemini-2.5-flash-lite", "gemini-2.0-flash"):
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    payload = {
        "contents": contents,
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": max_tokens},
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    async with httpx.AsyncClient(timeout=10.0) as client:
        for model in models_to_try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 404:
                    continue
                if resp.status_code != 200:
                    logger.warning("Gemini API %s: %s", resp.status_code, resp.text[:150])
                    return None
                data = resp.json()

                block = data.get("promptFeedback", {}).get("blockReason")
                if block in ("SEXUALLY_EXPLICIT", "SAFETY", "PROHIBITED_CONTENT"):
                    return {"blocked_safety": True, "text": ""}

                cands = data.get("candidates", [])
                if not cands:
                    return None
                if cands[0].get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT"):
                    return {"blocked_safety": True, "text": ""}

                parts = cands[0].get("content", {}).get("parts", [])
                raw_text = "".join(p.get("text", "") for p in parts).strip()
                return {"blocked_safety": False, "text": raw_text}
            except Exception as e:
                logger.warning("Gemini error: %s", e)
                return None
    return None


def _parse_json_safe(raw: str) -> dict | None:
    if not raw:
        return None
    cleaned = re.sub(r"^```json\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if m:
        cleaned = m.group(0)
    try:
        return json.loads(cleaned)
    except Exception:
        return None


async def analyze_photo_with_ai(bot, photo_file_id: str) -> dict:
    """
    Photo ko check karta hai:
    1) Kya yeh 18+ / Gandi / Adult photo hai? (is_nsfw)
    2) Kya yeh Movie Poster / Screenshot hai aur uska Movie Name kya hai?
    """
    g_cfg = get_global_cfg()
    if not g_cfg.get("gemini_key"):
        return {"is_nsfw": False, "movie_name": ""}

    try:
        tg_file = await bot.get_file(photo_file_id)
        raw_bytes = bytes(await tg_file.download_as_bytearray())
        b64_img = base64.b64encode(raw_bytes).decode("utf-8")
    except Exception:
        return {"is_nsfw": False, "movie_name": ""}

    prompt = (
        "Analyze this image carefully and reply ONLY in JSON format:\n"
        '{"is_nsfw": true/false, "movie_name": "exact movie or series title if this is a movie poster or Google movie screenshot, else empty string"}\n'
        "Rules: Set is_nsfw=true ONLY for nudity, pornography, explicit adult/sexual content, or extreme gore. Normal movie posters are NOT nsfw."
    )
    contents = [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": b64_img}}, {"text": prompt}]}]
    res = await _call_gemini(contents, max_tokens=150)

    if not res:
        return {"is_nsfw": False, "movie_name": ""}
    if res.get("blocked_safety"):
        return {"is_nsfw": True, "movie_name": ""}

    parsed = _parse_json_safe(res.get("text", ""))
    if not parsed:
        return {"is_nsfw": False, "movie_name": ""}
    return {
        "is_nsfw": bool(parsed.get("is_nsfw", False)),
        "movie_name": str(parsed.get("movie_name") or "").strip(),
    }


async def ai_human_assistant(query: str, user_name: str, cfg: dict) -> dict | None:
    """
    Insaan jaisa AI Assistant:
    - Agar user movie ki kahani bataye to Movie ka naam guess kare
    - Agar gandi baat/abuse kare to flag kare
    - Varna dost ki tarah Hinglish mein sahi madad kare
    """
    g_cfg = get_global_cfg()
    if not g_cfg.get("gemini_key"):
        return None

    paid_info = str(cfg.get("paid_msg") or "").strip() or "HD/720p/1080p/4K Paid Membership mein available hai (Admin se request karein)."
    sys_prompt = (
        "You are a friendly, helpful Indian Telegram Movie Group Assistant Bot. "
        "Reply in natural Hinglish/Hindi (warm, polite, short 2-3 lines max). "
        f"Paid membership info: {paid_info}. "
        "Always output ONLY valid JSON: "
        '{"type": "movie_guess" | "nsfw_or_abuse" | "chat", "movie_query": "clean movie/series title if user described or asked for a specific movie, else empty", "reply": "your helpful Hindi/Hinglish reply"}'
    )
    prompt = f"User '{user_name}' wrote in the movie group: {query}"
    res = await _call_gemini([{"parts": [{"text": prompt}]}], system_instruction=sys_prompt, max_tokens=220)

    if not res:
        return None
    if res.get("blocked_safety"):
        return {"type": "nsfw_or_abuse", "movie_query": "", "reply": ""}

    parsed = _parse_json_safe(res.get("text", ""))
    if not parsed or "reply" not in parsed:
        return None
    return {
        "type": str(parsed.get("type", "chat")),
        "movie_query": str(parsed.get("movie_query") or "").strip(),
        "reply": str(parsed.get("reply") or "").strip(),
    }


# ================= BUILT-IN HINGLISH SMART HELPERS =================
def get_paid_text(group_cfg: dict) -> str:
    custom = str(group_cfg.get("paid_msg") or "").strip()
    return html.escape(custom) if custom else DEFAULT_PAID_MSG


def extract_clean_candidates(query: str):
    clean_words = re.sub(r"[^\w\s]|_", " ", query.lower()).strip().split()
    core_words = [w for w in clean_words if w not in REQUEST_FILLERS]
    non_lang_words = [w for w in core_words if w not in EXTRA_LANG_QUALITY]
    return clean_words, core_words, non_lang_words


def check_conversational_reply(query: str, uname: str, cfg: dict) -> tuple[str | None, str | None, int]:
    """
    Greetings, Thanks, Audio, Video, Download, Hurry, Quality, Suggest, Junk check karta hai.
    Returns: (reply_text, button_type, delete_seconds_override)
    """
    clean_words, core_words, non_lang_words = extract_clean_candidates(query)
    if not clean_words:
        return None, None, 0

    word_set = set(clean_words)
    asked_quality = bool(word_set & QUALITY_KEYWORDS)

    # 1. Thanks
    if len(clean_words) <= 4 and (word_set & THANKS_WORDS) and all(w in (THANKS_WORDS | REQUEST_FILLERS | GREETING_WORDS | CASUAL_WORDS) for w in clean_words):
        replies = [
            f"😊 आपका बहुत-बहुत स्वागत है <b>{uname}</b>! कोई और Movie/Series चाहिए तो बस नाम लिख दें।",
            f"🙌 मोस्ट वेलकम <b>{uname}</b>! एन्जॉय कीजिए और अगली मूवी के लिए बस नाम भेज दीजिए।",
            f"❤️ खुशी हुई सुनकर <b>{uname}</b>! कभी भी कोई मूवी चाहिए हो तो मुझे बताएं।",
        ]
        return random.choice(replies), None, 20

    # 2. Greetings
    if len(clean_words) <= 4 and all(w in (GREETING_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & GREETING_WORDS):
        replies = [
            f"👋 नमस्ते <b>{uname}</b>! बताइए आज कौन-सी Movie या Series देखनी है?",
            f"😊 हेलो <b>{uname}</b>! मैं एकदम बढ़िया हूँ—आपको जो Movie चाहिए उसका नाम + Year लिख दीजिए!",
            f"🎬 स्वागत है <b>{uname}</b>! अपनी पसंदीदा Movie या Web Series का नाम लिखें, मैं तुरंत लिंक लाता हूँ।",
        ]
        return random.choice(replies), None, 25

    # 3. Casual Chat (ok, hmm, haa)
    if len(clean_words) <= 3 and all(w in (CASUAL_WORDS | REQUEST_FILLERS) for w in clean_words) and (word_set & CASUAL_WORDS):
        replies = [
            f"👍 जी <b>{uname}</b>! कोई Movie या Series चाहिए तो बस उसका नाम लिखें।",
            f"😊 बिल्कुल <b>{uname}</b>! किसी मूवी का इंतज़ार हो या नाम ढूँढना हो तो मुझे बताएं।",
            f"🎬 ठीक है दोस्त <b>{uname}</b>! जब भी कोई मूवी देखनी हो, नाम यहाँ लिख दीजिएगा।",
        ]
        return random.choice(replies), None, 20

    # 4. Audio / Voice / Language Fix
    if word_set & AUDIO_KEYWORDS:
        replies = [
            (
                f"🎧 <b>{uname}</b>, अगर वीडियो में <b>आवाज़ (Audio/Voice) नहीं आ रही</b> या भाषा बदलनी है:\n\n"
                f"1️⃣ Telegram प्लेयर की जगह वीडियो को <b>MX Player</b> या <b>VLC Player</b> में चलाएं।\n"
                f"2️⃣ ऊपर बने <b>Audio (🎵)</b> बटन पर टैप करके <b>Hindi</b> चुनें।\n"
                f"3️⃣ MKV फाइलों के लिए <b>VLC Media Player</b> बेस्ट है—100% आवाज़ आएगी!"
            ),
            (
                f"🔊 <b>{uname}</b>, आवाज़/भाषा की दिक्कत के लिए फ़ाइल को पूरा डाउनलोड करके <b>VLC Player</b> या <b>MX Player</b> में खोलें और Audio Track से <b>Hindi</b> चुनें।"
            ),
        ]
        return random.choice(replies), None, 0

    # 5. Video Not Playing
    if (word_set & VIDEO_KEYWORDS) and (word_set & {"nahi", "nhi", "problem", "issue", "error", "kaise", "play", "vlc", "mx", "ruk", "black", "corrupt"}):
        txt = (
            f"▶️ <b>{uname}</b>, अगर <b>वीडियो चल नहीं रही है</b> या अटक रही है:\n\n"
            f"1️⃣ वीडियो को पहले पूरा डाउनलोड होने दें (आधी डाउनलोड फ़ाइल नहीं चलती)।\n"
            f"2️⃣ <b>Play Store</b> से <b>VLC Player</b> या <b>MX Player</b> में चलाएं—बिल्कुल स्मूथ चलेगी!"
        )
        return txt, None, 0

    # 6. Download / Link Issue
    if (word_set & DOWNLOAD_KEYWORDS) and len(non_lang_words) <= 2:
        replies = [
            (
                f"📥 <b>{uname}</b>, मूवी डाउनलोड करने का आसान तरीका:\n\n"
                f"1️⃣ पहले हमारे <b>Main Channel</b> को Join करें।\n"
                f"2️⃣ ग्रुप में सिर्फ मूवी का नाम लिखें -> आए हुए बटन पर क्लिक करें।\n"
                f"3️⃣ सीधे चैनल की पोस्ट खुल जाएगी, वहां से डाउनलोड (⬇️) कर लें!"
            ),
            f"🔗 <b>{uname}</b>, अगर लिंक नहीं खुल रही तो पहले चेक करें कि आपने हमारा <b>Main Channel Join</b> किया है या नहीं!",
        ]
        return random.choice(replies), "channel", 0

    # 7. Quality-Only Demand (HD / 720p / 1080p / 4K) -> Paid Membership
    if asked_quality and len(non_lang_words) == 0:
        return f"👋 <b>{uname}</b>,\n\n{get_paid_text(cfg)}", None, 0

    # 8. Hurry / Waiting ("jaldi bhejo")
    if (word_set & HURRY_KEYWORDS) and len(non_lang_words) <= 1:
        replies = [
            f"⏳ थोड़ा सब्र रखें <b>{uname}</b>! आपकी रिक्वेस्ट Admins तक पहुँच चुकी है—अपलोड होते ही ग्रुप में अपने आप नोटिस आ जाएगा!",
            f"🚀 <b>{uname}</b>, Admins नई मूवी अपलोड करने में लगे हैं! थोड़ा इंतज़ार करें, लिंक आते ही आपको मिल जाएगा।",
            f"😊 बिल्कुल <b>{uname}</b>! बस थोड़ा-सा इंतज़ार कीजिए—Admin फ्री होते ही मूवी चैनल में Add कर देंगे।",
        ]
        return random.choice(replies), None, 0

    # 9. Movie Suggestion ("koi achhi movie batao")
    if (word_set & SUGGEST_KEYWORDS) and len(non_lang_words) <= 1:
        replies = [
            f"🎬 <b>{uname}</b>, हमारे चैनल पर रोज़ नई Movies और Series आती हैं! नीचे चैनल खोलकर अपनी पसंद की मूवी चुन लें, या नाम लिखकर पूछें।",
            f"🍿 दोस्त <b>{uname}</b>, चैनल में जाकर लेटेस्ट रिलीज़ देख सकते हैं! या किसी खास मूवी का नाम लिखें, मैं तुरंत दे दूँगा।",
        ]
        return random.choice(replies), "channel", 0

    return None, None, 0
