"""`policy_context` series: a policy judges on S2's own telemetry, not on figures it is given."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from s2_common.auth import TokenVerifier
from s2_ontology.app import create_app
from s2_ontology.domain import actions

from .conftest import Auth, _settings
from .test_policy_context import RecordingOpa

T0 = dt.datetime(2026, 12, 2, 10, 0, tzinfo=dt.UTC)


def at(seconds: float) -> str:
    return (T0 + dt.timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def telemetry(owner_engine: Engine) -> Engine:
    """A telemetry table in the test database (TimescaleDB is not needed to read it)."""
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
def recorded(
    database: dict[str, str], opa_url: str, verifier: TokenVerifier, telemetry: Engine
) -> Iterator[tuple[TestClient, RecordingOpa]]:
    opa = RecordingOpa(opa_url)
    settings = _settings(database, opa_url).model_copy(update={"telemetry_database_url": database["owner"]})
    with TestClient(create_app(settings, verifier=verifier, opa=opa)) as test_client:
        yield test_client, opa


def window(start: str, end: str, **extra: Any) -> dict[str, Any]:
    return {"property": "height", "start": start, "end": end, **extra}


PACK: dict[str, Any] = {
    "name": "series-probe",
    "version": "0.1.0",
    "object_types": [
        {
            "api_name": "Probe",
            "display_name": "Probe",
            "properties": [
                {"api_name": "probeId", "display_name": "Id", "data_type": "string", "is_primary_key": True},
                {"api_name": "note", "display_name": "Note", "data_type": "string"},
                {
                    "api_name": "height",
                    "display_name": "H",
                    "data_type": "timeseries",
                    "binding": {"metric": "h_m"},
                },
            ],
        }
    ],
    "action_types": [
        {
            "api_name": "noteProbe",
            "display_name": "Note probe",
            "target_object_type": "Probe",
            "parameters": {
                "type": "object",
                "required": ["probeId", "from", "to"],
                "properties": {
                    "probeId": {"type": "string"},
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                },
            },
            "edits": [
                {
                    "op": "modify_object",
                    "object_type": "Probe",
                    "target": "{{ params.probeId }}",
                    "assign": {"note": "seen"},
                }
            ],
            "policy_context": {
                "probe": {
                    "object_type": "Probe",
                    "key": "{{ params.probeId }}",
                    "series": {
                        "during": window("{{ params.from }}", "{{ params.to }}", above=1.0),
                        "before": window(
                            "{{ params.from }}", "{{ params.from }}", start_offset_s=-60, above=1.0
                        ),
                        "plain": window("{{ params.from }}", "{{ params.to }}"),
                    },
                }
            },
        }
    ],
}


def readings(telemetry: Engine, tenant: uuid.UUID, key: str, points: list[tuple[float, float]]) -> None:
    with telemetry.begin() as connection:
        for seconds, value in points:
            connection.execute(
                text(
                    "INSERT INTO telemetry.reading (time, tenant_id, object_type, object_pk, metric, value)"
                    " VALUES (:t, :tenant, 'Probe', :key, 'h_m', :v)"
                ),
                {"t": T0 + dt.timedelta(seconds=seconds), "tenant": tenant, "key": key, "v": value},
            )


def seen(client: TestClient, opa: RecordingOpa, auth: Auth, params: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        "/v1/actions/noteProbe/apply", json={"parameters": params}, headers=auth("operator")
    )
    assert response.status_code == 200, response.text
    return opa.inputs[-1]["context"]["probe"]["series"]


def test_the_policy_sees_s2s_summary_of_the_window(
    recorded: tuple[TestClient, RecordingOpa], auth: Auth, telemetry: Engine, tenant: uuid.UUID
) -> None:
    client, opa = recorded
    admin = auth("ontology-admin")
    assert client.post("/v1/ontology/packs:apply", json=PACK, headers=admin).status_code == 200
    assert (
        client.put("/v1/objects/Probe/P1", json={"properties": {"note": "-"}}, headers=admin).status_code
        == 200
    )
    # On the ground, up for 30 s (to 42.5 m), down again; and a point outside the window.
    readings(
        telemetry,
        tenant,
        "P1",
        [(-30, 0.2), (0, 0.5), (10, 3.0), (20, 42.5), (40, 2.0), (50, 0.4), (500, 99.0)],
    )

    series = seen(client, opa, auth, {"probeId": "P1", "from": at(0), "to": at(60)})
    assert series["during"] == {
        "property": "height",
        "start": "2026-12-02T10:00:00.000000Z",
        "end": "2026-12-02T10:01:00.000000Z",
        "count": 5,
        "min": 0.4,
        "max": 42.5,
        "first_at": "2026-12-02T10:00:00.000000Z",
        "last_at": "2026-12-02T10:00:50.000000Z",
        "max_gap_s": 20.0,  # from 20 s to 40 s
        "lead_gap_s": 0.0,
        "tail_gap_s": 10.0,
        "above": {
            "threshold": 1.0,
            "count": 3,
            "first_at": "2026-12-02T10:00:10.000000Z",
            "last_at": "2026-12-02T10:00:40.000000Z",
        },
    }
    assert series["before"]["count"] == 1 and series["before"]["above"]["count"] == 0
    assert series["before"]["start"] == "2026-12-02T09:59:00.000000Z"
    # 60 s before, one reading at -30 s: 30 s without one at either end.
    assert (series["before"]["lead_gap_s"], series["before"]["tail_gap_s"]) == (30.0, 30.0)
    assert "above" not in series["plain"]

    # Another tenant's readings, and another object's, are not counted.
    readings(telemetry, uuid.uuid4(), "P1", [(30, 500.0)])
    readings(telemetry, tenant, "P2", [(30, 500.0)])
    assert seen(client, opa, auth, {"probeId": "P1", "from": at(0), "to": at(60)})["during"]["max"] == 42.5


def test_a_window_without_readings_is_one_gap(
    recorded: tuple[TestClient, RecordingOpa], auth: Auth, telemetry: Engine, tenant: uuid.UUID
) -> None:
    """Nothing above the threshold is not the same as staying below it: the gaps say which."""
    client, opa = recorded
    admin = auth("ontology-admin")
    assert client.post("/v1/ontology/packs:apply", json=PACK, headers=admin).status_code == 200
    client.put("/v1/objects/Probe/P5", json={"properties": {"note": "-"}}, headers=admin)
    readings(telemetry, tenant, "P5", [(0, 0.2), (1, 0.3), (2.5, 0.2), (100, 0.1)])

    series = seen(client, opa, auth, {"probeId": "P5", "from": at(10), "to": at(70)})
    during = series["during"]
    assert during["count"] == 0 and during["above"]["count"] == 0
    assert (during["max_gap_s"], during["lead_gap_s"], during["tail_gap_s"]) == (60.0, 60.0, 60.0)

    series = seen(client, opa, auth, {"probeId": "P5", "from": at(0), "to": at(3)})
    during = series["during"]
    assert (during["max_gap_s"], during["lead_gap_s"], during["tail_gap_s"]) == (1.5, 0.0, 0.5)


def test_an_unreadable_or_backwards_or_huge_window_is_unknown(
    recorded: tuple[TestClient, RecordingOpa], auth: Auth
) -> None:
    client, opa = recorded
    admin = auth("ontology-admin")
    assert client.post("/v1/ontology/packs:apply", json=PACK, headers=admin).status_code == 200
    client.put("/v1/objects/Probe/P3", json={"properties": {"note": "-"}}, headers=admin)
    for start, end in (
        ("not a time", at(60)),
        (at(60), at(0)),
        ("2026-12-02T10:00:00", at(60)),  # no zone: ambiguous
        (at(0), at(actions.SERIES_WINDOW_LIMIT_S + 1)),
    ):
        series = seen(client, opa, auth, {"probeId": "P3", "from": start, "to": end})
        assert series["during"] is None, (start, end)


def test_without_a_telemetry_store_the_summary_is_unknown(
    client: TestClient, auth: Auth, opa_url: str
) -> None:
    admin = auth("ontology-admin")
    assert client.post("/v1/ontology/packs:apply", json=PACK, headers=admin).status_code == 200
    client.put("/v1/objects/Probe/P4", json={"properties": {"note": "-"}}, headers=admin)
    response = client.post(
        "/v1/actions/noteProbe/apply",
        json={"parameters": {"probeId": "P4", "from": at(0), "to": at(60)}},
        headers=auth("operator"),
    )
    assert response.status_code == 200, response.text  # the standard policy does not look


def test_a_series_must_name_a_time_series(client: TestClient, auth: Auth) -> None:
    bad = {**PACK, "name": "series-bad"}
    bad["action_types"] = [
        {
            **PACK["action_types"][0],
            "api_name": "badProbe",
            "policy_context": {
                "probe": {
                    "object_type": "Probe",
                    "key": "{{ params.probeId }}",
                    "series": {"x": window("{{ params.from }}", "{{ params.to }}") | {"property": "note"}},
                }
            },
        }
    ]
    bad["object_types"] = PACK["object_types"]
    response = client.post("/v1/ontology/packs:apply", json=bad, headers=auth("ontology-admin"))
    assert response.status_code == 422 and "not a time series of Probe" in response.text
