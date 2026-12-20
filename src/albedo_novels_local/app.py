from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from albedo_novels_infrastructure.auth import JwtAuthenticator
from albedo_novels_infrastructure.composition import (
    build_local_http_strategies,
    configured_database_url,
    prepare_local_database,
)
from albedo_novels_infrastructure.config import ALLOWED_HEADERS, ALLOWED_METHODS, RuntimeConfig, cors_allowed_origins
from albedo_novels_infrastructure.http import (
    HttpApplication,
    HttpRequest,
    HttpResponse,
    ROUTES,
    Route,
    payload_too_large_response,
    request_body_limit,
)
from albedo_novels_infrastructure.observability import configure_local_logging


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Before anything logs, so startup records such as schema migrations show up.
    configure_local_logging()
    # Fail fast on missing or empty authentication settings (issuer, audiences, JWKS).
    RuntimeConfig.from_environment()
    database_url = configured_database_url()
    if database_url is not None:
        prepare_local_database(database_url)
    yield


app = FastAPI(title="Albedo Novel Service", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(cors_allowed_origins()),
    allow_credentials=False,
    allow_methods=[method.strip() for method in ALLOWED_METHODS.split(",")],
    allow_headers=[header.strip() for header in ALLOWED_HEADERS.split(",")],
)


def _application() -> HttpApplication:
    return HttpApplication(JwtAuthenticator(), build_local_http_strategies())


def _endpoint(route: Route | None):
    async def handle(request: Request) -> Response:
        limit = request_body_limit(route.method if route is not None else request.method, request.url.path)
        raw_body = await _read_body(request, limit)
        if raw_body is None:
            return _response(payload_too_large_response(limit))
        try:
            body = json.loads(raw_body) if raw_body else None
        except (ValueError, UnicodeDecodeError):
            body = None
        shared_request = HttpRequest(
            method=route.method if route is not None else request.method,
            path=request.url.path,
            headers=dict(request.headers),
            query=dict(request.query_params),
            path_params=dict(request.path_params) if route is not None else {},
            body=body,
            raw_body=raw_body,
        )
        return _response(_application().handle(shared_request))

    return handle


async def _read_body(request: Request, limit: int) -> bytes | None:
    """Read at most ``limit`` bytes; ``None`` when the body is larger.

    A declared ``Content-Length`` over the limit is rejected without reading;
    otherwise the stream is read in chunks and abandoned once it exceeds the
    limit, so an oversize body is never held in memory.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


def _response(response: HttpResponse) -> Response:
    if response.content is not None:
        return Response(content=response.content, status_code=response.status_code, headers=dict(response.headers))
    if response.body is None:
        return Response(status_code=response.status_code, headers=dict(response.headers))
    return JSONResponse(status_code=response.status_code, content=response.body, headers=dict(response.headers))


# Route registration is adapter glue only. Endpoint behavior and auth remain
# in albedo_novels_infrastructure.http.HttpApplication.
for _route in ROUTES:
    app.add_api_route(_route.path, _endpoint(_route), methods=[_route.method])

# Unknown paths and wrong methods go to the shared application, so both
# adapters return the same 404 and 405 bodies.
app.add_api_route(
    "/{unmatched_path:path}",
    _endpoint(None),
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
