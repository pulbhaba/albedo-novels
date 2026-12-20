from __future__ import annotations

from typing import Any, Callable, Mapping
from urllib.parse import quote

import re

from albedo_novels_core.application import (
    ChapterContentUseCases,
    ChapterMetadataUseCases,
    ConflictError,
    CoverFile,
    CoverUseCases,
    CreateNovelCommand,
    ForbiddenError,
    ListNovelsQuery,
    ModerationNovelsQuery,
    ModerationUseCases,
    NotFoundError,
    NovelUseCases,
    SaveDraftCommand,
    SaveProgressCommand,
    UpdateNovelCommand,
)
from albedo_novels_core.application.use_cases import ChapterDraft, ModeratedNovel, PublishedChapter
from albedo_novels_core.domain.cover import CoverTooLargeError, UnsupportedCoverTypeError
from albedo_novels_core.domain.catalog import DEFAULT_CATALOG_SORT, MAX_CATALOG_QUERY_LENGTH, CatalogSort
from albedo_novels_core.domain.metadata import (
    ValidationError,
    parse_completion_status,
    parse_chapter_id,
    parse_cover_url,
    parse_genre_name,
    parse_genre_slugs,
    parse_isbn,
    parse_reading_position,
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
    CoverImage,
    Genre,
    GenreUsage,
    LatestChapter,
    LibraryEntry,
    LibraryNovel,
    Moderation,
    ModerationState,
    NovelDetail,
    NovelId,
    NovelStatus,
    NovelSummary,
    ReaderChapter,
    ReadingProgressView,
    UserContext,
    UserId,
    count_words,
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
            detail = self._use_cases.get_novel_detail(user, NovelId(_novel_id(request, path_params)))
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        return HttpResponse(200, novel_detail_to_dict(detail))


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
        return HttpResponse(200, {"items": [reader_chapter_to_dict(item) for item in chapters]})


Action = Callable[[HttpRequest, UserContext, Mapping[str, str]], HttpResponse]


class UseCaseStrategy:
    """Run one endpoint action and map core errors to the shared error bodies."""

    def __init__(self, action: Action) -> None:
        self._action = action

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        assert user is not None
        try:
            return self._action(request, user, path_params)
        except CoverTooLargeError as error:
            return _field_error(error, 413, "payload_too_large")
        except UnsupportedCoverTypeError as error:
            return _field_error(error, 415, "unsupported_media_type")
        except ValidationError as error:
            return _field_error(error)
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        except ForbiddenError as error:
            return _error_response(403, "forbidden", error)
        except ConflictError as error:
            return _error_response(409, "conflict", error)


def _chapter_strategies(
    content: ChapterContentUseCases | None,
    chapters: ChapterMetadataUseCases | None,
) -> dict[str, RequestStrategy]:
    actions: dict[str, Action] = {}
    if content is not None:
        def get_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            return HttpResponse(200, published_chapter_to_dict(content.get_published(user, ids.novel, ids.chapter)))

        def get_draft(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            return HttpResponse(200, chapter_draft_to_dict(content.get_draft(user, ids.novel, ids.chapter)))

        def save_draft(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            command = _save_draft_command(request.body)
            return HttpResponse(200, chapter_draft_to_dict(content.save_draft(user, ids.novel, ids.chapter, command)))

        def list_versions(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            versions = content.list_manuscript_versions(user, ids.novel, ids.chapter)
            return HttpResponse(200, {"items": [chapter_metadata_to_dict(item) for item in versions]})

        actions.update({
            "get_chapter": get_chapter,
            "get_manuscript_chapter": get_draft,
            "write_manuscript_chapter": save_draft,
            "list_manuscript_chapter_versions": list_versions,
        })
    if chapters is not None:
        def list_manuscript_chapters(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            items = chapters.list_manuscript_chapters(user, NovelId(params["novel_id"]))
            return HttpResponse(200, {"items": [manuscript_chapter_to_dict(item) for item in items]})

        def create_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            title, body = _create_chapter_fields(request.body)
            chapter = chapters.create_chapter(user, NovelId(params["novel_id"]), title, body)
            return HttpResponse(201, manuscript_chapter_to_dict(chapter))

        def rename_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            title = parse_title(_object_body(request.body).get("title"))
            return HttpResponse(200, manuscript_chapter_to_dict(chapters.rename_chapter(user, ids.novel, ids.chapter, title)))

        def delete_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            chapters.delete_chapter(user, ids.novel, ids.chapter)
            return HttpResponse(204, None)

        def reorder_chapters(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            chapter_ids = _chapter_ids(request.body)
            items = chapters.reorder_chapters(user, NovelId(params["novel_id"]), chapter_ids)
            return HttpResponse(200, {"items": [manuscript_chapter_to_dict(item) for item in items]})

        def publish_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            return HttpResponse(200, manuscript_chapter_to_dict(chapters.publish_chapter(user, ids.novel, ids.chapter)))

        def unpublish_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
            ids = ChapterIds.from_params(params)
            return HttpResponse(200, manuscript_chapter_to_dict(chapters.unpublish_chapter(user, ids.novel, ids.chapter)))

        actions.update({
            "list_manuscript_chapters": list_manuscript_chapters,
            "create_manuscript_chapter": create_chapter,
            "rename_manuscript_chapter": rename_chapter,
            "delete_manuscript_chapter": delete_chapter,
            "reorder_manuscript_chapters": reorder_chapters,
            "publish_chapter": publish_chapter,
            "unpublish_chapter": unpublish_chapter,
        })
    strategies: dict[str, RequestStrategy] = {name: UseCaseStrategy(action) for name, action in actions.items()}
    if chapters is not None:
        strategies["list_chapters"] = ListChaptersStrategy(chapters)
    return strategies


class ChapterIds:
    def __init__(self, novel: NovelId, chapter: ChapterId) -> None:
        self.novel = novel
        self.chapter = chapter

    @classmethod
    def from_params(cls, path_params: Mapping[str, str]) -> ChapterIds:
        return cls(NovelId(path_params["novel_id"]), ChapterId(path_params["chapter_id"]))


def _moderation_strategies(moderation: ModerationUseCases) -> dict[str, RequestStrategy]:
    """Administration routes. The role is checked before the request is validated."""

    def list_novels(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        moderation.authorize(user)
        page = moderation.list_novels(user, _moderation_query(request.query))
        return HttpResponse(
            200,
            {
                "items": [moderated_novel_to_dict(item) for item in page.items],
                "total": page.total,
                "limit": page.limit,
                "offset": page.offset,
            },
        )

    def get_novel(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        detail = moderation.get_novel(user, NovelId(params["novel_id"]))
        return HttpResponse(200, moderated_novel_detail_to_dict(detail))

    def get_chapter(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        ids = ChapterIds.from_params(params)
        return HttpResponse(200, published_chapter_to_dict(moderation.get_chapter(user, ids.novel, ids.chapter)))

    def take_down(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        moderation.authorize(user)
        reason = _object_body(request.body).get("reason")
        return HttpResponse(200, moderated_novel_to_dict(moderation.take_down(user, NovelId(params["novel_id"]), reason)))

    def restore(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        return HttpResponse(200, moderated_novel_to_dict(moderation.restore(user, NovelId(params["novel_id"]))))

    def list_genres(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        return HttpResponse(200, {"items": [genre_usage_to_dict(item) for item in moderation.list_genres(user)]})

    def create_genre(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        moderation.authorize(user)
        fields = _object_body(request.body)
        return HttpResponse(201, genre_usage_to_dict(moderation.create_genre(user, fields.get("slug"), fields.get("name"))))

    def update_genre(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        moderation.authorize(user)
        name, retired = _genre_update_fields(request.body)
        return HttpResponse(200, genre_usage_to_dict(moderation.update_genre(user, params["slug"], name, retired)))

    actions: dict[str, Action] = {
        "moderation_list_novels": list_novels,
        "moderation_get_novel": get_novel,
        "moderation_get_chapter": get_chapter,
        "moderation_take_down": take_down,
        "moderation_restore": restore,
        "moderation_list_genres": list_genres,
        "moderation_create_genre": create_genre,
        "moderation_update_genre": update_genre,
    }
    return {name: UseCaseStrategy(action) for name, action in actions.items()}


# Headers on every cover image response: the bytes are only ever an image.
_IMAGE_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "cross-origin",
}
PUBLIC_COVER_CACHE_CONTROL = "public, max-age=31536000, immutable"
PRIVATE_COVER_CACHE_CONTROL = "private, no-cache"


def _image_response(file: CoverFile, cache_control: str) -> HttpResponse:
    return HttpResponse(
        200,
        None,
        {"Content-Type": file.cover.media_type, "Cache-Control": cache_control, **_IMAGE_SECURITY_HEADERS},
        content=file.data,
    )


class PublicCoverStrategy:
    """The only unauthenticated data route: the current cover of a publicly visible novel.

    Drafts, taken-down novels, replaced covers, and malformed names are all
    the same 404, so the route reveals nothing about unpublished work.
    """

    def __init__(self, covers: CoverUseCases) -> None:
        self._covers = covers

    def handle(self, request: HttpRequest, user: UserContext | None, path_params: Mapping[str, str]) -> HttpResponse:
        try:
            file = self._covers.get_public(NovelId(path_params["novel_id"]), path_params["file_name"])
        except NotFoundError as error:
            return _error_response(404, "not_found", error)
        return _image_response(file, PUBLIC_COVER_CACHE_CONTROL)


def _cover_strategies(covers: CoverUseCases) -> dict[str, RequestStrategy]:
    def get_cover(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        return _image_response(covers.get_own(user, NovelId(params["novel_id"])), PRIVATE_COVER_CACHE_CONTROL)

    def upload_cover(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        summary = covers.upload(
            user, NovelId(params["novel_id"]), request.header("Content-Type"), request.raw_body or b""
        )
        return HttpResponse(200, manuscript_to_dict(summary))

    def remove_cover(request: HttpRequest, user: UserContext, params: Mapping[str, str]) -> HttpResponse:
        covers.remove(user, NovelId(params["novel_id"]))
        return HttpResponse(204, None)

    return {
        "get_public_cover": PublicCoverStrategy(covers),
        "get_manuscript_cover": UseCaseStrategy(get_cover),
        "upload_manuscript_cover": UseCaseStrategy(upload_cover),
        "remove_manuscript_cover": UseCaseStrategy(remove_cover),
    }


def build_strategies(
    use_cases: NovelUseCases,
    content_use_cases: ChapterContentUseCases | None = None,
    chapter_use_cases: ChapterMetadataUseCases | None = None,
    moderation_use_cases: ModerationUseCases | None = None,
    cover_use_cases: CoverUseCases | None = None,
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
    strategies["delete_manuscript"] = UseCaseStrategy(
        lambda request, user, params: _deleted(use_cases.delete_manuscript(user, NovelId(params["novel_id"])))
    )
    strategies["get_progress"] = UseCaseStrategy(
        lambda request, user, params: _progress_response(use_cases.get_progress(user, NovelId(params["novel_id"])))
    )
    strategies["save_progress"] = UseCaseStrategy(
        lambda request, user, params: HttpResponse(
            200,
            progress_to_dict(use_cases.save_progress(user, NovelId(params["novel_id"]), _save_progress_command(request.body))),
        )
    )
    strategies.update(_chapter_strategies(content_use_cases, chapter_use_cases))
    if moderation_use_cases is not None:
        strategies.update(_moderation_strategies(moderation_use_cases))
    if cover_use_cases is not None:
        strategies.update(_cover_strategies(cover_use_cases))
    return strategies


def _error_response(status: int, error_name: str, error: Exception) -> HttpResponse:
    return HttpResponse(status, {"error": error_name, "message": str(error)})


def _deleted(_: None) -> HttpResponse:
    return HttpResponse(204, None)


def _field_error(error: ValidationError, status: int = 400, error_name: str = "validation_error") -> HttpResponse:
    return HttpResponse(status, {"error": error_name, "message": str(error), "field": error.field})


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
        "coverImageUrl": cover_image_url(novel.id, novel.cover_image),
        "genres": list(novel.genres),
        "tags": list(novel.tags),
        "completionStatus": novel.completion_status.value,
        "publishedChapterCount": summary.stats.published_chapter_count,
        "latestChapterPublishedAt": summary.stats.latest_chapter_published_at,
        "favoriteCount": summary.stats.favorite_count,
    }


def cover_image_url(novel_id: NovelId, cover: CoverImage | None) -> str | None:
    """The public, immutable path of an uploaded cover, relative to the service root."""
    if cover is None:
        return None
    return f"/covers/{quote(str(novel_id), safe='')}/{cover.file_name}"


def manuscript_to_dict(summary: NovelSummary) -> dict[str, Any]:
    """The author's view: the reader view plus draft chapter figures and any takedown."""
    return {
        **novel_to_dict(summary),
        "chapterCount": summary.stats.chapter_count,
        "draftChapterCount": summary.stats.draft_chapter_count,
        "moderation": author_moderation_to_dict(summary.novel.moderation),
    }


def author_moderation_to_dict(moderation: Moderation) -> dict[str, Any] | None:
    """What the author sees: the takedown and its reason, without the administrator's identity."""
    if not moderation.is_taken_down:
        return None
    return {"state": moderation.state.value, "reason": moderation.reason, "at": moderation.at}


def moderation_to_dict(moderation: Moderation) -> dict[str, Any]:
    """The administrators' view of the latest decision; ``by`` is the acting administrator's subject."""
    return {
        "state": moderation.state.value,
        "reason": moderation.reason,
        "at": moderation.at,
        "by": moderation.actor_id,
    }


def moderated_novel_to_dict(summary: NovelSummary) -> dict[str, Any]:
    """A novel in the administrators' list: reader metadata and published figures plus moderation."""
    return {**novel_to_dict(summary), "moderation": moderation_to_dict(summary.novel.moderation)}


def moderated_novel_detail_to_dict(detail: ModeratedNovel) -> dict[str, Any]:
    """The list item plus the published chapters (no drafts, no bodies)."""
    return {
        **moderated_novel_to_dict(detail.summary),
        "chapters": [
            {
                "number": item.number,
                "chapterId": item.chapter_id,
                "title": item.chapter.title,
                "publishedAt": item.chapter.published_at,
                "lastPublishedAt": item.chapter.last_published_at,
            }
            for item in detail.chapters
        ],
    }


def genre_to_dict(genre: Genre) -> dict[str, Any]:
    return {"slug": genre.slug, "name": genre.name}


def genre_usage_to_dict(item: GenreUsage) -> dict[str, Any]:
    """An administrator's genre row: the genre, whether it is retired, and how many novels use it."""
    return {**genre_to_dict(item.genre), "retired": item.genre.retired, "novelCount": item.novel_count}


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


def _moderation_query(query: Mapping[str, object]) -> ModerationNovelsQuery:
    """Strictly parse the administrators' novel list parameters; any invalid value is a 400."""
    text = _query_text(query, "q")
    if text is not None and len(text) > MAX_CATALOG_QUERY_LENGTH:
        raise ValidationError("q", f"q must be {MAX_CATALOG_QUERY_LENGTH} characters or fewer.")
    state_value = _query_text(query, "state")
    try:
        state = ModerationState(state_value) if state_value is not None else None
    except ValueError:
        allowed = ", ".join(item.value for item in ModerationState)
        raise ValidationError("state", f"state must be one of: {allowed}.") from None
    return ModerationNovelsQuery(
        text=text,
        state=state,
        limit=_query_int(query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
        offset=_query_int(query, "offset", 0, 0, MAX_OFFSET),
    )


_GENRE_UPDATE_FIELDS = ("name", "retired")


def _genre_update_fields(body: object) -> tuple[str | None, bool | None]:
    """``name`` and ``retired`` are optional, but at least one is required; the slug never changes."""
    fields = _object_body(body)
    if "slug" in fields:
        raise ValidationError("slug", "slug cannot be changed; create a new genre instead.")
    if not any(field in fields for field in _GENRE_UPDATE_FIELDS):
        raise ValidationError("body", "At least one of name, retired must be provided.")
    name = parse_genre_name(fields["name"]) if "name" in fields else None
    retired = fields.get("retired")
    if "retired" in fields and not isinstance(retired, bool):
        raise ValidationError("retired", "retired must be true or false.")
    return name, retired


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
    """A library item: the reader view of the novel plus the reader's place in it."""
    return {
        "novel": novel_to_dict(item.summary),
        "favoritedAt": item.favorited_at,
        "progress": progress_to_dict(item.reading.progress),
        "latestChapter": latest_chapter_to_dict(item.reading.latest_chapter),
        "unreadChapterCount": item.reading.unread_chapter_count,
    }


def novel_detail_to_dict(detail: NovelDetail) -> dict[str, Any]:
    """The reader view of one novel plus the caller's library membership and progress."""
    return {
        **novel_to_dict(detail.summary),
        "inLibrary": detail.in_library,
        "progress": progress_to_dict(detail.progress),
    }


def _progress_response(view: ReadingProgressView | None) -> HttpResponse:
    """``200`` with the reader's progress, or ``204`` with no body before the first read."""
    return HttpResponse(204, None) if view is None else HttpResponse(200, progress_to_dict(view))


def progress_to_dict(view: ReadingProgressView | None) -> dict[str, Any] | None:
    if view is None:
        return None
    return {
        "novelId": view.progress.novel_id,
        "chapterId": view.progress.chapter_id,
        "chapterNumber": view.chapter_number,
        "position": view.progress.position,
        "updatedAt": view.progress.updated_at,
    }


def latest_chapter_to_dict(chapter: LatestChapter | None) -> dict[str, Any] | None:
    if chapter is None:
        return None
    return {
        "chapterId": chapter.chapter_id,
        "number": chapter.number,
        "title": chapter.title,
        "publishedAt": chapter.published_at,
    }


def chapter_to_dict(chapter: Chapter) -> dict[str, Any]:
    """Chapter fields shared by the reader list and the author's chapter model."""
    return {
        "novelId": chapter.novel_id,
        "chapterId": chapter.chapter_id,
        "title": chapter.title,
        "displayOrder": chapter.display_order,
        "status": chapter.status.value,
    }


def reader_chapter_to_dict(item: ReaderChapter) -> dict[str, Any]:
    """The reader's chapter list item; ``number`` counts published chapters only."""
    chapter = item.chapter
    return {
        **chapter_to_dict(chapter),
        "number": item.number,
        "publishedAt": chapter.published_at,
        "lastPublishedAt": chapter.last_published_at,
        "wordCount": item.word_count,
    }


def manuscript_chapter_to_dict(chapter: Chapter) -> dict[str, Any]:
    """The author's chapter model."""
    return {
        **chapter_to_dict(chapter),
        "createdAt": chapter.created_at,
        "updatedAt": chapter.updated_at,
        "publishedAt": chapter.published_at,
        "lastPublishedAt": chapter.last_published_at,
        "wordCount": chapter.word_count,
        "hasUnpublishedChanges": chapter.has_unpublished_changes,
        "publishedVersion": chapter.visible_published_version,
        "latestVersion": chapter.latest_version or 0,
    }


def chapter_draft_to_dict(draft: ChapterDraft) -> dict[str, Any]:
    """The working draft: the chapter model plus the latest body and its version."""
    return {
        **manuscript_chapter_to_dict(draft.chapter),
        "version": draft.chapter.latest_version or 0,
        "body": draft.body,
    }


def published_chapter_to_dict(published: PublishedChapter) -> dict[str, Any]:
    """What readers get: the published body and navigation among published chapters."""
    chapter = published.chapter
    return {
        "novelId": chapter.novel_id,
        "novelTitle": published.novel_title,
        "chapterId": chapter.chapter_id,
        "title": chapter.title,
        "displayOrder": chapter.display_order,
        "number": published.number,
        "totalPublishedChapters": published.total_published_chapters,
        "previousChapterId": published.previous_chapter_id,
        "nextChapterId": published.next_chapter_id,
        "version": published.content.version,
        "publishedAt": chapter.published_at,
        "lastPublishedAt": chapter.last_published_at,
        "wordCount": count_words(published.content.body),
        "body": published.content.body,
    }


def chapter_metadata_to_dict(content: ChapterContentMetadata) -> dict[str, Any]:
    return {
        "novelId": content.novel_id,
        "chapterId": content.chapter_id,
        "version": content.version,
        "createdAt": content.created_at,
        "updatedAt": content.saved_at,
        "createdBy": content.created_by,
    }


# Upper bound for one chapter body, well inside API Gateway and Lambda limits.
MAX_CHAPTER_BODY_LENGTH = 500_000


def _object_body(body: object) -> Mapping[str, object]:
    if not isinstance(body, Mapping):
        raise ValidationError("body", "Request body must be a JSON object.")
    return body


def _chapter_body_text(value: object) -> str:
    if not isinstance(value, str):
        raise ValidationError("body", "body must be a string; it may be empty.")
    if len(value) > MAX_CHAPTER_BODY_LENGTH:
        raise ValidationError("body", f"body must be {MAX_CHAPTER_BODY_LENGTH} characters or fewer.")
    return value


def _create_chapter_fields(body: object) -> tuple[str | None, str]:
    """``title`` and ``body`` are optional; an absent request body is allowed."""
    fields = _object_body(body) if body is not None else {}
    title = parse_title(fields["title"]) if "title" in fields else None
    text = _chapter_body_text(fields["body"]) if "body" in fields else ""
    return title, text


def _save_draft_command(body: object) -> SaveDraftCommand:
    fields = _object_body(body)
    if "body" not in fields:
        raise ValidationError("body", "body is required; send an empty string for an empty draft.")
    base = fields.get("baseUpdatedAt")
    if base is not None and not isinstance(base, str):
        raise ValidationError("baseUpdatedAt", "baseUpdatedAt must be the chapter's updatedAt string.")
    return SaveDraftCommand(
        body=_chapter_body_text(fields["body"]),
        title=parse_title(fields["title"]) if "title" in fields else None,
        base_updated_at=base,
    )


def _save_progress_command(body: object) -> SaveProgressCommand:
    fields = _object_body(body)
    return SaveProgressCommand(
        chapter_id=parse_chapter_id(fields.get("chapterId")),
        position=parse_reading_position(fields.get("position")),
    )


def _chapter_ids(body: object) -> list[str]:
    value = _object_body(body).get("chapterIds")
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValidationError("chapterIds", "chapterIds must be a list of chapter IDs.")
    return list(value)
