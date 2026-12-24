# -*- coding: utf-8 -*-
"""SQLite 数据层：所有业务数据统一落在 ``%APPDATA%/UltimateToolWeb/data.sqlite3``。

- WAL 模式 + ``synchronous=NORMAL``：单条写入毫秒级，不再整文件重写
- 审计日志 / HTTP 历史 / 场景运行记录为独立表，支持 SQL 过滤、分页、上限裁剪
- 设置、连接记录、知识库、场景等小数据也进同一库（记录类按行存 JSON），
  读取无需 JSON/JSONL 全量加载
- 单连接 + 可重入锁，单进程桌面程序足够；连接带 busy_timeout 以防外部工具占用
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .paths import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
    id   TEXT PRIMARY KEY,
    seq  INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kb_custom (
    id   TEXT PRIMARY KEY,
    seq  INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (
    id   TEXT PRIMARY KEY,
    seq  INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS http_history (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ts   REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scenario_runs (
    seq  INTEGER PRIMARY KEY AUTOINCREMENT,
    id   TEXT NOT NULL UNIQUE,
    ts   REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    proto     TEXT NOT NULL DEFAULT '',
    action    TEXT NOT NULL DEFAULT '',
    target    TEXT NOT NULL DEFAULT '',
    old_value TEXT NOT NULL DEFAULT '',
    new_value TEXT NOT NULL DEFAULT '',
    ok        INTEGER NOT NULL DEFAULT 1,
    error     TEXT NOT NULL DEFAULT '',
    host      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts);
CREATE INDEX IF NOT EXISTS idx_audit_proto ON audit_logs(proto);
"""


class Database:
    """单文件 SQLite 连接封装（线程安全：所有访问经同一把可重入锁）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._tx_depth = 0  # 事务嵌套深度（外层 BEGIN IMMEDIATE，内层 SAVEPOINT）
        self.migrated = False  # 由 store 层在首次访问时设置（旧 JSON 迁移标记）
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        """在锁内借出游标；连接为自动提交模式，需要事务时显式 BEGIN/COMMIT。"""
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        """显式事务（批量替换/迁移/备份导入用），异常回滚。

        支持嵌套：最外层使用 ``BEGIN IMMEDIATE``，内层自动改用 ``SAVEPOINT``，
        这样上层可以把多个 store 写操作包成一个原子操作（v1.1.18）。
        """
        with self._lock:
            cur = self._conn.cursor()
            depth = self._tx_depth
            sp = f"utw_sp_{depth}"
            self._tx_depth += 1
            try:
                if depth == 0:
                    cur.execute("BEGIN IMMEDIATE")
                else:
                    cur.execute(f"SAVEPOINT {sp}")
                try:
                    yield cur
                except BaseException:
                    try:
                        if depth == 0:
                            cur.execute("ROLLBACK")
                        else:
                            cur.execute(f"ROLLBACK TO {sp}")
                            cur.execute(f"RELEASE {sp}")
                    except Exception:
                        pass
                    raise
                else:
                    if depth == 0:
                        cur.execute("COMMIT")
                    else:
                        cur.execute(f"RELEASE {sp}")
            finally:
                self._tx_depth = max(0, self._tx_depth - 1)
                cur.close()

    def checkpoint(self) -> None:
        """把 WAL 落回主库（退出/测试清理时可调用）。"""
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass


_db: Database | None = None
_db_lock = threading.RLock()


def database() -> Database:
    """返回当前数据目录对应的数据库连接（UTW_DATA_DIR 切换时自动重建）。"""
    global _db
    with _db_lock:
        target = data_dir() / "data.sqlite3"
        if _db is None or _db.path != target:
            if _db is not None:
                _db.checkpoint()
                _db.close()
            _db = Database(target)
        return _db


def reset() -> Database:
    """关闭旧连接并重建（测试切换数据目录时使用）。"""
    global _db
    with _db_lock:
        if _db is not None:
            try:
                _db.checkpoint()
            except Exception:
                pass
            _db.close()
            _db = None
        return database()


def shutdown() -> None:
    """退出清理：先 WAL checkpoint(TRUNCATE) 再关闭连接，之后自动重连；可重复调用。"""
    global _db
    with _db_lock:
        d = _db
        _db = None
        if d is not None:
            try:
                d.checkpoint()
            except Exception:
                pass
            try:
                d.close()
            except Exception:
                pass
