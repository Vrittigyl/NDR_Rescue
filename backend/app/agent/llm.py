from __future__ import annotations

import json
import os
from datetime import date as DateType
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.privacy import PIIMasker, pii_masker

Language = Literal["en", "hinglish", "hi", "ta", "ta_latn"]
Intent = Literal[
    "yes", "no", "stop", "abuse", "unknown", "not_ordered", "refusal",
    "reschedule", "address", "landmark", "prepaid", "rto", "off_topic",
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
    return ParsedConversation.model_validate(data)


class OpenRouterAdapter:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        masker: PIIMasker = pii_masker,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY")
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
            "Use this schema: language, intent, date, slot, line1, city, pincode, "
            "landmark, prepaid. date must be YYYY-MM-DD or null. "
            "slot must be morning, afternoon, evening, or null. "
            "Allowed intents: yes,no,stop,abuse,unknown,not_ordered,refusal,"
            "reschedule,address,landmark,prepaid,rto,off_topic."
        )
        try:
            response = await self._http.post(
                "/chat/completions",
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": masked},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                return None
            return validate_llm_json(content)
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError):
            return None


LLMAdapter = OpenRouterAdapter
OpenRouterLLM = OpenRouterAdapter
