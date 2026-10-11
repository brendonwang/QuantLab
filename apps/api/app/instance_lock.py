from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TextIO


class LockUnavailableError(RuntimeError):
    pass


@contextmanager
def advisory_lock(path: Path, *, blocking: bool = True) -> Iterator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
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
