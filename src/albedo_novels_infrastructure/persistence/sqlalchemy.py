"""SQLAlchemy persistence adapters for novel metadata and favorites."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    case,
    create_engine,
    delete,
    exists,
    func,
    or_,
    select,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from albedo_novels_core.application.use_cases import DuplicateIsbnError
from albedo_novels_core.domain.catalog import CatalogPage, CatalogQuery, CatalogSort
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterId,
    ChapterStatus,
    CompletionStatus,
    Genre,
    LibraryEntry,
    Novel,
    NovelId,
    NovelStats,
    NovelStatus,
    NovelSummary,
    UserId,
    normalize_isbn,
)
from albedo_novels_infrastructure.persistence.migrations import run_migrations


class Base(DeclarativeBase):
    pass


class NovelRow(Base):
    __tablename__ = "novels"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'published')", name="novels_status_check"),
        Index("novels_status_created_idx", "status", "created_at"),
        Index("novels_author_created_idx", "author_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    author_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)
    isbn: Mapped[str | None] = mapped_column(String(32), nullable=True, unique=True)
    last_modified_user_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    synopsis: Mapped[str | None] = mapped_column(Text, nullable=True)
    cover_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    completion_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CompletionStatus.ONGOING.value, server_default=CompletionStatus.ONGOING.value
    )
    author_name: Mapped[str | None] = mapped_column(String(255), nullable=True)


class LibraryEntryRow(Base):
    __tablename__ = "library_entries"
    __table_args__ = (Index("library_entries_user_created_idx", "user_id", "created_at"),)
    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)


class ChapterRow(Base):
    __tablename__ = "chapters"
    __table_args__ = (
        UniqueConstraint("novel_id", "display_order", name="chapters_novel_order_unique"),
        CheckConstraint("status IN ('draft', 'published')", name="chapters_status_check"),
        Index("chapters_novel_status_idx", "novel_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    display_order: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ChapterStatus.DRAFT.value, server_default=ChapterStatus.DRAFT.value
    )
    published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)


class GenreRow(Base):
    __tablename__ = "genres"
    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    display_order: Mapped[int] = mapped_column(nullable=False)


class NovelGenreRow(Base):
    __tablename__ = "novel_genres"
    __table_args__ = (Index("novel_genres_genre_idx", "genre_slug"),)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    genre_slug: Mapped[str] = mapped_column(ForeignKey("genres.slug"), primary_key=True)
    display_order: Mapped[int] = mapped_column(nullable=False)


class NovelTagRow(Base):
    __tablename__ = "novel_tags"
    __table_args__ = (Index("novel_tags_tag_idx", "tag"),)
    novel_id: Mapped[str] = mapped_column(ForeignKey("novels.id", ondelete="CASCADE"), primary_key=True)
    tag: Mapped[str] = mapped_column(String(30), primary_key=True)
    display_order: Mapped[int] = mapped_column(nullable=False)


SessionFactory = Callable[[], Session]


def initialize_database_schema(database_url: str) -> None:
    """Create the configured MySQL database and apply pending schema migrations."""
    url = make_url(database_url)
    if url.get_backend_name() == "mysql":
        if not url.database:
            raise ValueError("The MySQL connection URL must include a database name.")
        server_url = URL.create(
            drivername=url.drivername,
            username=url.username,
            password=url.password,
            host=url.host,
            port=url.port,
            query=url.query,
        )
        server_engine = create_engine(server_url)
        try:
            with server_engine.begin() as connection:
                database = connection.dialect.identifier_preparer.quote(url.database)
                connection.exec_driver_sql(f"CREATE DATABASE IF NOT EXISTS {database}")
        finally:
            server_engine.dispose()

    engine = create_engine(url)
    try:
        run_migrations(engine)
    finally:
        engine.dispose()


class SqlAlchemyNovelRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, novel: Novel) -> Novel:
        novel = replace(novel, isbn=normalize_isbn(novel.isbn))
        with self._session_factory() as session:
            if self._isbn_taken(session, novel):
                raise DuplicateIsbnError(novel.isbn)
            row = session.get(NovelRow, str(novel.id))
            if row is None:
                row = NovelRow(id=str(novel.id))
                session.add(row)
            _copy_novel_to_row(novel, row)
            # Flush the novel first so the child rows' foreign keys resolve.
            try:
                session.flush()
                _replace_classifications(session, novel)
                session.commit()
            except IntegrityError as error:
                # A concurrent writer can take the ISBN between the check and
                # the commit. Any other constraint failure is a real error.
                session.rollback()
                if self._isbn_taken(session, novel):
                    raise DuplicateIsbnError(novel.isbn) from error
                raise
        return novel

    @staticmethod
    def _isbn_taken(session: Session, novel: Novel) -> bool:
        if novel.isbn is None:
            return False
        statement = select(NovelRow.id).where(NovelRow.isbn == novel.isbn, NovelRow.id != str(novel.id)).limit(1)
        return session.scalar(statement) is not None

    def get(self, novel_id: NovelId) -> Novel | None:
        with self._session_factory() as session:
            row = session.get(NovelRow, str(novel_id))
            return _novels_from_rows(session, [row])[0] if row else None

    def list_published(self) -> list[Novel]:
        return self._list(NovelRow.status == NovelStatus.PUBLISHED.value)

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return self._list(NovelRow.author_id == str(author_id))

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).order_by(NovelRow.created_at.desc(), NovelRow.id.asc()).limit(limit).offset(offset)).all()
            return _novels_from_rows(session, rows)

    def count_all(self) -> int:
        with self._session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(NovelRow)) or 0)

    def _list(self, *criteria: Any) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).where(*criteria).order_by(NovelRow.created_at.desc(), NovelRow.id.asc())).all()
            return _novels_from_rows(session, rows)


class SqlAlchemyNovelQueries:
    """Novel summaries and the public catalog computed with aggregate SQL.

    Chapter and favorite figures come from grouped subqueries joined to the
    novels table, so a page costs one query for novels and figures plus one
    each for genres and tags, regardless of page size.
    """

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def summaries(self, novel_ids: Sequence[NovelId]) -> dict[NovelId, NovelSummary]:
        ids = list(dict.fromkeys(str(novel_id) for novel_id in novel_ids))
        if not ids:
            return {}
        statement, _ = _summary_statement()
        with self._session_factory() as session:
            rows = session.execute(statement.where(NovelRow.id.in_(ids))).all()
            summaries = _summaries_from_rows(session, rows)
        return {summary.novel.id: summary for summary in summaries}

    def search_catalog(self, query: CatalogQuery) -> CatalogPage:
        statement, figures = _summary_statement()
        statement = statement.where(
            NovelRow.status == NovelStatus.PUBLISHED.value,
            figures["published"] > 0,
        )
        if query.genre is not None:
            statement = statement.where(
                exists().where(NovelGenreRow.novel_id == NovelRow.id, NovelGenreRow.genre_slug == query.genre)
            )
        if query.completion_status is not None:
            statement = statement.where(NovelRow.completion_status == query.completion_status.value)
        if query.text:
            pattern = _like_pattern(query.text)
            statement = statement.where(
                or_(
                    func.lower(NovelRow.title).like(pattern, escape=_LIKE_ESCAPE),
                    func.lower(func.coalesce(NovelRow.author_name, NovelRow.author_id)).like(pattern, escape=_LIKE_ESCAPE),
                    exists().where(
                        NovelTagRow.novel_id == NovelRow.id,
                        NovelTagRow.tag.like(pattern, escape=_LIKE_ESCAPE),
                    ),
                )
            )
        latest = func.coalesce(figures["latest"], "")
        first = func.coalesce(figures["first"], "")
        order_by = {
            CatalogSort.POPULAR: (figures["favorites"].desc(), latest.desc(), NovelRow.id.asc()),
            CatalogSort.UPDATED: (latest.desc(), NovelRow.id.asc()),
            CatalogSort.NEW: (first.desc(), NovelRow.created_at.desc(), NovelRow.id.asc()),
            CatalogSort.TITLE: (func.lower(NovelRow.title).asc(), NovelRow.id.asc()),
        }[query.sort]
        with self._session_factory() as session:
            total = int(session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
            rows = session.execute(statement.order_by(*order_by).limit(query.limit).offset(query.offset)).all()
            items = _summaries_from_rows(session, rows)
        return CatalogPage(items=items, total=total)


_LIKE_ESCAPE = "!"


def _like_pattern(value: str) -> str:
    escaped = value.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def _summary_statement():
    """Select novels with chapter and favorite figures from grouped subqueries."""
    is_published = ChapterRow.status == ChapterStatus.PUBLISHED.value
    chapter_figures = (
        select(
            ChapterRow.novel_id.label("novel_id"),
            func.sum(case((is_published, 1), else_=0)).label("published"),
            func.count().label("chapters"),
            func.max(case((is_published, ChapterRow.published_at), else_=None)).label("latest"),
            func.min(case((is_published, ChapterRow.published_at), else_=None)).label("first"),
        )
        .group_by(ChapterRow.novel_id)
        .subquery("chapter_figures")
    )
    favorite_figures = (
        select(LibraryEntryRow.novel_id.label("novel_id"), func.count().label("favorites"))
        .group_by(LibraryEntryRow.novel_id)
        .subquery("favorite_figures")
    )
    figures = {
        "published": func.coalesce(chapter_figures.c.published, 0),
        "chapters": func.coalesce(chapter_figures.c.chapters, 0),
        "latest": chapter_figures.c.latest,
        "first": chapter_figures.c.first,
        "favorites": func.coalesce(favorite_figures.c.favorites, 0),
    }
    statement = (
        select(NovelRow, *(expression.label(name) for name, expression in figures.items()))
        .outerjoin(chapter_figures, chapter_figures.c.novel_id == NovelRow.id)
        .outerjoin(favorite_figures, favorite_figures.c.novel_id == NovelRow.id)
    )
    return statement, figures


def _summaries_from_rows(session: Session, rows: Sequence[Any]) -> list[NovelSummary]:
    novels = _novels_from_rows(session, [row[0] for row in rows])
    summaries: list[NovelSummary] = []
    for novel, row in zip(novels, rows):
        published = int(row.published or 0)
        summaries.append(
            NovelSummary(
                novel=novel,
                stats=NovelStats(
                    published_chapter_count=published,
                    draft_chapter_count=int(row.chapters or 0) - published,
                    latest_chapter_published_at=row.latest,
                    first_chapter_published_at=row.first,
                    favorite_count=int(row.favorites or 0),
                ),
            )
        )
    return summaries


class SqlAlchemyGenreRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def list_genres(self) -> list[Genre]:
        with self._session_factory() as session:
            rows = session.scalars(select(GenreRow).order_by(GenreRow.display_order.asc(), GenreRow.slug.asc())).all()
            return [Genre(slug=row.slug, name=row.name) for row in rows]


class SqlAlchemyLibraryRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, entry: LibraryEntry) -> LibraryEntry:
        """Add a favorite; repeating it keeps and returns the original entry."""
        with self._session_factory() as session:
            row = session.get(LibraryEntryRow, (str(entry.user_id), str(entry.novel_id)))
            if row is not None:
                return LibraryEntry(UserId(row.user_id), NovelId(row.novel_id), row.created_at)
            session.add(LibraryEntryRow(user_id=str(entry.user_id), novel_id=str(entry.novel_id), created_at=entry.created_at))
            session.commit()
        return entry

    def delete(self, user_id: UserId, novel_id: NovelId) -> None:
        with self._session_factory() as session:
            session.execute(delete(LibraryEntryRow).where(LibraryEntryRow.user_id == str(user_id), LibraryEntryRow.novel_id == str(novel_id)))
            session.commit()

    def list_by_user(self, user_id: UserId) -> list[LibraryEntry]:
        with self._session_factory() as session:
            rows = session.scalars(select(LibraryEntryRow).where(LibraryEntryRow.user_id == str(user_id)).order_by(LibraryEntryRow.created_at.desc(), LibraryEntryRow.novel_id.asc())).all()
            return [LibraryEntry(UserId(row.user_id), NovelId(row.novel_id), row.created_at) for row in rows]

    def count_by_novel(self, novel_id: NovelId) -> int:
        with self._session_factory() as session:
            statement = select(func.count()).select_from(LibraryEntryRow).where(
                LibraryEntryRow.novel_id == str(novel_id)
            )
            return int(session.scalar(statement) or 0)


class SqlAlchemyChapterRepository:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def save(self, chapter: Chapter) -> Chapter:
        with self._session_factory() as session:
            row = session.get(ChapterRow, str(chapter.chapter_id))
            if row is None:
                row = ChapterRow(id=str(chapter.chapter_id))
                session.add(row)
            row.novel_id = str(chapter.novel_id)
            row.title = chapter.title
            row.display_order = chapter.display_order
            row.status = chapter.status.value
            row.published_at = chapter.published_at
            session.commit()
        return chapter

    def list_by_novel(self, novel_id: NovelId) -> list[Chapter]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(ChapterRow)
                .where(ChapterRow.novel_id == str(novel_id))
                .order_by(ChapterRow.display_order.asc(), ChapterRow.id.asc())
            ).all()
            return [
                Chapter(
                    novel_id=NovelId(row.novel_id),
                    chapter_id=ChapterId(row.id),
                    title=row.title,
                    display_order=row.display_order,
                    status=ChapterStatus(row.status),
                    published_at=row.published_at,
                )
                for row in rows
            ]


def _copy_novel_to_row(novel: Novel, row: NovelRow) -> None:
    row.title = novel.title
    row.author_id = str(novel.author_id)
    row.status = novel.status.value
    row.created_at = novel.created_at
    row.updated_at = novel.updated_at
    row.isbn = novel.isbn
    row.last_modified_user_id = str(novel.last_modified_user_id) if novel.last_modified_user_id else None
    row.synopsis = novel.synopsis
    row.cover_url = novel.cover_url
    row.completion_status = novel.completion_status.value
    row.author_name = novel.author_name


def _replace_classifications(session: Session, novel: Novel) -> None:
    session.execute(delete(NovelGenreRow).where(NovelGenreRow.novel_id == str(novel.id)))
    session.execute(delete(NovelTagRow).where(NovelTagRow.novel_id == str(novel.id)))
    session.add_all(
        NovelGenreRow(novel_id=str(novel.id), genre_slug=slug, display_order=index)
        for index, slug in enumerate(novel.genres, start=1)
    )
    session.add_all(
        NovelTagRow(novel_id=str(novel.id), tag=tag, display_order=index)
        for index, tag in enumerate(novel.tags, start=1)
    )


def _novels_from_rows(session: Session, rows: Sequence[NovelRow]) -> list[Novel]:
    """Map rows to novels, loading genres and tags with one query each."""
    ids = [row.id for row in rows]
    genres: dict[str, list[str]] = {novel_id: [] for novel_id in ids}
    tags: dict[str, list[str]] = {novel_id: [] for novel_id in ids}
    if ids:
        for novel_id, slug in session.execute(
            select(NovelGenreRow.novel_id, NovelGenreRow.genre_slug)
            .where(NovelGenreRow.novel_id.in_(ids))
            .order_by(NovelGenreRow.novel_id, NovelGenreRow.display_order)
        ):
            genres[novel_id].append(slug)
        for novel_id, tag in session.execute(
            select(NovelTagRow.novel_id, NovelTagRow.tag)
            .where(NovelTagRow.novel_id.in_(ids))
            .order_by(NovelTagRow.novel_id, NovelTagRow.display_order)
        ):
            tags[novel_id].append(tag)
    return [_novel_from_row(row, tuple(genres[row.id]), tuple(tags[row.id])) for row in rows]


def _novel_from_row(row: NovelRow, genres: tuple[str, ...] = (), tags: tuple[str, ...] = ()) -> Novel:
    return Novel(
        id=NovelId(row.id), title=row.title, author_id=UserId(row.author_id), status=NovelStatus(row.status),
        created_at=row.created_at, updated_at=row.updated_at, isbn=row.isbn,
        last_modified_user_id=UserId(row.last_modified_user_id) if row.last_modified_user_id else None,
        synopsis=row.synopsis or "",
        cover_url=row.cover_url,
        genres=genres,
        tags=tags,
        completion_status=CompletionStatus(row.completion_status or CompletionStatus.ONGOING.value),
        author_name=row.author_name,
    )
