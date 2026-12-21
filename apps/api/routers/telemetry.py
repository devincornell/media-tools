from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from mediatools.contracts import TelemetryAccepted, TelemetryDashboard, TelemetryEvent

from ..dependencies import TelemetryDep

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])


@router.post("/events", status_code=202)
async def record_telemetry_event(
    event: TelemetryEvent, telemetry: TelemetryDep
) -> TelemetryAccepted:
    await telemetry.record(event)
    return TelemetryAccepted()


@router.get("/summary")
async def telemetry_summary(
    telemetry: TelemetryDep,
    days: Annotated[int, Query(ge=1, le=3_650)] = 30,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> TelemetryDashboard:
    return await telemetry.dashboard(days, limit)
