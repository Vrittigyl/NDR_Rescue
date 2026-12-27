from __future__ import annotations

import asyncio
import logging
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.agent.engine import ConversationEngine
from app.agent.templates import LANGUAGES
from app.chat_tokens import hash_chat_token
from app.models import (
    Conversation,
    ConversationMeta,
    Message,
    NdrEvent,
    Shipment,
    TimelineEvent,
)
from app.tms.client import TMSClient

log = logging.getLogger(__name__)


def _reminder_due_at() -> datetime:
    try:
        delay = int(os.getenv("REMINDER_DELAY_MINUTES", "30"))
    except ValueError:
        delay = 30
    return datetime.now(UTC) + timedelta(minutes=max(1, delay))

_REASON_MAP = {
    "ADDRESS_ISSUE": "wrong_address",
    "COD_NOT_READY": "cod_not_ready",
    "CUSTOMER_NOT_REACHABLE": "unreachable",
    "CUSTOMER_REFUSED": "refused",
    "FUTURE_DELIVERY_REQUESTED": "future_delivery",
}


def _event_metadata(payload: dict[str, Any]) -> tuple[str, str, str]:
    raw_reason = str(
        payload.get("reason_code")
        or payload.get("failure_reason")
        or payload.get("reason")
        or "CUSTOMER_NOT_REACHABLE"
    )
    normalized_reason = raw_reason.strip().upper().replace("-", "_").replace(" ", "_")
    failure_reason = _REASON_MAP.get(
        normalized_reason, normalized_reason.lower()
    )
    customer = payload.get("customer")
    customer = customer if isinstance(customer, dict) else {}
    preferred_language = (
        customer.get("preferred_language")
        or payload.get("preferred_language")
        or payload.get("language")
        or "en"
    )
    language = (
        preferred_language
        if isinstance(preferred_language, str) and preferred_language in LANGUAGES
        else "en"
    )
    brand = str(payload.get("brand") or payload.get("brand_name") or "Dellivery")
    return failure_reason, language, brand


def _insert_ndr_events(events: list[dict[str, Any]], db: Session) -> int:
    inserted = 0
    seen_ids: set[str] = set()
    shipments: dict[str, Shipment] = {}

    for event in events:
        event_id = (
            event.get("ndr_id")
            or event.get("id")
            or event.get("event_id")
            or event.get("awb")
        )
        if event_id is None or str(event_id).strip() == "":
            raise ValueError(
                f"TMS NDR event is missing its id (keys: {sorted(event.keys())})"
            )

        event_id = str(event_id)
        if event_id in seen_ids or db.get(NdrEvent, event_id) is not None:
            continue
        seen_ids.add(event_id)

        awb_value = event.get("awb")
        awb = None if awb_value is None else str(awb_value)
        db.add(NdrEvent(event_id=event_id, awb=awb, payload=dict(event)))

        if awb:
            shipment = shipments.get(awb) or db.get(Shipment, awb)
            if shipment is None:
                shipment = Shipment(awb=awb)
                db.add(shipment)
            shipments[awb] = shipment
            if event.get("status") is not None:
                shipment.status = str(event["status"])
        inserted += 1

    db.commit()
    return inserted


def create_conversations_for_unhandled_ndrs(db: Session) -> int:
    existing_awbs = set(
        db.scalars(select(Conversation.awb).where(Conversation.awb.is_not(None))).all()
    )
    events = db.scalars(
        select(NdrEvent)
        .where(NdrEvent.awb.is_not(None))
        .order_by(NdrEvent.created_at, NdrEvent.event_id)
    ).all()
    created = 0
    for event in events:
        if not event.awb or event.awb in existing_awbs:
            continue
        failure_reason, language, brand = _event_metadata(event.payload)
        chat_token = secrets.token_urlsafe(24)
        conversation = Conversation(
            awb=event.awb,
            state="opened",
            language=language,
            pending={},
            ambiguous_count=0,
            reminder_due_at=_reminder_due_at(),
            reminder_sent=False,
        )
        db.add(conversation)
        try:
            db.flush()
            db.add(
                ConversationMeta(
                    conversation_id=conversation.id,
                    chat_token_hash=hash_chat_token(chat_token),
                    failure_reason=failure_reason,
                    brand=brand,
                    is_demo=False,
                )
            )
            engine = ConversationEngine(
                awb=event.awb,
                failure_reason=failure_reason,
                language=language,
                llm=None,
                db=db,
            )
            opening = engine.opening()
            conversation.state = opening.state.value
            db.add(
                Message(
                    conversation_id=conversation.id,
                    role="assistant",
                    content=opening.message,
                )
            )
            db.add(
                TimelineEvent(
                    awb=event.awb,
                    event_type="ndr_received",
                    details={
                        "event_id": event.event_id,
                        "failure_reason": failure_reason,
                        "brand": brand,
                    },
                )
            )
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            log.error(
                "Could not create conversation for an NDR event (%s)",
                type(exc).__name__,
            )
            continue
        existing_awbs.add(event.awb)
        created += 1
    return created


async def poll_ndr_once(
    client: TMSClient,
    session_factory: sessionmaker[Session],
) -> tuple[int, int]:
    # Fetch from TMS first without holding a DB connection open
    events = [event async for event in client.iter_ndr(status="open")]

    with session_factory() as db:
        try:
            inserted = _insert_ndr_events(events, db)
        except Exception:
            db.rollback()
            raise
        created = create_conversations_for_unhandled_ndrs(db)
    return inserted, created


async def run_ndr_polling(
    client: TMSClient,
    session_factory: sessionmaker[Session],
    interval_sec: float,
    *,
    poll_once: Callable[
        [TMSClient, sessionmaker[Session]], Any
    ] = poll_ndr_once,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> None:
    try:
        while True:
            try:
                await poll_once(client, session_factory)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - polling must survive a failed iteration
                log.error("NDR polling iteration failed (%s)", type(exc).__name__)
            await sleep(interval_sec)
    finally:
        await client.__aexit__()