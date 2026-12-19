from __future__ import annotations

from typing import Any, Mapping

import re

from albedo_novels_core.application import (
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    ConflictError,
    CreateNovelCommand,
    ForbiddenError,
    ListNovelsQuery,
    NotFoundError,
    NovelUseCases,
    UpdateNovelCommand,
)
from albedo_novels_core.domain.catalog import DEFAULT_CATALOG_SORT, MAX_CATALOG_QUERY_LENGTH, CatalogSort
from albedo_novels_core.domain.metadata import (
    ValidationError,
    parse_completion_status,
    parse_cover_url,
    parse_genre_slugs,
    parse_isbn,
    parse_synopsis,
    parse_tags,
    parse_title,
)
from albedo_novels_core.domain.models import (
    Chapter,
    ChapterContent,
    ChapterContentMetadata,
    ChapterId,
    CompletionStatus,
    Genre,
    LibraryEntry,
    LibraryNovel,
    NovelId,
    NovelStatus,
    NovelSummary,
    UserContext,
    UserId,
)

from .application import DEFAULT_LIMIT, MAX_LIMIT, HttpRequest, HttpResponse, RequestStrategy


class HealthStrategy:
    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        return HttpResponse(200, {"status": "ok", "service": "albedo-novel-service"})


class ListNovelsStrategy:
    """The public catalog: search, filter, sort, and page published novels."""

    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            query = _catalog_query(request.query)
            page = self._use_cases.list_novels(user, query)
        except ValidationError as error:
            return _field_error(error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(
            200,
            {
                "items": [novel_to_dict(item) for item in page.items],
                "total": page.total,
                "limit": page.limit,
                "offset": page.offset,
            },
        )


class ListGenresStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        return HttpResponse(200, {"items": [genre_to_dict(genre) for genre in self._use_cases.list_genres(user)]})


class ListManuscriptsStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        limit = _coerce_int(request.query.get("limit"), DEFAULT_LIMIT, maximum=MAX_LIMIT)
        offset = _coerce_int(request.query.get("offset"), 0, minimum=0, maximum=MAX_OFFSET)
        try:
            page = self._use_cases.list_manuscripts(user, ListNovelsQuery(limit=limit, offset=offset))
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(
            200,
            {
                "items": [manuscript_to_dict(item) for item in page.items],
                "total": page.total,
                "limit": page.limit,
                "offset": page.offset,
            },
        )


class CreateNovelStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        if not isinstance(request.body, Mapping):
            return _field_error(ValidationError("body", "Request body must be a JSON object."))
        try:
            command = _create_novel_command(request.body, user.user_id)
            summary = self._use_cases.create_novel(user, command)
        except ValidationError as error:
            return _field_error(error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        except ConflictError as error:
            return _error_response(409, "conflict", error)
        return HttpResponse(201, manuscript_to_dict(summary))


class GetNovelStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            summary = self._use_cases.get_novel(user, NovelId(_novel_id(request, path_params)))
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, novel_to_dict(summary))


class GetManuscriptStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            summary = self._use_cases.get_manuscript(user, NovelId(_novel_id(request, path_params)))
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, manuscript_to_dict(summary))


class UpdateManuscriptStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        if not isinstance(request.body, Mapping):
            return _field_error(ValidationError("body", "Request body must be a JSON object."))
        try:
            command = _update_novel_command(request.body)
            summary = self._use_cases.update_manuscript(user, NovelId(_novel_id(request, path_params)), command)
        except ValidationError as error:
            return _field_error(error)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        except ConflictError as error:
            return _error_response(409, "conflict", error)
        return HttpResponse(200, manuscript_to_dict(summary))


class AddFavoriteStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            entry = self._use_cases.add_favorite(user, NovelId(_novel_id(request, path_params)))
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, library_entry_to_dict(entry))


class RemoveFavoriteStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            self._use_cases.remove_favorite(user, NovelId(_novel_id(request, path_params)))
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(204, None)


class ListLibraryStrategy:
    def __init__(self, use_cases: NovelUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            items = self._use_cases.list_library(user)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, {"items": [library_novel_to_dict(item) for item in items]})


class GetChapterStrategy:
    def __init__(self, use_cases: ChapterContentUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            ids = ChapterIds.from_params(path_params)
            content = self._use_cases.get_latest(user, ids.novel, ids.chapter)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, chapter_content_to_dict(content))


class GetManuscriptChapterStrategy:
    def __init__(self, use_cases: ChapterContentUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            ids = ChapterIds.from_params(path_params)
            content = self._use_cases.get_manuscript_latest(user, ids.novel, ids.chapter)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, chapter_content_to_dict(content))


class ListChaptersStrategy:
    def __init__(self, use_cases: ChapterMetadataUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        novel_id = NovelId(path_params["novel_id"])
        try:
            chapters = self._use_cases.list_chapters(user, novel_id)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, {"items": [chapter_to_dict(item) for item in chapters]})


class ListManuscriptChaptersStrategy:
    def __init__(self, use_cases: ChapterMetadataUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            chapters = self._use_cases.list_manuscript_chapters(user, NovelId(path_params["novel_id"]))
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, {"items": [chapter_to_dict(item) for item in chapters]})


class CreateChapterStrategy:
    def __init__(self, use_cases: ChapterMetadataUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        title, error = _chapter_title(request.body)
        if error is not None:
            return _validation_error(error)
        assert title is not None
        assert user is not None
        try:
            chapter = self._use_cases.create_chapter(user, NovelId(path_params["novel_id"]), title)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(201, chapter_to_dict(chapter))


class ListChapterVersionsStrategy:
    def __init__(self, use_cases: ChapterContentUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        ids = ChapterIds.from_params(path_params)
        try:
            versions = self._use_cases.list_versions(user, ids.novel, ids.chapter)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, {"items": [chapter_metadata_to_dict(item) for item in versions]})


class ListManuscriptChapterVersionsStrategy:
    def __init__(self, use_cases: ChapterContentUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        ids = ChapterIds.from_params(path_params)
        try:
            versions = self._use_cases.list_manuscript_versions(user, ids.novel, ids.chapter)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, {"items": [chapter_metadata_to_dict(item) for item in versions]})


class WriteChapterStrategy:
    def __init__(self, use_cases: ChapterContentUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        body, error = _chapter_body(request.body)
        if error is not None:
            return _validation_error(error)
        assert body is not None
        assert user is not None
        ids = ChapterIds.from_params(path_params)
        try:
            content = self._use_cases.write(user, ids.novel, ids.chapter, body)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(201, chapter_content_to_dict(content))


class PublishChapterStrategy:
    def __init__(self, use_cases: ChapterMetadataUseCases) -> None:
        self._use_cases = use_cases

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        ids = ChapterIds.from_params(path_params)
        try:
            chapter = self._use_cases.publish_chapter(user, ids.novel, ids.chapter)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        except ConflictError as error:
            return _error_response(409, "conflict", error)
        return HttpResponse(200, chapter_to_dict(chapter))


class ChapterIds:
    def __init__(self, novel: NovelId, chapter: ChapterId) -> None:
        self.novel = novel
        self.chapter = chapter

    @classmethod
    def from_params(cls, path_params: Mapping[str, str]) -> ChapterIds:
        return cls(NovelId(path_params["novel_id"]), ChapterId(path_params["chapter_id"]))


def build_strategies(
    use_cases: NovelUseCases,
    content_use_cases: ChapterContentUseCases | None = None,
    chapter_use_cases: ChapterMetadataUseCases | None = None,
) -> dict[str, RequestStrategy]:
    strategies: dict[str, RequestStrategy] = {
        "health": HealthStrategy(),
        "list_novels": ListNovelsStrategy(use_cases),
        "list_genres": ListGenresStrategy(use_cases),
        "get_novel": GetNovelStrategy(use_cases),
        "list_manuscripts": ListManuscriptsStrategy(use_cases),
        "create_manuscript": CreateNovelStrategy(use_cases),
        "get_manuscript": GetManuscriptStrategy(use_cases),
        "update_manuscript": UpdateManuscriptStrategy(use_cases),
        "list_library": ListLibraryStrategy(use_cases),
        "add_favorite": AddFavoriteStrategy(use_cases),
        "remove_favorite": RemoveFavoriteStrategy(use_cases),
    }
    if content_use_cases is not None:
        strategies.update(
            {
                "get_chapter": GetChapterStrategy(content_use_cases),
                "list_chapter_versions": ListChapterVersionsStrategy(content_use_cases),
                "get_manuscript_chapter": GetManuscriptChapterStrategy(content_use_cases),
                "list_manuscript_chapter_versions": ListManuscriptChapterVersionsStrategy(content_use_cases),
                "write_manuscript_chapter": WriteChapterStrategy(content_use_cases),
            }
        )
    if chapter_use_cases is not None:
        strategies.update(
            {
                "list_chapters": ListChaptersStrategy(chapter_use_cases),
                "list_manuscript_chapters": ListManuscriptChaptersStrategy(chapter_use_cases),
                "create_manuscript_chapter": CreateChapterStrategy(chapter_use_cases),
                "publish_chapter": PublishChapterStrategy(chapter_use_cases),
            }
        )
    return strategies


def _error_response(status: int, error_name: str, error: Exception) -> HttpResponse:
    return HttpResponse(status, {"error": error_name, "message": str(error)})


def _validation_error(message: str) -> HttpResponse:
    return HttpResponse(400, {"error": "validation_error", "message": message})


def _field_error(error: ValidationError) -> HttpResponse:
    return HttpResponse(400, {"error": "validation_error", "message": str(error), "field": error.field})


def _novel_id(request: HttpRequest, path_params: Mapping[str, str]) -> str:
    return path_params.get("novel_id") or request.path.rsplit("/", 1)[-1]


def _coerce_int(value: object, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return default
    if minimum is not None and parsed < minimum:
        return minimum
    if maximum is not None and parsed > maximum:
        return maximum
    return parsed


def novel_to_dict(summary: NovelSummary) -> dict[str, Any]:
    """The reader view of a novel, with figures derived from published chapters."""
    novel = summary.novel
    return {
        "id": novel.id,
        "title": novel.title,
        "authorId": novel.author_id,
        "authorName": novel.display_author_name,
        "isbn": novel.isbn,
        "status": novel.status.value if isinstance(novel.status, NovelStatus) else str(novel.status),
        "createdAt": novel.created_at,
        "updatedAt": novel.updated_at,
        "synopsis": novel.synopsis,
        "coverUrl": novel.cover_url,
        "genres": list(novel.genres),
        "tags": list(novel.tags),
        "completionStatus": novel.completion_status.value,
        "publishedChapterCount": summary.stats.published_chapter_count,
        "latestChapterPublishedAt": summary.stats.latest_chapter_published_at,
        "favoriteCount": summary.stats.favorite_count,
    }


def manuscript_to_dict(summary: NovelSummary) -> dict[str, Any]:
    """The author's view: the reader view plus draft chapter figures."""
    return {
        **novel_to_dict(summary),
        "chapterCount": summary.stats.chapter_count,
        "draftChapterCount": summary.stats.draft_chapter_count,
    }


def genre_to_dict(genre: Genre) -> dict[str, Any]:
    return {"slug": genre.slug, "name": genre.name}


_INTEGER = re.compile(r"[+-]?\d{1,18}")
# Deepest page a listing serves; larger offsets are a client error, not a 500.
MAX_OFFSET = 100_000


def _query_int(query: Mapping[str, object], name: str, default: int, minimum: int, maximum: int | None = None) -> int:
    raw = query.get(name)
    if raw is None or raw == "":
        return default
    value = str(raw).strip()
    bounds = f"between {minimum} and {maximum}" if maximum is not None else f"{minimum} or greater"
    if not _INTEGER.fullmatch(value):
        raise ValidationError(name, f"{name} must be an integer {bounds}.")
    parsed = int(value)
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise ValidationError(name, f"{name} must be an integer {bounds}.")
    return parsed


def _query_text(query: Mapping[str, object], name: str) -> str | None:
    raw = query.get(name)
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def _catalog_query(query: Mapping[str, object]) -> ListNovelsQuery:
    """Strictly parse catalog query parameters; any invalid value is a 400."""
    text = _query_text(query, "q")
    if text is not None and len(text) > MAX_CATALOG_QUERY_LENGTH:
        raise ValidationError("q", f"q must be {MAX_CATALOG_QUERY_LENGTH} characters or fewer.")
    genre = _query_text(query, "genre")
    status_value = _query_text(query, "status")
    status = parse_completion_status(status_value, "status") if status_value is not None else None
    sort_value = _query_text(query, "sort")
    try:
        sort = CatalogSort(sort_value) if sort_value is not None else DEFAULT_CATALOG_SORT
    except ValueError:
        allowed = ", ".join(item.value for item in CatalogSort)
        raise ValidationError("sort", f"sort must be one of: {allowed}.") from None
    return ListNovelsQuery(
        limit=_query_int(query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
        offset=_query_int(query, "offset", 0, 0, MAX_OFFSET),
        text=text,
        genre=genre.lower() if genre is not None else None,
        completion_status=status,
        sort=sort,
    )


def _create_novel_command(body: Mapping[str, object], author_id: UserId) -> CreateNovelCommand:
    completion = body.get("completionStatus")
    return CreateNovelCommand(
        title=parse_title(body.get("title")),
        author_id=author_id,
        isbn=parse_isbn(body.get("isbn")),
        synopsis=parse_synopsis(body.get("synopsis")),
        cover_url=parse_cover_url(body.get("coverUrl")),
        genres=parse_genre_slugs(body.get("genres")),
        tags=parse_tags(body.get("tags")),
        completion_status=parse_completion_status(completion) if completion is not None else CompletionStatus.ONGOING,
    )


_UPDATABLE_FIELDS = ("title", "isbn", "synopsis", "coverUrl", "genres", "tags", "completionStatus")


def _update_novel_command(body: Mapping[str, object]) -> UpdateNovelCommand:
    """Fields present in the body are changed; absent fields are kept."""
    if "status" in body:
        raise ValidationError("status", "status cannot be changed; publishing a chapter publishes the novel.")
    if not any(field in body for field in _UPDATABLE_FIELDS):
        raise ValidationError("body", f"At least one of {', '.join(_UPDATABLE_FIELDS)} must be provided.")
    return UpdateNovelCommand(
        title=parse_title(body.get("title")) if "title" in body else None,
        isbn=parse_isbn(body.get("isbn")),
        update_isbn="isbn" in body,
        synopsis=parse_synopsis(body.get("synopsis")) if "synopsis" in body else None,
        cover_url=parse_cover_url(body.get("coverUrl")),
        update_cover_url="coverUrl" in body,
        genres=parse_genre_slugs(body.get("genres")) if "genres" in body else None,
        tags=parse_tags(body.get("tags")) if "tags" in body else None,
        completion_status=parse_completion_status(body.get("completionStatus")) if "completionStatus" in body else None,
    )


def library_entry_to_dict(entry: LibraryEntry) -> dict[str, Any]:
    return {"novelId": entry.novel_id, "createdAt": entry.created_at}


def library_novel_to_dict(item: LibraryNovel) -> dict[str, Any]:
    return {"novel": novel_to_dict(item.summary), "favoritedAt": item.favorited_at}


def chapter_content_to_dict(content: ChapterContent) -> dict[str, Any]:
    return {**chapter_metadata_to_dict(content.metadata()), "body": content.body}


def chapter_to_dict(chapter: Chapter) -> dict[str, Any]:
    return {
        "novelId": chapter.novel_id,
        "chapterId": chapter.chapter_id,
        "title": chapter.title,
        "displayOrder": chapter.display_order,
        "status": chapter.status.value,
    }


def chapter_metadata_to_dict(content: ChapterContentMetadata) -> dict[str, Any]:
    return {
        "novelId": content.novel_id,
        "chapterId": content.chapter_id,
        "version": content.version,
        "createdAt": content.created_at,
        "createdBy": content.created_by,
    }


def _chapter_body(body: object) -> tuple[str | None, str | None]:
    if not isinstance(body, Mapping):
        return None, "Request body must be a JSON object."
    content = body.get("body")
    if not isinstance(content, str) or not content:
        return None, "body is required and must be a non-empty string."
    return content, None


def _chapter_title(body: object) -> tuple[str | None, str | None]:
    if not isinstance(body, Mapping):
        return None, "Request body must be a JSON object."
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        return None, "title is required and must be a non-empty string."
    if len(title) > 255:
        return None, "title must be 255 characters or fewer."
    return title, None
