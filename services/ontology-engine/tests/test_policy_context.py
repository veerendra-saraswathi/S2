"""`policy_context`: objects an action's parameters name, shown to its policy beside the target."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from s2_common.auth import TokenVerifier
from s2_common.opa import Decision, OpaClient
from s2_ontology.app import create_app

from .conftest import Auth, _settings


class RecordingOpa(OpaClient):
    """The real policy engine, keeping every input it was asked to decide on."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.inputs: list[dict[str, Any]] = []

    def decide(self, policy_path: str, input_doc: dict[str, Any], *, body: bytes | None = None) -> Decision:
        self.inputs.append(input_doc)
        return super().decide(policy_path, input_doc, body=body)


@pytest.fixture(scope="module")
def recorded(database: dict[str, str], opa_url: str, verifier: TokenVerifier) -> Iterator[tuple]:
    opa = RecordingOpa(opa_url)
    app = create_app(_settings(database, opa_url), verifier=verifier, opa=opa)
    with TestClient(app) as test_client:
        yield test_client, opa


def _key(name: str) -> dict[str, Any]:
    return {"api_name": name, "display_name": name, "data_type": "string", "is_primary_key": True}


PACK: dict[str, Any] = {
    "name": "context-probe",
    "version": "0.1.0",
    "object_types": [
        {
            "api_name": "Build",
            "display_name": "Build",
            "properties": [
                _key("buildId"),
                {"api_name": "status", "display_name": "S", "data_type": "string"},
                {"api_name": "site", "display_name": "Site", "data_type": "geoshape"},
            ],
        },
        {
            "api_name": "Run",
            "display_name": "Run",
            "properties": [
                _key("runId"),
                {"api_name": "verdict", "display_name": "V", "data_type": "string"},
                {"api_name": "footprint", "display_name": "Footprint", "data_type": "geoshape"},
            ],
        },
        {
            "api_name": "Finding",
            "display_name": "Finding",
            "properties": [
                _key("findingId"),
                {"api_name": "severity", "display_name": "S", "data_type": "string"},
            ],
        },
    ],
    "link_types": [
        {
            "api_name": "testsBuild",
            "display_name": "Tests build",
            "reverse_api_name": "testRuns",
            "reverse_display_name": "Test runs",
            "source_object_type": "Run",
            "target_object_type": "Build",
            "cardinality": "many_to_one",
        },
        {
            "api_name": "foundIn",
            "display_name": "Found in",
            "reverse_api_name": "findings",
            "reverse_display_name": "Findings",
            "source_object_type": "Finding",
            "target_object_type": "Run",
            "cardinality": "many_to_one",
        },
    ],
    "action_types": [
        {
            "api_name": "promoteBuild",
            "display_name": "Promote build",
            "target_object_type": "Build",
            "parameters": {
                "type": "object",
                "required": ["buildId", "runId"],
                "properties": {"buildId": {"type": "string"}, "runId": {"type": "string"}},
            },
            "edits": [
                {
                    "op": "modify_object",
                    "object_type": "Build",
                    "target": "{{ params.buildId }}",
                    "assign": {"status": "PROMOTED"},
                }
            ],
            "policy_context": {
                "run": {
                    "object_type": "Run",
                    "key": "{{ params.runId }}",
                    "links": ["testsBuild"],
                    "covered_by": ["builds"],
                },
                "builds": {
                    "object_type": "Build",
                    "key": "{{ params.buildId }}",
                    "links": ["testRuns"],
                    "follow": {"testRuns": ["findings"]},
                },
            },
        }
    ],
}


def _apply(client: TestClient, auth: Auth, pack: dict[str, Any]) -> Any:
    return client.post("/v1/ontology/packs:apply", json=pack, headers=auth("ontology-admin"))


def test_the_policy_sees_the_named_objects_and_their_links(recorded: tuple, auth: Auth) -> None:
    client, opa = recorded
    admin = auth("ontology-admin")
    assert _apply(client, auth, PACK).status_code == 200
    client.put("/v1/objects/Build/B1", json={"properties": {"status": "NEW"}}, headers=admin)
    client.put("/v1/objects/Run/R1", json={"properties": {"verdict": "FAIL"}}, headers=admin)
    assert (
        client.post(
            "/v1/objects/Run/R1/links/testsBuild", json={"target_primary_key": "B1"}, headers=admin
        ).status_code
        == 204
    )

    opa.inputs.clear()
    response = client.post(
        "/v1/actions/promoteBuild/apply",
        json={"parameters": {"buildId": "B1", "runId": "R1"}},
        headers=auth("operator"),
    )
    assert response.status_code == 200, response.text
    context = opa.inputs[-1]["context"]
    assert context["run"] == {
        "object_type": "Run",
        "primary_key": "R1",
        "properties": {"runId": "R1", "verdict": "FAIL"},
        "links": {"testsBuild": ["B1"]},
        "covered_by": {"builds": None},  # neither has a geometry: unknown, not false
    }
    assert context["builds"]["links"] == {"testRuns": ["R1"]}  # reverse names work too


def test_a_missing_object_is_null(recorded: tuple, auth: Auth) -> None:
    client, opa = recorded
    assert _apply(client, auth, PACK).status_code == 200
    client.put("/v1/objects/Build/B2", json={"properties": {"status": "NEW"}}, headers=auth("ontology-admin"))

    opa.inputs.clear()
    client.post(
        "/v1/actions/promoteBuild/apply",
        json={"parameters": {"buildId": "B2", "runId": "NO-SUCH-RUN"}},
        headers=auth("operator"),
    )
    assert opa.inputs[-1]["context"]["run"] is None


def test_an_action_without_context_gets_an_empty_one(recorded: tuple, auth: Auth) -> None:
    client, opa = recorded
    pack = copy.deepcopy(PACK)
    del pack["action_types"][0]["policy_context"]
    assert _apply(client, auth, pack).status_code == 200
    client.put("/v1/objects/Build/B3", json={"properties": {"status": "NEW"}}, headers=auth("ontology-admin"))

    opa.inputs.clear()
    client.post(
        "/v1/actions/promoteBuild/apply",
        json={"parameters": {"buildId": "B3", "runId": "R"}},
        headers=auth("operator"),
    )
    assert opa.inputs[-1]["context"] == {}


@pytest.mark.parametrize(
    ("ref", "message"),
    [
        ({"object_type": "Nope", "key": "{{ params.runId }}"}, "Nope"),
        ({"object_type": "Run", "key": "{{ params.runId }}", "links": ["nope"]}, "has no link 'nope'"),
        ({"object_type": "Run", "key": "{{ params.other }}"}, "undeclared parameters ['other']"),
    ],
)
def test_a_context_that_could_never_resolve_is_refused(
    client: TestClient, auth: Auth, ref: dict[str, Any], message: str
) -> None:
    pack = copy.deepcopy(PACK)
    pack["action_types"][0]["policy_context"] = {"run": ref}
    response = _apply(client, auth, pack)
    assert response.status_code == 422, response.text
    assert message in response.text


def test_the_context_is_part_of_the_action_type(client: TestClient, auth: Auth) -> None:
    assert _apply(client, auth, PACK).status_code == 200
    listed = client.get("/v1/ontology/action-types", headers=auth("viewer"))
    assert listed.status_code == 200, listed.text
    (action,) = [a for a in listed.json() if a["api_name"] == "promoteBuild"]
    assert action["policy_context"]["run"]["links"] == ["testsBuild"]


def _link(client: TestClient, admin: dict[str, str], path: str, target: str) -> None:
    response = client.post(path, json={"target_primary_key": target}, headers=admin)
    assert response.status_code == 204, response.text


def test_followed_links_show_whole_objects_two_hops_deep(recorded: tuple, auth: Auth) -> None:
    client, opa = recorded
    admin = auth("ontology-admin")
    assert _apply(client, auth, PACK).status_code == 200
    client.put("/v1/objects/Build/B10", json={"properties": {"status": "NEW"}}, headers=admin)
    client.put("/v1/objects/Run/R10", json={"properties": {"verdict": "FAIL"}}, headers=admin)
    client.put("/v1/objects/Finding/F10", json={"properties": {"severity": "HIGH"}}, headers=admin)
    _link(client, admin, "/v1/objects/Run/R10/links/testsBuild", "B10")
    _link(client, admin, "/v1/objects/Finding/F10/links/foundIn", "R10")

    opa.inputs.clear()
    response = client.post(
        "/v1/actions/promoteBuild/apply",
        json={"parameters": {"buildId": "B10", "runId": "R10"}},
        headers=auth("operator"),
    )
    assert response.status_code == 200, response.text
    builds = opa.inputs[-1]["context"]["builds"]
    assert builds["followed"] == {
        "testRuns": [
            {
                "object_type": "Run",
                "primary_key": "R10",
                "properties": {"runId": "R10", "verdict": "FAIL"},
                "followed": {
                    "findings": [
                        {
                            "object_type": "Finding",
                            "primary_key": "F10",
                            "properties": {"findingId": "F10", "severity": "HIGH"},
                        }
                    ]
                },
            }
        ]
    }
    assert builds["truncated"] is False
    assert "followed" not in opa.inputs[-1]["context"]["run"]  # only where asked for


def test_a_list_cut_short_says_so(recorded: tuple, auth: Auth, monkeypatch: pytest.MonkeyPatch) -> None:
    from s2_ontology.domain import actions

    client, opa = recorded
    admin = auth("ontology-admin")
    assert _apply(client, auth, PACK).status_code == 200
    client.put("/v1/objects/Build/B11", json={"properties": {"status": "NEW"}}, headers=admin)
    for run in ("R11a", "R11b"):
        client.put(f"/v1/objects/Run/{run}", json={"properties": {"verdict": "PASS"}}, headers=admin)
        _link(client, admin, f"/v1/objects/Run/{run}/links/testsBuild", "B11")

    monkeypatch.setattr(actions, "FOLLOW_LIST_LIMIT", 1)
    opa.inputs.clear()
    client.post(
        "/v1/actions/promoteBuild/apply",
        json={"parameters": {"buildId": "B11", "runId": "R11a"}},
        headers=auth("operator"),
    )
    builds = opa.inputs[-1]["context"]["builds"]
    assert [r["primary_key"] for r in builds["followed"]["testRuns"]] == ["R11a"]
    assert builds["truncated"] is True


@pytest.mark.parametrize(
    ("follow", "message"),
    [
        ({"nope": []}, "Build has no link 'nope'"),
        ({"testRuns": ["nope"]}, "Run (via 'testRuns') has no link 'nope'"),
    ],
)
def test_a_follow_that_could_never_resolve_is_refused(
    client: TestClient, auth: Auth, follow: dict[str, list[str]], message: str
) -> None:
    pack = copy.deepcopy(PACK)
    pack["action_types"][0]["policy_context"]["builds"]["follow"] = follow
    response = _apply(client, auth, pack)
    assert response.status_code == 422, response.text
    assert message in response.text


def test_a_context_without_follow_is_stored_as_before(client: TestClient, auth: Auth) -> None:
    # Action types stored before `follow` existed must re-apply unchanged, not take a new version.
    pack = copy.deepcopy(PACK)
    del pack["action_types"][0]["policy_context"]["builds"]["follow"]
    assert _apply(client, auth, pack).status_code == 200
    again = _apply(client, auth, pack)
    assert "ActionType:promoteBuild" in again.json()["unchanged"]
    listed = client.get("/v1/ontology/action-types", headers=auth("viewer")).json()
    (action,) = [a for a in listed if a["api_name"] == "promoteBuild"]
    assert "follow" not in action["policy_context"]["builds"]


def _square(lon: float, lat: float, half: float) -> dict[str, Any]:
    ring = [
        [lon - half, lat - half],
        [lon + half, lat - half],
        [lon + half, lat + half],
        [lon - half, lat + half],
        [lon - half, lat - half],
    ]
    return {"type": "Polygon", "coordinates": [ring]}


def test_covered_by_is_computed_in_postgis(recorded: tuple, auth: Auth) -> None:
    client, opa = recorded
    admin = auth("ontology-admin")
    assert _apply(client, auth, PACK).status_code == 200
    site = _square(78.35, 17.44, 0.01)
    client.put("/v1/objects/Build/B20", json={"properties": {"status": "NEW", "site": site}}, headers=admin)
    inside = {"type": "LineString", "coordinates": [[78.345, 17.435], [78.355, 17.445]]}
    leaving = {"type": "LineString", "coordinates": [[78.345, 17.435], [78.37, 17.445]]}
    for run, footprint in (("R20", inside), ("R21", leaving), ("R22", None)):
        props = {"verdict": "PASS", **({"footprint": footprint} if footprint else {})}
        client.put(f"/v1/objects/Run/{run}", json={"properties": props}, headers=admin)

    def covered(run: str) -> Any:
        opa.inputs.clear()
        client.post(
            "/v1/actions/promoteBuild/apply",
            json={"parameters": {"buildId": "B20", "runId": run}},
            headers=auth("operator"),
        )
        return opa.inputs[-1]["context"]["run"]["covered_by"]

    assert covered("R20") == {"builds": True}
    assert covered("R21") == {"builds": False}
    assert covered("R22") == {"builds": None}  # no footprint: unknown


def test_covered_by_must_name_another_entry(client: TestClient, auth: Auth) -> None:
    pack = copy.deepcopy(PACK)
    pack["action_types"][0]["policy_context"]["run"]["covered_by"] = ["nowhere"]
    response = _apply(client, auth, pack)
    assert response.status_code == 422, response.text
    assert "covered_by names 'nowhere'" in response.text
