"""Async client for the Dellivery TMS sandbox (see docs/tms-api.md)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Self
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger(__name__)
# httpx/httpcore log full URLs (AWB, pincode) and, at DEBUG, headers (the API key).
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

IST = ZoneInfo("Asia/Kolkata")
SLOTS = ("morning", "afternoon", "evening")

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]
AppliedCheck = Callable[[dict[str, Any]], bool]


class TMSError(Exception):
    """Messages never contain keys, request bodies or response bodies."""


class TMSClientError(TMSError):
    """A 4xx that retrying will not fix."""

    def __init__(self, status: int, route: str):
        super().__init__(f"TMS rejected {route} with status {status}")
        self.status = status


class TMSUnavailable(TMSError):
    """Retries exhausted."""


class TMSWriteUncertain(TMSError):
    """We cannot tell if a write landed. Retry later with the SAME idempotency key."""


@dataclass(frozen=True)
class WriteResult:
    confirmed_by_read: bool  # True: response was lost, a read showed the write had landed
    body: dict[str, Any]     # write response, or the shipment if confirmed by read


class RateLimiter:
    """Sliding window: at most `limit` requests in any `window` seconds."""

    def __init__(self, limit: int = 25, window: float = 60.0,
                 clock: Clock = time.monotonic, sleep: Sleep = asyncio.sleep):
        self.limit, self.window = limit, window
        self._clock, self._sleep = clock, sleep
        self._sent: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                while self._sent and now - self._sent[0] >= self.window:
                    self._sent.popleft()
                if len(self._sent) < self.limit:
                    self._sent.append(now)
                    return
                await self._sleep(self.window - (now - self._sent[0]))


# One limiter per API key, shared by every client in this process.
_limiters: dict[str, RateLimiter] = {}


def limiter_for(api_key: str) -> RateLimiter:
    digest = hashlib.sha256(api_key.encode()).hexdigest()
    return _limiters.setdefault(digest, RateLimiter())


class TMSClient:
    def __init__(self, base_url: str, api_key: str, *, max_attempts: int = 5,
                 timeout: float = 10.0, limiter: RateLimiter | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Sleep = asyncio.sleep):
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=timeout, transport=transport,
            headers={"Authorization": f"Bearer {api_key}"})
        self._limiter = limiter or limiter_for(api_key)
        self._max_attempts = max_attempts
        self._sleep = sleep

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.aclose()

    # ---- core ----

    async def _send(self, method: str, path: str, route: str,
                    **kwargs: Any) -> httpx.Response | None:
        """One rate-limited attempt. None means no response (outcome unknown)."""
        await self._limiter.acquire()
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:  # timeouts, dropped connections
            log.warning("TMS %s %s failed: %s", method, route, type(exc).__name__)
            return None
        log.info("TMS %s %s -> %s", method, route, response.status_code)
        return response

    async def _backoff(self, attempt: int, response: httpx.Response | None) -> None:
        delay = min(2 ** (attempt - 1), 16) * random.uniform(0.5, 1.5)
        if response is not None and response.status_code == 429:
            try:
                delay = max(delay, float(response.headers.get("Retry-After", 0)))
            except ValueError:
                pass
        await self._sleep(delay)

    @staticmethod
    def _retryable(response: httpx.Response | None) -> bool:
        return response is None or response.status_code == 429 or response.status_code >= 500

    async def _get(self, path: str, route: str,
                   params: dict[str, Any] | None = None) -> dict[str, Any]:
        for attempt in range(1, self._max_attempts + 1):
            response = await self._send("GET", path, route, params=params)
            if not self._retryable(response):
                if response.is_error:
                    raise TMSClientError(response.status_code, route)
                return response.json()
            if attempt < self._max_attempts:
                await self._backoff(attempt, response)
        raise TMSUnavailable(f"TMS {route} failed after {self._max_attempts} attempts")

    async def _write(self, awb: str, action: str, payload: dict[str, Any],
                     idempotency_key: str, applied: AppliedCheck) -> WriteResult:
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        route = f"/v1/shipments/{{awb}}/{action}"
        unclear = False
        for attempt in range(1, self._max_attempts + 1):
            response = await self._send(
                "POST", f"/v1/shipments/{awb}/{action}", route, json=payload,
                headers={"Idempotency-Key": idempotency_key})
            if not self._retryable(response):
                if response.is_error:
                    raise TMSClientError(response.status_code, route)
                body = response.json() if response.content else {}
                return WriteResult(confirmed_by_read=False, body=body)

            # 429 was refused outright; a 5xx or no response may have been applied.
            if response is None or response.status_code >= 500:
                unclear = True
                try:
                    shipment = await self.get_shipment(awb)
                except TMSError:
                    raise TMSWriteUncertain(f"Could not verify {route}") from None
                if applied(shipment):
                    return WriteResult(confirmed_by_read=True, body=shipment)
            if attempt < self._max_attempts:
                await self._backoff(attempt, response)
        if unclear:
            raise TMSWriteUncertain(f"Outcome of {route} is unknown")
        raise TMSUnavailable(f"TMS {route} was rate limited on every attempt")

    # ---- reads ----

    async def iter_ndr(self, status: str = "open", per_page: int = 50) -> AsyncIterator[dict]:
        page: int | None = 1
        while page is not None:
            body = await self._get(
                "/v1/ndr", "/v1/ndr",
                {"status": status, "page": page, "per_page": per_page})
            if "data" not in body or "next_page" not in body:
                raise TMSError("Unexpected /v1/ndr response shape")
            for event in body["data"]:
                yield event
            next_page = body["next_page"]
            if next_page is not None and int(next_page) <= page:
                raise TMSError("Pagination did not advance")
            page = None if next_page is None else int(next_page)

    async def get_ndr(self, awb: str) -> dict[str, Any]:
        return await self._get("/v1/ndr", "/v1/ndr?awb", {"awb": awb})

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        return await self._get(f"/v1/shipments/{awb}", "/v1/shipments/{awb}")

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        return await self._get(f"/v1/pincodes/{pincode}", "/v1/pincodes/{pincode}")

    # ---- writes ----
    # Each write says what the shipment looks like once it has landed. A false "no" is
    # harmless: the resend carries the same key and the TMS ignores the duplicate.

    async def reattempt(self, awb: str, day: date, slot: str, note: str = "", *,
                        idempotency_key: str, today: date | None = None) -> WriteResult:
        today = today or datetime.now(IST).date()
        if not today <= day <= today + timedelta(days=3) or day.weekday() == 6:
            raise ValueError("date must be within 3 days from today (IST) and not a Sunday")
        if slot not in SLOTS:
            raise ValueError(f"slot must be one of {SLOTS}")
        wanted = {"date": day.isoformat(), "slot": slot}
        return await self._write(
            awb, "reattempt", {**wanted, "note": note}, idempotency_key,
            lambda s: s.get("next_attempt") == wanted)

    async def update_address(self, awb: str, *, line1: str, landmark: str, city: str,
                             pincode: str, idempotency_key: str) -> WriteResult:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}

        def landed(shipment: dict[str, Any]) -> bool:
            address = shipment.get("address") or {}
            return all(address.get(k, "") == v for k, v in payload.items())

        return await self._write(awb, "address", payload, idempotency_key, landed)

    async def set_prepaid(self, awb: str, *, idempotency_key: str) -> WriteResult:
        return await self._write(
            awb, "payment-mode", {"mode": "prepaid"}, idempotency_key,
            lambda s: str(s.get("payment_mode", "")).lower() == "prepaid")

    async def confirm_rto(self, awb: str, reason: str, *, idempotency_key: str) -> WriteResult:
        # Assumed: the status starts with "RTO". Not yet seen on the sandbox.
        return await self._write(
            awb, "rto", {"reason": reason}, idempotency_key,
            lambda s: str(s.get("status", "")).upper().startswith("RTO"))

    async def opt_out(self, awb: str, *, idempotency_key: str) -> WriteResult:
        return await self._write(
            awb, "opt-out", {}, idempotency_key, lambda s: s.get("opted_out") is True)
