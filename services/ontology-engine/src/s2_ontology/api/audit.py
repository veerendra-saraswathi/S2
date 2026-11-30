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
from sqlalchemy.orm import Session

from s2_common.auth import Principal
from s2_ontology.api.deps import AUDITOR, ONTOLOGY_ADMIN, get_session, require_roles
from s2_ontology.api.schemas import AuditEntryOut, AuditVerification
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
