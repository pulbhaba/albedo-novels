from __future__ import annotations

from pathlib import Path

from albedo_novels_core.domain.models import CoverImage, NovelId
from albedo_novels_infrastructure.persistence.file_cover_storage import FileCoverImageStorage


FIRST = CoverImage("ab" * 32, "image/png")
SECOND = CoverImage("cd" * 32, "image/jpeg")


def test_covers_survive_a_restart_and_are_deleted_one_by_one_or_per_novel(tmp_path: Path) -> None:
    storage = FileCoverImageStorage(tmp_path)
    storage.put(NovelId("novel/1"), FIRST, b"first")
    storage.put(NovelId("novel/1"), SECOND, b"second")
    storage.put(NovelId("novel-2"), FIRST, b"other")

    restarted = FileCoverImageStorage(tmp_path)
    assert restarted.get(NovelId("novel/1"), FIRST) == b"first"
    assert restarted.get(NovelId("novel-2"), SECOND) is None
    # Novel IDs are encoded, so they cannot escape the root directory.
    assert all(path.is_relative_to(tmp_path) for path in tmp_path.rglob("*"))
    assert not list(tmp_path.rglob("*.tmp"))

    restarted.delete(NovelId("novel/1"), FIRST)
    restarted.delete(NovelId("novel/1"), FIRST)
    assert restarted.get(NovelId("novel/1"), FIRST) is None
    assert restarted.get(NovelId("novel/1"), SECOND) == b"second"

    restarted.delete_novel(NovelId("novel/1"))
    restarted.delete_novel(NovelId("missing"))
    assert restarted.get(NovelId("novel/1"), SECOND) is None
    assert restarted.get(NovelId("novel-2"), FIRST) == b"other"
