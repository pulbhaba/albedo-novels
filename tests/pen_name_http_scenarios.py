"""Pen-name refresh HTTP scenarios run against both adapters.

``tests/test_local_app.py`` (FastAPI) and ``tests/test_health_handler.py``
(Lambda) each pass their own ``send`` function. Data comes from the seeded
in-memory composition: ``user-1`` owns ``novel-001`` (published, one
chapter) and ``novel-004`` (draft); ``user-2`` owns ``novel-002``.
"""
from __future__ import annotations

from typing import Any, Callable

import pytest


Send = Callable[..., tuple[int, Any]]

EDITOR = {"ROLE_EDITOR"}
NEW_NAME = {"name": "Wren Lamplight"}
FIRST = "novel-001-chapter-1"


def _author_names(send: Send) -> dict[str, str]:
    """Author names as the catalog and the writers' own manuscript lists show them."""
    _, own = send("GET", "/manuscripts", roles=EDITOR)
    _, other = send("GET", "/manuscripts", roles=EDITOR, user_id="user-2")
    _, catalog = send("GET", "/novels")
    names = {item["id"]: item["authorName"] for item in own["items"] + other["items"]}
    names.update({f"catalog:{item['id']}": item["authorName"] for item in catalog["items"]})
    return names


def check_chapter_save_renames_every_novel_of_the_author(send: Send) -> None:
    before = _author_names(send)
    status, _ = send(
        "PUT", f"/manuscripts/novel-001/chapters/{FIRST}", roles=EDITOR, body={"body": "New words"}, claims=NEW_NAME,
    )
    after = _author_names(send)

    assert status == 200
    assert before["novel-004"] == "user-1"
    assert (after["novel-001"], after["novel-004"], after["catalog:novel-001"]) == ("Wren Lamplight",) * 3
    assert after["novel-002"] == after["catalog:novel-002"] == before["novel-002"]


OTHER_EDITOR_WRITES = (
    ("POST", "/manuscripts/novel-004/chapters", {"title": "One"}),
    ("PATCH", f"/manuscripts/novel-001/chapters/{FIRST}", {"title": "Renamed"}),
    ("PUT", "/manuscripts/novel-001/chapters/order", {"chapterIds": [FIRST]}),
    ("POST", f"/manuscripts/novel-001/chapters/{FIRST}/unpublish", None),
    ("POST", f"/manuscripts/novel-001/chapters/{FIRST}/publish", None),
    ("DELETE", "/manuscripts/novel-001/cover", None),
    ("PATCH", "/manuscripts/novel-004", {"title": "Iron Orchids"}),
    ("POST", "/manuscripts", {"title": "Third"}),
)


def check_every_editor_write_renames_the_author(send: Send) -> None:
    for number, (method, path, body) in enumerate(OTHER_EDITOR_WRITES):
        name = f"Pen {number}"
        status, _ = send(method, path, roles=EDITOR, body=body, claims={"name": name})

        assert status in (200, 201, 204), path
        names = _author_names(send)
        assert (names["novel-001"], names["novel-004"]) == (name, name), path
        assert names["novel-002"] == "user-2"


def check_reader_admin_and_nameless_requests_rename_nothing(send: Send) -> None:
    before = _author_names(send)
    send("PUT", "/novels/novel-001/progress", body={"chapterId": FIRST}, claims=NEW_NAME)
    send("PUT", "/library/novel-001/favorite", claims=NEW_NAME)
    send("GET", "/manuscripts/novel-004", roles=EDITOR, claims=NEW_NAME)
    send("POST", "/moderation/novels/novel-002/takedown", roles={"ROLE_ADMIN"}, body={"reason": "Spam"}, claims=NEW_NAME)
    send("POST", "/moderation/novels/novel-002/restore", roles={"ROLE_ADMIN"}, claims=NEW_NAME)
    send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR, body={"title": "One"})
    send("POST", "/manuscripts/novel-004/chapters", roles=EDITOR, body={"title": "Two"}, claims={"name": "\u202eevil"})

    assert _author_names(send) == before


def check_write_with_nothing_to_rename_succeeds(send: Send) -> None:
    send("PUT", f"/manuscripts/novel-001/chapters/{FIRST}", roles=EDITOR, body={"body": "Words"}, claims=NEW_NAME)
    status, saved = send(
        "PUT", f"/manuscripts/novel-001/chapters/{FIRST}", roles=EDITOR, body={"body": "More words"}, claims=NEW_NAME,
    )

    assert (status, saved["body"]) == (200, "More words")
    assert _author_names(send)["novel-004"] == "Wren Lamplight"


SCENARIOS = pytest.mark.parametrize(
    "scenario",
    [
        check_chapter_save_renames_every_novel_of_the_author,
        check_every_editor_write_renames_the_author,
        check_reader_admin_and_nameless_requests_rename_nothing,
        check_write_with_nothing_to_rename_succeeds,
    ],
    ids=lambda scenario: scenario.__name__.removeprefix("check_"),
)
