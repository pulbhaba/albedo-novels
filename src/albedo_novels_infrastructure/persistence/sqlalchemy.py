"""SQLAlchemy persistence adapters for novel metadata and favorites."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, create_engine, delete, func, inspect, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from albedo_novels_core.application.use_cases import DuplicateIsbnError
from albedo_novels_core.domain.models import Chapter, ChapterId, ChapterStatus, LibraryEntry, Novel, NovelId, NovelStatus, UserId, normalize_isbn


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
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=ChapterStatus.DRAFT.value)


SessionFactory = Callable[[], Session]


def initialize_database_schema(database_url: str) -> None:
    """Create the configured MySQL database and ensure the novels tables exist."""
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
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            chapter_columns = {column["name"] for column in inspect(connection).get_columns("chapters")}
            if "status" not in chapter_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE chapters ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'draft'"
                )
                connection.commit()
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
            try:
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
            return _novel_from_row(row) if row else None

    def list_published(self) -> list[Novel]:
        return self._list(NovelRow.status == NovelStatus.PUBLISHED.value)

    def list_by_author(self, author_id: UserId) -> list[Novel]:
        return self._list(NovelRow.author_id == str(author_id))

    def list_all(self, limit: int, offset: int) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).order_by(NovelRow.created_at.desc(), NovelRow.id.asc()).limit(limit).offset(offset)).all()
            return [_novel_from_row(row) for row in rows]

    def count_all(self) -> int:
        with self._session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(NovelRow)) or 0)

    def _list(self, *criteria: Any) -> list[Novel]:
        with self._session_factory() as session:
            rows = session.scalars(select(NovelRow).where(*criteria).order_by(NovelRow.created_at.desc(), NovelRow.id.asc())).all()
            return [_novel_from_row(row) for row in rows]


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


def _novel_from_row(row: NovelRow) -> Novel:
    return Novel(
        id=NovelId(row.id), title=row.title, author_id=UserId(row.author_id), status=NovelStatus(row.status),
        created_at=row.created_at, updated_at=row.updated_at, isbn=row.isbn,
        last_modified_user_id=UserId(row.last_modified_user_id) if row.last_modified_user_id else None,
    )
