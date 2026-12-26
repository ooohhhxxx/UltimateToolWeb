# -*- coding: utf-8 -*-
"""v1.1.20 能力测试：场景导出/导入、变量集批量运行、循环执行、SSH exec 即时停止、串口异步订阅。"""
from __future__ import annotations

import asyncio
import copy
import threading
import time

import pytest

from app.contract import ApiError
from app.services.serial_service import AsyncSub, _offer_async
from app.services.scenario import MAX_EXECUTIONS
from app.services.ssh import SSHSession, manager as ssh
from app.services.serial_service import manager as serial


def _wait_done(client, timeout=8.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get("/api/scenario/status").json()
        if not st["running"]:
            return st
        time.sleep(0.03)
    raise AssertionError("场景运行超时")


def _wait_until(client, pred, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get("/api/scenario/status").json()
        if pred(st):
            return st
        time.sleep(0.02)
    raise AssertionError("等待运行状态超时")


WAIT_STEP = {"name": "等待", "type": "wait", "params": {"ms": 5}, "expect": {"op": "contains", "value": "等待"}}


# ---------------- 场景导出 ----------------
def test_export_scrubs_secrets_and_does_not_mutate_store(client):
    body = {
        "name": "带凭据场景",
        "description": "d",
        "steps": [
            {"name": "接口", "type": "http_request",
             "params": {"url": "http://127.0.0.1:9/x", "method": "POST",
                        "headers": {"Authorization": "Bearer SECRET", "X-Trace": "t1"}}},
            WAIT_STEP,
        ],
        "dataset": [{"host": "h1", "password": "p@ss", "token": "tk"}],
    }
    saved = client.post("/api/scenario/save", json=body).json()
    pkg = client.get(f"/api/scenario/{saved['id']}/export").json()
    assert pkg["schema"] == "utw.scenario/1" and pkg["name"] == "带凭据场景" and pkg["description"] == "d"
    assert pkg["secrets_removed"] is True and pkg["exported_at"] > 0
    hdr = pkg["steps"][0]["params"]["headers"]
    assert hdr == {"Authorization": "", "X-Trace": "t1"}
    assert pkg["dataset"] == [{"host": "h1", "password": "", "token": ""}]
    assert len(pkg["steps"]) == 2 and pkg["steps"][1]["type"] == "wait"
    # 导出不得改动库里的原件
    stored = client.get(f"/api/scenario/{saved['id']}").json()
    assert stored["steps"][0]["params"]["headers"]["Authorization"] == "Bearer SECRET"
    assert stored["dataset"][0]["password"] == "p@ss"


def test_export_without_secrets_and_missing(client):
    saved = client.post("/api/scenario/save", json={"name": "纯净场景", "steps": [WAIT_STEP]}).json()
    pkg = client.get(f"/api/scenario/{saved['id']}/export").json()
    assert pkg["secrets_removed"] is False and pkg["dataset"] == [] and len(pkg["steps"]) == 1
    r = client.get("/api/scenario/nope123456/export")
    assert r.status_code == 404 and "场景不存在" in r.json()["error"]
    # 新增步骤字段不被导出逻辑破坏
    assert set(pkg["steps"][0]) == {"id", "name", "type", "params", "save_as", "expect", "timeout",
                                    "retries", "continue_on_fail", "enabled", "note"}


# ---------------- 场景导入 ----------------
def _pkg(name, steps=None, **extra):
    return {"schema": "utw.scenario/1", "name": name, "description": extra.pop("description", ""),
            "steps": copy.deepcopy(steps if steps is not None else [WAIT_STEP]), **extra}


def test_import_rename_policy_and_invalid_steps(client):
    a = client.post("/api/scenario/save", json={"name": "A", "steps": [WAIT_STEP]}).json()
    pkg = _pkg("A", [WAIT_STEP, {"type": "not_support"}, "junk", {"name": "W2", "type": "wait", "params": {"ms": 1}}])
    r = client.post("/api/scenario/import", json={"data": pkg}).json()
    assert r["ok"] is True and r["policy"] == "rename" and r["created"] == 1 and r["invalid_steps"] == 2
    item = r["items"][0]
    assert item["action"] == "created" and item["name"] == "A（导入）" and item["steps"] == 2
    assert item["id"] != a["id"] and len(item["id"]) == 10
    got = client.get(f"/api/scenario/{item['id']}").json()
    assert got["name"] == "A（导入）" and len(got["steps"]) == 2 and got["steps"][1]["name"] == "W2"
    # 再导入一次：自动递增后缀，不覆盖已有
    r2 = client.post("/api/scenario/import", json={"packages": [pkg]}).json()
    assert r2["created"] == 1 and r2["items"][0]["name"] == "A（导入2）"
    names = [s["name"] for s in client.get("/api/scenario/list").json()["scenarios"]]
    assert set(names) == {"A", "A（导入）", "A（导入2）"} and len(names) == 3
    # 无冲突时保留原名
    r3 = client.post("/api/scenario/import", json={"data": [_pkg("全新场景")]}).json()
    assert r3["created"] == 1 and r3["items"][0]["name"] == "全新场景"


def test_import_overwrite_and_skip_and_failed_items(client):
    base = [WAIT_STEP, {"name": "旧步骤", "type": "wait", "params": {"ms": 1}}]
    a = client.post("/api/scenario/save", json={"name": "B", "description": "old", "steps": base}).json()
    new_steps = [WAIT_STEP]
    # skip：不改动
    r = client.post("/api/scenario/import", json={"data": _pkg("B", new_steps, dataset=[{"x": "1"}]), "policy": "skip"}).json()
    assert r["skipped"] == 1 and r["created"] == 0 and r["updated"] == 0 and r["items"][0]["action"] == "skipped"
    assert len(client.get(f"/api/scenario/{a['id']}").json()["steps"]) == 2
    # overwrite：原地更新，保留 id
    r = client.post("/api/scenario/import", json={"data": _pkg("B", new_steps, description="new", dataset=[{"x": "1", "password": "p"}]), "policy": "overwrite"}).json()
    assert r["updated"] == 1 and r["created"] == 0 and r["items"][0]["id"] == a["id"] and r["items"][0]["action"] == "updated"
    got = client.get(f"/api/scenario/{a['id']}").json()
    assert got["description"] == "new" and len(got["steps"]) == 1 and got["dataset"] == [{"x": "1", "password": "p"}]
    # 混合包：空名称、steps 非数组、全非法步骤 → 逐项 failed，合法项照常导入
    pkgs = [
        {"name": "", "steps": [WAIT_STEP]},
        {"name": "坏数组", "steps": "oops"},
        {"name": "全非法", "steps": [{"type": "nope"}]},
        _pkg("好场景"),
    ]
    r = client.post("/api/scenario/import", json={"data": pkgs, "policy": "rename"}).json()
    assert r["failed"] == 3 and r["created"] == 1
    assert [i["action"] for i in r["items"]] == ["failed", "failed", "failed", "created"]
    assert "steps 必须是数组" in r["items"][1]["error"] and "没有有效步骤" in r["items"][2]["error"]
    # 超过单步上限的额外步骤计入 invalid_steps 并被截断到 MAX_STEPS
    many = [{"type": "wait", "params": {"ms": 0}} for _ in range(53)]
    r = client.post("/api/scenario/import", json={"data": _pkg("超长", many), "policy": "rename"}).json()
    assert r["items"][0]["steps"] == 50 and r["items"][0]["invalid_steps"] == 3 and r["invalid_steps"] == 3


def test_import_accepts_legacy_frontend_scenario_file(client):
    """原版前端的「导出场景」是纯客户端 JSON（kind=utweb-scenario），后端导入需兼容该格式。"""
    legacy = {"kind": "utweb-scenario", "version": 1, "name": "旧版网页导出",
              "description": "from UI", "steps": [
                  {"id": "abcd1234", "type": "wait", "name": "等一会", "params": {"ms": 20},
                   "save_as": "", "expect": {"op": "", "value": "", "value2": ""}, "retries": 0,
                   "timeout": 10, "continue_on_fail": False, "enabled": True, "note": ""},
                  {"type": "bad-op"},
              ]}
    r = client.post("/api/scenario/import", json={"data": legacy, "policy": "rename"}).json()
    assert r["created"] == 1 and r["invalid_steps"] == 1 and r["items"][0]["steps"] == 1
    sid = r["items"][0]["id"]
    got = client.get(f"/api/scenario/{sid}").json()
    assert got["name"] == "旧版网页导出" and got["description"] == "from UI"
    assert got["steps"][0]["params"] == {"ms": 20} and got["steps"][0]["timeout"] == 10.0
    # 导出的包也能原样再导入（round-trip）
    pkg = client.get(f"/api/scenario/{sid}/export").json()
    r2 = client.post("/api/scenario/import", json={"data": pkg, "policy": "rename"}).json()
    assert r2["created"] == 1 and r2["items"][0]["name"] == "旧版网页导出（导入）"


def test_import_accepts_direct_package_and_validates_body(client):
    r = client.post("/api/scenario/import", json={"name": "直传包", "steps": [WAIT_STEP]}).json()
    assert r["created"] == 1 and r["items"][0]["name"] == "直传包"
    bad = client.post("/api/scenario/import", json={"data": [_pkg("X")], "policy": "merge"})
    assert bad.status_code == 400 and "rename" in bad.json()["error"]
    assert client.post("/api/scenario/import", json={}).status_code == 400
    assert client.post("/api/scenario/import", json={"data": []}).status_code == 400
    assert client.post("/api/scenario/import", json={"policy": "rename"}).status_code == 400


def test_save_dataset_normalization_and_preserve_semantics(client):
    body = {"name": "数据集场景", "steps": [WAIT_STEP], "dataset": [
        {"ms": "10", "1bad": "drop", "obj": {"a": 1}, "flag": True, "n": 5, "nil": None},
        "not-a-dict",
        {"ms": 20},
    ]}
    saved = client.post("/api/scenario/save", json=body).json()
    assert saved["dataset"] == [{"ms": "10", "flag": True, "n": 5, "nil": ""}, {"ms": 20}]
    # 旧前端保存不带 dataset：保留已有变量集
    saved2 = client.post("/api/scenario/save", json={"id": saved["id"], "name": "数据集场景", "steps": [WAIT_STEP]}).json()
    assert saved2["dataset"] == saved["dataset"]
    # 显式清空
    saved3 = client.post("/api/scenario/save", json={"id": saved["id"], "name": "数据集场景", "steps": [WAIT_STEP], "dataset": []}).json()
    assert saved3["dataset"] == []
    # 类型非法
    r = client.post("/api/scenario/save", json={"name": "x", "steps": [WAIT_STEP], "dataset": "bad"})
    assert r.status_code == 400 and "dataset 必须是数组" in r.json()["error"]


# ---------------- 批量运行 ----------------
def test_batch_run_all_cases_and_summary(client):
    defn = {"name": "批量自检", "steps": [
        {"name": "等待", "type": "wait", "params": {"ms": "${ms}"}, "expect": {"op": "contains", "value": "等待"}},
    ]}
    dataset = [{"ms": "5", "password": "secret"}, {"ms": "10"}, {"ms": "15"}]
    r = client.post("/api/scenario/run", json={"scenario": defn, "mode": "batch", "dataset": dataset}).json()
    run = _wait_done(client)["run"]
    assert run["mode"] == "batch" and run["loop"] is None and run["verdict"] == "pass"
    assert run["executions_planned"] == 3 and run["executions_done"] == 3
    assert run["total"] == 3 and run["passed"] == 3 and run["failed"] == 0
    items = run["items"]
    assert [i["case"] for i in items] == [1, 2, 3] and [i["round"] for i in items] == [1, 1, 1]
    assert all(i["verdict"] == "pass" and i["passed"] == 1 and i["failed"] == 0 for i in items)
    assert items[0]["variables"] == {"ms": "5", "password": "***"}
    assert items[1]["variables"] == {"ms": "10"}
    # steps 仅保留最后一次执行，且带批量上下文
    assert len(run["steps"]) == 1 and run["steps"][0]["case"] == 3 and run["steps"][0]["round"] == 1
    assert run["steps"][0]["subject"] == "等待 15ms"
    # 报告含批量段与汇总表
    rid = r["run_id"]
    md = client.get(f"/api/scenario/runs/{rid}/report").json()["markdown"]
    assert "模式：批量（数据驱动）" in md and "执行：已完成 3 / 3 次" in md
    assert "## 执行汇总（批量 / 循环）" in md and "| 1 | 1 | 1 | 通过 | 1 | 0 |" in md
    # 持久化：运行记录里 items 也在
    detail = client.get(f"/api/scenario/runs/{rid}").json()
    assert len(detail["items"]) == 3 and detail["executions_done"] == 3


def test_batch_failure_isolated_per_case(client):
    defn = {"name": "批量失败隔离", "steps": [
        {"name": "校验", "type": "wait", "params": {"ms": "${ms}"},
         "expect": {"op": "contains", "value": "等待 10ms"}},
    ]}
    r = client.post("/api/scenario/run", json={"scenario": defn, "mode": "batch",
                                              "dataset": [{"ms": "10"}, {"ms": "20"}]}).json()
    run = _wait_done(client)["run"]
    assert run["verdict"] == "fail" and run["executions_done"] == 2
    assert run["items"][0]["verdict"] == "pass" and run["items"][1]["verdict"] == "fail"
    fail_item = run["items"][1]
    assert fail_item["failed_step"] == "校验" and "断言失败" in fail_item["error"]
    assert run["steps"][0]["status"] == "fail" and run["steps"][0]["case"] == 2
    assert run["passed"] == 1 and run["failed"] == 1 and run["total"] == 2
    md = client.get(f"/api/scenario/runs/{r['run_id']}/report").json()["markdown"]
    assert "❌ 有失败" in md and "| 2 | 1 | 2 | 失败 | 0 | 1 |" in md


# ---------------- 循环运行 ----------------
def test_loop_fixed_times_and_report(client):
    defn = {"name": "循环三次", "steps": [WAIT_STEP]}
    r = client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": 3, "interval_ms": 0}}).json()
    run = _wait_done(client)["run"]
    assert run["verdict"] == "pass" and run["mode"] == "single"
    assert run["loop"] == {"times": 3, "interval_ms": 0, "stop_on_fail": True}
    assert run["executions_planned"] == 3 and run["executions_done"] == 3
    assert [i["round"] for i in run["items"]] == [1, 2, 3] and all(i["case"] == 0 for i in run["items"])
    assert run["total"] == 3 and run["passed"] == 3
    md = client.get(f"/api/scenario/runs/{r['run_id']}/report").json()["markdown"]
    assert "模式：单次 · 单次步骤 1 个" in md and "循环：3 轮，间隔 0 ms，失败即停" in md and "已停止" not in md


def test_loop_stop_on_fail_and_continue_on_fail(client):
    fail_def = {"name": "循环失败即停", "steps": [
        {"name": "必败", "type": "wait", "params": {"ms": 5}, "expect": {"op": "eq", "value": "NO"}},
    ]}
    client.post("/api/scenario/run", json={"scenario": fail_def, "loop": {"times": 5, "stop_on_fail": True}})
    run = _wait_done(client)["run"]
    assert run["verdict"] == "fail" and run["executions_done"] == 1 and len(run["items"]) == 1
    assert "失败即停" in run["note"] and run["items"][0]["failed_step"] == "必败"
    # stop_on_fail=False：失败也跑满 3 轮
    client.post("/api/scenario/run", json={"scenario": fail_def, "loop": {"times": 3, "stop_on_fail": False}})
    run2 = _wait_done(client)["run"]
    assert run2["verdict"] == "fail" and run2["executions_done"] == 3 and len(run2["items"]) == 3
    assert "note" not in run2 or not run2.get("note")


def test_loop_interval_stop_and_infinite_mode(client):
    # 间隔期间停止：必须靠 stop_evt.wait 立即唤醒，而不是 sleep 睡满
    defn = {"name": "长间隔循环", "steps": [WAIT_STEP]}
    t0 = time.time()
    client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": 5, "interval_ms": 5000}})
    _wait_until(client, lambda st: st["run"] and st["run"]["executions_done"] >= 1
                and st["run"]["items"] and st["run"]["current"] is not None)
    time.sleep(0.15)
    client.post("/api/scenario/stop", json={})
    run = _wait_done(client, timeout=2.0)["run"]
    assert run["verdict"] == "stopped" and run["executions_done"] == 1
    assert time.time() - t0 < 2.0 and run["duration_ms"] < 2000

    # times=0 持续运行：跑够两轮后手动停止，total 动态统计
    client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": 0, "interval_ms": 30}})
    st = _wait_until(client, lambda st: st["run"] and st["run"]["executions_done"] >= 2 and st["run"]["current"] is not None)
    assert st["run"]["executions_planned"] is None and st["run"]["total"] >= st["run"]["current"]["index"]
    client.post("/api/scenario/stop", json={})
    run = _wait_done(client)["run"]
    assert run["verdict"] == "stopped" and run["executions_done"] >= 2
    assert run["total"] == run["passed"] + run["failed"] and len(run["items"]) == run["executions_done"]
    md = client.get(f"/api/scenario/runs/{run['id']}/report").json()["markdown"]
    assert "循环：持续运行（直到停止或失败）" in md


def test_loop_batch_combination_order(client):
    # loop 在外、batch 在内：3 组数据 × 2 轮 = 6 次执行
    defn = {"name": "组合场景", "steps": [
        {"name": "等待", "type": "wait", "params": {"ms": "${ms}"}, "expect": {"op": "contains", "value": "等待"}},
    ]}
    r = client.post("/api/scenario/run", json={"scenario": defn, "mode": "batch",
                                              "dataset": [{"ms": "1"}, {"ms": "2"}, {"ms": "3"}],
                                              "loop": {"times": 2, "interval_ms": 0}}).json()
    run = _wait_done(client)["run"]
    assert run["verdict"] == "pass" and run["executions_planned"] == 6 and run["executions_done"] == 6
    assert [(i["round"], i["case"]) for i in run["items"]] == [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)]
    assert run["passed"] == 6 and run["failed"] == 0 and run["total"] == 6
    md = client.get(f"/api/scenario/runs/{r['run_id']}/report").json()["markdown"]
    assert "模式：批量（数据驱动）" in md and "循环：2 轮" in md and "| 6 | 2 | 3 | 通过" in md


def test_run_validation_and_limits(client):
    defn = {"name": "校验", "steps": [WAIT_STEP]}
    r = client.post("/api/scenario/run", json={"scenario": defn, "mode": "batch"})
    assert r.status_code == 400 and "至少一组变量数据" in r.json()["error"]
    assert client.post("/api/scenario/run", json={"scenario": defn, "mode": "flow"}).status_code == 400
    r = client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": MAX_EXECUTIONS + 1}})
    assert r.status_code == 400 and f"不能超过 {MAX_EXECUTIONS}" in r.json()["error"]
    r = client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": -1}})
    assert r.status_code == 400 and "不能为负数" in r.json()["error"]
    r = client.post("/api/scenario/run", json={"scenario": defn, "mode": "batch",
                                              "dataset": [{"ms": "1"}, {"ms": "2"}], "loop": {"times": 300}})
    assert r.status_code == 400 and "超过上限" in r.json()["error"]
    r = client.post("/api/scenario/run", json={"scenario": defn, "loop": {"times": 1, "interval_ms": "abc"}})
    assert r.status_code == 400 and "间隔必须是整数" in r.json()["error"]
    # 无 loop 时行为与旧版一致
    client.post("/api/scenario/run", json={"scenario": defn})
    run = _wait_done(client)["run"]
    assert run["mode"] == "single" and run["loop"] is None and run["executions_planned"] == 1
    assert run["total"] == 1 and run["passed"] == 1 and len(run["items"]) == 1
    assert "case" not in run["steps"][0] and "round" not in run["steps"][0]


# ---------------- SSH exec 即时停止 ----------------
class _HangStream:
    def __init__(self):
        self.channel = self
        self.closed = False

    def recv_ready(self):
        return False

    def recv(self, n=32768):
        return b""

    def recv_stderr_ready(self):
        return False

    def recv_stderr(self, n=32768):
        return b""

    def exit_status_ready(self):
        return False

    def close(self):
        self.closed = True


class _HangClient:
    def __init__(self):
        self.streams: list[_HangStream] = []

    def exec_command(self, raw, timeout=None):
        s = _HangStream()
        self.streams.append(s)
        return s, s, s


def _make_hang_session(sid="c" * 32):
    cli = _HangClient()
    sess = SSHSession(id=sid, host="10.0.0.9", port=22, username="root", encoding="utf-8",
                      label="10.0.0.9:22", connected=True, client=cli, sftp=None, chan=None)
    ssh._sessions[sid] = sess
    return sess, cli


def test_ssh_exec_stop_evt_interrupts_immediately(client):
    sess, cli = _make_hang_session()
    try:
        ev = threading.Event()
        box: dict = {}

        def work():
            t0 = time.perf_counter()
            try:
                ssh.exec(sess.id, "sleep 999", 10, stop_evt=ev)
            except ApiError as e:
                box["err"] = e.message
            box["elapsed"] = time.perf_counter() - t0

        th = threading.Thread(target=work)
        th.start()
        time.sleep(0.15)
        assert th.is_alive()  # 长命令仍在等
        ev.set()
        th.join(timeout=2.0)
        assert not th.is_alive()
        assert box["err"] == "已停止" and box["elapsed"] < 1.5
        assert cli.streams and cli.streams[0].closed is True
        logs = [l for l in client.get("/api/audit/logs", params={"proto": "ssh"}).json()["logs"] if l["action"] == "exec"]
        assert logs and logs[0]["error"] == "已停止" and not logs[0]["ok"]
        # 未置位时 exec 仍按超时逻辑工作（这里用 0.3s 超时确认超时文案未受影响）
        t0 = time.perf_counter()
        with pytest.raises(ApiError) as ei:
            ssh.exec(sess.id, "sleep 999", 1)
        assert "命令执行超时" in ei.value.message and time.perf_counter() - t0 < 1.8
    finally:
        ssh._sessions.pop(sess.id, None)


def test_scenario_stop_interrupts_ssh_step(client):
    sess, cli = _make_hang_session("d" * 32)
    try:
        defn = {"name": "SSH 长命令", "steps": [{"name": "长命令", "type": "ssh_exec",
                                                "params": {"cmd": "sleep 999", "sid": sess.id}, "timeout": 30}]}
        client.post("/api/scenario/run", json={"scenario": defn})
        _wait_until(client, lambda st: st["run"] and st["run"]["current"] is not None)
        time.sleep(0.2)
        t0 = time.time()
        client.post("/api/scenario/stop", json={})
        run = _wait_done(client, timeout=3.0)["run"]
        assert time.time() - t0 < 1.5 and run["duration_ms"] < 1500
        assert run["verdict"] == "stopped" and run["steps"][0]["status"] == "stopped"
        assert run["steps"][0]["error"] == "已停止" and cli.streams[0].closed is True
    finally:
        ssh._sessions.pop(sess.id, None)


# ---------------- 串口异步订阅 ----------------
def test_serial_async_subscription_delivers_from_reader_thread():
    async def main():
        loop = asyncio.get_running_loop()
        sub = serial.subscribe_async(loop)
        assert isinstance(sub, AsyncSub) and sub in serial._subs
        th = threading.Thread(target=lambda: (serial._broadcast(b"\x01\x02"), serial._broadcast({"type": "closed"})))
        th.start()
        th.join(timeout=2)
        a = await asyncio.wait_for(sub.queue.get(), 1.0)
        b = await asyncio.wait_for(sub.queue.get(), 1.0)
        assert a == b"\x01\x02" and b == {"type": "closed"} and sub.queue.empty()
        serial.unsubscribe_async(sub)
        assert sub not in serial._subs
        # 取消订阅后广播不应再触达该队列
        serial._broadcast(b"after")
        await asyncio.sleep(0.05)
        assert sub.queue.empty()

    asyncio.run(main())


def test_serial_async_queue_drops_oldest_when_full():
    async def main():
        q: asyncio.Queue = asyncio.Queue(maxsize=2)
        _offer_async(q, 1)
        _offer_async(q, 2)
        _offer_async(q, 3)  # 满：丢最旧(1)，保留 2,3
        assert [q.get_nowait(), q.get_nowait()] == [2, 3] and q.empty()
        # 旧版同步队列订阅仍兼容
        legacy = serial.subscribe()
        try:
            assert legacy in serial._subs
            serial._broadcast(b"x")
            assert legacy.get_nowait() == b"x"
        finally:
            serial.unsubscribe(legacy)

    asyncio.run(main())


def test_serial_ws_uses_async_queue_end_to_end(client):
    # 端到端：WS 连接后订阅必须是 AsyncSub（不再出现线程池轮询队列）
    with client.websocket_connect("/api/serial/stream") as ws:
        assert serial._subs and all(isinstance(s, AsyncSub) for s in serial._subs)
        serial._broadcast(b"PING")
        assert ws.receive_bytes() == b"PING"
        serial._broadcast({"type": "closed", "message": "bye"})
        assert "closed" in ws.receive_text()
    # 断开后订阅必须清理
    deadline = time.time() + 1.0
    while time.time() < deadline and any(isinstance(s, AsyncSub) for s in serial._subs):
        time.sleep(0.02)
    assert not any(isinstance(s, AsyncSub) for s in serial._subs)
