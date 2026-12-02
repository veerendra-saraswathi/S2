# Re-computing an audit entry's hash, and the inputs decisions cite

The audit chain is built in PostgreSQL (`migrations/versions/0001_ontology_kernel.py`), and
`GET /v1/audit/verify` re-walks it there. This page is for checking entries **outside** the
database: an evidence bundle taken away and verified on another machine.

## The hash

For each entry, the database stores

```
entry_hash = sha256( prev_hash || utf8( jsonb_build_object(
    'id', 'tenant_id', 'seq', 'occurred_at', 'actor_type', 'actor_id', 'on_behalf_of',
    'event_type', 'resource_type', 'resource_id', 'outcome', 'policy_decision_id',
    'trace_id', 'details' )::text ) )
```

with `prev_hash` the previous entry's `entry_hash` (32 zero bytes for the first), and
`occurred_at` written in UTC as `YYYY-MM-DDTHH:MM:SS.ffffffZ`. `GET /v1/audit` returns every
one of these fields, `prev_hash` and `entry_hash` in hex.

Re-computing it means rendering that object as PostgreSQL renders `jsonb` as text:

- object keys ordered by length in bytes, then bytewise; a key appears once;
- `", "` between items and `": "` after a key;
- strings escaped only for `"`, `\`, `\b`, `\f`, `\n`, `\r`, `\t` and other characters
  below U+0020 (as `\u00XX`, lower-case hex); everything else, `/` and non-ASCII included,
  as is;
- numbers as `numeric` prints them: positional, never with an exponent (`1e-05` is
  `0.00001`), keeping a written `.0`.

`packages/s2-common/src/s2_common/audit_hash.py` is the reference implementation, and
`services/ontology-engine/tests/test_evidence.py` checks it against PostgreSQL and re-hashes a
live chain with it.

An entry the caller is not cleared to read whole comes back `redacted`, and cannot be
re-hashed: whoever exports evidence needs every clearance the record carries.

## What re-hashing proves, and what it doesn't

A re-hashed entry proves its content is the content that hash was computed over. Two
entries with consecutive `seq`, the second's `prev_hash` equal to the first's
`entry_hash`, are linked. Entries far apart in the chain are not linked without every entry
between them, which a bundle for one flight does not carry. Anchors close that gap.

## The policies that decided

OPA serves `policies/` as one bundle whose revision is the SHA-256 of its modules' sources,
sorted, as a compact JSON list (`s2_common.policy_bundle`; paths are not hashed, since a
module's package places it). The engine asks for provenance with each decision and adds the
revision to `details.policy`:

```json
"policy": {"path": "s2/compliance/authorise", "input": "<sha256>", "revision": "<sha256>"}
```

The first time it meets a revision, it reads the modules OPA serves (`GET /v1/policies`) and
keeps them in `ontology.policy_bundle` (append-only), only if they give that revision: a
bundle relabelled without being rebuilt is logged, never kept. `GET
/v1/audit/policy-bundles/{revision}` returns `{"modules": {...}, "revision": ...}`. With the
input and that revision's modules, a decision re-runs on exactly what made it, however the
policies have changed since. Decisions recorded before this have no revision.

## Anchors

The action executor's anchorer (`services/action-executor/src/s2_executor/anchor.py`) takes
each tenant's chain every `S2_ANCHOR_INTERVAL_S` and, if it has grown:

1. checks it: `seq` contiguous from 1, each entry linked to the one before, each new entry
   re-hashing in the database;
2. checks it still holds its last anchor: the Merkle root of the first `tree_size` entry
   hashes must be the root anchored then. A chain rewritten since, even one re-hashed so
   that `audit_verify` passes, fails here, and that tenant is not anchored again until a
   person looks;
3. writes the new root to `S2_ANCHOR_BUCKET` with S3 Object Lock in compliance mode for
   `S2_ANCHOR_RETENTION_DAYS`: nobody, the bucket's owner included, can delete or change
   that version before then;
4. records what it wrote and where in `ontology.audit_anchor` (append-only; only the
   executor's role inserts).

The tree is Certificate Transparency's (RFC 6962): leaves are `SHA-256(0x00 || entry_hash)`
in `seq` order, nodes `SHA-256(0x01 || left || right)`, split at the largest power of two
below the size. The anchor document, as written:

```json
{"anchored_at":"...","format":"s2-audit-anchor/2","head_hash":"...",
 "previous":{"consistency":["...","..."],"root":"...","tree_size":13703},
 "root":"...","tenant_id":"...","tree_size":13763}
```

`previous` is the tenant's anchor before this one, and `consistency` the proof (RFC 9162
2.1.4) that this tree extends it. A tenant's first anchor has none, nor do anchors written
before format `/2`.

`GET /v1/audit/anchors` lists them; `GET /v1/audit/proofs?tree_size=N&seq=...` returns each
entry's hash and its audit path (RFC 9162) in the tree of the first `N` entries.
`packages/s2-common/src/s2_common/merkle.py` is the reference. An entry with a proof that
reaches an anchor's root was in the chain when that anchor was written, and since the
anchor can't be changed, the chain can't since have been rewritten to drop or alter it
without the next anchor failing.

### The anchored history only grows

The anchorer's own check (step 2) runs on what the database shows it. The links let anyone
check it without either. This is the history tree of Crosby and Wallach ("Efficient Data
Structures for Tamper-Evident Logging", USENIX Security 2009): each anchor is a commitment to
a version of the log, and a consistency proof, their incremental proof, shows a later
version holds an earlier one unchanged, in about log2(n) hashes. Walking a tenant's
anchors in the bucket in order and checking each link (S1.a's
`tools/evidence/check_history.py`) shows that no anchored entry was ever dropped or changed
between anchors. If the anchorer were made to write a root for a rewritten chain, its link
would fail there, even though the bucket accepted it.

`GET /v1/audit/consistency?first=M&second=N` gives the proof between any two sizes, for
anchors without a link (format `/1`) or for an auditor who kept an older anchor of their
own. The proof is checked against roots the auditor already holds, so S2 is not trusted
for it.

That holds only if the bucket is out of reach of whoever could rewrite the database: a
bucket in another account, under another administrator. On the Compose stack it is the
local object store (`s2-audit-anchors`, locked 7 days), which shows the mechanism but sits
on the same machine.

## The inputs decisions cite

Every policy decision on an action keeps its input. The engine encodes the input once
(`s2_common.opa.encode_input`: `{"input": ...}`, keys sorted, compact, UTF-8), sends those
bytes to OPA, and stores them in `ontology.policy_input` under their SHA-256. The table is
append-only. The decision's audit entries (`action.denied`, `action.requested`,
`action.executed`) cite it in `details.policy`:

```json
"policy": {"path": "s2/compliance/authorise", "input": "<sha256 hex>"}
```

Because the entry is hashed into the chain, the chain commits to exactly what the policy
was asked. `GET /v1/audit/policy-inputs/{sha256}` returns the bytes unchanged, to auditors
cleared for every marking on every object in them; nothing in them can be redacted without
breaking the digest. With the input and the policy, anyone can re-run the decision:

```
opa eval -d policies/ -I 'data.s2.compliance.authorise' < input.json
```

Entries written before this was added have no `details.policy`. Their inputs were not kept.

