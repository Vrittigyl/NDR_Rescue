from __future__ import annotations

import argparse
import asyncio
import os

import httpx


LANGUAGE_MESSAGES = {
    "en": ("reschedule for tomorrow morning", "yes"),
    "hinglish": ("kal morning reschedule karo", "haan"),
    "hi": ("कल सुबह reschedule", "हां"),
    "ta": ("நாளை காலை மாற்ற", "ஆம்"),
}


async def run(base_url: str, awb: str, tms_api_key: str, tms_base_url: str) -> None:
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        for language, (request, confirm) in LANGUAGE_MESSAGES.items():
            created = await client.post(
                "/api/eval/conversations",
                json={"awb": awb, "tms_api_key": tms_api_key},
            )
            created.raise_for_status()
            body = created.json()
            assert set(body) == {"conversation_id", "messages"}
            conversation_id = body["conversation_id"]

            first = await client.post(
                f"/api/eval/conversations/{conversation_id}/messages",
                json={"text": request},
            )
            first.raise_for_status()
            assert set(first.json()) == {"messages"}

            confirmed = await client.post(
                f"/api/eval/conversations/{conversation_id}/messages",
                json={"text": confirm},
            )
            confirmed.raise_for_status()
            assert set(confirmed.json()) == {"messages"}

    async with httpx.AsyncClient(
        base_url=tms_base_url,
        headers={"Authorization": f"Bearer {tms_api_key}"},
        timeout=30.0,
    ) as tms:
        shipment = await tms.get(f"/v1/shipments/{awb}")
        shipment.raise_for_status()
        assert "next_attempt" in shipment.json()

    print("Phase 5 smoke passed for en, hinglish, hi, and ta")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "http://localhost:8000"))
    parser.add_argument("--awb", default=os.getenv("SMOKE_AWB", "AWB-SMOKE"))
    parser.add_argument("--tms-api-key", default=os.getenv("TMS_API_KEY", ""))
    parser.add_argument(
        "--tms-base-url",
        default=os.getenv("TMS_BASE_URL", "http://localhost:8001"),
    )
    args = parser.parse_args()
    if not args.tms_api_key:
        parser.error("TMS_API_KEY or --tms-api-key is required")
    asyncio.run(run(args.base_url, args.awb, args.tms_api_key, args.tms_base_url))


if __name__ == "__main__":
    main()
