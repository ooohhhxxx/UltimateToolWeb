# -*- coding: utf-8 -*-
"""v1.1.18 修复项测试：只读语义（见 test_api）、嵌套事务、备份导入回滚、迁移失败日志、托盘任务栏重建。"""
from __future__ import annotations

import ctypes
import logging
import sys
import time
from ctypes import wintypes

import pytest

from app import db, store


def test_nested_transaction_savepoint_and_rollback(tmp_path):
    d = db.Database(tmp_path / "nested.sqlite3")
    try:
        with d.transaction() as cur:
            cur.execute("INSERT INTO kv(key, value) VALUES('a', '1')")
            try:
                with d.transaction() as cur2:
                    cur2.execute("INSERT INTO kv(key, value) VALUES('b', '2')")
                    raise RuntimeError("inner fail")
            except RuntimeError:
                pass  # 仅回滚内层 SAVEPOINT
            cur.execute("INSERT INTO kv(key, value) VALUES('c', '3')")
        keys = [r["key"] for r in d._conn.execute("SELECT key FROM kv ORDER BY key").fetchall()]
        assert keys == ["a", "c"]

        # 外层回滚：内层已成功提交的 savepoint 也一起撤销
        try:
            with d.transaction() as cur:
                cur.execute("INSERT INTO kv(key, value) VALUES('d', '4')")
                with d.transaction() as cur2:
                    cur2.execute("INSERT INTO kv(key, value) VALUES('e', '5')")
                raise RuntimeError("outer fail")
        except RuntimeError:
            pass
        keys = [r["key"] for r in d._conn.execute("SELECT key FROM kv ORDER BY key").fetchall()]
        assert keys == ["a", "c"]
    finally:
        d.close()


def test_backup_import_rolls_back_on_failure(client, monkeypatch):
    client.post("/api/settings", json={"autoSftp": False})
    assert client.get("/api/settings").json()["autoSftp"] is False

    def boom(rows):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "save_audit_logs", boom)
    r = client.post("/api/backup/import", json={
        "settings": {"autoSftp": True},
        "records": [{"host": "10.0.0.9", "port": 22, "username": "u"}],
        "kb_custom": [{"id": 1, "title": "回滚测试"}],
        "audit_logs": [{"proto": "ssh", "action": "exec", "ok": True}],
    })
    assert r.status_code == 400 and "导入失败" in r.json()["error"]
    # 任一环节失败 → 设置/记录/知识库都不应留下半成品
    assert client.get("/api/settings").json()["autoSftp"] is False
    assert client.get("/api/records").json()["records"] == []
    assert store.kb_custom() == []


def test_migration_failure_is_logged_and_retry_next_process(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    db.shutdown()
    calls = {"n": 0}

    def boom(_d):
        calls["n"] += 1
        raise RuntimeError("migrate boom")

    monkeypatch.setattr(store, "_migrate_legacy", boom)
    try:
        with caplog.at_level(logging.WARNING, logger="utw.store"):
            assert store.records() == []
        assert calls["n"] == 1  # 本进程内不重复尝试
        assert "数据迁移失败" in caplog.text and "migrate boom" in caplog.text
        # 新连接（模拟下次启动）会重新尝试迁移
        db.reset()
        assert store.records() == []
        assert calls["n"] == 2
    finally:
        db.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 系统托盘")
def test_tray_icon_readded_after_taskbar_created():
    from app import tray as tray_mod

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    t = tray_mod.TrayIcon("调试工具", None)
    try:
        assert t.start(lambda: None, lambda: None) is True
        assert t.show_icon(balloon=False) is True and t.visible is True
        assert t._taskbar_msg > 0
        # 模拟 Explorer 重启：托盘图标被系统清除，但应用仍希望显示图标，随后收到 TaskbarCreated
        t.hide_icon()
        t._want_visible = True
        assert t.visible is False
        assert user32.PostMessageW(ctypes.c_void_p(t.hwnd), t._taskbar_msg, 0, 0)
        deadline = time.time() + 2.0
        while time.time() < deadline and not t.visible:
            time.sleep(0.03)
        assert t.visible is True
        # 隐藏后收到 TaskbarCreated 不应自动弹回
        t.hide_icon()
        assert user32.PostMessageW(ctypes.c_void_p(t.hwnd), t._taskbar_msg, 0, 0)
        time.sleep(0.25)
        assert t.visible is False
    finally:
        t.stop()
