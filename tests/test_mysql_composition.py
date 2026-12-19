from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
import pytest

from albedo_novels_core.domain.models import Novel, NovelId, NovelStatus, UserContext, UserId
from albedo_novels_infrastructure.composition import (
    build_mysql_http_strategies,
    configured_database_url,
)
from albedo_novels_infrastructure.http import HttpApplication, HttpRequest
from albedo_novels_infrastructure.persistence.in_memory import InMemoryContentStorage
from albedo_novels_infrastructure.persistence.sqlalchemy import (
    Base,
    SqlAlchemyNovelRepository,
    initialize_database_schema,
)


class _Authenticator:
    def __init__(self, user: UserContext) -> None:
        self._user = user

    def authenticate(self, headers: object) -> UserContext:
        return self._user


def test_configured_database_url_reads_trimmed_environment_value() -> None:
    assert configured_database_url({}) is None
    assert configured_database_url({"NOVELS_DB_URL": "   "}) is None
    assert configured_database_url({"NOVELS_DB_URL": " sqlite:///novels.db "}) == "sqlite:///novels.db"


def test_initialize_database_schema_creates_metadata_tables(tmp_path) -> None:
    database_url = f"sqlite:///{tmp_path / 'novels.db'}"

    initialize_database_schema(database_url)

    engine = create_engine(database_url)
    try:
        assert set(inspect(engine).get_table_names()) == {"chapters", "library_entries", "novels"}
    finally:
        engine.dispose()


def test_initialize_database_schema_requires_mysql_database_name() -> None:
    with pytest.raises(ValueError, match="database name"):
        initialize_database_schema("mysql+mysqlconnector://root:test_pass@localhost:3306")


def test_initialize_database_schema_creates_mysql_database_before_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements: list[str] = []
    engines: list[object] = []

    class _Connection:
        dialect = mysql.dialect()

        def exec_driver_sql(self, statement: str) -> None:
            statements.append(statement)

    class _Engine:
        def __init__(self, database: str | None) -> None:
            self.database = database

        @contextmanager
        def begin(self):
            yield _Connection()

        @contextmanager
        def connect(self):
            yield _Connection()

        def dispose(self) -> None:
            return None

    def fake_create_engine(url):
        engine = _Engine(url.database)
        engines.append(engine)
        return engine

    created_table_engines: list[object] = []
    monkeypatch.setattr("albedo_novels_infrastructure.persistence.sqlalchemy.create_engine", fake_create_engine)
    monkeypatch.setattr(
        "albedo_novels_infrastructure.persistence.sqlalchemy.Base.metadata.create_all",
        created_table_engines.append,
    )
    monkeypatch.setattr(
        "albedo_novels_infrastructure.persistence.sqlalchemy.inspect",
        lambda _connection: type(
            "_Inspector", (),
            {"get_columns": lambda _self, _table: [{"name": "status"}]},
        )(),
    )

    initialize_database_schema("mysql+mysqlconnector://root:test_pass@mysql:3306/novels")

    assert statements == ["CREATE DATABASE IF NOT EXISTS novels"]
    assert [engine.database for engine in engines] == [None, "novels"]
    assert created_table_engines == [engines[1]]


def test_initialize_database_schema_adds_safe_chapter_status_to_existing_table(tmp_path) -> None:
    database_url = f"sqlite:///{tmp_path / 'legacy.db'}"
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE chapters ("
                "id VARCHAR(255) NOT NULL PRIMARY KEY, "
                "novel_id VARCHAR(255) NOT NULL, "
                "title VARCHAR(255) NOT NULL, "
                "display_order INTEGER NOT NULL)"
            )
    finally:
        engine.dispose()

    initialize_database_schema(database_url)

    engine = create_engine(database_url)
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("chapters")}
        assert "status" in columns
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO chapters (id, novel_id, title, display_order) VALUES ('c1', 'n1', 'Opening', 1)"
            )
            status = connection.exec_driver_sql("SELECT status FROM chapters WHERE id = 'c1'").scalar_one()
        assert status == "draft"
    finally:
        engine.dispose()


def test_mysql_http_composition_persists_chapters_using_sql_novel_authorization() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    novels = SqlAlchemyNovelRepository(sessions)
    novels.save(
        Novel(
            id=NovelId("persisted-novel"),
            title="Persisted novel",
            author_id=UserId("author-1"),
            status=NovelStatus.DRAFT,
            created_at="2026-10-18T00:00:00+00:00",
            updated_at="2026-10-18T00:00:00+00:00",
        )
    )
    owner = HttpApplication(
        _Authenticator(UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))),
        build_mysql_http_strategies(sessions, content_storage=InMemoryContentStorage()),
    )

    created = owner.handle(
        HttpRequest(
            method="POST",
            path="/manuscripts/persisted-novel/chapters",
            body={"title": "Opening"},
        )
    )
    listed_after_recomposition = HttpApplication(
        _Authenticator(UserContext(UserId("author-1"), frozenset({"ROLE_EDITOR"}))),
        build_mysql_http_strategies(sessions, content_storage=InMemoryContentStorage()),
    ).handle(HttpRequest(method="GET", path="/manuscripts/persisted-novel/chapters"))
    forbidden = HttpApplication(
        _Authenticator(UserContext(UserId("reader-1"), frozenset({"ROLE_USER"}))),
        build_mysql_http_strategies(sessions, content_storage=InMemoryContentStorage()),
    ).handle(HttpRequest(method="GET", path="/manuscripts/persisted-novel/chapters"))

    assert created.status_code == 201
    assert created.body["displayOrder"] == 1
    assert listed_after_recomposition.status_code == 200
    assert listed_after_recomposition.body["items"] == [created.body]
    assert forbidden.status_code == 403


def test_mysql_http_composition_requires_s3_bucket_without_storage_override(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.delenv("NOVELS_CHAPTER_CONTENT_BUCKET", raising=False)

    with pytest.raises(ValueError, match="NOVELS_CHAPTER_CONTENT_BUCKET"):
        build_mysql_http_strategies(sessions)
