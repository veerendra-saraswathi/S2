"""Governed actions: the only sanctioned way for operators and agents to change the twin.

One request runs this sequence inside a single database transaction:

    validate parameters (JSON Schema)
      -> ask OPA (authorisation and business rules, one decision)
      -> apply the ontology edits
      -> queue write-backs in the outbox
      -> append the audit entry

Either all of it commits or none of it does. Delivery of the queued write-backs to
ERP / CMMS / fleet systems happens afterwards, at-least-once, in services/action-executor.

Denials and policy-engine failures are themselves audited, in their own transaction,
before the error is raised.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from jsonschema import Draft202012Validator
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, selectinload

from s2_common import policy_bundle
from s2_common.auth import Principal
from s2_common.opa import Decision, OpaClient, PolicyError, encode_input, input_digest
from s2_ontology.api.schemas import ActionExecutionOut, WritebackOut
from s2_ontology.db.models import (
    ActionExecution,
    ActionType,
    ActorType,
    AuditOutcome,
    ExecutionStatus,
    LifecycleStatus,
    ObjectType,
    PropertyDataType,
    WritebackOutbox,
)
from s2_ontology.domain import audit, objects, registry
from s2_ontology.domain.errors import Conflict, Denied, DomainError, Invalid, NotFound, PolicyUnavailable
from s2_ontology.domain.templates import TemplateError, render

log = logging.getLogger("s2.ontology.actions")


def execution_out(execution: ActionExecution) -> ActionExecutionOut:
    return ActionExecutionOut(
        id=execution.id,
        action=execution.action_type.api_name,
        action_type_version=execution.action_type_version,
        status=execution.status,
        parameters=execution.parameters,
        actor_type=execution.actor_type,
        actor_id=execution.actor_id,
        on_behalf_of=execution.on_behalf_of,
        rationale=execution.rationale,
        approved_by=execution.approved_by,
        policy_decision_id=execution.policy_decision_id,
        error=execution.error,
        created_at=execution.created_at,
        completed_at=execution.completed_at,
        writebacks=[WritebackOut.model_validate(w) for w in execution.writebacks],
    )


def list_executions(
    session: Session,
    *,
    status: ExecutionStatus | None = None,
    action: str | None = None,
    parameters: dict[str, str] | None = None,
    limit: int = 100,
) -> list[ActionExecution]:
    """Newest first. Visible to anyone in the tenant, like a single execution.

    `parameters` keeps executions whose parameters include every given name with that
    exact string value: an object's gate steps are the executions naming it.
    """
    query = (
        select(ActionExecution)
        .options(selectinload(ActionExecution.writebacks), selectinload(ActionExecution.action_type))
        .order_by(ActionExecution.created_at.desc(), ActionExecution.id.desc())
        .limit(limit)
    )
    if status is not None:
        query = query.where(ActionExecution.status == status)
    if action is not None:
        query = query.join(ActionExecution.action_type).where(ActionType.api_name == action)
    if parameters:
        query = query.where(ActionExecution.parameters.contains(parameters))  # JSONB @>
    return list(session.scalars(query))


def get_execution(session: Session, execution_id: uuid.UUID) -> ActionExecution:
    execution = session.scalar(
        select(ActionExecution)
        .options(selectinload(ActionExecution.writebacks))
        .where(ActionExecution.id == execution_id)
    )
    if execution is None:
        raise NotFound(f"action execution '{execution_id}' does not exist")
    return execution


# --------------------------------------------------------------------------- #
# Request
# --------------------------------------------------------------------------- #


def request(
    session: Session,
    opa: OpaClient,
    principal: Principal,
    api_name: str,
    parameters: dict[str, Any],
    idempotency_key: str,
    rationale: str | None = None,
    *,
    telemetry: Engine | None = None,
) -> tuple[ActionExecution, bool]:
    """Run an action, or queue it for approval. Returns (execution, replayed)."""
    rationale = (rationale or "").strip() or None
    if principal.actor_type == "agent" and rationale is None:
        # An approver deciding on a machine's proposal must be able to see its reasons.
        raise Invalid("an agent must give a rationale for what it proposes")
    action = registry.get_action_type(session, api_name)
    if action.status != LifecycleStatus.ACTIVE:
        raise Conflict(f"action '{api_name}' is {action.status} and cannot be executed")

    previous = session.scalar(
        select(ActionExecution)
        .options(selectinload(ActionExecution.writebacks))
        .where(ActionExecution.idempotency_key == idempotency_key)
    )
    if previous is not None:
        if previous.action_type_id != action.id:
            raise Conflict("this Idempotency-Key was already used for a different action")
        return previous, True

    _validate_parameters(action, parameters)
    decision, policy = _decide(
        session, opa, principal, action, parameters, stage="request", telemetry=telemetry
    )

    execution = ActionExecution(
        tenant_id=principal.tenant_id,
        action_type_id=action.id,
        action_type_version=action.version,
        status=ExecutionStatus.PENDING_APPROVAL,
        parameters=parameters,
        actor_type=ActorType(principal.actor_type),
        actor_id=principal.subject,
        on_behalf_of=principal.on_behalf_of,
        rationale=rationale,
        policy_decision_id=decision.decision_id,
        idempotency_key=idempotency_key,
    )
    execution.action_type = action
    session.add(execution)
    session.flush()

    if action.requires_approval:
        audit.record(
            session,
            principal,
            "action.requested",
            resource_type="action_execution",
            resource_id=str(execution.id),
            details={
                "action": api_name,
                "parameters": parameters,
                **({"rationale": rationale} if rationale else {}),
                "policy": policy,
            },
            policy_decision_id=decision.decision_id,
        )
    else:
        _execute(session, principal, action, execution, decision.decision_id, policy)
    return execution, False


def _validate_parameters(action: ActionType, parameters: dict[str, Any]) -> None:
    errors = sorted(
        Draft202012Validator(action.parameters).iter_errors(parameters), key=lambda e: list(e.path)
    )
    if errors:
        detail = [{"path": "/".join(str(p) for p in e.path), "message": e.message} for e in errors]
        raise Invalid(f"invalid parameters for action '{action.api_name}'", errors=detail)


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #


def _target_snapshot(
    session: Session, action: ActionType, parameters: dict[str, Any]
) -> dict[str, Any] | None:
    """The object the action is about, as the policy will see it.

    It is the object addressed by the first edit on the action's target object type.
    None when the action has no target type or the object does not exist (yet).
    """
    target_type = action.target_object_type
    if target_type is None:
        return None
    edit = next((e for e in action.edits if e["object_type"] == target_type.api_name), None)
    if edit is None:
        return None
    try:
        key = render(edit["target"], parameters)
    except TemplateError:
        return None
    if key is None:
        return None
    object_type = registry.get_object_type(session, target_type.api_name)
    found = objects.find(session, object_type, str(key))
    if found is None:
        return None
    out = objects.to_out(object_type, *found)
    return {"object_type": out.object_type, "primary_key": out.primary_key, "properties": out.properties}


def _context_snapshot(
    session: Session,
    action: ActionType,
    parameters: dict[str, Any],
    tenant_id: uuid.UUID | None = None,
    telemetry: Engine | None = None,
) -> dict[str, dict[str, Any] | None]:
    """The objects the action type declares in `policy_context`, as the policy will see them.

    Each is null when its key cannot be rendered or the object does not exist, so a policy
    that needs one denies on its absence. Each listed link carries the far ends' primary
    keys, at most 500 of them.
    """
    out: dict[str, dict[str, Any] | None] = {}
    instances: dict[str, Any] = {}  # entry name -> the object's row id, for covered_by
    for name, ref in (action.policy_context or {}).items():
        out[name] = None
        try:
            key = render(ref["key"], parameters)
        except TemplateError:
            continue
        if key is None:
            continue
        object_type = registry.get_object_type(session, ref["object_type"])
        found = objects.find(session, object_type, str(key))
        if found is None:
            continue
        snapshot = objects.to_out(object_type, *found)
        instances[name] = found[0].id
        links: dict[str, list[str]] = {}
        for link in ref.get("links") or []:
            far_type, far = objects.linked(session, object_type, snapshot.primary_key, link)
            links[link] = [objects.to_out(far_type, *f).primary_key for f in far]
        out[name] = {
            "object_type": snapshot.object_type,
            "primary_key": snapshot.primary_key,
            "properties": snapshot.properties,
            "links": links,
        }
        if ref.get("follow"):
            budget = _Budget(FOLLOW_TOTAL_LIMIT)
            followed: dict[str, list[dict[str, Any]]] = {}
            for link, onward in ref["follow"].items():
                followed[link] = _follow(session, object_type, snapshot.primary_key, link, onward, budget)
            out[name]["followed"] = followed
            out[name]["truncated"] = budget.truncated
        if ref.get("series"):
            out[name]["series"] = {
                label: _series_summary(
                    telemetry, tenant_id, object_type, snapshot.primary_key, window, parameters
                )
                for label, window in ref["series"].items()
            }
    for name, ref in (action.policy_context or {}).items():
        if out.get(name) is not None and ref.get("covered_by"):
            inner = instances[name]
            out[name]["covered_by"] = {
                other: _covered_by(session, inner, instances.get(other)) for other in ref["covered_by"]
            }
    return out


# The longest window a series summary reads: a day of telemetry at 10 Hz is under a million
# points, summarised in the database.
SERIES_WINDOW_LIMIT_S = 24 * 3600

_SERIES_SUMMARY = text(
    """
    WITH r AS (
        SELECT time, value, time - lag(time) OVER (ORDER BY time) AS gap
          FROM telemetry.reading
         WHERE tenant_id = :tenant AND object_type = :object_type AND object_pk = :object_pk
           AND metric = :metric AND time >= :start AND time < :end AND value IS NOT NULL
    )
    SELECT count(*) AS n, min(value) AS lo, max(value) AS hi, min(time) AS first_at, max(time) AS last_at,
           extract(epoch FROM max(gap)) AS inner_gap,
           count(*) FILTER (WHERE value > :above) AS above_n,
           min(time) FILTER (WHERE value > :above) AS above_first,
           max(time) FILTER (WHERE value > :above) AS above_last
      FROM r
    """
)


def _rfc3339(t: datetime | None) -> str | None:
    if t is None:
        return None
    return t.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _gaps(
    start: datetime, end: datetime, first: datetime | None, last: datetime | None, inner: Any
) -> dict[str, float]:
    """How long the window went without a reading, in seconds.

    `lead_gap_s` runs from the window's start to its first reading, `tail_gap_s` from its last
    reading to the window's end, and `max_gap_s` is the longest stretch without one, edges
    included. With no readings at all, each is the window's length.
    """
    if first is None or last is None:
        whole = round((end - start).total_seconds(), 6)
        return {"max_gap_s": whole, "lead_gap_s": whole, "tail_gap_s": whole}
    lead = round((first - start).total_seconds(), 6)
    tail = round((end - last).total_seconds(), 6)
    return {"max_gap_s": max(lead, tail, round(float(inner or 0), 6)), "lead_gap_s": lead, "tail_gap_s": tail}


def _series_summary(
    telemetry: Engine | None,
    tenant_id: uuid.UUID | None,
    object_type: ObjectType,
    key: str,
    window: dict[str, Any],
    parameters: dict[str, Any],
) -> dict[str, Any] | None:
    """One `series` window of a context object, summarised from the telemetry store.

    None (unknown) when there is no store, the window cannot be rendered or parsed, runs
    backwards, or is longer than SERIES_WINDOW_LIMIT_S.
    """
    if telemetry is None or tenant_id is None:
        return None
    prop = next((p for p in object_type.properties if p.api_name == window["property"]), None)
    if prop is None or prop.data_type != PropertyDataType.TIMESERIES:
        return None
    try:
        start = datetime.fromisoformat(str(render(window["start"], parameters)).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(render(window["end"], parameters)).replace("Z", "+00:00"))
    except (TemplateError, ValueError):
        return None
    if start.tzinfo is None or end.tzinfo is None:
        return None
    start += timedelta(seconds=window.get("start_offset_s") or 0)
    end += timedelta(seconds=window.get("end_offset_s") or 0)
    if not start < end or (end - start).total_seconds() > SERIES_WINDOW_LIMIT_S:
        return None
    above = window.get("above")
    with telemetry.connect() as connection:
        row = connection.execute(
            _SERIES_SUMMARY,
            {
                "tenant": tenant_id,
                "object_type": object_type.api_name,
                "object_pk": key,
                "metric": (prop.binding or {}).get("metric"),
                "start": start,
                "end": end,
                "above": above if above is not None else float("inf"),
            },
        ).one()
    out: dict[str, Any] = {
        "property": window["property"],
        "start": _rfc3339(start),
        "end": _rfc3339(end),
        "count": row.n,
        "min": row.lo,
        "max": row.hi,
        "first_at": _rfc3339(row.first_at),
        "last_at": _rfc3339(row.last_at),
        **_gaps(start, end, row.first_at, row.last_at, row.inner_gap),
    }
    if above is not None:
        out["above"] = {
            "threshold": above,
            "count": row.above_n,
            "first_at": _rfc3339(row.above_first),
            "last_at": _rfc3339(row.above_last),
        }
    return out


_COVERED_BY = text(
    "SELECT ST_CoveredBy(a.geometry, b.geometry) FROM ontology.object_instance a, ontology.object_instance b"
    " WHERE a.id = :a AND b.id = :b"
)


def _covered_by(session: Session, inner: Any, outer: Any | None) -> bool | None:
    """Whether every point of one object's geometry lies in another's, computed in PostGIS.

    None when the other object is missing or either has no geometry: unknown, which a
    policy should treat as not covered.
    """
    if outer is None:
        return None
    return session.execute(_COVERED_BY, {"a": inner, "b": outer}).scalar()


# Limits on what `follow` loads for one context object: per link list, and in all.
# Reaching either sets `truncated`, so the policy knows it was not shown everything.
FOLLOW_LIST_LIMIT = 100
FOLLOW_TOTAL_LIMIT = 500


class _Budget:
    def __init__(self, total: int) -> None:
        self.left = total
        self.truncated = False


def _follow(
    session: Session, object_type: ObjectType, key: str, link: str, onward: list[str], budget: _Budget
) -> list[dict[str, Any]]:
    """The objects at the far end of `link`, whole, each with the links in `onward` followed one hop."""
    far_type, found = objects.linked(session, object_type, key, link, limit=FOLLOW_LIST_LIMIT + 1)
    if len(found) > FOLLOW_LIST_LIMIT:
        found = found[:FOLLOW_LIST_LIMIT]
        budget.truncated = True
    out: list[dict[str, Any]] = []
    for f in found:
        if budget.left <= 0:
            budget.truncated = True
            break
        budget.left -= 1
        item = objects.to_out(far_type, *f)
        entry: dict[str, Any] = {
            "object_type": item.object_type,
            "primary_key": item.primary_key,
            "properties": item.properties,
        }
        if onward:
            entry["followed"] = {
                second: _follow(session, far_type, item.primary_key, second, [], budget) for second in onward
            }
        out.append(entry)
    return out


def _decide(
    session: Session,
    opa: OpaClient,
    principal: Principal,
    action: ActionType,
    parameters: dict[str, Any],
    *,
    stage: str,
    requested_by: str | None = None,
    requested_on_behalf_of: str | None = None,
    telemetry: Engine | None = None,
) -> tuple[Decision, dict[str, str]]:
    """Ask the action's policy, keeping the input it was asked on.

    Returns the decision and the reference its audit entries cite: the policy path and
    the SHA-256 of the exact input sent, which `ontology.policy_input` keeps.
    """
    policy_input = {
        "stage": stage,  # "request" | "approval"
        "actor": {
            "id": principal.subject,
            "type": principal.actor_type,
            "roles": sorted(principal.roles),
            "tenant_id": str(principal.tenant_id),
            "username": principal.username,
        },
        "requested_by": requested_by or principal.subject,
        # The human an agent's request was made for (null for people's own requests).
        "requested_on_behalf_of": requested_on_behalf_of if stage == "approval" else principal.on_behalf_of,
        "action": {
            "api_name": action.api_name,
            "version": action.version,
            "requires_approval": action.requires_approval,
            "agent_access": action.agent_access,
        },
        "parameters": parameters,
        "target": _target_snapshot(session, action, parameters),
        # Objects the action type names beyond its target (`policy_context`); {} when none.
        "context": _context_snapshot(session, action, parameters, principal.tenant_id, telemetry),
    }
    body = encode_input(policy_input)
    policy = {"path": action.policy_path, "input": input_digest(body)}
    try:
        decision = opa.decide(action.policy_path, policy_input, body=body)
    except PolicyError as exc:
        audit.record(
            session,
            principal,
            "action.policy_error",
            outcome=AuditOutcome.ERROR,
            resource_type="action_type",
            resource_id=action.api_name,
            details={"stage": stage, "error": str(exc)},
        )
        session.commit()
        raise PolicyUnavailable("the policy engine is unavailable; the action was not executed") from exc

    _keep_input(session, principal, body)
    if decision.revision is not None:
        policy["revision"] = decision.revision
        _keep_bundle(session, opa, decision.revision)
    if not decision.allow:
        audit.record(
            session,
            principal,
            "action.denied",
            outcome=AuditOutcome.DENIED,
            resource_type="action_type",
            resource_id=action.api_name,
            details={
                "stage": stage,
                "reasons": list(decision.reasons),
                "parameters": parameters,
                "policy": policy,
            },
            policy_decision_id=decision.decision_id,
        )
        session.commit()
        raise Denied(
            "action denied by policy", reasons=list(decision.reasons), decision_id=decision.decision_id
        )
    return decision, policy


_KEEP_INPUT = text(
    "INSERT INTO ontology.policy_input (tenant_id, digest, body) VALUES (:tenant, sha256(:body), :body)"
    " ON CONFLICT DO NOTHING"
)


def _keep_input(session: Session, principal: Principal, body: bytes) -> None:
    """Keep one policy input, once, in the caller's transaction (append-only, by digest)."""
    session.execute(_KEEP_INPUT, {"tenant": principal.tenant_id, "body": body})


# Revisions this process has found in the table. Added only once read back there, so a
# transaction that rolls back never leaves a revision believed kept that isn't.
_KEPT_REVISIONS: set[str] = set()


def _keep_bundle(session: Session, opa: OpaClient, revision: str) -> None:
    """Keep the policies of a revision the first time a decision cites it.

    The modules are read from OPA and kept only if they give the revision OPA reported: a
    bundle relabelled without being rebuilt is logged, not believed, and its decisions
    cannot be re-run from the record.
    """
    if revision in _KEPT_REVISIONS:
        return
    if session.scalar(text("SELECT 1 FROM ontology.policy_bundle WHERE revision = :r"), {"r": revision}):
        _KEPT_REVISIONS.add(revision)
        return
    try:
        modules = opa.modules()
    except PolicyError as exc:
        log.error("could not read the policies to keep them", extra={"revision": revision, "error": str(exc)})
        return
    served = policy_bundle.revision(modules.values())
    if served != revision:
        log.error(
            "OPA reports a policy revision its modules do not give; not kept",
            extra={"reported": revision, "served": served, "alert": True},
        )
        return
    session.execute(
        text("INSERT INTO ontology.policy_bundle (revision, body) VALUES (:r, :b) ON CONFLICT DO NOTHING"),
        {"r": revision, "b": policy_bundle.body(modules)},
    )


def policy_bundle_body(session: Session, revision: str) -> bytes | None:
    """The policies a revision names, as kept: {"modules": {...}, "revision": ...}."""
    return session.scalar(
        text("SELECT body FROM ontology.policy_bundle WHERE revision = :r"), {"r": revision}
    )


def policy_input(session: Session, digest: str) -> bytes | None:
    """The input a decision was asked on, exactly as sent: the bytes whose SHA-256 is `digest`."""
    try:
        key = bytes.fromhex(digest)
    except ValueError:
        return None
    if len(key) != 32:
        return None
    return session.scalar(
        text("SELECT body FROM ontology.policy_input WHERE digest = :digest"), {"digest": key}
    )


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def _apply_edit(session: Session, principal: Principal, edit: dict[str, Any], params: dict[str, Any]) -> dict:
    object_type = registry.get_object_type(session, edit["object_type"])
    key = render(edit["target"], params)
    op = edit["op"]
    if op == "create_object":
        return objects.write(
            session, principal, object_type, key, render(edit["assign"], params), mode="create"
        )
    if op == "modify_object":
        return objects.write(
            session, principal, object_type, key, render(edit["assign"], params), mode="merge"
        )
    if op == "delete_object":
        return objects.delete(session, object_type, key)
    far_key = render(edit["link_target"], params)
    if op == "create_link":
        return objects.create_link(session, principal, object_type, key, edit["link_type"], far_key)
    if op == "delete_link":
        return objects.delete_link(session, object_type, key, edit["link_type"], far_key)
    raise Invalid(f"unknown edit operation '{op}'")


def _execute(
    session: Session,
    principal: Principal,
    action: ActionType,
    execution: ActionExecution,
    decision_id: str | None,
    policy: dict[str, str],
) -> None:
    """Apply the edits and queue the write-backs, atomically.

    A failure inside (a missing target, an invalid value) rolls the edits back to a
    savepoint and is recorded on the execution as `failed`; it never half-applies.
    """
    params = execution.parameters
    details: dict[str, Any] = {"action": action.api_name, "parameters": params, "policy": policy}
    try:
        with session.begin_nested():
            changes = [_apply_edit(session, principal, edit, params) for edit in action.edits]
            for spec in action.writeback:
                execution.writebacks.append(
                    WritebackOutbox(
                        tenant_id=principal.tenant_id,
                        connector=spec["connector"],
                        operation=spec["operation"],
                        payload=render(spec["payload"], params),
                    )
                )
            session.flush()
    except (DomainError, TemplateError) as exc:
        execution.status = ExecutionStatus.FAILED
        execution.error = {"message": str(exc)}
        execution.completed_at = datetime.now(UTC)
        audit.record(
            session,
            principal,
            "action.failed",
            outcome=AuditOutcome.ERROR,
            resource_type="action_execution",
            resource_id=str(execution.id),
            details={**details, "error": str(exc)},
            policy_decision_id=decision_id,
        )
        return

    execution.status = ExecutionStatus.SUCCEEDED
    execution.completed_at = datetime.now(UTC)
    audit.record(
        session,
        principal,
        "action.executed",
        resource_type="action_execution",
        resource_id=str(execution.id),
        details={**details, "changes": changes, "writebacks": len(action.writeback)},
        policy_decision_id=decision_id,
    )


# --------------------------------------------------------------------------- #
# Approval
# --------------------------------------------------------------------------- #


def _pending(session: Session, execution_id: uuid.UUID) -> ActionExecution:
    # Lock the row: two people deciding at once must not both find it pending.
    if (
        session.scalar(select(ActionExecution.id).where(ActionExecution.id == execution_id).with_for_update())
        is None
    ):
        raise NotFound(f"action execution '{execution_id}' does not exist")
    execution = get_execution(session, execution_id)
    if execution.status != ExecutionStatus.PENDING_APPROVAL:
        raise Conflict(f"execution is '{execution.status}', not pending approval")
    return execution


def approve(
    session: Session,
    opa: OpaClient,
    principal: Principal,
    execution_id: uuid.UUID,
    *,
    telemetry: Engine | None = None,
) -> ActionExecution:
    """Approve and run a pending execution.

    The policy is evaluated again at approval time against the current state of the
    target, with the approver as actor: what was allowed when requested may no longer be.
    """
    execution = _pending(session, execution_id)
    action = execution.action_type
    if action.version != execution.action_type_version:
        raise Conflict("the action definition changed after this request was made; submit it again")
    decision, policy = _decide(
        session,
        opa,
        principal,
        action,
        execution.parameters,
        telemetry=telemetry,
        stage="approval",
        requested_by=execution.actor_id,
        requested_on_behalf_of=execution.on_behalf_of,
    )
    execution.approved_by = principal.subject
    _execute(session, principal, action, execution, decision.decision_id, policy)
    return execution


def reject(session: Session, principal: Principal, execution_id: uuid.UUID, reason: str) -> ActionExecution:
    execution = _pending(session, execution_id)
    execution.status = ExecutionStatus.REJECTED
    execution.error = {"rejected_by": principal.subject, "reason": reason}
    execution.completed_at = datetime.now(UTC)
    audit.record(
        session,
        principal,
        "action.rejected",
        resource_type="action_execution",
        resource_id=str(execution.id),
        details={"action": execution.action_type.api_name, "reason": reason},
    )
    return execution
