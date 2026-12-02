"""Documents: files kept in the object store under their SHA-256.

A certificate, permit or insurance policy is stored once (`store`), recorded in
`ontology.document`, and referred to from records as `s2-document:sha256:<hex>` (a
`media_ref` value). The reference goes through an action's parameters into the audit
chain, so the chain commits to the file's digest; `read` checks the bytes still hash to
it, so a file changed in the store is refused rather than served.

Markings decide who may read a file, as for a property: a caller must hold every one.
A file the caller may not read answers exactly as one that does not exist.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from s2_common.auth import Principal
from s2_ontology.db.models import AuditOutcome, ObjectType, PropertyDataType
from s2_ontology.domain import audit, markings
from s2_ontology.domain.errors import DomainError, Invalid, NotFound

PREFIX = "s2-document:"
REF = re.compile(r"^s2-document:sha256:(?P<sha256>[0-9a-f]{64})$")
MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
MARKING = re.compile(r"^[a-z0-9][a-z0-9:_-]*$")


class DocumentsUnavailable(DomainError):
    status_code = 503


class StoreCorrupt(DomainError):
    """The store returned nothing, or bytes that are not the document's."""

    status_code = 502


class DocumentStore(Protocol):
    bucket: str

    def put(self, key: str, body: bytes, media_type: str) -> None: ...

    def get(self, key: str) -> bytes | None: ...


class S3DocumentStore:
    """A bucket in the S3 API (SeaweedFS on the Compose stack), created on first use."""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint: str | None,
        access_key: str | None,
        secret_key: str | None,
        region: str,
    ) -> None:
        import boto3  # only documents need it

        self.bucket = bucket
        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )
        self._ready = False

    def _ensure(self) -> None:
        if self._ready:
            return
        from botocore.exceptions import ClientError

        try:
            self._s3.head_bucket(Bucket=self.bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self.bucket)
        self._ready = True

    def put(self, key: str, body: bytes, media_type: str) -> None:
        self._ensure()
        self._s3.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType=media_type)

    def get(self, key: str) -> bytes | None:
        from botocore.exceptions import ClientError

        self._ensure()
        try:
            return self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return None
            raise


@dataclass(frozen=True)
class Document:
    sha256: str
    size_bytes: int
    media_type: str
    filename: str | None
    markings: list[str]
    stored_by: str
    stored_at: Any

    @property
    def ref(self) -> str:
        return f"{PREFIX}sha256:{self.sha256}"


_COLUMNS = "sha256, size_bytes, media_type, filename, markings, stored_by, stored_at"


def _row(session: Session, sha256: str) -> Any:
    return session.execute(
        text(f"SELECT {_COLUMNS}, store_key FROM ontology.document WHERE sha256 = :s"), {"s": sha256}
    ).one_or_none()


def _document(row: Any) -> Document:
    return Document(
        row.sha256,
        row.size_bytes,
        row.media_type,
        row.filename,
        list(row.markings),
        row.stored_by,
        row.stored_at,
    )


def store(
    session: Session,
    principal: Principal,
    store: DocumentStore | None,
    body: bytes,
    *,
    media_type: str,
    filename: str | None,
    marked: Iterable[str],
    max_bytes: int,
) -> tuple[Document, bool]:
    """Keep `body` under its SHA-256. Returns (document, created).

    Storing the same bytes again returns the document already kept, unchanged: its
    markings and who stored it are those of the first time.
    """
    if store is None:
        raise DocumentsUnavailable("no document store is configured (S2_DOCUMENT_BUCKET)")
    if not body:
        raise Invalid("a document cannot be empty")
    if len(body) > max_bytes:
        raise Invalid(f"a document may be at most {max_bytes} bytes; this one is {len(body)}")
    media_type = media_type.split(";")[0].strip().lower()
    if not MEDIA_TYPE.match(media_type):
        raise Invalid(f"'{media_type}' is not a media type")
    labels = sorted(set(marked))
    bad = [m for m in labels if not MARKING.match(m)]
    if bad:
        raise Invalid(f"not markings: {bad}")
    if not markings.cleared(principal, labels):
        # One cannot store what one could not read back.
        raise Invalid(f"you are not cleared for every marking you gave: {labels}")
    if filename is not None:
        filename = filename.strip()[:255] or None

    sha256 = hashlib.sha256(body).hexdigest()
    existing = _row(session, sha256)
    if existing is not None:
        return _document(existing), False

    key = f"documents/{principal.tenant_id}/{sha256[:2]}/{sha256}"
    store.put(key, body, media_type)
    session.execute(
        text(
            "INSERT INTO ontology.document (tenant_id, sha256, size_bytes, media_type, filename, markings,"
            " store_bucket, store_key, stored_by)"
            " VALUES (:t, :s, :n, :m, :f, :k, :b, :key, :by)"
        ),
        {
            "t": principal.tenant_id,
            "s": sha256,
            "n": len(body),
            "m": media_type,
            "f": filename,
            "k": labels,
            "b": store.bucket,
            "key": key,
            "by": principal.subject,
        },
    )
    audit.record(
        session,
        principal,
        "document.stored",
        outcome=AuditOutcome.SUCCESS,
        resource_type="Document",
        resource_id=sha256,
        details={
            "sha256": sha256,
            "size_bytes": len(body),
            "media_type": media_type,
            "filename": filename,
            "markings": labels,
        },
    )
    return _document(_row(session, sha256)), True


def find(session: Session, principal: Principal, sha256: str) -> tuple[Document, str]:
    """The document and its store key, or NotFound if it is not kept or not readable."""
    row = _row(session, sha256) if re.fullmatch(r"[0-9a-f]{64}", sha256) else None
    if row is None or not markings.cleared(principal, row.markings):
        raise NotFound(f"no document {sha256}")
    return _document(row), row.store_key


def read(
    session: Session, principal: Principal, store: DocumentStore | None, sha256: str
) -> tuple[Document, bytes]:
    """The document's bytes, checked against its digest."""
    document, key = find(session, principal, sha256)
    if store is None:
        raise DocumentsUnavailable("no document store is configured (S2_DOCUMENT_BUCKET)")
    body = store.get(key)
    if body is None:
        raise StoreCorrupt(f"document {sha256} is recorded but missing from the store")
    if hashlib.sha256(body).hexdigest() != sha256:
        raise StoreCorrupt(
            f"the store holds bytes for document {sha256} that do not hash to it; refusing them"
        )
    return document, body


def refs_in(object_type: ObjectType, properties: dict[str, Any]) -> set[str]:
    """The digests of the documents that an object's media_ref values name."""
    out: set[str] = set()
    kinds = {p.api_name: p.data_type for p in object_type.properties}
    for name, value in properties.items():
        if kinds.get(name) != PropertyDataType.MEDIA_REF or value is None:
            continue
        for item in value if isinstance(value, list) else [value]:
            match = REF.match(item) if isinstance(item, str) else None
            if match:
                out.add(match["sha256"])
    return out


def require_stored(session: Session, object_type: ObjectType, properties: dict[str, Any]) -> None:
    """Refuse a record that names a document this tenant has not stored."""
    wanted = refs_in(object_type, properties)
    if not wanted:
        return
    kept = set(
        session.scalars(
            text("SELECT sha256 FROM ontology.document WHERE sha256 = ANY(:s)"), {"s": sorted(wanted)}
        )
    )
    missing = sorted(wanted - kept)
    if missing:
        raise Invalid(f"{object_type.api_name}: names documents that are not stored: {missing}")
