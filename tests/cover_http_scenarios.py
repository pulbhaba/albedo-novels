"""Cover image HTTP scenarios run against both adapters.

``tests/test_local_app.py`` (FastAPI) and ``tests/test_health_handler.py``
(Lambda) each pass their own ``send`` (JSON) and ``send_raw`` (bytes)
functions, so status codes, headers, and bodies are asserted identically for
both. ``send_raw`` returns ``(status, lower-cased headers, body bytes)``.
Data comes from the seeded in-memory composition: ``novel-001`` (owned by
``user-1``) is published with a published chapter, ``novel-002`` belongs to
``user-2``, and ``novel-004`` (owned by ``user-1``) is an unpublished draft.
"""
from __future__ import annotations

from io import BytesIO
import json
import re
from typing import Any, Callable

from PIL import Image
import pytest

from albedo_novels_infrastructure import composition
from albedo_novels_infrastructure.http import ROUTES


Send = Callable[..., tuple[int, Any]]
SendRaw = Callable[..., tuple[int, dict[str, str], bytes]]

EDITOR = {"ROLE_EDITOR"}
ADMIN = {"ROLE_ADMIN"}
NOVEL = "novel-001"
OTHER_NOVEL = "novel-002"
DRAFT = "novel-004"
COVER_URL = re.compile(r"/covers/(?P<novel>[^/]+)/(?P<hash>[0-9a-f]{64})\.(?P<ext>jpg|png|webp)")
FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
PUBLIC_ROUTES = {("GET", "/health"), ("GET", "/covers/{novel_id}/{file_name}")}


def image(media_type: str = "image/png", size: tuple[int, int] = (300, 450), **options: object) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "teal").save(output, format=FORMATS[media_type], **options)
    return output.getvalue()


def _upload(send_raw: SendRaw, novel: str, data: bytes, content_type: str | None = "image/png", **kwargs: Any):
    status, headers, body = send_raw("PUT", f"/manuscripts/{novel}/cover", data=data, content_type=content_type, roles=EDITOR, **kwargs)
    return status, json.loads(body) if body else None


def _json(body: bytes) -> Any:
    return json.loads(body)


def check_upload_sets_cover_image_url_and_serves_it_publicly(send: Send, send_raw: SendRaw) -> None:
    exif = Image.Exif()
    exif[0x010F] = "Camera Maker"
    status, manuscript = _upload(send_raw, NOVEL, image("image/jpeg", exif=exif), "image/jpeg")

    assert status == 200
    match = COVER_URL.fullmatch(manuscript["coverImageUrl"])
    assert match is not None and (match["novel"], match["ext"]) == (NOVEL, "jpg")
    assert manuscript["coverUrl"] is None
    assert manuscript["moderation"] is None

    status, reader_view = send("GET", f"/novels/{NOVEL}")
    assert (status, reader_view["coverImageUrl"]) == (200, manuscript["coverImageUrl"])
    _, catalog = send("GET", "/novels")
    assert {item["id"]: item["coverImageUrl"] for item in catalog["items"]}[NOVEL] == manuscript["coverImageUrl"]

    # No bearer token: plain <img> tags load the cover.
    status, headers, body = send_raw("GET", manuscript["coverImageUrl"], authenticated=False)
    assert status == 200
    assert headers["content-type"] == "image/jpeg"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert headers["cross-origin-resource-policy"] == "cross-origin"
    assert "set-cookie" not in headers
    assert b"Camera Maker" not in body
    with Image.open(BytesIO(body)) as served:
        assert (served.format, served.size) == ("JPEG", (300, 450))

    # A bearer token changes nothing.
    assert send_raw("GET", manuscript["coverImageUrl"])[0] == 200


def check_upload_rejections(send: Send, send_raw: SendRaw) -> None:
    png = image()
    cases = [
        (image(), "image/gif", 415, "unsupported_media_type", "Content-Type"),
        (image(), None, 415, "unsupported_media_type", "Content-Type"),
        (png, "image/jpeg", 400, "validation_error", "body"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/png", 400, "validation_error", "body"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "image/png", 400, "validation_error", "body"),
        (png + b"\x00" * (2 * 1024 * 1024), "image/png", 413, "payload_too_large", "body"),
        (image(size=(199, 300)), "image/png", 400, "validation_error", "body"),
        (image(size=(4001, 300)), "image/png", 400, "validation_error", "body"),
        (b"", "image/png", 400, "validation_error", "body"),
    ]
    for data, content_type, status, error, field in cases:
        response_status, body = _upload(send_raw, NOVEL, data, content_type)
        assert (content_type, response_status, body["error"], body["field"]) == (content_type, status, error, field)

    # Oversize bodies are refused before authentication or decoding.
    status, _, body = send_raw(
        "PUT", f"/manuscripts/{NOVEL}/cover", data=b"\x00" * (2 * 1024 * 1024 + 1), content_type="image/png", authenticated=False
    )
    assert (status, _json(body)["error"], _json(body)["field"]) == (413, "payload_too_large", "body")
    status, _, body = send_raw("PATCH", f"/manuscripts/{NOVEL}", data=b" " * (3 * 1024 * 1024 + 1), content_type="application/json")
    assert (status, _json(body)["error"]) == (413, "payload_too_large")

    assert _upload(send_raw, OTHER_NOVEL, png)[0] == 404
    assert _upload(send_raw, "missing-novel", png)[0] == 404
    assert send_raw("PUT", f"/manuscripts/{NOVEL}/cover", data=png, content_type="image/png", roles={"ROLE_USER"})[0] == 403
    status, headers, body = send_raw("PUT", f"/manuscripts/{NOVEL}/cover", data=png, content_type="image/png", authenticated=False)
    assert (status, _json(body)["error"]) == (401, "unauthorized")
    _, manuscript = send("GET", f"/manuscripts/{NOVEL}", roles=EDITOR)
    assert manuscript["coverImageUrl"] is None
    assert composition._LOCAL_COVERS.file_names(NOVEL) == []

    # Exactly at the limit is read and accepted (trailing bytes after the PNG end are ignored).
    at_limit = png + b"\x00" * (2 * 1024 * 1024 - len(png))
    assert _upload(send_raw, NOVEL, at_limit)[0] == 200


def check_drafts_and_taken_down_novels_hide_their_cover(send: Send, send_raw: SendRaw) -> None:
    _, draft = _upload(send_raw, DRAFT, image("image/webp"), "image/webp")
    _, published = _upload(send_raw, NOVEL, image())

    status, headers, body = send_raw("GET", draft["coverImageUrl"], authenticated=False)
    assert (status, _json(body)["error"]) == (404, "not_found")

    # The author previews the draft cover with a bearer token.
    status, headers, body = send_raw("GET", f"/manuscripts/{DRAFT}/cover", roles=EDITOR)
    assert status == 200
    assert headers["content-type"] == "image/webp"
    assert headers["cache-control"] == "private, no-cache"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert headers["cross-origin-resource-policy"] == "cross-origin"
    assert send_raw("GET", f"/manuscripts/{DRAFT}/cover", roles=EDITOR, user_id="user-2")[0] == 404
    assert send_raw("GET", f"/manuscripts/{DRAFT}/cover", authenticated=False)[0] == 401

    assert send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, body={"reason": "Spam"})[0] == 200
    assert send_raw("GET", published["coverImageUrl"], authenticated=False)[0] == 404
    assert send_raw("GET", f"/manuscripts/{NOVEL}/cover", roles=EDITOR)[0] == 200
    assert send("POST", f"/moderation/novels/{NOVEL}/restore", roles=ADMIN)[0] == 200
    assert send_raw("GET", published["coverImageUrl"], authenticated=False)[0] == 200


def check_replace_remove_and_delete_novel(send: Send, send_raw: SendRaw) -> None:
    _, first = _upload(send_raw, NOVEL, image())
    _, second = _upload(send_raw, NOVEL, image("image/jpeg"), "image/jpeg")
    assert first["coverImageUrl"] != second["coverImageUrl"]
    assert send_raw("GET", first["coverImageUrl"], authenticated=False)[0] == 404
    assert send_raw("GET", second["coverImageUrl"], authenticated=False)[0] == 200
    assert len(composition._LOCAL_COVERS.file_names(NOVEL)) == 1

    # Metadata edits keep the upload; the external URL is a separate field.
    _, edited = send("PATCH", f"/manuscripts/{NOVEL}", roles=EDITOR, body={"coverUrl": "https://covers.example/a.png"})
    assert (edited["coverUrl"], edited["coverImageUrl"]) == ("https://covers.example/a.png", second["coverImageUrl"])

    assert send_raw("DELETE", f"/manuscripts/{NOVEL}/cover", roles=EDITOR, user_id="user-2")[0] == 404
    status, _, body = send_raw("DELETE", f"/manuscripts/{NOVEL}/cover", roles=EDITOR)
    assert (status, body) == (204, b"")
    assert send_raw("DELETE", f"/manuscripts/{NOVEL}/cover", roles=EDITOR)[0] == 204
    assert send_raw("GET", second["coverImageUrl"], authenticated=False)[0] == 404
    assert send("GET", f"/manuscripts/{NOVEL}", roles=EDITOR)[1]["coverImageUrl"] is None
    assert send_raw("GET", f"/manuscripts/{NOVEL}/cover", roles=EDITOR)[0] == 404
    assert composition._LOCAL_COVERS.file_names(NOVEL) == []

    _upload(send_raw, DRAFT, image())
    assert composition._LOCAL_COVERS.file_names(DRAFT) != []
    assert send("DELETE", f"/manuscripts/{DRAFT}", roles=EDITOR)[0] == 204
    assert composition._LOCAL_COVERS.file_names(DRAFT) == []


def check_only_health_and_public_covers_are_unauthenticated(send: Send, send_raw: SendRaw) -> None:
    assert {(route.method, route.path) for route in ROUTES if not route.auth_required} == PUBLIC_ROUTES
    for route in ROUTES:
        if not route.auth_required:
            continue
        path = re.sub(r"\{[^{}]+\}", "x", route.path)
        status, headers, body = send_raw(route.method, path, authenticated=False)
        assert (route.method, route.path, status, _json(body)["error"]) == (route.method, route.path, 401, "unauthorized")
    # Malformed public cover names are a plain 404, never an error page.
    for path in (f"/covers/{NOVEL}/x.png", f"/covers/{NOVEL}/{'a' * 64}.svg", f"/covers/{NOVEL}/{'a' * 64}.png"):
        status, _, body = send_raw("GET", path, authenticated=False)
        assert (path, status, _json(body)["error"]) == (path, 404, "not_found")
    assert send_raw("PUT", f"/covers/{NOVEL}/{'a' * 64}.png", authenticated=False)[0] == 405


SCENARIOS = pytest.mark.parametrize(
    "scenario",
    [
        check_upload_sets_cover_image_url_and_serves_it_publicly,
        check_upload_rejections,
        check_drafts_and_taken_down_novels_hide_their_cover,
        check_replace_remove_and_delete_novel,
        check_only_health_and_public_covers_are_unauthenticated,
    ],
    ids=lambda scenario: scenario.__name__.removeprefix("check_"),
)
