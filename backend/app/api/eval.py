from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.agent.engine import ConversationEngine
from app.agent.llm import LLMAdapter
from app.agent.state import ConversationState
from app.db import get_db
from app.models import Conversation, Message
from app.tms.client import TMSClient

router = APIRouter(prefix="/api/eval")


def _reminder_due_at() -> datetime:
    try:
        delay = int(os.getenv("REMINDER_DELAY_MINUTES", "30"))
    except ValueError:
        delay = 30
    return datetime.now(UTC) + timedelta(minutes=max(1, delay))


class CreateConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    awb: str
    tms_api_key: str


class MessageText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str


class CreateConversationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: int
    messages: list[MessageText]


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str


class SendMessageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[MessageText]


_clients: dict[int, TMSClient] = {}


def _tms_base_url() -> str:
    return (
        os.getenv("TMS_BASE_URL") or "http://localhost:8001"
    )


def _pending_for_db(pending: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in pending.items()
    }


def _pending_for_engine(pending: dict[str, Any]) -> dict[str, Any]:
    restored = dict(pending)
    if isinstance(restored.get("date"), str):
        try:
            restored["date"] = date.fromisoformat(restored["date"])
        except ValueError:
            pass
    return restored


def _restore_engine(
    conversation: Conversation,
    tms: TMSClient,
    db: Session,
) -> ConversationEngine:
    engine = ConversationEngine(
        awb=conversation.awb,
        language=conversation.language,
        llm=LLMAdapter(),
        tms=tms,
        db=db,
    )
    engine.context.state = ConversationState(conversation.state)
    engine.context.pending_action = conversation.pending_action
    engine.context.pending = _pending_for_engine(conversation.pending or {})
    engine.context.ambiguous_count = conversation.ambiguous_count
    return engine


def _persist_context(conversation: Conversation, engine: ConversationEngine) -> None:
    conversation.state = engine.context.state.value
    conversation.language = engine.context.language
    conversation.pending_action = engine.context.pending_action
    conversation.pending = _pending_for_db(engine.context.pending)
    conversation.ambiguous_count = engine.context.ambiguous_count


def _failure_reason_from(reason_code: str) -> str:
    reason = reason_code.upper()
    if reason == "ADDRESS_ISSUE" or "ADDRESS" in reason:
        return "wrong_address"
    if reason == "CUSTOMER_REFUSED":
        return "refused" 
    if reason == "COD_NOT_READY":
        return "cod_not_ready"
    return "unreachable"

async def close_eval_clients() -> None:
    for client in _clients.values():
        await client.__aexit__()
    _clients.clear()


@router.post("/conversations", response_model=CreateConversationResponse)
async def create_conversation(
    body: CreateConversationRequest,
    db: Session = Depends(get_db),  # noqa: B008
) -> CreateConversationResponse:
    api_key = body.tms_api_key.strip() or os.getenv("TMS_API_KEY", "")
    tms = TMSClient(_tms_base_url(), api_key)

    failure_reason = "unreachable"
    language = "en"
    try:
        ndr_body = await tms.get_ndr(body.awb)
        ndr_match = next(
            (item for item in ndr_body.get("data", []) if item.get("awb") == body.awb),
            None,
        )
        if ndr_match:
            failure_reason = _failure_reason_from(str(ndr_match.get("reason_code", "")))
            preferred = (ndr_match.get("customer") or {}).get("preferred_language")
            if preferred in {"en", "hinglish", "hi", "ta", "ta_latn"}:
                language = preferred
        else:
            shipment = await tms.get_shipment(body.awb)
            failed_event = next(
                (
                    e for e in reversed(shipment.get("timeline") or [])
                    if str(e.get("event", "")).upper() == "DELIVERY_FAILED"
                ),
                None,
            )
            failure_reason = _failure_reason_from(str((failed_event or {}).get("detail", "")))
    except Exception:  # noqa: BLE001, S110 - opening remains customer-safe
        pass

    conversation = Conversation(
        awb=body.awb,
        state=ConversationState.OPENED.value,
        language=language,
        pending={},
        ambiguous_count=0,
        reminder_due_at=_reminder_due_at(),
        reminder_sent=False,
    )
    db.add(conversation)
    db.flush()

    engine = ConversationEngine(
        awb=body.awb,
        failure_reason=failure_reason,
        language=language,
        llm=LLMAdapter(),
        tms=tms,
        db=db,
    )
    reply = engine.opening()
    _persist_context(conversation, engine)

    db.add(
        Message(
            conversation_id=conversation.id,
            role="assistant",
            content=reply.message,
        )
    )
    db.commit()

    _clients[conversation.id] = tms
    return CreateConversationResponse(
        conversation_id=conversation.id,
        messages=[MessageText(text=reply.message)],
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=SendMessageResponse,
)
async def send_message(
    conversation_id: int,
    body: SendMessageRequest,
    db: Session = Depends(get_db),  # noqa: B008
) -> SendMessageResponse:
    conversation = db.get(Conversation, conversation_id)
    tms = _clients.get(conversation_id)
    if conversation is None or tms is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    db.add(
        Message(
            conversation_id=conversation.id,
            role="customer",
            content=body.text,
        )
    )
    db.commit()
    engine = _restore_engine(conversation, tms, db)
    reply = await engine.process(body.text)
    _persist_context(conversation, engine)

    db.add(
        Message(
            conversation_id=conversation.id,
            role="assistant",
            content=reply.message,
        )
    )
    db.commit()

    return SendMessageResponse(messages=[MessageText(text=reply.message)])
