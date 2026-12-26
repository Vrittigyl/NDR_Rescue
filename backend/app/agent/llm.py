from __future__ import annotations

import json
import os
import time
from datetime import date as DateType
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.privacy import PIIMasker, pii_masker

Language = Literal["en", "hinglish", "hi", "ta", "ta_latn"]
Intent = Literal[
    "yes",
    "no",
    "stop",
    "abuse",
    "unknown",
    "not_ordered",
    "refusal",
    "reschedule",
    "address",
    "landmark",
    "prepaid",
    "rto",
    "off_topic",
]


class ParsedConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language = "en"
    intent: Intent = "unknown"
    date: DateType | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    line1: str | None = None
    city: str | None = None
    pincode: str | None = Field(default=None, pattern=r"^\d{6}$")
    landmark: str | None = None
    prepaid: bool = False


def validate_llm_json(payload: str | dict) -> ParsedConversation:
    if isinstance(payload, str):
        cleaned = payload.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`").removeprefix("json").strip()
        data = json.loads(cleaned)
    else:
        data = payload
    if not isinstance(data, dict):
        raise TypeError("LLM response must be a JSON object")

    parsed = ParsedConversation()
    for field in ParsedConversation.model_fields:
        if field not in data:
            continue
        value = data[field]
        if value is None or (
            isinstance(value, str) and value.strip().lower() in {"", "null"}
        ):
            continue
        try:
            field_value = ParsedConversation.model_validate({field: value})
        except ValidationError:
            continue
        parsed = parsed.model_copy(update={field: getattr(field_value, field)})
    return parsed


class OpenRouterAdapter:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        masker: PIIMasker = pii_masker,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 8.0,
    ) -> None:
        self.api_key = (
            api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY")
        )
        self.model = model or os.getenv(
            "OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free"
        )
        self.masker = masker
        self._http = httpx.AsyncClient(
            base_url="https://openrouter.ai/api/v1",
            timeout=timeout,
            transport=transport,
            headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def parse(self, text: str) -> ParsedConversation | None:
        if not self.api_key:
            return None
        masked = self.masker.mask(text)
        system = (
            "Return one JSON object only for the customer delivery conversation. "
            "Use ONLY these keys: language, intent, date, slot, line1, city, pincode, "
            "landmark, prepaid. "
            "Allowed language: en, hinglish, hi, ta, ta_latn. "
            "Allowed intent: yes, no, stop, abuse, unknown, not_ordered, refusal, "
            "reschedule, address, landmark, prepaid, rto, off_topic. "
            "If the customer explains why they missed delivery (e.g., phone switched off, "
            "busy, not at home, travelling), classify intent as reschedule. "
            "Use off_topic ONLY for messages completely unrelated to the delivery. "
            "date must be YYYY-MM-DD or null. "
            "slot must be morning, afternoon, evening, or null. "
            "prepaid must be true or false."
        )
        try:
            t0 = time.perf_counter()
            response = await self._http.post(
                "/chat/completions",
                json={
                    "models": [
                        self.model,
                        "nvidia/nemotron-3.5-lightning:free",
                        "google/gemma-4-31b-it:free",
                    ],
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": masked},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                    "max_tokens": 120,
                },
            )
            elapsed = time.perf_counter() - t0
            print(f"[LLM:TIME] {elapsed:.2f}s status={response.status_code}")
            if response.is_error:
                print(f"[LLM:HTTP_ERR] status={response.status_code}")
                return None
            content = response.json()["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                print("[LLM:BAD_CONTENT] response content was not a string")
                return None
            return validate_llm_json(content)
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            json.JSONDecodeError,
            ValidationError,
            TypeError,
        ) as exc:
            print(f"[LLM:ERR] {type(exc).__name__}")
            return None


LLMAdapter = OpenRouterAdapter
OpenRouterLLM = OpenRouterAdapter
