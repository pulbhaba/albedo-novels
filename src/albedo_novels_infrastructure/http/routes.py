from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from albedo_novels_core.domain.cover import MAX_COVER_BYTES

Method = Literal["GET", "POST", "PATCH", "PUT", "DELETE"]
RouteHandler = str
# Largest request body any route accepts unless it sets its own limit; it
# matches the 3 MiB proxy limit in front of the service.
DEFAULT_MAX_BODY_BYTES = 3 * 1024 * 1024


@dataclass(frozen=True)
class Route:
    method: Method
    path: str
    handler: RouteHandler
    auth_required: bool
    # Adapters reject larger bodies with 413 before reading them in full.
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES


# This is the only place where the public HTTP surface is declared. Adapters
# iterate this table; they do not implement endpoint behavior themselves.
ROUTES: tuple[Route, ...] = (
    Route("GET", "/health", "health", False),
    # Public so covers load in <img> tags; serves only covers of publicly
    # visible novels. Every other route requires a bearer token.
    Route("GET", "/covers/{novel_id}/{file_name}", "get_public_cover", False),
    Route("GET", "/genres", "list_genres", True),
    Route("GET", "/novels", "list_novels", True),
    Route("GET", "/novels/{novel_id}", "get_novel", True),
    Route("GET", "/novels/{novel_id}/progress", "get_progress", True),
    Route("PUT", "/novels/{novel_id}/progress", "save_progress", True),
    Route("GET", "/library", "list_library", True),
    Route("PUT", "/library/{novel_id}/favorite", "add_favorite", True),
    Route("DELETE", "/library/{novel_id}/favorite", "remove_favorite", True),
    Route("GET", "/novels/{novel_id}/chapters", "list_chapters", True),
    Route("GET", "/novels/{novel_id}/chapters/{chapter_id}", "get_chapter", True),
    Route("GET", "/manuscripts", "list_manuscripts", True),
    Route("POST", "/manuscripts", "create_manuscript", True),
    Route("GET", "/manuscripts/{novel_id}", "get_manuscript", True),
    Route("PATCH", "/manuscripts/{novel_id}", "update_manuscript", True),
    Route("DELETE", "/manuscripts/{novel_id}", "delete_manuscript", True),
    Route("GET", "/manuscripts/{novel_id}/cover", "get_manuscript_cover", True),
    Route("PUT", "/manuscripts/{novel_id}/cover", "upload_manuscript_cover", True, MAX_COVER_BYTES),
    Route("DELETE", "/manuscripts/{novel_id}/cover", "remove_manuscript_cover", True),
    Route("GET", "/manuscripts/{novel_id}/chapters", "list_manuscript_chapters", True),
    Route("POST", "/manuscripts/{novel_id}/chapters", "create_manuscript_chapter", True),
    # Must precede the {chapter_id} routes: matching is first-match in both adapters.
    Route("PUT", "/manuscripts/{novel_id}/chapters/order", "reorder_manuscript_chapters", True),
    Route("GET", "/manuscripts/{novel_id}/chapters/{chapter_id}", "get_manuscript_chapter", True),
    Route("PUT", "/manuscripts/{novel_id}/chapters/{chapter_id}", "write_manuscript_chapter", True),
    Route("PATCH", "/manuscripts/{novel_id}/chapters/{chapter_id}", "rename_manuscript_chapter", True),
    Route("DELETE", "/manuscripts/{novel_id}/chapters/{chapter_id}", "delete_manuscript_chapter", True),
    Route("GET", "/manuscripts/{novel_id}/chapters/{chapter_id}/versions", "list_manuscript_chapter_versions", True),
    Route("POST", "/manuscripts/{novel_id}/chapters/{chapter_id}/publish", "publish_chapter", True),
    Route("POST", "/manuscripts/{novel_id}/chapters/{chapter_id}/unpublish", "unpublish_chapter", True),
    # Administration (ROLE_ADMIN only).
    Route("GET", "/moderation/novels", "moderation_list_novels", True),
    Route("GET", "/moderation/novels/{novel_id}", "moderation_get_novel", True),
    Route("GET", "/moderation/novels/{novel_id}/chapters/{chapter_id}", "moderation_get_chapter", True),
    Route("POST", "/moderation/novels/{novel_id}/takedown", "moderation_take_down", True),
    Route("POST", "/moderation/novels/{novel_id}/restore", "moderation_restore", True),
    Route("GET", "/moderation/genres", "moderation_list_genres", True),
    Route("POST", "/moderation/genres", "moderation_create_genre", True),
    Route("PATCH", "/moderation/genres/{slug}", "moderation_update_genre", True),
)
