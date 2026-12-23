from __future__ import annotations

import logging
import re
import threading
import traceback

_PATTERNS = (
    (
        "ADDRESS",
        re.compile(
            r"\b(?:home|shipping|delivery|street)?[_ ]?address\s*[:=]\s*([^;\n]+)",
            re.IGNORECASE,
        ),
    ),
    (
        "ADDRESS",
        re.compile(
            r"\b(?:pin(?:code)?|postal[_ ]?code)\s*[:=]\s*\d{4,10}\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ADDRESS",
        re.compile(
            r"\b\d{1,6}\s+(?:[\w.'#-]+\s+){0,5}"
            r"(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|"
            r"boulevard|blvd|court|ct|way|apartment|apt|flat)\b"
            r"[^\n;]*",
            re.IGNORECASE,
        ),
    ),
    (
        "NAME",
        re.compile(
            r"\b(?:customer[_ ]|recipient[_ ]|full[_ ]|first[_ ]|last[_ ])?"
            r"name\s*[:=]\s*[\w][\w'.-]*(?:\s+[\w][\w'.-]*){0,2}",
            re.IGNORECASE,
        ),
    ),
    (
        "NAME",
        re.compile(
            r"\b(?:hi|hello|dear)\s+[\w][\w'.-]*(?:\s+[\w][\w'.-]*){0,2}",
            re.IGNORECASE,
        ),
    ),
    (
        "EMAIL",
        re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
    ),
    (
        "PHONE",
        re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s().-]*)?(?:\d[\s().-]*){9,14}\d(?!\w)"),
    ),
)

_PLACEHOLDER = re.compile(r"\[(?:PHONE|NAME|EMAIL|ADDRESS)_\d+\]")


class PIIMasker:
    def __init__(self) -> None:
        self._forward: dict[str, dict[str, str]] = {}
        self._reverse: dict[str, str] = {}
        self._lock = threading.RLock()

    def _placeholder(self, category: str, value: str) -> str:
        values = self._forward.setdefault(category, {})
        if value not in values:
            token = f"[{category}_{len(values) + 1}]"
            values[value] = token
            self._reverse[token] = value
        return values[value]

    def mask(self, text: str) -> str:
        with self._lock:
            for category, pattern in _PATTERNS:
                text = pattern.sub(
                    lambda match, category=category: self._placeholder(
                        category, match.group(0)
                    ),
                    text,
                )
            return text

    def unmask(self, text: str) -> str:
        with self._lock:
            return _PLACEHOLDER.sub(
                lambda match: self._reverse.get(match.group(0), match.group(0)), text
            )


pii_masker = PIIMasker()


class PIIMaskingFilter(logging.Filter):
    def __init__(self, masker: PIIMasker = pii_masker) -> None:
        super().__init__()
        self.masker = masker

    def filter(self, record: logging.LogRecord) -> bool:
        message = self.masker.mask(record.getMessage())
        record.msg = message
        record.args = ()

        if record.exc_info:
            record.exc_text = self.masker.mask(
                "".join(traceback.format_exception(*record.exc_info))
            )
            record.exc_info = None

        for key, value in tuple(record.__dict__.items()):
            if isinstance(value, str):
                record.__dict__[key] = self.masker.mask(value)
        return True


def install_pii_log_filter(masker: PIIMasker = pii_masker) -> None:
    root = logging.getLogger()
    filters = [PIIMaskingFilter(masker)]
    for handler in root.handlers:
        if not any(
            isinstance(existing, PIIMaskingFilter) and existing.masker is masker
            for existing in handler.filters
        ):
            handler.addFilter(filters[0])
    if not any(
        isinstance(existing, PIIMaskingFilter) and existing.masker is masker
        for existing in root.filters
    ):
        root.addFilter(filters[0])
