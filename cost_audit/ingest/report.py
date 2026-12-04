"""What a run reports: one `SourceReport` per source, printed as it finishes, summarised and saved as JSON."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from cost_audit.ingest.fetch import FetchError


@dataclass
class SourceReport:
    id: str
    status: str = "ok"
    documents: int = 0
    new: int = 0
    failures: list[dict] = field(default_factory=list)

    def fail(self, url: str, error: FetchError) -> None:
        self.failures.append({"url": url, "status": error.status, "detail": error.detail})

    def finish(self) -> None:
        if self.failures:
            self.status = "partial" if self.documents else "failed"
        elif not self.documents:
            self.status = "empty"


def _print(line: str) -> None:
    print(line, flush=True)


def print_report(report: SourceReport, write: Callable[[str], None] = _print) -> None:
    write(f"{report.status:8} {report.id:38} docs={report.documents:<3} new={report.new:<3} failures={len(report.failures)}")
    for failure in report.failures:
        write(f"         └ {failure['status']}: {failure['url']} {failure['detail']}")


def _duration(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def summary_line(reports: list[SourceReport], seconds: float) -> str:
    counts = Counter(report.status for report in reports)
    statuses = ", ".join(f"{status} {counts[status]}" for status in ("ok", "empty", "partial", "failed") if counts[status])
    return (
        f"done in {_duration(seconds)}: {len(reports)} source(s){f' ({statuses})' if statuses else ''}, "
        f"{sum(r.documents for r in reports)} document(s), {sum(r.new for r in reports)} new, "
        f"{sum(len(r.failures) for r in reports)} failure(s)"
    )


def write_run_report(root: Path, reports: list[SourceReport], started: str) -> Path:
    path = root / "runs" / f"{started.replace(':', '')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([r.__dict__ for r in reports], indent=2, ensure_ascii=False))
    return path
