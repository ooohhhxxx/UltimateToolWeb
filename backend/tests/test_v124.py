# -*- coding: utf-8 -*-
"""v1.1.24 能力测试：下载保存位置（downloadDir / 另存为对话框 / 回退浏览器）与文件夹选择。"""
from __future__ import annotations

import os
from urllib.parse import quote

import pytest

from app import store
from app.contract import ApiError
from app.services import downloads, filedlg
from app.services.ssh import SSHSession, manager as ssh


def _add_session(sid: str, client=None):
    sess = SSHSession(id=sid, host="10.0.0.9", port=22, username="root", encoding="utf-8",
                      label="10.0.0.9:22", connected=True, client=client or object(), sftp=None, chan=None)
    ssh._sessions[sid] = sess
    return sess


def _fake_exec(payload: bytes):
    """v1.1.26：wc 探测走 exec，cat 流式读取走 exec_bytes。"""
    def fake(sid, cmd, timeout=15, stop_evt=None, allow_readonly=False):
        if cmd.startswith("wc -c < "):
            return {"status": 0, "out": f"{len(payload)}\n", "err": ""}
        return {"status": 1, "out": "", "err": "unexpected"}

    def fake_bytes(sid, cmd, timeout=60.0, stop_evt=None, max_bytes=None):
        assert cmd.startswith("cat < ")
        return 0, payload, b""

    fake.bytes = fake_bytes
    return fake


def test_settings_download_dir_default_and_normalize(client, tmp_path):
    s = client.get("/api/settings").json()
    assert s["downloadDir"] == ""
    raw = str(tmp_path / "dl") + "/"
    assert client.post("/api/settings", json={"downloadDir": raw}).json() == {"ok": True}
    assert client.get("/api/settings").json()["downloadDir"] == str(tmp_path / "dl")
    # 纯空白 / 含 NUL 清空为「每次询问」
    client.post("/api/settings", json={"downloadDir": "   "})
    assert client.get("/api/settings").json()["downloadDir"] == ""
    assert store.normalize_download_dir("bad\x00path") == ""
    assert store.normalize_download_dir("C:\\") == "C:\\"
    assert store.normalize_download_dir("D:\\a\\b\\") == "D:\\a\\b"
    # 展开环境变量
    os.environ["UTW_DL_TEST"] = str(tmp_path)
    try:
        assert store.normalize_download_dir("%UTW_DL_TEST%") == str(tmp_path)
    finally:
        os.environ.pop("UTW_DL_TEST", None)


def test_sanitize_and_unique_name(tmp_path):
    assert downloads.sanitize_name('a<b>c:d"e|f?g*.txt') == "a_b_c_d_e_f_g_.txt"
    assert downloads.sanitize_name("CON.txt") == "_CON.txt"
    assert downloads.sanitize_name("LPT9") == "_LPT9"
    assert downloads.sanitize_name("  trailing.  ") == "trailing"
    assert downloads.sanitize_name("../..") == "download.bin"
    assert downloads.sanitize_name("/devinfo/太阳能 数据.json") == "太阳能 数据.json"
    d = tmp_path
    (d / "f.txt").write_text("1", encoding="utf-8")
    (d / "f (2).txt").write_text("2", encoding="utf-8")
    assert downloads.unique_path(str(d), "f.txt").name == "f (3).txt"
    assert downloads.unique_path(str(d), "new.txt").name == "new.txt"


def test_ssh_download_saves_to_configured_dir_and_auto_renames(client, tmp_path, monkeypatch):
    sid = "a" * 32
    payload = '{"solar": 42}\n'.encode("utf-8")
    _add_session(sid)
    _fe = _fake_exec(payload)
    monkeypatch.setattr(ssh, "exec", _fe)
    monkeypatch.setattr(ssh, "exec_bytes", _fe.bytes)
    dl_dir = tmp_path / "downloads"
    client.post("/api/settings", json={"downloadDir": str(dl_dir)})
    try:
        r = client.post("/api/ssh/download", json={"session_id": sid, "path": "/devinfo/太阳能 数据.json"})
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["saved"] is True and j["size"] == len(payload) and j["auto_dir"] is True
        assert j["name"] == "太阳能 数据.json" and j["path"] == str(dl_dir / "太阳能 数据.json")
        assert open(j["path"], "rb").read() == payload
        # 同名再下一次：不覆盖，自动改名 (2)
        j2 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/devinfo/太阳能 数据.json"}).json()
        assert j2["name"] == "太阳能 数据 (2).json" and open(j2["path"], "rb").read() == payload
        # 远端文件名含 Windows 非法字符
        j3 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/x/a:b?.txt"}).json()
        assert j3["name"] == "a_b_.txt" and os.path.isfile(j3["path"])
        # 下载目录不存在时自动创建
        client.post("/api/settings", json={"downloadDir": str(tmp_path / "new" / "deep")})
        j4 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/x/ok.bin"}).json()
        assert j4["saved"] is True and os.path.isfile(j4["path"])
    finally:
        ssh._sessions.pop(sid, None)


def test_ssh_download_dialog_cancel_fallback_and_errors(client, tmp_path, monkeypatch):
    sid = "b" * 32
    payload = b"bin\x00data\xff"
    _add_session(sid)
    _fe = _fake_exec(payload)
    monkeypatch.setattr(ssh, "exec", _fe)
    monkeypatch.setattr(ssh, "exec_bytes", _fe.bytes)
    client.post("/api/settings", json={"downloadDir": ""})
    try:
        # 另存为对话框：用户选择路径
        chosen = tmp_path / "picked" / "out.bin"
        seen = {}

        def fake_dlg(title, name, initial):
            seen.update(title=title, name=name, initial=initial)
            return str(chosen)

        monkeypatch.setattr(filedlg, "is_supported", lambda: True)
        monkeypatch.setattr(filedlg, "save_file_dialog", fake_dlg)
        j = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/fw.bin"}).json()
        assert j["saved"] is True and j["auto_dir"] is False and j["path"] == str(chosen)
        assert open(chosen, "rb").read() == payload
        assert seen["title"] == "保存远程文件" and seen["name"] == "fw.bin" and seen["initial"]
        # 记住上次选择目录
        assert store.preference(downloads.LAST_DIR_PREF) == str(tmp_path / "picked")

        # 用户取消：不落盘、返回 canceled
        monkeypatch.setattr(filedlg, "save_file_dialog", lambda title, name, initial: None)
        j2 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/fw.bin"}).json()
        assert j2["canceled"] is True and "path" not in j2 and j2["name"] == "fw.bin"
        # 对话框异常：回退浏览器
        def boom(*a, **k):
            raise RuntimeError("no desktop")

        monkeypatch.setattr(filedlg, "save_file_dialog", boom)
        j3 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/fw.bin"}).json()
        assert j3["fallback"] is True and j3["name"] == "fw.bin" and j3["size"] == len(payload)
        # 非 Windows：回退浏览器
        monkeypatch.setattr(filedlg, "is_supported", lambda: False)
        j4 = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/fw.bin"}).json()
        assert j4["fallback"] is True
        # 配置的目录被同名文件占用（不是文件夹）→ 明确报错
        client.post("/api/settings", json={"downloadDir": str(tmp_path / "afile")})
        (tmp_path / "afile").write_text("x", encoding="utf-8")
        before = os.path.getmtime(tmp_path / "afile")
        r = client.post("/api/ssh/download", json={"session_id": sid, "path": "/data/fw.bin"})
        assert r.status_code == 400 and "下载路径" in r.json()["error"]
        assert os.path.getmtime(tmp_path / "afile") == before
    finally:
        ssh._sessions.pop(sid, None)


class _Sess:
    def host_label(self):
        return "10.0.0.9:22"


def test_sftp_download_save_streams_and_verifies_size(client, tmp_path, monkeypatch):
    payload = bytes(range(256)) * 40
    calls = []

    def fake_iter(sid, path):
        calls.append((sid, path))
        chunks = [payload[i:i + 1024] for i in range(0, len(payload), 1024)]
        return _Sess(), len(payload), iter(chunks), "remote data.json"

    monkeypatch.setattr(ssh, "sftp_download_iter", fake_iter)
    client.post("/api/settings", json={"downloadDir": str(tmp_path)})
    try:
        r = client.post("/api/sftp/download-save", json={"session_id": "c" * 32, "path": "/devinfo/remote data.json"})
        assert r.status_code == 200
        j = r.json()
        assert j["saved"] is True and j["size"] == len(payload) and j["name"] == "remote data.json"
        assert open(j["path"], "rb").read() == payload
        assert calls == [("c" * 32, "/devinfo/remote data.json")]
        logs = [l for l in client.get("/api/audit/logs", params={"proto": "sftp"}).json()["logs"] if l["action"] == "download"]
        assert logs and "/devinfo/remote data.json" in logs[0]["target"]
    finally:
        monkeypatch.undo()

    # 远端声明的字节数与实际流出不一致：报错并删除半截文件
    def short_iter(sid, path):
        return _Sess(), 5000, iter([b"short"]), "bad.bin"

    monkeypatch.setattr(ssh, "sftp_download_iter", short_iter)
    r = client.post("/api/sftp/download-save", json={"session_id": "c" * 32, "path": "/x/bad.bin"})
    assert r.status_code == 400 and "下载不完整" in r.json()["error"]
    assert not (tmp_path / "bad.bin").exists()


def test_sftp_download_save_cancel_and_fallback(client, tmp_path, monkeypatch):
    payload = b"data"

    def fake_iter(sid, path):
        return _Sess(), len(payload), iter([payload]), "f.bin"

    monkeypatch.setattr(ssh, "sftp_download_iter", fake_iter)
    client.post("/api/settings", json={"downloadDir": ""})
    monkeypatch.setattr(filedlg, "is_supported", lambda: True)
    monkeypatch.setattr(filedlg, "save_file_dialog", lambda *a, **k: None)
    j = client.post("/api/sftp/download-save", json={"session_id": "d" * 32, "path": "/f.bin"}).json()
    assert j["canceled"] is True and "path" not in j
    monkeypatch.setattr(filedlg, "is_supported", lambda: False)
    j2 = client.post("/api/sftp/download-save", json={"session_id": "d" * 32, "path": "/f.bin"}).json()
    assert j2["fallback"] is True


def test_blob_download_save_api_cancel_fallback_and_errors(client, tmp_path, monkeypatch):
    dl_dir = tmp_path / "blobs"
    client.post("/api/settings", json={"downloadDir": str(dl_dir)})
    headers = {"Content-Type": "application/octet-stream", "X-Filename": quote("备份 报告.json", safe="")}
    r = client.post("/api/download/save", content=b'{"ok":1}', headers=headers)
    assert r.status_code == 200
    j = r.json()
    assert j["saved"] is True and j["name"] == "备份 报告.json" and j["size"] == 8
    assert open(j["path"], "rb").read() == b'{"ok":1}'
    # 缺少 X-Filename 用默认名；重名自动改名
    r2 = client.post("/api/download/save", content=b"x")
    assert r2.json()["name"] == "download.bin"
    r3 = client.post("/api/download/save", content=b"y", headers={"X-Filename": "download.bin"})
    assert r3.json()["name"] == "download (2).bin"

    # 取消 / 回退
    client.post("/api/settings", json={"downloadDir": ""})
    monkeypatch.setattr(filedlg, "is_supported", lambda: True)
    monkeypatch.setattr(filedlg, "save_file_dialog", lambda *a, **k: None)
    jc = client.post("/api/download/save", content=b"x", headers={"X-Filename": "a.zip"}).json()
    assert jc["canceled"] is True and jc["name"] == "a.zip"
    monkeypatch.setattr(filedlg, "is_supported", lambda: False)
    jf = client.post("/api/download/save", content=b"x", headers={"X-Filename": "a.zip"}).json()
    assert jf["fallback"] is True and jf["name"] == "a.zip"

    # 配置路径不可用（同名普通文件占位）→ 400 明确提示
    occupied = tmp_path / "occupied.bin"
    occupied.write_text("x", encoding="utf-8")
    client.post("/api/settings", json={"downloadDir": str(occupied)})
    monkeypatch.setattr(filedlg, "is_supported", lambda: True)
    r_err = client.post("/api/download/save", content=b"x", headers={"X-Filename": "occupied.bin"})
    assert r_err.status_code == 400 and "下载路径" in r_err.json()["error"]


def test_dialog_pick_folder_api(client, tmp_path, monkeypatch):
    seen = {}

    def fake_pick(title, initial):
        seen.update(title=title, initial=initial)
        return str(tmp_path / "picked dir")

    monkeypatch.setattr(filedlg, "is_supported", lambda: True)
    monkeypatch.setattr(filedlg, "pick_folder_dialog", fake_pick)
    client.post("/api/settings", json={"downloadDir": str(tmp_path / "dl") + "/"})
    r = client.post("/api/dialog/pick-folder", json={"current": ""}).json()
    assert r == {"ok": True, "path": str(tmp_path / "picked dir")} and seen["title"] == "选择下载目录"
    assert seen["initial"] == str(tmp_path / "dl")

    # 传入 current 优先于设置
    client.post("/api/dialog/pick-folder", json={"current": str(tmp_path / "other")})
    assert seen["initial"] == str(tmp_path / "other")

    monkeypatch.setattr(filedlg, "pick_folder_dialog", lambda title, initial: None)
    assert client.post("/api/dialog/pick-folder", json={}).json() == {"ok": True, "canceled": True, "path": ""}

    monkeypatch.setattr(filedlg, "is_supported", lambda: False)
    r2 = client.post("/api/dialog/pick-folder", json={})
    assert r2.status_code == 400 and "不支持" in r2.json()["error"]


def test_prepare_target_raises_when_configured_dir_is_file(tmp_path, monkeypatch):
    f = tmp_path / "notadir"
    f.write_text("x", encoding="utf-8")
    store.save_settings({"downloadDir": str(f)})
    try:
        with pytest.raises(ApiError, match="下载路径不可用"):
            downloads.prepare_target("a.txt")
    finally:
        store.save_settings({"downloadDir": ""})
