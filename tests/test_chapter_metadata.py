from __future__ import annotations

import pytest

from albedo_novels_core.application import (
    ChapterMetadataUseCases,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterId,
    ChapterStatus,
    Novel,
    NovelId,
    NovelStatus,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryContentStorage,
    InMemoryNovelRepository,
)


class FixedIds:
    def __init__(self) -> None:
        self._next = 1

    def new_id(self) -> str:
        chapter_id = f"chapter-{self._next}"
        self._next += 1
        return chapter_id


class FixedClock:
    def utcnow_iso(self) -> str:
        return "2026-08-21T00:00:00+00:00"


def _novel(status: NovelStatus = NovelStatus.DRAFT) -> Novel:
    return Novel(
        id=NovelId("novel-1"),
        title="Test novel",
        author_id=UserId("author-1"),
        status=status,
        created_at="2026-08-20T00:00:00+00:00",
        updated_at="2026-08-20T00:00:00+00:00",
    )


def _use_cases(status: NovelStatus = NovelStatus.DRAFT) -> tuple[ChapterMetadataUseCases, InMemoryChapterRepository]:
    chapters = InMemoryChapterRepository()
    use_cases = ChapterMetadataUseCases(
        InMemoryNovelRepository([_novel(status)]), chapters, FixedIds(), InMemoryContentStorage(), FixedClock()
    )
    return use_cases, chapters


def test_owner_creates_stable_chapter_ids_with_sequential_display_order() -> None:
    use_cases, _ = _use_cases()
    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))

    first = use_cases.create_chapter(owner, NovelId("novel-1"), "Opening")
    second = use_cases.create_chapter(owner, NovelId("novel-1"), "The Journey")

    assert first == Chapter(
        NovelId("novel-1"),
        ChapterId("chapter-1"),
        "Opening",
        1,
        created_at="2026-08-21T00:00:00+00:00",
        updated_at="2026-08-21T00:00:00+00:00",
        latest_version=0,
    )
    assert second.chapter_id == ChapterId("chapter-2")
    assert second.display_order == 2
    assert not hasattr(first, "body")
    assert use_cases.list_manuscript_chapters(owner, NovelId("novel-1")) == [first, second]


def test_chapter_listing_orders_metadata_by_display_order_then_id() -> None:
    use_cases, chapters = _use_cases(NovelStatus.PUBLISHED)
    chapters.save(Chapter(NovelId("novel-1"), ChapterId("chapter-z"), "Later", 2, ChapterStatus.PUBLISHED))
    chapters.save(Chapter(NovelId("novel-1"), ChapterId("chapter-b"), "Earlier B", 1, ChapterStatus.PUBLISHED))
    chapters.save(Chapter(NovelId("novel-1"), ChapterId("chapter-a"), "Earlier A", 1, ChapterStatus.PUBLISHED))

    listed = use_cases.list_chapters(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"))

    assert [chapter.chapter_id for chapter in listed] == [
        ChapterId("chapter-a"),
        ChapterId("chapter-b"),
        ChapterId("chapter-z"),
    ]


def test_reader_chapter_listing_excludes_draft_chapters() -> None:
    use_cases, chapters = _use_cases(NovelStatus.PUBLISHED)
    chapters.save(Chapter(NovelId("novel-1"), ChapterId("published"), "Published", 1, ChapterStatus.PUBLISHED))
    chapters.save(Chapter(NovelId("novel-1"), ChapterId("draft"), "Draft", 2))

    listed = use_cases.list_chapters(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"))

    assert [chapter.chapter_id for chapter in listed] == [ChapterId("published")]


def test_chapter_creation_requires_the_editor_role_and_novel_ownership() -> None:
    use_cases, _ = _use_cases()

    with pytest.raises(ForbiddenError):
        use_cases.create_chapter(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), "Forbidden")
    with pytest.raises(ForbiddenError):
        use_cases.create_chapter(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), "Reader owner")
    with pytest.raises(ForbiddenError):
        use_cases.create_chapter(UserContext(UserId("author-1"), frozenset({"ROLE_ADMIN"})), NovelId("novel-1"), "Admin owner")

    other_editor = UserContext(UserId("editor-2"), frozenset({"ROLE_EDITOR"}))
    with pytest.raises(NotFoundError):
        use_cases.create_chapter(other_editor, NovelId("novel-1"), "Not mine")
    with pytest.raises(NotFoundError):
        use_cases.list_manuscript_chapters(other_editor, NovelId("novel-1"))

    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
    assert use_cases.create_chapter(owner, NovelId("novel-1"), "Opening").display_order == 1


def test_listing_enforces_novel_read_access_and_missing_novels_return_not_found() -> None:
    use_cases, _ = _use_cases()

    with pytest.raises(NotFoundError):
        use_cases.list_chapters(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"))
    with pytest.raises(NotFoundError):
        use_cases.list_chapters(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NovelId("missing"))
    with pytest.raises(NotFoundError):
        use_cases.create_chapter(UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"})), NovelId("missing"), "Title")
    with pytest.raises(ForbiddenError):
        use_cases.list_chapters(UserContext(UserId("editor-1"), frozenset({"ROLE_EDITOR"})), NovelId("novel-1"))


def test_editor_publishes_a_chapter_with_content_and_publishes_its_novel() -> None:
    novels = InMemoryNovelRepository([_novel()])
    chapters = InMemoryChapterRepository([
        Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Opening", 1)
    ])
    content = InMemoryContentStorage()
    content.save(ChapterContent(
        NovelId("novel-1"),
        ChapterId("chapter-1"),
        1,
        "Opening text",
        "2026-08-20T00:00:00+00:00",
        UserId("author-1"),
    ))
    use_cases = ChapterMetadataUseCases(
        novels,
        chapters,
        FixedIds(),
        content=content,
        clock=FixedClock(),
    )
    editor = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))

    published = use_cases.publish_chapter(editor, NovelId("novel-1"), ChapterId("chapter-1"))

    assert published.status is ChapterStatus.PUBLISHED
    assert chapters.list_by_novel(NovelId("novel-1"))[0].is_published
    novel = novels.get(NovelId("novel-1"))
    assert novel is not None
    assert novel.status is NovelStatus.PUBLISHED
    assert novel.updated_at == "2026-08-21T00:00:00+00:00"
    assert novel.last_modified_user_id == editor.user_id


def test_chapter_publication_requires_role_content_and_a_draft_transition() -> None:
    novels = InMemoryNovelRepository([_novel()])
    chapters = InMemoryChapterRepository([
        Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Opening", 1)
    ])
    use_cases = ChapterMetadataUseCases(
        novels,
        chapters,
        FixedIds(),
        content=InMemoryContentStorage(),
        clock=FixedClock(),
    )

    with pytest.raises(ForbiddenError):
        use_cases.publish_chapter(
            UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})),
            NovelId("novel-1"),
            ChapterId("chapter-1"),
        )

    with pytest.raises(ForbiddenError):
        use_cases.publish_chapter(
            UserContext(UserId("author-1"), frozenset({"ROLE_ADMIN"})),
            NovelId("novel-1"),
            ChapterId("chapter-1"),
        )
    with pytest.raises(NotFoundError):
        use_cases.publish_chapter(
            UserContext(UserId("editor-2"), frozenset({"ROLE_EDITOR"})),
            NovelId("novel-1"),
            ChapterId("chapter-1"),
        )

    editor = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
    with pytest.raises(ValidationError) as empty:
        use_cases.publish_chapter(editor, NovelId("novel-1"), ChapterId("chapter-1"))
    assert empty.value.field == "body"
    with pytest.raises(NotFoundError):
        use_cases.publish_chapter(editor, NovelId("novel-1"), ChapterId("missing"))
