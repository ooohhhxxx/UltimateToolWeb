# -*- coding: utf-8 -*-
"""运行日志配置（v1.1.15 起）：

- 文件日志写入 ``data_dir()/ultimatetool_web.log``，单个 2MB，保留 3 份历史（共最多 4 个文件）
- 桌面窗口模式下 stdout / stderr 为 None，由 :class:`RotatingStream` 重定向到 ``desktop.log``（2MB × 1 份）
- 轮转时文件被其他程序（如记事本）占用会失败：此时跳过本轮轮转继续追加，不影响业务
- 不向 root logger 挂 handler，避免三方库刷屏；业务日志统一使用 ``logging.getLogger("utw.*")``
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import threading
import time
from pathlib import Path

from .paths import data_dir

LOG_NAME = "ultimatetool_web.log"
DESKTOP_LOG_NAME = "desktop.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
LOG_KEEP_DAYS = {"7 天": 7, "30 天": 30, "永久": 0}
_LOGGER_NAMES = ("utw", "uvicorn", "uvicorn.error", "uvicorn.access")

_lock = threading.RLock()
_state: dict = {"path": None, "handler": None, "loggers": []}


def cleanup_old_logs(days: int, base_dir: Path | None = None) -> list[str]:
    """清理超过 days 天的轮转历史日志（*.log.1 / .2 / .3，不影响正在写入的当前日志）。"""
    try:
        days_i = int(days or 0)
    except (TypeError, ValueError):
        days_i = 0
    if days_i <= 0:
        return []
    base = Path(base_dir) if base_dir is not None else data_dir()
    cutoff = time.time() - days_i * 86400
    removed: list[str] = []
    for name in (LOG_NAME, DESKTOP_LOG_NAME):
        for child in base.glob(name + ".*"):
            suffix = child.name[len(name) + 1:]
            if not suffix.isdigit() or not child.is_file():
                continue
            try:
                if child.stat().st_mtime < cutoff:
                    child.unlink()
                    removed.append(child.name)
            except OSError:
                pass
    return removed


def apply_log_retention() -> list[str]:
    """按设置页「日志保留天数」（logKeep）清理过期轮转历史；读取失败时按默认 7 天处理。"""
    try:
        from . import store
        keep = str(store.settings().get("logKeep") or "7 天")
        days = LOG_KEEP_DAYS.get(keep, 7)
        removed = cleanup_old_logs(days)
        if removed:
            logging.getLogger("utw").info("已清理过期轮转日志（%s）：%s", keep, ", ".join(removed))
        return removed
    except Exception:
        return []


class SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """轮转失败（日志文件被其他程序占用等）时不抛异常，继续向当前文件追加。"""

    def doRollover(self) -> None:  # noqa: N802
        try:
            super().doRollover()
        except OSError:
            pass


def setup_logging(level: int = logging.INFO, max_bytes: int = MAX_BYTES,
                  backup_count: int = BACKUP_COUNT) -> logging.Logger:
    """按当前数据目录配置文件日志（幂等；UTW_DATA_DIR 变化时自动重挂）。"""
    with _lock:
        logger = logging.getLogger("utw")
        logger.disabled = False
        logger.setLevel(level)
        logger.propagate = False
        target = str(data_dir() / LOG_NAME)
        if _state["path"] != target:
            old = _state.get("handler")
            if old is not None:
                for name in _state.get("loggers", []):
                    try:
                        logging.getLogger(name).removeHandler(old)
                    except Exception:
                        pass
                try:
                    old.close()
                except Exception:
                    pass
            fh = SafeRotatingFileHandler(target, maxBytes=max(1024, int(max_bytes)),
                                         backupCount=max(0, int(backup_count)), encoding="utf-8", delay=True)
            fh.setFormatter(logging.Formatter(LOG_FORMAT))
            fh.setLevel(level)
            _state.update(path=target, handler=fh, loggers=[])
        fh = _state["handler"]
        # 每次都确认 handler 仍挂在各 logger 上：uvicorn 的 dictConfig 会移除/重置外部 handler
        for name in _LOGGER_NAMES:
            lg = logging.getLogger(name)
            lg.disabled = False
            if fh not in lg.handlers:
                lg.addHandler(fh)
        _state["loggers"] = list(_LOGGER_NAMES)
        return logger


class RotatingStream:
    """写入 ``sys.stdout`` / ``sys.stderr`` 的有限大小文本流：超过 max_bytes 自动滚动为 ``.1``。"""

    def __init__(self, path: Path, max_bytes: int = MAX_BYTES, backup_count: int = 1, encoding: str = "utf-8"):
        self._path = Path(path)
        self._max = max(1, int(max_bytes))
        self._backups = max(0, int(backup_count))
        self._encoding = encoding
        self._lock = threading.RLock()
        self._fp = None
        self._size = 0
        self._open()

    def _open(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._fp = open(self._path, "a", encoding=self._encoding, errors="replace")
            try:
                self._size = os.fstat(self._fp.fileno()).st_size
            except OSError:
                self._size = 0
        except OSError:
            self._fp = None
            self._size = 0

    def _rotate(self) -> None:
        try:
            if self._fp is not None:
                self._fp.close()
        except Exception:
            pass
        self._fp = None
        try:
            if self._backups > 0:
                oldest = self._path.with_name(self._path.name + f".{self._backups}")
                if oldest.exists():
                    oldest.unlink()
                for idx in range(self._backups - 1, 0, -1):
                    src = self._path.with_name(self._path.name + f".{idx}")
                    dst = self._path.with_name(self._path.name + f".{idx + 1}")
                    if src.exists():
                        os.replace(src, dst)
                if self._path.exists():
                    os.replace(self._path, self._path.with_name(self._path.name + ".1"))
            elif self._path.exists():
                self._path.unlink()
        except OSError:
            pass  # 文件被占用：跳过本次轮转，继续追加
        self._open()

    def write(self, s) -> int:
        if not isinstance(s, str):
            s = str(s)
        if not s:
            return 0
        with self._lock:
            data_len = len(s.encode(self._encoding, errors="replace"))
            if self._size > 0 and self._size + data_len > self._max:
                self._rotate()
            if self._fp is None:
                self._open()
            if self._fp is None:
                return len(s)
            try:
                self._fp.write(s)
                self._fp.flush()
                self._size += data_len
            except Exception:
                pass
            return len(s)

    def flush(self) -> None:
        with self._lock:
            try:
                if self._fp is not None:
                    self._fp.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def close(self) -> None:
        with self._lock:
            try:
                if self._fp is not None:
                    self._fp.close()
            except Exception:
                pass
            self._fp = None

    @property
    def encoding(self) -> str:
        return self._encoding

    @property
    def errors(self) -> str:
        return "replace"
