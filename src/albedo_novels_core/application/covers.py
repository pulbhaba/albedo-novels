"""Upload, remove, and serve novel cover images."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib

from albedo_novels_core.application.errors import NotFoundError
from albedo_novels_core.application.ports import (
    CoverImageStoragePort,
    ImageCodec,
    NovelQueries,
    NovelRepository,
    UnitOfWork,
)
from albedo_novels_core.domain.cover import (
    cover_from_file_name,
    parse_cover_media_type,
    require_cover_dimensions,
    require_cover_size,
    require_matching_format,
)
from albedo_novels_core.domain.models import CoverImage, Novel, NovelId, NovelStats, NovelSummary, UserContext
from albedo_novels_core.application.use_cases import NoTransaction, _require_editor, _require_writer


@dataclass(frozen=True)
class CoverFile:
    """A stored cover and its bytes, ready to be sent."""

    cover: CoverImage
    data: bytes


class CoverUseCases:
    """Covers are managed by the novel's author and served publicly only while the novel is visible.

    A new upload is stored under its content hash before the novel row points
    at it; the previous object is deleted afterwards. A failure in between
    leaves only an unreachable object behind, never a novel pointing at a
    missing image.
    """

    def __init__(
        self,
        novels: NovelRepository,
        covers: CoverImageStoragePort,
        codec: ImageCodec,
        queries: NovelQueries,
        uow: UnitOfWork | None = None,
    ) -> None:
        self._novels = novels
        self._covers = covers
        self._codec = codec
        self._queries = queries
        self._uow = uow if uow is not None else NoTransaction()

    def upload(self, user: UserContext, novel_id: NovelId, content_type: object, data: bytes) -> NovelSummary:
        """Validate, re-encode, and store a cover for an owned manuscript; return the manuscript."""
        _require_writer(self._novels, user)
        self._owned(user, novel_id)
        media_type = parse_cover_media_type(content_type)
        require_cover_size(data)
        require_matching_format(data, media_type)
        width, height = self._codec.dimensions(data, media_type)
        require_cover_dimensions(width, height)
        encoded = self._codec.reencode(data, media_type)
        cover = CoverImage(hashlib.sha256(encoded).hexdigest(), media_type)
        self._covers.put(novel_id, cover, encoded)
        with self._uow.atomic():
            previous = self._owned(user, novel_id, for_update=True).cover_image
            if not self._novels.set_cover_image(novel_id, cover):
                raise NotFoundError("Novel was not found.")
        self._discard(novel_id, previous)
        return self._summary(novel_id)

    def remove(self, user: UserContext, novel_id: NovelId) -> None:
        """Remove the uploaded cover of an owned manuscript; removing none is a success."""
        _require_writer(self._novels, user)
        with self._uow.atomic():
            previous = self._owned(user, novel_id, for_update=True).cover_image
            if previous is not None:
                self._novels.set_cover_image(novel_id, None)
        self._discard(novel_id, previous)

    def get_own(self, user: UserContext, novel_id: NovelId) -> CoverFile:
        """The author's current cover, whatever the novel's visibility (editor preview)."""
        _require_editor(user)
        cover = self._owned(user, novel_id).cover_image
        return self._file(novel_id, cover)

    def get_public(self, novel_id: NovelId, file_name: str) -> CoverFile:
        """Anyone may read the current cover of a publicly visible novel; anything else is not found."""
        requested = cover_from_file_name(file_name)
        summary = self._queries.summaries([novel_id]).get(novel_id)
        if requested is None or summary is None or not summary.is_publicly_visible:
            raise NotFoundError("Cover was not found.")
        if summary.novel.cover_image != requested:
            raise NotFoundError("Cover was not found.")
        return self._file(novel_id, requested)

    def delete_novel_covers(self, novel_id: NovelId) -> None:
        self._covers.delete_novel(novel_id)

    def _discard(self, novel_id: NovelId, previous: CoverImage | None) -> None:
        """Delete a replaced object unless the novel points at it again (an identical re-upload)."""
        if previous is None:
            return
        current = self._novels.get(novel_id)
        if current is not None and current.cover_image == previous:
            return
        self._covers.delete(novel_id, previous)

    def _file(self, novel_id: NovelId, cover: CoverImage | None) -> CoverFile:
        data = self._covers.get(novel_id, cover) if cover is not None else None
        if cover is None or data is None:
            raise NotFoundError("Cover was not found.")
        return CoverFile(cover, data)

    def _owned(self, user: UserContext, novel_id: NovelId, for_update: bool = False) -> Novel:
        novel = self._novels.get(novel_id, for_update=for_update)
        if novel is None or novel.author_id != user.user_id:
            raise NotFoundError("Novel was not found.")
        return novel

    def _summary(self, novel_id: NovelId) -> NovelSummary:
        found = self._queries.summaries([novel_id]).get(novel_id)
        if found is not None:
            return found
        novel = self._novels.get(novel_id)
        if novel is None:
            raise NotFoundError("Novel was not found.")
        return NovelSummary(novel, NovelStats())

