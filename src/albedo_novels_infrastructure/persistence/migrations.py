"""Ordered, idempotent schema migrations for the novels database.

Applied versions are recorded in ``schema_migrations``. At startup
:func:`run_migrations` applies every unrecorded migration in order, each in
its own transaction together with its version row.

MySQL commits DDL implicitly, so a migration can be interrupted after part of
its DDL ran. Every migration therefore inspects the schema before changing it
and is safe to run again. Migration definitions are frozen: never edit a
released migration; add a new one instead.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import logging

from sqlalchemy import (
    CheckConstraint,
    Column,
    Double,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Connection, Engine

from albedo_novels_core.domain.metadata import DEFAULT_GENRES
from albedo_novels_core.domain.models import normalize_isbn


logger = logging.getLogger("albedo_novels.migrations")

MIGRATION_LOCK_NAME = "albedo_novels_schema_migrations"
MIGRATION_LOCK_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class Migration:
    version: str
    description: str
    apply: Callable[[Connection], None]


_versions_metadata = MetaData()
schema_migrations = Table(
    "schema_migrations",
    _versions_metadata,
    Column("version", String(64), primary_key=True),
    Column("applied_at", String(64), nullable=False),
)


def run_migrations(engine: Engine, migrations: Sequence[Migration] | None = None) -> list[str]:
    """Apply pending migrations in order and return the versions applied."""
    pending_source = MIGRATIONS if migrations is None else tuple(migrations)
    with _migration_lock(engine):
        with engine.begin() as connection:
            schema_migrations.create(connection, checkfirst=True)
        with engine.connect() as connection:
            applied = set(connection.execute(select(schema_migrations.c.version)).scalars())

        ran: list[str] = []
        for migration in pending_source:
            if migration.version in applied:
                continue
            logger.info("applying schema migration %s: %s", migration.version, migration.description)
            with engine.begin() as connection:
                migration.apply(connection)
                connection.execute(
                    schema_migrations.insert().values(
                        version=migration.version,
                        applied_at=datetime.now(tz=timezone.utc).isoformat(),
                    )
                )
            ran.append(migration.version)
        return ran


@contextmanager
def _migration_lock(engine: Engine) -> Iterator[None]:
    """Serialize concurrent service starts on MySQL with a named lock."""
    if engine.dialect.name != "mysql":
        yield
        return
    with engine.connect() as connection:
        acquired = connection.execute(
            text("SELECT GET_LOCK(:name, :timeout)"),
            {"name": MIGRATION_LOCK_NAME, "timeout": MIGRATION_LOCK_TIMEOUT_SECONDS},
        ).scalar()
        if acquired != 1:
            raise RuntimeError("Timed out waiting for the schema migration lock.")
        try:
            yield
        finally:
            connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": MIGRATION_LOCK_NAME})


def _columns(connection: Connection, table: str) -> set[str]:
    return {column["name"] for column in inspect(connection).get_columns(table)}


def _indexes(connection: Connection, table: str) -> set[str]:
    return {index["name"] for index in inspect(connection).get_indexes(table) if index.get("name")}


def _add_column_if_missing(connection: Connection, table: str, column: str, definition: str) -> None:
    if column not in _columns(connection, table):
        connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _create_index_if_missing(connection: Connection, table: str, name: str, columns: str) -> None:
    if name not in _indexes(connection, table):
        connection.exec_driver_sql(f"CREATE INDEX {name} ON {table} ({columns})")


def _0001_baseline(connection: Connection) -> None:
    """Create the tables as they existed before migrations were introduced."""
    metadata = MetaData()
    Table(
        "novels",
        metadata,
        Column("id", String(255), primary_key=True),
        Column("title", String(255), nullable=False),
        Column("author_id", String(255), nullable=False),
        Column("status", String(16), nullable=False),
        Column("created_at", String(64), nullable=False),
        Column("updated_at", String(64), nullable=False),
        Column("isbn", String(32), nullable=True, unique=True),
        Column("last_modified_user_id", String(255), nullable=True),
        CheckConstraint("status IN ('draft', 'published')", name="novels_status_check"),
        Index("novels_status_created_idx", "status", "created_at"),
        Index("novels_author_created_idx", "author_id", "created_at"),
    )
    Table(
        "library_entries",
        metadata,
        Column("user_id", String(255), primary_key=True),
        Column("novel_id", String(255), ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True),
        Column("created_at", String(64), nullable=False),
        Index("library_entries_user_created_idx", "user_id", "created_at"),
    )
    Table(
        "chapters",
        metadata,
        Column("id", String(255), primary_key=True),
        Column("novel_id", String(255), ForeignKey("novels.id", ondelete="CASCADE"), nullable=False),
        Column("title", String(255), nullable=False),
        Column("display_order", Integer, nullable=False),
        Column("status", String(16), nullable=False, server_default="draft"),
        UniqueConstraint("novel_id", "display_order", name="chapters_novel_order_unique"),
        CheckConstraint("status IN ('draft', 'published')", name="chapters_status_check"),
        Index("chapters_novel_status_idx", "novel_id", "status"),
    )
    metadata.create_all(connection, checkfirst=True)


def _0002_chapter_status(connection: Connection) -> None:
    """Databases created before chapter publishing lack ``chapters.status``."""
    _add_column_if_missing(connection, "chapters", "status", "VARCHAR(16) NOT NULL DEFAULT 'draft'")
    _create_index_if_missing(connection, "chapters", "chapters_novel_status_idx", "novel_id, status")


def _0003_novel_metadata(connection: Connection) -> None:
    _add_column_if_missing(connection, "novels", "synopsis", "TEXT")
    _add_column_if_missing(connection, "novels", "cover_url", "VARCHAR(500)")
    _add_column_if_missing(connection, "novels", "completion_status", "VARCHAR(16) NOT NULL DEFAULT 'ongoing'")
    _add_column_if_missing(connection, "novels", "author_name", "VARCHAR(255)")
    _add_column_if_missing(connection, "chapters", "published_at", "VARCHAR(64)")
    connection.exec_driver_sql("UPDATE novels SET author_name = author_id WHERE author_name IS NULL")
    # Chapters published before publication times were recorded take the
    # novel's last update time, the closest value available.
    connection.exec_driver_sql(
        "UPDATE chapters SET published_at = "
        "(SELECT novels.updated_at FROM novels WHERE novels.id = chapters.novel_id) "
        "WHERE status = 'published' AND published_at IS NULL"
    )


def _0004_genres_and_tags(connection: Connection) -> None:
    metadata = MetaData()
    Table("novels", metadata, Column("id", String(255), primary_key=True))
    genres = Table(
        "genres",
        metadata,
        Column("slug", String(32), primary_key=True),
        Column("name", String(64), nullable=False),
        Column("display_order", Integer, nullable=False),
    )
    Table(
        "novel_genres",
        metadata,
        Column("novel_id", String(255), ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True),
        Column("genre_slug", String(32), ForeignKey("genres.slug"), primary_key=True),
        Column("display_order", Integer, nullable=False),
        Index("novel_genres_genre_idx", "genre_slug"),
    )
    Table(
        "novel_tags",
        metadata,
        Column("novel_id", String(255), ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True),
        Column("tag", String(30), primary_key=True),
        Column("display_order", Integer, nullable=False),
        Index("novel_tags_tag_idx", "tag"),
    )
    for name in ("genres", "novel_genres", "novel_tags"):
        metadata.tables[name].create(connection, checkfirst=True)

    existing = set(connection.execute(select(genres.c.slug)).scalars())
    rows = [
        {"slug": genre.slug, "name": genre.name, "display_order": index}
        for index, genre in enumerate(DEFAULT_GENRES, start=1)
        if genre.slug not in existing
    ]
    if rows:
        connection.execute(genres.insert(), rows)


def _0005_normalize_isbns(connection: Connection) -> None:
    """Store every ISBN in canonical form, clearing later duplicates.

    The oldest novel (``created_at``, then ``id``) keeps a duplicated ISBN.
    Rows are first cleared and then written, so the unique index never sees
    two equal values in between.
    """
    rows = connection.exec_driver_sql(
        "SELECT id, isbn FROM novels WHERE isbn IS NOT NULL ORDER BY created_at ASC, id ASC"
    ).all()
    owners: dict[str, str] = {}
    targets: dict[str, str | None] = {}
    for novel_id, isbn in rows:
        normalized = normalize_isbn(isbn)
        if normalized is not None and normalized in owners:
            logger.warning(
                "clearing duplicate ISBN on novel %s; novel %s keeps %s",
                novel_id,
                owners[normalized],
                normalized,
            )
            normalized = None
        elif normalized is not None:
            owners[normalized] = novel_id
        if normalized != isbn:
            targets[novel_id] = normalized

    for novel_id in targets:
        connection.execute(text("UPDATE novels SET isbn = NULL WHERE id = :id"), {"id": novel_id})
    for novel_id, isbn in targets.items():
        if isbn is not None:
            connection.execute(text("UPDATE novels SET isbn = :isbn WHERE id = :id"), {"id": novel_id, "isbn": isbn})


def _0006_chapter_lifecycle(connection: Connection) -> None:
    """Chapter timestamps, word count, and draft/published version tracking.

    ``latest_version`` stays NULL for existing chapters: their bodies live in
    content storage, which a migration cannot read. The service reconciles
    such a chapter on first access (latest stored version; a published
    chapter publishes it, which is what readers already saw).
    """
    _add_column_if_missing(connection, "chapters", "created_at", "VARCHAR(64)")
    _add_column_if_missing(connection, "chapters", "updated_at", "VARCHAR(64)")
    _add_column_if_missing(connection, "chapters", "last_published_at", "VARCHAR(64)")
    _add_column_if_missing(connection, "chapters", "word_count", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(connection, "chapters", "published_version", "INTEGER")
    _add_column_if_missing(connection, "chapters", "latest_version", "INTEGER")
    # The novel's creation time is the earliest a chapter can have been
    # created; the publication time (or the novel's last update) is the best
    # available last-change time.
    connection.exec_driver_sql(
        "UPDATE chapters SET created_at = "
        "(SELECT novels.created_at FROM novels WHERE novels.id = chapters.novel_id) "
        "WHERE created_at IS NULL"
    )
    connection.exec_driver_sql(
        "UPDATE chapters SET updated_at = COALESCE(published_at, "
        "(SELECT novels.updated_at FROM novels WHERE novels.id = chapters.novel_id)) "
        "WHERE updated_at IS NULL"
    )
    connection.exec_driver_sql(
        "UPDATE chapters SET last_published_at = published_at "
        "WHERE status = 'published' AND last_published_at IS NULL"
    )


def _0007_reading_progress(connection: Connection) -> None:
    """One reading position per user and novel, removed with its novel or chapter."""
    metadata = MetaData()
    Table("novels", metadata, Column("id", String(255), primary_key=True))
    Table("chapters", metadata, Column("id", String(255), primary_key=True))
    Table(
        "reading_progress",
        metadata,
        Column("user_id", String(255), primary_key=True),
        Column("novel_id", String(255), ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True),
        Column("chapter_id", String(255), ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False),
        Column("position", Double, nullable=True),
        Column("updated_at", String(64), nullable=False),
        Index("reading_progress_novel_idx", "novel_id"),
        Index("reading_progress_chapter_idx", "chapter_id"),
    )
    metadata.tables["reading_progress"].create(connection, checkfirst=True)
    _create_index_if_missing(connection, "reading_progress", "reading_progress_novel_idx", "novel_id")
    _create_index_if_missing(connection, "reading_progress", "reading_progress_chapter_idx", "chapter_id")


def _0008_published_word_count(connection: Connection) -> None:
    """The published body's word count, so reader views never count unpublished edits.

    A published chapter without pending changes publishes its working draft,
    so its draft count is exact. Other published chapters (pending changes or
    versions not yet reconciled) stay NULL: their published body lives in
    content storage, and the service backfills them after migrating.
    """
    _add_column_if_missing(connection, "chapters", "published_word_count", "INTEGER")
    connection.exec_driver_sql(
        "UPDATE chapters SET published_word_count = word_count "
        "WHERE status = 'published' AND published_word_count IS NULL "
        "AND latest_version IS NOT NULL AND latest_version = published_version"
    )


GENRE_SLUG_LENGTH = 40


def _0009_moderation_and_genre_admin(connection: Connection) -> None:
    """Administrator takedowns on novels, retired genres, and 40-character genre slugs.

    Every existing novel starts as ``published`` (not taken down) and every
    genre as not retired. On MySQL the genre slug columns are widened from 32
    to 40 characters; the foreign key from ``novel_genres`` is dropped for the
    change and re-created afterwards. SQLite does not enforce ``VARCHAR``
    lengths, so it needs no change.
    """
    _add_column_if_missing(connection, "novels", "moderation_state", "VARCHAR(16) NOT NULL DEFAULT 'published'")
    _add_column_if_missing(connection, "novels", "moderation_reason", "VARCHAR(500)")
    _add_column_if_missing(connection, "novels", "moderated_by", "VARCHAR(255)")
    _add_column_if_missing(connection, "novels", "moderated_at", "VARCHAR(64)")
    _create_index_if_missing(connection, "novels", "novels_moderation_state_idx", "moderation_state")
    _add_column_if_missing(connection, "genres", "retired", "BOOLEAN NOT NULL DEFAULT FALSE")
    if connection.dialect.name == "mysql":
        _widen_genre_slugs(connection)


def _0010_cover_images(connection: Connection) -> None:
    """The uploaded cover of a novel: the SHA-256 of the stored image and its media type."""
    _add_column_if_missing(connection, "novels", "cover_image_hash", "VARCHAR(64)")
    _add_column_if_missing(connection, "novels", "cover_image_type", "VARCHAR(32)")


def _widen_genre_slugs(connection: Connection) -> None:
    inspector = inspect(connection)
    lengths = {
        (table, column["name"]): getattr(column["type"], "length", None)
        for table in ("genres", "novel_genres")
        for column in inspector.get_columns(table)
    }
    narrow = any(
        (lengths.get(key) or 0) < GENRE_SLUG_LENGTH for key in (("genres", "slug"), ("novel_genres", "genre_slug"))
    )
    if narrow:
        for foreign_key in _genre_foreign_keys(connection):
            connection.exec_driver_sql(f"ALTER TABLE novel_genres DROP FOREIGN KEY {foreign_key}")
        connection.exec_driver_sql(f"ALTER TABLE genres MODIFY slug VARCHAR({GENRE_SLUG_LENGTH}) NOT NULL")
        connection.exec_driver_sql(f"ALTER TABLE novel_genres MODIFY genre_slug VARCHAR({GENRE_SLUG_LENGTH}) NOT NULL")
    # Re-create the foreign key, also when an earlier run stopped after dropping it.
    if not _genre_foreign_keys(connection):
        connection.exec_driver_sql(
            "ALTER TABLE novel_genres ADD CONSTRAINT novel_genres_genre_fk "
            "FOREIGN KEY (genre_slug) REFERENCES genres (slug)"
        )


def _genre_foreign_keys(connection: Connection) -> list[str]:
    return [
        foreign_key["name"]
        for foreign_key in inspect(connection).get_foreign_keys("novel_genres")
        if foreign_key.get("referred_table") == "genres" and foreign_key.get("name")
    ]


MIGRATIONS: tuple[Migration, ...] = (
    Migration("0001", "baseline novels, library entries, and chapters", _0001_baseline),
    Migration("0002", "chapter publication status", _0002_chapter_status),
    Migration("0003", "novel metadata and chapter publication time", _0003_novel_metadata),
    Migration("0004", "genres and tags", _0004_genres_and_tags),
    Migration("0005", "normalize stored ISBNs", _0005_normalize_isbns),
    Migration("0006", "chapter timestamps, word count, and version tracking", _0006_chapter_lifecycle),
    Migration("0007", "reading progress", _0007_reading_progress),
    Migration("0008", "published chapter word count", _0008_published_word_count),
    Migration("0009", "novel moderation and genre administration", _0009_moderation_and_genre_admin),
    Migration("0010", "uploaded cover images", _0010_cover_images),
)
