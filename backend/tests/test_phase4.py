import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agent.engine import ConversationEngine
from app.agent.rules import parse_rules
from app.agent.state import ConversationState
from app.agent.templates import LANGUAGES, opening_template
from app.models import Base, OptOut

IST = ZoneInfo("Asia/Kolkata")


def run(coro):
    return asyncio.run(coro)


def test_rules_work_without_llm():
    now = datetime(2026, 12, 23, 12, tzinfo=IST)
    parsed = parse_rules("Please reschedule for tomorrow evening", now)
    assert parsed.intent == "reschedule"
    assert parsed.date == date(2026, 12, 24)
    assert parsed.slot == "evening"
    assert parse_rules("STOP", now).intent == "stop"
    assert parse_rules("411001", now).pincode == "411001"
    assert parse_rules("yes", now).intent == "yes"
    assert parse_rules("no", now).intent == "no"


def test_rules_fallback_with_llm_disabled():
    engine = ConversationEngine(llm=None)
    reply = run(engine.handle("tomorrow morning"))
    assert reply.state == ConversationState.CONFIRMING


@pytest.mark.parametrize("language", LANGUAGES)
def test_all_languages_have_openings(language):
    for reason in ("unreachable", "wrong_address", "not_ordered", "refused"):
        assert opening_template(reason, language)


@pytest.mark.parametrize(
    "text",
    ["STOP", "रोक दीजिए", "நிறுத்து"],
)
def test_stop_persists(text):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = ConversationEngine(awb="AWB1", llm=None, db=db)
        reply = run(conversation.handle(text))
        assert reply.state == ConversationState.OPTED_OUT
        assert db.get(OptOut, "AWB1") is not None


def test_abuse_one_polite_close():
    engine = ConversationEngine(llm=None)
    reply = run(engine.handle("you are stupid"))
    assert reply.state == ConversationState.REFUSED
    assert "cannot continue" in reply.message


def test_two_ambiguous_prompts_human_handoff():
    engine = ConversationEngine(llm=None)
    first = run(engine.handle("I am confused"))
    second = run(engine.handle("What should I do"))
    assert first.state == ConversationState.COLLECTING
    assert second.state == ConversationState.HUMAN


def test_confirm_before_reschedule_write():
    class FakeTMS:
        def __init__(self):
            self.calls = []

        async def reattempt(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    tms = FakeTMS()
    engine = ConversationEngine(awb="AWB1", llm=None, tms=tms)
    first = run(engine.handle("reschedule tomorrow morning"))
    assert first.state == ConversationState.CONFIRMING
    assert not tms.calls
    confirmed = run(engine.handle("yes"))
    assert confirmed.state == ConversationState.WRITTEN
    assert confirmed.written
    assert tms.calls


def test_confirm_before_address_write():
    class FakeTMS:
        def __init__(self):
            self.calls = []

        async def check_pincode(self, pincode):
            return {"serviceable": pincode == "411001", "city": "Pune"}

        async def update_address(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    tms = FakeTMS()
    engine = ConversationEngine(awb="AWB1", llm=None, tms=tms)
    first = run(engine.handle("address 12 Main Road Pune 411001"))
    assert first.state == ConversationState.CONFIRMING
    assert not tms.calls
    confirmed = run(engine.handle("yes"))
    assert confirmed.written
    assert tms.calls


def test_confirm_before_prepaid_and_rto_write():
    class FakeTMS:
        def __init__(self):
            self.calls = []

        async def set_prepaid(self, *args, **kwargs):
            self.calls.append("prepaid")

        async def confirm_rto(self, *args, **kwargs):
            self.calls.append("rto")

    tms = FakeTMS()
    prepaid = ConversationEngine(awb="AWB1", llm=None, tms=tms)
    first = run(prepaid.handle("prepaid"))
    assert first.state == ConversationState.CONFIRMING
    assert "[DEMO PAYMENT STEP]" in first.message
    assert not tms.calls
    run(prepaid.handle("yes"))
    assert "prepaid" in tms.calls

    rto = ConversationEngine(awb="AWB1", llm=None, tms=tms)
    first = run(rto.handle("rto"))
    assert first.state == ConversationState.CONFIRMING
    run(rto.handle("yes"))
    assert "rto" in tms.calls
