"""The audit log: read it, and re-verify its hash chain.

Entries are returned with the caller's markings applied: values of properties they are
not cleared for are taken out of `details`, and entries about object types they are not
cleared for keep only their shape (domain/markings.py). Such entries say `redacted`.
The chain itself is verified over the stored entries, so redaction never affects it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from s2_common import merkle
from s2_common.auth import Principal
from s2_ontology.api.deps import AUDITOR, ONTOLOGY_ADMIN, get_session, require_roles
from s2_ontology.api.schemas import (
    AuditAnchorOut,
    AuditEntryOut,
    AuditVerification,
    ConsistencyProof,
    InclusionProof,
    InclusionProofs,
)
from s2_ontology.domain import actions, audit, markings, registry
from s2_ontology.domain.errors import Denied, NotFound

router = APIRouter(prefix="/v1/audit", tags=["audit"])

_readers = require_roles(AUDITOR, ONTOLOGY_ADMIN)


@router.get("", response_model=list[AuditEntryOut], summary="Audit entries, newest first")
def list_audit(
    event_type: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    before_seq: Annotated[
        int | None, Query(ge=1, description="Page backwards: entries older than this")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> list[AuditEntryOut]:
    entries = audit.list_entries(
        session,
        event_type=event_type,
        resource_type=resource_type,
        resource_id=resource_id,
        before_seq=before_seq,
        limit=limit,
    )
    redactor = markings.AuditRedactor(principal, lambda name: registry.find_object_type(session, name))
    out = []
    for entry in entries:
        item = AuditEntryOut.model_validate(entry)
        details, redacted = redactor.redact(item.details)
        update: dict[str, object] = {"details": details}
        if redactor.resource_hidden(item.resource_type):
            # The primary key of an object the caller cannot see is itself withheld.
            update["resource_id"] = None
            redacted = True
        out.append(item.model_copy(update={**update, "redacted": True}) if redacted else item)
    return out


@router.get(
    "/verify",
    response_model=AuditVerification,
    summary="Re-walk this tenant's hash chain",
    description="`entries` is how many were checked; `first_bad_seq` is where the chain breaks, if it does.",
)
def verify_audit(
    principal: Principal = Depends(_readers), session: Session = Depends(get_session)
) -> AuditVerification:
    entries, first_bad_seq = audit.verify(session, principal.tenant_id)
    return AuditVerification(entries=entries, verified=first_bad_seq is None, first_bad_seq=first_bad_seq)


@router.get(
    "/policy-inputs/{digest}",
    summary="The input a policy decision was asked on, exactly as sent",
    description=(
        "Audit entries for actions cite `details.policy.input`: the SHA-256 of the input their"
        " policy was given. This returns those bytes, unchanged, so their digest can be checked"
        " and the decision re-run. Nothing in it can be redacted without breaking the digest, so"
        " the caller must be cleared for every marking on every object in it."
    ),
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
def get_policy_input(
    digest: Annotated[str, Path(pattern="^[0-9a-f]{64}$")],
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> Response:
    body = actions.policy_input(session, digest)
    if body is None:
        raise NotFound(f"no policy input with digest {digest}")
    missing: set[str] = set()
    for type_name, properties in _objects(json.loads(body)):
        object_type = registry.find_object_type(session, type_name)
        if object_type is None:
            missing.add(f"type {type_name} (no longer defined)")
            continue
        needed = set(object_type.markings)
        needed.update(m for p in object_type.properties if p.api_name in properties for m in p.markings)
        missing.update(f"marking:{m}" for m in needed - markings.clearances(principal))
    if missing:
        raise Denied("not cleared for everything this input holds", missing=sorted(missing))
    return Response(content=body, media_type="application/json")


def _objects(doc: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every object snapshot in a policy input: (its type, its properties)."""
    if isinstance(doc, dict):
        if isinstance(doc.get("object_type"), str) and isinstance(doc.get("properties"), dict):
            yield doc["object_type"], doc["properties"]
        for value in doc.values():
            yield from _objects(value)
    elif isinstance(doc, list):
        for value in doc:
            yield from _objects(value)


@router.get(
    "/policy-bundles/{revision}",
    summary="The policies a decision's revision names, as kept",
    description=(
        "Audit entries for actions cite `details.policy.revision`: the bundle of policies that"
        ' decided. This returns that bundle as kept, `{"modules": {path: source}, "revision": ...}`;'
        " the revision is the SHA-256 of the sources, sorted, as a compact JSON list"
        " (s2_common.policy_bundle), so it can be checked."
    ),
    response_class=Response,
    responses={200: {"content": {"application/json": {}}}},
)
def get_policy_bundle(
    revision: Annotated[str, Path(pattern="^[0-9a-f]{64}$")],
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> Response:
    body = actions.policy_bundle_body(session, revision)
    if body is None:
        raise NotFound(f"no policies kept for revision {revision}")
    return Response(content=body, media_type="application/json")


@router.get(
    "/anchors",
    response_model=list[AuditAnchorOut],
    summary="Anchors of this tenant's chain, newest first",
    description=(
        "Each is the Merkle root of the chain's first `tree_size` entry hashes, written by the"
        " action executor to a bucket with S3 Object Lock. The copy in the bucket is the one to"
        " trust; this is S2's record of where it is. docs/architecture/audit-hash.md."
    ),
)
def list_anchors(
    limit: Annotated[int, Query(ge=1, le=1000)] = 20,
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> list[AuditAnchorOut]:
    rows = session.execute(
        text(
            "SELECT tree_size, root, head_hash, anchored_at, retain_until, store_bucket, store_key,"
            " store_version, body FROM ontology.audit_anchor ORDER BY tree_size DESC LIMIT :limit"
        ),
        {"limit": limit},
    ).all()
    return [
        AuditAnchorOut(
            tree_size=r.tree_size,
            root=bytes(r.root).hex(),
            head_hash=bytes(r.head_hash).hex(),
            anchored_at=r.anchored_at,
            retain_until=r.retain_until,
            store_bucket=r.store_bucket,
            store_key=r.store_key,
            store_version=r.store_version,
            body=bytes(r.body).decode(),
        )
        for r in rows
    ]


@router.get(
    "/proofs",
    response_model=InclusionProofs,
    summary="Prove entries are in the chain's first tree_size entries",
    description=(
        "For each `seq`, the entry's hash and its Merkle audit path (RFC 9162) in the tree of the"
        " first `tree_size` entry hashes, with that tree's root. Checked against an anchor's root,"
        " a proof shows the entry was in the chain when the anchor was written."
    ),
)
def get_proofs(
    tree_size: Annotated[int, Query(ge=1)],
    seq: Annotated[list[int], Query(min_length=1, max_length=500)],
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> InclusionProofs:
    hashes = [
        bytes(h)
        for h in session.scalars(
            text("SELECT entry_hash FROM ontology.audit_log WHERE seq <= :n ORDER BY seq"), {"n": tree_size}
        )
    ]
    if len(hashes) != tree_size:
        raise NotFound(f"the chain has {len(hashes)} entries, not {tree_size}")
    outside = sorted(s for s in set(seq) if not 1 <= s <= tree_size)
    if outside:
        raise NotFound(f"seq {outside} not in the first {tree_size} entries")
    leaves = [merkle.leaf_hash(h) for h in hashes]
    return InclusionProofs(
        tree_size=tree_size,
        root=merkle.root(leaves).hex(),
        proofs=[
            InclusionProof(
                seq=s,
                entry_hash=hashes[s - 1].hex(),
                path=[p.hex() for p in merkle.inclusion_proof(s - 1, leaves)],
            )
            for s in sorted(set(seq))
        ],
    )


@router.get(
    "/consistency",
    response_model=ConsistencyProof,
    summary="Prove the chain's first `first` entries are a prefix of its first `second`",
    description=(
        "The Merkle consistency proof (RFC 9162 2.1.4) from the tree of the first `first` entry"
        " hashes to the tree of the first `second`, with both roots: Crosby and Wallach's"
        " incremental proof. Checked against two anchors' roots, it shows the later anchor only"
        " added entries to what the earlier one committed to. Each anchor written since format"
        " s2-audit-anchor/2 carries this proof from the anchor before it."
    ),
)
def get_consistency(
    first: Annotated[int, Query(ge=1)],
    second: Annotated[int, Query(ge=1)],
    principal: Principal = Depends(_readers),
    session: Session = Depends(get_session),
) -> ConsistencyProof:
    if first > second:
        raise NotFound(f"no proof from {first} entries to fewer ({second})")
    hashes = [
        bytes(h)
        for h in session.scalars(
            text("SELECT entry_hash FROM ontology.audit_log WHERE seq <= :n ORDER BY seq"), {"n": second}
        )
    ]
    if len(hashes) != second:
        raise NotFound(f"the chain has {len(hashes)} entries, not {second}")
    leaves = [merkle.leaf_hash(h) for h in hashes]
    return ConsistencyProof(
        first=first,
        second=second,
        first_root=merkle.root(leaves[:first]).hex(),
        second_root=merkle.root(leaves).hex(),
        path=[p.hex() for p in merkle.consistency_proof(first, leaves)],
    )
