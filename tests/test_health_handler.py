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
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test, seeded_chapters, seeded_content

from albedo_novels_lambda.handler import lambda_handler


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


def test_chapter_publish_route_rejects_an_existing_publication() -> None:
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

    assert response["statusCode"] == 409
    assert json.loads(response["body"])["error"] == "conflict"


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
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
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

    # The seeded published chapter already has version 1.
    assert first["statusCode"] == 201
    assert json.loads(second["body"])["version"] == 3
    assert json.loads(latest["body"])["body"] == "Revised"
    assert [item["version"] for item in json.loads(versions["body"])["items"]] == [3, 2, 1]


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
