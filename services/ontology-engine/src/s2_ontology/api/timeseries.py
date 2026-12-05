"""The newest reading of one time-series property for every object of a type.

One query for the whole fleet, so a monitor can check every drone every few seconds
without asking for each in turn (for example the height above take-off of every drone,
against its flight's ceiling). It reads telemetry only: nothing here writes to an object,
and nothing reaches a vehicle.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from s2_common.auth import Principal
from s2_ontology.api.deps import get_principal, get_session
from s2_ontology.api.schemas import LatestReading, LatestReadingsOut
from s2_ontology.db.models import PropertyDataType
from s2_ontology.domain import markings, registry
from s2_ontology.domain.errors import NotFound, TelemetryUnavailable

router = APIRouter(prefix="/v1/timeseries", tags=["objects"])

# Newest reading per object in the window. The primary key (tenant, type, pk, metric,
# time) serves DISTINCT ON; the window keeps the scan to recent chunks.
_LATEST = text(
    """
    SELECT DISTINCT ON (object_pk) object_pk, time, value
      FROM telemetry.reading
     WHERE tenant_id = :tenant AND object_type = :object_type AND metric = :metric
       AND time >= :since AND time <= :now
       AND value IS NOT NULL
     ORDER BY object_pk, time DESC
     LIMIT :limit
    """
)


@router.get(
    "/{object_type}/{property_name}/latest",
    response_model=LatestReadingsOut,
    summary="The latest reading of a time-series property for every object of a type",
    description=(
        "For each object of the type with a reading of the property in the last `within_s` "
        "seconds, its newest one, by primary key. Objects with none in the window are left "
        "out. The property's markings decide who may read it."
    ),
)
def latest_readings(
    request: Request,
    object_type: str,
    property_name: str,
    within_s: Annotated[int, Query(ge=1, le=86_400)] = 600,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 5_000,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
) -> LatestReadingsOut:
    definition = markings.require_type(principal, registry.get_object_type(session, object_type))
    prop = next((p for p in definition.properties if p.api_name == property_name), None)
    if prop is not None and not markings.visible_property(principal, definition, prop):
        prop = None  # answer exactly as for a property that does not exist
    if prop is None or prop.data_type != PropertyDataType.TIMESERIES:
        raise NotFound(f"{object_type} has no time-series property '{property_name}'")
    telemetry = request.app.state.telemetry_engine
    if telemetry is None:
        raise TelemetryUnavailable("no telemetry store is configured (S2_TELEMETRY_DATABASE_URL)")

    metric = (prop.binding or {})["metric"]
    now = datetime.now(UTC)
    parameters = {
        "tenant": principal.tenant_id,
        "object_type": object_type,
        "metric": metric,
        "since": now - timedelta(seconds=within_s),
        "now": now,
        "limit": limit,
    }
    with telemetry.connect() as connection:
        rows = connection.execute(_LATEST, parameters).all()
    return LatestReadingsOut(
        object_type=object_type,
        property=property_name,
        metric=metric,
        unit=prop.unit,
        as_of=now,
        readings=[LatestReading(primary_key=row.object_pk, time=row.time, value=row.value) for row in rows],
    )
