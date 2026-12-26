from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

os.environ["ENABLE_NDR_POLLING"] = "false"

from app.agent.templates import opening_template
from app.chat_tokens import hash_chat_token
from app.main import app
from app.models import Base, Conversation, ConversationMeta, Message, TimelineEvent
from app.tms.polling import poll_ndr_once, run_ndr_polling


class FakeTMS:
    def __init__(self, events: list[dict]):
        self.events = events
        self.closed = False

    async def iter_ndr(self, status: str = "open"):
        assert status == "open"
        for event in self.events:
            yield event

    async def __aexit__(self, *_: object) -> None:
        self.closed = True


@pytest.fixture
def session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_poll_creates_one_conversation_for_new_ndr_and_is_idempotent(
    session_factory: sessionmaker[Session],
) -> None:
    client = FakeTMS(
        [
            {
                "id": "ndr-1",
                "awb": "AWB-1",
                "reason_code": "ADDRESS_ISSUE",
                "brand": "Acme",
                "customer": {"preferred_language": "hi"},
            },
            {
                "id": "ndr-2",
                "awb": "AWB-2",
                "reason_code": "COD_NOT_READY",
                "customer": {"preferred_language": "unsupported"},
            },
        ]
    )

    assert asyncio.run(poll_ndr_once(client, session_factory)) == (2, 2)
    assert asyncio.run(poll_ndr_once(client, session_factory)) == (0, 0)

    with session_factory() as db:
        conversations = db.scalars(select(Conversation).order_by(Conversation.awb)).all()
        assert [(item.awb, item.language) for item in conversations] == [
            ("AWB-1", "hi"),
            ("AWB-2", "en"),
        ]
        assert db.scalar(select(func.count()).select_from(Conversation)) == 2
        meta = db.get(ConversationMeta, conversations[0].id)
        assert meta is not None
        assert meta.failure_reason == "wrong_address"
        assert meta.brand == "Acme"
        assert meta.is_demo is False
        assert meta.chat_token_hash is not None
        assert len(meta.chat_token_hash) == 64

        messages = db.scalars(
            select(Message)
            .where(Message.conversation_id == conversations[0].id)
            .order_by(Message.id)
        ).all()
        assert len(messages) == 1
        assert messages[0].role == "assistant"
        assert messages[0].content == opening_template("wrong_address", "hi")

        timeline = db.scalars(
            select(TimelineEvent).where(TimelineEvent.awb == "AWB-1")
        ).all()
        assert len(timeline) == 1
        assert timeline[0].event_type == "ndr_received"
        assert timeline[0].details["event_id"] == "ndr-1"

def test_existing_awb_conversation_is_not_duplicated(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as db:
        db.add(Conversation(awb="ALREADY-HANDLED", state="collecting", language="en"))
        db.commit()
    client = FakeTMS(
        [{"id": "ndr-existing", "awb": "ALREADY-HANDLED", "reason_code": "ADDRESS_ISSUE"}]
    )

    assert asyncio.run(poll_ndr_once(client, session_factory)) == (1, 0)
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(ConversationMeta)) == 0


def test_poll_loop_logs_one_failure_and_continues(
    session_factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    client = FakeTMS([])
    calls = 0

    async def poll_once(_client, _factory):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary polling failure")
        raise asyncio.CancelledError

    async def no_wait(_seconds: float) -> None:
        return None

    caplog.set_level(logging.ERROR)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_ndr_polling(
                client, session_factory, 7, poll_once=poll_once, sleep=no_wait
            )
        )

    assert calls == 2
    assert "NDR polling iteration failed" in caplog.text
    assert client.closed


def test_chat_token_hash_is_one_way_sha256() -> None:
    assert hash_chat_token("example-token") == (
        "4d1566a1d7df42a8517456d60ea06ed284e535cfe4c956aa6ee172dbcdf945f7"
    )


def test_polling_disabled_does_not_construct_tms_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import main

    monkeypatch.delenv("ENABLE_NDR_POLLING", raising=False)
    monkeypatch.setenv("TMS_API_KEY", "not-a-real-key")
    monkeypatch.setattr(main, "init_db", lambda: None)

    def unexpected_client(*_args, **_kwargs):
        raise AssertionError("disabled polling must not create a TMS client")

    monkeypatch.setattr(main, "TMSClient", unexpected_client)
    with TestClient(app):
        pass


def test_enabled_polling_starts_and_stops_with_app_lifespan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import main

    client = FakeTMS([])
    started = threading.Event()
    received: list[tuple[object, object, float]] = []

    async def fake_polling(tms_client, factory, interval_sec):
        received.append((tms_client, factory, interval_sec))
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await tms_client.__aexit__()

    monkeypatch.setenv("ENABLE_NDR_POLLING", "true")
    monkeypatch.setenv("NDR_TMS_API_KEY", "test-key")
    monkeypatch.setenv("TMS_BASE_URL", "https://tms.example.test")
    monkeypatch.setenv("NDR_POLL_INTERVAL_SEC", "17.5")
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main, "TMSClient", lambda *_args: client)
    monkeypatch.setattr(main, "run_ndr_polling", fake_polling)

    with TestClient(app):
        assert started.wait(timeout=2)
        assert received == [(client, main.SessionLocal, 17.5)]

    assert client.closed
