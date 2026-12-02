"""Documents: kept under their SHA-256, read back checked against it, and named by records."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from s2_common.auth import TokenVerifier
from s2_common.opa import OpaClient
from s2_ontology.app import create_app

from .conftest import Auth, _settings

PDF = b"%PDF-1.7\n% DEMO DOCUMENT: not issued by any authority\n"


class MemoryStore:
    """Stands in for the bucket. `tamper` changes what it serves, as an edited object would."""

    bucket = "documents-test"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts = 0

    def put(self, key: str, body: bytes, media_type: str) -> None:
        self.puts += 1
        self.objects[key] = body

    def get(self, key: str) -> bytes | None:
        return self.objects.get(key)


@pytest.fixture(scope="module")
def stored(
    database: dict[str, str], opa_url: str, verifier: TokenVerifier
) -> Iterator[tuple[TestClient, MemoryStore]]:
    store = MemoryStore()
    settings = _settings(database, opa_url).model_copy(update={"document_max_bytes": 1000})
    app = create_app(settings, verifier=verifier, opa=OpaClient(opa_url), document_store=store)
    with TestClient(app) as test_client:
        yield test_client, store


def put(client: TestClient, headers: dict[str, str], body: bytes, *markings: str, **params: Any) -> Any:
    return client.post(
        "/v1/documents",
        content=body,
        params={"marking": list(markings), **params},
        headers={**headers, "Content-Type": "application/pdf"},
    )


def test_a_document_is_kept_under_its_digest_once(stored: tuple, auth: Auth) -> None:
    client, store = stored
    sha = hashlib.sha256(PDF).hexdigest()
    first = put(client, auth("operator"), PDF, filename="reg-cert.pdf")
    assert first.status_code == 201, first.text
    assert first.json() | {"stored_by": None, "stored_at": None} == {
        "sha256": sha,
        "ref": f"s2-document:sha256:{sha}",
        "size_bytes": len(PDF),
        "media_type": "application/pdf",
        "filename": "reg-cert.pdf",
        "markings": [],
        "stored_by": None,
        "stored_at": None,
    }
    puts = store.puts
    again = put(client, auth("operator", sub="someone-else"), PDF, filename="other.pdf")
    assert again.status_code == 200 and again.json()["filename"] == "reg-cert.pdf"
    assert store.puts == puts  # not written twice

    read = client.get(f"/v1/documents/{sha}", headers=auth("viewer"))
    assert read.status_code == 200 and read.content == PDF
    assert read.headers["content-type"] == "application/pdf" and read.headers["x-s2-sha256"] == sha

    entries = client.get("/v1/audit", headers=auth("auditor")).json()
    kept = [e for e in entries if e["event_type"] == "document.stored"]
    assert [e["resource_id"] for e in kept] == [sha]
    assert kept[0]["details"]["size_bytes"] == len(PDF)


def test_markings_decide_who_may_store_and_read(stored: tuple, auth: Auth) -> None:
    client, _ = stored
    body = b"%PDF-1.7\n% DEMO pilot certificate\n"
    sha = hashlib.sha256(body).hexdigest()
    refused = put(client, auth("operator"), body, "pii")
    assert refused.status_code == 422 and "not cleared" in refused.text
    assert put(client, auth("operator", "marking:pii"), body, "pii").status_code == 201

    for headers in (auth("viewer"), auth("operator")):
        assert client.get(f"/v1/documents/{sha}", headers=headers).status_code == 404
        assert client.get(f"/v1/documents/{sha}/info", headers=headers).status_code == 404
    assert client.get(f"/v1/documents/{sha}", headers=auth("auditor", "marking:pii")).content == body


def test_a_changed_file_is_refused_not_served(stored: tuple, auth: Auth) -> None:
    client, store = stored
    body = b"%PDF-1.7\n% DEMO permit\n"
    sha = hashlib.sha256(body).hexdigest()
    assert put(client, auth("operator"), body).status_code == 201
    key = next(k for k in store.objects if k.endswith(sha))
    store.objects[key] = body.replace(b"permit", b"PERMIT")
    response = client.get(f"/v1/documents/{sha}", headers=auth("viewer"))
    assert response.status_code == 502 and "do not hash to it" in response.text
    del store.objects[key]
    assert client.get(f"/v1/documents/{sha}", headers=auth("viewer")).status_code == 502
    store.objects[key] = body


def test_what_may_not_be_stored(stored: tuple, auth: Auth) -> None:
    client, _ = stored
    assert put(client, auth("viewer"), b"x").status_code == 403
    assert put(client, auth("operator"), b"").status_code == 422
    assert put(client, auth("operator"), b"x" * 1001).status_code == 422
    bad_type = client.post(
        "/v1/documents", content=b"x", headers={**auth("operator"), "Content-Type": "not a type"}
    )
    assert bad_type.status_code == 422
    assert client.get("/v1/documents/" + "0" * 64, headers=auth("viewer")).status_code == 404
    assert client.get("/v1/documents/not-a-digest", headers=auth("viewer")).status_code == 404


def test_without_a_store_documents_are_unavailable(client: TestClient, auth: Auth) -> None:
    assert put(client, auth("operator"), b"x").status_code == 503


PACK: dict[str, Any] = {
    "name": "document-probe",
    "version": "0.1.0",
    "object_types": [
        {
            "api_name": "Permit",
            "display_name": "Permit",
            "properties": [
                {"api_name": "permitId", "display_name": "Id", "data_type": "string", "is_primary_key": True},
                {"api_name": "document", "display_name": "Document", "data_type": "media_ref"},
            ],
        }
    ],
}


def test_a_record_may_name_only_a_stored_document(stored: tuple, auth: Auth) -> None:
    client, _ = stored
    admin = auth("ontology-admin")
    assert client.post("/v1/ontology/packs:apply", json=PACK, headers=admin).status_code == 200
    body = b"%PDF-1.7\n% DEMO permission\n"
    ref = put(client, auth("operator"), body).json()["ref"]

    def write(key: str, value: str) -> Any:
        return client.put(
            f"/v1/objects/Permit/{key}", json={"properties": {"document": value}}, headers=admin
        )

    assert write("P1", ref).status_code == 200
    missing = write("P2", "s2-document:sha256:" + "a" * 64)
    assert missing.status_code == 422 and "not stored" in missing.text
    assert write("P3", "s2-document:sha256:ABC").status_code == 422
    assert write("P4", "s3://somewhere/else.pdf").status_code == 200  # other references are as before


def test_kept_documents_cannot_be_changed_or_removed(stored: tuple, auth: Auth, owner_engine: Engine) -> None:
    client, _ = stored
    sha = put(client, auth("operator"), b"%PDF-1.7\n% DEMO kept\n").json()["sha256"]
    for statement in (
        "UPDATE ontology.document SET media_type = 'text/plain' WHERE sha256 = :s",
        "DELETE FROM ontology.document WHERE sha256 = :s",
    ):
        with pytest.raises(DBAPIError, match="append-only"), owner_engine.begin() as connection:
            connection.execute(text(statement), {"s": sha})
