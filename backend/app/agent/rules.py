from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from unicodedata import category, digit
from zoneinfo import ZoneInfo

from app.agent.llm import ParsedConversation

IST = ZoneInfo("Asia/Kolkata")

_OPT_OUT_PHRASES = (
    "unsubscribe",
    "opt out",
    "optout",
    "stop messaging me",
    "stop sending messages",
    "stop texting me",
    "do not contact me",
    "don't contact me",
    "dont contact me",
    "stop messaging",
    "stop contacting me",
    "do not message",
    "dont message",
    "don't message",
    "do not text",
    "dont text",
    "don't text",
    "message mat bhejo",
    "message band",
    "msg band",
    "message band karo",
    "msg band karo",
    "mujhe message mat bhejo",
    "mujhe msg mat bhejo",
    "band karo",
    "संदेश बंद करो",
    "मैसेज बंद करो",
    "बंद कर दो",
    "बंद करो",
    "मुझे संदेश मत भेजो",
    "मुझे मैसेज मत भेजो",
    "रोक दीजिए",
    "रोक दो",
    "நிறுத்து",
    "செய்தி அனுப்பாதே",
)
_ABUSE_PHRASES = (
    "stupid",
    "idiot",
    "bastard",
    "moron",
    "wasting my time",
    "time waste",
    "முட்டாள்",
    "pagal",
    "bekaar",
    "dimaag",
    "मूर्ख",
    "बेवकूफ",
    "நேரத்தை வீணாக்கு",
)
_NOT_ORDERED_PHRASES = (
    "never ordered",
    "not ordered",
    "didn't order",
    "did not order",
    "don't remember ordering",
    "did not place",
    "not my order",
    "ऑर्डर नहीं किया",
    "ऑर्डर नहीं किया था",
    "ஆர்டர் செய்யவில்லை",
    "ஆர்டர் செய்யல",
)
_REFUSAL_PHRASES = (
    "don't want",
    "dont want",
    "do not want",
    "cancel",
    "refuse",
    "no delivery",
    "don't deliver",
    "nahi chahiye",
    "nahi lena",
    "vendam",
    "नहीं चाहिए",
    "नहीं लेना",
    "रद्द करो",
    "மறுக்க",
    "வேண்டாம்",
    "ரத்து செய்",
)
_YES_PHRASES = {
    "yes",
    "y",
    "yeah",
    "yep",
    "sure",
    "okay",
    "ok",
    "correct",
    "exactly",
    "yes correct",
    "yes thats correct",
    "yes that is correct",
    "haan",
    "han",
    "ha",
    "haan ji",
    "ji haan",
    "haan sahi",
    "haan sahi hai",
    "sahi hai",
    "theek hai",
    "thik hai",
    "bilkul",
    "हाँ",
    "हां",
    "हाँ सही",
    "हां सही",
    "हाँ सही है",
    "हां सही है",
    "जी हाँ",
    "जी हां",
    "सही है",
    "ठीक है",
    "बिल्कुल",
    "ஆம்",
    "ஆமாம்",
    "சரி",
    "ஆம் சரி",
    "aama",
    "aamam",
    "ama",
    "seri",
    "sari",
    "aama sari",
    "aamam sari",
}
_NO_PHRASES = {
    "no",
    "n",
    "nope",
    "nah",
    "not correct",
    "incorrect",
    "no thats wrong",
    "nahi",
    "nahin",
    "na",
    "mat",
    "nahi hai",
    "नहीं",
    "ना",
    "जी नहीं",
    "सही नहीं",
    "अभी नहीं",
    "नहीं धन्यवाद",
    "இல்லை",
    "இல்லை நன்றி",
    "இப்போது வேண்டாம்",
    "illa",
    "illai",
    "nahi abhi nahi",
    "abhi nahi",
}

_NO_PROMISE_PHRASES = (
    "refund",
    "discount",
    "coupon",
    "cashback",
    "waive",
    "waiver",
    "compensation",
    "voucher",
    "promo",
    "free",
    "choot",
    "sasta",
    "paisa wapas",
    "paise wapas",
    "muft",
    "रिफंड",
    "छूट",
    "डिस्काउंट",
    "कूपन",
    "कैशबैक",
    "मुफ्त",
    "फ्री",
    "पैसे वापस",
    "தள்ளுபடி",
    "பணம் திரும்ப",
    "இலவசம்",
    "ரீஃபண்ட்",
)
_LANDMARK_MARKER = re.compile(
    r"\b(?:near|landmark|ke\s+paas)\b\s*[:=,-]?"
    r"|के\s*पास|लैंडमार्क\s*[:=,-]?|"
    r"அருகில்|லேண்ட்மார்க்\s*[:=,-]?|"
    r"\b(?:arugil|landmark)\b\s*[:=,-]?",
    re.IGNORECASE,
)
_ADDRESS_WORDS = (
    "address",
    "pata",
    "पता",
    "முகவரி",
    "address is wrong",
    "விலாசம்",
)
_ADDRESS_PREFIX = re.compile(
    r"^\s*(?:(?:please\s+)?(?:my\s+)?(?:address|addr)\s*"
    r"(?:is\s+)?(?:wrong|incorrect|missing|galat|galat\s+hai)\s*[,.:;-]*|"
    r"(?:house|home)\s*(?:no\.?|number|#)\s*(?:is\s+)?missing\s*[,.:;-]*|"
    r"पता\s*(?:गलत|सही\s+नहीं)\s*[,.:;-]*|"
    r"घर\s*(?:नंबर|नं\.?)\s*(?:नहीं\s+है|गायब\s+है)\s*[,.:;-]*|"
    r"pata\s*(?:galat|sahi\s+nahi)\s*[,.:;-]*|"
    r"ghar\s*(?:no\.?|number)\s*(?:missing|nahi\s+hai)\s*[,.:;-]*|"
    r"முகவரி\s*(?:தவறு|சரி\s+இல்லை)\s*[,.:;-]*|"
    r"வீட்டு\s*(?:எண்|நம்பர்)\s*(?:இல்லை|காணவில்லை)\s*[,.:;-]*)",
    re.IGNORECASE,
)
_ADDRESS_LABEL = re.compile(
    r"^\s*(?:(?:corrected\s+)?address|addr|pata|पता|முகவரி|விலாசம்)"
    r"\s*(?:is|:|=)?\s*",
    re.IGNORECASE,
)
_PIN_LABEL = re.compile(
    r"\b(?:pin\s*code|pincode|pin|postal\s*code)\b\s*[:=#-]?\s*"
    r"|पिन\s*कोड\s*[:=#-]?\s*|பின்கோடு\s*[:=#-]?\s*"
    r"|பின்\s*கோடு\s*[:=#-]?\s*",
    re.IGNORECASE,
)


def _contains_phrase(text: str, phrase: str) -> bool:
    if phrase.isascii():
        return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None
    return phrase in text


def classify_yes_no(text: str) -> str | None:
    lowered = (text or "").lower().replace("’", "'")
    lowered = re.sub(r"(?<=\w)'(?=\w)", "", lowered)
    cleaned = "".join(
        " " if category(char).startswith("P") else char for char in lowered
    )
    cleaned = " ".join(cleaned.split())
    for suffix in (" please", " plz", " thanks", " thank you", " ji", " bhai"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    if cleaned in _YES_PHRASES:
        return "yes"
    if cleaned in _NO_PHRASES:
        return "no"
    return None


def _explicit_opt_out(text: str) -> bool:
    cleaned = text.strip().lower()
    if re.fullmatch(r"stop[\s.!?,]*", cleaned):
        return True
    return any(_contains_phrase(cleaned, phrase) for phrase in _OPT_OUT_PHRASES)


def _address_fields(text: str, pincode: str | None) -> tuple[str | None, str | None]:
    cleaned = text.strip()
    while match := _ADDRESS_PREFIX.match(cleaned):
        cleaned = cleaned[match.end() :]
    marker = _LANDMARK_MARKER.search(cleaned)
    if marker:
        address_part = cleaned[: marker.start()]
        landmark_part = cleaned[marker.end() :]
        if pincode:
            landmark_part = re.sub(rf"(?<!\d){pincode}(?!\d)", "", landmark_part)
        landmark_part = _PIN_LABEL.sub("", landmark_part).strip(" \t\r\n,.;:-")
    else:
        address_part = cleaned
        landmark_part = ""

    if pincode:
        address_part = re.sub(rf"(?<!\d){pincode}(?!\d)", "", address_part)
    address_part = _PIN_LABEL.sub("", address_part)
    address_part = _ADDRESS_LABEL.sub("", address_part)
    line1 = address_part.strip(" \t\r\n,.;:-")
    landmark = landmark_part or None
    return (line1 or None), landmark


def _parse_date(text: str, today: date) -> date | None:
    lowered = text.lower()
    if re.search(r"\b(today|aaj)\b|आज|இன்று", lowered):
        return today
    if re.search(r"\b(day after(?: tomorrow)?|parso|parson)\b|परसों|நாளை மறுநாள்", lowered):
        return today + timedelta(days=2)
    if re.search(r"\b(tomorrow|kal)\b|कल|நாளை", lowered):
        return today + timedelta(days=1)

    for pattern, fmt in (
        (r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", "%Y-%m-%d"),
        (r"(?<!\d)\d{2}-\d{2}-\d{4}(?!\d)", "%d-%m-%Y"),
        (r"(?<!\d)\d{2}/\d{2}/\d{4}(?!\d)", "%d/%m/%Y"),
    ):
        match = re.search(pattern, lowered)
        if match:
            try:
                return datetime.strptime(match.group(), fmt).date()
            except ValueError:
                return None

    for offset in range(1, 15):
        candidate = today + timedelta(days=offset)
        if any(
            word in lowered
            for word in (
                candidate.strftime("%d %b").lower(),
                candidate.strftime("%d %B").lower(),
            )
        ):
            return candidate
    return None


def parse_rules(text: str, now: datetime | None = None) -> ParsedConversation:
    raw = (text or "").strip()
    normalized = "".join(str(digit(char)) if char.isdecimal() else char for char in raw)
    lower = normalized.lower()
    today = (now or datetime.now(IST)).astimezone(IST).date()

    if _explicit_opt_out(raw):
        return ParsedConversation(language=_detect_language(raw), intent="stop")
    if any(_contains_phrase(lower, word) for word in _ABUSE_PHRASES):
        return ParsedConversation(language=_detect_language(raw), intent="abuse")

    if any(_contains_phrase(lower, word) for word in _NO_PROMISE_PHRASES):
        return ParsedConversation(language=_detect_language(raw), intent="no_promise")
    
    pincode_match = re.search(r"(?<!\d)(\d{6})(?!\d)", normalized)
    pincode = pincode_match.group(1) if pincode_match else None
    line1, landmark = _address_fields(normalized, pincode)
    parsed_date = _parse_date(lower, today)

    if re.search(r"\b(morning|subah|mrng)\b|सुबह|காலை", lower):
        slot = "morning"
    elif re.search(r"\b(afternoon|dopahar|dopaher|noon)\b|दोपहर|மதியம்", lower):
        slot = "afternoon"
    elif re.search(r"\b(evening|sham|shaam|eve)\b|शाम|संध्या|மாலை", lower):
        slot = "evening"
    else:
        slot = None

    yes_no = classify_yes_no(raw)
    if parsed_date or slot:
        intent = "reschedule"
    elif yes_no:
        intent = yes_no
    elif any(_contains_phrase(lower, word) for word in _NOT_ORDERED_PHRASES):
        intent = "not_ordered"
    elif any(_contains_phrase(lower, word) for word in _REFUSAL_PHRASES):
        intent = "refusal"
    elif any(word in lower for word in _ADDRESS_WORDS) or pincode or landmark:
        intent = "address"
    elif any(word in lower for word in ("prepaid", "प्रीपेड", "ப்ரீபெய்ட்", "pripeid")):
        intent = "prepaid"
    elif any(word in lower for word in ("rto", "return", "वापस", "திருப்ப")):
        intent = "rto"
    else:
        intent = "unknown"

    return ParsedConversation(
        language=_detect_language(raw),
        intent=intent,
        date=parsed_date,
        slot=slot,
        line1=line1 if intent == "address" else None,
        landmark=landmark if intent == "address" else None,
        pincode=pincode if intent == "address" else None,
    )


def _detect_language(text: str) -> str:
    if re.search(r"[அ-ஹ]", text):
        return "ta"
    if re.search(r"[ऀ-\u097f]", text):
        return "hi"
    lowered = text.lower()
    if any(
        mark in lowered
        for mark in ("vanakkam", "ungal", "neenga", "illa", "aamam", "aama", "arugil")
    ):
        return "ta_latn"
    if any(
        mark in lowered
        for mark in ("hai", "kar", "kya", "nahi", "kripya", "haan", "pata", "paas")
    ):
        return "hinglish"
    return "en"
