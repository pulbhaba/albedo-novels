from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
import re
import unicodedata
from typing import Any, Iterable, Mapping, NewType


NovelId = NewType("NovelId", str)
UserId = NewType("UserId", str)
ChapterId = NewType("ChapterId", str)


class NovelStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


class ChapterStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


class ModerationState(StrEnum):
    """Whether administrators let readers see a published novel."""

    PUBLISHED = "published"
    TAKEN_DOWN = "taken_down"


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
    def is_admin(self) -> bool:
        return self.has_role(ROLE_ADMIN)

    @property
    def pen_name(self) -> str | None:
        """The sanitized ``name`` claim, or ``None`` when the token has no usable name."""
        return sanitize_display_name(self.claims.get("name")) if self.claims else None

    @property
    def display_name(self) -> str:
        """The sanitized ``name`` claim, falling back to the subject when unusable."""
        name = self.pen_name
        return name if name is not None else str(self.user_id)


@dataclass(frozen=True)
class Moderation:
    """The latest administrator decision on a novel.

    ``actor_id`` is the acting administrator's subject and ``at`` the time of
    the last takedown or restore; both are ``None`` for a novel no
    administrator has acted on. ``reason`` is set only while taken down.
    """

    state: ModerationState = ModerationState.PUBLISHED
    reason: str | None = None
    actor_id: UserId | None = None
    at: str | None = None

    @property
    def is_taken_down(self) -> bool:
        return self.state == ModerationState.TAKEN_DOWN


COVER_IMAGE_EXTENSIONS: Mapping[str, str] = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


@dataclass(frozen=True)
class CoverImage:
    """An uploaded cover: the SHA-256 of the stored bytes and their media type.

    Stored objects are immutable; a new upload gets a new hash and so a new
    file name and URL.
    """

    hash: str
    media_type: str

    @property
    def extension(self) -> str:
        return COVER_IMAGE_EXTENSIONS[self.media_type]

    @property
    def file_name(self) -> str:
        return f"{self.hash}.{self.extension}"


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
    # Written only through ``NovelRepository.set_moderation``; ``save`` keeps
    # the stored value so an author's write never undoes a takedown.
    moderation: Moderation = Moderation()
    # Written only through ``NovelRepository.set_cover_image``; ``save`` keeps
    # the stored value so a metadata edit never undoes an upload.
    cover_image: CoverImage | None = None

    @property
    def is_taken_down(self) -> bool:
        return self.moderation.is_taken_down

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
        """Readers see a published novel with a published chapter that is not taken down."""
        return (
            self.novel.status == NovelStatus.PUBLISHED
            and self.stats.published_chapter_count > 0
            and not self.novel.is_taken_down
        )


@dataclass(frozen=True)
class Genre:
    """A genre; ``slug`` never changes. Retired genres stay on novels that have them."""

    slug: str
    name: str
    retired: bool = False


@dataclass(frozen=True)
class GenreUsage:
    """A genre with the number of novels (any status) classified under it."""

    genre: Genre
    novel_count: int = 0


@dataclass(frozen=True)
class LibraryEntry:
    user_id: UserId
    novel_id: NovelId
    created_at: str


@dataclass(frozen=True)
class ReadingProgress:
    """Where one reader left off in one novel, as stored.

    ``position`` is the scroll fraction (0 to 1) within the chapter, or
    ``None`` when the client did not send one.
    """

    user_id: UserId
    novel_id: NovelId
    chapter_id: "ChapterId"
    position: float | None
    updated_at: str


@dataclass(frozen=True)
class ReadingProgressView:
    """Stored progress whose chapter is currently published, with its chapter number."""

    progress: ReadingProgress
    chapter_number: int


@dataclass(frozen=True)
class LatestChapter:
    """The last published chapter of a novel in reading order."""

    chapter_id: "ChapterId"
    number: int
    title: str
    published_at: str | None


@dataclass(frozen=True)
class ReadingState:
    """One reader's place in one novel relative to its published chapters.

    Progress that points at a chapter which is not published (unpublished
    since) is reported as no progress.
    """

    published_chapter_count: int = 0
    latest_chapter: LatestChapter | None = None
    progress: ReadingProgressView | None = None

    @property
    def unread_chapter_count(self) -> int:
        """Published chapters after the progress chapter, or all of them without progress."""
        read = self.progress.chapter_number if self.progress is not None else 0
        return max(self.published_chapter_count - read, 0)


@dataclass(frozen=True)
class LibraryNovel:
    """A readable novel together with the user's favorite metadata."""

    summary: NovelSummary
    favorited_at: str
    reading: ReadingState = field(default_factory=ReadingState)

    @property
    def novel(self) -> Novel:
        return self.summary.novel


@dataclass(frozen=True)
class NovelDetail:
    """The reader view of one novel for the signed-in caller."""

    summary: NovelSummary
    in_library: bool = False
    progress: ReadingProgressView | None = None

    @property
    def novel(self) -> Novel:
        return self.summary.novel


DEFAULT_CHAPTER_TITLE = "Untitled chapter"


# Scripts written without spaces between words: every character counts as a
# word. Han (CJK unified ideographs, extensions, compatibility), Hiragana,
# Katakana (including half-width), and Hangul (syllables and jamo).
_CHARACTER_WORD = re.compile(
    "["
    "\u1100-\u11ff"  # Hangul Jamo
    "\u3040-\u309f"  # Hiragana
    "\u30a0-\u30ff"  # Katakana
    "\u3130-\u318f"  # Hangul Compatibility Jamo
    "\u31f0-\u31ff"  # Katakana Phonetic Extensions
    "\u3400-\u4dbf"  # CJK Extension A
    "\u4e00-\u9fff"  # CJK Unified Ideographs
    "\ua960-\ua97f"  # Hangul Jamo Extended-A
    "\uac00-\ud7af"  # Hangul Syllables
    "\ud7b0-\ud7ff"  # Hangul Jamo Extended-B
    "\uf900-\ufaff"  # CJK Compatibility Ideographs
    "\uff66-\uff9f"  # Half-width Katakana
    "\uffa0-\uffdc"  # Half-width Hangul
    "\U00020000-\U0003134f"  # CJK Extensions B-G
    "]"
)


def count_words(body: str) -> int:
    """Count words in a chapter body.

    Each Han, Hiragana, Katakana, or Hangul character counts as one word;
    other text (Latin, Sinhala, and so on) counts whitespace-separated words.
    """
    characters = len(_CHARACTER_WORD.findall(body))
    return characters + len(_CHARACTER_WORD.sub(" ", body).split())


@dataclass(frozen=True)
class ChapterContent:
    """One version of a chapter's large text body.

    A version is overwritten in place while it is an unpublished draft;
    published versions are never changed. ``updated_at`` is the last save of
    this version and ``created_at`` its first.
    """

    novel_id: NovelId
    chapter_id: ChapterId
    version: int
    body: str
    created_at: str
    created_by: UserId
    updated_at: str | None = None

    @property
    def saved_at(self) -> str:
        return self.updated_at or self.created_at

    def metadata(self) -> "ChapterContentMetadata":
        return ChapterContentMetadata(
            novel_id=self.novel_id,
            chapter_id=self.chapter_id,
            version=self.version,
            created_at=self.created_at,
            created_by=self.created_by,
            updated_at=self.updated_at,
        )


@dataclass(frozen=True)
class ChapterContentMetadata:
    novel_id: NovelId
    chapter_id: ChapterId
    version: int
    created_at: str
    created_by: UserId
    updated_at: str | None = None

    @property
    def saved_at(self) -> str:
        return self.updated_at or self.created_at


@dataclass(frozen=True)
class Chapter:
    """Chapter metadata, separate from its versioned body.

    ``title`` lives only here and is not versioned. ``latest_version`` is the
    working draft's body version (0 means no stored body, i.e. empty).
    ``published_version`` is the most recently published body version; it is
    kept after unpublishing so that version stays immutable, and readers see
    it only while ``status`` is published. ``latest_version`` is ``None`` for
    rows written before versions were tracked, until they are reconciled with
    content storage.

    ``word_count`` counts the working draft (author views);
    ``published_word_count`` counts the published body (reader views). It is
    set on every publication, cleared on unpublish, and ``None`` for a
    published chapter stored before it was tracked, until it is backfilled.
    """

    novel_id: NovelId
    chapter_id: ChapterId
    title: str
    display_order: int
    status: ChapterStatus = ChapterStatus.DRAFT
    published_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_published_at: str | None = None
    word_count: int = 0
    published_version: int | None = None
    latest_version: int | None = None
    published_word_count: int | None = None

    @property
    def is_published(self) -> bool:
        return self.status == ChapterStatus.PUBLISHED

    @property
    def needs_reconciliation(self) -> bool:
        return self.latest_version is None

    @property
    def visible_published_version(self) -> int | None:
        """The version readers see, or ``None`` while the chapter is a draft."""
        return self.published_version if self.is_published else None

    @property
    def has_unpublished_changes(self) -> bool:
        """A published chapter whose working draft differs from the published body."""
        return self.is_published and (self.latest_version or 0) != self.published_version

    @property
    def draft_is_frozen(self) -> bool:
        """Whether the next save must start a new version instead of overwriting.

        True when there is no stored body yet or the latest version has been
        published at some point.
        """
        return not self.latest_version or self.latest_version == self.published_version

    def publish(self, published_at: str | None = None, word_count: int | None = None) -> "Chapter":
        """Publish the working draft; ``publishedAt`` keeps the first publication.

        ``word_count`` is the published body's count; it defaults to the
        working draft's, which is the body being published.
        """
        return replace(
            self,
            status=ChapterStatus.PUBLISHED,
            published_at=self.published_at or published_at,
            last_published_at=published_at,
            published_version=self.latest_version or 0,
            published_word_count=self.word_count if word_count is None else word_count,
        )

    def unpublish(self, updated_at: str) -> "Chapter":
        return replace(self, status=ChapterStatus.DRAFT, updated_at=updated_at, published_word_count=None)


@dataclass(frozen=True)
class ReaderChapter:
    """A published chapter with its 1-based number among the published chapters.

    ``word_count`` counts the published body, never unpublished edits.
    """

    chapter: Chapter
    number: int
    word_count: int = 0

    @property
    def chapter_id(self) -> ChapterId:
        return self.chapter.chapter_id


def published_in_reading_order(chapters: Iterable[Chapter]) -> list[Chapter]:
    """The published chapters in reading order: ``display_order``, then ID.

    Drafts never take a number, so the n-th item is chapter number n.
    """
    published = (chapter for chapter in chapters if chapter.is_published)
    return sorted(published, key=lambda chapter: (chapter.display_order, chapter.chapter_id))
