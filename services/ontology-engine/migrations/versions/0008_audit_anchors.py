"""Anchors of the audit chain, published outside the database: `audit_anchor`.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30

The action executor's anchorer periodically takes each tenant's chain, checks it, and
writes the Merkle root of its entry hashes to a write-once (object-lock) bucket
(services/action-executor/src/s2_executor/anchor.py). This table is its record of what
it wrote and where: the document's exact bytes, and the bucket, key and version holding
them. It is append-only. The application may only read it; only the executor's role
inserts. The copy in the bucket is the one that counts: the database could be rewritten,
the locked object cannot.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


STATEMENTS: list[str] = [
    """\
CREATE TABLE ontology.audit_anchor (
    tenant_id     UUID NOT NULL,
    tree_size     BIGINT NOT NULL CHECK (tree_size > 0),
    root          BYTEA NOT NULL,
    head_hash     BYTEA NOT NULL,
    body          BYTEA NOT NULL,
    store_bucket  TEXT NOT NULL,
    store_key     TEXT NOT NULL,
    store_version TEXT,
    retain_until  TIMESTAMPTZ NOT NULL,
    anchored_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_audit_anchor PRIMARY KEY (tenant_id, tree_size)
)
""",
    "ALTER TABLE ontology.audit_anchor ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE ontology.audit_anchor FORCE ROW LEVEL SECURITY",
    """\
CREATE POLICY tenant_isolation ON ontology.audit_anchor
    USING      (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
""",
    """\
CREATE FUNCTION ontology.audit_anchor_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ontology.audit_anchor is append-only: % rejected', TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$
""",
    """\
CREATE TRIGGER audit_anchor_no_rewrite BEFORE UPDATE OR DELETE ON ontology.audit_anchor
    FOR EACH ROW EXECUTE FUNCTION ontology.audit_anchor_immutable()
""",
    """\
CREATE TRIGGER audit_anchor_no_truncate BEFORE TRUNCATE ON ontology.audit_anchor
    FOR EACH STATEMENT EXECUTE FUNCTION ontology.audit_anchor_immutable()
""",
    "REVOKE ALL ON ontology.audit_anchor FROM s2_app",
    "GRANT SELECT ON ontology.audit_anchor TO s2_app",
    "GRANT SELECT, INSERT ON ontology.audit_anchor TO s2_executor",
]


def upgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    bind.exec_driver_sql("DROP TABLE ontology.audit_anchor")
    bind.exec_driver_sql("DROP FUNCTION ontology.audit_anchor_immutable()")
