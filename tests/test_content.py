from __future__ import annotations

import pytest

from albedo_novels_core.application import ChapterContentUseCases, ForbiddenError, NotFoundError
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


def test_owner_writes_versions_and_readers_receive_published_chapter_content() -> None:
    use_cases = _use_cases(NovelStatus.PUBLISHED, ChapterStatus.PUBLISHED)
    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))

    first = use_cases.write(owner, NovelId("novel-1"), ChapterId("chapter-1"), "First draft")
    second = use_cases.write(owner, NovelId("novel-1"), ChapterId("chapter-1"), "Final draft")

    assert first.version == 1
    assert second.version == 2
    assert use_cases.get_latest(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), ChapterId("chapter-1")) == second
    assert [item.version for item in use_cases.list_manuscript_versions(owner, NovelId("novel-1"), ChapterId("chapter-1"))] == [2, 1]
    with pytest.raises(ForbiddenError):
        use_cases.list_versions(owner, NovelId("novel-1"), ChapterId("chapter-1"))


def test_draft_content_is_private_and_writes_require_the_owning_editor() -> None:
    use_cases = _use_cases()
    reader = UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))

    with pytest.raises(NotFoundError):
        use_cases.get_latest(reader, NovelId("novel-1"), ChapterId("chapter-1"))
    with pytest.raises(ForbiddenError):
        use_cases.write(reader, NovelId("novel-1"), ChapterId("chapter-1"), "Nope")
    with pytest.raises(ForbiddenError):
        use_cases.write(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), ChapterId("chapter-1"), "Nope")

    with pytest.raises(NotFoundError):
        use_cases.get_latest(UserContext(UserId("author-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), ChapterId("chapter-1"))

    with pytest.raises(ForbiddenError):
        use_cases.write(UserContext(UserId("author-1"), frozenset({"ROLE_ADMIN"})), NovelId("novel-1"), ChapterId("chapter-1"), "Nope")

    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
    use_cases.write(owner, NovelId("novel-1"), ChapterId("chapter-1"), "Manuscript draft")

    other_editor = UserContext(UserId("editor-2"), frozenset({"ROLE_EDITOR"}))
    with pytest.raises(NotFoundError):
        use_cases.write(other_editor, NovelId("novel-1"), ChapterId("chapter-1"), "Not mine")
    with pytest.raises(NotFoundError):
        use_cases.get_manuscript_latest(other_editor, NovelId("novel-1"), ChapterId("chapter-1"))
    with pytest.raises(NotFoundError):
        use_cases.list_manuscript_versions(other_editor, NovelId("novel-1"), ChapterId("chapter-1"))

    assert use_cases.get_manuscript_latest(
        owner,
        NovelId("novel-1"),
        ChapterId("chapter-1"),
    ).body == "Manuscript draft"


def test_draft_chapter_body_is_hidden_even_when_its_novel_is_published() -> None:
    use_cases = _use_cases(NovelStatus.PUBLISHED, ChapterStatus.DRAFT)
    owner = UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))
    use_cases.write(owner, NovelId("novel-1"), ChapterId("chapter-1"), "Unpublished draft")

    with pytest.raises(NotFoundError):
        use_cases.get_latest(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-1"), ChapterId("chapter-1"))
    assert use_cases.get_manuscript_latest(
        owner,
        NovelId("novel-1"),
        ChapterId("chapter-1"),
    ).body == "Unpublished draft"


def test_public_content_read_fails_closed_without_chapter_metadata() -> None:
    novel_id = NovelId("novel-1")
    chapter_id = ChapterId("chapter-1")
    content = InMemoryContentStorage()
    content.save(ChapterContent(
        novel_id,
        chapter_id,
        1,
        "Chapter text",
        "2026-08-21T00:00:00+00:00",
        UserId("author-1"),
    ))
    use_cases = ChapterContentUseCases(
        InMemoryNovelRepository([_novel(NovelStatus.PUBLISHED)]),
        content,
        FixedClock(),
    )

    with pytest.raises(NotFoundError):
        use_cases.get_latest(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), novel_id, chapter_id)
