from __future__ import annotations

import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

from albedo_novels_core.application.ports import CoverImageStoragePort
from albedo_novels_core.domain.models import CoverImage, NovelId
from albedo_novels_infrastructure.persistence.file_content_storage import _encode_path_component


class FileCoverImageStorage(CoverImageStoragePort):
    """Persist cover images as files: ``<root>/<encoded novel id>/<sha256>.<extension>``."""

    def __init__(self, directory: str | Path) -> None:
        directory_value = str(directory).strip()
        if not directory_value:
            raise ValueError("A cover image directory is required")
        self._root = Path(directory_value).expanduser().resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def put(self, novel_id: NovelId, cover: CoverImage, data: bytes) -> None:
        directory = self._novel_directory(novel_id)
        directory.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with NamedTemporaryFile(mode="wb", dir=directory, prefix=".cover-", suffix=".tmp", delete=False) as file:
                temporary_path = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, directory / cover.file_name)
            temporary_path = None
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def get(self, novel_id: NovelId, cover: CoverImage) -> bytes | None:
        try:
            return (self._novel_directory(novel_id) / cover.file_name).read_bytes()
        except FileNotFoundError:
            return None

    def delete(self, novel_id: NovelId, cover: CoverImage) -> None:
        (self._novel_directory(novel_id) / cover.file_name).unlink(missing_ok=True)

    def delete_novel(self, novel_id: NovelId) -> None:
        shutil.rmtree(self._novel_directory(novel_id), ignore_errors=True)

    def _novel_directory(self, novel_id: NovelId) -> Path:
        return self._root / _encode_path_component(str(novel_id))
