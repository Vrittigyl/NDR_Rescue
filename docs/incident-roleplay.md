# Incident Roleplay: Wrong Reschedule to Ritu

**Opening:** “Ritu, we identified a customer reschedule that may have been sent to the TMS with the wrong date. This is a real but contained incident; I am not treating the chat response alone as proof.”

**Evidence:** State the AWB, observed chat turn, intended and recorded dates, timeline event, and TMS read-back. Do not include customer phone, address, or raw message in the incident call.

**Action:**

1. Pause automatic writes for the affected tenant or customer cohort.
2. Read the current TMS shipment state and reconcile the idempotency timeline.
3. Correct the shipment through the documented TMS reschedule endpoint, using a new idempotent intent for the correction.
4. Notify the customer with a reviewed template and offer human support.
5. Tell ops which shipments require courier or brand follow-up.

**Close:** “The immediate risk is contained after TMS verification. We are reviewing the confirmation-state bug and will not resume affected writes until a regression test passes. A customer-safe RCA and corrected timeline follow.”
