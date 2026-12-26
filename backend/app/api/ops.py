from __future__ import annotations

import hmac
import os
import secrets
from datetime import UTC, datetime
from statistics import median
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.engine import ConversationEngine
from app.agent.llm import LLMAdapter
from app.agent.state import ConversationState
from app.chat_tokens import hash_chat_token
from app.db import get_db
from app.models import (
    Conversation,
    ConversationMeta,
    Message,
    NdrEvent,
    TimelineEvent,
)

RESOLVED_STATES = {
    ConversationState.WRITTEN.value,
    ConversationState.CLOSED.value,
    ConversationState.OPTED_OUT.value,
    ConversationState.REFUSED.value,
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _meta(db: Session, conversation: Conversation) -> ConversationMeta:
    meta = db.get(ConversationMeta, conversation.id)
    if meta is None:
        event = db.scalar(
            select(NdrEvent)
            .where(NdrEvent.awb == conversation.awb)
            .order_by(NdrEvent.created_at.desc())
        ) if conversation.awb else None
        reason, brand = _get_reason_brand(event.payload if event else None)
        meta = ConversationMeta(
            conversation_id=conversation.id,
            failure_reason=reason,
            brand=brand,
        )
        db.add(meta)
        db.flush()
    return meta


def _get_reason_brand(payload: dict[str, Any] | None) -> tuple[str, str]:
    payload = payload or {}
    reason = str(
        payload.get("failure_reason")
        or payload.get("reason")
        or payload.get("reason_code")
        or payload.get("ndr_reason")
        or "unreachable"
    ).strip().lower().replace("-", "_").replace(" ", "_")
    if any(part in reason for part in ("address", "pincode", "location")):
        reason = "wrong_address"
    elif any(part in reason for part in ("refus", "reject")):
        reason = "refused"
    elif any(part in reason for part in ("not_order", "fake_order")):
        reason = "not_ordered"
    elif any(part in reason for part in ("unreach", "no_answer", "not_available")):
        reason = "unreachable"
    brand = str(payload.get("brand") or payload.get("brand_name") or "Dellivery")
    return reason, brand


def _restore_engine(conversation: Conversation, db: Session) -> ConversationEngine:
    engine = ConversationEngine(
        awb=conversation.awb,
        language=conversation.language,
        llm=LLMAdapter(),
        tms=_DemoTMS() if _meta(db, conversation).is_demo else None,
        db=db,
    )
    engine.context.state = ConversationState(conversation.state)
    engine.context.pending_action = conversation.pending_action
    engine.context.pending = dict(conversation.pending or {})
    if isinstance(engine.context.pending.get("date"), str):
        from datetime import date

        try:
            engine.context.pending["date"] = date.fromisoformat(
                engine.context.pending["date"]
            )
        except ValueError:
            pass
    engine.context.ambiguous_count = conversation.ambiguous_count
    return engine


def _persist_engine(conversation: Conversation, engine: ConversationEngine) -> None:
    conversation.state = engine.context.state.value
    conversation.language = engine.context.language
    conversation.pending_action = engine.context.pending_action
    conversation.pending = {
        key: value.isoformat() if hasattr(value, "isoformat") else value
        for key, value in engine.context.pending.items()
    }
    conversation.ambiguous_count = engine.context.ambiguous_count


class _DemoTMS:
    """Local mock TMS for no-setup demos; engine still records idempotency and timeline."""

    async def check_pincode(self, _pincode: str) -> dict[str, bool]:
        return {"serviceable": True}

    async def reattempt(self, *_: Any, **__: Any) -> None:
        return None

    async def update_address(self, *_: Any, **__: Any) -> None:
        return None

    async def set_prepaid(self, *_: Any, **__: Any) -> None:
        return None

    async def confirm_rto(self, *_: Any, **__: Any) -> None:
        return None

    async def opt_out(self, *_: Any, **__: Any) -> None:
        return None


async def require_ops_auth(
    authorization: str | None = Header(default=None),
    x_ops_password: str | None = Header(default=None),
) -> None:
    configured = os.getenv("OPS_PASSWORD", "")
    if not configured:
        raise HTTPException(status_code=503, detail="Ops authentication is not configured")
    supplied = x_ops_password or ""
    if authorization and authorization.startswith("Bearer "):
        supplied = authorization[7:]
    if not supplied or not hmac.compare_digest(
        supplied.encode("utf-8"), configured.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid ops credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


ops_router = APIRouter(
    prefix="/api/ops", tags=["ops"], dependencies=[Depends(require_ops_auth)]
)
chat_router = APIRouter(prefix="/api/chat", tags=["customer chat"])


class TextBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000)


class ReplyBody(TextBody):
    pass


@ops_router.get("/conversations")
def list_conversations(
    status: str | None = None,
    reason: str | None = None,
    language: str | None = None,
    brand: str | None = None,
    db: Session = Depends(get_db),  # noqa: B008
) -> list[dict[str, Any]]:
    conversations = db.scalars(
        select(Conversation).order_by(Conversation.created_at.desc()).limit(500)
    ).all()
    awbs = {item.awb for item in conversations if item.awb}
    events = db.scalars(select(NdrEvent).where(NdrEvent.awb.in_(awbs))).all() if awbs else []
    events_by_awb = {event.awb: event for event in events}
    result: list[dict[str, Any]] = []
    for conversation in conversations:
        meta = db.get(ConversationMeta, conversation.id)
        event = events_by_awb.get(conversation.awb)
        event_reason, event_brand = _get_reason_brand(event.payload if event else None)
        actual_reason = meta.failure_reason if meta else event_reason
        actual_brand = meta.brand if meta else event_brand
        actual_status = "human" if meta and meta.human else conversation.state
        if status and status.lower() != actual_status.lower():
            continue
        if reason and reason.lower() != actual_reason.lower():
            continue
        if language and language.lower() != conversation.language.lower():
            continue
        if brand and brand.lower() not in actual_brand.lower():
            continue
        last_message = db.scalar(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
        result.append(
            {
                "id": conversation.id,
                "awb": conversation.awb,
                "status": actual_status,
                "reason": actual_reason,
                "language": conversation.language,
                "brand": actual_brand,
                "created_at": conversation.created_at,
                "last_message": last_message.content if last_message else "",
            }
        )
    return result


@ops_router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: int,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    meta = db.get(ConversationMeta, conversation_id)
    messages = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    ).all()
    timeline = db.scalars(
        select(TimelineEvent)
        .where(TimelineEvent.awb == conversation.awb)
        .order_by(TimelineEvent.created_at, TimelineEvent.id)
    ).all() if conversation.awb else []
    event = db.scalar(
        select(NdrEvent).where(NdrEvent.awb == conversation.awb).order_by(NdrEvent.created_at.desc())
    ) if conversation.awb else None
    reason, brand = _get_reason_brand(event.payload if event else None)
    return {
        "id": conversation.id,
        "awb": conversation.awb,
        "status": "human" if meta and meta.human else conversation.state,
        "human": bool(meta and meta.human),
        "reason": meta.failure_reason if meta else reason,
        "brand": meta.brand if meta else brand,
        "language": conversation.language,
        "created_at": conversation.created_at,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "created_at": message.created_at,
            }
            for message in messages
        ],
        "timeline_events": [
            {
                "id": item.id,
                "event_type": item.event_type,
                "details": item.details,
                "created_at": item.created_at,
            }
            for item in timeline
        ],
    }


def _toggle_takeover(conversation_id: int, human: bool, db: Session) -> dict[str, bool]:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    meta = _meta(db, conversation)
    meta.human = human
    if human:
        db.add(
            TimelineEvent(
                awb=conversation.awb,
                event_type="human_takeover",
                details={"conversation_id": conversation_id},
            )
        )
    else:
        db.add(
            TimelineEvent(
                awb=conversation.awb,
                event_type="agent_handback",
                details={"conversation_id": conversation_id},
            )
        )
    db.commit()
    return {"human": human}


@ops_router.post("/conversations/{conversation_id}/takeover")
def takeover(
    conversation_id: int,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, bool]:
    return _toggle_takeover(conversation_id, True, db)


@ops_router.post("/conversations/{conversation_id}/handback")
def handback(
    conversation_id: int,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, bool]:
    return _toggle_takeover(conversation_id, False, db)


@ops_router.post("/conversations/{conversation_id}/reply")
def ops_reply(
    conversation_id: int,
    body: ReplyBody,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, Any]:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    meta = db.get(ConversationMeta, conversation_id)
    if not meta or not meta.human:
        raise HTTPException(status_code=409, detail="Take over the conversation before replying")
    message = Message(
        conversation_id=conversation_id,
        role="human",
        content=body.text.strip(),
    )
    db.add(message)
    db.add(
        TimelineEvent(
            awb=conversation.awb,
            event_type="human_reply",
            details={"conversation_id": conversation_id},
        )
    )
    db.commit()
    db.refresh(message)
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "created_at": message.created_at,
    }


RESCUE_EVENT_TYPES = {
    "reattempt",
    "reattempt_scheduled",
    "address_updated",
    "update_address",
    "set_prepaid",
    "prepaid_switched",
}
RTO_EVENT_TYPES = {"rto", "rto_confirmed", "confirm_rto"}


@ops_router.get("/metrics")
def get_metrics(db: Session = Depends(get_db)) -> dict[str, Any]:  # noqa: B008
    conversations = db.scalars(select(Conversation)).all()
    contacted = len(conversations)
    resolved = [item for item in conversations if item.state in RESOLVED_STATES]

    # Batch-fetch meta & timeline events to avoid N+1 queries
    awbs = {item.awb for item in conversations if item.awb}
    events_by_awb: dict[str, set[str]] = {}
    if awbs:
        for ev in db.scalars(
            select(TimelineEvent).where(TimelineEvent.awb.in_(awbs))
        ).all():
            events_by_awb.setdefault(ev.awb, set()).add(ev.event_type.lower())

    rescued = 0
    rto_count = 0
    resolve_times: list[float] = []

    for conversation in conversations:
        meta = db.get(ConversationMeta, conversation.id)
        ev_types = events_by_awb.get(conversation.awb or "", set())

        # Count as rescued only if a delivery-saving write occurred (never RTO)
        if conversation.state == ConversationState.WRITTEN.value:
            is_rto = bool(ev_types & RTO_EVENT_TYPES) or (
                getattr(meta, "outcome", None) == "rto"
            )
            is_rescue = bool(ev_types & RESCUE_EVENT_TYPES) or (
                getattr(meta, "outcome", None)
                in {"reattempt", "address_updated", "prepaid_switch"}
            )
            if is_rto:
                rto_count += 1
            elif is_rescue:
                rescued += 1

        # Time to resolve for completed conversations
        if conversation.state in RESOLVED_STATES:
            resolved_at = meta.resolved_at if meta and meta.resolved_at else None
            if resolved_at is None:
                last_message = db.scalar(
                    select(Message)
                    .where(Message.conversation_id == conversation.id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(1)
                )
                resolved_at = last_message.created_at if last_message else None
            if resolved_at and conversation.created_at:
                resolve_times.append(
                    max(0.0, (resolved_at - conversation.created_at).total_seconds())
                )

    definitions = {
        "contacted": "Total conversations opened and recorded in the system.",
        "resolved": "Conversations in a completed state: written, closed, opted out, or refused.",
        "rescued_pct": "Conversations with a delivery-saving update (reattempt, address update, or prepaid switch) divided by contacted. Excludes RTOs.",
        "rto_count": "Conversations that resulted in a confirmed return-to-origin (RTO).",
        "median_time_to_resolve_sec": "Median elapsed seconds from opening to resolution of completed conversations.",
    }
    return {
        "contacted": contacted,
        "resolved": len(resolved),
        "rescued": rescued,
        "rto_count": rto_count,
        "rescued_pct": round(rescued * 100 / contacted, 1) if contacted else 0,
        "median_time_to_resolve_sec": (
            round(median(resolve_times), 1) if resolve_times else None
        ),
        "definitions": definitions,
    }
@ops_router.post("/demo/start")
def start_demo(db: Session = Depends(get_db)) -> dict[str, Any]:  # noqa: B008
    demo_id = secrets.token_hex(8)
    awb = f"DEMO-{demo_id.upper()}"
    event = NdrEvent(
        event_id=f"demo-{demo_id}",
        awb=awb,
        payload={"reason_code": "unreachable", "brand": "Dellivery", "source": "local_demo"},
    )
    conversation = Conversation(
        awb=awb,
        state=ConversationState.OPENED.value,
        language="en",
        pending={},
        ambiguous_count=0,
    )
    token = secrets.token_urlsafe(24)
    db.add(event)
    db.add(conversation)
    db.flush()
    meta = ConversationMeta(
        conversation_id=conversation.id,
        chat_token_hash=hash_chat_token(token),
        failure_reason="unreachable",
        brand="Dellivery",
        is_demo=True,
    )
    db.add(meta)
    engine = ConversationEngine(
        awb=awb,
        failure_reason="unreachable",
        language="en",
        llm=LLMAdapter(),
        tms=_DemoTMS(),
        db=db,
    )
    opening = engine.opening()
    _persist_engine(conversation, engine)
    db.add(Message(conversation_id=conversation.id, role="assistant", content=opening.message))
    db.add(
        TimelineEvent(
            awb=awb,
            event_type="ndr_received",
            details={"reason": "unreachable", "source": "local_demo"},
        )
    )
    db.commit()
    return {
        "conversation_id": conversation.id,
        "chat_token": token,
        "chat_url": f"/chat/{token}",
    }


@chat_router.get("/{token}")
def get_customer_chat(token: str, db: Session = Depends(get_db)) -> dict[str, Any]:  # noqa: B008
    meta = db.scalar(
        select(ConversationMeta).where(ConversationMeta.chat_token_hash == hash_chat_token(token))
    )
    if meta is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    conversation = db.get(Conversation, meta.conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    messages = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at, Message.id)
    ).all()
    return {
        "conversation_id": conversation.id,
        "status": "human" if meta.human else conversation.state,
        "language": conversation.language,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "created_at": message.created_at,
            }
            for message in messages
        ],
    }


@chat_router.post("/{token}/messages")
async def customer_message(
    token: str,
    body: TextBody,
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[str, list[dict[str, str]]]:
    meta = db.scalar(
        select(ConversationMeta).where(ConversationMeta.chat_token_hash == hash_chat_token(token))
    )
    if meta is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    conversation = db.get(Conversation, meta.conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    db.add(
        Message(
            conversation_id=conversation.id,
            role="customer",
            content=body.text.strip(),
        )
    )
    replies: list[dict[str, str]] = []
    if not meta.human:
        engine = _restore_engine(conversation, db)
        reply = await engine.process(body.text)
        _persist_engine(conversation, engine)
        db.add(
            Message(
                conversation_id=conversation.id,
                role="assistant",
                content=reply.message,
            )
        )
        if conversation.state == ConversationState.HUMAN.value and not meta.human:
            meta.human = True
            db.add(
                TimelineEvent(
                    awb=conversation.awb,
                    event_type="human_handoff",
                    details={"conversation_id": conversation.id, "source": "agent"},
                )
            )
        if conversation.state in RESOLVED_STATES and meta.resolved_at is None:
            meta.resolved_at = _utcnow()
        if reply.message:
            replies.append({"text": reply.message})
    db.commit()
    return {"messages": replies}
