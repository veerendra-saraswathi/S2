"""Documents: store a file under its SHA-256, and read it back checked against it."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from sqlalchemy.orm import Session

from s2_common.auth import Principal
from s2_ontology.api.deps import ONTOLOGY_ADMIN, get_principal, get_session, require_roles
from s2_ontology.api.schemas import DocumentOut
from s2_ontology.domain import documents

router = APIRouter(prefix="/v1/documents", tags=["documents"])

_writers = require_roles("operator", ONTOLOGY_ADMIN)


def _out(document: documents.Document) -> DocumentOut:
    return DocumentOut(
        sha256=document.sha256,
        ref=document.ref,
        size_bytes=document.size_bytes,
        media_type=document.media_type,
        filename=document.filename,
        markings=document.markings,
        stored_by=document.stored_by,
        stored_at=document.stored_at,
    )


@router.post(
    "",
    response_model=DocumentOut,
    status_code=201,
    summary="Store a document",
    description=(
        "The request body is the file, its Content-Type the media type. It is kept in the object store"
        " under its SHA-256, and the answer gives the reference a record uses: `s2-document:sha256:<hex>`."
        " `marking` (repeatable) labels it as a property is labelled: a reader must hold every one, and so"
        " must whoever stores it. Storing the same bytes again answers 200 with the document already kept."
    ),
    responses={200: {"model": DocumentOut, "description": "Already kept"}},
)
def store_document(
    request: Request,
    response: Response,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
    content_type: Annotated[str, Header()] = "application/octet-stream",
    filename: Annotated[str | None, Query(max_length=255)] = None,
    marking: Annotated[list[str], Query()] = [],  # noqa: B006 - FastAPI reads the default, never mutates it
    principal: Principal = Depends(_writers),
    session: Session = Depends(get_session),
) -> DocumentOut:
    document, created = documents.store(
        session,
        principal,
        request.app.state.document_store,
        body,
        media_type=content_type,
        filename=filename,
        marked=marking,
        max_bytes=request.app.state.settings.document_max_bytes,
    )
    session.commit()
    if not created:
        response.status_code = 200
    return _out(document)


@router.get(
    "/{sha256}/info",
    response_model=DocumentOut,
    summary="What is known of a document",
)
def document_info(
    sha256: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
) -> DocumentOut:
    return _out(documents.find(session, principal, sha256)[0])


@router.get(
    "/{sha256}",
    summary="Read a document",
    description=(
        "The file, with its media type. The bytes are checked against the SHA-256 before they are served:"
        " a file changed in the store answers 502, not the changed bytes. 404 for a document that is not"
        " kept or that the caller is not cleared for."
    ),
    response_class=Response,
)
def read_document(
    request: Request,
    sha256: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session),
) -> Response:
    document, body = documents.read(session, principal, request.app.state.document_store, sha256)
    headers = {"X-S2-Sha256": document.sha256}
    if document.filename:
        headers["Content-Disposition"] = f"inline; filename*=UTF-8''{_quote(document.filename)}"
    return Response(content=body, media_type=document.media_type, headers=headers)


def _quote(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")
