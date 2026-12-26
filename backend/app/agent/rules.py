from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.agent.llm import ParsedConversation

IST = ZoneInfo("Asia/Kolkata")

STOP_WORDS = (
    "stop", "unsubscribe", "opt out", "optout",
    "band karo", "band kar do", "bandh karo", "band kar",
    "mat bhejo", "msg band", "message band",
    "बंद करो", "बंद कर दो", "रोक दो", "रोको", "मैसेज बंद", "अनसब्सक्राइब",
    "நிறுத்து", "niruththu", "nirutthu",
)
YES_PATTERN = re.compile(
    r"^(yes|y|yeah|yep|haan|haan sahi hai|han|ha|ji|haan\s+ji|ok|okay|sure|हाँ|हां|ஆம்|aama|aamam)(\s+(please|plz|bhai|ji))?$"
)
NO_PATTERN = re.compile(
    r"^(no|n|nope|nah|nahi|nahin|na|mat|नहीं|ना|இல்லை|illa|illai)(\s+(thanks|thank\s+you|bhai|ji))?$"
)
ABUSE_WORDS = ("stupid", "idiot", "bastard", "முட்டாள்", "pagal" , "bekaar" , "dimaag")

def _matches_phrase(text: str, phrase: str) -> bool:
    p = phrase.lower()
    if p.isascii():
        return re.search(rf"\b{re.escape(p)}\b", text) is not None
    return p in text

def parse_rules(text: str, now: datetime | None = None) -> ParsedConversation:
    raw = (text or "").strip()
    lower = raw.lower()
    now = now or datetime.now(IST)
    today = now.astimezone(IST).date()

    if any(_matches_phrase(lower, word) for word in STOP_WORDS):
        return ParsedConversation(language=_detect_language(raw), intent="stop")
    if any(_matches_phrase(lower, word) for word in ABUSE_WORDS):
        return ParsedConversation(language=_detect_language(raw), intent="abuse")

    cleaned = re.sub(r"[.!?,]+", "", lower).strip()
    if YES_PATTERN.match(cleaned):
        return ParsedConversation(language=_detect_language(raw), intent="yes")
    if NO_PATTERN.match(cleaned):
        return ParsedConversation(language=_detect_language(raw), intent="no")

    pincode_match = re.search(r"(?<!\d)(\d{6})(?!\d)", raw)
    pincode = pincode_match.group(1) if pincode_match else None

    parsed_date: date | None = None
    slot: str | None = None
    if re.search(r"\b(today|aaj)\b|आज|இன்று", lower):
        parsed_date = today
    elif re.search(r"\b(parso|parson|day after tomorrow)\b|परसों|நாளை மறுநாள்", lower):
        parsed_date = today + timedelta(days=2)
    elif re.search(r"\b(tomorrow|kal)\b|कल|நாளை", lower):
        parsed_date = today + timedelta(days=1)
    else:
        for offset in range(1, 4):
            candidate = today + timedelta(days=offset)
            words = (
                candidate.strftime("%Y-%m-%d"),
                candidate.strftime("%d-%m-%Y"),
                candidate.strftime("%d/%m/%Y"),
                candidate.strftime("%d %b").lower(),
            )
            if any(word in lower for word in words):
                parsed_date = candidate
                break

    if re.search(r"\b(morning|subah|mrng)\b|सुबह|காலை", lower):
        slot = "morning"
    elif re.search(r"\b(afternoon|dopahar|dopaher|noon)\b|दोपहर|மதியம்", lower):
        slot = "afternoon"
    elif re.search(r"\b(evening|sham|shaam|eve)\b|शाम|संध्या|மாலை", lower):
        slot = "evening"

    if parsed_date and parsed_date.weekday() == 6:
        parsed_date = None
    line1: str | None = None
    city: str | None = None
    if pincode and "address" in lower:
        address_match = re.search(
            r"\baddress\b\s*(.+?)\s+([A-Za-z][A-Za-z .'-]*)\s+\d{6}",
            raw,
            re.IGNORECASE,
        )
        if address_match:
            line1 = address_match.group(1).strip()
            city = address_match.group(2).strip()
    intent = "unknown"
    if any(word in lower for word in ("not ordered", "didn't order", "never ordered", "did not order", "don't remember ordering", "ऑर्डर नहीं", "ஆர்டர் செய்யவில்லை")):
        intent = "not_ordered"
    elif any(word in lower for word in ("reschedule", "change date", "another date", "बदल", "மாற்ற")):
        intent = "reschedule"
    elif any(word in lower for word in ("address", "pata", "पता", "முகவரி")):
        intent = "address"
    elif any(word in lower for word in ("landmark", "लैंडमार्क", "landmark", "லேண்ட்மார்க்")):
        intent = "landmark"
    elif any(word in lower for word in ("prepaid", "प्रीपेड", "pripeid")):
        intent = "prepaid"
    elif any(word in lower for word in ("rto", "return", "वापस", "திருப்ப")):
        intent = "rto"
    elif any(word in lower for word in ("refuse", "no delivery", "don't deliver", "मना", "மற")):
        intent = "refusal"
    if intent == "unknown" and (parsed_date or slot):
        intent = "reschedule"
    return ParsedConversation(
        language=_detect_language(raw),
        intent=intent,
        date=parsed_date,
        slot=slot,
        line1=line1,
        city=city,
        pincode=pincode,
    )


def _detect_language(text: str) -> str:
    if re.search(r"[அ-ஹ]", text):
        return "ta"
    if re.search(r"[ऀ-\u097f]", text):
        return "hi"
    lowered = text.lower()
    if any(mark in lowered for mark in ("ku ", "la ", "nenga", "panna", "illa")):
        return "ta_latn"
    if any(mark in lowered for mark in ("hai", "kar", "kya", "nahi", "kripya", "haan")):
        return "hinglish"
    return "en"
