from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

os.environ["ENABLE_EVAL_HOOKS"] = "true"

from app.api.ops import send_due_reminders
from app.db import get_db
from app.main import app
from app.models import Base, Conversation


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("OPS_PASSWORD", "test-ops-password")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def override_db() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


def test_ops_requires_password_and_accepts_bearer_token(client: TestClient) -> None:
    assert client.get("/api/ops/metrics").status_code == 401
    assert client.get(
        "/api/ops/metrics",
        headers={"Authorization": "Bearer wrong-password"},
    ).status_code == 401
    response = client.get(
        "/api/ops/metrics",
        headers={"Authorization": "Bearer test-ops-password"},
    )
    assert response.status_code == 200
    assert response.json()["contacted"] == 0


def test_demo_chat_human_takeover_and_handback(client: TestClient) -> None:
    headers = {"Authorization": "Bearer test-ops-password"}
    demo = client.post("/api/ops/demo/start", headers=headers)
    assert demo.status_code == 200
    data = demo.json()
    assert data["chat_url"] == f"/chat/{data['chat_token']}"

    public_chat = f"/api/chat/{data['chat_token']}"
    assert client.get(public_chat).status_code == 200
    conversation_id = data["conversation_id"]

    assert client.post(
        f"/api/ops/conversations/{conversation_id}/takeover",
        headers=headers,
    ).json() == {"human": True}
    silent_reply = client.post(
        f"{public_chat}/messages",
        json={"text": "reschedule tomorrow morning"},
    )
    assert silent_reply.status_code == 200
    assert silent_reply.json() == {"messages": []}

    human_reply = client.post(
        f"/api/ops/conversations/{conversation_id}/reply",
        headers=headers,
        json={"text": "A support agent is helping you."},
    )
    assert human_reply.status_code == 200
    messages = client.get(public_chat).json()["messages"]
    assert messages[-1]["role"] == "human"

    assert client.post(
        f"/api/ops/conversations/{conversation_id}/handback",
        headers=headers,
    ).json() == {"human": False}
    active_reply = client.post(
        f"{public_chat}/messages",
        json={"text": "reschedule tomorrow morning"},
    )
    assert active_reply.status_code == 200
    assert active_reply.json()["messages"]

    detail = client.get(
        f"/api/ops/conversations/{conversation_id}", headers=headers
    ).json()
    assert detail["timeline_events"]
    assert any(message["role"] == "assistant" for message in detail["messages"])


def test_stop_persists_across_customer_messages(client: TestClient) -> None:
    headers = {"Authorization": "Bearer test-ops-password"}
    demo = client.post("/api/ops/demo/start", headers=headers)
    token = demo.json()["chat_token"]
    public_chat = f"/api/chat/{token}"

    first = client.post(f"{public_chat}/messages", json={"text": "STOP"})
    assert first.status_code == 200
    second = client.post(f"{public_chat}/messages", json={"text": "Please resend"})
    assert second.status_code == 200
    assert second.json() == {"messages": []}


def test_single_reminder_helper() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        conversation = Conversation(
            awb="AWB-REMINDER",
            state="collecting",
            language="en",
            pending={},
            reminder_due_at=datetime.now(UTC) - timedelta(minutes=1),
            reminder_sent=False,
        )
        db.add(conversation)
        db.commit()

        assert send_due_reminders(db) == 1
        assert send_due_reminders(db) == 0
        db.refresh(conversation)
        assert conversation.reminder_sent is True
    engine.dispose()
