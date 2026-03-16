"""Structured logging configuration for Nexara."""

from __future__ import annotations

import logging
import sys
import time
from typing import Any


def setup_logging(*, level: int = logging.INFO) -> None:
    """Configure the root ``nexara`` logger with structured formatting.

    Call once at application startup.
    """
    fmt = (
        "%(asctime)s  %(levelname)-8s  [%(name)s]  %(message)s"
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(fmt, datefmt="%Y-%m-%dT%H:%M:%S"))

    root = logging.getLogger("nexara")
    root.setLevel(level)
    root.addHandler(handler)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ``nexara`` namespace."""
    return logging.getLogger(f"nexara.{name}")


class StepTimer:
    """Context-manager that measures elapsed wall-clock seconds.

    Usage::

        with StepTimer() as t:
            do_work()
        print(t.elapsed_ms)
    """

    def __init__(self) -> None:
        self._start: float = 0.0
        self.elapsed_s: float = 0.0
        self.elapsed_ms: float = 0.0

    def __enter__(self) -> "StepTimer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *_: Any) -> None:
        self.elapsed_s = time.perf_counter() - self._start
        self.elapsed_ms = round(self.elapsed_s * 1000, 1)
