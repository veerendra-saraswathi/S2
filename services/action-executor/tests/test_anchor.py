"""Anchoring the audit chain: what is written, when, and what stops it."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from s2_common.merkle import inclusion_proof, leaf_hash, root, verify_consistency, verify_inclusion
from s2_executor.anchor import FORMAT, Anchorer


class MemoryStore:
    """Stands in for the locked bucket: keeps what it was given, refuses to overwrite."""

    bucket = "anchors-test"

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, datetime]] = {}

    def put(self, key: str, body: bytes, retain_until: datetime) -> str | None:
        assert key not in self.objects, f"{key} written twice"
        self.objects[key] = (body, retain_until)
        return f"v-{len(self.objects)}"


def append(owner: psycopg.Connection[Any], tenant: uuid.UUID, count: int) -> None:
    """Entries as the engine writes them; the chain trigger fills seq and the hashes."""
    for i in range(count):
        owner.execute(
            "INSERT INTO ontology.audit_log (tenant_id, seq, occurred_at, prev_hash, entry_hash, actor_type,"
            " actor_id, event_type, outcome, details) VALUES (%s, 0, now(), '', '', 'user', 'user-operator',"
            " 'object.modified', 'success', %s)",
            (tenant, json.dumps({"n": i, "note": "ünïcode"})),
        )


def chain(owner: psycopg.Connection[Any], tenant: uuid.UUID) -> list[bytes]:
    rows = owner.execute(
        "SELECT entry_hash FROM ontology.audit_log WHERE tenant_id = %s ORDER BY seq", (tenant,)
    ).fetchall()
    return [bytes(r[0]) for r in rows]


@pytest.fixture
def anchorer(executor_db: psycopg.Connection[Any]) -> tuple[Anchorer, MemoryStore]:
    store = MemoryStore()
    return Anchorer(executor_db, store, retention=timedelta(days=7)), store


def test_anchors_the_merkle_root_of_a_grown_chain_once(
    owner: psycopg.Connection[Any], tenant: uuid.UUID, anchorer: tuple[Anchorer, MemoryStore]
) -> None:
    worker, store = anchorer
    append(owner, tenant, 5)
    made = [a for a in worker.run_once() if a.tenant_id == tenant]
    assert len(made) == 1
    anchor = made[0]
    hashes = chain(owner, tenant)
    assert anchor.tree_size == 5 and anchor.head_hash == hashes[-1]
    assert anchor.root == root([leaf_hash(h) for h in hashes])

    body, retain_until = store.objects[f"audit-anchors/{tenant}/000000000005.json"]
    assert body == anchor.body
    doc = json.loads(body)
    assert doc["format"] == FORMAT and doc["tree_size"] == 5 and doc["root"] == anchor.root.hex()
    assert retain_until - datetime.fromisoformat(doc["anchored_at"]) >= timedelta(days=7) - timedelta(
        seconds=1
    )

    row = owner.execute(
        "SELECT store_bucket, store_version, body FROM ontology.audit_anchor WHERE tenant_id = %s", (tenant,)
    ).fetchone()
    assert row is not None and (row[0], row[1], bytes(row[2])) == ("anchors-test", "v-1", body)

    # Nothing new, nothing written.
    assert [a for a in worker.run_once() if a.tenant_id == tenant] == []

    # Grown again: a larger tree that still holds the first, and its old entries prove in it.
    append(owner, tenant, 3)
    (later,) = [a for a in worker.run_once() if a.tenant_id == tenant]
    assert later.tree_size == 8
    leaves = [leaf_hash(h) for h in chain(owner, tenant)]
    assert verify_inclusion(2, 8, leaves[2], inclusion_proof(2, leaves), later.root)

    # The first anchor has nothing before it; the later one names it and proves it extends
    # it, from the two documents alone (what an auditor reading the bucket holds).
    assert "previous" not in doc
    linked = json.loads(later.body)["previous"]
    assert linked["tree_size"] == 5 and linked["root"] == doc["root"]
    assert verify_consistency(
        5, 8, bytes.fromhex(doc["root"]), later.root, [bytes.fromhex(h) for h in linked["consistency"]]
    )


def test_a_rewritten_chain_is_not_anchored(
    owner: psycopg.Connection[Any], tenant: uuid.UUID, anchorer: tuple[Anchorer, MemoryStore]
) -> None:
    worker, store = anchorer
    append(owner, tenant, 4)
    worker.run_once()
    append(owner, tenant, 2)

    # A superuser rewrites entry 2 and re-hashes the whole chain after it, so it still
    # verifies in the database. The anchor of the first four entries no longer matches.
    owner.execute("ALTER TABLE ontology.audit_log DISABLE TRIGGER audit_log_no_rewrite")
    try:
        owner.execute(
            "UPDATE ontology.audit_log SET details = '{\"n\": 99}' WHERE tenant_id = %s AND seq = 2",
            (tenant,),
        )
        prev = owner.execute(
            "SELECT entry_hash FROM ontology.audit_log WHERE tenant_id = %s AND seq = 1", (tenant,)
        ).fetchone()[0]
        for seq in range(2, 7):
            owner.execute(
                "UPDATE ontology.audit_log a SET prev_hash = %s WHERE tenant_id = %s AND seq = %s",
                (prev, tenant, seq),
            )
            owner.execute(
                "UPDATE ontology.audit_log a SET entry_hash = ontology.audit_entry_hash(a)"
                " WHERE tenant_id = %s AND seq = %s",
                (tenant, seq),
            )
            prev = owner.execute(
                "SELECT entry_hash FROM ontology.audit_log WHERE tenant_id = %s AND seq = %s", (tenant, seq)
            ).fetchone()[0]
    finally:
        owner.execute("ALTER TABLE ontology.audit_log ENABLE TRIGGER audit_log_no_rewrite")
    assert (
        owner.execute("SELECT first_bad_seq FROM ontology.audit_verify(%s)", (tenant,)).fetchone()[0] is None
    )

    before = set(store.objects)
    assert [a for a in worker.run_once() if a.tenant_id == tenant] == []
    assert set(store.objects) == before


def test_an_entry_that_no_longer_hashes_is_not_anchored(
    owner: psycopg.Connection[Any], tenant: uuid.UUID, anchorer: tuple[Anchorer, MemoryStore]
) -> None:
    worker, store = anchorer
    append(owner, tenant, 3)
    owner.execute("ALTER TABLE ontology.audit_log DISABLE TRIGGER audit_log_no_rewrite")
    try:
        owner.execute(
            "UPDATE ontology.audit_log SET actor_id = 'someone' WHERE tenant_id = %s AND seq = 3", (tenant,)
        )
    finally:
        owner.execute("ALTER TABLE ontology.audit_log ENABLE TRIGGER audit_log_no_rewrite")
    assert [a for a in worker.run_once() if a.tenant_id == tenant] == []
    assert not any(str(tenant) in key for key in store.objects)


def test_anchors_cannot_be_changed_and_the_app_cannot_write_them(
    owner: psycopg.Connection[Any],
    tenant: uuid.UUID,
    anchorer: tuple[Anchorer, MemoryStore],
    database: dict[str, str],
) -> None:
    worker, _ = anchorer
    append(owner, tenant, 1)
    worker.run_once()
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="append-only"):
        owner.execute(
            "UPDATE ontology.audit_anchor SET tree_size = tree_size WHERE tenant_id = %s", (tenant,)
        )
    from s2_executor.main import libpq_url

    with (
        psycopg.connect(libpq_url(database["app"]), autocommit=True) as app,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        app.execute(
            "INSERT INTO ontology.audit_anchor (tenant_id, tree_size, root, head_hash, body,"
            " store_bucket, store_key, retain_until) VALUES (%s, 99, '', '', '', 'b', 'k', now())",
            (tenant,),
        )
