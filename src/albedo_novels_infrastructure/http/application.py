from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from albedo_novels_core.application.ports import Authenticator
from albedo_novels_core.domain.models import UserContext
from albedo_novels_infrastructure.auth import AuthenticationError
from .routes import DEFAULT_MAX_BODY_BYTES, ROUTES, Route


DEFAULT_LIMIT = 20
MAX_LIMIT = 100


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    headers: Mapping[str, object] = field(default_factory=dict)
    query: Mapping[str, object] = field(default_factory=dict)
    path_params: Mapping[str, str] = field(default_factory=dict)
    body: object = None
    # The undecoded request body, for routes that take binary content.
    raw_body: bytes | None = None

    def header(self, name: str) -> str | None:
        """Case-insensitive header lookup."""
        wanted = name.lower()
        value = next((value for key, value in self.headers.items() if key.lower() == wanted), None)
        return str(value) if value is not None else None


@dataclass(frozen=True)
class HttpResponse:
    """A framework-neutral response.

    ``body`` is a JSON object, or ``None`` when there is no JSON content.
    ``content`` carries a binary payload instead (``body`` is then ``None``
    and ``headers`` name its ``Content-Type``).
    """

    status_code: int
    body: dict[str, Any] | None
    headers: Mapping[str, str] = field(default_factory=dict)
    content: bytes | None = None


class RequestStrategy(Protocol):
    """Endpoint behavior selected by a route's handler name."""

    def handle(
        self,
        request: HttpRequest,
        user: UserContext | None,
        path_params: Mapping[str, str],
    ) -> HttpResponse:
        ...


class HttpApplication:
    """Coordinate route matching, authentication, and endpoint strategies."""

    def __init__(self, authenticator: Authenticator, strategies: Mapping[str, RequestStrategy]) -> None:
        self._authenticator = authenticator
        self._strategies = strategies

    def handle(self, request: HttpRequest) -> HttpResponse:
        if request.method.upper() == "OPTIONS":
            # CORS preflight and plain OPTIONS requests are answered without a
            # body; allowed-origin headers are added by each adapter.
            return HttpResponse(204, None)
        matched = _match_route(request.method, request.path)
        if matched is None:
            return unmatched_route_response(request.method, request.path)
        route, extracted_params = matched
        path_params = {**extracted_params, **request.path_params}

        user = None
        if route.auth_required:
            try:
                user = self._authenticator.authenticate(request.headers)
            except (AuthenticationError, ValueError) as error:
                return HttpResponse(
                    401,
                    {"error": "unauthorized", "message": str(error)},
                    {"WWW-Authenticate": "Bearer"},
                )

        strategy = self._strategies.get(route.handler)
        if strategy is None:
            return self._not_configured_response(request)
        return strategy.handle(request, user, path_params)

    @staticmethod
    def _not_configured_response(request: HttpRequest) -> HttpResponse:
        """A declared route whose strategy this composition does not provide."""
        return HttpResponse(
            501,
            {
                "error": "not_implemented",
                "message": "Route is not configured in this deployment.",
                "method": request.method,
                "path": request.path,
            },
        )


def request_body_limit(method: str, path: str) -> int:
    """The largest body the matched route accepts; unmatched requests get the default."""
    route = _find_route(method, path)
    return route.max_body_bytes if route is not None else DEFAULT_MAX_BODY_BYTES


def payload_too_large_response(limit: int) -> HttpResponse:
    """The 413 both adapters send before reading an oversize body."""
    return HttpResponse(
        413,
        {
            "error": "payload_too_large",
            "message": f"The request body must be {limit} bytes or smaller.",
            "field": "body",
        },
    )


def unmatched_route_response(method: str, path: str) -> HttpResponse:
    """Return 405 when the path exists for other methods, otherwise 404."""
    allowed = _allowed_methods(path)
    if allowed:
        return HttpResponse(
            405,
            {
                "error": "method_not_allowed",
                "message": f"Method {method.upper()} is not allowed for this route.",
            },
            {"Allow": ", ".join(allowed)},
        )
    return HttpResponse(404, {"error": "not_found", "message": "Route was not found."})


def _allowed_methods(path: str) -> list[str]:
    methods = [route.method for route in ROUTES if _path_matches(route.path, path)]
    return sorted(set(methods))


def _find_route(method: str, path: str) -> Route | None:
    matched = _match_route(method, path)
    return matched[0] if matched is not None else None


def _match_route(method: str, path: str) -> tuple[Route, dict[str, str]] | None:
    for route in ROUTES:
        if route.method != method.upper():
            continue
        match = re.fullmatch(_route_pattern(route.path), path)
        if match is not None:
            return route, match.groupdict()
    return None


def _path_matches(pattern: str, path: str) -> bool:
    return re.fullmatch(_route_pattern(pattern), path) is not None


def _route_pattern(pattern: str) -> str:
    """Turn a route template into a safe regex with named path captures."""
    expression = re.escape(pattern)
    return re.sub(r"\\\{([^{}]+)\\\}", r"(?P<\1>[^/]+)", expression)
