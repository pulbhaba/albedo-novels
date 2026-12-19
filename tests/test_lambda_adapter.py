from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from albedo_novels_core.domain.models import Chapter, ChapterId, ChapterStatus, NovelId, UserContext, UserId
from albedo_novels_infrastructure.auth import AuthenticationError
from albedo_novels_infrastructure.composition import build_http_strategies
from albedo_novels_infrastructure.persistence.in_memory import InMemoryChapterRepository
from albedo_novels_infrastructure.persistence.seeded_novel_dao import dao_test, seeded_chapters
from albedo_novels_lambda.handler import lambda_handler


@pytest.fixture(autouse=True)
def auth_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_ISSUER", "https://auth.example.test")
    monkeypatch.setenv("AUTH_AUDIENCE", "albedo-novel-service")
    monkeypatch.setenv("AUTH_JWKS_URL", "https://auth.example.test/jwks")
    monkeypatch.setattr("albedo_novels_lambda.handler.build_mysql_http_strategies", build_http_strategies)
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_NOVELS", dao_test())
    monkeypatch.setattr("albedo_novels_infrastructure.composition._LOCAL_CHAPTERS", seeded_chapters())


def _v2_event(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    body: dict[str, object] | None = None,
) -> dict[str, Any]:
    return {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "headers": headers or {},
        "queryStringParameters": query,
        "body": json.dumps(body) if body is not None else None,
    }


def _v1_event(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "httpMethod": method,
        "path": path,
        "headers": headers or {},
        "queryStringParameters": query,
    }


def test_lambda_maps_api_gateway_v1_event_to_paginated_json_response() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _v1_event(
                "GET",
                "/novels",
                headers={"Authorization": "Bearer access-token"},
                query={"limit": "1", "offset": "1"},
            ),
            None,
        )

    assert response["statusCode"] == 200
    assert response["headers"] == {"Content-Type": "application/json"}
    assert json.loads(response["body"]) == {
        "items": [
            {
                "id": "novel-002",
                "title": "A Map for Forgetting",
                "authorId": "user-2",
                "authorName": "user-2",
                "isbn": "978000000002",
                "status": "published",
                "createdAt": "2026-02-18T18:05:00+00:00",
                "updatedAt": "2026-02-22T08:42:00+00:00",
                "synopsis": "",
                "coverUrl": None,
                "coverImageUrl": None,
                "genres": [],
                "tags": [],
                "completionStatus": "ongoing",
                "publishedChapterCount": 1,
                "latestChapterPublishedAt": "2026-02-22T08:42:00+00:00",
                "favoriteCount": 0,
            }
        ],
        "total": 3,
        "limit": 1,
        "offset": 1,
    }


def test_lambda_adds_cors_headers_for_configured_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://reader.example")
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _v2_event(
                "GET",
                "/novels",
                headers={
                    "authorization": "Bearer access-token",
                    "origin": "https://reader.example",
                },
            ),
            None,
        )

    assert response["headers"]["Access-Control-Allow-Origin"] == "https://reader.example"
    assert response["headers"]["Vary"] == "Origin"


def test_lambda_handles_allowed_cors_preflight_without_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://reader.example")

    response = lambda_handler(
        _v2_event(
            "OPTIONS",
            "/novels",
            headers={
                "origin": "https://reader.example",
                "access-control-request-method": "PATCH",
                "access-control-request-headers": "authorization, content-type",
            },
        ),
        None,
    )

    assert response["statusCode"] == 204
    assert response["body"] == ""
    assert response["headers"]["Access-Control-Allow-Origin"] == "https://reader.example"
    assert response["headers"]["Access-Control-Allow-Methods"] == "GET, POST, PATCH, PUT, DELETE, OPTIONS"
    assert response["headers"]["Access-Control-Allow-Headers"] == "Authorization, Content-Type"


def test_lambda_does_not_allow_unconfigured_cors_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://reader.example")

    response = lambda_handler(
        _v2_event("OPTIONS", "/novels", headers={"origin": "https://evil.example"}),
        None,
    )

    assert response["statusCode"] == 204
    assert "Access-Control-Allow-Origin" not in response["headers"]


def test_lambda_rejects_invalid_catalog_pagination() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("viewer-1"), frozenset({"ROLE_USER"})),
    ):
        response = lambda_handler(
            _v2_event(
                "GET",
                "/novels",
                headers={"authorization": "Bearer access-token"},
                query={"limit": "not-a-number", "offset": "-4"},
            ),
            None,
        )

    assert response["statusCode"] == 400
    assert json.loads(response["body"]) == {
        "error": "validation_error",
        "message": "limit must be an integer between 1 and 100.",
        "field": "limit",
    }


def test_lambda_maps_invalid_bearer_token_to_unauthorized_response() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        side_effect=AuthenticationError("Access token is invalid or expired."),
    ):
        response = lambda_handler(
            _v2_event(
                "GET",
                "/novels",
                headers={"authorization": "Bearer expired-token"},
            ),
            None,
        )

    assert response == {
        "statusCode": 401,
        "headers": {
            "Content-Type": "application/json",
            "WWW-Authenticate": "Bearer",
        },
        "body": json.dumps(
            {
                "error": "unauthorized",
                "message": "Access token is invalid or expired.",
            }
        ),
    }


def test_lambda_creates_owned_draft() -> None:
    with patch(
        "albedo_novels_infrastructure.auth.JwtVerifier.verify",
        return_value=UserContext(UserId("creator-1"), frozenset({"ROLE_EDITOR"})),
    ):
        response = lambda_handler(
            _v2_event(
                "POST",
                "/manuscripts",
                headers={"authorization": "Bearer access-token"},
                body={"title": "A New Novel", "isbn": "978-000000099"},
            ),
            None,
        )

    assert response["statusCode"] == 201
    assert response["headers"]["Content-Type"] == "application/json"
    body = json.loads(response["body"])
    assert body["title"] == "A New Novel"
    assert body["authorId"] == "creator-1"
    assert body["status"] == "draft"
