from __future__ import annotations

import io

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber
import pytest

from albedo_novels_core.domain.models import CoverImage, NovelId
from albedo_novels_infrastructure.aws.s3_cover_storage import S3CoverImageStorage


BUCKET = "novel-content-test-bucket"
COVER = CoverImage("ab" * 32, "image/webp")
KEY = f"covers/novel%2F1/{'ab' * 32}.webp"
NOVEL = NovelId("novel/1")


def _client():
    return boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="test-access-key",
        aws_secret_access_key="test-secret-key",
    )


def test_put_get_and_delete_one_cover_under_the_novel_prefix() -> None:
    client = _client()
    stubber = Stubber(client)
    stubber.add_response(
        "put_object", {}, {"Bucket": BUCKET, "Key": KEY, "Body": b"image", "ContentType": "image/webp"}
    )
    stubber.add_response(
        "get_object", {"Body": StreamingBody(io.BytesIO(b"image"), 5), "ContentLength": 5}, {"Bucket": BUCKET, "Key": KEY}
    )
    stubber.add_response("delete_object", {}, {"Bucket": BUCKET, "Key": KEY})

    storage = S3CoverImageStorage(BUCKET, client)
    with stubber:
        storage.put(NOVEL, COVER, b"image")
        assert storage.get(NOVEL, COVER) == b"image"
        storage.delete(NOVEL, COVER)
        stubber.assert_no_pending_responses()


def test_missing_cover_reads_as_none() -> None:
    client = _client()
    stubber = Stubber(client)
    stubber.add_client_error(
        "get_object",
        service_error_code="NoSuchKey",
        service_message="The specified key does not exist.",
        http_status_code=404,
        expected_params={"Bucket": BUCKET, "Key": KEY},
    )

    with stubber:
        assert S3CoverImageStorage(BUCKET, client).get(NOVEL, COVER) is None


def test_delete_novel_removes_every_cover_of_that_novel_only() -> None:
    client = _client()
    stubber = Stubber(client)
    prefix = "covers/novel%2F1/"
    stubber.add_response(
        "list_objects_v2",
        {"IsTruncated": False, "Contents": [{"Key": KEY}, {"Key": f"{prefix}{'cd' * 32}.png"}]},
        {"Bucket": BUCKET, "Prefix": prefix},
    )
    stubber.add_response(
        "delete_objects",
        {},
        {"Bucket": BUCKET, "Delete": {"Objects": [{"Key": KEY}, {"Key": f"{prefix}{'cd' * 32}.png"}], "Quiet": True}},
    )
    stubber.add_response("list_objects_v2", {"IsTruncated": False}, {"Bucket": BUCKET, "Prefix": "covers/empty/"})

    storage = S3CoverImageStorage(BUCKET, client)
    with stubber:
        storage.delete_novel(NOVEL)
        storage.delete_novel(NovelId("empty"))
        stubber.assert_no_pending_responses()


def test_bucket_is_read_from_the_chapter_content_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVELS_CHAPTER_CONTENT_BUCKET", raising=False)
    with pytest.raises(ValueError, match="NOVELS_CHAPTER_CONTENT_BUCKET"):
        S3CoverImageStorage.from_environment(_client())

    monkeypatch.setenv("NOVELS_CHAPTER_CONTENT_BUCKET", BUCKET)
    assert S3CoverImageStorage.from_environment(_client())._bucket_name == BUCKET
