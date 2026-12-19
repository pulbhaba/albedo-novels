from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
import unicodedata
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


class CompletionStatus(StrEnum):
    """Whether the author is still writing the story."""

    ONGOING = "ongoing"
    COMPLETED = "completed"
    HIATUS = "hiatus"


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


MAX_DISPLAY_NAME_LENGTH = 50
_ZERO_WIDTH_JOINER = "\u200d"


def sanitize_display_name(value: object) -> str | None:
    """Return a safe pen name from a token claim, or ``None`` if it is unusable.

    Mirrors the auth service's display-name rules: whitespace is trimmed and
    collapsed; control and format characters (bidi overrides and isolates,
    zero-width spaces and marks, BOM) make the name invalid, except a
    zero-width joiner between two visible characters; and names longer than
    ``MAX_DISPLAY_NAME_LENGTH`` code points are invalid.
    """
    if not isinstance(value, str):
        return None
    name = " ".join(value.split())
    if not name or len(name) > MAX_DISPLAY_NAME_LENGTH:
        return None
    for index, character in enumerate(name):
        if character == _ZERO_WIDTH_JOINER:
            before = name[index - 1] if index > 0 else ""
            after = name[index + 1] if index + 1 < len(name) else ""
            if not (_is_visible(before) and _is_visible(after)):
                return None
        elif unicodedata.category(character) in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}:
            return None
    return name


def _is_visible(character: str) -> bool:
    return bool(character) and not character.isspace() and unicodedata.category(character)[0] not in {"C", "Z"}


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

    @property
    def display_name(self) -> str:
        """The sanitized ``name`` claim, falling back to the subject when unusable."""
        name = sanitize_display_name(self.claims.get("name")) if self.claims else None
        return name if name is not None else str(self.user_id)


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
    synopsis: str = ""
    cover_url: str | None = None
    genres: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    completion_status: CompletionStatus = CompletionStatus.ONGOING
    author_name: str | None = None

    @property
    def display_author_name(self) -> str:
        """The stored pen name, or the author ID for rows written before it existed."""
        return self.author_name or str(self.author_id)

    def publish(self, updated_at: str, last_modified_user_id: UserId | None = None) -> "Novel":
        return replace(
            self,
            status=NovelStatus.PUBLISHED,
            updated_at=updated_at,
            last_modified_user_id=last_modified_user_id or self.last_modified_user_id,
        )

    def touch(self, updated_at: str, last_modified_user_id: UserId | None = None) -> "Novel":
        return replace(
            self,
            updated_at=updated_at,
            last_modified_user_id=last_modified_user_id or self.last_modified_user_id,
        )


@dataclass(frozen=True)
class NovelStats:
    """Read-side figures derived from chapters and favorites."""

    published_chapter_count: int = 0
    draft_chapter_count: int = 0
    latest_chapter_published_at: str | None = None
    first_chapter_published_at: str | None = None
    favorite_count: int = 0

    @property
    def chapter_count(self) -> int:
        return self.published_chapter_count + self.draft_chapter_count


@dataclass(frozen=True)
class NovelSummary:
    """A novel together with its derived read-side figures."""

    novel: Novel
    stats: NovelStats = field(default_factory=NovelStats)

    @property
    def is_publicly_visible(self) -> bool:
        return self.novel.status == NovelStatus.PUBLISHED and self.stats.published_chapter_count > 0


@dataclass(frozen=True)
class Genre:
    slug: str
    name: str


@dataclass(frozen=True)
class LibraryEntry:
    user_id: UserId
    novel_id: NovelId
    created_at: str


@dataclass(frozen=True)
class LibraryNovel:
    """A readable novel together with the user's favorite metadata."""

    summary: NovelSummary
    favorited_at: str

    @property
    def novel(self) -> Novel:
        return self.summary.novel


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
    published_at: str | None = None

    @property
    def is_published(self) -> bool:
        return self.status == ChapterStatus.PUBLISHED

    def publish(self, published_at: str | None = None) -> "Chapter":
        return replace(self, status=ChapterStatus.PUBLISHED, published_at=published_at)
