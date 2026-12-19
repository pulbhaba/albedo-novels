"""Tests for direct novel reads against public visibility rules."""
from __future__ import annotations

import pytest

from albedo_novels_core.application import NotFoundError, NovelUseCases
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    NovelId,
    UserContext,
    UserId,
)
from albedo_novels_infrastructure.persistence.in_memory import (
    InMemoryChapterRepository,
    InMemoryLibraryRepository,
)
from albedo_novels_infrastructure.persistence.seeded_novel_dao import SeededNovelDao


def _use_cases() -> NovelUseCases:
    chapters = InMemoryChapterRepository([
        Chapter(NovelId("novel-001"), ChapterId("novel-001-chapter-1"), "Opening", 1, ChapterStatus.PUBLISHED),
        Chapter(NovelId("novel-002"), ChapterId("novel-002-chapter-1"), "Opening", 1, ChapterStatus.DRAFT),
    ])
    return NovelUseCases(
        novels=SeededNovelDao(),
        library=InMemoryLibraryRepository(),
        ids=type("Ids", (), {"new_id": staticmethod(lambda: "unused")})(),
        clock=type("Clock", (), {"utcnow_iso": staticmethod(lambda: "2026-08-11T00:00:00+00:00")})(),
        chapters=chapters,
    )


def test_get_novel_returns_published_novel_with_a_published_chapter() -> None:
    novel = _use_cases().get_novel(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-001")).novel

    assert novel.id == "novel-001"
    assert novel.title == "The Glass Compass"
    assert novel.status.value == "published"


def test_public_novel_read_hides_a_draft_even_from_its_editor_owner() -> None:
    owner = UserContext(UserId("user-1"), frozenset({"ROLE_USER", "ROLE_EDITOR"}))

    with pytest.raises(NotFoundError):
        _use_cases().get_novel(owner, NovelId("novel-004"))


def test_get_novel_hides_drafts_and_published_novels_without_public_chapters() -> None:
    use_cases = _use_cases()
    reader = UserContext(UserId("reader-9"), frozenset({"ROLE_USER"}))

    with pytest.raises(NotFoundError):
        use_cases.get_novel(reader, NovelId("novel-004"))
    with pytest.raises(NotFoundError):
        use_cases.get_novel(reader, NovelId("novel-002"))


def test_get_novel_raises_not_found_for_missing_id() -> None:
    with pytest.raises(NotFoundError):
        _use_cases().get_novel(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"})), NovelId("novel-missing"))
