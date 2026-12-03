"""s2-codegen: packs in, typed clients out, and the clients hold S2 to the packs."""

from __future__ import annotations

import datetime as dt
import decimal
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from s2_codegen import cli, python, typescript
from s2_codegen.model import PackError, load, snake

ROOT = Path(__file__).resolve().parents[3]
S2_PACKS = [ROOT / "ontologies/core-fleet/pack.yaml", ROOT / "ontologies/energy-grid/pack.yaml"]

PACK = """
name: test-fleet
version: 1.2.3
object_types:
  - api_name: Drone
    display_name: Drone
    description: A test drone.
    properties:
      - {api_name: droneId, display_name: ID, data_type: string, is_primary_key: true}
      - {api_name: callSign, display_name: Call sign, data_type: string, is_required: true}
      - api_name: status
        display_name: Status
        data_type: string
        is_required: true
        constraints: {enum: [READY, GROUNDED]}
      - {api_name: serviceDue, display_name: Service due, data_type: date}
      - {api_name: lastSeen, display_name: Last seen, data_type: timestamp}
      - {api_name: massKg, display_name: Mass, data_type: decimal, unit: kg}
      - {api_name: tags, display_name: Tags, data_type: string, is_array: true}
      - {api_name: position, display_name: Position, data_type: geopoint}
      - {api_name: secret, display_name: Secret, data_type: string, is_required: true, markings: [internal]}
      - {api_name: class, display_name: Class, data_type: integer}
      - {api_name: batteryVoltage, display_name: Battery, data_type: timeseries, unit: V,
         binding: {metric: battery_voltage}}
  - api_name: Mission
    display_name: Mission
    properties:
      - {api_name: missionId, display_name: ID, data_type: string, is_primary_key: true}
link_types:
  - {api_name: assignedTo, display_name: assigned to, reverse_api_name: assignedDrones,
     reverse_display_name: assigned drones, source_object_type: Drone, target_object_type: Mission,
     cardinality: many_to_one}
action_types:
  - api_name: groundDrone
    display_name: Ground drone
    target_object_type: Drone
    parameters:
      type: object
      required: [droneId, reason]
      properties:
        droneId: {type: string}
        reason: {type: string}
        severity: {type: string, enum: [low, high]}
        until: {type: string}
    edits:
      - {op: modify_object, object_type: Drone, target: "{{ params.droneId }}", assign: {status: GROUNDED}}
    requires_approval: true
    agent_access: propose
"""


def _pack(tmp_path: Path, text: str = PACK, name: str = "pack.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def _module(tmp_path: Path, source: str, name: str = "client_under_test") -> Any:
    path = tmp_path / f"{name}.py"
    path.write_text(source)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is built
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, path: str, **kw: Any) -> Any:
        self.calls.append((method, path, kw))
        return self.replies.pop(0) if self.replies else None


def wire_drone(**props: Any) -> dict[str, Any]:
    base = {"droneId": "D-1", "callSign": "Kestrel", "status": "READY", "secret": "s"}
    return {
        "object_type": "Drone",
        "primary_key": "D-1",
        "properties": {**base, **props},
        "version": 3,
        "created_at": "2026-12-01T10:00:00Z",
        "updated_at": "2026-12-02T10:00:00+00:00",
    }


EXECUTION = {
    "id": "8a1c",
    "action": "groundDrone",
    "action_type_version": 1,
    "status": "pending_approval",
    "parameters": {},
    "actor_type": "agent",
    "actor_id": "u1",
    "approved_by": None,
    "policy_decision_id": None,
    "error": None,
    "created_at": "2026-12-03T09:00:00Z",
    "completed_at": None,
    "writebacks": [],
}


@pytest.fixture
def client(tmp_path: Path) -> Any:
    return _module(tmp_path, python.generate(load([_pack(tmp_path)])))


# ----------------------------------------------------------------- packs


def test_requires_must_come_first(tmp_path: Path) -> None:
    child = _pack(tmp_path, "name: child\nversion: '1'\nrequires: [core-fleet]\n", "child.yaml")
    with pytest.raises(PackError, match="requires core-fleet"):
        load([child])
    load([S2_PACKS[0], child])


def test_link_to_an_unknown_type_is_refused(tmp_path: Path) -> None:
    text = PACK.replace("target_object_type: Mission", "target_object_type: Hangar")
    with pytest.raises(PackError, match="names Hangar"):
        load([_pack(tmp_path, text)])


def test_names_that_would_collide_are_refused(tmp_path: Path) -> None:
    # A reverse link named `get` would hide MissionObjects.get.
    clash = PACK.replace("reverse_api_name: assignedDrones", "reverse_api_name: get")
    with pytest.raises(PackError, match="would both be called 'get'"):
        python.generate(load([_pack(tmp_path, clash, "clash.yaml")]))
    # Two properties that differ only in case become the same Python name.
    twin = PACK.replace(
        "      - {api_name: class,",
        "      - {api_name: callSIGN, display_name: X, data_type: string}\n      - {api_name: class,",
    )
    with pytest.raises(PackError, match="would both be called 'call_sign'"):
        python.generate(load([_pack(tmp_path, twin, "twin.yaml")]))


def test_snake_case() -> None:
    assert snake("droneId") == "drone_id"
    assert snake("HILSRun") == "hils_run"
    assert snake("class") == "class_"
    assert snake("type") == "type_"  # a soft keyword


# ----------------------------------------------------------------- Python: reads


def test_get_decodes_typed_values(client: Any) -> None:
    t = FakeTransport(
        wire_drone(
            serviceDue="2027-01-31",
            lastSeen="2026-12-03T08:00:00Z",
            massKg="2.35",
            tags=["thermal", "lidar"],
            position={"type": "Point", "coordinates": [77.59, 12.97, 920.0]},
            **{"class": 2},
        )
    )
    drone = client.Ontology(t).drone.get("D-1")
    assert t.calls == [("GET", "/v1/objects/Drone/D-1", {})]
    assert drone.drone_id == "D-1" and drone.status == "READY"
    assert drone.service_due == dt.date(2027, 1, 31)
    assert drone.last_seen == dt.datetime(2026, 12, 3, 8, tzinfo=dt.UTC)
    assert drone.mass_kg == decimal.Decimal("2.35")
    assert drone.tags == ["thermal", "lidar"]
    assert drone.position == client.GeoPoint(77.59, 12.97, 920.0)
    assert drone.class_ == 2
    assert drone.meta.version == 3


def test_a_marked_property_may_be_absent(client: Any) -> None:
    wire = wire_drone()
    del wire["properties"]["secret"]
    assert client.Ontology(FakeTransport(wire)).drone.get("D-1").secret is None


def test_drift_is_caught(client: Any) -> None:
    onto = client.Ontology
    with pytest.raises(client.ContractError, match=r"status: expected one of \['READY', 'GROUNDED'\]"):
        onto(FakeTransport(wire_drone(status="LOST"))).drone.get("D-1")
    missing = wire_drone()
    del missing["properties"]["callSign"]
    with pytest.raises(client.ContractError, match="callSign: required"):
        onto(FakeTransport(missing)).drone.get("D-1")
    with pytest.raises(client.ContractError, match="expected a Drone object"):
        onto(FakeTransport({**wire_drone(), "object_type": "Mission"})).drone.get("D-1")
    with pytest.raises(client.ContractError, match="expected an ISO 8601 date"):
        onto(FakeTransport(wire_drone(serviceDue="soon"))).drone.get("D-1")


def test_new_properties_from_a_newer_server_are_ignored(client: Any) -> None:
    drone = client.Ontology(FakeTransport(wire_drone(paintColour="red"))).drone.get("D-1")
    assert drone.call_sign == "Kestrel"


def test_iter_all_pages_by_primary_key(client: Any) -> None:
    t = FakeTransport(
        [
            wire_drone(),
            {**wire_drone(), "primary_key": "D-2"}
            | {"properties": {**wire_drone()["properties"], "droneId": "D-2"}},
        ],
        [],
    )
    drones = list(client.Ontology(t).drone.iter_all(page_size=2))
    assert [d.drone_id for d in drones] == ["D-1", "D-2"]
    assert t.calls[1][2] == {"query": {"limit": 2, "after": "D-2"}}


def test_links_and_series(client: Any) -> None:
    mission = {
        "object_type": "Mission",
        "primary_key": "M-1",
        "properties": {"missionId": "M-1"},
        "version": 1,
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z",
    }
    series = {
        "object_type": "Drone",
        "primary_key": "D-1",
        "property": "batteryVoltage",
        "metric": "battery_voltage",
        "unit": "V",
        "points": [{"time": "2026-12-03T08:00:00Z", "value": 24.1}],
    }
    t = FakeTransport([mission], [wire_drone()], None, series)
    onto = client.Ontology(t)
    assert onto.drone.assigned_to("D-1")[0].mission_id == "M-1"
    assert onto.mission.assigned_drones("M-1")[0].drone_id == "D-1"
    onto.drone.link_assigned_to("D/1", "M-1")
    reading = onto.drone.battery_voltage("D-1", start=dt.datetime(2026, 12, 3, tzinfo=dt.UTC))
    assert reading.points[0].value == 24.1
    assert t.calls[2] == (
        "POST",
        "/v1/objects/Drone/D%2F1/links/assignedTo",
        {"body": {"target_primary_key": "M-1"}},
    )
    assert t.calls[3][2]["query"]["start"] == "2026-12-03T00:00:00+00:00"


# ----------------------------------------------------------------- Python: writes


def test_put_sends_properties_without_the_key(client: Any) -> None:
    t = FakeTransport(wire_drone())
    drone = client.Drone(
        drone_id="D-1",
        call_sign="Kestrel",
        status="READY",
        secret="s",
        service_due=dt.date(2027, 1, 31),
        position=client.GeoPoint(77.5, 12.9),
    )
    client.Ontology(t).drone.create(drone, provenance=client.Provenance("assets.drone", "42"))
    method, path, kw = t.calls[0]
    assert (method, path, kw["headers"]) == ("PUT", "/v1/objects/Drone/D-1", {"If-None-Match": "*"})
    assert kw["body"]["properties"] == {
        "callSign": "Kestrel",
        "status": "READY",
        "serviceDue": "2027-01-31",
        "secret": "s",
        "position": {"type": "Point", "coordinates": [77.5, 12.9]},
    }
    assert kw["body"]["provenance"] == {"dataset": "assets.drone", "snapshot_id": "42", "branch": "main"}


def test_patch_sends_only_what_was_given_and_none_clears(client: Any) -> None:
    t = FakeTransport(wire_drone())
    client.Ontology(t).drone.patch("D-1", status="GROUNDED", mass_kg=None)
    assert t.calls[0][2]["body"] == {"properties": {"status": "GROUNDED", "massKg": None}}


# ----------------------------------------------------------------- Python: actions


def test_actions_are_typed_and_carry_rationale_and_idempotency_key(client: Any) -> None:
    t = FakeTransport(EXECUTION)
    ex = client.Ontology(t).actions.ground_drone(
        drone_id="D-1", reason="actuator health low", rationale="triage", idempotency_key="trace-1"
    )
    assert ex.pending and ex.status == "pending_approval"
    assert t.calls == [
        (
            "POST",
            "/v1/actions/groundDrone/apply",
            {
                "body": {
                    "parameters": {"droneId": "D-1", "reason": "actuator health low"},
                    "rationale": "triage",
                },
                "headers": {"Idempotency-Key": "trace-1"},
            },
        )
    ]


def test_action_arguments_are_keyword_only_and_required_ones_required(client: Any) -> None:
    actions = client.Ontology(FakeTransport()).actions
    with pytest.raises(TypeError):
        actions.ground_drone("D-1", "reason")
    with pytest.raises(TypeError):
        actions.ground_drone(drone_id="D-1")


def test_http_errors_carry_policy_reasons(client: Any) -> None:
    raw = json.dumps({"detail": {"message": "refused by policy", "reasons": ["drone is airborne"]}})
    e = client._http_error(403, raw)
    assert (e.status, e.message, e.reasons) == (403, "refused by policy", ["drone is airborne"])


# ----------------------------------------------------------------- S2's own packs


def test_s2_packs_generate_clients_that_load(tmp_path: Path) -> None:
    onto = load(S2_PACKS)
    module = _module(tmp_path, python.generate(onto), "s2_packs_client")
    assert {p.name: p.version for p in onto.packs} == module.PACKS
    assert hasattr(module.Ontology(FakeTransport()).actions, "propose_grounding")
    assert "export function createOntology" in typescript.generate(onto)


def test_generation_is_deterministic() -> None:
    assert python.generate(load(S2_PACKS)) == python.generate(load(S2_PACKS))


def test_committed_typescript_client_is_up_to_date() -> None:
    args = [
        "typescript",
        *[a for p in S2_PACKS for a in ("--pack", str(p))],
        "-o",
        str(ROOT / "apps/workshop-ui/src/lib/ontology.gen.ts"),
        "--check",
    ]
    assert cli.main(args) == 0, "run `make codegen` and commit the result"


def test_check_reports_a_stale_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "client.py"
    out.write_text("# old\n")
    assert cli.main(["python", "--pack", str(_pack(tmp_path)), "-o", str(out), "--check"]) == 1
    assert "Regenerate it" in capsys.readouterr().err
    assert cli.main(["python", "--pack", str(_pack(tmp_path)), "-o", str(out)]) == 0
    assert cli.main(["python", "--pack", str(_pack(tmp_path)), "-o", str(out), "--check"]) == 0


# ----------------------------------------------------------------- Python: plans and checks


def test_plan_returns_the_request_without_sending_it(client: Any) -> None:
    req = client.plan(
        lambda o: o.actions.ground_drone(drone_id="D-1", reason="rotor check", idempotency_key="k1")
    )
    assert (req.method, req.path, req.idempotency_key) == ("POST", "/v1/actions/groundDrone/apply", "k1")
    assert req.body == {"parameters": {"droneId": "D-1", "reason": "rotor check"}}
    create = client.plan(
        lambda o: o.drone.create(client.Drone(drone_id="D-1", call_sign="K", status="READY"))
    )
    assert (create.method, create.path, create.headers) == (
        "PUT",
        "/v1/objects/Drone/D-1",
        {"If-None-Match": "*"},
    )


def test_plan_checks_arguments_like_a_real_call(client: Any) -> None:
    with pytest.raises(TypeError):
        client.plan(lambda o: o.actions.ground_drone(drone_id="D-1", reson="typo"))
    with pytest.raises(ValueError, match=r"groundDrone.severity: 'medium' is not one of \['low', 'high'\]"):
        client.plan(lambda o: o.actions.ground_drone(drone_id="D-1", reason="r", severity="medium"))
    with pytest.raises(ValueError, match="plan\\(\\): the call sent no request"):
        client.plan(lambda o: None)


def test_writes_refuse_values_outside_an_enum(client: Any) -> None:
    with pytest.raises(ValueError, match=r"Drone\.status: 'LOST'"):
        client.Ontology(FakeTransport()).drone.patch("D-1", status="LOST")
    with pytest.raises(ValueError, match=r"Drone\.status"):
        client.Drone(drone_id="D-1", call_sign="K", status="LOST").to_properties()
    # None clears a property; it is not a value to check.
    t = FakeTransport(wire_drone())
    client.Ontology(t).drone.patch("D-1", status=None)
    assert t.calls[0][2]["body"] == {"properties": {"status": None}}


def test_a_timestamp_string_is_sent_as_given(client: Any) -> None:
    # Re-sending a document must change nothing, so a string is not re-formatted.
    t = FakeTransport(wire_drone())
    client.Ontology(t).drone.patch("D-1", last_seen="2026-12-03T08:00:00Z", service_due=dt.date(2027, 1, 31))
    assert t.calls[0][2]["body"]["properties"] == {
        "lastSeen": "2026-12-03T08:00:00Z",
        "serviceDue": "2027-01-31",
    }
