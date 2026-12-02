from __future__ import annotations

import io
import re

from cost_audit.ingest.progress import Progress


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_off_a_terminal_there_are_only_plain_lines_and_no_bar():
    out = io.StringIO()
    progress = Progress(out)
    progress.start(2)
    items = [1, 2, 3]
    assert progress.track(items, "visa-x") is items
    progress.log("visa-x: 3 link(s)")
    progress.source_done(documents=3, new=1, failures=0)
    progress.close()
    assert re.fullmatch(r" *\d+s visa-x: 3 link\(s\)\n", out.getvalue())  # no carriage return, no escape code


def test_on_a_terminal_the_bars_show_the_progress_and_log_lines_stay_whole():
    out = Terminal()
    progress = Progress(out)
    progress.start(3)
    assert list(progress.track(["a", "b"], "visa-x")) == ["a", "b"]
    progress.log("visa-x: done")
    progress.source_done(documents=4, new=2, failures=1)
    progress.close()
    text = out.getvalue()
    assert "visa-x: done\n" in text
    assert "visa-x" in text and "1/3" in text
    assert "docs=4" in text and "new=2" in text and "failed=1" in text


def test_the_totals_add_up_across_sources():
    out = Terminal()
    progress = Progress(out)
    progress.start(2)
    progress.source_done(documents=4, new=2, failures=1)
    progress.source_done(documents=3, new=0, failures=2)
    progress.close()
    assert "docs=7" in out.getvalue() and "new=2" in out.getvalue() and "failed=3" in out.getvalue()


def test_an_empty_list_draws_no_bar():
    out = Terminal()
    progress = Progress(out)
    empty: list[str] = []
    assert progress.track(empty, "visa-x inbox") is empty
    assert out.getvalue() == ""
