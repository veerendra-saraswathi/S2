"""Client for Open Policy Agent's data API.

Policy contract: the document at `policy_path` exposes

    allow   boolean
    deny    set of human-readable reasons (optional)

The decision is `allow is true AND deny is empty`. Anything else, including an
undefined document or a malformed response, is a denial: the client fails closed.
An unreachable OPA raises PolicyError so the caller can report 503 rather than guess.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

POLICY_PATH_PATTERN = r"^[a-z][a-z0-9_]*(/[a-z][a-z0-9_]*)*$"
_POLICY_PATH = re.compile(POLICY_PATH_PATTERN)


def encode_input(input_doc: dict[str, Any]) -> bytes:
    """The exact bytes sent to OPA for one decision: `{"input": ...}`, keys sorted, compact.

    One encoding, so that what a caller stores, and hashes, is what the policy was given.
    """
    return json.dumps(
        {"input": input_doc}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def input_digest(body: bytes) -> str:
    """SHA-256 of an encoded input, in hex: the name it is kept and cited under."""
    return hashlib.sha256(body).hexdigest()


class PolicyError(Exception):
    """OPA could not be consulted."""


@dataclass(frozen=True, slots=True)
class Decision:
    allow: bool
    reasons: tuple[str, ...] = ()
    decision_id: str | None = None
    # The revision of the policy bundle that decided (OPA's provenance); None when OPA
    # serves loose files rather than a bundle.
    revision: str | None = None


def bundle_revision(body: Any) -> str | None:
    """The bundle revision in a `?provenance` response: one bundle's, or "name=rev;..." for several."""
    bundles = ((body.get("provenance") or {}).get("bundles") or {}) if isinstance(body, dict) else {}
    revisions = {
        name: b.get("revision") for name, b in bundles.items() if isinstance(b, dict) and b.get("revision")
    }
    if not revisions:
        return None
    if len(revisions) == 1:
        return next(iter(revisions.values()))
    return ";".join(f"{name}={rev}" for name, rev in sorted(revisions.items()))


class OpaClient:
    def __init__(self, base_url: str, *, timeout_s: float = 2.0, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)

    def decide(self, policy_path: str, input_doc: dict[str, Any], *, body: bytes | None = None) -> Decision:
        """Ask the policy at `policy_path`. `body`, when given, is `encode_input(input_doc)` already made."""
        if not _POLICY_PATH.fullmatch(policy_path):
            raise PolicyError(f"invalid policy path: {policy_path!r}")
        try:
            response = self._client.post(
                f"/v1/data/{policy_path}",
                params={"provenance": "true"},
                content=body if body is not None else encode_input(input_doc),
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PolicyError(f"policy engine unavailable: {exc}") from exc

        decision_id = body.get("decision_id") if isinstance(body, dict) else None
        revision = bundle_revision(body)
        result = body.get("result") if isinstance(body, dict) else None
        if not isinstance(result, dict):
            return Decision(False, ("policy returned no decision",), decision_id, revision)

        deny = result.get("deny") or []
        reasons = (
            tuple(sorted(str(reason) for reason in deny))
            if isinstance(deny, list)
            else ("malformed deny set",)
        )
        allowed = result.get("allow") is True and not reasons
        if not allowed and not reasons:
            reasons = ("not allowed by policy",)
        return Decision(allowed, reasons, decision_id, revision)

    def modules(self) -> dict[str, str]:
        """Every module OPA is serving: id -> source."""
        try:
            response = self._client.get("/v1/policies")
            response.raise_for_status()
            return {m["id"]: m["raw"] for m in response.json()["result"]}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise PolicyError(f"policy engine unavailable: {exc}") from exc

    def healthy(self) -> bool:
        try:
            return self._client.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    def close(self) -> None:
        self._client.close()
