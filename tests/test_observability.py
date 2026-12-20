from __future__ import annotations

import io
import json
import logging
import sys
from unittest.mock import Mock, patch

import pytest

from albedo_novels_infrastructure.observability import (
    JsonFormatter,
    configure_local_logging,
    configure_logging,
    configured_log_level,
)
from albedo_novels_lambda.handler import lambda_handler


def test_json_formatter_emits_queryable_request_fields() -> None:
    record = logging.LogRecord(
        "albedo_novels", logging.INFO, "handler.py", 1, "request completed", (), None
    )
    record.event = "request.completed"
    record.method = "GET"
    record.path = "/health"
    record.status_code = 200
    record.duration_ms = 1.25
    record.request_id = "request-123"

    payload = json.loads(JsonFormatter().format(record))

    assert payload == {
        "duration_ms": 1.25,
        "event": "request.completed",
        "level": "INFO",
        "logger": "albedo_novels",
        "message": "request completed",
        "method": "GET",
        "path": "/health",
        "request_id": "request-123",
        "status_code": 200,
    }


def test_json_formatter_includes_exception_details() -> None:
    try:
        raise RuntimeError("database unavailable")
    except RuntimeError:
        record = logging.LogRecord(
            "albedo_novels", logging.ERROR, "handler.py", 1, "request failed", (), None
        )
        record.exc_info = sys.exc_info()

    payload = json.loads(JsonFormatter().format(record))

    assert payload["exception"].endswith("RuntimeError: database unavailable")


def test_lambda_handler_logs_unexpected_failures_before_reraising() -> None:
    logger = Mock()
    with patch("albedo_novels_lambda.handler.configure_logging", return_value=logger):
        with patch(
            "albedo_novels_lambda.handler._application",
            side_effect=RuntimeError("database unavailable"),
        ):
            with pytest.raises(RuntimeError, match="database unavailable"):
                lambda_handler(
                    {
                        "requestContext": {"http": {"method": "GET"}},
                        "rawPath": "/health",
                        "headers": {},
                    },
                    None,
                )

    logger.exception.assert_called_once()
    completion = logger.log.call_args.kwargs["extra"]
    assert completion["event"] == "request.failed"
    assert completion["status_code"] == 500


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        ({}, logging.INFO),
        ({"LOG_LEVEL": ""}, logging.INFO),
        ({"LOG_LEVEL": "debug"}, logging.DEBUG),
        ({"LOG_LEVEL": " WARNING "}, logging.WARNING),
        ({"LOG_LEVEL": "verbose"}, logging.INFO),
    ],
)
def test_log_level_comes_from_the_environment(environment: dict[str, str], expected: int) -> None:
    assert configured_log_level(environment) == expected


def test_local_logging_shows_application_info_records_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    stream = io.StringIO()

    configure_local_logging(stream)
    configure_local_logging(stream)
    logging.getLogger("albedo_novels.migrations").info("applying schema migration %s", "0001")

    assert stream.getvalue() == "INFO:     albedo_novels.migrations - applying schema migration 0001\n"


def test_local_logging_honours_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    stream = io.StringIO()

    configure_local_logging(stream)
    logger = logging.getLogger("albedo_novels.migrations")
    logger.info("hidden")
    logger.warning("shown")

    assert stream.getvalue() == "WARNING:     albedo_novels.migrations - shown\n"


def test_lambda_logging_writes_json_records_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr("albedo_novels_infrastructure.observability._CONFIGURED", False)

    logger = configure_logging()
    configure_logging()
    logger.info("request completed", extra={"event": "request.completed"})

    lines = capsys.readouterr().out.splitlines()
    assert [json.loads(line) for line in lines] == [
        {"event": "request.completed", "level": "INFO", "logger": "albedo_novels", "message": "request completed"}
    ]
