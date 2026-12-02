"""Documents kept by their SHA-256: `document`.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02

A certificate, a permit or an insurance policy is a file. The engine keeps each in the
object store under its SHA-256 (POST /v1/documents) and records it here: who stored it,
when, its size and media type, its markings, and where it is. A record refers to it by
`s2-document:sha256:<hex>`, and since that reference goes through an action's parameters
into the audit chain, the chain commits to the file's digest: the file can be checked
against the record without trusting the store.

Append-only, per tenant. The application may read and insert; nothing may change or
remove a row. Markings decide who may read the file, as for a property.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


STATEMENTS: list[str] = [
    """\
CREATE TABLE ontology.document (
    tenant_id     UUID NOT NULL,
    sha256        TEXT NOT NULL,
    size_bytes    BIGINT NOT NULL CHECK (size_bytes >= 0),
    media_type    TEXT NOT NULL,
    filename      TEXT,
    markings      TEXT[] NOT NULL DEFAULT '{}',
    store_bucket  TEXT NOT NULL,
    store_key     TEXT NOT NULL,
    stored_by     TEXT NOT NULL,
    stored_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_document PRIMARY KEY (tenant_id, sha256),
    CONSTRAINT ck_document_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$')
)
""",
    "ALTER TABLE ontology.document ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE ontology.document FORCE ROW LEVEL SECURITY",
    """\
CREATE POLICY tenant_isolation ON ontology.document
    USING      (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('s2.tenant_id', true), '')::uuid)
""",
    """\
CREATE FUNCTION ontology.document_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ontology.document is append-only: % rejected', TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$
""",
    """\
CREATE TRIGGER document_no_rewrite BEFORE UPDATE OR DELETE ON ontology.document
    FOR EACH ROW EXECUTE FUNCTION ontology.document_immutable()
""",
    """\
CREATE TRIGGER document_no_truncate BEFORE TRUNCATE ON ontology.document
    FOR EACH STATEMENT EXECUTE FUNCTION ontology.document_immutable()
""",
    "GRANT SELECT, INSERT ON ontology.document TO s2_app",
    "REVOKE UPDATE, DELETE, TRUNCATE ON ontology.document FROM s2_app",
]


def upgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    for statement in STATEMENTS:
        bind.exec_driver_sql(statement)


def downgrade() -> None:
    bind = op.get_bind().execution_options(no_parameters=True)
    bind.exec_driver_sql("DROP TABLE ontology.document")
    bind.exec_driver_sql("DROP FUNCTION ontology.document_immutable()")
