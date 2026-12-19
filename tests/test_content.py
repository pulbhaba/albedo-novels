from __future__ import annotations

import pytest

from albedo_novels_core.application import ChapterContentUseCases, ForbiddenError, NotFoundError, SaveDraftCommand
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


def _use_cases(
    status: NovelStatus = NovelStatus.DRAFT,
    chapter_status: ChapterStatus = ChapterStatus.DRAFT,
) -> ChapterContentUseCases:
    return ChapterContentUseCases(
        InMemoryNovelRepository([_novel(status)]),
        InMemoryContentStorage(),
        FixedClock(),
        chapters=InMemoryChapterRepository([
            Chapter(NovelId("novel-1"), ChapterId("chapter-1"), "Opening", 1, chapter_status),
        ]),
    )


READER = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))
OWNER = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
NOVEL = NovelId("novel-1")
CHAPTER = ChapterId("chapter-1")


def test_readers_get_the_published_version_and_never_the_working_draft() -> None:
    chapters = InMemoryChapterRepository([
        Chapter(NOVEL, CHAPTER, "Opening", 1, ChapterStatus.PUBLISHED, latest_version=0, published_version=None),
    ])
    content = InMemoryContentStorage()
    content.save(ChapterContent(NOVEL, CHAPTER, 1, "Published text", "2026-08-20T00:00:00+00:00", OWNER.user_id))
    chapters.save(Chapter(
        NOVEL, CHAPTER, "Opening", 1, ChapterStatus.PUBLISHED, latest_version=1, published_version=1,
    ))
    use_cases = ChapterContentUseCases(InMemoryNovelRepository([_novel(NovelStatus.PUBLISHED)]), content, FixedClock(), chapters)

    draft = use_cases.save_draft(OWNER, NOVEL, CHAPTER, SaveDraftCommand("Half-finished edit"))

    assert draft.chapter.latest_version == 2
    assert draft.chapter.has_unpublished_changes
    published = use_cases.get_published(READER, NOVEL, CHAPTER)
    assert (published.content.version, published.content.body) == (1, "Published text")
    assert use_cases.get_draft(OWNER, NOVEL, CHAPTER).body == "Half-finished edit"
    assert [item.version for item in use_cases.list_manuscript_versions(OWNER, NOVEL, CHAPTER)] == [2, 1]
    with pytest.raises(ForbiddenError):
        use_cases.list_manuscript_versions(READER, NOVEL, CHAPTER)


def test_draft_content_is_private_and_writes_require_the_owning_editor() -> None:
    use_cases = _use_cases()

    with pytest.raises(NotFoundError):
        use_cases.get_published(READER, NOVEL, CHAPTER)
    with pytest.raises(ForbiddenError):
        use_cases.save_draft(READER, NOVEL, CHAPTER, SaveDraftCommand("Nope"))
    with pytest.raises(ForbiddenError):
        use_cases.save_draft(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NOVEL, CHAPTER, SaveDraftCommand("Nope"))
    with pytest.raises(NotFoundError):
        use_cases.get_published(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NOVEL, CHAPTER)
    with pytest.raises(ForbiddenError):
        use_cases.save_draft(UserContext(UserId("author-1"), frozenset({"ROLE_ADMIN"})), NOVEL, CHAPTER, SaveDraftCommand("Nope"))

    use_cases.save_draft(OWNER, NOVEL, CHAPTER, SaveDraftCommand("Manuscript draft"))

    other_editor = UserContext(UserId("editor-2"), frozenset({"ROLE_EDITOR"}))
    with pytest.raises(NotFoundError):
        use_cases.save_draft(other_editor, NOVEL, CHAPTER, SaveDraftCommand("Not mine"))
    with pytest.raises(NotFoundError):
        use_cases.get_draft(other_editor, NOVEL, CHAPTER)
    with pytest.raises(NotFoundError):
        use_cases.list_manuscript_versions(other_editor, NOVEL, CHAPTER)
    with pytest.raises(NotFoundError):
        use_cases.get_draft(OWNER, NOVEL, ChapterId("missing"))

    assert use_cases.get_draft(OWNER, NOVEL, CHAPTER).body == "Manuscript draft"


def test_draft_chapter_body_is_hidden_even_when_its_novel_is_published() -> None:
    use_cases = _use_cases(NovelStatus.PUBLISHED, ChapterStatus.DRAFT)
    use_cases.save_draft(OWNER, NOVEL, CHAPTER, SaveDraftCommand("Unpublished draft"))

    with pytest.raises(NotFoundError):
        use_cases.get_published(READER, NOVEL, CHAPTER)
    assert use_cases.get_draft(OWNER, NOVEL, CHAPTER).body == "Unpublished draft"


def test_public_content_read_fails_closed_without_chapter_metadata() -> None:
    content = InMemoryContentStorage()
    content.save(ChapterContent(NOVEL, CHAPTER, 1, "Chapter text", "2026-08-21T00:00:00+00:00", UserId("author-1")))
    use_cases = ChapterContentUseCases(
        InMemoryNovelRepository([_novel(NovelStatus.PUBLISHED)]),
        content,
        FixedClock(),
    )

    with pytest.raises(NotFoundError):
        use_cases.get_published(READER, NOVEL, CHAPTER)
