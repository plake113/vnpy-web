"""同一路径的跨进程写入互斥。"""

import errno
import hashlib
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


def try_lock_file(handle: BinaryIO, *, offset: int = 0) -> bool:
    """非阻塞独占锁。只在其他持有者占用时返回 False，文件系统错误向上传播。"""
    try:
        if sys.platform == "win32":  # pragma: no cover - Windows 分支
            import msvcrt

            handle.seek(offset)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if (
            isinstance(exc, BlockingIOError)
            or exc.errno in (errno.EACCES, errno.EAGAIN)
        ):
            return False
        raise
    return True


def unlock_file(handle: BinaryIO, *, offset: int = 0) -> None:
    """释放同一句柄持有的文件锁。"""
    if sys.platform == "win32":  # pragma: no cover - Windows 分支
        import msvcrt

        handle.seek(offset)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def interprocess_lock(root: Path) -> Iterator[None]:
    """跨进程写锁：锁文件放在系统临时目录，不污染行情库目录。"""
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()
    lock_dir = Path(tempfile.gettempdir()) / "vnpy-market-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{digest}.lock"
    with open(lock_path, "a+b") as handle:
        if sys.platform == "win32":  # pragma: no cover - Windows 分支
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
