"""One bot per journal.

Two processes on the same journal would both manage the same position and send every order
twice. The lock belongs to the process, so the system frees it however the process ends.
"""

from __future__ import annotations

import io
from typing import IO

from .models import JevError

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no flock: no protection there
    fcntl = None  # type: ignore[assignment]


class SessionBusyError(JevError):
    """Another process is already trading with this journal."""


def lock_journal(path: str) -> IO[str]:
    """Take the lock of the journal at ``path``; close the result to free it."""
    if path == ":memory:":
        return io.StringIO()
    handle = open(f"{path}.lock", "a", encoding="utf-8")
    if fcntl is not None:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise SessionBusyError(f"ya hay otro bot usando {path}: detenelo antes de iniciar uno nuevo") from None
    return handle
