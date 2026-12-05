"""Pydantic contracts: what the API accepts and returns, and what an ontology pack
(ontologies/<pack>/pack.yaml) deserialises into.

Checks that need only the pack itself live here. Checks that need the registry (does
that object type exist, is that property writable) live in domain/registry.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_serializer, model_validator

from s2_common.opa import POLICY_PATH_PATTERN
from s2_ontology.db.models import (
    CAMEL,
    GEO_TYPES,
    PASCAL,
    ActorType,
    AgentAccess,
    AuditOutcome,
    Cardinality,
    ExecutionStatus,
    LifecycleStatus,
    OutboxStatus,
    PropertyDataType,
)

PascalName = Annotated[str, StringConstraints(pattern=PASCAL)]
CamelName = Annotated[str, StringConstraints(pattern=CAMEL)]
PolicyPath = Annotated[str, StringConstraints(pattern=POLICY_PATH_PATTERN)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Definitions (ontology packs)
# --------------------------------------------------------------------------- #


class PropertyTypeIn(_In):
    api_name: CamelName
    display_name: str
    description: str | None = None
    data_type: PropertyDataType
    is_array: bool = False
    is_primary_key: bool = False
    is_title: bool = False
    is_required: bool = False
    unit: str | None = None
    source_column: str | None = None
    binding: dict[str, Any] | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    markings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> PropertyTypeIn:
        kind = self.data_type
        if kind == PropertyDataType.TIMESERIES:
            if not (self.binding and isinstance(self.binding.get("metric"), str)):
                raise ValueError(f"{self.api_name}: a timeseries property needs binding.metric")
            if self.is_required:
                raise ValueError(f"{self.api_name}: a timeseries property cannot be required")
        if self.is_array and (kind == PropertyDataType.TIMESERIES or kind in GEO_TYPES):
            raise ValueError(f"{self.api_name}: a {kind.value} property cannot be an array")
        if self.is_primary_key:
            if kind not in (PropertyDataType.STRING, PropertyDataType.INTEGER) or self.is_array:
                raise ValueError(f"{self.api_name}: the primary key must be a scalar string or integer")
            self.is_required = True
        return self


class ObjectTypeIn(_In):
    api_name: PascalName
    display_name: str
    description: str | None = None
    backing_dataset: str | None = None
    markings: list[str] = Field(default_factory=list)
    ui: dict[str, Any] = Field(default_factory=dict)
    properties: list[PropertyTypeIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> ObjectTypeIn:
        names = [p.api_name for p in self.properties]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.api_name}: duplicate property api_name")
        if sum(p.is_primary_key for p in self.properties) != 1:
            raise ValueError(f"{self.api_name}: exactly one property must be the primary key")
        if any(p.is_primary_key and p.markings for p in self.properties):
            # It would hide an object's identity from people who can see the object.
            raise ValueError(f"{self.api_name}: the primary key cannot carry markings; mark the type instead")
        if sum(p.is_title for p in self.properties) > 1:
            raise ValueError(f"{self.api_name}: at most one property may be the title")
        if sum(p.data_type in GEO_TYPES for p in self.properties) > 1:
            # An object has one geometry column.
            raise ValueError(f"{self.api_name}: at most one geopoint/geoshape property is supported")
        return self


class LinkTypeIn(_In):
    api_name: CamelName
    display_name: str
    reverse_api_name: CamelName
    reverse_display_name: str
    description: str | None = None
    source_object_type: PascalName
    target_object_type: PascalName
    cardinality: Cardinality


class OntologyEdit(_In):
    """One step of an action. String values may reference inputs as `{{ params.<name> }}`."""

    op: Literal["create_object", "modify_object", "delete_object", "create_link", "delete_link"]
    object_type: PascalName  # the type being edited; for link edits, the link's source type
    target: str  # primary key of the object (for link edits: the source object)
    assign: dict[str, Any] = Field(default_factory=dict)  # create_object / modify_object
    link_type: CamelName | None = None  # link edits: the link's forward name
    link_target: str | None = None  # link edits: primary key of the object at the far end

    @model_validator(mode="after")
    def _check(self) -> OntologyEdit:
        is_link = self.op in ("create_link", "delete_link")
        if is_link and not (self.link_type and self.link_target):
            raise ValueError(f"{self.op}: requires link_type and link_target")
        if not is_link and (self.link_type or self.link_target):
            raise ValueError(f"{self.op}: link_type and link_target only apply to link edits")
        if self.op == "modify_object" and not self.assign:
            raise ValueError("modify_object: assign must set at least one property")
        if self.op not in ("create_object", "modify_object") and self.assign:
            raise ValueError(f"{self.op}: does not take assign")
        return self


class WritebackSpec(_In):
    connector: str = Field(min_length=1)  # cmms, sap-pm, samanvaya-fleet
    operation: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)


class SeriesWindow(_In):
    """A summary of one of a context object's time-series properties over a window.

    S2 computes it from its own telemetry store, so a policy can judge on what the object
    reported rather than on figures the caller supplies. The window is [start + start_offset_s,
    end + end_offset_s), where `start` and `end` are RFC 3339 times, usually from the action's
    parameters (`{{ params.takeoffAt }}`). The policy sees, under `series.<name>`:

        {"start": ..., "end": ..., "count": n, "min": x, "max": y, "first_at": t, "last_at": t,
         "max_gap_s": g, "lead_gap_s": g, "tail_gap_s": g,
         "above": {"threshold": a, "count": n, "first_at": t, "last_at": t}}

    The gaps say how long the window went without a reading: `lead_gap_s` from its start to
    the first reading, `tail_gap_s` from the last reading to its end, `max_gap_s` the longest
    stretch without one, edges included (each is the window's length when it has no readings).
    A summary cannot tell a quiet stretch from a missing one, so a policy that reads "nothing
    above" as "stayed below" should also require the gaps to be short.

    `above` (only when `above` is set) counts the points strictly above it and gives the first
    and last. The entry is null when the window cannot be read, is backwards, or is longer
    than SERIES_WINDOW_LIMIT_S, or when no telemetry store is configured: unknown, which a
    policy should refuse on.
    """

    property: CamelName
    start: str
    end: str
    start_offset_s: float = 0
    end_offset_s: float = 0
    above: float | None = None


class PolicyContextRef(_In):
    """An object an action's parameters name, shown to its policy beside the target.

    The policy sees it as `input.context.<name>`: its properties and, for each listed
    link, the primary keys at the far end. It is null when the object does not exist.

    `follow` shows the policy linked objects whole, not just their keys: for each link
    named, the objects at the far end with their properties, and from each of those the
    objects at the far end of the links listed against it. Two hops at most, for example
    `{"subsystems": ["anomalies"], "registrations": []}`. The policy sees them under
    `followed`, and `truncated` is true when a limit cut a list short, so a policy can
    refuse rather than judge from part of the record.

    `covered_by` names other entries whose geometry should contain this one's, such as a
    flight's track and its permitted area.
    """

    object_type: PascalName
    key: str  # primary key; may reference inputs as `{{ params.<name> }}`
    links: list[CamelName] = Field(default_factory=list)  # forward or reverse names
    follow: dict[CamelName, list[CamelName]] = Field(default_factory=dict)
    # Other entries of the same policy_context whose geometry should contain this one's.
    # The policy sees `covered_by: {<entry>: true | false | null}`, computed in PostGIS
    # (ST_CoveredBy); null when either object or geometry is missing.
    covered_by: list[CamelName] = Field(default_factory=list)
    # Summaries of this object's time-series properties over windows, computed by S2.
    series: dict[CamelName, SeriesWindow] = Field(default_factory=dict)


class ActionTypeIn(_In):
    api_name: CamelName
    display_name: str
    description: str | None = None
    target_object_type: PascalName | None = None
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    edits: list[OntologyEdit] = Field(min_length=1)
    writeback: list[WritebackSpec] = Field(default_factory=list)
    policy_path: PolicyPath = "s2/actions/standard"
    # Objects the policy needs beside the target, such as the evidence a step names.
    policy_context: dict[CamelName, PolicyContextRef] = Field(default_factory=dict)
    requires_approval: bool = False
    agent_access: AgentAccess = AgentAccess.NONE

    @model_validator(mode="after")
    def _check(self) -> ActionTypeIn:
        if self.agent_access == AgentAccess.PROPOSE and not self.requires_approval:
            raise ValueError(f"{self.api_name}: an agent-proposable action must require human approval")
        return self


TriageOp = Literal["eq", "ne", "lt", "le", "gt", "ge", "in"]


class TriageConditionIn(_In):
    """One test on a property. On a time series it applies to the latest reading, which must
    be at most `max_age_s` old (default 15 minutes); an older or missing reading fails it."""

    property: CamelName
    op: TriageOp
    value: Any
    max_age_s: int | None = Field(default=None, ge=1, le=7 * 86400)


class TriageRuleIn(_In):
    api_name: CamelName
    display_name: str
    description: str | None = None
    object_type: PascalName
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    when: list[TriageConditionIn] = Field(min_length=1)  # all must hold
    actions: list[CamelName] = Field(default_factory=list)  # offered on each item


class OntologyPack(_In):
    """A reviewable, versioned bundle of definitions."""

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    version: str
    description: str | None = None
    requires: list[str] = Field(default_factory=list)  # packs that must be applied first
    object_types: list[ObjectTypeIn] = Field(default_factory=list)
    link_types: list[LinkTypeIn] = Field(default_factory=list)
    action_types: list[ActionTypeIn] = Field(default_factory=list)
    triage_rules: list[TriageRuleIn] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


class Provenance(_In):
    """Where a write came from, when a pipeline made it. Recorded in the audit entry."""

    dataset: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)+$", examples=["assets.commercial_drone"])
    # A string: Iceberg snapshot ids are 64-bit and do not survive JSON numbers in a browser.
    snapshot_id: str = Field(pattern=r"^-?[0-9]{1,20}$")
    branch: str = Field(default="main", min_length=1, max_length=200)
    run_id: str | None = Field(default=None, max_length=200)


class ObjectWrite(_In):
    properties: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance | None = None


class LinkWrite(_In):
    target_primary_key: str = Field(min_length=1)


RATIONALE_MAX = 4000


class ActionRequest(_In):
    parameters: dict[str, Any] = Field(default_factory=dict)
    # Why. Shown to the approver and kept in the audit log. Required from agents.
    rationale: str | None = Field(default=None, max_length=RATIONALE_MAX)


class RejectRequest(_In):
    reason: str = Field(min_length=1, max_length=2000)


# --------------------------------------------------------------------------- #
# Responses
# --------------------------------------------------------------------------- #


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Me(BaseModel):
    subject: str
    username: str | None
    tenant_id: uuid.UUID
    roles: list[str]
    actor_type: str
    on_behalf_of: str | None


class PropertyTypeOut(_Out):
    api_name: str
    display_name: str
    description: str | None
    data_type: PropertyDataType
    is_array: bool
    is_primary_key: bool
    is_title: bool
    is_required: bool
    unit: str | None
    source_column: str | None
    binding: dict[str, Any] | None
    constraints: dict[str, Any]
    markings: list[str]
    status: LifecycleStatus


class ObjectTypeOut(_Out):
    api_name: str
    display_name: str
    description: str | None
    status: LifecycleStatus
    version: int
    backing_dataset: str | None
    markings: list[str]
    ui: dict[str, Any]
    properties: list[PropertyTypeOut]


class LinkTypeOut(BaseModel):
    api_name: str
    display_name: str
    reverse_api_name: str
    reverse_display_name: str
    description: str | None
    source_object_type: str
    target_object_type: str
    cardinality: Cardinality
    status: LifecycleStatus


class ActionTypeOut(BaseModel):
    api_name: str
    display_name: str
    description: str | None
    target_object_type: str | None
    status: LifecycleStatus
    version: int
    parameters: dict[str, Any]
    edits: list[dict[str, Any]]
    writeback: list[dict[str, Any]]
    policy_path: str
    policy_context: dict[str, Any]
    requires_approval: bool
    agent_access: AgentAccess


class PackApplied(BaseModel):
    pack: str
    version: str
    created: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)


class ObjectOut(BaseModel):
    object_type: str
    primary_key: str
    properties: dict[str, Any]
    version: int
    created_at: datetime
    updated_at: datetime


class TimeseriesPoint(BaseModel):
    time: datetime
    value: float


class TimeseriesOut(BaseModel):
    object_type: str
    primary_key: str
    property: str
    metric: str
    unit: str | None
    points: list[TimeseriesPoint]


class PositionPoint(BaseModel):
    time: datetime
    lon: float
    lat: float
    alt_m: float | None
    heading_deg: float | None
    speed_mps: float | None


class DocumentOut(BaseModel):
    sha256: str
    ref: str  # what a record's media_ref holds: s2-document:sha256:<hex>
    size_bytes: int
    media_type: str
    filename: str | None
    markings: list[str]
    stored_by: str
    stored_at: datetime


class PositionsOut(BaseModel):
    object_type: str
    primary_key: str
    points: list[PositionPoint]


class LatestPosition(PositionPoint):
    primary_key: str


class LatestPositionsOut(BaseModel):
    object_type: str
    as_of: datetime  # the server's clock, so a client can age each fix without trusting its own
    positions: list[LatestPosition]


class LatestReading(TimeseriesPoint):
    primary_key: str


class LatestReadingsOut(BaseModel):
    object_type: str
    property: str
    metric: str
    unit: str | None
    as_of: datetime  # the server's clock, so a client can age each reading without trusting its own
    readings: list[LatestReading]


class WritebackOut(_Out):
    id: uuid.UUID
    connector: str
    operation: str
    payload: dict[str, Any]
    status: OutboxStatus
    attempts: int
    delivered_at: datetime | None


class ActionExecutionOut(BaseModel):
    id: uuid.UUID
    action: str
    action_type_version: int
    status: ExecutionStatus
    parameters: dict[str, Any]
    actor_type: ActorType
    actor_id: str
    on_behalf_of: str | None = None
    rationale: str | None = None
    approved_by: str | None
    policy_decision_id: str | None
    error: dict[str, Any] | None
    created_at: datetime
    completed_at: datetime | None
    writebacks: list[WritebackOut]


class AuditEntryOut(_Out):
    # id, tenant_id and prev_hash are hashed into entry_hash with the fields below, so a
    # holder of an unredacted entry can re-compute its hash (docs/architecture/audit-hash.md).
    id: uuid.UUID
    tenant_id: uuid.UUID
    seq: int
    occurred_at: datetime
    actor_type: ActorType
    actor_id: str
    on_behalf_of: str | None
    event_type: str
    resource_type: str | None
    resource_id: str | None
    outcome: AuditOutcome
    policy_decision_id: str | None
    trace_id: str | None
    details: dict[str, Any]
    entry_hash: bytes
    # True when markings took something out of `details` (or out of resource_id) for this
    # caller. `entry_hash` is over the stored entry, so a redacted entry cannot be
    # re-hashed by the client; GET /v1/audit/verify checks the stored chain.
    redacted: bool = False

    prev_hash: bytes

    @field_serializer("entry_hash", "prev_hash")
    def _hex(self, value: bytes) -> str:
        return value.hex()


class AuditAnchorOut(BaseModel):
    """An anchor of the audit chain: the Merkle root of its first `tree_size` entry hashes,
    as written to a write-once bucket. `body` is that object's exact text."""

    tree_size: int
    root: str
    head_hash: str
    anchored_at: datetime
    retain_until: datetime
    store_bucket: str
    store_key: str
    store_version: str | None
    body: str


class InclusionProof(BaseModel):
    seq: int
    entry_hash: str
    path: list[str]  # sibling hashes, leaf-most first (RFC 9162)


class InclusionProofs(BaseModel):
    tree_size: int
    root: str
    proofs: list[InclusionProof]


class ConsistencyProof(BaseModel):
    first: int
    second: int
    first_root: str
    second_root: str
    path: list[str]  # RFC 9162 2.1.4; empty when first == second


class AuditVerification(BaseModel):
    entries: int
    verified: bool
    first_bad_seq: int | None


# --------------------------------------------------------------------------- #
# Triage
# --------------------------------------------------------------------------- #


class TriageRuleOut(BaseModel):
    api_name: str
    display_name: str
    description: str | None
    object_type: str
    severity: str
    conditions: list[dict[str, Any]]
    actions: list[str]
    version: int


class Evidence(BaseModel):
    property: str
    op: str
    expected: Any
    actual: Any
    observed_at: datetime | None = None  # time series: when the latest reading was taken


class TriageItemOut(BaseModel):
    object: ObjectOut
    evidence: list[Evidence]


class TriageQueueOut(BaseModel):
    rule: TriageRuleOut
    count: int
    # Set when the queue could not be evaluated fully (no telemetry store for a series rule).
    warning: str | None = None
    items: list[TriageItemOut] | None = None  # only when one queue is asked for
