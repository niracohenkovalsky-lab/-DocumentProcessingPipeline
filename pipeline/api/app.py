"""HTTP API. It saves commands and reads results. It never extracts or classifies."""

import base64
import logging
from typing import Annotated

import psycopg
from fastapi import FastAPI, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from pipeline.api.api_error import ApiError
from pipeline.api.schemas.all_tokens_query import AllTokensQuery
from pipeline.api.schemas.cursor import Cursor
from pipeline.api.schemas.process_request import ProcessRequest
from pipeline.api.schemas.rerun_request import RerunRequest
from pipeline.api.schemas.run_response import RunResponse
from pipeline.api.schemas.status_response import StatusResponse
from pipeline.api.schemas.token_page import TokenPage
from pipeline.api.schemas.token_query import TokenQuery
from pipeline.domain.types import DOCUMENT_ID_PATTERN
from pipeline.storage.document_not_found import DocumentNotFound
from pipeline.storage.run_conflict import RunConflict
from pipeline.storage.run_info import RunInfo
from pipeline.storage.store import Store

log = logging.getLogger(__name__)

MAX_TEXT_BYTES = 1_048_576

DocumentId = Annotated[str, Path(pattern=DOCUMENT_ID_PATTERN)]


def create_app(store: Store) -> FastAPI:
    app = FastAPI(title="Document processing pipeline")
    _add_error_handlers(app)

    # Handlers are plain `def`: the database calls block, so FastAPI runs them in threads.

    @app.post("/process", status_code=202)
    def process(body: ProcessRequest, response: Response) -> RunResponse:
        _check_size(body.text)
        return _run_response(store.submit(body.document_id, body.text), response)

    @app.post("/documents/{document_id}/rerun", status_code=202)
    def rerun(document_id: DocumentId, body: RerunRequest, response: Response) -> RunResponse:
        _check_size(body.text or "")
        run = store.rerun(document_id, body.expected_run_id, body.mode, body.text)
        return _run_response(run, response)

    @app.get("/documents/{document_id}/status")
    def status(document_id: DocumentId) -> StatusResponse:
        return store.get_status(document_id)

    @app.get("/documents/{document_id}/tokens")
    def document_tokens(document_id: DocumentId,
                        query: Annotated[TokenQuery, Query()]) -> TokenPage:
        store.get_status(document_id)  # 404 for an unknown document
        return _token_page(store, query, document_id)

    @app.get("/tokens")
    def all_tokens(query: Annotated[AllTokensQuery, Query()]) -> TokenPage:
        return _token_page(store, query, query.document_id)

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        if not store.is_ready():
            raise ApiError(503, "DATABASE_UNAVAILABLE", "The database schema is missing.")
        return {"status": "ok"}

    return app


def _check_size(text: str) -> None:
    # shortcut: runs after the whole body is in memory, use a proxy limit for public traffic.
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise ApiError(413, "TEXT_TOO_LARGE", f"text is limited to {MAX_TEXT_BYTES} bytes.")


def _run_response(run: RunInfo, response: Response) -> RunResponse:
    """202 when there is new work, 200 when the request changed nothing."""
    url = f"/documents/{run.document_id}/status"
    response.status_code = 202 if run.changed else 200
    response.headers["Location"] = url
    return RunResponse(document_id=run.document_id, run_id=run.run_id, status=run.status,
                       status_url=url)


def _token_page(store: Store, query: TokenQuery, document_id: str | None) -> TokenPage:
    filters = query.model_dump(include={"classification", "entity_type", "page", "status"},
                               exclude_none=True)
    if document_id:
        filters["document_id"] = document_id
    cursor = _read_cursor(query.cursor, filters) if query.cursor else None
    # One extra row tells us if there is a next page.
    rows = store.list_tokens(
        limit=query.limit + 1, **filters,
        after=(cursor.document_id, cursor.seq) if cursor else None,
        expected_run_id=cursor.run_id if cursor else None)
    items, next_cursor = rows[:query.limit], None
    if len(rows) > query.limit:
        last = items[-1]
        next_cursor = _write_cursor(Cursor(
            document_id=last["document_id"], seq=last["seq"], filters=filters,
            run_id=last["run_id"]))
    return TokenPage(items=items, next_cursor=next_cursor)


def _write_cursor(cursor: Cursor) -> str:
    return base64.urlsafe_b64encode(cursor.model_dump_json().encode()).decode()


def _read_cursor(value: str, filters: dict) -> Cursor:
    """A cursor comes from the client, so it is checked like any other input."""
    try:
        cursor = Cursor.model_validate_json(base64.urlsafe_b64decode(value))
    except ValueError:
        cursor = None
    if cursor is None or cursor.filters != filters:
        raise ApiError(422, "INVALID_CURSOR", "Use next_cursor unchanged, with the same filters.")
    return cursor


def _error(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status)


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def api_error(request: Request, error: ApiError):
        return _error(error.status, error.code, error.message)

    @app.exception_handler(DocumentNotFound)
    def not_found(request: Request, error: DocumentNotFound):
        return _error(404, "DOCUMENT_NOT_FOUND", "There is no document with this ID.")

    @app.exception_handler(RunConflict)
    def conflict(request: Request, error: RunConflict):
        message = ("This document exists with other text. Use a full rerun to replace it."
                   if error.code == "SOURCE_CHANGED" else "Refresh status before retrying.")
        return _error(409, error.code, message, current_run_id=str(error.current_run_id))

    @app.exception_handler(RequestValidationError)
    def invalid(request: Request, error: RequestValidationError):
        # Name the field and the rule. Never repeat the input: it may be private or not UTF-8.
        problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()]
        return _error(422, "INVALID_REQUEST", "; ".join(problems))

    @app.exception_handler(HTTPException)
    def http_error(request: Request, error: HTTPException):
        if error.status_code == 400:  # FastAPI could not read the body as JSON
            return _error(422, "INVALID_REQUEST", "The body is not valid JSON.")
        code = "NOT_FOUND" if error.status_code == 404 else "HTTP_ERROR"
        return _error(error.status_code, code, str(error.detail))

    @app.exception_handler(psycopg.OperationalError)
    def database_down(request: Request, error: psycopg.OperationalError):
        log.error("database_unavailable error=%s", type(error).__name__)
        return _error(503, "DATABASE_UNAVAILABLE", "Try again in a moment.")

    @app.middleware("http")
    async def hide_unexpected_errors(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception as error:  # only the type: the message may hold document text
            log.error("unexpected_error error=%s", type(error).__name__)
            return _error(500, "INTERNAL_ERROR", "Unexpected error.")
