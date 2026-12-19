from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect

from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    NovelId,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.composition import _mysql_session_factory
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryLibraryRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test, seeded_chapters, seeded_content

from albedo_novels_local import app as local_app


@pytest.fixture(autouse=True)
def auth_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVELS_DB_URL", raising=False)
    monkeypatch.setenv("AUTH_ISSUER", "https://auth.example.test")
    monkeypatch.setenv("AUTH_AUDIENCE", "albedo-novel-service")
    monkeypatch.setenv("AUTH_JWKS_URL", "https://auth.example.test/jwks")
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_NOVELS", dao_test())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_LIBRARY", InMemoryLibraryRepository())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CONTENT", seeded_content())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CHAPTERS", seeded_chapters())


def _build_event_headers() -> dict[str, str]:
    return {"authorization": "Bearer access-token"}


class _Response:
    def __init__(self, status_code: int, body: bytes, headers: Mapping[str, str]) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers

    def json(self) -> Any:
        return json.loads(self._body)


def _request(method: str, path: str, *, headers: Mapping[str, str] | None = None, params: Mapping[str, object] | None = None, body: Mapping[str, object] | None = None) -> _Response:
    query = urlencode(params or {})
    request_body = json.dumps(body or {}).encode() if body is not None else b""
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()],
        "scheme": "http",
        "server": ("test", 80),
        "client": ("test", 1234),
        "root_path": "",
        "http_version": "1.1",
    }

    async def send_request() -> _Response:
        response_status = 500
        response_headers: dict[str, str] = {}
        response_body = b""

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": request_body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            nonlocal response_status, response_headers, response_body
            if message["type"] == "http.response.start":
                response_status = message["status"]
                response_headers = {key.decode(): value.decode() for key, value in message["headers"]}
            elif message["type"] == "http.response.body":
                response_body += message.get("body", b"")

        await local_app.app(scope, receive, send)
        return _Response(response_status, response_body, response_headers)

    return asyncio.run(send_request())


def test_health_route_returns_ok() -> None:
    response = _request("GET", "/health")

    assert response.json() == {
        "status": "ok",
        "service": "albedo-novel-service",
    }


def test_local_cors_preflight_allows_configured_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://reader.example")
    importlib.reload(local_app)

    response = _request(
        "OPTIONS",
        "/novels",
        headers={
            "origin": "https://reader.example",
            "access-control-request-method": "PATCH",
            "access-control-request-headers": "authorization, content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://reader.example"
    assert "PATCH" in response.headers["access-control-allow-methods"]


def test_local_cors_preflight_rejects_unconfigured_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://reader.example")
    importlib.reload(local_app)

    response = _request("OPTIONS", "/novels", headers={"origin": "https://evil.example"})

    assert "access-control-allow-origin" not in response.headers


def test_protected_route_requires_bearer_token() -> None:
    response = _request("GET", "/novels")

    assert response.status_code == 401
    assert response.headers.get("www-authenticate") == "Bearer"
    assert response.json()["error"] == "unauthorized"


def test_public_chapter_read_requires_bearer_token() -> None:
    response = _request("GET", "/novels/novel-001/chapters/novel-001-chapter-1")

    assert response.status_code == 401
    assert response.headers.get("www-authenticate") == "Bearer"
    assert response.json()["error"] == "unauthorized"


def test_get_novels_returns_paginated_list_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = _request(
            "GET",
            "/novels",
            headers=_build_event_headers(),
            params={"limit": 2, "offset": 0},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert [item["id"] for item in body["items"]] == ["novel-001", "novel-002"]
    sample = body["items"][0]
    assert set(sample.keys()) == {
        "id",
        "title",
        "authorId",
        "isbn",
        "status",
        "createdAt",
        "updatedAt",
    }
    assert sample["authorId"] == "user-1"


def test_get_novels_uses_default_limit_when_query_missing() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = _request("GET", "/novels", headers=_build_event_headers())

    assert response.status_code == 200
    assert response.json()["limit"] == 20


def test_get_novels_rejects_negative_offset() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = _request(
            "GET",
            "/novels",
            headers=_build_event_headers(),
            params={"offset": -1},
        )

    assert response.status_code == 200
    assert response.json()["offset"] == 0


def test_create_novel_returns_owned_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("creator-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = _request("POST", "/manuscripts", headers=_build_event_headers(), body={"title": "A New Novel", "isbn": "978-000000099"})

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "A New Novel"
    assert body["authorId"] == "creator-1"
    assert body["isbn"] == "978000000099"
    assert body["status"] == "draft"


def test_local_app_loads_and_writes_novels_using_configured_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = f"sqlite:///{tmp_path / 'novels.db'}"
    chapter_directory = tmp_path / "chapter-content"
    monkeypatch.setenv("NOVELS_DB_URL", database_url)
    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_DIR", str(chapter_directory))

    async def run_lifespan() -> None:
        async with local_app._lifespan(local_app.app):
            pass

    _mysql_session_factory.cache_clear()
    try:
        asyncio.run(run_lifespan())
        engine = create_engine(database_url)
        try:
            assert set(inspect(engine).get_table_names()) == {
                "chapters",
                "library_entries",
                "novels",
            }
        finally:
            engine.dispose()

        owner = UserContext(UserId("database-author"), frozenset({"ROLE_USER", "ROLE_EDITOR"}))
        with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=owner):
            initial = _request("GET", "/novels", headers=_build_event_headers())
            created = _request(
                "POST",
                "/manuscripts",
                headers=_build_event_headers(),
                body={"title": "Persisted Local Novel"},
            )
            novel_id = created.json()["id"]
            loaded = _request("GET", f"/manuscripts/{novel_id}", headers=_build_event_headers())
            listed = _request("GET", "/novels", headers=_build_event_headers())
            chapter = _request(
                "POST",
                f"/manuscripts/{novel_id}/chapters",
                headers=_build_event_headers(),
                body={"title": "Opening"},
            )
            chapter_id = chapter.json()["chapterId"]
            content = _request(
                "PUT",
                f"/manuscripts/{novel_id}/chapters/{chapter_id}",
                headers=_build_event_headers(),
                body={"body": "Chapter body stored on disk"},
            )

        assert initial.status_code == 200
        assert initial.json()["items"] == []
        assert created.status_code == 201
        assert loaded.status_code == 200
        assert loaded.json()["title"] == "Persisted Local Novel"
        assert listed.json()["total"] == 0
        assert chapter.status_code == 201
        assert content.status_code == 201
        assert any(chapter_directory.rglob("*.json"))
    finally:
        _mysql_session_factory.cache_clear()


def test_create_novel_rejects_invalid_body() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("creator-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = _request("POST", "/manuscripts", headers=_build_event_headers(), body={"title": ""})

    assert response.status_code == 400
    assert response.json()["error"] == "validation_error"


def test_update_draft_returns_updated_owned_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = _request(
            "PATCH",
            "/manuscripts/novel-004",
            headers=_build_event_headers(),
            body={"title": "Iron Orchids", "isbn": "978-000000444"},
        )

    assert response.status_code == 200
    assert response.json()["title"] == "Iron Orchids"
    assert response.json()["isbn"] == "978000000444"
    assert response.json()["status"] == "draft"


def test_update_draft_rejects_non_owner_published_and_invalid_requests() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("other-user"), frozenset({"ROLE_EDITOR"})),
    ):
        hidden = _request("PATCH", "/manuscripts/novel-004", headers=_build_event_headers(), body={"title": "Nope"})
    # Another editor's draft is indistinguishable from a missing one.
    assert hidden.status_code == 404
    assert hidden.json()["error"] == "not_found"

    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        conflict = _request("PATCH", "/manuscripts/novel-001", headers=_build_event_headers(), body={"title": "Nope"})
        invalid = _request("PATCH", "/manuscripts/novel-004", headers=_build_event_headers(), body={})
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "conflict"
    assert invalid.status_code == 400
    assert invalid.json()["error"] == "validation_error"


def test_chapter_publish_route_requires_authentication() -> None:
    response = _request("POST", "/manuscripts/novel-004/chapters/chapter-1/publish")

    assert response.status_code == 401
    assert response.json() == {
        "error": "unauthorized",
        "message": "A bearer token is required.",
    }


def test_chapter_publish_requires_content_and_makes_book_public() -> None:
    editor = UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"}))
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=editor,
    ):
        created = _request(
            "POST",
            "/manuscripts/novel-004/chapters",
            headers=_build_event_headers(),
            body={"title": "Opening"},
        )
        chapter_id = created.json()["chapterId"]
        empty = _request(
            "POST",
            f"/manuscripts/novel-004/chapters/{chapter_id}/publish",
            headers=_build_event_headers(),
        )
        _request(
            "PUT",
            f"/manuscripts/novel-004/chapters/{chapter_id}",
            headers=_build_event_headers(),
            body={"body": "Published opening"},
        )
        published = _request(
            "POST",
            f"/manuscripts/novel-004/chapters/{chapter_id}/publish",
            headers=_build_event_headers(),
        )

    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        book = _request("GET", "/novels/novel-004", headers=_build_event_headers())
        chapters = _request("GET", "/novels/novel-004/chapters", headers=_build_event_headers())

    assert created.status_code == 201
    assert empty.status_code == 409
    assert empty.json()["error"] == "conflict"
    assert published.status_code == 200
    assert published.json()["status"] == "published"
    assert book.status_code == 200
    assert book.json()["status"] == "published"
    assert [chapter["chapterId"] for chapter in chapters.json()["items"]] == [chapter_id]


def test_chapter_publish_rejects_reader_and_republishing() -> None:
    chapter = Chapter(
        NovelId("novel-001"),
        ChapterId("novel-001-chapter-1"),
        "Opening",
        1,
        ChapterStatus.PUBLISHED,
    )
    with patch(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository([chapter]),
    ), patch(
        "albedo_novels_infrastructure.composition._LOCAL_CONTENT",
        InMemoryContentStorage(),
    ):
        with patch(
            "albedo_novels_infrastructure.auth.JwtVerifier.verify",
            return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
        ):
            forbidden = _request(
                "POST",
                "/manuscripts/novel-001/chapters/novel-001-chapter-1/publish",
                headers=_build_event_headers(),
            )

        with patch(
            "albedo_novels_infrastructure.auth.JwtVerifier.verify",
            return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
        ):
            conflict = _request(
                "POST",
                "/manuscripts/novel-001/chapters/novel-001-chapter-1/publish",
                headers=_build_event_headers(),
            )

    assert forbidden.status_code == 403
    assert forbidden.json()["error"] == "forbidden"
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "conflict"


def test_local_module_exposes_python_module_entrypoint() -> None:
    module = importlib.import_module("albedo_novels_local.__main__")

    assert callable(module.uvicorn.run)


def test_get_novel_returns_published_novel_payload_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = _request(
            "GET",
            "/novels/novel-001",
            headers=_build_event_headers(),
        )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "novel-001"
    assert body["status"] == "published"
    assert body["authorId"] == "user-1"


def test_get_novel_returns_404_for_missing_novel() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = _request(
            "GET",
            "/novels/novel-missing",
            headers=_build_event_headers(),
        )

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_get_novel_returns_401_when_bearer_missing() -> None:
    response = _request("GET", "/novels/novel-001")

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"


def test_add_favorite_is_idempotent_for_a_readable_novel() -> None:
    user = UserContext(UserId("local-favorite-reader"), frozenset({"ROLE_USER"}))
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=user,
    ):
        first = _request(
            "PUT",
            "/library/novel-001/favorite",
            headers=_build_event_headers(),
        )
        second = _request(
            "PUT",
            "/library/novel-001/favorite",
            headers=_build_event_headers(),
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["novelId"] == "novel-001"


def test_add_favorite_rejects_an_unreadable_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("local-favorite-reader"), frozenset({"ROLE_USER"})),
    ):
        response = _request(
            "PUT",
            "/library/novel-004/favorite",
            headers=_build_event_headers(),
        )

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_list_library_returns_only_current_users_readable_favorites(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition.SystemClock.utcnow_iso",
        lambda self: "2026-08-21T00:00:00+00:00",
    )
    user = UserContext(UserId("local-library-reader"), frozenset({"ROLE_USER"}))
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=user,
    ):
        _request("PUT", "/library/novel-001/favorite", headers=_build_event_headers())
        response = _request("GET", "/library", headers=_build_event_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["novel"] == {
        "id": "novel-001",
        "title": "The Glass Compass",
        "authorId": "user-1",
        "isbn": "978000000001",
        "status": "published",
        "createdAt": "2026-01-04T09:30:00+00:00",
        "updatedAt": "2026-01-12T12:15:00+00:00",
    }
    assert body["items"][0]["favoritedAt"].startswith("2026-08-21T")


def test_list_library_requires_authentication() -> None:
    response = _request("GET", "/library")

    assert response.status_code == 401


def test_remove_favorite_is_idempotent() -> None:
    user = UserContext(UserId("local-delete-reader"), frozenset({"ROLE_USER"}))
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=user,
    ):
        _request("PUT", "/library/novel-001/favorite", headers=_build_event_headers())
        first = _request("DELETE", "/library/novel-001/favorite", headers=_build_event_headers())
        second = _request("DELETE", "/library/novel-001/favorite", headers=_build_event_headers())

    assert first.status_code == 204
    assert second.status_code == 204


def test_remove_favorite_requires_authentication() -> None:
    response = _request("DELETE", "/library/novel-001/favorite")

    assert response.status_code == 401


def test_chapter_content_routes_write_read_and_list_versions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_DIR", str(tmp_path))
    user = UserContext(UserId("user-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        first = _request("PUT", "/manuscripts/novel-001/chapters/novel-001-chapter-1", headers=_build_event_headers(), body={"body": "Draft"})
        second = _request("PUT", "/manuscripts/novel-001/chapters/novel-001-chapter-1", headers=_build_event_headers(), body={"body": "Revised"})
        latest = _request("GET", "/novels/novel-001/chapters/novel-001-chapter-1", headers=_build_event_headers())
        versions = _request("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1/versions", headers=_build_event_headers())

    # File storage starts empty, unlike the seeded in-memory content.
    assert first.status_code == 201
    assert second.json()["version"] == 2
    assert latest.json()["body"] == "Revised"
    assert [item["version"] for item in versions.json()["items"]] == [2, 1]


def test_chapter_metadata_routes_return_canonical_ids_in_display_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository(),
    )
    owner = UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=owner):
        first = _request(
            "POST", "/manuscripts/novel-004/chapters", headers=_build_event_headers(), body={"title": "Opening"}
        )
        second = _request(
            "POST", "/manuscripts/novel-004/chapters", headers=_build_event_headers(), body={"title": "The Journey"}
        )
        listed = _request("GET", "/manuscripts/novel-004/chapters", headers=_build_event_headers())
        content = _request(
            "PUT",
            f"/manuscripts/novel-004/chapters/{first.json()['chapterId']}",
            headers=_build_event_headers(),
            body={"body": "Opening text"},
        )

    first_body = first.json()
    second_body = second.json()
    assert first.status_code == 201
    assert set(first_body) == {"novelId", "chapterId", "title", "displayOrder", "status"}
    assert first_body["status"] == "draft"
    assert first_body["displayOrder"] == 1
    assert second.status_code == 201
    assert listed.status_code == 200
    assert second_body["displayOrder"] == 2
    assert [item["chapterId"] for item in listed.json()["items"]] == [
        first_body["chapterId"], second_body["chapterId"]
    ]
    assert listed.json()["items"][0]["title"] == "Opening"
    assert content.status_code == 201
    assert content.json()["chapterId"] == first_body["chapterId"]


def test_chapter_metadata_routes_validate_input_and_apply_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository(),
    )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        invalid = _request("POST", "/manuscripts/novel-004/chapters", headers=_build_event_headers(), body={"title": " "})
        missing = _request("GET", "/manuscripts/missing/chapters", headers=_build_event_headers())
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        forbidden = _request(
            "POST", "/manuscripts/novel-004/chapters", headers=_build_event_headers(), body={"title": "No access"}
        )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("owner-without-role"), frozenset({"ROLE_USER"})),
    ):
        role_forbidden = _request("GET", "/manuscripts", headers=_build_event_headers())

    assert invalid.status_code == 400
    assert invalid.json()["error"] == "validation_error"
    assert missing.status_code == 404
    assert missing.json()["error"] == "not_found"
    assert forbidden.status_code == 403
    assert forbidden.json()["error"] == "forbidden"
    assert role_forbidden.status_code == 403


def test_manuscript_routes_are_role_gated_and_scope_listing_to_the_signed_in_editor() -> None:
    editor = UserContext(UserId("user-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=editor):
        listed = _request("GET", "/manuscripts", headers=_build_event_headers())
        draft = _request("GET", "/manuscripts/novel-004", headers=_build_event_headers())
        public_draft = _request("GET", "/novels/novel-004", headers=_build_event_headers())

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == ["novel-004", "novel-001"]
    assert draft.status_code == 200
    assert draft.json()["status"] == "draft"
    assert public_draft.status_code == 404


# Independent roles, ownership, and error-shape parity. The same scenarios are
# asserted against the Lambda adapter in tests/test_health_handler.py.

READER_ROUTES = (
    ("GET", "/novels", None),
    ("GET", "/novels/novel-001", None),
    ("GET", "/novels/novel-001/chapters", None),
    ("GET", "/novels/novel-001/chapters/novel-001-chapter-1", None),
    ("GET", "/novels/novel-001/chapters/novel-001-chapter-1/versions", None),
    ("GET", "/library", None),
    ("PUT", "/library/novel-001/favorite", None),
    ("DELETE", "/library/novel-001/favorite", None),
)
MANUSCRIPT_ROUTES = (
    ("GET", "/manuscripts", None),
    ("POST", "/manuscripts", {"title": "New"}),
    ("GET", "/manuscripts/novel-004", None),
    ("PATCH", "/manuscripts/novel-004", {"title": "Renamed"}),
    ("GET", "/manuscripts/novel-001/chapters", None),
    ("POST", "/manuscripts/novel-004/chapters", {"title": "Opening"}),
    ("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1", None),
    ("PUT", "/manuscripts/novel-001/chapters/novel-001-chapter-1", {"body": "Text"}),
    ("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1/versions", None),
    ("POST", "/manuscripts/novel-001/chapters/novel-001-chapter-1/publish", None),
)
OWNED_MANUSCRIPT_ROUTES = MANUSCRIPT_ROUTES[2:]


def _call(method: str, path: str, roles: set[str], body: Mapping[str, object] | None = None, user_id: str = "user-1") -> _Response:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId(user_id), frozenset(roles)),
    ):
        return _request(method, path, headers=_build_event_headers(), body=body)


@pytest.mark.parametrize(("method", "path", "body"), READER_ROUTES)
@pytest.mark.parametrize("roles", [{"ROLE_ADMIN"}, {"ROLE_EDITOR"}], ids=["admin-only", "editor-only"])
def test_reader_routes_require_the_user_role(roles: set[str], method: str, path: str, body: Mapping[str, object] | None) -> None:
    response = _call(method, path, roles, body)

    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"


@pytest.mark.parametrize(("method", "path", "body"), MANUSCRIPT_ROUTES)
@pytest.mark.parametrize("roles", [{"ROLE_ADMIN"}, {"ROLE_USER"}], ids=["admin-only", "user-only"])
def test_manuscript_routes_require_the_editor_role_even_for_the_author(
    roles: set[str], method: str, path: str, body: Mapping[str, object] | None
) -> None:
    response = _call(method, path, roles, body)

    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"


@pytest.mark.parametrize(("method", "path", "body"), READER_ROUTES)
def test_user_role_alone_grants_reader_routes(method: str, path: str, body: Mapping[str, object] | None) -> None:
    response = _call(method, path, {"ROLE_USER"}, body)

    assert response.status_code in {200, 204}


@pytest.mark.parametrize(("method", "path", "body"), OWNED_MANUSCRIPT_ROUTES)
def test_another_editors_manuscript_is_indistinguishable_from_a_missing_one(
    method: str, path: str, body: Mapping[str, object] | None
) -> None:
    other = _call(method, path, {"ROLE_EDITOR"}, body, user_id="editor-b")
    missing = _call(method, path.replace("novel-00", "missing-00"), {"ROLE_EDITOR"}, body, user_id="editor-b")

    assert other.status_code == 404
    assert other.json() == missing.json()


def test_owner_editor_reaches_their_own_manuscript_routes() -> None:
    assert _call("GET", "/manuscripts/novel-004", {"ROLE_EDITOR"}).status_code == 200
    assert _call("GET", "/manuscripts/novel-001/chapters", {"ROLE_EDITOR"}).status_code == 200
    assert _call("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1", {"ROLE_EDITOR"}).status_code == 200


def test_duplicate_isbn_returns_conflict_and_isbn_is_optional() -> None:
    duplicate_create = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Copy", "isbn": "978-000000001"})
    duplicate_update = _call("PATCH", "/manuscripts/novel-004", {"ROLE_EDITOR"}, {"isbn": "978-000000002"})
    without_isbn = [_call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": f"No ISBN {index}"}) for index in range(2)]
    blank_isbn = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Blank", "isbn": " "})

    for response in (duplicate_create, duplicate_update):
        assert response.status_code == 409
        assert response.json() == {"error": "conflict", "message": "Another novel already uses this ISBN."}
    assert [response.status_code for response in without_isbn] == [201, 201]
    assert [response.json()["isbn"] for response in without_isbn] == [None, None]
    assert blank_isbn.status_code == 201
    assert blank_isbn.json()["isbn"] is None


def test_unknown_route_returns_not_found_and_wrong_method_returns_405() -> None:
    unknown = _request("GET", "/nope")
    wrong_method = _request("DELETE", "/novels")

    assert unknown.status_code == 404
    assert unknown.json() == {"error": "not_found", "message": "Route was not found."}
    assert wrong_method.status_code == 405
    assert wrong_method.headers["allow"] == "GET"
    assert wrong_method.json() == {
        "error": "method_not_allowed",
        "message": "Method DELETE is not allowed for this route.",
    }


def test_no_content_response_has_an_empty_body() -> None:
    response = _call("DELETE", "/library/novel-001/favorite", {"ROLE_USER"})

    assert response.status_code == 204
    assert response._body == b""
    assert "content-type" not in response.headers


def test_duplicate_isbn_returns_conflict_with_the_sql_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVELS_DB_URL", f"sqlite:///{tmp_path / 'novels.db'}")
    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_DIR", str(tmp_path / "content"))

    async def run_lifespan() -> None:
        async with local_app._lifespan(local_app.app):
            pass

    _mysql_session_factory.cache_clear()
    try:
        asyncio.run(run_lifespan())
        first = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "First", "isbn": "978-1"})
        duplicate = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Second", "isbn": "978-1"})
        without_isbn = [_call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": f"No ISBN {index}"}) for index in range(2)]
    finally:
        _mysql_session_factory.cache_clear()

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["error"] == "conflict"
    assert [response.status_code for response in without_isbn] == [201, 201]


@pytest.mark.parametrize("path", ["/novels", "/unknown"])
def test_plain_options_request_returns_no_content(path: str) -> None:
    response = _request("OPTIONS", path)

    assert response.status_code == 204
    assert response._body == b""


def test_hyphenated_isbn_duplicate_is_detected_after_normalization() -> None:
    response = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Copy", "isbn": "978 000 000 001"})

    assert response.status_code == 409
    assert response.json()["error"] == "conflict"
