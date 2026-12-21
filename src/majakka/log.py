"""Structured logging setup."""

from __future__ import annotations

import logging

import structlog

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_LEVEL = "INFO"
# At DEBUG these log query parameters and HTTP headers, which can hold password
# hashes and tokens, or a line per piece of a form.
_NEVER_DEBUG = ("aiosqlite", "httpcore", "python_multipart")


def configure_logging(json: bool = True) -> None:
    """Called first. The saved level is set once the database is open."""
    logging.basicConfig(format="%(message)s")
    for name in _NEVER_DEBUG:
        logging.getLogger(name).setLevel(logging.INFO)
    # A line for every request, and plugins can read an API several times a minute.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            renderer,
        ],
    )
    set_level(DEFAULT_LEVEL)


def set_level(level: str) -> None:
    """One of LEVELS. Applies to existing loggers too."""
    logging.getLogger().setLevel(level)
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level])
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)  # type: ignore[no-any-return]
