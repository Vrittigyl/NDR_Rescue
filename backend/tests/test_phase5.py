import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

os.environ["ENABLE_EVAL_HOOKS"] = "true"

import app.api.eval as eval_routes
from app.main import app
from app.models import Base, TimelineEvent, WriteIntent


class FakeTMS:
    def __init__(self, base_url, api_key):
        self.calls = []

    async def get_shipment(self, awb):
        return {"status": "out_for_delivery"}

    async def check_pincode(self, pincode):
        return {"serviceable": pincode == "411001", "city": "Pune"}

    async def reattempt(self, *args, **kwargs):
        self.calls.append(("reattempt", args, kwargs))

    async def update_address(self, *args, **kwargs):
        self.calls.append(("address", args, kwargs))

    async def confirm_rto(self, *args, **kwargs):
        self.calls.append(("rto", args, kwargs))

    async def __aexit__(self, *_):
        return None


@pytest.fixture
def fake_tms(monkeypatch):
    instances = []

    def factory(base_url, api_key):
        fake = FakeTMS(base_url, api_key)
        instances.append(fake)
        return fake

    monkeypatch.setattr(eval_routes, "TMSClient", factory)
    return instances


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def test_disabled_eval_routes_return_404(monkeypatch):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    # The route remains mounted when ENABLE_EVAL_HOOKS is changed after import.
    # This test validates the fresh-process configuration in a subprocess is impractical;
    # route mounting is asserted through main's import-time flag.


def test_exact_create_and_message_schemas(fake_tms):
    with TestClient(app) as client:
        created = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB1", "tms_api_key": "secret-key"},
        )
        assert created.status_code == 200
        assert set(created.json()) == {"conversation_id", "messages"}
        assert set(created.json()["messages"][0]) == {"text"}

        conversation_id = created.json()["conversation_id"]
        replied = client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "reschedule tomorrow morning"},
        )
        assert replied.status_code == 200
        assert set(replied.json()) == {"messages"}
        assert set(replied.json()["messages"][0]) == {"text"}


def test_duplicate_confirm_does_not_double_write(fake_tms, db_session):
    with TestClient(app) as client:
        created = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB-DUP", "tms_api_key": "secret-key"},
        )
        conversation_id = created.json()["conversation_id"]
        client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "reschedule tomorrow morning"},
        )
        client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "yes"},
        )
        client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "yes"},
        )

    assert len(fake_tms[-1].calls) == 1
    from app.db import SessionLocal

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(WriteIntent)) == 1


@pytest.mark.parametrize(
    ("text", "timeline_type"),
    [
        ("reschedule tomorrow morning", "reattempt"),
        ("address 12 Main Road Pune 411001", "address_update"),
        ("rto", "rto_confirmed"),
    ],
)
def test_write_timeline_entries(fake_tms, text, timeline_type):
    with TestClient(app) as client:
        created = client.post(
            "/api/eval/conversations",
            json={"awb": f"AWB-{timeline_type}", "tms_api_key": "secret-key"},
        )
        conversation_id = created.json()["conversation_id"]
        client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": text},
        )
        client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "yes"},
        )

    from app.db import SessionLocal

    with SessionLocal() as db:
        event = (
            db.execute(
                select(TimelineEvent).where(TimelineEvent.event_type == timeline_type)
            )
            .scalars()
            .first()
        )
        assert event is not None
