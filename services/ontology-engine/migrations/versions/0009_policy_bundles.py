"""Keep the policies that made each decision: `policy_bundle`.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-01

OPA serves the policies as one bundle whose revision is the SHA-256 of its modules'
sources (s2_common.policy_bundle). Every decision's audit entry cites that revision. The
first time the engine meets a revision, it reads the modules OPA is serving, checks they
give that revision, and keeps them here, so the decision can be re-run later on exactly
the policies that made it, even after they change.

The policies are the platform's, not a tenant's: no tenant column and no row-level
security. Append-only; the application may only read and insert.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


STATEMENTS: list[str] = [
    """\
CREATE TABLE ontology.policy_bundle (
    revision TEXT NOT NULL,
    body     BYTEA NOT NULL,
    kept_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_policy_bundle PRIMARY KEY (revision),
    CONSTRAINT ck_policy_bundle_revision CHECK (revision ~ '^[0-9a-f]{64}$')
)
""",
    """\
CREATE FUNCTION ontology.policy_bundle_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ontology.policy_bundle is append-only: % rejected', TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$
""",
    """\
CREATE TRIGGER policy_bundle_no_rewrite BEFORE UPDATE OR DELETE ON ontology.policy_bundle
    FOR EACH ROW EXECUTE FUNCTION ontology.policy_bundle_immutable()
""",
    """\
CREATE TRIGGER policy_bundle_no_truncate BEFORE TRUNCATE ON ontology.policy_bundle
    FOR EACH STATEMENT EXECUTE FUNCTION ontology.policy_bundle_immutable()
""",
    "REVOKE ALL ON ontology.policy_bundle FROM s2_app",
    "GRANT SELECT, INSERT ON ontology.policy_bundle TO s2_app",
]


def upgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    bind.exec_driver_sql("DROP TABLE ontology.policy_bundle")
    bind.exec_driver_sql("DROP FUNCTION ontology.policy_bundle_immutable()")
