from __future__ import annotations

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
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test

from albedo_novels_lambda.handler import lambda_handler


@pytest.fixture(autouse=True)
def auth_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_ISSUER", "https://auth.example.test")
    monkeypatch.setenv("AUTH_AUDIENCE", "albedo-novel-service")
    monkeypatch.setenv("AUTH_JWKS_URL", "https://auth.example.test/jwks")
    monkeypatch.setattr("albedo_novels_lambda.handler.build_mysql_http_strategies", build_http_strategies)
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_NOVELS", dao_test())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_LIBRARY", InMemoryLibraryRepository())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CONTENT", InMemoryContentStorage())
    monkeypatch.setattr(
        "albedo_novels_infrastructure.composition._LOCAL_CHAPTERS",
        InMemoryChapterRepository(
            Chapter(NovelId(f"novel-00{index}"), ChapterId("chapter-1"), "Chapter 1", 1, ChapterStatus.PUBLISHED)
            for index in range(1, 4)
        ),
    )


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
        return_value=UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"})),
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
        return_value=UserContext(UserId("reader-1")),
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
        return_value=UserContext(UserId("reader-1")),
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


def test_chapter_publish_route_rejects_an_existing_publication() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "POST",
                "/manuscripts/novel-001/chapters/chapter-1/publish",
                headers={"authorization": "Bearer access-token"},
            ),
            None,
        )

    assert response["statusCode"] == 409
    assert json.loads(response["body"])["error"] == "conflict"


def test_get_novels_returns_paginated_list_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1")),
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


def test_get_novels_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/novels"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"])["error"] == "unauthorized"


def test_public_chapter_read_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("GET", "/novels/novel-001/chapters/chapter-1"), None)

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
    assert body["isbn"] == "978-000000444"
    assert body["status"] == "draft"


def test_update_draft_rejects_published_novel() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _event(
                "PATCH",
                "/manuscripts/novel-001",
                headers={"authorization": "Bearer access-token"},
                body={"title": "Nope"},
            ),
            None,
        )

    assert response["statusCode"] == 409
    assert json.loads(response["body"])["error"] == "conflict"


def test_publish_route_returns_401_when_bearer_missing() -> None:
    response = lambda_handler(_event("POST", "/manuscripts/novel-004/chapters/chapter-1/publish"), None)

    assert response["statusCode"] == 401
    assert json.loads(response["body"]) == {
        "error": "unauthorized",
        "message": "A bearer token is required.",
    }


def test_get_novels_clamps_oversized_limit() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1")),
    ):
        response = lambda_handler(
            _event("GET", "/novels", headers={"authorization": "Bearer access-token"}, query={"limit": "1000"}),
            None,
        )

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["limit"] == 100


def test_get_novel_returns_published_novel_payload_when_authenticated() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1")),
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
        return_value=UserContext(UserId("viewer-1")),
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
        return_value=UserContext(UserId("lambda-favorite-reader")),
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
        return_value=UserContext(UserId("lambda-favorite-reader")),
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
        return_value=UserContext(UserId("lambda-library-reader")),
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
        return_value=UserContext(UserId("lambda-delete-reader")),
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
    user = UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"}))
    headers = {"authorization": "Bearer access-token"}
    with patch("albedo_novels_infrastructure.auth.JwtVerifier.verify", return_value=user):
        first = lambda_handler(_event("PUT", "/manuscripts/novel-001/chapters/chapter-1", headers=headers, body={"body": "Draft"}), None)
        second = lambda_handler(_event("PUT", "/manuscripts/novel-001/chapters/chapter-1", headers=headers, body={"body": "Revised"}), None)
        latest = lambda_handler(_event("GET", "/novels/novel-001/chapters/chapter-1", headers=headers), None)
        versions = lambda_handler(_event("GET", "/manuscripts/novel-001/chapters/chapter-1/versions", headers=headers), None)

    assert first["statusCode"] == 201
    assert json.loads(second["body"])["version"] == 2
    assert json.loads(latest["body"])["body"] == "Revised"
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
    assert set(first_body) == {"novelId", "chapterId", "title", "displayOrder", "status"}
    assert first_body["status"] == "draft"
    assert first_body["displayOrder"] == 1
    assert second["statusCode"] == 201
    assert listed["statusCode"] == 200
    assert second_body["displayOrder"] == 2
    assert [item["chapterId"] for item in listed_body["items"]] == [
        first_body["chapterId"], second_body["chapterId"]
    ]
    assert listed_body["items"][0]["title"] == "Opening"
    assert content["statusCode"] == 201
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
        return_value=UserContext(UserId("reader-1")),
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
        return_value=UserContext(UserId("user-1"), frozenset({"ROLE_EDITOR"})),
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
        return_value=UserContext(UserId("reader-1")),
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
