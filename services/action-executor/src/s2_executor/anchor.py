"""Anchor each tenant's audit chain outside the database.

Every `anchor_interval_s`, for each tenant whose chain has grown since its last anchor:

1. read the chain's entry hashes, in order;
2. check it: sequence numbers contiguous from 1, each entry linked to the one before, and
   every entry added since the last anchor re-hashing in the database
   (`ontology.audit_entry_hash`), the same check as `audit_verify`;
3. check it still holds the last anchor: the Merkle root of its first `tree_size` entry
   hashes must equal the root anchored then. A chain rewritten since, however carefully
   re-hashed, fails here, and nothing more is anchored for that tenant until a person looks;
4. write the new Merkle root (s2_common.merkle) as a small JSON document to a bucket with
   S3 Object Lock in compliance mode, retained for `anchor_retention_days`: nobody, the
   bucket's owner included, can delete or change that version before then;
5. record what it wrote, and where, in `ontology.audit_anchor`.

Each document after a tenant's first names the anchor before it (its size and root) and
carries a consistency proof from that tree to its own (RFC 9162 2.1.4): Crosby and
Wallach's incremental proof. Anyone holding only the documents in the bucket can then check
that every anchor extends the one before, so the anchored history only ever grew, without
the chain and without trusting the database or this anchorer.

An entry can then be proven to be in the chain with an inclusion proof against an anchor
(GET /v1/audit/proofs), without the rest of the chain and without trusting the database.
The bucket must be one S2's operators cannot rewrite: on the Compose stack it is the local
object store, which shows the mechanism but is not independent of the machine it runs on.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import psycopg

from s2_common.merkle import consistency_proof, leaf_hash, root, verify_consistency

log = logging.getLogger("s2.executor.anchor")

FORMAT = "s2-audit-anchor/2"  # /2 adds `previous`; /1 documents have none
GENESIS = bytes(32)


class AnchorStore(Protocol):
    bucket: str

    def put(self, key: str, body: bytes, retain_until: datetime) -> str | None:
        """Write `body` at `key`, locked until `retain_until`. Returns the version id."""
        ...


class S3AnchorStore:
    """An S3 bucket with Object Lock. Refuses one without it: an unlocked anchor proves nothing."""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint: str | None,
        access_key: str | None,
        secret_key: str | None,
        region: str,
    ) -> None:
        import boto3  # only the anchorer needs it

        self.bucket = bucket
        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )

    def ensure_bucket(self) -> None:
        from botocore.exceptions import ClientError

        try:
            self._s3.head_bucket(Bucket=self.bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self.bucket, ObjectLockEnabledForBucket=True)
            log.info("created anchor bucket with object lock", extra={"bucket": self.bucket})
        config = self._s3.get_object_lock_configuration(Bucket=self.bucket).get("ObjectLockConfiguration", {})
        if config.get("ObjectLockEnabled") != "Enabled":
            raise RuntimeError(f"bucket {self.bucket} has no object lock; anchors there could be rewritten")

    def put(self, key: str, body: bytes, retain_until: datetime) -> str | None:
        response = self._s3.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=retain_until,
        )
        return response.get("VersionId")


class ChainBroken(Exception):
    """The chain does not check out, or no longer holds an earlier anchor."""


@dataclass(frozen=True)
class Anchor:
    tenant_id: uuid.UUID
    tree_size: int
    root: bytes
    head_hash: bytes
    body: bytes
    key: str
    version: str | None
    retain_until: datetime


@dataclass(frozen=True)
class Previous:
    """The anchor before this one, and the proof that this one's tree extends it."""

    tree_size: int
    root: bytes
    consistency: list[bytes]


def document(
    tenant_id: uuid.UUID,
    tree_size: int,
    tree_root: bytes,
    head_hash: bytes,
    at: datetime,
    previous: Previous | None = None,
) -> bytes:
    """The anchor as written to the bucket: sorted keys, compact, UTF-8."""
    doc: dict[str, Any] = {
        "format": FORMAT,
        "tenant_id": str(tenant_id),
        "tree_size": tree_size,
        "root": tree_root.hex(),
        "head_hash": head_hash.hex(),
        "anchored_at": at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    if previous is not None:
        doc["previous"] = {
            "tree_size": previous.tree_size,
            "root": previous.root.hex(),
            "consistency": [h.hex() for h in previous.consistency],
        }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


class Anchorer:
    def __init__(
        self,
        connection: psycopg.Connection[Any],
        store: AnchorStore,
        *,
        retention: timedelta,
        prefix: str = "audit-anchors/",
    ) -> None:
        self.connection = connection
        self.store = store
        self.retention = retention
        self.prefix = prefix

    def run_once(self) -> list[Anchor]:
        """Anchor every tenant whose chain grew. A tenant whose chain fails is logged and skipped."""
        heads = self.connection.execute(
            "SELECT tenant_id, max(seq) FROM ontology.audit_log GROUP BY tenant_id ORDER BY tenant_id"
        ).fetchall()
        made = []
        for tenant_id, head in heads:
            try:
                anchor = self.anchor(tenant_id, head)
            except ChainBroken as exc:
                log.error(
                    "not anchoring: the chain does not check out",
                    extra={"tenant": str(tenant_id), "error": str(exc)},
                )
                continue
            if anchor is not None:
                made.append(anchor)
        return made

    def anchor(self, tenant_id: uuid.UUID, head: int) -> Anchor | None:
        last = self.connection.execute(
            "SELECT tree_size, root FROM ontology.audit_anchor WHERE tenant_id = %s"
            " ORDER BY tree_size DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
        last_size, last_root = (last[0], bytes(last[1])) if last else (0, None)
        if head <= last_size:
            return None

        rows = self.connection.execute(
            "SELECT seq, prev_hash, entry_hash,"
            " CASE WHEN seq > %s THEN entry_hash = ontology.audit_entry_hash(a) ELSE true END"
            " FROM ontology.audit_log a WHERE tenant_id = %s AND seq <= %s ORDER BY seq",
            (last_size, tenant_id, head),
        ).fetchall()
        expected_prev = GENESIS
        hashes: list[bytes] = []
        for position, (seq, prev_hash, entry_hash, rehashes) in enumerate(rows, start=1):
            if seq != position:
                raise ChainBroken(f"seq {seq} where {position} was expected")
            if bytes(prev_hash) != expected_prev:
                raise ChainBroken(f"seq {seq} does not link to the entry before it")
            if not rehashes:
                raise ChainBroken(f"seq {seq} no longer hashes to its entry_hash")
            expected_prev = bytes(entry_hash)
            hashes.append(expected_prev)
        if len(hashes) != head:
            raise ChainBroken(f"{len(hashes)} entries where {head} were expected")

        leaves = [leaf_hash(h) for h in hashes]
        if last_root is not None and root(leaves[:last_size]) != last_root:
            raise ChainBroken(f"the first {last_size} entries no longer give the root anchored for them")

        tree_root = root(leaves)
        previous = None
        if last_root is not None:
            proof = consistency_proof(last_size, leaves)
            if not verify_consistency(last_size, head, last_root, tree_root, proof):
                raise ChainBroken(f"the tree of {head} does not extend the anchored tree of {last_size}")
            previous = Previous(last_size, last_root, proof)
        now = datetime.now(UTC)
        body = document(tenant_id, head, tree_root, hashes[-1], now, previous)
        key = f"{self.prefix}{tenant_id}/{head:012d}.json"
        retain_until = now + self.retention
        version = self.store.put(key, body, retain_until)
        self.connection.execute(
            "INSERT INTO ontology.audit_anchor (tenant_id, tree_size, root, head_hash, body, store_bucket,"
            " store_key, store_version, retain_until, anchored_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id,
                head,
                tree_root,
                hashes[-1],
                body,
                self.store.bucket,
                key,
                version,
                retain_until,
                now,
            ),
        )
        log.info(
            "anchored",
            extra={"tenant": str(tenant_id), "tree_size": head, "root": tree_root.hex(), "key": key},
        )
        return Anchor(tenant_id, head, tree_root, hashes[-1], body, key, version, retain_until)


def run_anchorer(
    connect: Any, store: AnchorStore, *, interval_s: float, retention: timedelta, stop: threading.Event
) -> None:
    """The anchorer's loop, on its own connection: anchor now, then every interval.

    Its failures (the bucket unreachable, or without object lock) are logged and retried;
    they never stop the executor delivering write-backs.
    """
    while not stop.is_set():
        try:
            ensure = getattr(store, "ensure_bucket", None)
            if ensure is not None:
                ensure()
            with connect() as connection:
                anchorer = Anchorer(connection, store, retention=retention)
                while not stop.is_set():
                    anchorer.run_once()
                    if stop.wait(interval_s):
                        return
        except Exception:
            log.exception("anchoring failed; retrying")
            if stop.wait(min(interval_s, 30.0)):
                return
