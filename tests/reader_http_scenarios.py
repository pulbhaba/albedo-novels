"""Reader navigation and progress HTTP scenarios run against both adapters.

``tests/test_local_app.py`` (FastAPI) and ``tests/test_health_handler.py``
(Lambda) each pass their own ``send`` function, so status codes and JSON
bodies are asserted identically for both. Data comes from the seeded
in-memory composition: ``novel-001`` (owned by ``user-1``) has one published
chapter, ``novel-004`` is an unpublished draft.
"""
from __future__ import annotations

from typing import Any, Callable

import pytest


Send = Callable[..., tuple[int, Any]]

EDITOR = {"ROLE_EDITOR"}
NOVEL = "novel-001"
FIRST = "novel-001-chapter-1"
READER_LIST_FIELDS = {
    "novelId", "chapterId", "title", "displayOrder", "status", "number", "publishedAt", "lastPublishedAt", "wordCount",
}
PROGRESS_FIELDS = {"novelId", "chapterId", "chapterNumber", "position", "updatedAt"}
LIBRARY_ITEM_FIELDS = {"novel", "favoritedAt", "progress", "latestChapter", "unreadChapterCount"}
INVALID_PROGRESS_BODIES = (
    (None, "body"),
    ({}, "chapterId"),
    ({"chapterId": ""}, "chapterId"),
    ({"chapterId": 7}, "chapterId"),
    ({"chapterId": FIRST, "position": 1.01}, "position"),
    ({"chapterId": FIRST, "position": -1}, "position"),
    ({"chapterId": FIRST, "position": "half"}, "position"),
    ({"chapterId": FIRST, "position": True}, "position"),
)


def _add_chapters(send: Send) -> tuple[str, str]:
    """Append a draft and then a published chapter to ``novel-001``."""
    _, draft = send("POST", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR, body={"title": "Draft", "body": "Draft words"})
    _, second = send("POST", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR, body={"title": "Second", "body": "Two three four"})
    status, _ = send("POST", f"/manuscripts/{NOVEL}/chapters/{second['chapterId']}/publish", roles=EDITOR)
    assert status == 200
    return draft["chapterId"], second["chapterId"]


def check_chapter_list_and_content_navigation(send: Send) -> None:
    draft, second = _add_chapters(send)

    status, listed = send("GET", f"/novels/{NOVEL}/chapters")
    _, first_view = send("GET", f"/novels/{NOVEL}/chapters/{FIRST}")
    _, second_view = send("GET", f"/novels/{NOVEL}/chapters/{second}")

    assert status == 200
    assert all(set(item) == READER_LIST_FIELDS for item in listed["items"])
    assert [(item["chapterId"], item["number"], item["displayOrder"]) for item in listed["items"]] == [
        (FIRST, 1, 1), (second, 2, 3),
    ]
    assert (listed["items"][1]["wordCount"], listed["items"][1]["status"]) == (3, "published")
    assert listed["items"][1]["publishedAt"] == listed["items"][1]["lastPublishedAt"] is not None
    assert {key: first_view[key] for key in ("number", "previousChapterId", "nextChapterId", "totalPublishedChapters")} == {
        "number": 1, "previousChapterId": None, "nextChapterId": second, "totalPublishedChapters": 2,
    }
    assert (second_view["number"], second_view["previousChapterId"], second_view["nextChapterId"]) == (2, FIRST, None)
    assert second_view["novelTitle"] == "The Glass Compass"

    send("PUT", f"/manuscripts/{NOVEL}/chapters/order", roles=EDITOR, body={"chapterIds": [second, draft, FIRST]})
    _, reordered = send("GET", f"/novels/{NOVEL}/chapters")
    _, moved = send("GET", f"/novels/{NOVEL}/chapters/{FIRST}")

    assert [(item["chapterId"], item["number"]) for item in reordered["items"]] == [(second, 1), (FIRST, 2)]
    assert (moved["number"], moved["previousChapterId"], moved["nextChapterId"]) == (2, second, None)


def check_reader_word_counts_ignore_unpublished_edits(send: Send) -> None:
    path = f"/manuscripts/{NOVEL}/chapters/{FIRST}"

    def reader_counts() -> tuple[int, int]:
        _, listed = send("GET", f"/novels/{NOVEL}/chapters")
        _, content = send("GET", f"/novels/{NOVEL}/chapters/{FIRST}")
        return listed["items"][0]["wordCount"], content["wordCount"]

    _, edited = send("PUT", path, roles=EDITOR, body={"body": "One two three four five six seven eight nine ten eleven"})

    assert (edited["wordCount"], edited["hasUnpublishedChanges"]) == (11, True)
    assert reader_counts() == (7, 7)
    _, manuscript = send("GET", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR)
    assert manuscript["items"][0]["wordCount"] == 11

    send("POST", path + "/publish", roles=EDITOR)
    assert reader_counts() == (11, 11)


def check_progress_round_trip(send: Send) -> None:
    _, second = _add_chapters(send)

    none_status, none_body = send("GET", f"/novels/{NOVEL}/progress")
    status, saved = send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": second, "position": 0.4})
    get_status, loaded = send("GET", f"/novels/{NOVEL}/progress")
    _, without_position = send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": FIRST})
    _, whole = send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": FIRST, "position": 1})
    other_status, _ = send("GET", f"/novels/{NOVEL}/progress", user_id="reader-2")

    assert (none_status, none_body) == (204, None)
    assert status == get_status == 200
    assert set(saved) == PROGRESS_FIELDS
    assert {key: saved[key] for key in ("novelId", "chapterId", "chapterNumber", "position")} == {
        "novelId": NOVEL, "chapterId": second, "chapterNumber": 2, "position": 0.4,
    }
    assert loaded == saved
    assert (without_position["chapterId"], without_position["chapterNumber"], without_position["position"]) == (FIRST, 1, None)
    assert whole["position"] == 1.0
    assert other_status == 204


def check_progress_rejections(send: Send) -> None:
    draft, _ = _add_chapters(send)

    for body, field in INVALID_PROGRESS_BODIES:
        status, response = send("PUT", f"/novels/{NOVEL}/progress", body=body)
        assert (status, response["error"], response["field"]) == (400, "validation_error", field), body
    for path, chapter_id in (
        (f"/novels/{NOVEL}/progress", draft),
        (f"/novels/{NOVEL}/progress", "missing"),
        ("/novels/novel-002/progress", FIRST),
        ("/novels/novel-004/progress", FIRST),
        ("/novels/missing/progress", FIRST),
    ):
        status, response = send("PUT", path, body={"chapterId": chapter_id})
        assert (status, response["error"]) == (404, "not_found"), (path, chapter_id)
    for status, response in (
        send("GET", "/novels/novel-004/progress"),
        send("GET", "/novels/missing/progress"),
    ):
        assert (status, response["error"]) == (404, "not_found")
    for roles in ({"ROLE_EDITOR"}, {"ROLE_ADMIN"}):
        for method, body in (("PUT", {"chapterId": FIRST}), ("GET", None)):
            status, response = send(method, f"/novels/{NOVEL}/progress", roles=roles, body=body)
            assert (status, response["error"]) == (403, "forbidden")
    assert send("GET", f"/novels/{NOVEL}/progress") == (204, None)


def check_library_and_novel_detail(send: Send) -> None:
    _, second = _add_chapters(send)

    _, before = send("GET", f"/novels/{NOVEL}")
    send("PUT", f"/library/{NOVEL}/favorite")
    send("PUT", "/library/novel-002/favorite")
    _, library = send("GET", "/library")

    assert (before["inLibrary"], before["progress"]) == (False, None)
    items = {item["novel"]["id"]: item for item in library["items"]}
    assert all(set(item) == LIBRARY_ITEM_FIELDS for item in items.values())
    assert (items[NOVEL]["progress"], items[NOVEL]["unreadChapterCount"]) == (None, 2)
    latest = items[NOVEL]["latestChapter"]
    assert {key: latest[key] for key in ("chapterId", "number", "title")} == {"chapterId": second, "number": 2, "title": "Second"}
    assert latest["publishedAt"] is not None
    assert items["novel-002"]["latestChapter"]["chapterId"] == "novel-002-chapter-1"

    _, saved = send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": FIRST, "position": 0.5})
    _, detail = send("GET", f"/novels/{NOVEL}")
    _, library = send("GET", "/library")
    item = next(entry for entry in library["items"] if entry["novel"]["id"] == NOVEL)

    assert (detail["inLibrary"], detail["progress"]) == (True, saved)
    assert (item["progress"], item["unreadChapterCount"]) == (saved, 1)
    _, stranger = send("GET", f"/novels/{NOVEL}", user_id="reader-2")
    assert (stranger["inLibrary"], stranger["progress"]) == (False, None)


def check_unpublish_and_delete_hide_or_remove_progress(send: Send) -> None:
    _, second = _add_chapters(send)
    send("PUT", f"/library/{NOVEL}/favorite")
    send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": second, "position": 0.9})

    send("POST", f"/manuscripts/{NOVEL}/chapters/{second}/unpublish", roles=EDITOR)
    hidden_status, _ = send("GET", f"/novels/{NOVEL}/progress")
    _, library = send("GET", "/library")
    item = library["items"][0]
    assert hidden_status == 204
    assert (item["progress"], item["unreadChapterCount"], item["latestChapter"]["chapterId"]) == (None, 1, FIRST)

    send("POST", f"/manuscripts/{NOVEL}/chapters/{second}/publish", roles=EDITOR)
    restored_status, restored = send("GET", f"/novels/{NOVEL}/progress")
    assert (restored_status, restored["chapterId"], restored["position"]) == (200, second, 0.9)

    deleted, _ = send("DELETE", f"/manuscripts/{NOVEL}/chapters/{second}", roles=EDITOR)
    gone_status, _ = send("GET", f"/novels/{NOVEL}/progress")
    send("POST", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR, body={"title": "Again", "body": "Words"})
    assert (deleted, gone_status) == (204, 204)

    send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": FIRST})
    send("DELETE", f"/manuscripts/{NOVEL}", roles=EDITOR)
    status, response = send("GET", f"/novels/{NOVEL}/progress")
    assert (status, response["error"]) == (404, "not_found")


SCENARIOS = pytest.mark.parametrize(
    "scenario",
    [
        check_chapter_list_and_content_navigation,
        check_reader_word_counts_ignore_unpublished_edits,
        check_progress_round_trip,
        check_progress_rejections,
        check_library_and_novel_detail,
        check_unpublish_and_delete_hide_or_remove_progress,
    ],
    ids=lambda scenario: scenario.__name__.removeprefix("check_"),
)
