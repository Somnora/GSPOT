"""Single-instance guard for the tray app.

Only the tray takes this lock. Headless commands (--status, --check, --renew)
are short-lived, safe to run alongside the tray, and an agent's preflight must
never be refused because the tray happens to be open.
"""

import os
import sys
from typing import Optional

LOCK_FILE_NAME = "gspot.lock"

if sys.platform == "win32":
    import msvcrt

    # Windows byte-range locks are mandatory: a locked byte can't be read
    # through any other handle, even one in the same process. So the lock sits
    # well past the PID text, leaving read_holder_pid able to read it while
    # the lock is held. Windows allows locking beyond the end of a file.
    _LOCK_OFFSET = 4096

    def _lock_fd(fd: int) -> None:
        # Locks one byte; raises OSError at once if another process holds it.
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_fd(fd: int) -> None:
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock_fd(fd: int) -> None:
        # flock rather than lockf: flock locks belong to the open file, so a
        # second open of the same path conflicts even within one process.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_fd(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class SingleInstanceLock:
    """
    An exclusive, non-blocking lock on a file.

    The operating system drops the lock when the process exits, however it
    exits, so a crash can never leave a stale lock that blocks the next launch.
    The holder's PID is written into the file for anyone inspecting it.
    """

    def __init__(self, path: str):
        self.path = path
        self._fd: Optional[int] = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Takes the lock. Returns False, without waiting, if another holder has it."""
        if self._fd is not None:
            return True

        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            _lock_fd(fd)
        except OSError:
            os.close(fd)
            return False

        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass  # the PID is informational; the lock is what matters
        self._fd = fd
        return True

    def release(self) -> None:
        """Drops the lock if held. Safe to call more than once."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock_fd(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def __enter__(self) -> "SingleInstanceLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def read_holder_pid(path: str) -> Optional[int]:
    """The PID recorded in a lock file, or None if it can't be read."""
    try:
        with open(path, "r", encoding="ascii") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None
