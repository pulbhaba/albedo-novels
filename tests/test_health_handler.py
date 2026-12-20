from __future__ import annotations

import base64
import json
from typing import Any, Mapping
from unittest.mock import patch

import pytest

from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterId,
    ChapterStatus,
    NovelId,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.composition import build_http_strategies
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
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
from albedo_novels_lambda.handler import lambda_handler


READER_NOVEL_FIELDS = {
    "id", "title", "authorId", "authorName", "isbn", "status", "createdAt", "updatedAt",
    "synopsis", "coverUrl", "coverImageUrl", "genres", "tags", "completionStatus",
    "publishedChapterCount", "latestChapterPublishedAt", "favoriteCount",
}
MANUSCRIPT_NOVEL_FIELDS = READER_NOVEL_FIELDS | {"chapterCount", "draftChapterCount", "moderation"}
NOVEL_DETAIL_FIELDS = READER_NOVEL_FIELDS | {"inLibrary", "progress"}


@pytest.fixture(autouse=True)
def auth_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_ISSUER", "https://auth.example.test")
    monkeypatch.setenv("AUTH_AUDIENCE", "albedo-novel-service")
    monkeypatch.setenv("AUTH_JWKS_URL", "https://auth.example.test/jwks")
    monkeypatch.setattr("albedo_novels_lambda.handler.build_mysql_http_strategies", build_http_strategies)
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_NOVELS", dao_test())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_LIBRARY", InMemoryLibraryRepository())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CONTENT", seeded_content())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CHAPTERS", seeded_chapters())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_PROGRESS", InMemoryReadingProgressRepository())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_GENRES", StaticGenreRepository(DEFAULT_GENRES))
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_COVERS", InMemoryCoverImageStorage())
    monkeypatch.delenv("NOVELS_CHAPTER_CONTENT_DIR", raising=False)


def _event(method: str, path: str, headers: Mapping[str, str] | None = None, query: dict[str, str] | None = None, body: dict[str, object] | None = None) -> dict[str, Any]:
    return {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "headers": headers or {},
        "queryStringParameters": query,
        "body": json.dumps(body) if body is not None else None,
    }


def test_health_route_returns_ok() -> None:
    response = lambda_handler(_event("GET", "/health"), None)

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "status": "ok",
        "service": "albedo-novel-service",
    }


def test_chapter_publish_route_publishes_existing_content_for_editor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chapter = Chapter(
        NovelId("novel-004"),
        ChapterId("chapter-new"),
        "Opening",
        1,
        ChapterStatus.DRAFT,
    )
    content = InMemoryContentStorage()
    content.save(ChapterContent(
        NovelId("novel-004"),
        ChapterId("chapter-new"),
        1,
        "Opening text",
        "2026-08-20T00:00:00+00:00",
        UserId("user-1"),
    ))
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository([chapter]),
    )
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CONTENT", content)
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "POST",
                "/manuscripts/novel-004/chapters/chapter-new/publish",
                headers={"authorization": "Bearer access-token"},
            ),
            None,
        )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        public_book = lambda_handler(
            _event("GET", "/novels/novel-004", headers={"authorization": "Bearer access-token"}),
            None,
        )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["status"] == "published"
    assert public_book["statusCode"] == 200


def test_publish_route_rejects_reader() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event(
                "POST",
                "/manuscripts/novel-004/chapters/chapter-new/publish",
                headers={"authorization": "Bearer access-token"},
            ),
            None,
        )

    assert response["statusCode"] == 403
    assert json.loads(response["body"])["error"] == "forbidden"


def test_chapter_publish_route_is_a_no_op_for_a_publication_without_changes() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "POST",
                "/manuscripts/novel-001/chapters/novel-001-chapter-1/publish",
                headers={"authorization": "Bearer access-token"},
            ),
            None,
        )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["hasUnpublishedChanges"] is False


def test_get_novels_returns_paginated_list_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event("GET", "/novels", headers={"authorization": "Bearer access-token"}, query={"limit": "2"}),
            None,
        )

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["total"] == 3
    assert body["limit"] == 2
    assert body["offset"] == 0
    # Default order: most recent published chapter first.
    assert [item["id"] for item in body["items"]] == ["novel-003", "novel-002"]
    sample = body["items"][0]
    assert set(sample.keys()) == READER_NOVEL_FIELDS
    assert sample["authorId"] == "user-3"


def test_get_novels_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/novels"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["error"] == "unauthorized"


def test_public_chapter_read_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/novels/novel-001/chapters/novel-001-chapter-1"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["error"] == "unauthorized"


def test_create_novel_returns_owned_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("creator-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "POST",
                "/manuscripts",
                headers={"authorization": "Bearer access-token"},
                body={"title": "A New Novel", "isbn": "978-000000099"},
            ),
            None,
        )

    assert response["statusCode"] == 201
    body = json.loads(response["body"])
    assert body["title"] == "A New Novel"
    assert body["authorId"] == "creator-1"
    assert body["status"] == "draft"


def test_create_novel_rejects_invalid_body() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("creator-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event("POST", "/manuscripts", headers={"authorization": "Bearer access-token"}, body={"title": ""}),
            None,
        )

    assert response["statusCode"] == 400
    assert json.loads(response["body"])["error"] == "validation_error"


def test_update_draft_returns_updated_owned_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "PATCH",
                "/manuscripts/novel-004",
                headers={"authorization": "Bearer access-token"},
                body={"title": "Iron Orchids", "isbn": "978-000000444"},
            ),
            None,
        )

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["title"] == "Iron Orchids"
    assert body["isbn"] == "978000000444"
    assert body["status"] == "draft"


def test_update_manuscript_is_allowed_after_publication() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "PATCH",
                "/manuscripts/novel-001",
                headers={"authorization": "Bearer access-token"},
                body={"title": "Renamed"},
            ),
            None,
        )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["title"] == "Renamed"
    assert json.loads(response["body"])["status"] == "published"


def test_publish_route_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("POST", "/manuscripts/novel-004/chapters/chapter-1/publish"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"]) == {
        "error": "unauthorized",
        "message": "A bearer token is required.",
    }


def test_get_novels_rejects_oversized_limit() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event("GET", "/novels", headers={"authorization": "Bearer access-token"}, query={"limit": "1000"}),
            None,
        )

    assert response["statusCode"] == 400
    assert json.loads(response["body"])["field"] == "limit"


def test_get_novel_returns_published_novel_payload_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event("GET", "/novels/novel-001", headers={"authorization": "Bearer access-token"}),
            None,
        )

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["id"] == "novel-001"
    assert body["status"] == "published"
    assert body["authorId"] == "user-1"


def test_get_novel_returns_404_for_missing_novel() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event("GET", "/novels/novel-missing", headers={"authorization": "Bearer access-token"}),
            None,
        )

    assert response["statusCode"] == 404
    assert json.loads(response["body"])["error"] == "not_found"


def test_get_novel_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/novels/novel-001"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["error"] == "unauthorized"


def test_add_favorite_returns_the_existing_entry_when_repeated() -> None:
    event = _event(
        "PUT",
        "/library/novel-001/favorite",
        headers={"authorization": "Bearer access-token"},
    )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("lambda-favorite-reader"), frozenset({"ROLE_USER"})),
    ):
        first = lambda_handler(event, None)
        second = lambda_handler(event, None)

    assert first["statusCode"] == 200
    assert second["statusCode"] == 200
    assert json.loads(first["body"]) == json.loads(second["body"])
    assert json.loads(first["body"])["novelId"] == "novel-001"


def test_add_favorite_rejects_an_unreadable_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("lambda-favorite-reader"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _event(
                "PUT",
                "/library/novel-004/favorite",
                headers={"authorization": "Bearer access-token"},
            ),
            None,
        )

    assert response["statusCode"] == 404
    assert json.loads(response["body"])["error"] == "not_found"


def test_list_library_returns_current_users_favorites(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition.SystemClock.utcnow_iso",
        lambda self: "2026-08-21T00:00:00+00:00",
    )
    event = _event(
        "PUT",
        "/library/novel-002/favorite",
        headers={"authorization": "Bearer access-token"},
    )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("lambda-library-reader"), frozenset({"ROLE_USER"})),
    ):
        lambda_handler(event, None)
        response = lambda_handler(
            _event("GET", "/library", headers={"authorization": "Bearer access-token"}),
            None,
        )

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["items"][0]["novel"]["id"] == "novel-002"
    assert body["items"][0]["novel"]["title"] == "A Map for Forgetting"
    assert body["items"][0]["favoritedAt"].startswith("2026-08-21T")


def test_list_library_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/library"), None)

    assert response["statusCode"] == 401


def test_remove_favorite_is_idempotent_and_scoped_to_the_authenticated_user() -> None:
    favorite_event = _event(
        "PUT",
        "/library/novel-001/favorite",
        headers={"authorization": "Bearer access-token"},
    )
    remove_event = _event(
        "DELETE",
        "/library/novel-001/favorite",
        headers={"authorization": "Bearer access-token"},
    )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("lambda-delete-reader"), frozenset({"ROLE_USER"})),
    ):
        lambda_handler(favorite_event, None)
        first = lambda_handler(remove_event, None)
        second = lambda_handler(remove_event, None)

    assert first["statusCode"] == 204
    assert second["statusCode"] == 204


def test_remove_favorite_requires_authentication() -> None:
    response = lambda_handler(_event("DELETE", "/library/novel-001/favorite"), None)

    assert response["statusCode"] == 401


def test_chapter_content_routes_write_read_and_list_versions() -> None:
    user = UserContext(UserId("user-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"}))
    headers = {"authorization": "Bearer access-token"}
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        first = lambda_handler(_event("PUT", "/manuscripts/novel-001/chapters/novel-001-chapter-1", headers=headers, body={"body": "Draft"}), None)
        second = lambda_handler(_event("PUT", "/manuscripts/novel-001/chapters/novel-001-chapter-1", headers=headers, body={"body": "Revised"}), None)
        latest = lambda_handler(_event("GET", "/novels/novel-001/chapters/novel-001-chapter-1", headers=headers), None)
        versions = lambda_handler(_event("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1/versions", headers=headers), None)

    # The seeded published chapter has version 1; edits coalesce into version 2
    # and readers keep the published version until "publish changes".
    assert first["statusCode"] == 200
    assert json.loads(second["body"])["version"] == 2
    assert json.loads(latest["body"])["body"] == "The opening chapter of The Glass Compass."
    assert [item["version"] for item in json.loads(versions["body"])["items"]] == [2, 1]


def test_chapter_metadata_routes_return_canonical_ids_in_display_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository(),
    )
    owner = UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"}))
    headers = {"authorization": "Bearer access-token"}
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=owner):
        first = lambda_handler(
            _event("POST", "/manuscripts/novel-004/chapters", headers=headers, body={"title": "Opening"}), None
        )
        second = lambda_handler(
            _event("POST", "/manuscripts/novel-004/chapters", headers=headers, body={"title": "The Journey"}), None
        )
        listed = lambda_handler(_event("GET", "/manuscripts/novel-004/chapters", headers=headers), None)
        chapter_id = json.loads(first["body"])["chapterId"]
        content = lambda_handler(
            _event(
                "PUT", f"/manuscripts/novel-004/chapters/{chapter_id}", headers=headers, body={"body": "Opening text"}
            ),
            None,
        )

    first_body = json.loads(first["body"])
    second_body = json.loads(second["body"])
    listed_body = json.loads(listed["body"])
    assert first["statusCode"] == 201
    assert set(first_body) == MANUSCRIPT_CHAPTER_FIELDS
    assert first_body["status"] == "draft"
    assert first_body["displayOrder"] == 1
    assert second["statusCode"] == 201
    assert listed["statusCode"] == 200
    assert second_body["displayOrder"] == 2
    assert [item["chapterId"] for item in listed_body["items"]] == [
        first_body["chapterId"], second_body["chapterId"]
    ]
    assert listed_body["items"][0]["title"] == "Opening"
    assert content["statusCode"] == 200
    assert json.loads(content["body"])["chapterId"] == first_body["chapterId"]


def test_chapter_metadata_routes_validate_input_and_apply_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository(),
    )
    headers = {"authorization": "Bearer access-token"}
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        invalid = lambda_handler(
            _event("POST", "/manuscripts/novel-004/chapters", headers=headers, body={"title": " "}), None
        )
        missing = lambda_handler(_event("GET", "/manuscripts/missing/chapters", headers=headers), None)
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        forbidden = lambda_handler(
            _event("POST", "/manuscripts/novel-004/chapters", headers=headers, body={"title": "No access"}), None
        )

    assert invalid["statusCode"] == 400
    assert json.loads(invalid["body"])["error"] == "validation_error"
    assert missing["statusCode"] == 404
    assert json.loads(missing["body"])["error"] == "not_found"
    assert forbidden["statusCode"] == 403
    assert json.loads(forbidden["body"])["error"] == "forbidden"


def test_manuscript_listing_is_role_gated_and_scoped_to_the_signed_in_editor() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"})),
    ):
        listed = lambda_handler(
            _event("GET", "/manuscripts", headers={"authorization": "Bearer access-token"}),
            None,
        )
        public_draft = lambda_handler(
            _event("GET", "/novels/novel-004", headers={"authorization": "Bearer access-token"}),
            None,
        )
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
    ):
        forbidden = lambda_handler(
            _event("GET", "/manuscripts", headers={"authorization": "Bearer access-token"}),
            None,
        )

    assert listed["statusCode"] == 200
    assert [item["id"] for item in json.loads(listed["body"])["items"]] == [
        "novel-004",
        "novel-001",
    ]
    assert public_draft["statusCode"] == 404
    assert forbidden["statusCode"] == 403


# Independent roles, ownership, and error-shape parity. The same scenarios are
# asserted against the FastAPI adapter in tests/test_local_app.py.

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


def _call(method: str, path: str, roles: set[str], body: dict[str, object] | None = None, user_id: str = "user-1") -> dict[str, Any]:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId(user_id), frozenset(roles)),
    ):
        return lambda_handler(_event(method, path, headers={"authorization": "Bearer access-token"}, body=body), None)


@pytest.mark.parametrize(("method", "path", "body"), READER_ROUTES)
@pytest.mark.parametrize("roles", [{"ROLE_ADMIN"}, {"ROLE_EDITOR"}], ids=["admin-only", "editor-only"])
def test_reader_routes_require_the_user_role(roles: set[str], method: str, path: str, body: dict[str, object] | None) -> None:
    response = _call(method, path, roles, body)

    assert response["statusCode"] == 403
    assert json.loads(response["body"])["error"] == "forbidden"


@pytest.mark.parametrize(("method", "path", "body"), MANUSCRIPT_ROUTES)
@pytest.mark.parametrize("roles", [{"ROLE_ADMIN"}, {"ROLE_USER"}], ids=["admin-only", "user-only"])
def test_manuscript_routes_require_the_editor_role_even_for_the_author(
    roles: set[str], method: str, path: str, body: dict[str, object] | None
) -> None:
    response = _call(method, path, roles, body)

    assert response["statusCode"] == 403
    assert json.loads(response["body"])["error"] == "forbidden"


@pytest.mark.parametrize(("method", "path", "body"), READER_ROUTES)
def test_user_role_alone_grants_reader_routes(method: str, path: str, body: dict[str, object] | None) -> None:
    response = _call(method, path, {"ROLE_USER"}, body)

    assert response["statusCode"] in {200, 204}


@pytest.mark.parametrize(("method", "path", "body"), OWNED_MANUSCRIPT_ROUTES)
def test_another_editors_manuscript_is_indistinguishable_from_a_missing_one(
    method: str, path: str, body: dict[str, object] | None
) -> None:
    other = _call(method, path, {"ROLE_EDITOR"}, body, user_id="editor-b")
    missing = _call(method, path.replace("novel-00", "missing-00"), {"ROLE_EDITOR"}, body, user_id="editor-b")

    assert other["statusCode"] == 404
    assert json.loads(other["body"]) == json.loads(missing["body"])


def test_owner_editor_reaches_their_own_manuscript_routes() -> None:
    assert _call("GET", "/manuscripts/novel-004", {"ROLE_EDITOR"})["statusCode"] == 200
    assert _call("GET", "/manuscripts/novel-001/chapters", {"ROLE_EDITOR"})["statusCode"] == 200
    assert _call("GET", "/manuscripts/novel-001/chapters/novel-001-chapter-1", {"ROLE_EDITOR"})["statusCode"] == 200


def test_duplicate_isbn_returns_conflict_and_isbn_is_optional() -> None:
    duplicate_create = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Copy", "isbn": "978-000000001"})
    duplicate_update = _call("PATCH", "/manuscripts/novel-004", {"ROLE_EDITOR"}, {"isbn": "978-000000002"})
    without_isbn = [_call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": f"No ISBN {index}"}) for index in range(2)]
    blank_isbn = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Blank", "isbn": " "})

    for response in (duplicate_create, duplicate_update):
        assert response["statusCode"] == 409
        assert json.loads(response["body"]) == {"error": "conflict", "message": "Another novel already uses this ISBN."}
    assert [response["statusCode"] for response in without_isbn] == [201, 201]
    assert [json.loads(response["body"])["isbn"] for response in without_isbn] == [None, None]
    assert blank_isbn["statusCode"] == 201
    assert json.loads(blank_isbn["body"])["isbn"] is None


def test_unknown_route_returns_not_found_and_wrong_method_returns_405() -> None:
    unknown = lambda_handler(_event("GET", "/nope"), None)
    wrong_method = lambda_handler(_event("DELETE", "/novels"), None)

    assert unknown["statusCode"] == 404
    assert json.loads(unknown["body"]) == {"error": "not_found", "message": "Route was not found."}
    assert wrong_method["statusCode"] == 405
    assert wrong_method["headers"]["Allow"] == "GET"
    assert json.loads(wrong_method["body"]) == {
        "error": "method_not_allowed",
        "message": "Method DELETE is not allowed for this route.",
    }


def test_no_content_response_has_an_empty_body() -> None:
    response = _call("DELETE", "/library/novel-001/favorite", {"ROLE_USER"})

    assert response["statusCode"] == 204
    assert response["body"] == ""
    assert "Content-Type" not in response["headers"]


@pytest.mark.parametrize("path", ["/novels", "/unknown"])
def test_plain_options_request_returns_no_content(path: str) -> None:
    response = lambda_handler(_event("OPTIONS", path), None)

    assert response["statusCode"] == 204
    assert response["body"] == ""


def test_hyphenated_isbn_duplicate_is_detected_after_normalization() -> None:
    response = _call("POST", "/manuscripts", {"ROLE_EDITOR"}, {"title": "Copy", "isbn": "978 000 000 001"})

    assert response["statusCode"] == 409
    assert json.loads(response["body"])["error"] == "conflict"


def _send(
    method: str,
    path: str,
    *,
    roles: set[str] | None = None,
    body: dict[str, object] | None = None,
    params: dict[str, str] | None = None,
    user_id: str = "user-1",
    claims: dict[str, object] | None = None,
) -> tuple[int, Any]:
    user = UserContext(UserId(user_id), frozenset(roles or {"ROLE_USER"}), dict(claims or {}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        response = lambda_handler(
            _event(method, path, headers={"authorization": "Bearer access-token"}, query=params, body=body), None
        )
    return response["statusCode"], json.loads(response["body"]) if response["body"] else None


def _send_anonymous(method: str, path: str) -> tuple[int, Any]:
    response = lambda_handler(_event(method, path), None)
    return response["statusCode"], json.loads(response["body"])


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
    """Send bytes the way API Gateway does (base64); return the status, lower-cased headers, and body bytes."""
    headers = {"authorization": "Bearer access-token"} if authenticated else {}
    if content_type is not None:
        headers["content-type"] = content_type
    event = _event(method, path, headers=headers)
    if data is not None:
        event["body"] = base64.b64encode(data).decode("ascii")
        event["isBase64Encoded"] = True
    user = UserContext(UserId(user_id), frozenset(roles or {"ROLE_USER"}))
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        response = lambda_handler(event, None)
    body = base64.b64decode(response["body"]) if response.get("isBase64Encoded") else response["body"].encode("utf-8")
    return response["statusCode"], {key.lower(): value for key, value in response["headers"].items()}, body


@COVER_SCENARIOS
def test_covers(scenario) -> None:  # noqa: ANN001
    scenario(_send, _send_raw)


# Novel metadata, derived figures, and the catalog. The same scenarios run
# against the FastAPI adapter in tests/test_local_app.py.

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
# FastAPI adapter in tests/test_local_app.py.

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


def test_lambda_measures_the_body_before_decoding_it() -> None:
    limit = 2 * 1024 * 1024
    # Not valid base64 at all: the size alone rejects it, nothing is decoded.
    oversize = {**_event("PUT", "/manuscripts/novel-001/cover"), "body": "!" * (limit * 4 // 3 + 8), "isBase64Encoded": True}
    response = lambda_handler(oversize, None)
    assert response["statusCode"] == 413
    assert json.loads(response["body"]) == {
        "error": "payload_too_large",
        "message": f"The request body must be {limit} bytes or smaller.",
        "field": "body",
    }

    # Exactly at the limit (with base64 padding) is not too large; it fails authentication instead.
    at_limit = {
        **_event("PUT", "/manuscripts/novel-001/cover"),
        "body": base64.b64encode(b"\x00" * limit).decode("ascii"),
        "isBase64Encoded": True,
    }
    assert lambda_handler(at_limit, None)["statusCode"] == 401

    text = {**_event("POST", "/manuscripts"), "body": "é" * (3 * 1024 * 1024 // 2 + 1)}
    assert lambda_handler(text, None)["statusCode"] == 413
