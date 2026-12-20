from __future__ import annotations

from collections.abc import Iterator
import logging

import pytest

from albedo_novels_infrastructure import observability


@pytest.fixture(autouse=True)
def restore_application_logging() -> Iterator[None]:
    """Undo logging set up by an adapter so later tests (and caplog) see the default hierarchy."""
    logger = logging.getLogger(observability.LOGGER_NAME)
    handlers, level, propagate = list(logger.handlers), logger.level, logger.propagate
    configured = observability._CONFIGURED
    yield
    logger.handlers[:] = handlers
    logger.setLevel(level)
    logger.propagate = propagate
    observability._CONFIGURED = configured
