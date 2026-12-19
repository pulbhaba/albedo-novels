"""Domain layer for the Albedo novel service.

Exposes the framework-free value objects, entities, and helpers used by the
application layer.
"""
from __future__ import annotations

from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, CatalogSort, ModerationQuery
from albedo_novels_core.domain.metadata import DEFAULT_GENRES, ValidationError
from albedo_novels_core.domain.models import (
    ChapterStatus,
    CompletionStatus,
    Genre,
    GenreUsage,
    LibraryEntry,
    Moderation,
    ModerationState,
    Novel,
    NovelId,
    NovelStats,
    NovelStatus,
    NovelSummary,
    UserContext,
    UserId,
)

__all__ = [
    "CatalogPage",
    "CatalogQuery",
    "CatalogSort",
    "ChapterStatus",
    "CompletionStatus",
    "DEFAULT_GENRES",
    "Genre",
    "GenreUsage",
    "LibraryEntry",
    "Moderation",
    "ModerationQuery",
    "ModerationState",
    "Novel",
    "NovelId",
    "NovelStats",
    "NovelStatus",
    "NovelSummary",
    "UserContext",
    "UserId",
    "ValidationError",
]
