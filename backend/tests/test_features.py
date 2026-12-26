# -*- coding: utf-8 -*-
"""功能层契约测试：场景编排、诊断知识库、HTTP 调试、在线更新。"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.services import http_client, scenario, update as update_mod
from app.services.scenario import manager as sc
from sig_helpers import TEST_PUB_B64, signed_manifest


# ---------------- 场景编排 ----------------
def _wait_done(client, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get("/api/scenario/status").json()
        if not st["running"]:
            return st
        time.sleep(0.05)
    raise AssertionError("场景运行超时")


def test_scenario_types_and_crud(client):
    t = client.get("/api/scenario/types").json()
    assert [x["key"] for x in t["types"]] == ["ssh_exec", "modbus_read", "modbus_write", "s7_read", "s7_write",
                                             "serial_exchange", "http_get", "http_request", "wait"]
    assert t["types"][0] == {"key": "ssh_exec", "label": "SSH 执行命令", "protocol": "ssh", "write": False}
    assert t["types"][1]["label"] == "Modbus 读寄存器" and t["types"][2]["write"] is True
    assert len(t["ops"]) == 12 and "contains" in t["ops"] and "between" in t["ops"]
    assert t["max_steps"] == 50 and t["readonly"] is False
    assert t["conn"] == {"ssh": 0, "modbus": False, "s7": False, "serial": False}

    body = {"name": "健康检查", "description": "d", "steps": [
        {"name": "等待", "type": "wait", "params": {"ms": 30}, "expect": {"op": "contains", "value": "等待"}},
        {"name": "第二步", "type": "http_get", "params": {"url": "http://127.0.0.1:1/x"}},
    ]}
    saved = client.post("/api/scenario/save", json=body).json()
    assert len(saved["id"]) == 10 and saved["name"] == "健康检查" and "updated" in saved
    st = saved["steps"][0]
    assert set(st) == {"id", "name", "type", "params", "save_as", "expect", "timeout", "retries",
                       "continue_on_fail", "enabled", "note"}
    assert st["timeout"] == 10.0 and st["enabled"] is True and st["retries"] == 0 and len(st["id"]) == 8
    assert saved["steps"][1]["params"]["url"] == "http://127.0.0.1:1/x"

    lst = client.get("/api/scenario/list").json()["scenarios"]
    assert lst and lst[0]["id"] == saved["id"] and lst[0]["steps"] == 2 and lst[0]["description"] == "d"
    assert client.get(f"/api/scenario/{saved['id']}").json()["name"] == "健康检查"

    sid = saved["id"]
    body2 = {**body, "id": sid, "name": "改名"}
    saved2 = client.post("/api/scenario/save", json=body2).json()
    assert saved2["id"] == sid and saved2["name"] == "改名" and len(client.get("/api/scenario/list").json()["scenarios"]) == 1

    assert client.delete(f"/api/scenario/{sid}").json() == {"ok": True}
    r = client.get(f"/api/scenario/{sid}")
    assert r.status_code == 404 and r.json()["error"] == f"场景不存在：{sid}"
    r = client.post("/api/scenario/run", json={"scenario": {"name": "空", "steps": []}})
    assert r.status_code == 400 and r.json()["error"] == "没有可运行的场景内容"


def test_scenario_run_pass_fail_disabled_and_report(client):
    sc_def = {"name": "运行自检", "steps": [
        {"name": "等一等", "type": "wait", "params": {"ms": 30}, "expect": {"op": "eq", "value": "等待 30ms"}},
        {"name": "再等等", "type": "wait", "params": {"ms": 10}, "expect": {"op": "contains", "value": "10ms"}},
    ]}
    r = client.post("/api/scenario/run", json={"scenario": sc_def}).json()
    assert len(r["run_id"]) == 12
    st = _wait_done(client)
    run = st["run"]
    assert run["name"] == "运行自检" and run["verdict"] == "pass" and run["total"] == 2 and run["passed"] == 2 and run["failed"] == 0
    assert run["trigger"] == "manual" and run["duration_ms"] >= 0 and "finished" in run
    assert [s["status"] for s in run["steps"]] == ["ok", "ok"]
    assert run["steps"][0]["subject"] == "等待 30ms" and all("run_id" not in s for s in run["steps"])

    rid = r["run_id"]
    detail = client.get(f"/api/scenario/runs/{rid}").json()
    assert detail["id"] == rid and all(s["run_id"] == rid for s in detail["steps"])
    assert detail["steps"][0]["idx"] == 0 and detail["steps"][1]["idx"] == 1
    runs = client.get("/api/scenario/runs", params={"limit": 5}).json()["runs"]
    assert runs[0]["id"] == rid and "steps" not in runs[0]

    rep = client.get(f"/api/scenario/runs/{rid}/report").json()
    assert rep["filename"].startswith("scenario-") and rep["filename"].endswith(".md")
    md = rep["markdown"]
    assert "# 场景报告：运行自检" in md and "✅ 通过" in md and "共 2，通过 2，失败 0" in md and "等待 30ms" in md

    # 断言失败：后续步骤不再执行，错误带「断言失败」，失败步骤挂 kb 建议
    fail_def = {"name": "失败自检", "steps": [
        {"name": "第一步", "type": "wait", "params": {"ms": 10}, "expect": {"op": "eq", "value": "NOT_MATCH"}},
        {"name": "不应执行", "type": "wait", "params": {"ms": 10}},
    ]}
    rid2 = client.post("/api/scenario/run", json={"scenario": fail_def}).json()["run_id"]
    st = _wait_done(client)
    run2 = st["run"]
    assert run2["verdict"] == "fail" and run2["total"] == 2 and run2["passed"] == 0 and run2["failed"] == 1
    assert len(run2["steps"]) == 1 and run2["steps"][0]["status"] == "fail"
    assert "断言失败" in run2["steps"][0]["error"] and isinstance(run2["steps"][0]["kb"], list)

    # 禁用步骤：不计入 steps / passed，但 total 仍是场景步骤总数
    dis_def = {"name": "禁用自检", "steps": [
        {"name": "启用", "type": "wait", "params": {"ms": 10}},
        {"name": "禁用", "type": "wait", "params": {"ms": 10}, "enabled": False},
    ]}
    rid3 = client.post("/api/scenario/run", json={"scenario": dis_def}).json()["run_id"]
    run3 = _wait_done(client)["run"]
    assert run3["verdict"] == "pass" and run3["total"] == 2 and run3["passed"] == 1 and run3["failed"] == 0
    assert len(run3["steps"]) == 1 and run3["steps"][0]["name"] == "启用"

    r = client.get("/api/scenario/runs/nope")
    assert r.status_code == 404 and "error" in r.json()
    assert client.post("/api/scenario/stop", json={}).json() == {"ok": True}


def test_scenario_variable_save_as_and_http_step(client, monkeypatch):
    calls = []

    def fake_request(body):
        calls.append(body["url"])
        return {"ok": True, "status": 200, "body": "TOKEN-123", "body_bytes": 9, "headers": {}}

    monkeypatch.setattr(scenario.http_client, "request", fake_request)
    sc_def = {"name": "变量", "steps": [
        {"name": "取令牌", "type": "http_get", "params": {"url": "http://x/api/token"}, "save_as": "tok",
         "expect": {"op": "contains", "value": "TOKEN"}},
        {"name": "带令牌", "type": "http_get", "params": {"url": "http://x/api/data?t=${tok}"},
         "expect": {"op": "eq", "value": "TOKEN-123"}},
    ]}
    rid = client.post("/api/scenario/run", json={"scenario": sc_def}).json()["run_id"]
    run = _wait_done(client)["run"]
    assert run["verdict"] == "pass" and run["passed"] == 2
    assert calls == ["http://x/api/token", "http://x/api/data?t=TOKEN-123"]
    assert run["steps"][0]["subject"] == "TOKEN-123"

    # HTTP 传输失败 → 步骤失败并带错误
    monkeypatch.setattr(scenario.http_client, "request", lambda body: {"ok": False, "error": "连接超时：网络不通或对方未响应"})
    rid2 = client.post("/api/scenario/run", json={"scenario": {"name": "失败HTTP", "steps": [
        {"name": "请求", "type": "http_get", "params": {"url": "http://x/y"}},
    ]}}).json()["run_id"]
    run2 = _wait_done(client)["run"]
    assert run2["verdict"] == "fail" and "连接超时" in run2["steps"][0]["error"]


# ---------------- 诊断知识库 ----------------
def test_kb_builtin_and_custom_crud(client):
    lst = client.get("/api/kb/list").json()
    assert lst["protocols"] == ["ssh", "modbus", "s7", "serial", "http", "any"]
    entries = lst["entries"]
    assert len(entries) == 13 and all(e["builtin"] == 1 for e in entries)
    assert entries[0]["id"] == 1 and entries[0]["slug"] == "ssh-sftp-eof-negotiation"
    assert set(entries[0]) == {"id", "slug", "title", "protocol", "symptoms", "cause", "remedy", "tags", "builtin", "updated"}

    d = client.get("/api/kb/1").json()
    assert d["title"].startswith("SSH 能登录但 SFTP")
    r = client.get("/api/kb/99999")
    assert r.status_code == 404 and r.json()["error"] == "条目不存在：99999"

    # 搜索 + 协议筛选
    q = client.get("/api/kb/list", params={"q": "超时", "protocol": "ssh"}).json()["entries"]
    assert q and all(e["protocol"] == "ssh" for e in q) and any(e["id"] == 4 for e in q)
    mod = client.get("/api/kb/list", params={"protocol": "modbus"}).json()["entries"]
    assert [e["id"] for e in mod] == [5, 6, 7, 8]

    # 新建自定义条目 → 返回条目本身（整数 id）
    r = client.post("/api/kb/save", json={"title": "探针条目", "protocol": "modbus", "symptoms": "s",
                                          "cause": "c", "remedy": "r", "tags": "t1,t2"})
    saved = r.json()
    assert saved["id"] > 13 and saved["builtin"] == 0 and saved["slug"] is None and saved["title"] == "探针条目"
    assert set(saved) == {"id", "slug", "title", "protocol", "symptoms", "cause", "remedy", "tags", "builtin", "updated"}
    cid = saved["id"]
    # 指定 id 更新
    upd = client.post("/api/kb/save", json={"id": cid, "title": "探针条目2", "protocol": "modbus"}).json()
    assert upd["id"] == cid and upd["title"] == "探针条目2" and upd["protocol"] == "modbus"

    r = client.post("/api/kb/save", json={"title": " ", "protocol": "ssh"})
    assert r.status_code == 400 and r.json()["error"] == "标题不能为空"
    r = client.post("/api/kb/save", json={"id": 1, "title": "hack", "protocol": "ssh"})
    assert r.status_code == 400 and "内置条目不可修改" in r.json()["error"]

    assert client.get("/api/kb/list").json()["entries"][-1]["title"] == "探针条目2"
    assert client.delete(f"/api/kb/{cid}").json() == {"ok": True}
    assert client.delete(f"/api/kb/{cid}").json() == {"ok": False}
    r = client.delete("/api/kb/1")
    assert r.status_code == 400 and r.json()["error"] == "内置条目不可删除"
    assert len(client.get("/api/kb/list").json()["entries"]) == 13


# ---------------- HTTP 调试 ----------------
class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _echo(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace") if n else ""
        self._reply(200, {"ok": True, "method": self.command, "path": self.path,
                          "headers": {k: v for k, v in self.headers.items()}, "body": body})

    def do_GET(self):
        if self.path.startswith("/status/404"):
            self._reply(404, {"ok": False, "error": "not found"})
        else:
            self._echo()

    def do_POST(self):
        self._echo()


@pytest.fixture()
def http_base():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_http_send_history_settings_and_templates(client, http_base):
    tpls = client.get("/api/http/templates").json()["templates"]
    assert len(tpls) == 4
    assert tpls[0]["id"] == "rcs_task_submit" and tpls[0]["name"] == "RCS-2000 任务下发"
    assert tpls[0]["vendor"] == "hikvision-rcs" and tpls[0]["basePath"] == "/rcs/rtas"
    assert set(tpls[0]) >= {"id", "name", "vendor", "method", "basePath", "path", "headers", "bodyText",
                            "insecureDefault", "autoRequestId", "needsVerify", "note"}

    r = client.post("/api/http/send", json={
        "method": "POST", "url": f"{http_base}/echo?x=1",
        "headers": {"X-Test": "yes", "Content-Type": "application/json"},
        "body": '{"hello":"world"}', "timeout": 5, "insecure": False,
        "auto_request_id": True, "save_history": True,
    })
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["status"] == 200 and j["reason"] == "OK"
    assert j["body_bytes"] > 0 and j["truncated"] is False and j["binary"] is False and j["encoding"] == "utf-8"
    assert j["content_encoding"] == "" and j["elapsed_ms"] >= 0 and j["url"].startswith(http_base)
    assert len(j["request_id"]) == 32 and j["value"] == j["body"]
    echo = json.loads(j["body"])
    assert echo["method"] == "POST" and echo["path"] == "/echo?x=1"
    low = {k.lower(): v for k, v in echo["headers"].items()}
    assert low["x-test"] == "yes" and low["x-lr-request-id"] == j["request_id"]
    assert echo["body"] == '{"hello":"world"}'
    assert j["headers"]["Content-Type"].startswith("application/json")

    # 4xx 仍是 ok=true（拿到了响应）
    j404 = client.post("/api/http/send", json={"method": "GET", "url": f"{http_base}/status/404",
                                               "headers": {}, "body": None, "timeout": 5, "save_history": True}).json()
    assert j404["ok"] is True and j404["status"] == 404 and j404["request_id"] == ""

    # 参数 / 传输错误：HTTP 也返回 200，body ok=false
    r = client.post("/api/http/send", json={"method": "GET", "url": "not-a-url", "headers": {}, "save_history": True})
    assert r.status_code == 200
    bad = r.json()
    assert bad["ok"] is False and bad["error"] == "URL 必须是 http:// 或 https:// 且包含主机名"
    assert bad["status"] is None and bad["body"] == "" and bad["headers"] == {}
    fail = client.post("/api/http/send", json={"method": "GET", "url": "http://127.0.0.1:1/x", "headers": {},
                                               "timeout": 1, "save_history": True}).json()
    assert fail["ok"] is False and fail["error"] and fail["status"] is None

    # 历史
    h = client.get("/api/http/history", params={"limit": 10}).json()["items"]
    assert len(h) == 4 and h[0]["method"] == "GET" and h[0]["ok"] == 0 and h[0]["error"]
    assert set(h[0]) == {"id", "ts", "method", "url", "status", "ok", "duration_ms", "request_id", "error"}
    assert all(isinstance(x["id"], int) for x in h) and h[0]["id"] > h[-1]["id"]
    post_item = [x for x in h if x["url"].endswith("/echo?x=1")][0]
    assert post_item["ok"] == 1 and post_item["status"] == 200 and post_item["request_id"] == j["request_id"]

    detail = client.get(f"/api/http/history/{post_item['id']}").json()
    assert detail["id"] == post_item["id"] and detail["req_headers"]["X-Test"] == "yes"
    assert detail["req_body"] == '{"hello":"world"}' and '"ok": true' in detail["resp_body"]
    assert detail["resp_headers"]["Content-Type"].startswith("application/json")
    r = client.get("/api/http/history/999999")
    assert r.status_code == 404 and r.json()["error"] == "历史记录不存在"

    assert client.delete("/api/http/history").json() == {"ok": True}
    assert client.get("/api/http/history").json() == {"items": []}

    # 设置
    assert client.get("/api/http/settings").json() == {"form": {}}
    assert client.post("/api/http/settings", json={"form": {"host": "http://127.0.0.1:18080", "basePath": "", "insecure": True, "timeout": 15}}).json() == {"ok": True}
    form = client.get("/api/http/settings").json()["form"]
    assert form["host"] == "http://127.0.0.1:18080" and form["insecure"] is True and form["timeout"] == 15

    # 审计记录 http_<method>
    logs = client.get("/api/audit/logs", params={"proto": "http"}).json()["logs"]
    assert logs and logs[0]["action"].startswith("http_") and logs[0]["target"].startswith("http")


# ---------------- 在线更新 ----------------
def _wait_update(pred, timeout=4.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = update_mod.status()
        if pred(st):
            return st
        time.sleep(0.03)
    raise AssertionError(f"更新状态未达预期：{update_mod.status()}")


def test_update_status_check_download_install(client, monkeypatch, tmp_path):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)  # v1.1.22：假清单用测试公钥验签
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://feed/version.json"])

    st = client.get("/api/update/status").json()
    assert set(st) == {"state", "local_version", "latest_version", "progress", "message", "notes",
                       "size", "sha256", "file", "mirrors"}
    assert st["local_version"] == "1.1.22" and st["state"] == "uptodate" and st["message"] == "已是最新版本 v1.1.22"

    # 没有更新包时：下载/安装给出明确错误
    r = client.post("/api/update/download", json={}).json()
    assert r["state"] == "error" and r["message"] == "没有可用的更新包，请先检查更新"
    r = client.post("/api/update/install", json={}).json()
    assert r["state"] == "error" and r["message"] == "没有可用的安装包，请先下载更新"

    # 发现新版本
    payload = b"abc"
    sha = hashlib.sha256(payload).hexdigest()
    manifest = signed_manifest({"version": "9.9.9", "date": "2027-01-01", "notes": "测试版本", "size": len(payload),
                "sha256": sha, "url": "http://mirror/Setup.exe", "mirrors": [{"name": "m", "url": "http://mirror/Setup.exe"}]})
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: manifest)
    r = client.post("/api/update/check", json={}).json()
    assert r["state"] == "checking" and r["message"] == "正在检查更新…"
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "available" and st["latest_version"] == "9.9.9" and st["progress"] == 0
    assert st["message"] == "发现新版本 v9.9.9" and st["notes"] == "测试版本" and st["size"] == len(payload)
    assert st["sha256"] == sha and st["mirrors"] == ["http://mirror/Setup.exe"]

    # 下载（校验 sha256）
    def fake_dl(url, dest, on_progress=None, timeout=30.0, resume=True):
        with open(dest, "wb") as f:
            f.write(payload)
        if on_progress:
            on_progress(len(payload), len(payload))

    monkeypatch.setattr(update_mod, "_download_file", fake_dl)
    r = client.post("/api/update/download", json={}).json()
    assert r["state"] == "downloading" and r["message"] == "正在下载更新…"
    st = _wait_update(lambda s: s["state"] not in ("downloading", "available"))
    assert st["state"] == "ready" and st["progress"] == 100 and st["file"].endswith("UltimateToolWeb-Setup.exe")
    with open(st["file"], "rb") as f:
        assert f.read() == payload
    assert client.get("/api/update/status").json()["state"] == "ready"

    # 安装
    launched = []
    monkeypatch.setattr(update_mod, "_launch_installer", lambda path: launched.append(path) or True)
    r = client.post("/api/update/install", json={}).json()
    assert r["state"] == "installing" and launched == [st["file"]]


def test_update_check_all_feeds_fail(client, monkeypatch):
    monkeypatch.setattr(update_mod, "manager", update_mod.UpdateManager())
    monkeypatch.setattr(update_mod, "MANIFEST_PUBKEY_B64", TEST_PUB_B64)
    mgr = update_mod.manager
    monkeypatch.setattr(mgr, "feeds", lambda: ["http://a", "http://b"])

    def boom(url, timeout=8.0):
        raise RuntimeError("network unreachable")

    monkeypatch.setattr(update_mod, "_fetch_json", boom)
    r = client.post("/api/update/check", json={}).json()
    assert r["state"] == "checking"
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "error" and "检查更新失败" in st["message"] and "network unreachable" in st["message"]

    # 已是最新版本分支
    monkeypatch.setattr(update_mod, "_fetch_json", lambda url, timeout=8.0: signed_manifest({"version": "1.1.22", "notes": "x", "size": 1, "sha256": "y", "mirrors": ["http://m"]}))
    client.post("/api/update/check", json={})
    st = _wait_update(lambda s: s["state"] != "checking")
    assert st["state"] == "uptodate" and st["latest_version"] == "1.1.22" and st["message"] == "已是最新版本 v1.1.22"
    assert st["mirrors"] == ["http://m"]
