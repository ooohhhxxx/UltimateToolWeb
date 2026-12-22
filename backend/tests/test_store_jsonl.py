# -*- coding: utf-8 -*-
"""追加式审计日志存储（JsonlLogStore）与审计查询测试。"""
from __future__ import annotations

import json


def test_jsonl_append_compact_and_ids(tmp_path, monkeypatch):
    from app import store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    log = store.JsonlLogStore("audit.jsonl", "audit.json", max_rows=5, slack=2)
    for i in range(7):
        nid = log.next_id()
        log.append({"id": nid, "ts": float(i), "proto": "modbus", "ok": 1})
    rows = log.read()
    assert [r["id"] for r in rows] == [3, 4, 5, 6, 7]  # 只保留最近 max_rows 条
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 5 + 2 + 1  # 超过 max_rows+slack 后已压缩
    # 压缩后 id 仍连续递增
    log.append({"id": log.next_id(), "ts": 9.0, "proto": "sftp", "ok": 0})
    assert log.read()[-1]["id"] == 8


def test_jsonl_migrates_legacy_json_array(tmp_path, monkeypatch):
    from app import store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    legacy = [{"id": 1, "ts": 1.0, "proto": "ssh", "ok": 1},
              {"id": 4, "ts": 2.0, "proto": "modbus", "ok": 0}]
    (tmp_path / "audit.json").write_text(json.dumps(legacy), encoding="utf-8")

    log = store.JsonlLogStore("audit.jsonl", "audit.json", max_rows=100)
    assert [r["id"] for r in log.read()] == [1, 4]
    assert (tmp_path / "audit.jsonl").exists()
    assert not (tmp_path / "audit.json").exists()
    assert (tmp_path / "audit.json.pre-jsonl.bak").exists()  # 旧文件保留备份
    assert log.next_id() == 5


def test_audit_logs_payload_single_pass_and_filters(client):
    from app.services import audit

    for i in range(6):
        audit.log("modbus" if i % 2 == 0 else "sftp", "write", target=f"t{i}",
                  ok=(i != 3), error="boom" if i == 3 else "", host="h1" if i < 3 else "h2")
    payload = audit.logs_payload(limit=50)
    assert len(payload["logs"]) == 6
    assert payload["logs"][0]["target"] == "t5"  # 最新的在前
    assert payload["stats"] == {"total": 6, "today": 6, "failed": 1, "readonly": False}
    assert payload["hosts"] == ["h2", "h1"]

    only_failed = audit.logs_payload(limit=50, only_failed=True)
    assert [r["target"] for r in only_failed["logs"]] == ["t3"]
    modbus = audit.query(proto="modbus")
    assert {r["target"] for r in modbus} == {"t0", "t2", "t4"}
    assert audit.query(keyword="boom")[0]["target"] == "t3"
    assert audit.query(limit=2)[0]["target"] == "t5"
