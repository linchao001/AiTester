import sys
import threading
import time
from pathlib import Path

import pytest

from aitester.services.process_stream import (
    ProcessStopped,
    ProcessTimeout,
    run_stream,
)


def test_run_stream_collects_output(tmp_path: Path):
    lines: list[str] = []
    code = run_stream(
        [sys.executable, "-c", "print('hello')"],
        cwd=tmp_path,
        emit=lines.append,
        timeout=10,
    )
    assert code == 0
    assert "hello" in "".join(lines)


def test_run_stream_timeout_kills_process(tmp_path: Path):
    with pytest.raises(ProcessTimeout):
        run_stream(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            cwd=tmp_path,
            emit=lambda _text: None,
            timeout=0.5,
        )


def test_run_stream_does_not_inherit_stdin(tmp_path: Path):
    lines: list[str] = []
    code = run_stream(
        [sys.executable, "-c", "import sys; print('input:', repr(sys.stdin.read()))"],
        cwd=tmp_path,
        emit=lines.append,
        timeout=10,
    )
    assert code == 0
    assert "input: ''" in "".join(lines)


def test_run_stream_cancel_kills_process(tmp_path: Path):
    cancel_event = threading.Event()

    def cancel_later() -> None:
        time.sleep(0.5)
        cancel_event.set()

    threading.Thread(target=cancel_later, daemon=True).start()
    with pytest.raises(ProcessStopped):
        run_stream(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            cwd=tmp_path,
            emit=lambda _text: None,
            timeout=10,
            cancel_event=cancel_event,
        )
