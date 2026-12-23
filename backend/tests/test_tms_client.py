"""Fake TMS shaped like the sandbox responses probed on 2026-12-23."""

import asyncio
import json
import logging
from datetime import date

import httpx
import pytest

from app.tms.client import (
    RateLimiter,
    TMSClient,
    TMSClientError,
    TMSUnavailable,
    TMSWriteUncertain,
)

TODAY = date(2026, 12, 23)  # Wednesday
KEY = "secret-test-key"


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeTMS:
    def __init__(self, failures=()):
        self.failures = list(failures)  # consumed one per request
        self.requests: list[httpx.Request] = []
        self.reschedules: list[str] = []
        self.seen_keys: set[str] = set()
        self.dedupe = True
        self.next_attempt = None

    def __call__(self, request):
        self.requests.append(request)
        failure = self.failures.pop(0) if self.failures else None
        if failure == 500:
            return httpx.Response(500)
        if failure == 429:
            return httpx.Response(429, headers={"Retry-After": "7"})
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        if request.method == "POST":
            key = request.headers["Idempotency-Key"]
            if not (self.dedupe and key in self.seen_keys):
                self.reschedules.append(key)
                self.next_attempt = {k: json.loads(request.content)[k]
                                     for k in ("date", "slot")} if request.url.path.endswith(
                                         "/reattempt") else self.next_attempt
                self.seen_keys.add(key)
            if failure == "lost":  # applied on the server, response never arrives
                raise httpx.ReadError("connection dropped", request=request)
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/v1/ndr":
            page = int(request.url.params.get("page", 1))
            return httpx.Response(200, json={
                "data": [{"id": f"{page}-{i}"} for i in range(2)],
                "next_page": page + 1 if page < 3 else None})
        return httpx.Response(200, json={"next_attempt": self.next_attempt})


def make_client(fake, clock=None, limit=1000, **kwargs):
    clock = clock or FakeClock()
    limiter = RateLimiter(limit=limit, clock=lambda: clock.now, sleep=clock.sleep)
    return TMSClient("https://tms.test", KEY, transport=httpx.MockTransport(fake),
                     limiter=limiter, sleep=clock.sleep, **kwargs)


def reschedule(client):
    return client.reattempt("AWB1", TODAY, "morning", today=TODAY,
                            idempotency_key="intent-1")


def run(coro):
    return asyncio.run(coro)


def test_retries_random_500s():
    fake = FakeTMS([500, 500])
    assert run(make_client(fake).get_shipment("AWB1")) == {"next_attempt": None}
    assert len(fake.requests) == 3


def test_429_waits_for_retry_after():
    fake, clock = FakeTMS([429]), FakeClock()
    run(make_client(fake, clock).get_shipment("AWB1"))
    assert clock.sleeps[0] >= 7


def test_gives_up_after_max_attempts():
    fake = FakeTMS([500] * 9)
    with pytest.raises(TMSUnavailable):
        run(make_client(fake, max_attempts=3).get_shipment("AWB1"))
    assert len(fake.requests) == 3


def test_4xx_is_not_retried():
    fake = FakeTMS()
    client = make_client(lambda r: fake.requests.append(r) or httpx.Response(404))
    with pytest.raises(TMSClientError):
        run(client.get_shipment("AWB1"))
    assert len(fake.requests) == 1


def test_pagination_reads_every_page():
    async def collect():
        return [e["id"] async for e in make_client(FakeTMS([500])).iter_ndr(per_page=2)]

    assert run(collect()) == ["1-0", "1-1", "2-0", "2-1", "3-0", "3-1"]


def test_rate_limiter_caps_any_60s_window():
    clock = FakeClock()
    limiter = RateLimiter(limit=25, clock=lambda: clock.now, sleep=clock.sleep)

    async def send_60():
        times = []
        for _ in range(60):
            await limiter.acquire()
            times.append(clock.now)
        return times

    times = run(send_60())
    assert all(times[i + 25] - times[i] >= 60 for i in range(len(times) - 25))


def test_lost_response_is_confirmed_by_read_without_resending():
    fake = FakeTMS(["lost"])
    fake.dedupe = False  # must be safe even if the server ignored the header
    result = run(reschedule(make_client(fake)))
    assert result.confirmed_by_read
    assert len(fake.reschedules) == 1
    assert [r.method for r in fake.requests] == ["POST", "GET"]


def test_write_that_did_not_land_is_retried():
    fake = FakeTMS(["timeout"])
    result = run(reschedule(make_client(fake)))
    assert not result.confirmed_by_read
    assert len(fake.reschedules) == 1


def test_unverifiable_write_is_not_resent():
    fake = FakeTMS(["lost"] + [500] * 5)
    with pytest.raises(TMSWriteUncertain):
        run(reschedule(make_client(fake)))
    assert [r.method for r in fake.requests].count("POST") == 1


@pytest.mark.parametrize("day", [date(2026, 12, 22), date(2026, 12, 27)])
def test_bad_dates_never_reach_the_tms(day):
    fake = FakeTMS()
    with pytest.raises(ValueError):
        run(make_client(fake).reattempt("AWB1", day, "morning", today=TODAY,
                                        idempotency_key="k"))
    assert not fake.requests


def test_logs_have_no_key_or_pii(caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeTMS(["timeout", 500])
    run(make_client(fake).update_address(
        "AWB1", line1="12 Secret Street", landmark="", city="Pune",
        pincode="411001", idempotency_key="k"))
    for text in (KEY, "Secret Street", "411001"):
        assert text not in caplog.text
