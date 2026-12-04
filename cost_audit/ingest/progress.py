"""What a crawl run shows on the console: a timestamped line per step, and progress bars on a terminal.

Lines are always printed, so a piped run (`... | tee history.log`) stays a readable log. Bars are drawn only when the
stream is a terminal: redrawn in place, they would garble a file."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any, TextIO, TypeVar

from tqdm import tqdm

T = TypeVar("T")
Log = Callable[[str], None]
Track = Callable[[Sequence[Any], str], Iterable[Any]]  # (items, description) -> items, drawn as a bar while iterated


def no_log(message: str) -> None:
    pass


def no_track(items: Sequence[Any], description: str) -> Iterable[Any]:
    return items


class Progress:
    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream or sys.stdout
        self.bars = self.stream.isatty()
        self.began = time.monotonic()
        self._sources: tqdm | None = None
        self._totals = {"docs": 0, "new": 0, "failed": 0}

    def elapsed(self) -> float:
        return time.monotonic() - self.began

    def write(self, line: str) -> None:
        tqdm.write(line, file=self.stream)  # clears the bars, prints the line, draws them again
        self.stream.flush()

    def log(self, message: str) -> None:
        self.write(f"{self.elapsed():7.0f}s {message}")

    def start(self, sources: int) -> None:
        """The bar of the whole run: one tick per source."""
        if self.bars:
            self._sources = tqdm(total=sources, desc="sources", unit="source", file=self.stream, dynamic_ncols=True)

    def track(self, items: Sequence[T], description: str) -> Iterable[T]:
        """`items` with a bar of its own (below the run's) while they are iterated; a bar for nothing is not drawn."""
        if not self.bars or not items:
            return items
        return tqdm(items, desc=description, unit="doc", file=self.stream, position=1, leave=False, dynamic_ncols=True)

    def source_done(self, *, documents: int, new: int, failures: int) -> None:
        self._totals["docs"] += documents
        self._totals["new"] += new
        self._totals["failed"] += failures
        if self._sources is not None:
            self._sources.update()
            self._sources.set_postfix(self._totals)

    def close(self) -> None:
        if self._sources is not None:
            self._sources.close()
