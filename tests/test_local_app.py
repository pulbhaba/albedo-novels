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

from albedo_novels_core.domain.models import UserContext, UserId
from albedo_novels_infrastructure.composition import _mysql_session_factory
from albedo_novels_infrastructure.persistence.migrations import MIGRATIONS
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryLibraryRepository,
    InMemoryReadingProgressRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test, seeded_chapters, seeded_content

from albedo_novels_core.application import StaticGenreRepository
from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_infrastructure.persistence.in_memory import InMemoryCoverImageStorage, InMemoryNovelRepository

from cover_http_scenarios import SCENARIOS as COVER_SCENARIOS
from moderation_http_scenarios import SCENARIOS as MODERATION_SCENARIOS
from pen_name_http_scenarios import SCENARIOS as PEN_NAME_SCENARIOS
from reader_http_scenarios import SCENARIOS as READER_NAVIGATION_SCENARIOS
from catalog_fixtures import (
    CATALOG_CASES,
    INVALID_CATALOG_QUERIES,
    catalog_chapters,
    catalog_favorites,
    catalog_ids,
    catalog_novels,
)
from albedo_novels_local import app as local_app


READER_NOVEL_FIELDS = {
    "id", "title", "authorId", "authorName", "isbn", "status", "createdAt", "updatedAt",
    "synopsis", "coverUrl", "coverImageUrl", "genres", "tags", "completionStatus",
    "publishedChapterCount", "latestChapterPublishedAt", "favoriteCount",
}
MANUSCRIPT_NOVEL_FIELDS = READER_NOVEL_FIELDS | {"chapterCount", "draftChapterCount", "moderation"}
NOVEL_DETAIL_FIELDS = READER_NOVEL_FIELDS | {"inLibrary", "progress"}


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
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_PROGRESS", InMemoryReadingProgressRepository())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_GENRES", StaticGenreRepository(DEFAULT_GENRES))
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_COVERS", InMemoryCoverImageStorage())
    monkeypatch.delenv("NOVELS_CHAPTER_CONTENT_DIR", raising=False)


def _build_event_headers() -> dict[str, str]:
    return {"authorization": "Bearer access-token"}


class _Response:
    def __init__(self, status_code: int, body: bytes, headers: Mapping[str, str]) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers

    def json(self) -> Any:
        return json.loads(self._body)


def _request(method: str, path: str, *, headers: Mapping[str, str] | None = None, params: Mapping[str, object] | None = None, body: Mapping[str, object] | None = None, content: bytes | None = None) -> _Response:
    query = urlencode(params or {})
    request_body = content if content is not None else json.dumps(body or {}).encode() if body is not None else b""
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
    # Default order: most recent published chapter first.
    assert [item["id"] for item in body["items"]] == ["novel-003", "novel-002"]
    sample = body["items"][0]
    assert set(sample.keys()) == READER_NOVEL_FIELDS
    assert sample["authorId"] == "user-3"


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

    assert response.status_code == 400
    assert response.json() == {
        "error": "validation_error",
        "message": "offset must be an integer between 0 and 100000.",
        "field": "offset",
    }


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


def test_local_app_startup_logs_schema_migrations_at_info(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setenv("NOVELS_DB_URL", f"sqlite:///{tmp_path / 'novels.db'}")
    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_DIR", str(tmp_path / "chapter-content"))

    async def run_lifespan() -> None:
        async with local_app._lifespan(local_app.app):
            pass

    _mysql_session_factory.cache_clear()
    try:
        asyncio.run(run_lifespan())
    finally:
        _mysql_session_factory.cache_clear()

    output = capsys.readouterr().err.splitlines()
    assert [line for line in output if "applying schema migration" in line] == [
        f"INFO:     albedo_novels.migrations - applying schema migration {migration.version}: {migration.description}"
        for migration in MIGRATIONS
    ]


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
                "genres",
                "library_entries",
                "novel_genres",
                "novel_tags",
                "novels",
                "reading_progress",
                "schema_migrations",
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
        assert content.status_code == 200
        assert content.json()["version"] == 1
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


def test_update_manuscript_rejects_non_owner_and_invalid_requests() -> None:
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
        published = _request("PATCH", "/manuscripts/novel-001", headers=_build_event_headers(), body={"title": "Renamed"})
        invalid = _request("PATCH", "/manuscripts/novel-004", headers=_build_event_headers(), body={})
    # Published manuscripts stay editable.
    assert published.status_code == 200
    assert published.json()["status"] == "published"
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
    assert empty.status_code == 400
    assert (empty.json()["error"], empty.json()["field"]) == ("validation_error", "body")
    assert published.status_code == 200
    assert published.json()["status"] == "published"
    assert book.status_code == 200
    assert book.json()["status"] == "published"
    assert [chapter["chapterId"] for chapter in chapters.json()["items"]] == [chapter_id]


def test_chapter_publish_rejects_reader_and_republishing_without_changes_is_a_no_op() -> None:
    path = "/manuscripts/novel-001/chapters/novel-001-chapter-1/publish"
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        forbidden = _request("POST", path, headers=_build_event_headers())

    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        republished = _request("POST", path, headers=_build_event_headers())

    assert forbidden.status_code == 403
    assert forbidden.json()["error"] == "forbidden"
    assert republished.status_code == 200
    assert republished.json()["hasUnpublishedChanges"] is False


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
        "authorName": "user-1",
        "isbn": "978000000001",
        "status": "published",
        "createdAt": "2026-01-04T09:30:00+00:00",
        "updatedAt": "2026-01-12T12:15:00+00:00",
        "synopsis": "",
        "coverUrl": None,
        "coverImageUrl": None,
        "genres": [],
        "tags": [],
        "completionStatus": "ongoing",
        "publishedChapterCount": 1,
        "latestChapterPublishedAt": "2026-01-12T12:15:00+00:00",
        "favoriteCount": 1,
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
        created = _request("POST", "/manuscripts/novel-004/chapters", headers=_build_event_headers(), body={"title": "One"})
        path = f"/manuscripts/novel-004/chapters/{created.json()['chapterId']}"
        first = _request("PUT", path, headers=_build_event_headers(), body={"body": "Draft"})
        second = _request("PUT", path, headers=_build_event_headers(), body={"body": "Revised"})
        _request("POST", path + "/publish", headers=_build_event_headers())
        edited = _request("PUT", path, headers=_build_event_headers(), body={"body": "Unpublished edit"})
        latest = _request("GET", f"/novels/novel-004/chapters/{created.json()['chapterId']}", headers=_build_event_headers())
        versions = _request("GET", path + "/versions", headers=_build_event_headers())

    # File storage: autosaves coalesce into version 1; the edit after
    # publishing starts version 2, which readers do not see yet.
    assert first.status_code == 200
    assert second.json()["version"] == 1
    assert edited.json()["version"] == 2
    assert latest.json()["body"] == "Revised"
    assert [item["version"] for item in versions.json()["items"]] == [2, 1]
    assert len(list(tmp_path.rglob("*.json"))) == 2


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
    assert set(first_body) == MANUSCRIPT_CHAPTER_FIELDS
    assert first_body["status"] == "draft"
    assert first_body["displayOrder"] == 1
    assert second.status_code == 201
    assert listed.status_code == 200
    assert second_body["displayOrder"] == 2
    assert [item["chapterId"] for item in listed.json()["items"]] == [
        first_body["chapterId"], second_body["chapterId"]
    ]
    assert listed.json()["items"][0]["title"] == "Opening"
    assert content.status_code == 200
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
    ("GET", "/library", None),
    ("PUT", "/library/novel-001/favorite", None),
    ("DELETE", "/library/novel-001/favorite", None),
    ("PUT", "/novels/novel-001/progress", {"chapterId": "novel-001-chapter-1", "position": 0.5}),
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
    ("POST", "/manuscripts/novel-001/chapters/novel-001-chapter-1/unpublish", None),
    ("PATCH", "/manuscripts/novel-001/chapters/novel-001-chapter-1", {"title": "Renamed"}),
    ("PUT", "/manuscripts/novel-001/chapters/order", {"chapterIds": ["novel-001-chapter-1"]}),
    ("DELETE", "/manuscripts/novel-001/chapters/novel-001-chapter-1", None),
    ("DELETE", "/manuscripts/novel-004", None),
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


def _send(
    method: str,
    path: str,
    *,
    roles: set[str] | None = None,
    body: Mapping[str, object] | None = None,
    params: Mapping[str, object] | None = None,
    user_id: str = "user-1",
    claims: Mapping[str, object] | None = None,
) -> tuple[int, Any]:
    user = UserContext(UserId(user_id), frozenset(roles or {"ROLE_USER"}), dict(claims or {}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        response = _request(method, path, headers=_build_event_headers(), params=params, body=body)
    return response.status_code, response.json() if response._body else None


def _send_anonymous(method: str, path: str) -> tuple[int, Any]:
    response = _request(method, path)
    return response.status_code, response.json()


def _send_raw(
    method: str,
    path: str,
    *,
    data: bytes | None = None,
    content_type: str | None = None,
    roles: set[str] | None = None,
    user_id: str = "user-1",
    authenticated: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """Send raw bytes; return the status, lower-cased headers, and the undecoded body."""
    headers = dict(_build_event_headers()) if authenticated else {}
    if content_type is not None:
        headers["content-type"] = content_type
    user = UserContext(UserId(user_id), frozenset(roles or {"ROLE_USER"}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        response = _request(method, path, headers=headers, content=data)
    return response.status_code, {key.lower(): value for key, value in response.headers.items()}, response._body


@COVER_SCENARIOS
def test_covers(scenario) -> None:  # noqa: ANN001
    scenario(_send, _send_raw)


# Novel metadata, derived figures, and the catalog. The same scenarios run
# against the Lambda adapter in tests/test_health_handler.py.

@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_NOVELS", InMemoryNovelRepository(catalog_novels()))
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CHAPTERS", InMemoryChapterRepository(catalog_chapters()))
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_LIBRARY", InMemoryLibraryRepository(catalog_favorites()))


EDITOR_ROLES = {"ROLE_EDITOR"}
FULL_METADATA = {
    "title": "Dragon Ledger",
    "isbn": "978-0-306-40615-7",
    "synopsis": "  A ledger of dragons.  ",
    "coverUrl": "https://covers.example/dragon.png",
    "genres": ["fantasy", "adventure"],
    "tags": [" Slow Burn ", "dragons", "DRAGONS"],
    "completionStatus": "completed",
}
INVALID_CREATE_BODIES = [
    ({"title": ""}, "title"),
    ({"title": "x" * 256}, "title"),
    ({"title": "T", "isbn": "1" * 33}, "isbn"),
    ({"title": "T", "synopsis": "x" * 5001}, "synopsis"),
    ({"title": "T", "synopsis": 5}, "synopsis"),
    ({"title": "T", "coverUrl": "ftp://covers.example/a.png"}, "coverUrl"),
    ({"title": "T", "coverUrl": "https://covers.example/" + "a" * 500}, "coverUrl"),
    ({"title": "T", "genres": ["fantasy", "drama", "horror", "romance"]}, "genres"),
    ({"title": "T", "genres": ["space-opera"]}, "genres"),
    ({"title": "T", "genres": "fantasy"}, "genres"),
    ({"title": "T", "tags": ["x" * 31]}, "tags"),
    ({"title": "T", "tags": [f"tag-{index}" for index in range(11)]}, "tags"),
    ({"title": "T", "tags": [" "]}, "tags"),
    ({"title": "T", "completionStatus": "finished"}, "completionStatus"),
]
INVALID_PATCH_BODIES = [
    ({}, "body"),
    ({"status": "published"}, "status"),
    ({"status": "draft", "title": "Renamed"}, "status"),
    ({"title": None}, "title"),
    ({"completionStatus": None}, "completionStatus"),
    ({"genres": ["space-opera"]}, "genres"),
    ({"tags": "a, b"}, "tags"),
    ({"coverUrl": "not a url"}, "coverUrl"),
]


def test_genres_route_lists_allowed_genres_for_any_signed_in_user() -> None:
    status, body = _send("GET", "/genres", roles={"ROLE_ADMIN"})

    assert status == 200
    assert body["items"][0] == {"slug": "fantasy", "name": "Fantasy"}
    assert [item["slug"] for item in body["items"]] == [genre.slug for genre in DEFAULT_GENRES]


def test_genres_route_requires_authentication() -> None:
    status, body = _send_anonymous("GET", "/genres")

    assert status == 401
    assert body["error"] == "unauthorized"


def test_create_manuscript_accepts_metadata_and_uses_the_pen_name_claim() -> None:
    status, body = _send("POST", "/manuscripts", roles=EDITOR_ROLES, body=FULL_METADATA, claims={"name": "Ash Vale"})

    assert status == 201
    assert set(body) == MANUSCRIPT_NOVEL_FIELDS
    assert {key: body[key] for key in MANUSCRIPT_NOVEL_FIELDS - {"id", "createdAt", "updatedAt"}} == {
        "title": "Dragon Ledger",
        "authorId": "user-1",
        "authorName": "Ash Vale",
        "isbn": "9780306406157",
        "status": "draft",
        "synopsis": "A ledger of dragons.",
        "coverUrl": "https://covers.example/dragon.png",
        "coverImageUrl": None,
        "genres": ["fantasy", "adventure"],
        "tags": ["slow burn", "dragons"],
        "completionStatus": "completed",
        "publishedChapterCount": 0,
        "latestChapterPublishedAt": None,
        "favoriteCount": 0,
        "chapterCount": 0,
        "draftChapterCount": 0,
        "moderation": None,
    }


def test_create_manuscript_defaults_metadata_and_falls_back_to_the_subject() -> None:
    status, body = _send("POST", "/manuscripts", roles=EDITOR_ROLES, body={"title": "Plain"}, user_id="writer-9")

    assert status == 201
    assert (body["authorName"], body["synopsis"], body["coverUrl"]) == ("writer-9", "", None)
    assert (body["genres"], body["tags"], body["completionStatus"]) == ([], [], "ongoing")


@pytest.mark.parametrize(("body", "field"), INVALID_CREATE_BODIES)
def test_create_manuscript_rejects_invalid_metadata(body: dict[str, object], field: str) -> None:
    status, response = _send("POST", "/manuscripts", roles=EDITOR_ROLES, body=body)

    assert status == 400
    assert response["error"] == "validation_error"
    assert response["field"] == field


@pytest.mark.parametrize(("body", "field"), INVALID_PATCH_BODIES)
def test_update_manuscript_rejects_invalid_changes(body: dict[str, object], field: str) -> None:
    status, response = _send("PATCH", "/manuscripts/novel-001", roles=EDITOR_ROLES, body=body)

    assert status == 400
    assert response["error"] == "validation_error"
    assert response["field"] == field


def test_update_after_publication_changes_metadata_and_refreshes_the_author_name() -> None:
    status, updated = _send(
        "PATCH",
        "/manuscripts/novel-001",
        roles=EDITOR_ROLES,
        body={
            "synopsis": "Rewritten.",
            "coverUrl": "https://covers.example/compass.png",
            "genres": ["mystery"],
            "tags": ["Clues"],
            "completionStatus": "hiatus",
        },
        claims={"name": "Pen Name"},
    )
    _, public = _send("GET", "/novels/novel-001")
    _, cleared = _send("PATCH", "/manuscripts/novel-001", roles=EDITOR_ROLES, body={"coverUrl": None, "tags": []})

    assert status == 200
    assert set(updated) == MANUSCRIPT_NOVEL_FIELDS
    assert (updated["status"], updated["title"], updated["authorName"]) == ("published", "The Glass Compass", "Pen Name")
    assert (updated["genres"], updated["tags"], updated["completionStatus"]) == (["mystery"], ["clues"], "hiatus")
    assert (updated["chapterCount"], updated["publishedChapterCount"], updated["draftChapterCount"]) == (1, 1, 0)
    assert set(public) == NOVEL_DETAIL_FIELDS
    assert (public["synopsis"], public["authorName"], public["coverUrl"]) == (
        "Rewritten.", "Pen Name", "https://covers.example/compass.png",
    )
    assert (cleared["coverUrl"], cleared["tags"], cleared["genres"]) == (None, [], ["mystery"])
    # The token carried no name this time, so the subject is the name again.
    assert cleared["authorName"] == "user-1"


def test_publishing_a_chapter_derives_counts_and_bumps_the_novel_update_time(monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter(f"2026-09-01T00:00:{second:02d}+00:00" for second in range(1, 60))
    monkeypatch.setattr("albedo_novels_infrastructure.composition.SystemClock.utcnow_iso", lambda self: next(times))
    _, first = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": "One"})
    _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": "Two"})
    _send("PUT", f"/manuscripts/novel-004/chapters/{first['chapterId']}", roles=EDITOR_ROLES, body={"body": "Text"})
    _, before = _send("GET", "/manuscripts/novel-004", roles=EDITOR_ROLES)
    _send("POST", f"/manuscripts/novel-004/chapters/{first['chapterId']}/publish", roles=EDITOR_ROLES)
    _, after = _send("GET", "/manuscripts/novel-004", roles=EDITOR_ROLES)
    _send("PUT", "/library/novel-004/favorite", user_id="reader-1")
    _, public = _send("GET", "/novels/novel-004")
    _, listed = _send("GET", "/manuscripts", roles=EDITOR_ROLES)

    assert (before["chapterCount"], before["draftChapterCount"], before["publishedChapterCount"]) == (2, 2, 0)
    assert before["latestChapterPublishedAt"] is None
    assert after["status"] == "published"
    assert (after["chapterCount"], after["draftChapterCount"], after["publishedChapterCount"]) == (2, 1, 1)
    assert after["updatedAt"] > before["updatedAt"]
    assert after["latestChapterPublishedAt"] == after["updatedAt"]
    assert set(public) == NOVEL_DETAIL_FIELDS
    assert (public["publishedChapterCount"], public["favoriteCount"]) == (1, 1)
    assert public["latestChapterPublishedAt"] == after["latestChapterPublishedAt"]
    assert all(set(item) == MANUSCRIPT_NOVEL_FIELDS for item in listed["items"])


@pytest.mark.parametrize(("params", "expected", "total"), CATALOG_CASES)
def test_catalog_searches_filters_sorts_and_pages(catalog: None, params: dict[str, str], expected: list[str], total: int) -> None:
    status, body = _send("GET", "/novels", params=params)

    assert status == 200
    assert catalog_ids(body) == expected
    assert body["total"] == total
    assert body["limit"] == int(params.get("limit", "20"))
    assert body["offset"] == int(params.get("offset", "0"))


@pytest.mark.parametrize(("params", "field"), INVALID_CATALOG_QUERIES)
def test_catalog_rejects_invalid_parameters(catalog: None, params: dict[str, str], field: str) -> None:
    status, body = _send("GET", "/novels", params=params)

    assert status == 400
    assert body["error"] == "validation_error"
    assert body["field"] == field


def test_catalog_items_carry_metadata_and_reader_figures(catalog: None) -> None:
    _, body = _send("GET", "/novels", params={"q": "dragon"})

    item = body["items"][0]
    assert set(item) == READER_NOVEL_FIELDS
    assert (item["authorName"], item["genres"], item["tags"]) == ("Ash Vale", ["fantasy", "adventure"], ["dragons", "slow burn"])
    assert (item["publishedChapterCount"], item["favoriteCount"]) == (2, 3)
    assert item["latestChapterPublishedAt"] == "2026-05-01T00:00:00+00:00"


@pytest.mark.parametrize(("method", "path"), [("POST", "/manuscripts"), ("PATCH", "/manuscripts/novel-004")])
def test_non_object_manuscript_body_names_the_body_field(method: str, path: str) -> None:
    status, response = _send(method, path, roles=EDITOR_ROLES, body=["not", "an", "object"])

    assert status == 400
    assert response == {"error": "validation_error", "message": "Request body must be a JSON object.", "field": "body"}


def test_bidi_and_over_long_name_claims_fall_back_to_the_subject() -> None:
    _, long_name = _send("POST", "/manuscripts", roles=EDITOR_ROLES, body={"title": "A"}, claims={"name": "x" * 300})
    _, bidi_name = _send("PATCH", "/manuscripts/novel-004", roles=EDITOR_ROLES, body={"title": "B"}, claims={"name": "\u202eevil"})

    assert long_name["authorName"] == "user-1"
    assert bidi_name["authorName"] == "user-1"


# Chapter lifecycle contract. The same scenarios run against the other
# adapter (tests/test_local_app.py and tests/test_health_handler.py).

MANUSCRIPT_CHAPTER_FIELDS = {
    "novelId", "chapterId", "title", "displayOrder", "status", "createdAt", "updatedAt", "publishedAt",
    "lastPublishedAt", "wordCount", "hasUnpublishedChanges", "publishedVersion", "latestVersion",
}
DRAFT_FIELDS = MANUSCRIPT_CHAPTER_FIELDS | {"version", "body"}
READER_CHAPTER_FIELDS = {
    "novelId", "chapterId", "title", "displayOrder", "version", "publishedAt", "lastPublishedAt", "wordCount", "body",
    "novelTitle", "number", "totalPublishedChapters", "previousChapterId", "nextChapterId",
}


def _chapter_path(chapter_id: str, suffix: str = "", novel_id: str = "novel-004") -> str:
    return f"/manuscripts/{novel_id}/chapters/{chapter_id}{suffix}"


def test_new_chapter_may_be_empty_and_its_draft_reads_as_empty() -> None:
    status, created = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES)
    draft_status, draft = _send("GET", _chapter_path(created["chapterId"]), roles=EDITOR_ROLES)
    _, with_body = _send(
        "POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": "Second", "body": "Two words"}
    )

    assert status == 201
    assert set(created) == MANUSCRIPT_CHAPTER_FIELDS
    assert (created["title"], created["status"], created["displayOrder"]) == ("Untitled chapter", "draft", 1)
    assert (created["latestVersion"], created["publishedVersion"], created["wordCount"]) == (0, None, 0)
    assert (created["publishedAt"], created["lastPublishedAt"], created["hasUnpublishedChanges"]) == (None, None, False)
    assert created["createdAt"] == created["updatedAt"]
    assert draft_status == 200
    assert set(draft) == DRAFT_FIELDS
    assert (draft["body"], draft["version"]) == ("", 0)
    assert (with_body["displayOrder"], with_body["latestVersion"], with_body["wordCount"]) == (2, 1, 2)


@pytest.mark.parametrize(
    ("body", "field"),
    [({"title": " "}, "title"), ({"title": None}, "title"), ({"body": 5}, "body"), ({"body": "x" * 500_001}, "body")],
)
def test_create_chapter_rejects_invalid_fields(body: dict[str, object], field: str) -> None:
    status, response = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body=body)

    assert status == 400
    assert (response["error"], response["field"]) == ("validation_error", field)


def test_draft_saves_coalesce_and_keep_readers_on_the_published_text() -> None:
    _, created = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": "Opening"})
    path = _chapter_path(created["chapterId"])
    first_status, first = _send("PUT", path, roles=EDITOR_ROLES, body={"title": "Prologue", "body": "First text"})
    _, second = _send("PUT", path, roles=EDITOR_ROLES, body={"body": "First text, longer"})
    publish_status, published = _send("POST", path + "/publish", roles=EDITOR_ROLES)
    _, edited = _send("PUT", path, roles=EDITOR_ROLES, body={"body": "Half-finished"})
    reader_status, reader_view = _send("GET", f"/novels/novel-004/chapters/{created['chapterId']}")
    _, republished = _send("POST", path + "/publish", roles=EDITOR_ROLES)
    _, reader_after = _send("GET", f"/novels/novel-004/chapters/{created['chapterId']}")
    _, versions = _send("GET", path + "/versions", roles=EDITOR_ROLES)

    assert first_status == 200
    assert set(first) == DRAFT_FIELDS
    assert (first["title"], first["version"], second["version"], second["title"]) == ("Prologue", 1, 1, "Prologue")
    assert second["updatedAt"] >= first["updatedAt"]
    assert publish_status == 200
    assert set(published) == MANUSCRIPT_CHAPTER_FIELDS
    assert (published["status"], published["publishedVersion"], published["hasUnpublishedChanges"]) == ("published", 1, False)
    assert published["publishedAt"] == published["lastPublishedAt"] is not None
    assert (edited["version"], edited["hasUnpublishedChanges"], edited["publishedVersion"]) == (2, True, 1)
    assert reader_status == 200
    assert set(reader_view) == READER_CHAPTER_FIELDS
    assert (reader_view["title"], reader_view["body"], reader_view["version"]) == ("Prologue", "First text, longer", 1)
    assert (republished["publishedVersion"], republished["hasUnpublishedChanges"]) == (2, False)
    assert republished["publishedAt"] == published["publishedAt"]
    assert reader_after["body"] == "Half-finished"
    assert [item["version"] for item in versions["items"]] == [2, 1]
    assert {"createdAt", "updatedAt", "createdBy"} <= set(versions["items"][0])


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "body"),
        ({"title": "Only a title"}, "body"),
        ({"body": None}, "body"),
        ({"body": "Text", "title": ""}, "title"),
        ({"body": "Text", "baseUpdatedAt": 5}, "baseUpdatedAt"),
    ],
)
def test_draft_save_rejects_invalid_fields(body: dict[str, object], field: str) -> None:
    _, created = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES)

    status, response = _send("PUT", _chapter_path(created["chapterId"]), roles=EDITOR_ROLES, body=body)

    assert status == 400
    assert (response["error"], response["field"]) == ("validation_error", field)


def test_empty_draft_saves_are_allowed_and_a_stale_base_returns_conflict() -> None:
    _, created = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"body": "Text"})
    path = _chapter_path(created["chapterId"])
    empty_status, emptied = _send("PUT", path, roles=EDITOR_ROLES, body={"body": "", "baseUpdatedAt": created["updatedAt"]})
    stale_status, stale = _send("PUT", path, roles=EDITOR_ROLES, body={"body": "Other tab", "baseUpdatedAt": created["updatedAt"]})
    fresh_status, _ = _send("PUT", path, roles=EDITOR_ROLES, body={"body": "This tab", "baseUpdatedAt": emptied["updatedAt"]})

    assert empty_status == 200
    assert (emptied["body"], emptied["wordCount"]) == ("", 0)
    assert stale_status == 409
    assert stale["error"] == "conflict"
    assert fresh_status == 200


def test_publish_requires_a_body_and_republishing_without_changes_is_a_no_op() -> None:
    _, created = _send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES)
    empty_status, empty = _send("POST", _chapter_path(created["chapterId"], "/publish"), roles=EDITOR_ROLES)
    first_status, first = _send("POST", _chapter_path("novel-001-chapter-1", "/publish", "novel-001"), roles=EDITOR_ROLES)
    _, second = _send("POST", _chapter_path("novel-001-chapter-1", "/publish", "novel-001"), roles=EDITOR_ROLES)

    assert empty_status == 400
    assert (empty["error"], empty["field"]) == ("validation_error", "body")
    assert first_status == 200
    assert first == second
    assert (first["publishedVersion"], first["hasUnpublishedChanges"]) == (1, False)


def test_unpublish_hides_the_chapter_from_readers_and_keeps_the_draft() -> None:
    path = _chapter_path("novel-001-chapter-1", novel_id="novel-001")
    status, hidden = _send("POST", path + "/unpublish", roles=EDITOR_ROLES)
    reader_status, _ = _send("GET", "/novels/novel-001/chapters/novel-001-chapter-1")
    book_status, _ = _send("GET", "/novels/novel-001")
    _, draft = _send("GET", path, roles=EDITOR_ROLES)
    _, again = _send("POST", path + "/unpublish", roles=EDITOR_ROLES)
    _, republished = _send("POST", path + "/publish", roles=EDITOR_ROLES)
    reader_after, _ = _send("GET", "/novels/novel-001/chapters/novel-001-chapter-1")

    assert status == 200
    assert (hidden["status"], hidden["publishedVersion"], hidden["latestVersion"]) == ("draft", None, 1)
    assert hidden["publishedAt"] is not None
    assert (reader_status, book_status) == (404, 404)
    assert draft["body"] == "The opening chapter of The Glass Compass."
    assert again == hidden
    assert republished["status"] == "published"
    assert reader_after == 200


def test_patch_renames_a_chapter_and_readers_see_the_new_title() -> None:
    path = _chapter_path("novel-001-chapter-1", novel_id="novel-001")
    status, renamed = _send("PATCH", path, roles=EDITOR_ROLES, body={"title": "Prologue"})
    invalid_status, invalid = _send("PATCH", path, roles=EDITOR_ROLES, body={"title": ""})
    missing_status, missing = _send("PATCH", path, roles=EDITOR_ROLES, body={})
    _, listed = _send("GET", "/novels/novel-001/chapters")
    _, reader_view = _send("GET", "/novels/novel-001/chapters/novel-001-chapter-1")

    assert status == 200
    assert set(renamed) == MANUSCRIPT_CHAPTER_FIELDS
    assert (renamed["title"], renamed["hasUnpublishedChanges"]) == ("Prologue", False)
    assert (invalid_status, invalid["field"], missing_status, missing["field"]) == (400, "title", 400, "title")
    assert listed["items"][0]["title"] == reader_view["title"] == "Prologue"


def test_reorder_applies_an_exact_permutation() -> None:
    ids = [_send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": t})[1]["chapterId"] for t in "ABC"]
    status, reordered = _send("PUT", "/manuscripts/novel-004/chapters/order", roles=EDITOR_ROLES, body={"chapterIds": [ids[2], ids[0], ids[1]]})
    invalid = [
        _send("PUT", "/manuscripts/novel-004/chapters/order", roles=EDITOR_ROLES, body=body)
        for body in ({"chapterIds": ids[:2]}, {"chapterIds": [*ids, ids[0]]}, {"chapterIds": [ids[0], ids[1], "x"]}, {"chapterIds": "a"}, {})
    ]
    _, listed = _send("GET", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES)

    assert status == 200
    assert [(item["chapterId"], item["displayOrder"]) for item in reordered["items"]] == [(ids[2], 1), (ids[0], 2), (ids[1], 3)]
    assert all(set(item) == MANUSCRIPT_CHAPTER_FIELDS for item in reordered["items"])
    assert [(code, body["field"]) for code, body in invalid] == [(400, "chapterIds")] * 5
    assert [item["chapterId"] for item in listed["items"]] == [ids[2], ids[0], ids[1]]


def test_delete_chapter_returns_no_content_and_compacts_the_order() -> None:
    ids = [_send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES, body={"title": t, "body": t})[1]["chapterId"] for t in "ABC"]
    status, body = _send("DELETE", _chapter_path(ids[1]), roles=EDITOR_ROLES)
    gone_status, _ = _send("GET", _chapter_path(ids[1]), roles=EDITOR_ROLES)
    again_status, _ = _send("DELETE", _chapter_path(ids[1]), roles=EDITOR_ROLES)
    _, listed = _send("GET", "/manuscripts/novel-004/chapters", roles=EDITOR_ROLES)

    assert (status, body) == (204, None)
    assert (gone_status, again_status) == (404, 404)
    assert [(item["chapterId"], item["displayOrder"]) for item in listed["items"]] == [(ids[0], 1), (ids[2], 2)]


def test_delete_manuscript_removes_the_novel_its_chapters_and_favorites() -> None:
    _send("PUT", "/library/novel-001/favorite", user_id="reader-1")
    _send("PUT", "/library/novel-002/favorite", user_id="reader-1")
    other_status, _ = _send("DELETE", "/manuscripts/novel-001", roles=EDITOR_ROLES, user_id="user-2")
    status, body = _send("DELETE", "/manuscripts/novel-001", roles=EDITOR_ROLES)
    manuscript_status, _ = _send("GET", "/manuscripts/novel-001", roles=EDITOR_ROLES)
    chapters_status, _ = _send("GET", "/manuscripts/novel-001/chapters", roles=EDITOR_ROLES)
    reader_status, _ = _send("GET", "/novels/novel-001/chapters/novel-001-chapter-1")
    _, library = _send("GET", "/library", user_id="reader-1")

    assert other_status == 404
    assert (status, body) == (204, None)
    assert (manuscript_status, chapters_status, reader_status) == (404, 404, 404)
    assert [item["novel"]["id"] for item in library["items"]] == ["novel-002"]


def test_public_version_history_route_is_gone() -> None:
    status, body = _send("GET", "/novels/novel-001/chapters/novel-001-chapter-1/versions")

    assert status == 404
    assert body["error"] == "not_found"


# Reader navigation and reading progress. The same scenarios run against the
# Lambda adapter in tests/test_health_handler.py.

@READER_NAVIGATION_SCENARIOS
def test_reader_navigation_and_progress(scenario) -> None:  # noqa: ANN001
    scenario(_send)


@PEN_NAME_SCENARIOS
def test_pen_name_refresh(scenario) -> None:  # noqa: ANN001
    scenario(_send)


# Administration: moderation and genre management. The same scenarios run
# against the other adapter.

@MODERATION_SCENARIOS
def test_moderation(scenario) -> None:  # noqa: ANN001
    scenario(_send)


def test_declared_content_length_over_the_route_limit_is_rejected_without_reading_the_body() -> None:
    # The header alone decides: the (small) body is never read.
    response = _request(
        "PUT",
        "/manuscripts/novel-001/cover",
        headers={"content-length": str(2 * 1024 * 1024 + 1), "content-type": "image/png"},
        content=b"tiny",
    )
    assert response.status_code == 413
    assert response.json() == {
        "error": "payload_too_large",
        "message": f"The request body must be {2 * 1024 * 1024} bytes or smaller.",
        "field": "body",
    }

    response = _request("POST", "/manuscripts", headers={"content-length": str(3 * 1024 * 1024 + 1)}, content=b"{}")
    assert response.status_code == 413


def test_streamed_body_without_content_length_is_capped() -> None:
    response = _request("GET", "/health", content=b"x" * (3 * 1024 * 1024 + 1))
    assert (response.status_code, response.json()["error"]) == (413, "payload_too_large")
    assert _request("GET", "/health", content=b"x" * 1024).status_code == 200


def test_local_app_startup_fails_fast_without_token_audiences(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTH_AUDIENCE", raising=False)
    monkeypatch.setenv("AUTH_AUDIENCES", " , ")

    async def run_lifespan() -> None:
        async with local_app._lifespan(local_app.app):
            pass

    with pytest.raises(ValueError, match="AUTH_AUDIENCES"):
        asyncio.run(run_lifespan())
