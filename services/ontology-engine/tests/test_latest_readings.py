"""The newest reading of a time-series property for every object of a type."""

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
    """A reading table in the test database (TimescaleDB is not needed to read it)."""
    with owner_engine.begin() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS telemetry"))
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS telemetry.reading (time timestamptz NOT NULL, "
                "tenant_id uuid NOT NULL, object_type text NOT NULL, object_pk text NOT NULL, "
                "metric text NOT NULL, value double precision, value_text text, "
                "source text NOT NULL DEFAULT 'test', "
                "PRIMARY KEY (tenant_id, object_type, object_pk, metric, time))"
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


def reading(
    telemetry: Engine, tenant: uuid.UUID, key: str, metric: str, value: float | None, age_s: float
) -> None:
    with telemetry.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO telemetry.reading (time, tenant_id, object_type, object_pk, metric, value) "
                "VALUES (:t, :tenant, 'CommercialDrone', :key, :metric, :value)"
            ),
            {
                "t": dt.datetime.now(dt.UTC) - dt.timedelta(seconds=age_s),
                "tenant": tenant,
                "key": key,
                "metric": metric,
                "value": value,
            },
        )


URL = "/v1/timeseries/CommercialDrone/relativeAltitude/latest"


def test_the_newest_reading_of_each_object(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    reading(telemetry, tenant, "DRN-1", "rel_alt_m", 40, age_s=30)
    reading(telemetry, tenant, "DRN-1", "rel_alt_m", 72.5, age_s=2)
    reading(telemetry, tenant, "DRN-1", "battery_voltage", 15.1, age_s=1)  # another metric
    reading(telemetry, tenant, "DRN-2", "rel_alt_m", 55, age_s=10)

    response = tclient.get(URL, headers=auth("viewer"))
    assert response.status_code == 200
    body = response.json()
    assert (body["object_type"], body["property"], body["metric"], body["unit"]) == (
        "CommercialDrone",
        "relativeAltitude",
        "rel_alt_m",
        "m",
    )
    by_key = {r["primary_key"]: r["value"] for r in body["readings"]}
    assert by_key == pytest.approx({"DRN-1": 72.5, "DRN-2": 55})
    as_of = dt.datetime.fromisoformat(body["as_of"])
    assert all(dt.datetime.fromisoformat(r["time"]) <= as_of for r in body["readings"])


def test_a_reading_without_a_value_does_not_count(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    reading(telemetry, tenant, "DRN-TXT", "rel_alt_m", 61, age_s=8)
    reading(telemetry, tenant, "DRN-TXT", "rel_alt_m", None, age_s=1)
    readings = tclient.get(URL, headers=auth("viewer")).json()["readings"]
    by_key = {r["primary_key"]: r["value"] for r in readings}
    assert by_key["DRN-TXT"] == pytest.approx(61)


def test_objects_silent_longer_than_the_window_are_left_out(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    reading(telemetry, tenant, "DRN-OLD", "rel_alt_m", 30, age_s=900)
    reading(telemetry, tenant, "DRN-NEW", "rel_alt_m", 30, age_s=5)
    keys = {r["primary_key"] for r in tclient.get(URL, headers=auth("viewer")).json()["readings"]}
    assert "DRN-NEW" in keys and "DRN-OLD" not in keys  # default window: 600 s
    wide = tclient.get(URL, params={"within_s": 3600}, headers=auth("viewer")).json()["readings"]
    assert {"DRN-OLD", "DRN-NEW"} <= {r["primary_key"] for r in wide}


def test_another_tenant_sees_none_of_them(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    reading(telemetry, tenant, "DRN-1", "rel_alt_m", 50, age_s=5)
    other = uuid.uuid4()
    theirs = auth("ontology-admin", "viewer", tenant_id=other)
    applied = tclient.post("/v1/ontology/packs:apply", json=load_pack("core-fleet"), headers=theirs)
    assert applied.status_code == 200
    assert tclient.get(URL, headers=theirs).json()["readings"] == []


def test_a_marked_property_is_hidden_without_the_marking(
    tclient: TestClient, auth: Auth, fleet: None, telemetry: Engine, tenant: uuid.UUID
) -> None:
    reading(telemetry, tenant, "DRN-1", "actuator_health", 0.97, age_s=3)
    marked = "/v1/timeseries/CommercialDrone/actuatorHealth/latest"
    hidden = tclient.get(marked, headers=auth("viewer"))
    absent = tclient.get("/v1/timeseries/CommercialDrone/nothing/latest", headers=auth("viewer"))
    assert hidden.status_code == absent.status_code == 404
    # The same answer as for a property that does not exist, bar its name.
    assert str(hidden.json()).replace("actuatorHealth", "X") == str(absent.json()).replace("nothing", "X")
    cleared = tclient.get(marked, headers=auth("viewer", "marking:internal"))
    assert cleared.status_code == 200
    assert {r["primary_key"]: r["value"] for r in cleared.json()["readings"]}["DRN-1"] == pytest.approx(0.97)


def test_properties_that_are_not_time_series_and_unknown_types(
    tclient: TestClient, auth: Auth, fleet: None
) -> None:
    viewer = auth("viewer")
    assert tclient.get("/v1/timeseries/CommercialDrone/position/latest", headers=viewer).status_code == 404
    assert tclient.get("/v1/timeseries/NoSuchType/relativeAltitude/latest", headers=viewer).status_code == 404


def test_the_window_is_bounded(tclient: TestClient, auth: Auth, fleet: None) -> None:
    viewer = auth("viewer")
    assert tclient.get(URL, params={"within_s": 0}, headers=viewer).status_code == 422
    assert tclient.get(URL, params={"within_s": 86_401}, headers=viewer).status_code == 422


def test_without_a_telemetry_store(client: TestClient, auth: Auth, ontology: None) -> None:
    assert client.get(URL, headers=auth("viewer")).status_code == 503


def test_unauthenticated(tclient: TestClient) -> None:
    assert tclient.get(URL).status_code == 401
