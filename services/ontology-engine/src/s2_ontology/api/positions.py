"""Where every object of a type was last seen: the live layer of the operations map.

One query for the whole fleet, so the map can poll every few seconds without asking for
each object in turn. It reads telemetry only: nothing here writes to an object, and
nothing reaches a vehicle.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from s2_common.auth import Principal
from s2_ontology.api.deps import get_principal, get_session
from s2_ontology.api.schemas import LatestPosition, LatestPositionsOut
from s2_ontology.db.models import PropertyDataType
from s2_ontology.domain import markings, registry
from s2_ontology.domain.errors import NotFound, TelemetryUnavailable

router = APIRouter(prefix="/v1/positions", tags=["objects"])

# Newest row per object in the window. The primary key (tenant, type, pk, time) serves
# DISTINCT ON; the window keeps the scan to recent chunks.
_LATEST = text(
    """
    SELECT DISTINCT ON (object_pk)
           object_pk, time, ST_X(geom) AS lon, ST_Y(geom) AS lat, alt_m, heading_deg, speed_mps
      FROM telemetry.position
     WHERE tenant_id = :tenant AND object_type = :object_type
       AND time >= :since AND time <= :now
     ORDER BY object_pk, time DESC
     LIMIT :limit
    """
)


@router.get(
    "/{object_type}/latest",
    response_model=LatestPositionsOut,
    summary="The latest position of every object of a type",
    description=(
        "For each object of the type that reported a position in the last `within_s` seconds, "
        "its newest one, by primary key. Objects silent for longer are left out. Served for "
        "object types that declare a geopoint property; that property's markings decide who "
        "may read them."
    ),
)
def latest_positions(
    request: Request,
    object_type: str,
    within_s: Annotated[int, Query(ge=1, le=86_400)] = 600,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 5_000,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
) -> LatestPositionsOut:
    definition = markings.require_type(principal, registry.get_object_type(session, object_type))
    if not any(
        p.data_type == PropertyDataType.GEOPOINT and markings.visible_property(principal, definition, p)
        for p in definition.properties
    ):
        raise NotFound(f"{object_type} has no positions")
    telemetry = request.app.state.telemetry_engine
    if telemetry is None:
        raise TelemetryUnavailable("no telemetry store is configured (S2_TELEMETRY_DATABASE_URL)")

    now = datetime.now(UTC)
    parameters = {
        "tenant": principal.tenant_id,
        "object_type": object_type,
        "since": now - timedelta(seconds=within_s),
        "now": now,
        "limit": limit,
    }
    with telemetry.connect() as connection:
        rows = connection.execute(_LATEST, parameters).all()
    return LatestPositionsOut(
        object_type=object_type,
        as_of=now,
        positions=[
            LatestPosition(
                primary_key=row.object_pk,
                time=row.time,
                lon=row.lon,
                lat=row.lat,
                alt_m=row.alt_m,
                heading_deg=row.heading_deg,
                speed_mps=row.speed_mps,
            )
            for row in rows
        ],
    )
