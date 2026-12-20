"""Focused tests for the framework-free novel use cases."""
from __future__ import annotations

import dataclasses

import pytest

from albedo_novels_core.application import (
    CreateNovelCommand,
    ForbiddenError,
    ListNovelsQuery,
    NotFoundError,
    NovelUseCases,
    UpdateNovelCommand,
)
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    LibraryEntry,
    Novel,
    NovelId,
    NovelStatus,
    UserContext,
    UserId,
)


class InMemoryNovelRepository:
    def __init__(self, novels: list[Novel] | None = None) -> None:
        self.novels = {novel.id: novel for novel in novels or []}

    def save(self, novel: Novel) -> Novel:
        self.novels[novel.id] = novel
        return novel

    def get(self, novel_id: NovelId, for_update: bool = False) -> Novel | None:
        return self.novels.get(novel_id)

    def list_published(self) -> list[Novel]:
        return [novel for novel in self.novels.values() if novel.status == NovelStatus.PUBLISHED]

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return [novel for novel in self.novels.values() if novel.author_id == author_id]

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        return list(self.novels.values())[offset : offset + limit]

    def count_all(self) -> int:
        return len(self.novels)

    def rename_author(self, author_id: UserId, author_name: str) -> int:
        stale = [n for n in self.novels.values() if n.author_id == author_id and n.author_name != author_name]
        for novel in stale:
            self.novels[novel.id] = dataclasses.replace(novel, author_name=author_name)
        return len(stale)


class InMemoryLibraryRepository:
    def __init__(self) -> None:
        self.entries: dict[tuple[UserId, NovelId], LibraryEntry] = {}

    def save(self, entry: LibraryEntry) -> LibraryEntry:
        self.entries[(entry.user_id, entry.novel_id)] = entry
        return entry

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        self.entries.pop((user_id, novel_id), None)

    def list_by_user(self, user_id: UserId) -> list[LibraryEntry]:
        return [entry for entry in self.entries.values() if entry.user_id == user_id]

    def count_by_novel(self, novel_id: NovelId) -> int:
        return sum(1 for entry in self.entries.values() if entry.novel_id == novel_id)


class PublishedChapterRepository:
    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        if novel_id != NovelId("novel-published"):
            return []
        return [
            Chapter(
                novel_id,
                ChapterId("chapter-1"),
                "Opening",
                1,
                ChapterStatus.PUBLISHED,
            )
        ]


class FixedIds:
    def new_id(self) -> str:
        return "novel-created"


class FixedClock:
    def utcnow_iso(self) -> str:
        return "2026-08-21T00:00:00+00:00"


def _use_cases(
    novels: InMemoryNovelRepository | None = None,
    library: InMemoryLibraryRepository | None = None,
) -> tuple[NovelUseCases, InMemoryNovelRepository, InMemoryLibraryRepository]:
    novels = novels or InMemoryNovelRepository()
    library = library or InMemoryLibraryRepository()
    use_cases = NovelUseCases(
        novels,
        library,
        FixedIds(),
        FixedClock(),
        chapters=PublishedChapterRepository(),
    )
    return use_cases, novels, library


def _draft() -> Novel:
    return Novel(
        id=NovelId("novel-draft"),
        title="A Draft Novel",
        author_id=UserId("author-1"),
        status=NovelStatus.DRAFT,
        created_at="2026-08-20T00:00:00+00:00",
        updated_at="2026-08-20T00:00:00+00:00",
    )


def _published() -> Novel:
    return Novel(
        id=NovelId("novel-published"),
        title="A Published Novel",
        author_id=UserId("author-1"),
        status=NovelStatus.PUBLISHED,
        created_at="2026-08-19T00:00:00+00:00",
        updated_at="2026-08-19T00:00:00+00:00",
    )


def test_create_novel_saves_a_draft_with_creator_metadata() -> None:
    use_cases, novels, _ = _use_cases()
    author = UserContext(user_id=UserId("author-1"), roles=frozenset({"ROLE_EDITOR"}))

    created = use_cases.create_novel(
        author,
        CreateNovelCommand("A New Novel", author.user_id, isbn="978-000000099"),
    ).novel

    assert created == novels.get(NovelId("novel-created"))
    assert created.status is NovelStatus.DRAFT
    assert created.author_id == author.user_id
    assert created.last_modified_user_id == author.user_id
    assert created.created_at == "2026-08-21T00:00:00+00:00"


def test_manuscript_listing_is_scoped_to_the_current_editor_and_includes_drafts() -> None:
    repository = InMemoryNovelRepository([_draft(), _published()])
    use_cases, _, _ = _use_cases(repository)
    editor = UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"}))

    page = use_cases.list_manuscripts(editor, ListNovelsQuery())

    assert page.items == []

    author_editor = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
    page = use_cases.list_manuscripts(author_editor, ListNovelsQuery(limit=1))
    assert page.total == 2
    assert len(page.items) == 1
    assert use_cases.get_manuscript(author_editor, _draft().id).novel == _draft()

    with pytest.raises(ForbiddenError):
        use_cases.get_manuscript(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), _draft().id)
    with pytest.raises(NotFoundError):
        use_cases.get_manuscript(editor, _draft().id)


def test_update_draft_changes_owned_metadata_and_audit_fields() -> None:
    repository = InMemoryNovelRepository([_draft()])
    use_cases, novels, _ = _use_cases(repository)
    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))

    updated = use_cases.update_manuscript(
        owner,
        NovelId("novel-draft"),
        UpdateNovelCommand(title="A Better Draft", isbn="978-000000111", update_isbn=True),
    ).novel

    assert updated.title == "A Better Draft"
    assert updated.isbn == "978000000111"
    assert updated.status is NovelStatus.DRAFT
    assert updated.updated_at == "2026-08-21T00:00:00+00:00"
    assert updated.last_modified_user_id == owner.user_id
    assert novels.get(updated.id) == updated


def test_update_manuscript_requires_the_owning_editor() -> None:
    use_cases, _, _ = _use_cases(InMemoryNovelRepository([_draft(), _published()]))

    with pytest.raises(ForbiddenError):
        use_cases.update_manuscript(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-draft"), UpdateNovelCommand(title="Nope"))
    # Another editor's draft is indistinguishable from a missing one.
    with pytest.raises(NotFoundError):
        use_cases.update_manuscript(
            UserContext(UserId("editor-2"), frozenset({"ROLE_EDITOR"})),
            NovelId("novel-draft"),
            UpdateNovelCommand(title="Nope"),
        )


def test_update_manuscript_is_allowed_after_publication_and_keeps_the_status() -> None:
    use_cases, novels, _ = _use_cases(InMemoryNovelRepository([_published()]))
    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))

    updated = use_cases.update_manuscript(owner, NovelId("novel-published"), UpdateNovelCommand(title="Renamed")).novel

    assert updated.title == "Renamed"
    assert updated.status is NovelStatus.PUBLISHED
    assert novels.get(updated.id) == updated


def test_get_novel_allows_only_published_novels_with_published_chapters() -> None:
    repository = InMemoryNovelRepository([_draft(), _published()])
    use_cases, _, _ = _use_cases(repository)

    assert use_cases.get_novel(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-published")).novel == _published()
    with pytest.raises(NotFoundError):
        use_cases.get_novel(
            UserContext(UserId("author-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"})),
            NovelId("novel-draft"),
        )


def test_get_novel_rejects_unreadable_drafts_and_missing_novels() -> None:
    use_cases, _, _ = _use_cases(InMemoryNovelRepository([_draft()]))
    reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))

    with pytest.raises(NotFoundError):
        use_cases.get_novel(reader, NovelId("novel-draft"))
    with pytest.raises(NotFoundError):
        use_cases.get_novel(reader, NovelId("novel-missing"))


def test_add_favorite_persists_entry_for_a_readable_novel() -> None:
    repository = InMemoryNovelRepository([_published()])
    use_cases, _, library = _use_cases(repository)
    reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))

    entry = use_cases.add_favorite(reader, NovelId("novel-published"))

    assert entry == LibraryEntry(reader.user_id, NovelId("novel-published"), "2026-08-21T00:00:00+00:00")
    assert library.list_by_user(reader.user_id) == [entry]

    assert use_cases.add_favorite(reader, NovelId("novel-published")) == entry
    assert library.list_by_user(reader.user_id) == [entry]


def test_add_favorite_rejects_a_draft_the_reader_cannot_read() -> None:
    use_cases, _, library = _use_cases(InMemoryNovelRepository([_draft()]))

    with pytest.raises(NotFoundError):
        use_cases.add_favorite(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-draft"))

    assert library.list_by_user(UserId("reader-1")) == []


def test_remove_favorite_is_idempotent_and_private_to_the_current_user() -> None:
    use_cases, _, library = _use_cases()
    reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
    other_reader = UserContext(UserId("reader-2"), frozenset({"ROLE_USER"}))
    library.save(LibraryEntry(reader.user_id, NovelId("novel-published"), "2026-08-21T00:00:00+00:00"))
    library.save(LibraryEntry(other_reader.user_id, NovelId("novel-published"), "2026-08-21T00:00:00+00:00"))

    use_cases.remove_favorite(reader, NovelId("novel-published"))
    use_cases.remove_favorite(reader, NovelId("novel-published"))

    assert library.list_by_user(reader.user_id) == []
    assert len(library.list_by_user(other_reader.user_id)) == 1


def test_list_library_is_private_and_omits_missing_or_unreadable_novels() -> None:
    private_draft = _draft()
    repository = InMemoryNovelRepository([_published(), private_draft])
    library = InMemoryLibraryRepository()
    reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
    use_cases, _, _ = _use_cases(repository, library)
    library.save(LibraryEntry(reader.user_id, NovelId("novel-published"), "2026-08-20T00:00:00+00:00"))
    library.save(LibraryEntry(reader.user_id, private_draft.id, "2026-08-21T00:00:00+00:00"))
    library.save(LibraryEntry(reader.user_id, NovelId("novel-missing"), "2026-08-22T00:00:00+00:00"))
    library.save(LibraryEntry(UserId("other-reader"), NovelId("novel-published"), "2026-08-23T00:00:00+00:00"))

    items = use_cases.list_library(reader)

    assert [(item.novel.id, item.favorited_at) for item in items] == [
        (NovelId("novel-published"), "2026-08-20T00:00:00+00:00")
    ]


ADMIN_ONLY = UserContext(UserId("author-1"), frozenset({"ROLE_ADMIN"}))
EDITOR_ONLY = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
USER_ONLY = UserContext(UserId("author-1"), frozenset({"ROLE_USER"}))


def _reader_calls(use_cases: NovelUseCases, user: UserContext) -> list:
    return [
        lambda: use_cases.list_novels(user, ListNovelsQuery()),
        lambda: use_cases.get_novel(user, NovelId("novel-published")),
        lambda: use_cases.add_favorite(user, NovelId("novel-published")),
        lambda: use_cases.remove_favorite(user, NovelId("novel-published")),
        lambda: use_cases.list_library(user),
    ]


def _manuscript_calls(use_cases: NovelUseCases, user: UserContext) -> list:
    return [
        lambda: use_cases.list_manuscripts(user, ListNovelsQuery()),
        lambda: use_cases.create_novel(user, CreateNovelCommand("Title", user.user_id)),
        lambda: use_cases.get_manuscript(user, NovelId("novel-draft")),
        lambda: use_cases.update_manuscript(user, NovelId("novel-draft"), UpdateNovelCommand(title="New")),
    ]


@pytest.mark.parametrize("user", [ADMIN_ONLY, EDITOR_ONLY], ids=["admin-only", "editor-only"])
def test_reader_use_cases_require_the_user_role(user: UserContext) -> None:
    use_cases, _, _ = _use_cases(InMemoryNovelRepository([_draft(), _published()]))

    for call in _reader_calls(use_cases, user):
        with pytest.raises(ForbiddenError):
            call()


@pytest.mark.parametrize("user", [ADMIN_ONLY, USER_ONLY], ids=["admin-only", "user-only"])
def test_manuscript_use_cases_require_the_editor_role_even_for_the_author(user: UserContext) -> None:
    use_cases, _, _ = _use_cases(InMemoryNovelRepository([_draft(), _published()]))

    for call in _manuscript_calls(use_cases, user):
        with pytest.raises(ForbiddenError):
            call()


def test_each_role_grants_only_its_own_side() -> None:
    use_cases, _, _ = _use_cases(InMemoryNovelRepository([_draft(), _published()]))

    for call in _reader_calls(use_cases, USER_ONLY):
        call()
    for call in _manuscript_calls(use_cases, EDITOR_ONLY):
        call()


def test_create_and_update_store_the_normalized_isbn() -> None:
    use_cases, novels, _ = _use_cases(InMemoryNovelRepository([_draft()]))

    created = use_cases.create_novel(EDITOR_ONLY, CreateNovelCommand("Title", EDITOR_ONLY.user_id, isbn=" 0-306-40615-x"))
    updated = use_cases.update_manuscript(EDITOR_ONLY, NovelId("novel-draft"), UpdateNovelCommand(isbn="978-0-306-40615-7", update_isbn=True))

    assert created.novel.isbn == "030640615X"
    assert updated.novel.isbn == "9780306406157"


def test_an_editor_write_renames_every_novel_of_the_author_only() -> None:
    other = dataclasses.replace(_draft(), id=NovelId("novel-other"), author_id=UserId("author-2"), author_name="Kept")
    use_cases, novels, _ = _use_cases(InMemoryNovelRepository([_draft(), _published(), other]))
    claims = {"name": "  New   Pen "}

    use_cases.get_manuscript(UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), claims), _draft().id)
    with pytest.raises(ForbiddenError):
        use_cases.create_novel(
            UserContext(UserId("author-1"), frozenset({"ROLE_USER", "ROLE_ADMIN"}), claims),
            CreateNovelCommand(title="T", author_id=UserId("author-1")),
        )
    assert {novel.author_name for novel in novels.novels.values()} == {None, "Kept"}

    use_cases.update_manuscript(
        UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}), claims), _draft().id, UpdateNovelCommand(title="T"),
    )

    assert {novel.id: novel.author_name for novel in novels.novels.values()} == {
        _draft().id: "New Pen", _published().id: "New Pen", other.id: "Kept",
    }
    assert novels.novels[_published().id].updated_at == _published().updated_at
