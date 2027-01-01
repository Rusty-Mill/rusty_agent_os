"""Qualification assertions shared by host and disposable guest."""

import os
import signal
import time


def refusal(result, expected):
    assert result.returncode == 1 and result.stdout == b"" and result.stderr == expected


def before_build(session, scratch):
    assert (session / "proposal.bin").is_file()
    assert {p.name for p in (session / "review").iterdir()} == {"run"}
    assert not any(scratch.iterdir())


def finish(pid, interrupt, timeout=15):
    if interrupt:
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            assert os.waitstatus_to_exitcode(status) == (130 if interrupt else 0)
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    raise TimeoutError("owner workflow did not stop")
