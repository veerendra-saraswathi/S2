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
between them, which a bundle for one flight does not carry. And the chain is not yet anchored
outside the database, so the hashes are only as trustworthy as the copy they came from.
Comparing a bundle's hashes with `GET /v1/audit` on the live system, or with a head hash
recorded elsewhere, closes that gap.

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
