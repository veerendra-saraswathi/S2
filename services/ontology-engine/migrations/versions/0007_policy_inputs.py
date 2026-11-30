"""Keep what each policy decision was asked: `policy_input`.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30

Every input sent to OPA for an action is kept once, by its SHA-256, exactly as sent. The
audit entry for the decision cites that digest, and the audit chain hashes the entry, so
the chain commits to what the policy saw: an evidence bundle can carry the input, and
anyone can re-run the decision on it offline.

The table is append-only like the audit log: inputs are never edited or removed, and the
application role may only read and insert. The same input twice is kept once.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


STATEMENTS: list[str] = [
    """\
CREATE TABLE ontology.policy_input (
    tenant_id  UUID NOT NULL,
    digest     BYTEA NOT NULL,
    body       BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_policy_input PRIMARY KEY (tenant_id, digest),
    CONSTRAINT ck_policy_input_digest CHECK (digest = sha256(body))
)
""",
    "ALTER TABLE ontology.policy_input ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE ontology.policy_input FORCE ROW LEVEL SECURITY",
    """\
CREATE POLICY tenant_isolation ON ontology.policy_input
    USING      (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
""",
    """\
CREATE FUNCTION ontology.policy_input_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ontology.policy_input is append-only: % rejected', TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$
""",
    """\
CREATE TRIGGER policy_input_no_rewrite BEFORE UPDATE OR DELETE ON ontology.policy_input
    FOR EACH ROW EXECUTE FUNCTION ontology.policy_input_immutable()
""",
    """\
CREATE TRIGGER policy_input_no_truncate BEFORE TRUNCATE ON ontology.policy_input
    FOR EACH STATEMENT EXECUTE FUNCTION ontology.policy_input_immutable()
""",
    "GRANT SELECT, INSERT ON ontology.policy_input TO s2_app",
    "REVOKE UPDATE, DELETE, TRUNCATE ON ontology.policy_input FROM s2_app",
]


def upgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    bind.exec_driver_sql("DROP TABLE ontology.policy_input")
    bind.exec_driver_sql("DROP FUNCTION ontology.policy_input_immutable()")
