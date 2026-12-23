import asyncio
import logging

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models import Base, NdrEvent, Shipment, WriteIntent
from app.privacy import PIIMasker, PIIMaskingFilter
from app.tms.sync import sync_ndr


class FakeTMS:
    def __init__(self, events):
        self.events = events

    async def iter_ndr(self, status="open"):
        for event in self.events:
            yield event


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def test_sync_deduplicates_events_and_upserts_shipments(session):
    client = FakeTMS(
        [
            {"id": "event-1", "awb": "AWB-1", "status": "out_for_delivery"},
            {"id": "event-2", "awb": "AWB-1", "status": "delivered"},
            {"id": "event-1", "awb": "AWB-1", "status": "out_for_delivery"},
        ]
    )

    assert asyncio.run(sync_ndr(client, session)) == 2
    assert asyncio.run(sync_ndr(client, session)) == 0
    assert session.scalar(select(func.count()).select_from(NdrEvent)) == 2
    shipment = session.get(Shipment, "AWB-1")
    assert shipment is not None
    assert shipment.status == "delivered"


def test_write_intent_idempotency_key_is_unique(session):
    session.add(WriteIntent(idempotency_key="intent-1", awb="AWB-1", action="reattempt"))
    session.commit()
    session.add(WriteIntent(idempotency_key="intent-1", awb="AWB-2", action="reattempt"))

    with pytest.raises(IntegrityError):
        session.commit()


def test_pii_is_masked_for_llm_and_captured_logs(caplog):
    masker = PIIMasker()
    raw = (
        "customer_name: Jane Doe; phone: +1 (415) 555-0123; "
        "email: jane@example.com; address: 12 Secret Street, Unit 4"
    )
    masked = masker.mask(raw)
    for pii in ("Jane Doe", "415", "jane@example.com", "Secret Street"):
        assert pii not in masked
    assert masker.unmask(masked) == raw

    llm_inputs = []
    llm_mock = llm_inputs.append
    llm_mock(masker.mask(raw))
    assert llm_inputs == [masked]
    assert raw not in llm_inputs[0]

    caplog.handler.addFilter(PIIMaskingFilter(masker))
    logging.getLogger("phase3-privacy-test").warning("Customer data: %s", raw)
    assert raw not in caplog.text
    for pii in ("Jane Doe", "415", "jane@example.com", "Secret Street"):
        assert pii not in caplog.text
