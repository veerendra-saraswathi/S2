"""The operations map's live layer: the latest position of every object of a type."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from s2_common.auth import TokenVerifier
from s2_common.opa import OpaClient
from s2_ontology.app import create_app

from .conftest import Auth, _settings, load_pack


@pytest.fixture(scope="module")
def telemetry(owner_engine: Engine) -> Engine:
    """A position table in the test database (TimescaleDB is not needed to read it)."""
    with owner_engine.begin() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS telemetry"))
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS telemetry.position (time timestamptz NOT NULL, "
                "tenant_id uuid NOT NULL, object_type text NOT NULL, object_pk text NOT NULL, "
                "geom geometry(Point, 4326) NOT NULL, alt_m real, heading_deg real, speed_mps real, "
                "source text NOT NULL DEFAULT 'test', ingested_at timestamptz NOT NULL DEFAULT now(), "
                "PRIMARY KEY (tenant_id, object_type, object_pk, time))"
            )
        )
    return owner_engine


@pytest.fixture(scope="module")
def tclient(
    database: dict[str, str], opa_url: str, verifier: TokenVerifier, telemetry: Engine
) -> Iterator[TestClient]:
    settings = _settings(database, opa_url).model_copy(update={"telemetry_database_url": database["owner"]})
    app = create_app(settings, verifier=verifier, opa=OpaClient(opa_url))
    with TestClient(app) as client:
        yield client


@pytest.fixture
def fleet(tclient: TestClient, auth: Auth) -> None:
    admin = auth("ontology-admin", "marking:internal")
    applied = tclient.post("/v1/ontology/packs:apply", json=load_pack("core-fleet"), headers=admin)
    assert applied.status_code == 200


def fix(
    telemetry: Engine, tenant: uuid.UUID, key: str, lon: float, lat: float, age_s: float, alt_m: float = 50
) -> None:
    with telemetry.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO telemetry.position "
                "(time, tenant_id, object_type, object_pk, geom, alt_m, heading_deg, speed_mps) "
                "VALUES (:t, :tenant, 'CommercialDrone', :key, "
                "ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), :alt, 90, 12)"
            ),
            {
                "t": dt.datetime.now(dt.UTC) - dt.timedelta(seconds=age_s),
                "tenant": tenant,
                "key": key,
                "lon": lon,
                "lat": lat,
                "alt": alt_m,
            },
        )


URL = "/v1/positions/CommercialDrone/latest"


def test_the_newest_fix_of_each_object(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    fix(telemetry, tenant, "DRN-1", 78.30, 17.40, age_s=30)
    fix(telemetry, tenant, "DRN-1", 78.31, 17.41, age_s=2, alt_m=80)
    fix(telemetry, tenant, "DRN-2", 78.35, 17.45, age_s=10)

    response = tclient.get(URL, headers=auth("viewer"))
    assert response.status_code == 200
    body = response.json()
    assert body["object_type"] == "CommercialDrone"
    by_key = {p["primary_key"]: p for p in body["positions"]}
    assert set(by_key) == {"DRN-1", "DRN-2"}
    assert (by_key["DRN-1"]["lon"], by_key["DRN-1"]["lat"]) == pytest.approx((78.31, 17.41))
    assert by_key["DRN-1"]["alt_m"] == pytest.approx(80)
    assert by_key["DRN-1"]["heading_deg"] == pytest.approx(90)
    # as_of is the server's clock, and no fix is newer than it.
    as_of = dt.datetime.fromisoformat(body["as_of"])
    assert all(dt.datetime.fromisoformat(p["time"]) <= as_of for p in body["positions"])


def test_objects_silent_longer_than_the_window_are_left_out(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    fix(telemetry, tenant, "DRN-OLD", 78.30, 17.40, age_s=900)
    fix(telemetry, tenant, "DRN-NEW", 78.30, 17.40, age_s=5)

    keys = {p["primary_key"] for p in tclient.get(URL, headers=auth("viewer")).json()["positions"]}
    assert keys == {"DRN-NEW"}  # default window: 600 s
    wide = tclient.get(URL, params={"within_s": 3600}, headers=auth("viewer")).json()["positions"]
    assert {p["primary_key"] for p in wide} == {"DRN-OLD", "DRN-NEW"}


def test_another_tenant_sees_none_of_them(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    fix(telemetry, tenant, "DRN-1", 78.30, 17.40, age_s=5)
    other = uuid.uuid4()
    theirs = auth("ontology-admin", "viewer", tenant_id=other)
    applied = tclient.post("/v1/ontology/packs:apply", json=load_pack("core-fleet"), headers=theirs)
    assert applied.status_code == 200
    assert tclient.get(URL, headers=theirs).json()["positions"] == []


def test_types_without_positions_and_unknown_types(tclient: TestClient, auth: Auth, fleet: None) -> None:
    viewer = auth("viewer")
    assert tclient.get("/v1/positions/WorkOrder/latest", headers=viewer).status_code == 404
    assert tclient.get("/v1/positions/NoSuchType/latest", headers=viewer).status_code == 404


def test_the_window_is_bounded(tclient: TestClient, auth: Auth, fleet: None) -> None:
    viewer = auth("viewer")
    assert tclient.get(URL, params={"within_s": 0}, headers=viewer).status_code == 422
    assert tclient.get(URL, params={"within_s": 86_401}, headers=viewer).status_code == 422


def test_without_a_telemetry_store(client: TestClient, auth: Auth, ontology: None) -> None:
    assert client.get(URL, headers=auth("viewer")).status_code == 503


def test_unauthenticated(tclient: TestClient) -> None:
    assert tclient.get(URL).status_code == 401
