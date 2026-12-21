"""运行结果的原子发布与失败安全（issue #49）。

:func:`publish_result_package` 把一次已完成运行构建好的 :class:`ResultPackage`
安全持久化到结果根目录：

- 每次发布生成唯一、可追溯的结果目录名（UTC 时间戳 + ``run_id`` 可读片段 +
  短哈希后缀），不写死任何标的或日期区间；
- 六类产物先全部写入结果根下的同一隐藏临时目录，全部写入成功后以不覆盖语义
  原子改名为最终目录；只有发布完成后才把最终路径返回调用方；
- 任意写入、组装或改名异常都会清理临时目录并原样向上传播，结果根下不留下
  半成品或看似可用的目录；
- 已有结果或并发发布发生命名碰撞时绝不覆盖或混写：改名失败后换用下一个序号
  的目录名重试，各次发布始终写入各自独立的临时目录。
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import re
import shutil
import sys
import tempfile
from datetime import UTC
from pathlib import Path

from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    ResultPackage,
)

__all__ = [
    "publish_result_package",
    "result_directory_name",
]

#: 临时目录前缀：位于结果根下，发布成功前不会以最终目录形式出现。
_TEMP_DIR_PREFIX = ".tmp-backtest-result-"

#: 碰撞重试上限；正常单次碰撞后序号 +1 即可成功，防止病态目录占用下无限循环。
_MAX_COLLISION_ATTEMPTS = 10_000

_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")

# Linux renameat2(2) 常量：AT_FDCWD = -100，RENAME_NOREPLACE = 1。
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


def result_directory_name(package: ResultPackage, *, attempt: int = 0) -> str:
    """生成结果目录名：UTC 时间戳 + 运行标识片段 + 短哈希，可追溯且不写死标的。

    :param package: 已构建的结果包（读取 ``created_at`` 与 ``run_id``）
    :param attempt: 碰撞重试序号（0 为首次命名，>0 时追加序号后缀）
    :raises ValueError: ``package`` 类型非法或 ``attempt`` 非法
    """
    if not isinstance(package, ResultPackage):
        raise ValueError(f"package 必须是 ResultPackage：{package!r}")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError(f"attempt 必须是非负整数：{attempt!r}")
    stamp = package.created_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = _SLUG_PATTERN.sub("-", package.run_id).strip("-._")
    slug = slug[:40] or "run"
    digest = hashlib.sha256(package.run_id.encode("utf-8")).hexdigest()[:8]
    base = f"{stamp}-{slug}-{digest}"
    return base if attempt == 0 else f"{base}-{attempt}"


def _prepare_output_root(output_root: Path | str) -> Path:
    if isinstance(output_root, str):
        if not output_root.strip():
            raise ValueError("output_root 不能为空")
        root = Path(output_root)
    elif isinstance(output_root, Path):
        root = output_root
    else:
        raise ValueError(f"output_root 必须是 Path 或字符串：{output_root!r}")
    if root.exists():
        if not root.is_dir():
            raise NotADirectoryError(f"结果根路径不是目录：{root}")
    else:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _write_artifact(path: Path, content: str) -> None:
    """以 UTF-8 原样写出一个产物文件（不做换行转换）。"""
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _linux_rename_noreplace(source: Path, target: Path) -> bool:
    """尝试 Linux ``renameat2(RENAME_NOREPLACE)``；系统不支持时返回 ``False``。"""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (AttributeError, OSError):
        return False
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = renameat2(
        _AT_FDCWD,
        os.fsencode(source),
        _AT_FDCWD,
        os.fsencode(target),
        _RENAME_NOREPLACE,
    )
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL):
        return False
    raise OSError(error, os.strerror(error), str(target))


def _rename_noreplace(source: Path, target: Path) -> None:
    """把临时目录原子改名为最终目录；目标已存在时抛 ``FileExistsError`` 等。"""
    if os.name == "nt":
        # Windows 的 os.rename 在目标存在时抛 FileExistsError，本身不覆盖。
        os.rename(source, target)
        return
    if sys.platform.startswith("linux") and _linux_rename_noreplace(source, target):
        return
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target))
    os.rename(source, target)


def _publish_directory(temp_dir: Path, root: Path, package: ResultPackage) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / result_directory_name(package, attempt=attempt)
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为运行 {package.run_id!r} 生成不冲突的结果目录："
        f"已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def publish_result_package(
    package: ResultPackage,
    output_root: Path | str,
) -> Path:
    """把结果包原子发布到结果根下的唯一新目录并返回最终目录路径。

    六类产物先写入结果根下的隐藏临时目录；全部写入成功后再用不覆盖语义原子
    改名到最终目录。任何写入或改名异常都会清理临时目录并向上传播；已有结果与
    并发发布不会被覆盖或混写。

    :param package: 已构建的六类产物内容
    :param output_root: 结果根目录（不存在时创建）
    :returns: 发布后的最终结果目录（此时六类产物已完整可读）
    :raises ValueError: ``package`` 类型非法或 ``output_root`` 参数非法
    :raises NotADirectoryError: 结果根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(package, ResultPackage):
        raise ValueError(f"package 必须是 ResultPackage：{package!r}")
    root = _prepare_output_root(output_root)
    temp_dir = Path(tempfile.mkdtemp(prefix=_TEMP_DIR_PREFIX, dir=root))
    try:
        for name in ARTIFACT_FILENAMES:
            _write_artifact(temp_dir / name, package.files[name])
        return _publish_directory(temp_dir, root, package)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
