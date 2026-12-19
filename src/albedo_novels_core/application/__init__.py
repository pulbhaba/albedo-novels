"""Application layer: use cases and ports.

This package must not import any third-party SDK. It only depends on the
domain layer and the Python standard library.
"""
from __future__ import annotations

from albedo_novels_core.application.ports import (
    Clock,
    ChapterRepository,
    ContentStoragePort,
    GenreRepository,
    IdGenerator,
    LibraryRepository,
    NovelQueries,
    NovelRepository,
    ReadingProgressRepository,
    ReadingQueries,
    UnitOfWork,
)
from albedo_novels_core.application.catalog import (
    PortBackedNovelQueries,
    PortBackedReadingQueries,
    StaticGenreRepository,
)
from albedo_novels_core.domain.metadata import ValidationError
from albedo_novels_core.application.use_cases import (
    ConflictError,
    CreateNovelCommand,
    DEFAULT_LIST_LIMIT,
    DuplicateIsbnError,
    ForbiddenError,
    ListNovelsQuery,
    MAX_LIST_LIMIT,
    NotFoundError,
    NovelListPage,
    UpdateNovelCommand,
    NovelUseCases,
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    NoTransaction,
    SaveDraftCommand,
    SaveProgressCommand,
    backfill_chapter_versions,
    backfill_published_word_counts,
    reconcile_chapter_versions,
)

__all__ = [
    "Clock",
    "ChapterRepository",
    "ConflictError",
    "ContentStoragePort",
    "CreateNovelCommand",
    "DEFAULT_LIST_LIMIT",
    "DuplicateIsbnError",
    "ForbiddenError",
    "GenreRepository",
    "IdGenerator",
    "LibraryRepository",
    "ListNovelsQuery",
    "MAX_LIST_LIMIT",
    "NotFoundError",
    "NovelListPage",
    "NovelQueries",
    "NovelRepository",
    "PortBackedNovelQueries",
    "PortBackedReadingQueries",
    "ReadingProgressRepository",
    "ReadingQueries",
    "StaticGenreRepository",
    "ValidationError",
    "NovelUseCases",
    "ChapterContentUseCases",
    "ChapterMetadataUseCases",
    "UnitOfWork",
    "UpdateNovelCommand",
    "NoTransaction",
    "SaveDraftCommand",
    "SaveProgressCommand",
    "backfill_chapter_versions",
    "backfill_published_word_counts",
    "reconcile_chapter_versions",
]
