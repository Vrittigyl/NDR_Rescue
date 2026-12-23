from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.agent.llm import ParsedConversation

IST = ZoneInfo("Asia/Kolkata")

STOP_WORDS = (
    "stop", "unsubscribe", "opt out", "optout",
    "रोक", "बंद", "अनसब्सक्राइब",
    "நிறுத்து", "niruththu", "nirutthu",
)
YES_WORDS = ("yes", "y", "haan", "han", "हाँ", "हां", "ஆம்", "aama", "aamam")
NO_WORDS = ("no", "n", "nah", "nahi", "नहीं", "ना", "இல்லை", "illa", "illai")
ABUSE_WORDS = ("stupid", "idiot", "bastard", "madarchod", "behenchod", "முட்டாள்")

SLOTS = {"morning", "afternoon", "evening"}


def parse_rules(text: str, now: datetime | None = None) -> ParsedConversation:
    raw = (text or "").strip()
    lower = raw.lower()
    now = now or datetime.now(IST)
    today = now.astimezone(IST).date()

    if any(word in lower for word in (word.lower() for word in STOP_WORDS)):
        return ParsedConversation(language=_detect_language(raw), intent="stop")
    if any(word in lower for word in (word.lower() for word in ABUSE_WORDS)):
        return ParsedConversation(language=_detect_language(raw), intent="abuse")

    yes = any(re.search(rf"\b{re.escape(word)}\b", lower) for word in YES_WORDS)
    no = any(re.search(rf"\b{re.escape(word)}\b", lower) for word in NO_WORDS)
    if yes:
        return ParsedConversation(language=_detect_language(raw), intent="yes")
    if no:
        return ParsedConversation(language=_detect_language(raw), intent="no")

    pincode_match = re.search(r"(?<!\d)(\d{6})(?!\d)", raw)
    pincode = pincode_match.group(1) if pincode_match else None

    parsed_date: date | None = None
    slot: str | None = None
    if re.search(r"\btoday\b|आज|இன்று", lower):
        parsed_date = today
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
        if "tomorrow" in lower or "kal" in lower or "कल" in lower or "நாளை" in lower:
            parsed_date = today + timedelta(days=1)

    for candidate in SLOTS:
        if re.search(rf"\b{candidate}\b", lower):
            slot = candidate
            break
    if "morning" not in lower and ("सुबह" in lower or "காலை" in lower):
        slot = "morning"
    if "afternoon" not in lower and ("दोपहर" in lower or "மதியம்" in lower):
        slot = "afternoon"
    if "evening" not in lower and ("शाम" in lower or "संध्या" in lower or "மாலை" in lower):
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
    if any(word in lower for word in ("not ordered", "didn't order", "did not order", "ऑर्डर नहीं", "ஆர்டர் செய்யவில்லை")):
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
    if any(mark in lowered for mark in ("hai", "kar", "kya", "nahi", "kripya")):
        return "hinglish"
    return "en"
