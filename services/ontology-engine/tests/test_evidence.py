"""What an evidence bundle relies on: every decision's input is kept and cited, and an
audit entry's hash can be re-computed outside the database."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from s2_common.audit_hash import entry_hash, jsonb_text

from .conftest import Auth

GROUND = "/v1/actions/groundDrone/apply"
RETURN = "/v1/actions/returnDroneToService/apply"
AUDITOR = ("auditor", "marking:internal", "marking:pii")


def _audit(client: TestClient, auth: Auth) -> list[dict[str, Any]]:
    entries = client.get("/v1/audit", params={"limit": 1000}, headers=auth(*AUDITOR)).json()
    return sorted(entries, key=lambda e: e["seq"])


@pytest.mark.parametrize(
    "value",
    [
        {
            "b": 1,
            "a": 2,
            "aa": 3,
            "B": 4,
            "é": 5,
            "ab": [1, 2.5, -0.0001, 1e-07, 1e20, 3.0, 12345678901234567890],
        },
        {"text": 'quote " slash \\ tab \t newline \n bell \x07 del \x7f slash / ünïcode 🚁'},
        {"nested": {"list": [], "obj": {}, "null": None, "t": True, "f": False}},
        ["x", {"zz": 1, "z": 2}],
        "plain",
        0.1,
    ],
)
def test_jsonb_text_matches_postgres(owner_engine: Engine, value: Any) -> None:
    with owner_engine.connect() as conn:
        rendered = conn.execute(text("SELECT CAST(:v AS jsonb)::text"), {"v": json.dumps(value)}).scalar()
    assert jsonb_text(value) == rendered


def test_every_entry_rehashes_and_every_decision_cites_its_input(
    client: TestClient, auth: Auth, drone: str
) -> None:
    reason = 'hard landing: "rotor 3" \\ ünïcode\tcheck'
    assert (
        client.post(
            GROUND, json={"parameters": {"droneId": drone, "reason": reason}}, headers=auth("operator")
        ).status_code
        == 200
    )
    assert (
        client.post(
            GROUND, json={"parameters": {"droneId": drone, "reason": "looks wobbly"}}, headers=auth("viewer")
        ).status_code
        == 403
    )
    requested = client.post(RETURN, json={"parameters": {"droneId": drone}}, headers=auth("operator")).json()
    approved = client.post(f"/v1/action-executions/{requested['id']}/approve", headers=auth("approver"))
    assert approved.status_code == 200, approved.text

    entries = _audit(client, auth)
    assert entries, "no audit entries"
    for before, entry in zip([None, *entries], entries, strict=False):
        assert entry_hash(entry) == entry["entry_hash"], entry["seq"]
        if before is not None and entry["seq"] == before["seq"] + 1:
            assert entry["prev_hash"] == before["entry_hash"]

    decisions = [
        e for e in entries if e["event_type"] in {"action.executed", "action.denied", "action.requested"}
    ]
    assert [e["event_type"] for e in decisions] == [
        "action.executed",
        "action.denied",
        "action.requested",
        "action.executed",
    ]
    stages = []
    for entry in decisions:
        policy = entry["details"]["policy"]
        assert policy["path"] == "s2/actions/ground_drone" or policy["path"].startswith("s2/")
        got = client.get(f"/v1/audit/policy-inputs/{policy['input']}", headers=auth(*AUDITOR))
        assert got.status_code == 200, got.text
        assert hashlib.sha256(got.content).hexdigest() == policy["input"]
        doc = json.loads(got.content)["input"]
        assert doc["parameters"] == entry["details"]["parameters"]
        stages.append((doc["stage"], doc["actor"]["id"]))
    assert stages == [
        ("request", "user-operator"),
        ("request", "user-viewer"),
        ("request", "user-operator"),
        ("approval", "user-approver"),
    ]


PROBE: dict[str, Any] = {
    "name": "evidence-probe",
    "version": "0.1.0",
    "object_types": [
        {
            "api_name": "Pilot",
            "display_name": "Pilot",
            "properties": [
                {"api_name": "pilotId", "display_name": "Id", "data_type": "string", "is_primary_key": True},
                {"api_name": "name", "display_name": "Name", "data_type": "string", "markings": ["pii"]},
                {"api_name": "note", "display_name": "Note", "data_type": "string"},
            ],
        }
    ],
    "action_types": [
        {
            "api_name": "notePilot",
            "display_name": "Note on a pilot",
            "target_object_type": "Pilot",
            "parameters": {
                "type": "object",
                "required": ["pilotId", "note"],
                "properties": {"pilotId": {"type": "string"}, "note": {"type": "string"}},
            },
            "edits": [
                {
                    "op": "modify_object",
                    "object_type": "Pilot",
                    "target": "{{ params.pilotId }}",
                    "assign": {"note": "{{ params.note }}"},
                }
            ],
        }
    ],
}


def test_an_input_is_shown_only_to_those_cleared_for_all_of_it(client: TestClient, auth: Auth) -> None:
    admin = auth("ontology-admin", "marking:pii")
    assert client.post("/v1/ontology/packs:apply", json=PROBE, headers=admin).status_code == 200
    assert client.put(
        "/v1/objects/Pilot/P1", json={"properties": {"name": "A. Pilot"}}, headers=admin
    ).status_code in (200, 201)
    done = client.post(
        "/v1/actions/notePilot/apply",
        json={"parameters": {"pilotId": "P1", "note": "ok"}},
        headers=auth("operator"),
    )
    assert done.status_code == 200, done.text

    executed = next(e for e in _audit(client, auth) if e["event_type"] == "action.executed")
    url = f"/v1/audit/policy-inputs/{executed['details']['policy']['input']}"
    refused = client.get(url, headers=auth("auditor"))
    assert refused.status_code == 403
    assert refused.json()["detail"]["missing"] == ["marking:pii"]
    assert client.get(url, headers=auth("viewer", "marking:pii")).status_code == 403  # auditors only
    shown = client.get(url, headers=auth("auditor", "marking:pii"))
    assert shown.status_code == 200
    assert json.loads(shown.content)["input"]["target"]["properties"]["name"] == "A. Pilot"

    assert client.get("/v1/audit/policy-inputs/" + "0" * 64, headers=auth(*AUDITOR)).status_code == 404
    assert client.get("/v1/audit/policy-inputs/not-a-digest", headers=auth(*AUDITOR)).status_code == 422


def test_kept_inputs_cannot_be_changed_or_removed(
    owner_engine: Engine, client: TestClient, auth: Auth, drone: str
) -> None:
    assert (
        client.post(
            GROUND,
            json={"parameters": {"droneId": drone, "reason": "routine check"}},
            headers=auth("operator"),
        ).status_code
        == 200
    )
    for statement in ("UPDATE ontology.policy_input SET body = body", "DELETE FROM ontology.policy_input"):
        with owner_engine.begin() as conn, pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text(statement))
    with owner_engine.begin() as conn, pytest.raises(DBAPIError, match="ck_policy_input_digest"):
        conn.execute(
            text(
                "INSERT INTO ontology.policy_input (tenant_id, digest, body)"
                " VALUES (gen_random_uuid(), :d, :b)"
            ),
            {"d": b"\x00" * 32, "b": b"{}"},
        )


def test_entries_prove_against_an_anchor(
    owner_engine: Engine, client: TestClient, auth: Auth, drone: str, tenant
) -> None:
    from s2_common.merkle import leaf_hash, root, verify_inclusion

    for reason in ("first check", "second check"):
        client.post(
            GROUND, json={"parameters": {"droneId": drone, "reason": reason}}, headers=auth("operator")
        )
    entries = _audit(client, auth)
    size = entries[-1]["seq"]
    hashes = [bytes.fromhex(e["entry_hash"]) for e in entries]
    tree_root = root([leaf_hash(h) for h in hashes])
    body = json.dumps({"tree_size": size, "root": tree_root.hex()}).encode()
    with owner_engine.begin() as conn:  # as the executor's anchorer records it
        conn.execute(
            text(
                "INSERT INTO ontology.audit_anchor (tenant_id, tree_size, root, head_hash, body,"
                " store_bucket, store_key, store_version, retain_until)"
                " VALUES (:t, :n, :r, :h, :b, 'anchors', 'k', 'v1',"
                " now() + interval '7 days')"
            ),
            {"t": tenant, "n": size, "r": tree_root, "h": hashes[-1], "b": body},
        )

    anchors = client.get("/v1/audit/anchors", headers=auth("auditor")).json()
    assert [(a["tree_size"], a["root"], a["body"]) for a in anchors] == [
        (size, tree_root.hex(), body.decode())
    ]
    assert client.get("/v1/audit/anchors", headers=auth("operator")).status_code == 403

    seqs = [1, size // 2, size]
    got = client.get(
        "/v1/audit/proofs", params={"tree_size": size, "seq": seqs}, headers=auth("auditor")
    ).json()
    assert got["root"] == tree_root.hex()
    for proof in got["proofs"]:
        leaf = leaf_hash(bytes.fromhex(proof["entry_hash"]))
        path = [bytes.fromhex(p) for p in proof["path"]]
        assert verify_inclusion(proof["seq"] - 1, size, leaf, path, tree_root)
    assert [p["entry_hash"] for p in got["proofs"]] == [
        entries[s - 1]["entry_hash"] for s in sorted(set(seqs))
    ]

    assert (
        client.get(
            "/v1/audit/proofs", params={"tree_size": size + 5, "seq": [1]}, headers=auth("auditor")
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/v1/audit/proofs", params={"tree_size": size, "seq": [size + 1]}, headers=auth("auditor")
        ).status_code
        == 404
    )


def test_a_smaller_tree_proves_consistent_with_a_larger(client: TestClient, auth: Auth, drone: str) -> None:
    from s2_common.merkle import leaf_hash, root, verify_consistency

    for reason in ("first check", "second check", "third check"):
        client.post(
            GROUND, json={"parameters": {"droneId": drone, "reason": reason}}, headers=auth("operator")
        )
    leaves = [leaf_hash(bytes.fromhex(e["entry_hash"])) for e in _audit(client, auth)]
    n = len(leaves)
    for m in sorted({1, n // 3 or 1, n - 1 or 1, n}):
        got = client.get("/v1/audit/consistency", params={"first": m, "second": n}, headers=auth("auditor"))
        assert got.status_code == 200, got.text
        proof = got.json()
        assert (proof["first_root"], proof["second_root"]) == (root(leaves[:m]).hex(), root(leaves).hex())
        path = [bytes.fromhex(p) for p in proof["path"]]
        assert verify_consistency(m, n, root(leaves[:m]), root(leaves), path), m

    def status(**params: int) -> int:
        return client.get("/v1/audit/consistency", params=params, headers=auth("auditor")).status_code

    assert status(first=2, second=1) == 404
    assert status(first=1, second=n + 5) == 404
    assert (
        client.get(
            "/v1/audit/consistency", params={"first": 1, "second": n}, headers=auth("operator")
        ).status_code
        == 403
    )


class RevisionedOpa:
    """The real policy engine, reporting a bundle revision and serving the given modules."""

    def __init__(self, url: str, modules: dict[str, str], claimed: str) -> None:
        from s2_common.opa import OpaClient

        self._real = OpaClient(url)
        self.served = modules
        self.claimed = claimed

    def decide(self, policy_path: str, input_doc: dict[str, Any], *, body: bytes | None = None) -> Any:
        import dataclasses

        return dataclasses.replace(
            self._real.decide(policy_path, input_doc, body=body), revision=self.claimed
        )

    def modules(self) -> dict[str, str]:
        return self.served

    def healthy(self) -> bool:
        return True

    def close(self) -> None:
        self._real.close()


@pytest.mark.parametrize("honest", [True, False])
def test_each_decision_cites_its_policy_revision_and_the_policies_are_kept(
    database: dict[str, str], opa_url: str, verifier: Any, auth: Auth, honest: bool
) -> None:
    import uuid as _uuid

    from s2_common.policy_bundle import revision
    from s2_ontology.app import create_app

    from .conftest import _settings, load_pack

    modules = {"s2/actions/standard.rego": f"package s2.actions.standard\n# {_uuid.uuid4()}\n"}
    claimed = revision(modules.values()) if honest else _uuid.uuid4().hex + _uuid.uuid4().hex
    opa = RevisionedOpa(opa_url, modules, claimed)
    app = create_app(_settings(database, opa_url), verifier=verifier, opa=opa)  # type: ignore[arg-type]
    with TestClient(app) as client:
        for name in ("core-fleet",):
            client.post("/v1/ontology/packs:apply", json=load_pack(name), headers=auth("ontology-admin"))
        client.put(
            "/v1/objects/CommercialDrone/DRN-0001",
            json={"properties": {"callSign": "G-1", "model": "X8", "status": "READY"}},
            headers=auth("ontology-admin"),
        )
        done = client.post(
            GROUND,
            json={"parameters": {"droneId": "DRN-0001", "reason": "routine check"}},
            headers=auth("operator"),
        )
        assert done.status_code == 200, done.text
        refused = client.post(
            GROUND,
            json={"parameters": {"droneId": "DRN-0001", "reason": "again please"}},
            headers=auth("operator"),
        )
        assert refused.status_code == 403

        decisions = [
            e for e in _audit(client, auth) if e["event_type"] in {"action.executed", "action.denied"}
        ]
        assert [e["details"]["policy"]["revision"] for e in decisions] == [claimed, claimed]
        kept = client.get(f"/v1/audit/policy-bundles/{claimed}", headers=auth("auditor"))
        if honest:
            assert kept.status_code == 200
            assert json.loads(kept.content) == {"modules": modules, "revision": claimed}
            assert (
                client.get(f"/v1/audit/policy-bundles/{claimed}", headers=auth("operator")).status_code == 403
            )
        else:
            assert kept.status_code == 404  # relabelled, not rebuilt: logged, never kept
