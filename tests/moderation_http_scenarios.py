"""Administration HTTP scenarios run against both adapters.

``tests/test_local_app.py`` (FastAPI) and ``tests/test_health_handler.py``
(Lambda) each pass their own ``send`` function, so status codes and JSON
bodies are asserted identically for both. Data comes from the seeded
in-memory composition: ``novel-001`` (owned by ``user-1``), ``novel-002``
and ``novel-003`` are published with one published chapter each;
``novel-004`` (owned by ``user-1``) is an unpublished draft.
"""
from __future__ import annotations

from typing import Any, Callable

import pytest


Send = Callable[..., tuple[int, Any]]

ADMIN = {"ROLE_ADMIN"}
EDITOR = {"ROLE_EDITOR"}
NOVEL = "novel-001"
DRAFT_NOVEL = "novel-004"
FIRST = "novel-001-chapter-1"

MODERATION_FIELDS = {"state", "reason", "at", "by"}
MODERATED_NOVEL_FIELDS = {
    "id", "title", "authorId", "authorName", "isbn", "status", "createdAt", "updatedAt",
    "synopsis", "coverUrl", "coverImageUrl", "genres", "tags", "completionStatus",
    "publishedChapterCount", "latestChapterPublishedAt", "favoriteCount", "moderation",
}
MODERATED_CHAPTER_FIELDS = {"number", "chapterId", "title", "publishedAt", "lastPublishedAt"}
GENRE_FIELDS = {"slug", "name", "retired", "novelCount"}

# Every administration route with a request that would succeed for an administrator.
MODERATION_REQUESTS = (
    ("GET", "/moderation/novels", None),
    ("GET", f"/moderation/novels/{NOVEL}", None),
    ("GET", f"/moderation/novels/{NOVEL}/chapters/{FIRST}", None),
    ("POST", f"/moderation/novels/{NOVEL}/takedown", {"reason": "Spam"}),
    ("POST", f"/moderation/novels/{NOVEL}/restore", None),
    ("GET", "/moderation/genres", None),
    ("POST", "/moderation/genres", {"slug": "space-opera", "name": "Space Opera"}),
    ("PATCH", "/moderation/genres/fantasy", {"name": "High Fantasy"}),
)


def check_moderation_routes_need_admin_role(send: Send) -> None:
    for roles in ({"ROLE_USER"}, {"ROLE_EDITOR"}, {"ROLE_USER", "ROLE_EDITOR"}):
        for method, path, body in MODERATION_REQUESTS:
            status, response = send(method, path, roles=roles, body=body)
            assert (method, path, status, response["error"]) == (method, path, 403, "forbidden")
    # The role is checked before the request is validated.
    assert send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=EDITOR, body={})[0] == 403
    assert send("GET", "/moderation/novels", roles={"ROLE_USER"}, params={"state": "bogus"})[0] == 403

    for method, path, body in MODERATION_REQUESTS:
        status, _ = send(method, path, roles=ADMIN, body=body)
        assert (method, path, status) in {(method, path, 200), (method, path, 201)}

    # ROLE_ADMIN grants administration only: no reader or manuscript access.
    for method, path in (
        ("GET", "/novels"), ("GET", f"/novels/{NOVEL}"), ("GET", f"/novels/{NOVEL}/chapters"),
        ("GET", f"/novels/{NOVEL}/chapters/{FIRST}"), ("GET", "/library"),
        ("GET", "/manuscripts"), ("GET", f"/manuscripts/{NOVEL}/chapters/{FIRST}"),
    ):
        assert send(method, path, roles=ADMIN)[0] == 403


def check_admin_lists_ever_published_novels(send: Send) -> None:
    status, page = send("GET", "/moderation/novels", roles=ADMIN)

    assert status == 200
    assert (page["total"], page["limit"], page["offset"]) == (3, 20, 0)
    assert [item["id"] for item in page["items"]] == ["novel-003", "novel-002", NOVEL]
    item = page["items"][2]
    assert set(item) == MODERATED_NOVEL_FIELDS
    assert set(item["moderation"]) == MODERATION_FIELDS
    assert item["moderation"] == {"state": "published", "reason": None, "at": None, "by": None}
    assert (item["status"], item["publishedChapterCount"], item["favoriteCount"]) == ("published", 1, 0)

    def ids(**params: object) -> list[str]:
        status, body = send("GET", "/moderation/novels", roles=ADMIN, params=params)
        assert status == 200
        return [entry["id"] for entry in body["items"]]

    assert ids(q="glass") == [NOVEL]
    assert ids(q="user-2") == ["novel-002"]
    assert ids(q="novel-003") == ["novel-003"]
    assert ids(q=DRAFT_NOVEL) == []
    assert ids(state="taken_down") == []
    assert ids(state="published", limit=1, offset=1) == ["novel-002"]
    for params, field in (
        ({"state": "hidden"}, "state"), ({"limit": 0}, "limit"), ({"limit": 101}, "limit"),
        ({"offset": -1}, "offset"), ({"q": "x" * 101}, "q"),
    ):
        status, body = send("GET", "/moderation/novels", roles=ADMIN, params=params)
        assert (status, body["error"], body["field"]) == (400, "validation_error", field)


def check_admin_sees_published_chapters_only(send: Send) -> None:
    _, draft = send("POST", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR, body={"title": "Secret draft", "body": "Hidden"})
    send("PUT", f"/manuscripts/{NOVEL}/chapters/{FIRST}", roles=EDITOR, body={"body": "Unpublished edit"})

    status, detail = send("GET", f"/moderation/novels/{NOVEL}", roles=ADMIN)
    assert status == 200
    assert set(detail) == MODERATED_NOVEL_FIELDS | {"chapters"}
    assert [set(chapter) for chapter in detail["chapters"]] == [MODERATED_CHAPTER_FIELDS]
    assert {key: detail["chapters"][0][key] for key in ("number", "chapterId", "title")} == {
        "number": 1, "chapterId": FIRST, "title": "Chapter 1",
    }
    assert "Secret draft" not in str(detail)

    status, chapter = send("GET", f"/moderation/novels/{NOVEL}/chapters/{FIRST}", roles=ADMIN)
    assert (status, chapter["body"], chapter["number"]) == (200, "The opening chapter of The Glass Compass.", 1)

    for path in (
        f"/moderation/novels/{NOVEL}/chapters/{draft['chapterId']}",
        f"/moderation/novels/{NOVEL}/chapters/missing",
        f"/moderation/novels/{DRAFT_NOVEL}",
        f"/moderation/novels/{DRAFT_NOVEL}/chapters/{FIRST}",
        "/moderation/novels/missing",
    ):
        status, body = send("GET", path, roles=ADMIN)
        assert (path, status, body["error"]) == (path, 404, "not_found")
    for path in (f"/moderation/novels/{DRAFT_NOVEL}/takedown", "/moderation/novels/missing/restore"):
        assert send("POST", path, roles=ADMIN, body={"reason": "Spam"})[0] == 404


def check_takedown_hides_novel_from_readers(send: Send) -> None:
    send("PUT", f"/library/{NOVEL}/favorite")
    send("PUT", f"/novels/{NOVEL}/progress", body={"chapterId": FIRST, "position": 0.25})

    status, item = send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, user_id="admin-1", body={"reason": "  Plagiarism  "})
    assert status == 200
    assert set(item) == MODERATED_NOVEL_FIELDS
    assert {key: item["moderation"][key] for key in ("state", "reason", "by")} == {
        "state": "taken_down", "reason": "Plagiarism", "by": "admin-1",
    }
    assert item["moderation"]["at"] is not None
    assert (item["status"], item["favoriteCount"]) == ("published", 1)

    _, catalog = send("GET", "/novels")
    assert NOVEL not in [entry["id"] for entry in catalog["items"]]
    for method, path, body in (
        ("GET", f"/novels/{NOVEL}", None),
        ("GET", f"/novels/{NOVEL}/chapters", None),
        ("GET", f"/novels/{NOVEL}/chapters/{FIRST}", None),
        ("GET", f"/novels/{NOVEL}/progress", None),
        ("PUT", f"/novels/{NOVEL}/progress", {"chapterId": FIRST}),
        ("PUT", f"/library/{NOVEL}/favorite", None),
    ):
        status, response = send(method, path, body=body)
        assert (method, path, status, response["error"]) == (method, path, 404, "not_found")
    _, library = send("GET", "/library")
    assert NOVEL not in [entry["novel"]["id"] for entry in library["items"]]

    # Administrators still see and read it.
    _, taken_down = send("GET", "/moderation/novels", roles=ADMIN, params={"state": "taken_down"})
    assert [entry["id"] for entry in taken_down["items"]] == [NOVEL]
    assert send("GET", f"/moderation/novels/{NOVEL}/chapters/{FIRST}", roles=ADMIN)[0] == 200

    # Taking it down again replaces the reason.
    _, again = send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, user_id="admin-2", body={"reason": "Spam"})
    assert (again["moderation"]["reason"], again["moderation"]["by"]) == ("Spam", "admin-2")

    status, restored = send("POST", f"/moderation/novels/{NOVEL}/restore", roles=ADMIN, user_id="admin-1")
    assert status == 200
    assert {key: restored["moderation"][key] for key in ("state", "reason", "by")} == {
        "state": "published", "reason": None, "by": "admin-1",
    }
    _, repeated = send("POST", f"/moderation/novels/{NOVEL}/restore", roles=ADMIN, user_id="admin-2")
    assert repeated["moderation"] == restored["moderation"]

    # Favorites and progress were kept.
    _, detail = send("GET", f"/novels/{NOVEL}")
    _, library = send("GET", "/library")
    assert (detail["inLibrary"], detail["progress"]["position"]) == (True, 0.25)
    assert [entry["novel"]["id"] for entry in library["items"]] == [NOVEL]


def check_takedown_validation(send: Send) -> None:
    path = f"/moderation/novels/{NOVEL}/takedown"
    for body, field in (
        (None, "body"), ({}, "reason"), ({"reason": "   "}, "reason"), ({"reason": 7}, "reason"),
        ({"reason": "x" * 501}, "reason"), ({"reason": "bad\u202ereason"}, "reason"),
    ):
        status, response = send("POST", path, roles=ADMIN, body=body)
        assert (status, response["error"], response["field"]) == (400, "validation_error", field)
    assert send("POST", path, roles=ADMIN, body={"reason": "x" * 500})[0] == 200
    assert send("POST", path, roles=ADMIN, body={"reason": "Line one\r\nLine two"})[0] == 200


def check_author_sees_takedown_and_cannot_publish(send: Send) -> None:
    _, chapter = send("POST", f"/manuscripts/{NOVEL}/chapters", roles=EDITOR, body={"title": "Next", "body": "More words"})
    _, before = send("GET", f"/manuscripts/{NOVEL}", roles=EDITOR)
    assert before["moderation"] is None

    send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, user_id="admin-1", body={"reason": "Spam"})

    _, manuscript = send("GET", f"/manuscripts/{NOVEL}", roles=EDITOR)
    _, listed = send("GET", "/manuscripts", roles=EDITOR)
    assert set(manuscript["moderation"]) == {"state", "reason", "at"}
    assert (manuscript["moderation"]["state"], manuscript["moderation"]["reason"]) == ("taken_down", "Spam")
    assert next(item for item in listed["items"] if item["id"] == NOVEL)["moderation"] == manuscript["moderation"]

    # Editing goes on and does not undo the takedown.
    status, updated = send("PATCH", f"/manuscripts/{NOVEL}", roles=EDITOR, body={"synopsis": "Edited"})
    assert (status, updated["moderation"]["state"]) == (200, "taken_down")
    assert send("PUT", f"/manuscripts/{NOVEL}/chapters/{FIRST}", roles=EDITOR, body={"body": "Changed"})[0] == 200

    for chapter_id in (chapter["chapterId"], FIRST):
        status, body = send("POST", f"/manuscripts/{NOVEL}/chapters/{chapter_id}/publish", roles=EDITOR)
        assert (status, body["error"]) == (409, "conflict")
        assert "taken down" in body["message"]
    assert send("POST", f"/manuscripts/{NOVEL}/chapters/{FIRST}/unpublish", roles=EDITOR)[0] == 200
    assert send("GET", f"/moderation/novels/{NOVEL}", roles=ADMIN)[1]["moderation"]["state"] == "taken_down"

    send("POST", f"/moderation/novels/{NOVEL}/restore", roles=ADMIN)
    _, restored = send("GET", f"/manuscripts/{NOVEL}", roles=EDITOR)
    assert restored["moderation"] is None
    assert send("POST", f"/manuscripts/{NOVEL}/chapters/{chapter['chapterId']}/publish", roles=EDITOR)[0] == 200


def check_genre_management(send: Send) -> None:
    send("PATCH", f"/manuscripts/{NOVEL}", roles=EDITOR, body={"genres": ["fantasy", "romance"]})

    status, listed = send("GET", "/moderation/genres", roles=ADMIN)
    assert status == 200
    assert all(set(item) == GENRE_FIELDS for item in listed["items"])
    counts = {item["slug"]: (item["novelCount"], item["retired"]) for item in listed["items"]}
    assert (counts["fantasy"], counts["romance"], counts["mystery"]) == ((1, False), (1, False), (0, False))

    status, created = send("POST", "/moderation/genres", roles=ADMIN, body={"slug": "space-opera", "name": "  Space   Opera "})
    assert (status, created) == (201, {"slug": "space-opera", "name": "Space Opera", "retired": False, "novelCount": 0})
    status, duplicate = send("POST", "/moderation/genres", roles=ADMIN, body={"slug": "space-opera", "name": "Other"})
    assert (status, duplicate["error"]) == (409, "conflict")
    for body, field in (
        (None, "body"), ({"name": "No slug"}, "slug"), ({"slug": "Space", "name": "x"}, "slug"),
        ({"slug": "space--opera", "name": "x"}, "slug"), ({"slug": "-space", "name": "x"}, "slug"),
        ({"slug": "a" * 41, "name": "x"}, "slug"), ({"slug": "new-one"}, "name"),
        ({"slug": "new-one", "name": "   "}, "name"), ({"slug": "new-one", "name": "x" * 61}, "name"),
        ({"slug": "new-one", "name": "Bad\u200bname"}, "name"),
    ):
        status, response = send("POST", "/moderation/genres", roles=ADMIN, body=body)
        assert (status, response["error"], response["field"]) == (400, "validation_error", field)
    assert send("POST", "/moderation/genres", roles=ADMIN, body={"slug": "a" * 40, "name": "Long"})[0] == 201

    _, public = send("GET", "/genres")
    assert {"slug": "space-opera", "name": "Space Opera"} in public["items"]
    assert send("PATCH", f"/manuscripts/{NOVEL}", roles=EDITOR, body={"genres": ["fantasy", "space-opera"]})[0] == 200

    status, renamed = send("PATCH", "/moderation/genres/space-opera", roles=ADMIN, body={"name": "Space Saga"})
    assert (status, renamed) == (200, {"slug": "space-opera", "name": "Space Saga", "retired": False, "novelCount": 1})
    status, retired = send("PATCH", "/moderation/genres/space-opera", roles=ADMIN, body={"retired": True})
    assert (status, retired["retired"], retired["name"]) == (200, True, "Space Saga")

    # Retired: hidden from readers' and writers' genre list, not assignable anew, kept by its novels.
    _, public = send("GET", "/genres")
    assert "space-opera" not in [item["slug"] for item in public["items"]]
    _, all_genres = send("GET", "/moderation/genres", roles=ADMIN)
    assert next(item for item in all_genres["items"] if item["slug"] == "space-opera")["retired"] is True
    status, rejected = send("POST", "/manuscripts", roles=EDITOR, body={"title": "New", "genres": ["space-opera"]})
    assert (status, rejected["field"]) == (400, "genres")
    status, rejected = send("PATCH", "/manuscripts/novel-004", roles=EDITOR, body={"genres": ["space-opera"]})
    assert (status, rejected["field"]) == (400, "genres")
    status, kept = send("PATCH", f"/manuscripts/{NOVEL}", roles=EDITOR, body={"genres": ["space-opera"], "title": "Kept"})
    assert (status, kept["genres"]) == (200, ["space-opera"])
    status, filtered = send("GET", "/novels", params={"genre": "space-opera"})
    assert (status, [item["id"] for item in filtered["items"]]) == (200, [NOVEL])

    status, back = send("PATCH", "/moderation/genres/space-opera", roles=ADMIN, body={"retired": False})
    assert (status, back["retired"]) == (200, False)
    assert send("POST", "/manuscripts", roles=EDITOR, body={"title": "New", "genres": ["space-opera"]})[0] == 201

    for path, body, expected in (
        ("/moderation/genres/missing", {"name": "x"}, (404, "not_found", None)),
        ("/moderation/genres/fantasy", {}, (400, "validation_error", "body")),
        ("/moderation/genres/fantasy", None, (400, "validation_error", "body")),
        ("/moderation/genres/fantasy", {"slug": "fantasy-2"}, (400, "validation_error", "slug")),
        ("/moderation/genres/fantasy", {"retired": "yes"}, (400, "validation_error", "retired")),
        ("/moderation/genres/fantasy", {"name": None}, (400, "validation_error", "name")),
    ):
        status, response = send("PATCH", path, roles=ADMIN, body=body)
        assert (path, status, response["error"], response.get("field")) == (path, *expected)


# Sinhala "ශ්‍රී" needs a zero-width joiner after the al-lakuna; "ක්‌ෂ" keeps the
# non-joiner between two letters.
SINHALA = "ශ්\u200dරී ලංකා කතා"
SINHALA_ZWNJ = "ක්\u200cෂ කතා"


def check_joiners_are_kept_in_every_text_field(send: Send) -> None:
    status, taken = send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, body={"reason": SINHALA})
    assert (status, taken["moderation"]["reason"]) == (200, SINHALA)
    chillu = "അവന\u0d4d\u200d പോയി"
    status, taken = send("POST", f"/moderation/novels/{NOVEL}/takedown", roles=ADMIN, body={"reason": chillu})
    assert (status, taken["moderation"]["reason"]) == (200, chillu)

    status, genre = send("POST", "/moderation/genres", roles=ADMIN, body={"slug": "sri-lanka", "name": SINHALA})
    assert (status, genre["name"]) == (201, SINHALA)
    status, renamed = send("PATCH", "/moderation/genres/sri-lanka", roles=ADMIN, body={"name": SINHALA_ZWNJ})
    assert (status, renamed["name"]) == (200, SINHALA_ZWNJ)

    status, novel = send(
        "POST", "/manuscripts", roles=EDITOR, claims={"name": SINHALA},
        body={"title": SINHALA, "tags": [SINHALA_ZWNJ]},
    )
    assert (status, novel["title"], novel["tags"], novel["authorName"]) == (201, SINHALA, [SINHALA_ZWNJ], SINHALA)
    status, chapter = send("POST", f"/manuscripts/{novel['id']}/chapters", roles=EDITOR, body={"title": SINHALA})
    assert (status, chapter["title"]) == (201, SINHALA)
    path = f"/manuscripts/{novel['id']}/chapters/{chapter['chapterId']}"
    status, chapter = send("PATCH", path, roles=EDITOR, body={"title": SINHALA_ZWNJ})
    assert (status, chapter["title"]) == (200, SINHALA_ZWNJ)

    for path, body, field in (
        (f"/moderation/novels/{NOVEL}/takedown", {"reason": "\u200dශ්රී"}, "reason"),
        (f"/moderation/novels/{NOVEL}/takedown", {"reason": "ශ්රී \u200c"}, "reason"),
        (f"/moderation/novels/{NOVEL}/takedown", {"reason": "ශ්\u200d\u202eරී"}, "reason"),
        (f"/moderation/novels/{NOVEL}/takedown", {"reason": "a\t\u200db"}, "reason"),
        (f"/moderation/novels/{NOVEL}/takedown", {"reason": "a\u2028b"}, "reason"),
        ("/moderation/genres", {"slug": "joined", "name": "\u200cශ්රී"}, "name"),
        ("/moderation/genres", {"slug": "joined", "name": "ශ්\u200d\u200bරී"}, "name"),
    ):
        status, response = send("POST", path, roles=ADMIN, body=body)
        assert (status, response["error"], response["field"]) == (400, "validation_error", field)


SCENARIOS = pytest.mark.parametrize(
    "scenario",
    [
        check_moderation_routes_need_admin_role,
        check_admin_lists_ever_published_novels,
        check_admin_sees_published_chapters_only,
        check_takedown_hides_novel_from_readers,
        check_takedown_validation,
        check_author_sees_takedown_and_cannot_publish,
        check_genre_management,
        check_joiners_are_kept_in_every_text_field,
    ],
    ids=lambda scenario: scenario.__name__.removeprefix("check_"),
)
