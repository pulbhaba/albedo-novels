from __future__ import annotations

from typing import Any
from urllib.parse import quote

import boto3

from albedo_novels_core.application.ports import CoverImageStoragePort
from albedo_novels_core.domain.models import CoverImage, NovelId
from albedo_novels_infrastructure.config import ChapterContentStorageConfig


COVER_PREFIX = "covers/"


class S3CoverImageStorage(CoverImageStoragePort):
    """Persist cover images in the content bucket: ``covers/<novel id>/<sha256>.<extension>``.

    The bucket stays private; the service reads objects and serves them
    through its own cover routes.
    """

    def __init__(self, bucket_name: str, s3_client: Any | None = None) -> None:
        if not bucket_name:
            raise ValueError("An S3 bucket name is required for cover image storage")
        self._bucket_name = bucket_name
        self._s3 = s3_client if s3_client is not None else boto3.client("s3")

    @classmethod
    def from_environment(cls, s3_client: Any | None = None) -> "S3CoverImageStorage":
        config = ChapterContentStorageConfig.from_environment()
        return cls(config.bucket_name, s3_client=s3_client)

    def put(self, novel_id: NovelId, cover: CoverImage, data: bytes) -> None:
        self._s3.put_object(
            Bucket=self._bucket_name,
            Key=self._key(novel_id, cover),
            Body=data,
            ContentType=cover.media_type,
        )

    def get(self, novel_id: NovelId, cover: CoverImage) -> bytes | None:
        try:
            response = self._s3.get_object(Bucket=self._bucket_name, Key=self._key(novel_id, cover))
        except self._s3.exceptions.NoSuchKey:
            return None
        body = response["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def delete(self, novel_id: NovelId, cover: CoverImage) -> None:
        self._s3.delete_object(Bucket=self._bucket_name, Key=self._key(novel_id, cover))

    def delete_novel(self, novel_id: NovelId) -> None:
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket_name, Prefix=self._novel_prefix(novel_id)):
            keys = [{"Key": item["Key"]} for item in page.get("Contents", []) if item.get("Key")]
            if keys:
                self._s3.delete_objects(Bucket=self._bucket_name, Delete={"Objects": keys, "Quiet": True})

    @staticmethod
    def _novel_prefix(novel_id: NovelId) -> str:
        return f"{COVER_PREFIX}{quote(str(novel_id), safe='')}/"

    @classmethod
    def _key(cls, novel_id: NovelId, cover: CoverImage) -> str:
        return f"{cls._novel_prefix(novel_id)}{cover.file_name}"
