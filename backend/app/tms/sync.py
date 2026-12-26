from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import NdrEvent, Shipment, TimelineEvent
from app.tms.client import TMSClient


async def sync_ndr(client: TMSClient, session: Session, status: str = "open") -> int:
    inserted = 0
    seen_ids: set[str] = set()
    shipments: dict[str, Shipment] = {}
    try:
        async for event in client.iter_ndr(status=status):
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
            if event_id in seen_ids or session.get(NdrEvent, event_id) is not None:
                continue
            seen_ids.add(event_id)

            awb_value = event.get("awb")
            awb = None if awb_value is None else str(awb_value)
            session.add(
                NdrEvent(event_id=event_id, awb=awb, payload=dict(event))
            )
            if awb:
                shipment = shipments.get(awb) or session.get(Shipment, awb)
                if shipment is None:
                    shipment = Shipment(awb=awb)
                    session.add(shipment)
                shipments[awb] = shipment
                if event.get("status") is not None:
                    shipment.status = str(event["status"])
            inserted += 1

        session.commit()
        return inserted
    except Exception:
        session.rollback()
        raise


def log_timeline(
    session: Session,
    event_type: str,
    *,
    awb: str | None = None,
    details: dict[str, Any] | None = None,
) -> TimelineEvent:
    event = TimelineEvent(
        awb=awb, event_type=event_type, details=details if details is not None else {}
    )
    session.add(event)
    return event
