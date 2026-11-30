"""Re-compute an audit entry's hash outside the database. Standard library only.

The database hashes each entry as (migrations/versions/0001_ontology_kernel.py):

    sha256(prev_hash || utf8(jsonb_build_object('id', ..., 'details', ...)::text))

so re-computing it means rendering that object the way PostgreSQL renders `jsonb` as
text: keys ordered shorter first, then bytewise; `", "` and `": "` between items; strings
escaped only for `"`, `\\` and control characters; numbers as `numeric` prints them, never
in exponent form. An entry as `GET /v1/audit` returns it (unredacted) carries every field.

This is the reference. docs/architecture/audit-hash.md describes the format; copies kept
elsewhere (an offline verifier) should be checked against it.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any

# The fields hashed, in the order jsonb_build_object names them (jsonb re-orders them).
HASHED_FIELDS = (
    "id",
    "tenant_id",
    "seq",
    "occurred_at",
    "actor_type",
    "actor_id",
    "on_behalf_of",
    "event_type",
    "resource_type",
    "resource_id",
    "outcome",
    "policy_decision_id",
    "trace_id",
    "details",
)

_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _string(value: str) -> str:
    out = []
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ch < " ":
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _number(value: int | float | Decimal) -> str:
    if isinstance(value, int):
        return str(value)
    # A float came from JSON text such as 30.1 or 1e-05; numeric prints the same value
    # positionally (0.00001), keeping the digits after the point that the text had.
    text = format(Decimal(repr(value)) if isinstance(value, float) else value, "f")
    return text


def jsonb_text(value: Any) -> str:
    """`value` rendered as PostgreSQL renders the equivalent jsonb as text."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float, Decimal)):
        return _number(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list):
        return "[" + ", ".join(jsonb_text(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: (len(k.encode()), k.encode()))
        return "{" + ", ".join(f"{_string(k)}: {jsonb_text(value[k])}" for k in keys) + "}"
    raise TypeError(f"not a JSON value: {type(value).__name__}")


def occurred_at_text(value: str) -> str:
    """The timestamp as hashed: UTC, microseconds, `Z` (to_char ... 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')."""
    from datetime import UTC, datetime

    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def entry_hash(entry: dict[str, Any]) -> str:
    """The hex hash the chain holds for `entry` (an unredacted entry as the API returns it)."""
    fields = {name: entry[name] for name in HASHED_FIELDS}
    fields["occurred_at"] = occurred_at_text(entry["occurred_at"])
    payload = jsonb_text(fields).encode()
    return hashlib.sha256(bytes.fromhex(entry["prev_hash"]) + payload).hexdigest()
