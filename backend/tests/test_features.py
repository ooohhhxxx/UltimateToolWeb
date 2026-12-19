# -*- coding: utf-8 -*-
"""知识库 / 场景编排 / HTTP 调试 / 在线更新 / 设置契约 测试。"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


# ---------------- 设置 ----------------
def test_settings_flat_and_partial_patch(client):
    r = client.get("/api/settings").json()
    assert r["ok"] and r["reconnect"] is True
    assert r["darkTheme"] is False and r["sshSnippets"] == []

    r = client.post("/api/settings", json={"darkTheme": True, "modbusForm": {"host": "10.0.0.9"}}).json()
    assert r["ok"] and r["darkTheme"] is True and r["modbusForm"] == {"host": "10.0.0.9"}
    r = client.get("/api/settings").json()
    assert r["darkTheme"] is True and r["modbusForm"]["host"] == "10.0.0.9"
    assert r["reconnect"] is True  # 未被覆盖


def test_health_reports_ssh_sessions(client):
    d = client.get("/api/health").json()
    assert d["ok"] and d["version"] == "1.1.9" and d["ssh_sessions"] == 0


# ---------------- 知识库 ----------------
def test_kb_builtin_list_search_and_match(client):
    d = client.get("/api/kb/list").json()
    assert d["ok"] and d["total"] >= 15 and any(e["builtin"] == 1 for e in d["entries"])

    d = client.get("/api/kb/list", params={"q": "超时", "protocol": "ssh"}).json()
    assert d["ok"] and d["entries"] and all(e["protocol"] in ("ssh", "any") for e in d["entries"])

    d = client.get("/api/kb/match", params={"protocol": "s7", "text": "S7 读取失败：DB 不存在"}).json()
    assert d["ok"] and d["matches"]
    assert any("DB" in m["title"] for m in d["matches"])
    assert all(m["protocol"] in ("s7", "any") for m in d["matches"])


def test_kb_custom_crud_and_builtin_protection(client):
    builtin_id = client.get("/api/kb/list").json()["entries"][0]["id"]
    assert builtin_id.startswith("builtin-")
    assert client.get(f"/api/kb/{builtin_id}").json()["ok"] is True
    assert client.delete(f"/api/kb/{builtin_id}").status_code == 400

    # 用内置 id 保存不会覆盖内置条目，而是新建
    r = client.post("/api/kb/save", json={"id": builtin_id, "title": "我的超时处理", "protocol": "ssh",
                                          "symptoms": "超时", "cause": "c", "remedy": "r", "tags": "超时,ssh"}).json()
    assert r["ok"] and not r["id"].startswith("builtin-") and r["builtin"] == 0
    kid = r["id"]

    r = client.post("/api/kb/save", json={"id": kid, "title": "我的超时处理 v2", "protocol": "ssh"}).json()
    assert r["ok"] and r["title"] == "我的超时处理 v2"

    d = client.get("/api/kb/list", params={"q": "v2"}).json()
    assert any(e["id"] == kid for e in d["entries"])

    # 自定义条目可参与匹配
    m = client.get("/api/kb/match", params={"protocol": "ssh", "text": "又超时了"}).json()["matches"]
    assert any(e["id"] == kid for e in m)

    assert client.post("/api/kb/save", json={"title": "  "}).status_code == 400
    assert client.delete(f"/api/kb/{kid}").json()["ok"] is True
    assert client.get(f"/api/kb/{kid}").status_code == 400


# ---------------- 场景编排 ----------------
def _wait_scenario_done(client, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = client.get("/api/scenario/status").json()
        if not st["running"]:
            return st
        time.sleep(0.05)
    raise AssertionError("场景运行超时")


def test_scenario_crud(client):
    r = client.get("/api/scenario/types").json()
    keys = [t["key"] for t in r["types"]]
    assert r["ok"] and "ssh_exec" in keys and "http_request" in keys and r["max_steps"] == 50
    assert r["conn"]["modbus"] is False and r["readonly"] is False

    payload = {"name": "冒烟", "description": "d", "steps": [
        {"type": "wait", "params": {"ms": 1}},
        {"type": "modbus_read", "params": {"kind": "holding", "addr": 0, "count": 1},
         "expect": {"op": "eq", "value": "1"}},
    ]}
    r = client.post("/api/scenario/save", json=payload).json()
    assert r["ok"] and r["id"]
    sid = r["id"]

    lst = client.get("/api/scenario/list").json()
    assert any(s["id"] == sid and s["steps_count"] == 2 for s in lst["scenarios"])
    got = client.get(f"/api/scenario/{sid}").json()
    assert got["ok"] and got["name"] == "冒烟" and len(got["steps"]) == 2

    r = client.post("/api/scenario/save", json={**payload, "id": sid, "name": "冒烟2"}).json()
    assert r["ok"] and r["id"] == sid
    assert client.get(f"/api/scenario/{sid}").json()["name"] == "冒烟2"

    assert client.post("/api/scenario/save", json={"name": "bad", "steps": [{"type": "nope"}]}).status_code == 400
    assert client.delete(f"/api/scenario/{sid}").json()["ok"] is True
    assert client.get(f"/api/scenario/{sid}").status_code == 400


def test_scenario_run_pass_with_variable_and_assert(client, monkeypatch):
    from app.services import scenario as sc_mod

    calls = []

    def fake_exec(sid, cmd, timeout=15):
        calls.append(cmd)
        if "exit 3" in cmd:
            return {"ok": True, "exit_status": 3, "stdout": "", "stderr": "boom"}
        return {"ok": True, "exit_status": 0, "stdout": cmd.replace("echo ", "") + "\n", "stderr": ""}

    monkeypatch.setattr(sc_mod.ssh, "exec", fake_exec)

    scenario = {"id": "", "name": "变量与断言", "steps": [
        {"id": "a", "type": "wait", "name": "等待", "params": {"ms": 5}},
        {"id": "b", "type": "ssh_exec", "name": "取版本", "params": {"cmd": "echo hello"},
         "save_as": "greeting", "expect": {"op": "contains", "value": "hello"}, "retries": 0, "timeout": 5},
        {"id": "c", "type": "ssh_exec", "name": "拼变量", "params": {"cmd": "echo ${greeting} world"},
         "expect": {"op": "regex", "value": "hello\\s+world"}},
        {"id": "d", "type": "ssh_exec", "name": "数值断言", "params": {"cmd": "echo 42"},
         "expect": {"op": "between", "value": "40", "value2": "45"}},
    ]}
    r = client.post("/api/scenario/run", json={"scenario": scenario}).json()
    assert r["ok"] and r["run_id"]
    st = _wait_scenario_done(client)
    run = st["run"]
    assert run["verdict"] == "pass" and run["passed"] == 4 and run["failed"] == 0
    assert [s["status"] for s in run["steps"]] == ["ok", "ok", "ok", "ok"]
    assert run["steps"][1]["subject"] == "hello"
    assert calls[1] == "echo hello world"

    detail = client.get(f"/api/scenario/runs/{r['run_id']}").json()
    assert detail["ok"] and detail["id"] == r["run_id"] and detail["verdict"] == "pass"
    rep = client.get(f"/api/scenario/runs/{r['run_id']}/report").json()
    assert rep["ok"] and "场景运行报告" in rep["markdown"] and rep["filename"].endswith(".md")
    lst = client.get("/api/scenario/runs", params={"limit": 10}).json()
    assert any(x["id"] == r["run_id"] for x in lst["runs"])


def test_scenario_fail_skips_rest_and_attaches_kb(client, monkeypatch):
    from app.services import scenario as sc_mod

    monkeypatch.setattr(sc_mod.ssh, "exec", lambda sid, cmd, timeout=15: {
        "ok": True, "exit_status": 0, "stdout": "connection timed out\n", "stderr": ""})

    scenario = {"name": "失败链路", "steps": [
        {"id": "1", "type": "ssh_exec", "name": "会失败", "params": {"cmd": "echo x"},
         "expect": {"op": "eq", "value": "ok"}},
        {"id": "2", "type": "wait", "name": "不该执行", "params": {"ms": 1}},
    ]}
    r = client.post("/api/scenario/run", json={"scenario": scenario}).json()
    assert r["ok"]
    run = _wait_scenario_done(client)["run"]
    assert run["verdict"] == "fail" and run["passed"] == 0 and run["failed"] == 1
    assert [s["status"] for s in run["steps"]] == ["fail", "skipped"]
    assert "期望等于" in run["steps"][0]["error"]
    assert run["steps"][0]["kb"], "失败步骤应带诊断建议"
    assert "超时" in run["steps"][0]["kb"][0]["title"] or "timed out" in run["steps"][0]["subject"]

    rep = client.get(f"/api/scenario/runs/{r['run_id']}/report").json()["markdown"]
    assert "失败与诊断" in rep


def test_scenario_readonly_blocks_write_step(client, monkeypatch):
    from app.services import scenario as sc_mod

    monkeypatch.setattr(sc_mod.modbus, "write", lambda *a, **k: {"ok": True, "value": 1})
    client.post("/api/audit/readonly", json={"readonly": True})
    try:
        scenario = {"name": "只读拦截", "steps": [
            {"id": "1", "type": "modbus_write", "name": "写寄存器", "params": {"kind": "holding", "addr": 0, "value": 1}},
        ]}
        r = client.post("/api/scenario/run", json={"scenario": scenario}).json()
        assert r["ok"]
        run = _wait_scenario_done(client)["run"]
        assert run["verdict"] == "fail" and run["steps"][0]["status"] == "error"
        assert "只读模式" in run["steps"][0]["error"]
        assert any("只读" in k["title"] for k in run["steps"][0]["kb"])
    finally:
        client.post("/api/audit/readonly", json={"readonly": False})


# ---------------- HTTP 调试 ----------------
class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _respond(self, payload: bytes, ctype: str = "application/json", status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Echo-Request-Id", self.headers.get("X-lr-request-id", ""))
        self.send_header("X-Echo-Body", self.headers.get("X-lr-echo", ""))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/bin":
            self._respond(bytes(range(256)), ctype="application/octet-stream")
            return
        self._respond(json.dumps({"path": self.path, "method": "GET"}).encode())

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n)
        if self.path == "/bin":
            self._respond(bytes(range(256)), ctype="application/octet-stream")
            return
        self._respond(json.dumps({"echo": body.decode("utf-8", "replace"),
                                  "rid": self.headers.get("X-lr-request-id", "")}).encode())


@pytest.fixture()
def http_srv():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def test_http_send_success_history_and_templates(client, http_srv):
    tpl = client.get("/api/http/templates").json()
    assert tpl["ok"] and len(tpl["templates"]) >= 3
    assert all({"id", "name", "method", "path"} <= set(t) for t in tpl["templates"])

    r = client.post("/api/http/send", json={
        "method": "POST", "url": http_srv + "/echo", "headers": {"Content-Type": "application/json"},
        "body": '{"a":1}', "timeout": 5, "insecure": False, "auto_request_id": True, "save_history": True,
    })
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True and d["status"] == 200 and d["body_bytes"] > 0
    assert d["headers"]["x-echo-request-id"] == d["request_id"] and len(d["request_id"]) == 36
    payload = json.loads(d["body"])
    assert payload["echo"] == '{"a":1}' and payload["rid"] == d["request_id"]
    assert d["binary"] is False and d["truncated"] is False and d["elapsed_ms"] >= 0

    hist = client.get("/api/http/history", params={"limit": 5}).json()
    assert hist["ok"] and hist["items"] and hist["items"][0]["ok"] is True
    hid = hist["items"][0]["id"]
    detail = client.get(f"/api/http/history/{hid}").json()
    assert detail["ok"] and detail["req_body"] == '{"a":1}' and detail["method"] == "POST"
    assert detail["req_headers"]["Content-Type"] == "application/json"

    # 手动指定 request-id 时保留手填值
    d2 = client.post("/api/http/send", json={
        "method": "GET", "url": http_srv + "/ping", "headers": {"x-lr-request-id": "manual-123"},
        "auto_request_id": True, "save_history": True,
    }).json()
    assert d2["ok"] and d2["request_id"] == "manual-123"
    assert d2["headers"]["x-echo-request-id"] == "manual-123"

    # 二进制响应按 HEX 展示
    d3 = client.post("/api/http/send", json={"method": "GET", "url": http_srv + "/bin", "save_history": False}).json()
    assert d3["ok"] and d3["binary"] is True and "00 01 02" in d3["body"]

    assert client.delete("/api/http/history").json()["ok"] is True
    assert client.get("/api/http/history").json()["items"] == []


def test_http_send_transport_failure_is_200_result(client):
    r = client.post("/api/http/send", json={"method": "GET", "url": "http://127.0.0.1:1/x",
                                            "timeout": 1, "save_history": True})
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is False and "请求失败" in d["error"]
    hist = client.get("/api/http/history").json()["items"]
    assert hist and hist[0]["ok"] is False
    # 输入校验类错误仍走 400
    assert client.post("/api/http/send", json={"method": "GET", "url": "ftp://x"}).status_code == 400


def test_http_settings_roundtrip(client):
    r = client.post("/api/http/settings", json={"form": {"host": "10.1.2.3", "insecure": True}}).json()
    assert r["ok"] and r["form"]["host"] == "10.1.2.3"
    assert client.get("/api/http/settings").json()["form"]["insecure"] is True


# ---------------- 在线更新 ----------------
def _wait_update_done(client, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = client.get("/api/update/status").json()
        if st["state"] not in ("checking", "downloading"):
            return st
        time.sleep(0.05)
    raise AssertionError("更新任务超时")


def test_update_check_download_install(client, monkeypatch):
    from app.services import update as up_mod

    mgr = up_mod.manager
    monkeypatch.setattr(mgr, "_state", dict(mgr._state))
    mgr._urls = []
    mgr._installer_path = ""

    st = client.get("/api/update/status").json()
    assert st["ok"] and st["state"] == "idle" and st["current_version"] == "1.1.9"

    # 1) 线上更新版本
    monkeypatch.setattr(up_mod, "_fetch_json", lambda url, timeout=10.0: {
        "version": "1.2.0", "url": "https://example.invalid/setup.exe", "size": 12345,
        "notes": "测试版本", "sha256": "",
    })
    r = client.post("/api/update/check").json()
    assert r["ok"] and r["state"] == "checking"
    st = _wait_update_done(client)
    assert st["state"] == "available" and st["latest_version"] == "1.2.0" and st["size"] == 12345
    assert st["notes"] == "测试版本"

    # 2) 下载
    def fake_download(url, dest, on_progress=None, timeout=30.0):
        with open(dest, "wb") as f:
            f.write(b"MZ" + b"\0" * 100)
        if on_progress:
            on_progress(50, 100)
            on_progress(102, 102)

    monkeypatch.setattr(up_mod, "_download_file", fake_download)
    r = client.post("/api/update/download").json()
    assert r["ok"] and r["state"] == "downloading"
    st = _wait_update_done(client)
    assert st["state"] == "ready" and st["progress"] == 100

    # 3) 安装（不真的启动进程）
    launched = []
    monkeypatch.setattr(up_mod, "_launch_installer", lambda p: launched.append(p) or True)
    r = client.post("/api/update/install").json()
    assert r["ok"] and r["state"] == "installing" and len(launched) == 1 and launched[0].endswith(".exe")

    # 4) 已是最新
    mgr._state.update(state="idle")
    monkeypatch.setattr(up_mod, "_fetch_json", lambda url, timeout=10.0: {"version": "1.1.9", "url": "x"})
    client.post("/api/update/check")
    st = _wait_update_done(client)
    assert st["state"] == "uptodate" and st["latest_version"] == "1.1.9"


def test_update_check_all_feeds_fail(client, monkeypatch):
    from app.services import update as up_mod

    mgr = up_mod.manager
    monkeypatch.setattr(mgr, "_state", dict(mgr._state))
    mgr._state.update(state="idle")

    def boom(url, timeout=10.0):
        raise RuntimeError("network down")

    monkeypatch.setattr(up_mod, "_fetch_json", boom)
    monkeypatch.setattr(mgr, "feeds", lambda: ["https://a.invalid/v.json", "https://b.invalid/v.json"])
    client.post("/api/update/check")
    st = _wait_update_done(client)
    assert st["state"] == "error" and "检查更新失败" in st["message"]

    # 非 available 状态点下载不会启动任务
    r = client.post("/api/update/download").json()
    assert r["ok"] and r["state"] == "error"
    # 未就绪时安装返回 error 状态（HTTP 200）
    r = client.post("/api/update/install")
    assert r.status_code == 200 and r.json()["state"] == "error"


def test_version_compare_helpers():
    from app.services.update import _is_newer, _ver_tuple
    assert _ver_tuple("v1.2.10") == (1, 2, 10)
    assert _is_newer("1.2.0", "1.1.9") and not _is_newer("1.1.9", "1.1.9")
    assert _is_newer("1.10.0", "1.9.9") and _is_newer("1.1.10", "1.1.9") and not _is_newer("1.1.9", "1.1.10")
