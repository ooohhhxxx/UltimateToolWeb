# -*- coding: utf-8 -*-
"""SQLite 存储层与旧数据迁移测试。"""
from __future__ import annotations

import json
import time


def _fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    from app import store

    store.reset_all_for_tests()
    return store


def test_migrates_all_legacy_files(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({"darkTheme": True, "scale": "125%"}), encoding="utf-8")
    (tmp_path / "records.json").write_text(json.dumps([
        {"id": "r1", "host": "10.0.0.1", "port": 22, "username": "a", "password": "x"},
        {"id": "r2", "host": "10.0.0.2", "port": 22, "username": "b", "password": "y"},
    ]), encoding="utf-8")
    (tmp_path / "kb_custom.json").write_text(json.dumps([{"id": "k1", "title": "自建"}]), encoding="utf-8")
    (tmp_path / "http.json").write_text(json.dumps({
        "form": {"host": "http://127.0.0.1:18080", "path": "/echo"},
        "history": [
            {"id": 3, "ts": 100.0, "method": "GET", "url": "http://a/1", "status": 200, "ok": 1},
            {"id": 7, "ts": 200.0, "method": "POST", "url": "http://a/2", "status": 500, "ok": 0},
        ],
    }), encoding="utf-8")
    (tmp_path / "scenarios.json").write_text(json.dumps([{"id": "s1", "name": "场景", "steps": []}]), encoding="utf-8")
    (tmp_path / "scenario_runs.json").write_text(json.dumps([
        {"id": "run1", "started": 10.0, "verdict": "pass"},
        {"id": "run2", "started": 20.0, "verdict": "fail"},
    ]), encoding="utf-8")
    audit_lines = [
        {"id": 1, "ts": 1.0, "proto": "ssh", "action": "connect", "target": "a", "ok": 1, "host": "h1"},
        {"id": 2, "ts": 2.0, "proto": "modbus", "action": "write", "target": "b", "ok": 0, "error": "e", "host": "h2"},
    ]
    (tmp_path / "audit_logs.jsonl").write_text("\n".join(json.dumps(x) for x in audit_lines) + "\n", encoding="utf-8")

    store = _fresh(tmp_path, monkeypatch)

    assert (tmp_path / "data.sqlite3").exists()
    st = store.settings()
    assert st["darkTheme"] is True and st["scale"] == "125%" and st["encoding"] == "UTF-8"
    assert [r["id"] for r in store.records()] == ["r1", "r2"]
    assert [k["id"] for k in store.kb_custom()] == ["k1"]
    assert store.http_form()["path"] == "/echo"
    hist = store.http_history_rows()
    assert [h["id"] for h in hist] == [7, 3] and hist[0]["url"] == "http://a/2"
    assert store.http_history_get(3)["method"] == "GET" and store.http_history_get(99) is None
    assert [s["id"] for s in store.scenarios()] == ["s1"]
    assert [r["id"] for r in store.scenario_runs()] == ["run1", "run2"]
    logs = store.audit_logs()
    assert [x["id"] for x in logs] == [1, 2] and logs[1]["ok"] == 0 and logs[1]["error"] == "e"

    # 旧文件全部改名备份，原文件不再存在
    for name in ("settings.json", "records.json", "kb_custom.json", "http.json",
                 "scenarios.json", "scenario_runs.json", "audit_logs.jsonl"):
        assert not (tmp_path / name).exists(), name
        assert (tmp_path / (name + ".pre-sqlite.bak")).exists(), name

    # 新增记录 id 从旧最大 id 之后继续
    item = {"ts": 3.0, "proto": "sftp", "action": "mkdir", "ok": 1}
    store.append_audit(item)
    assert item["id"] == 3


def test_audit_sql_filters_stats_and_trim(tmp_path, monkeypatch):
    from app.services import audit

    store = _fresh(tmp_path, monkeypatch)
    now = time.time()
    rows = [
        {"id": 1, "ts": now - 7200, "proto": "modbus", "action": "write", "target": "reg5", "ok": 1, "host": "127.0.0.1:1502"},
        {"id": 2, "ts": now - 60, "proto": "ssh", "action": "connect", "target": "root@h", "ok": 1, "host": "10.0.0.1:22"},
        {"id": 3, "ts": now, "proto": "modbus", "action": "write", "target": "reg7", "ok": 0, "error": "boom timeout", "host": "127.0.0.1:1502"},
        {"id": 4, "ts": now, "proto": "http", "action": "http_post", "target": "x", "new_value": "50%_off", "ok": 1, "host": "10.0.0.2:80"},
    ]
    store.save_audit_logs(rows)

    assert [r["id"] for r in audit.query()] == [4, 3, 2, 1]  # 最新在前
    assert [r["id"] for r in audit.query(limit=2)] == [4, 3]
    assert [r["id"] for r in audit.query(proto="MODBUS")] == [3, 1]
    assert [r["id"] for r in audit.query(host="10.0.0.1")] == [2]
    assert [r["id"] for r in audit.query(only_failed=True)] == [3]
    assert [r["id"] for r in audit.query(minutes=5)] == [4, 3, 2]
    assert [r["id"] for r in audit.query(keyword="BOOM")] == [3]
    assert [r["id"] for r in audit.query(keyword="write")] == []  # 关键词不匹配 action，与旧版一致
    assert [r["id"] for r in audit.query(keyword="50%_")] == [4]  # LIKE 特殊字符按字面匹配
    assert audit.query(keyword="' OR 1=1 --") == []  # 参数化查询，无注入

    payload = audit.logs_payload(limit=2, proto="modbus")
    assert [r["id"] for r in payload["logs"]] == [3, 1]
    t = time.localtime()
    midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    today_n = sum(1 for r in rows if r["ts"] >= midnight)
    assert payload["stats"] == {"total": 4, "today": today_n, "failed": 1, "readonly": False}
    assert payload["hosts"] == ["10.0.0.2:80", "127.0.0.1:1502", "10.0.0.1:22"]
    assert audit.stats()["total"] == 4 and audit.hosts()[0] == "10.0.0.2:80"

    # 超过上限后只保留最近 5000 条
    big = [{"id": i, "ts": float(i), "proto": "modbus", "action": "r", "ok": 1} for i in range(1, 5110)]
    store.save_audit_logs(big)
    kept = store.audit_logs()
    assert len(kept) == 5000 and kept[0]["id"] == 110 and kept[-1]["id"] == 5109


def test_http_history_form_and_scenario_runs(tmp_path, monkeypatch):
    store = _fresh(tmp_path, monkeypatch)

    store.save_http_form({"host": "http://a"})
    store.save_http_form({"path": "/echo"})
    assert store.http_form() == {"host": "http://a", "path": "/echo"}

    for i in range(3):
        rec = store.http_history_add({"ts": 10.0 + i, "method": "GET", "url": f"http://a/{i}", "ok": 1}, max_rows=2)
        assert rec["id"] == i + 1
    left = store.http_history_rows()
    assert [h["id"] for h in left] == [3, 2]  # 超过 max_rows 自动裁掉最旧
    store.http_history_clear()
    assert store.http_history_rows() == []

    for i in range(3):
        store.append_scenario_run({"id": f"run{i}", "started": float(i), "verdict": "pass"}, max_keep=2)
    assert [r["id"] for r in store.scenario_runs()] == ["run1", "run2"]
    assert [r["id"] for r in store.scenario_runs(limit=1, newest_first=True)] == ["run2"]
    assert store.scenario_run_get("run1")["verdict"] == "pass" and store.scenario_run_get("nope") is None

    # 兼容旧接口：mutate_scenario_runs 整表修改
    def _bump(rows):
        rows.append({"id": "run9", "started": 9.0})
    store.mutate_scenario_runs(_bump)
    assert [r["id"] for r in store.scenario_runs()] == ["run1", "run2", "run9"]
