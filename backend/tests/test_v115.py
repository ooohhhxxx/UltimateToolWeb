# -*- coding: utf-8 -*-
"""v1.1.19 新增能力测试：断点续传、更新源偏好、静默安装参数、整库备份、日志轮转、
退出 checkpoint、单实例互斥量、外部链接接口、沙箱开关。"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import db, store
from app.services import update as update_mod
from sig_helpers import TEST_PUB_B64, signed_manifest


# ---------------- 在线更新 ----------------
def _wait_update(pred, timeout=4.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = update_mod.status()
        if pred(st):
            return st
        time.sleep(0.02)
    raise AssertionError(f"更新状态未达预期：{update_mod.status()}")


def _serve(payload: bytes, support_range: bool = True):
    class Handler(BaseHTTPRequestHandler):
        seen_ranges: list = []
        body = payload
        ranges_ok = support_range

        def do_GET(self):  # noqa: N802
            rng = self.headers.get("Range")
            type(self).seen_ranges.append(rng)
            if rng and type(self).ranges_ok:
                start = int(rng.split("=")[1].split("-")[0])
                if start >= len(type(self).body):
                    self.send_response(416)
                    self.end_headers()
                    return
                body = type(self).body[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(type(self).body) - 1}/{len(type(self).body)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(type(self).body)))
            self.end_headers()
            self.wfile.write(type(self).body)

        def log_message(self, *args):
            pass

    Handler.body = payload
    Handler.ranges_ok = support_range
    Handler.seen_ranges = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/Setup.exe"
    return srv, Handler, url


def test_download_resume_with_range(tmp_path):
    payload = bytes(range(256)) * 40
    srv, handler, url = _serve(payload, True)
    try:
        dest = tmp_path / "file.part"
        dest.write_bytes(payload[:4096])
        prog = []
        update_mod._download_file(url, str(dest), on_progress=lambda d, t: prog.append((d, t)), timeout=5.0)
        assert dest.read_bytes() == payload
        assert handler.seen_ranges == [f"bytes={4096}-"]
        assert prog[0] == (4096, len(payload)) and prog[-1] == (len(payload), len(payload))
    finally:
        srv.shutdown()
        srv.server_close()


def test_download_restarts_when_range_ignored(tmp_path):
    payload = b"abcdefghij" * 500
    srv, handler, url = _serve(payload, False)
    try:
        dest = tmp_path / "file.part"
        dest.write_bytes(payload[:1000])
        update_mod._download_file(url, str(dest), timeout=5.0)
        assert dest.read_bytes() == payload
        assert handler.seen_ranges == ["bytes=1000-"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_download_416_restarts_from_scratch(tmp_path):
    payload = b"0123456789" * 300
    srv, handler, url = _serve(payload, True)
    try:
        dest = tmp_path / "file.part"
        dest.write_bytes(payload + b"stale-tail")
        update_mod._download_file(url, str(dest), timeout=5.0)
        assert dest.read_bytes() == payload
        assert len(handler.seen_ranges) == 2 and handler.seen_ranges[0] is not None and handler.seen_ranges[1] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_update_download_retries_and_reuses_part(client, monkeypatch):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://feed/version.json"])
    payload = b"hello-" * 100
    sha = hashlib.sha256(payload).hexdigest()
    manifest = signed_manifest({"version": "9.9.9", "notes": "n", "size": len(payload), "sha256": sha,
                "url": "http://mirror/Setup.exe"})
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: manifest)
    client.post("/api/update/check", json={})
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "available"

    calls = []

    def flaky(url, dest, on_progress=None, timeout=30.0, resume=True):
        calls.append(resume)
        mode = "ab" if resume else "wb"
        with open(dest, mode) as f:
            f.write(payload[:100] if len(calls) == 1 else payload[100:])
        if len(calls) == 1:
            raise IOError("网络中断")

    monkeypatch.setattr(update_mod, "_download_file", flaky)
    monkeypatch.setattr(update_mod, "RETRY_DELAY", 0.01)
    r = client.post("/api/update/download", json={}).json()
    assert r["state"] == "downloading"
    st = _wait_update(lambda s: s["state"] != "downloading")
    assert st["state"] == "ready" and calls == [True, True]
    with open(st["file"], "rb") as f:
        assert f.read() == payload


def test_update_prefers_last_good_feed(client, monkeypatch):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://a", "http://b"])
    store.set_preference(update_mod.FEED_PREF_KEY, "http://b")
    calls = []

    def fake(url, timeout=8.0):
        calls.append(url)
        return signed_manifest({"version": "1.1.21", "notes": "x", "size": 1, "sha256": "y", "mirrors": ["http://m"]})

    monkeypatch.setattr(update_mod, "_fetch_json", fake)
    client.post("/api/update/check", json={})
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "uptodate"
    assert calls == ["http://b"]
    assert store.preference(update_mod.FEED_PREF_KEY) == "http://b"

    # 上次可用的源快速失败 → 立即并行回退到其余源，并把偏好换成新的可用源
    def fake2(url, timeout=8.0):
        calls.append(url)
        if url == "http://b":
            raise RuntimeError("b down")
        return signed_manifest({"version": "1.1.21", "notes": "x", "size": 1, "sha256": "y", "mirrors": ["http://m"]})

    calls.clear()
    monkeypatch.setattr(update_mod, "_fetch_json", fake2)
    client.post("/api/update/check", json={})
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "uptodate"
    assert calls[0] == "http://b" and "http://a" in calls
    assert store.preference(update_mod.FEED_PREF_KEY) == "http://a"


def test_installer_args_silent_and_interactive(monkeypatch, tmp_path):
    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    args, log_path = update_mod._installer_args("C:/x/Setup.exe", silent=True)
    assert args[0] == "C:/x/Setup.exe"
    assert "/SILENT" in args and "/CLOSEAPPLICATIONS" in args and "/NORESTART" in args
    assert any(a.startswith("/LOG=") for a in args) and log_path.endswith("upgrade.log")
    assert not any(a.startswith("/RELAUNCH=") for a in args)  # 6.0.5 不支持，重启由 installer.iss [Run] 负责
    args2, _ = update_mod._installer_args("C:/x/Setup.exe", silent=False)
    assert args2 == ["C:/x/Setup.exe"]
    assert update_mod._silent_install_supported() is False  # 测试态非冻结版


# ---------------- 备份 / 数据库 ----------------
def test_backup_database_snapshot_and_prune(client, tmp_path):
    client.post("/api/settings", json={"autoSftp": False})
    store.save_kb_custom([{"id": "k1", "title": "备份测试"}])
    store.append_audit({"proto": "ssh", "action": "write", "ok": True})
    r = client.get("/api/backup/database")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.sqlite3")
    assert "attachment" in r.headers.get("content-disposition", "")
    data = r.content
    assert data[:16] == b"SQLite format 3\x00"
    assert r.headers.get("x-backup-size") == str(len(data))
    snap = tmp_path / "snap.sqlite3"
    snap.write_bytes(data)
    con = sqlite3.connect(str(snap))
    try:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        row = con.execute("SELECT value FROM kv WHERE key='settings'").fetchone()
        assert row is not None and '"autoSftp": false' in row[0]
        assert len(con.execute("SELECT data FROM kb_custom").fetchall()) == 1
        assert con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] >= 1
    finally:
        con.close()
    for _ in range(6):
        assert client.get("/api/backup/database").status_code == 200
    backups = list((tmp_path / "backups").glob("UltimateToolWeb-backup-*.sqlite3"))
    assert len(backups) <= 5
    assert not list((tmp_path / "backups").glob(".snapshot-*.tmp"))


def test_shutdown_checkpoints_wal(tmp_path, monkeypatch):
    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    store.reset_all_for_tests()
    store.save_settings({"autoSftp": False})
    store.append_audit({"proto": "x", "action": "a", "ok": True})
    wal = tmp_path / "data.sqlite3-wal"
    assert wal.exists()
    db.shutdown()
    assert (not wal.exists()) or wal.stat().st_size == 0
    assert store.settings()["autoSftp"] is False  # 重开后数据仍在
    db.shutdown()


# ---------------- 日志 ----------------
def test_logging_writes_and_rotates(tmp_path, monkeypatch):
    from app import logging_conf

    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    logger = logging_conf.setup_logging(level=logging.INFO, max_bytes=320, backup_count=2)
    for i in range(40):
        logger.info("测试日志 %02d %s", i, "x" * 24)
    for h in logging.getLogger("utw").handlers:
        try:
            h.flush()
        except Exception:
            pass
    log_file = tmp_path / logging_conf.LOG_NAME
    assert log_file.exists() and log_file.stat().st_size <= 320 + 120
    assert (tmp_path / (logging_conf.LOG_NAME + ".1")).exists()
    assert "测试日志 39" in log_file.read_text(encoding="utf-8")


def test_desktop_log_stream_rotates(tmp_path):
    from app.logging_conf import RotatingStream

    p = tmp_path / "desktop.log"
    st = RotatingStream(p, max_bytes=60, backup_count=1)
    try:
        assert st.isatty() is False
        for i in range(12):
            st.write(f"line {i} " + "y" * 12 + "\n")
        assert p.exists() and p.stat().st_size <= 60
        assert (tmp_path / "desktop.log.1").exists()
        assert "line 11" in p.read_text(encoding="utf-8")
    finally:
        st.close()


# ---------------- 桌面壳辅助 ----------------
def test_single_instance_mutex_and_switches(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("仅 Windows")
    import argparse

    import desktop

    monkeypatch.setattr(desktop, "_MUTEX_NAME", "Local\\UTW_Test_" + uuid.uuid4().hex)
    h1, created1, _ = desktop._create_named_mutex()
    try:
        assert created1 is True
        h2, created2, err2 = desktop._create_named_mutex()
        try:
            assert created2 is False and err2 == desktop._ERROR_ALREADY_EXISTS
        finally:
            desktop._close_handle(h2)
    finally:
        desktop._close_handle(h1)

    ns = argparse.Namespace(port=0, no_window=False)
    monkeypatch.delenv("UTW_WEBVIEW_DEBUG_PORT", raising=False)
    monkeypatch.delenv("UTW_SINGLE_INSTANCE", raising=False)
    assert desktop._single_instance_active(ns) is False  # 源码运行默认不启用
    monkeypatch.setenv("UTW_SINGLE_INSTANCE", "1")
    assert desktop._single_instance_active(ns) is True
    monkeypatch.setenv("UTW_SINGLE_INSTANCE", "0")
    assert desktop._single_instance_active(ns) is False
    monkeypatch.setenv("UTW_SINGLE_INSTANCE", "1")
    monkeypatch.setenv("UTW_WEBVIEW_DEBUG_PORT", "9336")
    assert desktop._single_instance_active(ns) is False
    monkeypatch.delenv("UTW_WEBVIEW_DEBUG_PORT")
    assert desktop._single_instance_active(argparse.Namespace(port=8123, no_window=False)) is False


def test_sandbox_switch(monkeypatch):
    import desktop

    monkeypatch.setenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    monkeypatch.setenv("UTW_WEBVIEW_NO_SANDBOX", "1")
    assert desktop._apply_sandbox_workaround() is True
    assert "--no-sandbox" in os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]

    monkeypatch.setenv("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    monkeypatch.setenv("SANDBOX_SESSION_VFS_ENABLED", "1")
    monkeypatch.setenv("UTW_WEBVIEW_NO_SANDBOX", "0")
    assert desktop._apply_sandbox_workaround() is False
    assert "--no-sandbox" not in os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]

    monkeypatch.delenv("UTW_WEBVIEW_NO_SANDBOX")
    assert desktop._apply_sandbox_workaround() is True
    assert "--no-sandbox" in os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]


# ---------------- 杂项接口 ----------------
def test_open_url_endpoint(client, monkeypatch):
    from app.routers import common

    assert client.post("/api/open-url", json={"url": "file:///C:/Windows"}).status_code == 400
    assert client.post("/api/open-url", json={}).status_code == 400
    opened: list = []
    monkeypatch.setattr(common.os, "startfile", lambda u: opened.append(u), raising=False)
    r = client.post("/api/open-url", json={"url": "https://ooohhhxxx.github.io/tool-site-web/"}).json()
    assert r == {"ok": True} and opened == ["https://ooohhhxxx.github.io/tool-site-web/"]
