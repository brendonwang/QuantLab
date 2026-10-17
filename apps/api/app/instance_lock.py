from __future__ import annotations

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TextIO


class LockUnavailableError(RuntimeError):
    pass


@contextmanager
def advisory_lock(path: Path, *, blocking: bool = True) -> Iterator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode) or os.fstat(descriptor).st_nlink != 1:
        os.close(descriptor)
        raise RuntimeError(f"refusing unsafe lock file: {path}")
    handle = os.fdopen(descriptor, "r+")
    try:
        operation = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle.fileno(), operation)
        except BlockingIOError as error:
            if not blocking:
                raise LockUnavailableError(str(path)) from error
            raise
        yield handle
    finally:
        handle.close()
