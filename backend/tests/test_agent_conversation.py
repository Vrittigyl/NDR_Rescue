import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agent.engine import ConversationEngine
from app.agent.llm import ParsedConversation, validate_llm_json
from app.agent.rules import classify_yes_no, parse_rules
from app.agent.state import ConversationState
from app.models import Base, TimelineEvent, WriteIntent
from app.tms.client import TMSUnavailable

IST = ZoneInfo("Asia/Kolkata")
SATURDAY = datetime(2026, 12, 26, 10, tzinfo=IST)


def run(coro):
    return asyncio.run(coro)


class FakeTMS:
    def __init__(self, *, serviceable=True, fail_once=False):
        self.serviceable = serviceable
        self.fail_once = fail_once
        self.calls = []
        self.shipment = {}

    async def check_pincode(self, _pincode):
        return {"serviceable": self.serviceable, "city": "Lookup"}

    async def get_shipment(self, _awb):
        return self.shipment

    async def reattempt(self, *args, **kwargs):
        self.calls.append(("reattempt", args, kwargs))
        if self.fail_once:
            self.fail_once = False
            raise TMSUnavailable("write failed")
        self.shipment["next_attempt"] = {
            "date": args[1].isoformat(),
            "slot": args[2],
        }

    async def update_address(self, *args, **kwargs):
        self.calls.append(("address", args, kwargs))

    async def set_prepaid(self, *args, **kwargs):
        self.calls.append(("prepaid", args, kwargs))

    async def confirm_rto(self, *args, **kwargs):
        self.calls.append(("rto", args, kwargs))

    async def opt_out(self, *args, **kwargs):
        self.calls.append(("opt_out", args, kwargs))


@pytest.mark.parametrize("blank", ["", "null", None])
def test_llm_blanks_use_defaults_and_bad_fields_are_dropped(blank):
    parsed = validate_llm_json(
        {
            "intent": "address",
            "prepaid": blank,
            "pincode": "not-a-pincode",
        }
    )
    assert parsed.intent == "address"
    assert parsed.prepaid is False
    assert parsed.pincode is None


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (("STOP",), "stop"),
        (("Please", "stop", "sending", "messages", "to", "me"), "stop"),
        (("Please", "stop", "wasting", "my", "time"), "abuse"),
        (("I", "missed", "the", "call", "deliver", "day", "after"), "reschedule"),
        (("I", "do", "not", "want", "it,", "deliver", "day", "after"), "reschedule"),
        (("I", "never", "ordered", "this"), "not_ordered"),
        (("I", "do", "not", "want", "it"), "refusal"),
        (("नहीं", "चाहिए"), "refusal"),
        (("nahi", "chahiye"), "refusal"),
        (("வேண்டாம்",), "refusal"),
    ],
)
def test_message_precedence(words, expected):
    parsed = parse_rules(" ".join(words), SATURDAY)
    assert parsed.intent == expected


def test_llm_classified_abuse_closes_conversation():
    class LLM:
        async def parse(self, _text):
            return ParsedConversation(intent="abuse")

    engine = ConversationEngine(llm=LLM(), clock=lambda: SATURDAY)
    reply = run(engine.handle("unhelpful response"))
    assert reply.state == ConversationState.REFUSED
    assert reply.outcome == "refused"


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (("Yes,", "correct!"), "yes"),
        (("हाँ,", "सही", "है।"), "yes"),
        (("ஆம்,", "சரி!"), "yes"),
        (("Haan,", "sahi", "hai!"), "yes"),
        (("No,", "that's", "wrong."), "no"),
        (("नहीं।",), "no"),
        (("இல்லை!",), "no"),
        (("Nahi,", "abhi", "nahi."), "no"),
    ],
)
def test_yes_no_classifier_handles_languages_and_punctuation(words, expected):
    assert classify_yes_no(" ".join(words)) == expected


@pytest.mark.parametrize(
    ("words", "line1", "landmark", "pincode", "language"),
    [
        (
            (
                "address",
                "is",
                "wrong,",
                "house",
                "no",
                "missing,",
                "Unit",
                "7",
                "near",
                "Station",
                "pincode:",
                "411001",
            ),
            "Unit 7",
            "Station",
            "411001",
            "en",
        ),
        (
            (
                "pata",
                "galat,",
                "ghar",
                "7",
                "ke",
                "paas",
                "station,",
                "pin",
                "code",
                "411001",
            ),
            "ghar 7",
            "station",
            "411001",
            "hinglish",
        ),
        (
            ("पता", "गलत,", "घर", "७", "के", "पास", "स्टेशन,", "पिनकोड", "४११००१"),
            "घर 7",
            "स्टेशन",
            "411001",
            "hi",
        ),
        (
            ("முகவரி", "தவறு,", "வீடு", "7", "அருகில்", "நிலையம்,", "பின்கோடு", "411001"),
            "வீடு 7",
            "நிலையம்",
            "411001",
            "ta",
        ),
    ],
)
def test_address_parts_are_extracted_without_city_keywords(
    words, line1, landmark, pincode, language
):
    parsed = parse_rules(" ".join(words), SATURDAY)
    assert parsed.intent == "address"
    assert parsed.line1 == line1
    assert parsed.landmark == landmark
    assert parsed.pincode == pincode
    assert parsed.city is None
    assert parsed.language == language


def test_missing_required_address_fields_trigger_llm_even_with_known_intent():
    class LLM:
        called = 0

        async def parse(self, _text):
            self.called += 1
            return ParsedConversation(
                intent="address",
                line1="Unit 7",
                pincode="411001",
                city="Customer keyword",
            )

    llm = LLM()
    engine = ConversationEngine(
        awb="shipment",
        llm=llm,
        tms=FakeTMS(),
        clock=lambda: SATURDAY,
    )
    reply = run(engine.handle("address"))
    assert llm.called == 1
    assert reply.state == ConversationState.CONFIRMING
    assert engine.context.pending["city"] == "Lookup"


def test_invalid_pincode_keeps_address_and_landmark_and_asks_only_for_pin():
    tms = FakeTMS(serviceable=False)
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    text = " ".join(  # noqa: FLY002
        (
            "address",
            "is",
            "wrong,",
            "house",
            "no",
            "missing,",
            "Unit",
            "7",
            "near",
            "Station",
            "pincode:",
            "123456",
        )
    )
    first = run(engine.handle(text))
    assert first.state == ConversationState.COLLECTING
    assert "pincode" in first.message.lower()
    assert engine.context.pending["line1"] == "Unit 7"
    assert engine.context.pending["landmark"] == "Station"
    assert "city" not in engine.context.pending

    tms.serviceable = True
    second = run(engine.handle("654321"))
    assert second.state == ConversationState.CONFIRMING
    assert engine.context.pending["line1"] == "Unit 7"
    assert engine.context.pending["landmark"] == "Station"
    assert engine.context.pending["city"] == "Lookup"


def test_date_proposal_skips_sunday_using_injected_saturday_clock():
    tms = FakeTMS()
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    proposal = run(engine.handle("deliver tomorrow"))
    assert proposal.state == ConversationState.COLLECTING
    assert engine.context.pending["date"] == date(2026, 12, 28)
    assert not tms.calls
    proposal = run(engine.handle("afternoon"))
    assert proposal.state == ConversationState.CONFIRMING

    result = run(engine.handle("yes"))
    assert result.written
    assert tms.calls[0][1][1] == date(2026, 12, 28)
    assert tms.calls[0][2]["today"] == date(2026, 12, 26)


def test_yes_in_collecting_does_not_write():
    tms = FakeTMS()
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    reply = run(engine.handle("yes"))
    assert reply.state == ConversationState.COLLECTING
    assert tms.calls == []


def test_refusal_confirmation_requests_rto_once():
    tms = FakeTMS()
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    first = run(engine.handle("cancel"))
    assert first.state == ConversationState.CONFIRMING
    assert not tms.calls
    second = run(engine.handle("yes"))
    assert second.written
    assert [call[0] for call in tms.calls] == ["rto"]


def test_refusal_confirmation_no_does_not_request_rto():
    tms = FakeTMS()
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    run(engine.handle("cancel"))
    reply = run(engine.handle("no"))
    assert reply.state == ConversationState.COLLECTING
    assert engine.context.pending_action is None
    assert tms.calls == []


def test_failed_write_is_not_reported_done_and_retry_reuses_key():
    tms = FakeTMS(fail_once=True)
    engine = ConversationEngine(
        awb="shipment",
        tms=tms,
        clock=lambda: SATURDAY,
    )
    run(engine.handle("deliver tomorrow"))
    run(engine.handle("afternoon"))
    failed = run(engine.handle("yes"))
    assert failed.state == ConversationState.CONFIRMING
    assert failed.written is False
    assert "pending" in failed.message.lower()

    succeeded = run(engine.handle("yes"))
    assert succeeded.state == ConversationState.WRITTEN
    assert succeeded.written
    assert tms.calls[0][2]["idempotency_key"] == tms.calls[1][2]["idempotency_key"]


def test_opt_out_write_has_an_intent_and_timeline_event():
    db_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(db_engine)
    with Session(db_engine) as db:
        tms = FakeTMS()
        engine = ConversationEngine(
            awb="shipment",
            tms=tms,
            db=db,
            clock=lambda: SATURDAY,
        )
        reply = run(engine.handle("STOP"))
        assert reply.state == ConversationState.OPTED_OUT
        assert [call[0] for call in tms.calls] == ["opt_out"]
        assert db.scalar(select(func.count()).select_from(WriteIntent)) == 1
        event = db.execute(select(TimelineEvent)).scalars().one()
        assert event.event_type == "opt_out"
    db_engine.dispose()
