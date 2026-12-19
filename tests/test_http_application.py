from __future__ import annotations

from albedo_novels_infrastructure.http.application import (
    HttpApplication,
    HttpRequest,
    HttpResponse,
    _find_route,
    _match_route,
)


class _Authenticator:
    def authenticate(self, headers: object) -> None:
        return None


class _Strategy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def handle(self, request: HttpRequest, user: object | None, path_params: dict[str, str]) -> HttpResponse:
        self.calls.append((request.path, path_params))
        return HttpResponse(299, {"handled": True})


def test_application_dispatches_to_strategy_selected_by_route_handler() -> None:
    strategy = _Strategy()
    application = HttpApplication(_Authenticator(), {"get_novel": strategy})

    response = application.handle(HttpRequest("GET", "/novels/novel-123"))

    assert response == HttpResponse(299, {"handled": True})
    assert strategy.calls == [("/novels/novel-123", {"novel_id": "novel-123"})]


def test_application_reports_a_declared_route_without_a_strategy_as_not_implemented() -> None:
    application = HttpApplication(_Authenticator(), {})

    response = application.handle(HttpRequest("GET", "/novels/novel-123"))

    assert response.status_code == 501
    assert response.body["error"] == "not_implemented"


def test_application_returns_404_for_unknown_paths() -> None:
    application = HttpApplication(_Authenticator(), {})

    response = application.handle(HttpRequest("GET", "/unknown/path"))

    assert response == HttpResponse(404, {"error": "not_found", "message": "Route was not found."})


def test_application_returns_405_with_allowed_methods_for_known_paths() -> None:
    application = HttpApplication(_Authenticator(), {})

    response = application.handle(HttpRequest("PUT", "/manuscripts/novel-123"))

    assert response.status_code == 405
    assert response.body == {
        "error": "method_not_allowed",
        "message": "Method PUT is not allowed for this route.",
    }
    assert response.headers == {"Allow": "DELETE, GET, PATCH"}


def test_route_matching_extracts_named_parameter_from_suffixed_path() -> None:
    matched = _match_route("POST", "/manuscripts/novel-123/chapters/chapter-9/publish")

    assert matched is not None
    route, path_params = matched
    assert route.handler == "publish_chapter"
    assert path_params == {"novel_id": "novel-123", "chapter_id": "chapter-9"}


def test_route_lookup_remains_compatible_with_route_only_callers() -> None:
    route = _find_route("GET", "/health")

    assert route is not None
    assert route.handler == "health"


def test_manuscript_update_route_is_declared_in_shared_route_table() -> None:
    matched = _match_route("PATCH", "/manuscripts/novel-123")

    assert matched is not None
    route, path_params = matched
    assert route.handler == "update_manuscript"
    assert path_params == {"novel_id": "novel-123"}


def test_whole_novel_publish_and_public_mutations_are_removed() -> None:
    assert _find_route("POST", "/novels/novel-123/publish") is None
    assert _find_route("POST", "/novels") is None
    assert _find_route("PATCH", "/novels/novel-123") is None
    assert _find_route("PUT", "/novels/novel-123/chapters/chapter-1") is None
