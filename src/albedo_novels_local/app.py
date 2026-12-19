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
from albedo_novels_infrastructure.config import ALLOWED_HEADERS, ALLOWED_METHODS, cors_allowed_origins
from albedo_novels_infrastructure.http import HttpApplication, HttpRequest, ROUTES, Route


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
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
        raw_body = await request.body()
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
        response = _application().handle(shared_request)
        if response.content is not None:
            return Response(content=response.content, status_code=response.status_code, headers=dict(response.headers))
        if response.body is None:
            return Response(status_code=response.status_code, headers=dict(response.headers))
        return JSONResponse(status_code=response.status_code, content=response.body, headers=dict(response.headers))

    return handle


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
