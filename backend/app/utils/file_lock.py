"""同一路径的跨进程写入互斥。"""

import hashlib
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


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
