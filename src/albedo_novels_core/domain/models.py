from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Mapping, NewType


NovelId = NewType("NovelId", str)
UserId = NewType("UserId", str)
ChapterId = NewType("ChapterId", str)


class NovelStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


class ChapterStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


def normalize_isbn(value: str | None) -> str | None:
    """Return the canonical ISBN form used for storage and uniqueness.

    Hyphens and whitespace are removed and a trailing ``x`` check digit is
    upper-cased, so the same ISBN compares equal on every repository and
    database collation. Blank values mean "no ISBN".
    """
    if value is None:
        return None
    compact = "".join(character for character in value if character != "-" and not character.isspace())
    if not compact:
        return None
    if compact.endswith("x"):
        compact = compact[:-1] + "X"
    return compact


ROLE_USER = "ROLE_USER"
ROLE_EDITOR = "ROLE_EDITOR"
ROLE_ADMIN = "ROLE_ADMIN"


@dataclass(frozen=True)
class UserContext:
    """The authenticated caller.

    Roles are independent permissions; no role implies another. A reader
    needs ``ROLE_USER``, a writer needs ``ROLE_EDITOR``, and ``ROLE_ADMIN``
    grants administration only.
    """

    user_id: UserId
    roles: frozenset[str] = field(default_factory=frozenset)
    claims: Mapping[str, Any] = field(default_factory=dict)

    def has_role(self, role: str) -> bool:
        return role in self.roles

    @property
    def is_reader(self) -> bool:
        return self.has_role(ROLE_USER)

    @property
    def is_editor(self) -> bool:
        return self.has_role(ROLE_EDITOR)


@dataclass(frozen=True)
class Novel:
    id: NovelId
    title: str
    author_id: UserId
    status: NovelStatus
    created_at: str
    updated_at: str
    isbn: str | None = None
    last_modified_user_id: UserId | None = None

    def publish(self, updated_at: str, last_modified_user_id: UserId | None = None) -> "Novel":
        return replace(
            self,
            status=NovelStatus.PUBLISHED,
            updated_at=updated_at,
            last_modified_user_id=last_modified_user_id or self.last_modified_user_id,
        )

    def update_draft(
        self,
        *,
        title: str | None,
        isbn: str | None,
        updated_at: str,
        last_modified_user_id: UserId,
    ) -> "Novel":
        return replace(
            self,
            title=title if title is not None else self.title,
            isbn=isbn,
            updated_at=updated_at,
            last_modified_user_id=last_modified_user_id,
        )


@dataclass(frozen=True)
class LibraryEntry:
    user_id: UserId
    novel_id: NovelId
    created_at: str


@dataclass(frozen=True)
class LibraryNovel:
    """A readable novel together with the user's favorite metadata."""

    novel: Novel
    favorited_at: str


@dataclass(frozen=True)
class ChapterContent:
    """One immutable version of a chapter's large text body."""

    novel_id: NovelId
    chapter_id: ChapterId
    version: int
    body: str
    created_at: str
    created_by: UserId

    def metadata(self) -> "ChapterContentMetadata":
        return ChapterContentMetadata(
            novel_id=self.novel_id,
            chapter_id=self.chapter_id,
            version=self.version,
            created_at=self.created_at,
            created_by=self.created_by,
        )


@dataclass(frozen=True)
class ChapterContentMetadata:
    novel_id: NovelId
    chapter_id: ChapterId
    version: int
    created_at: str
    created_by: UserId


@dataclass(frozen=True)
class Chapter:
    """Lightweight chapter navigation metadata, separate from its body."""

    novel_id: NovelId
    chapter_id: ChapterId
    title: str
    display_order: int
    status: ChapterStatus = ChapterStatus.DRAFT

    @property
    def is_published(self) -> bool:
        return self.status == ChapterStatus.PUBLISHED

    def publish(self) -> "Chapter":
        return replace(self, status=ChapterStatus.PUBLISHED)
