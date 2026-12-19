"""Application errors raised by use cases and repositories."""
from __future__ import annotations


class NotFoundError(Exception):
    """Raised when a requested resource does not exist."""


class ForbiddenError(Exception):
    """Raised when the current user cannot perform an action."""


class ConflictError(Exception):
    """Raised when a resource is in an incompatible state for an action."""


class DuplicateIsbnError(ConflictError):
    """Raised by a novel repository when another novel already uses an ISBN."""

    def __init__(self, isbn: str | None = None) -> None:
        super().__init__("Another novel already uses this ISBN.")
        self.isbn = isbn


class DuplicateGenreError(ConflictError):
    """Raised by a genre repository when the slug is already taken."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"A genre with slug {slug} already exists.")
        self.slug = slug
