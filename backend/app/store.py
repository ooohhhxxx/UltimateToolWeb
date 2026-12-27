# -*- coding: utf-8 -*-
"""SQLite 存储层（v1.1.13 起）：所有业务数据统一存放在 ``%APPDATA%/UltimateToolWeb/data.sqlite3``。

- 设置（覆盖项）与 HTTP 表单存 kv 表
- 连接记录 / 自定义知识库 / 场景 按行存（id + 顺序 + JSON），不再整文件重写
- 审计日志 / HTTP 历史 / 场景运行记录为独立表，带索引与上限裁剪，写入与按条件查询都由 SQL 完成
- 兼容 v1.1.12 及更早的 JSON / JSONL 文件：首次访问自动导入 SQLite，原文件改名 ``*.pre-sqlite.bak`` 保留
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable

from . import db
from .paths import data_dir

log = logging.getLogger("utw.store")
_MIGRATE_LOCK = threading.RLock()

MAX_AUDIT_LOGS = 5000
MAX_SCENARIO_RUNS = 100
MAX_HTTP_HISTORY = 100


# ---------- 默认设置（与 v1.1.9 完全一致） ----------

DEFAULT_MODBUS_FORM = {
    "host": "127.0.0.1", "port": 1502, "timeout": 3, "mode": "tcp",
    "serial_port": "", "baudrate": 9600, "bytesize": 8, "parity": "N",
    "stopbits": 1, "pollInterval": 1000,
}
DEFAULT_MODBUS_POINTS = [{"addr": i, "kind": "holding", "note": f"点位 {i}"} for i in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 20, 21]]
DEFAULT_S7_FORM = {"host": "127.0.0.1", "port": 1102, "rack": 0, "slot": 1, "timeout": 3}
DEFAULT_S7_POINTS = [
    {"address": "DB1.DBW0", "type": "AUTO", "count": 1, "note": ""},
    {"address": "M0.0", "type": "AUTO", "count": 8, "note": "前 8 个位"},
]

DEFAULT_SETTINGS: dict = {
    "encoding": "UTF-8",
    "autoSftp": True,
    "reconnect": True,
    "logKeep": "7 天",
    "scale": "100%",
    "closeAction": "直接退出",
    "checkUpdate": True,
    "modbusForm": DEFAULT_MODBUS_FORM,
    "modbusPoints": DEFAULT_MODBUS_POINTS,
    "modbusDisplay": "hex",
    "s7Points": DEFAULT_S7_POINTS,
    "s7Form": DEFAULT_S7_FORM,
    "s7Display": "hex",
    "s7Interval": 1000,
    "readonly": False,
    "rememberWindow": True,
    "alwaysOnTop": False,
    "darkTheme": False,
    # 下载保存位置（v1.1.24）：空 = 每次下载弹出系统「另存为」自选位置；非空 = 直接保存到该目录
    "downloadDir": "",
}


def normalize_download_dir(value) -> str:
    """规范化下载路径设置：去空白、展开环境变量/用户目录、去掉多余结尾分隔符（保留盘符根 C:\\）。"""
    s = str(value or "").strip()
    if not s or "\x00" in s:
        return ""
    try:
        s = os.path.expandvars(os.path.expanduser(s))
    except Exception:
        pass
    while len(s) > 1 and s[-1] in ("\\", "/") and not (len(s) == 3 and s[1] == ":"):
        s = s[:-1]
    return s[:500]

_KV_LOCK = threading.RLock()


# ---------- 旧版文件迁移 ----------

_LEGACY_BAK = ".pre-sqlite.bak"


def _read_json_file(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _migrate_legacy(d: "db.Database") -> None:
    """把旧版 JSON / JSONL 数据一次性导入 SQLite；原文件改名 ``*.pre-sqlite.bak`` 保留。"""
    base = data_dir()
    names = ("settings.json", "records.json", "kb_custom.json", "http.json",
             "scenarios.json", "scenario_runs.json", "audit_logs.jsonl", "audit_logs.json")
    if not any((base / n).exists() for n in names):
        return

    def rename(n: str) -> None:
        try:
            os.replace(base / n, base / (n + _LEGACY_BAK))
        except OSError:
            pass

    # settings.json → kv('settings')
    p = base / "settings.json"
    if p.exists():
        data = _read_json_file(p, None)
        if isinstance(data, dict) and data:
            with d.transaction() as cur:
                cur.execute("INSERT OR IGNORE INTO kv(key, value) VALUES(?, ?)",
                            ("settings", json.dumps(data, ensure_ascii=False)))
        rename("settings.json")

    # 记录类：records / kb_custom / scenarios
    def import_docs(name: str, table: str) -> None:
        pth = base / name
        if not pth.exists():
            return
        data = _read_json_file(pth, None)
        if isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict)]
            with d.transaction() as cur:
                cnt = cur.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
                if cnt == 0 and rows:
                    cur.executemany(
                        f"INSERT OR REPLACE INTO {table}(id, seq, data) VALUES(?,?,?)",
                        [(str(r.get("id") or f"legacy-{i}"), i, json.dumps(r, ensure_ascii=False))
                         for i, r in enumerate(rows)],
                    )
        rename(name)

    import_docs("records.json", "records")
    import_docs("kb_custom.json", "kb_custom")
    import_docs("scenarios.json", "scenarios")

    # scenario_runs.json → scenario_runs
    p = base / "scenario_runs.json"
    if p.exists():
        data = _read_json_file(p, None)
        if isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict)]
            with d.transaction() as cur:
                cnt = cur.execute("SELECT COUNT(*) AS c FROM scenario_runs").fetchone()["c"]
                if cnt == 0 and rows:
                    for i, r in enumerate(rows):
                        cur.execute(
                            "INSERT OR IGNORE INTO scenario_runs(id, ts, data) VALUES(?,?,?)",
                            (str(r.get("id") or f"legacy-{i}"), float(r.get("started") or time.time()),
                             json.dumps(r, ensure_ascii=False)),
                        )
        rename("scenario_runs.json")

    # http.json → kv('http_form') + http_history
    p = base / "http.json"
    if p.exists():
        data = _read_json_file(p, None)
        if isinstance(data, dict):
            form = data.get("form")
            with d.transaction() as cur:
                if isinstance(form, dict) and form:
                    cur.execute("INSERT OR IGNORE INTO kv(key, value) VALUES(?, ?)",
                                ("http_form", json.dumps(form, ensure_ascii=False)))
                hist = data.get("history")
                if isinstance(hist, list):
                    cnt = cur.execute("SELECT COUNT(*) AS c FROM http_history").fetchone()["c"]
                    if cnt == 0:
                        for h in hist:
                            if not isinstance(h, dict):
                                continue
                            hid = h.get("id")
                            payload = {k: v for k, v in h.items() if k != "id"}
                            ts = float(payload.get("ts") or time.time())
                            raw = json.dumps(payload, ensure_ascii=False)
                            if isinstance(hid, int) and hid > 0:
                                cur.execute("INSERT OR REPLACE INTO http_history(id, ts, data) VALUES(?,?,?)",
                                            (hid, ts, raw))
                            else:
                                cur.execute("INSERT INTO http_history(ts, data) VALUES(?,?)", (ts, raw))
        rename("http.json")

    # audit_logs.jsonl（优先）/ audit_logs.json → audit_logs
    aj = base / "audit_logs.jsonl"
    ajj = base / "audit_logs.json"
    if aj.exists() or ajj.exists():
        rows: list[dict] = []
        src = "audit_logs.jsonl" if aj.exists() else "audit_logs.json"
        if aj.exists():
            try:
                for line in aj.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        rows.append(obj)
            except OSError:
                pass
        else:
            data = _read_json_file(ajj, [])
            rows = [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        with d.transaction() as cur:
            cnt = cur.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()["c"]
            if cnt == 0 and rows:
                for r in rows:
                    vals = (float(r.get("ts") or 0), str(r.get("proto") or ""), str(r.get("action") or ""),
                            str(r.get("target") or ""), str(r.get("old_value") or ""), str(r.get("new_value") or ""),
                            1 if r.get("ok") else 0, str(r.get("error") or ""), str(r.get("host") or ""))
                    rid = r.get("id")
                    if isinstance(rid, int) and rid > 0:
                        cur.execute("INSERT OR REPLACE INTO audit_logs(id, ts, proto, action, target, old_value, "
                                    "new_value, ok, error, host) VALUES(?,?,?,?,?,?,?,?,?,?)", (rid,) + vals)
                    else:
                        cur.execute("INSERT INTO audit_logs(ts, proto, action, target, old_value, new_value, ok, error, host) "
                                    "VALUES(?,?,?,?,?,?,?,?,?)", vals)
            cur.execute("DELETE FROM audit_logs WHERE id <= (SELECT COALESCE(MAX(id),0) FROM audit_logs) - ?",
                        (MAX_AUDIT_LOGS,))
        rename(src)
        if ajj.exists():
            rename("audit_logs.json")


def _get_db() -> "db.Database":
    d = db.database()
    if not d.migrated:
        with _MIGRATE_LOCK:
            if not d.migrated:
                try:
                    _migrate_legacy(d)
                except Exception:
                    # 迁移失败不阻塞启动：记录完整堆栈便于排查；原文件保留未改名，
                    # 本进程内不再重复尝试，下次启动新连接会自动重试（v1.1.18）
                    log.warning("旧版 JSON/JSONL 数据迁移失败，原文件已保留，下次启动将重试", exc_info=True)
                finally:
                    d.migrated = True
    return d


def reset_all_for_tests() -> None:
    """测试辅助：按当前 UTW_DATA_DIR 重建数据库连接并执行旧数据迁移。"""
    db.reset()
    _get_db()


# ---------- KV：设置 / HTTP 表单 ----------

def _kv_get(key: str, default: Any) -> Any:
    d = _get_db()
    with d.cursor() as cur:
        row = cur.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    if row is None:
        return copy.deepcopy(default)
    try:
        return json.loads(row["value"])
    except Exception:
        return copy.deepcopy(default)


def _kv_set(key: str, value: Any) -> None:
    d = _get_db()
    with d.cursor() as cur:
        cur.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )


# ---------- 内部偏好（与用户设置隔离，如上次成功的更新源） ----------

def preference(key: str, default: Any = None) -> Any:
    return _kv_get(f"pref:{key}", default)


def set_preference(key: str, value: Any) -> None:
    _kv_set(f"pref:{key}", value)


def settings() -> dict:
    """默认设置 + 已保存覆盖项（支持前端自行追加的 serialForm/serialHistory/sshSnippets 等键）。"""
    d = copy.deepcopy(DEFAULT_SETTINGS)
    stored = _kv_get("settings", {})
    if isinstance(stored, dict):
        for k, v in stored.items():
            d[k] = v
    return d


def save_settings(patch: dict) -> dict:
    """合并写入设置：只更新一行 JSON，不再重写整个文件。"""
    with _KV_LOCK:
        cur = _kv_get("settings", {})
        if not isinstance(cur, dict):
            cur = {}
        for k, v in (patch or {}).items():
            if isinstance(k, str) and k not in ("ok", "error"):
                if k == "downloadDir":
                    v = normalize_download_dir(v)
                cur[k] = v
        _kv_set("settings", cur)
    return settings()


def http_form() -> dict:
    d = _kv_get("http_form", {})
    return d if isinstance(d, dict) else {}


def save_http_form(patch: dict) -> dict:
    with _KV_LOCK:
        cur = dict(http_form())
        for k, v in (patch or {}).items():
            cur[str(k)] = v
        _kv_set("http_form", cur)
    return cur


def set_http_form(form: dict) -> dict:
    """整表替换 HTTP 调试表单（备份恢复用）。"""
    with _KV_LOCK:
        clean = {str(k): v for k, v in (form or {}).items()} if isinstance(form, dict) else {}
        _kv_set("http_form", clean)
        return clean


# ---------- 记录类（按行存 JSON） ----------

def _list_docs(table: str) -> list:
    d = _get_db()
    with d.cursor() as cur:
        rows = cur.execute(f"SELECT data FROM {table} ORDER BY seq ASC").fetchall()
    out: list = []
    for r in rows:
        try:
            obj = json.loads(r["data"])
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _replace_docs(table: str, rows: list) -> list:
    clean = [r for r in (rows or []) if isinstance(r, dict)]
    d = _get_db()
    with d.transaction() as cur:
        cur.execute(f"DELETE FROM {table}")
        cur.executemany(
            f"INSERT OR REPLACE INTO {table}(id, seq, data) VALUES(?,?,?)",
            [(str(r.get("id") or f"row-{i}-{uuid.uuid4().hex[:8]}"), i, json.dumps(r, ensure_ascii=False))
             for i, r in enumerate(clean)],
        )
    return copy.deepcopy(clean)


def records() -> list:
    return _list_docs("records")


def save_records(rows: list) -> list:
    return _replace_docs("records", rows)


def kb_custom() -> list:
    return _list_docs("kb_custom")


def save_kb_custom(rows: list) -> list:
    return _replace_docs("kb_custom", rows)


def scenarios() -> list:
    return _list_docs("scenarios")


def save_scenarios(rows: list) -> list:
    return _replace_docs("scenarios", rows)


# ---------- HTTP 历史（独立表） ----------

def http_history_add(rec: dict, max_rows: int = MAX_HTTP_HISTORY) -> dict:
    payload = {k: v for k, v in (rec or {}).items() if k != "id"}
    ts = float(payload.get("ts") or time.time())
    d = _get_db()
    with d.transaction() as cur:
        cur.execute("INSERT INTO http_history(ts, data) VALUES(?, ?)",
                    (ts, json.dumps(payload, ensure_ascii=False)))
        hid = int(cur.lastrowid)
        cur.execute("DELETE FROM http_history WHERE id <= (SELECT COALESCE(MAX(id),0) FROM http_history) - ?",
                    (max_rows,))
    return {"id": hid, **payload}


def http_history_rows(limit: int | None = None) -> list:
    """返回历史详情，最新在前。"""
    d = _get_db()
    sql = "SELECT id, data FROM http_history ORDER BY id DESC"
    args: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        args = (int(limit),)
    with d.cursor() as cur:
        rows = cur.execute(sql, args).fetchall()
    out = []
    for r in rows:
        try:
            obj = json.loads(r["data"])
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append({"id": int(r["id"]), **obj})
    return out


def http_history_get(hid: int) -> dict | None:
    d = _get_db()
    with d.cursor() as cur:
        row = cur.execute("SELECT id, data FROM http_history WHERE id = ?", (int(hid),)).fetchone()
    if row is None:
        return None
    try:
        obj = json.loads(row["data"])
    except Exception:
        return None
    return {"id": int(row["id"]), **obj} if isinstance(obj, dict) else None


def http_history_clear() -> None:
    d = _get_db()
    with d.cursor() as cur:
        cur.execute("DELETE FROM http_history")


def save_http_history(rows: list) -> list:
    """整表替换 HTTP 历史（备份恢复用）；保留原有 id/ts，无 id 时自增。"""
    clean = [r for r in (rows or []) if isinstance(r, dict)]
    d = _get_db()
    with d.transaction() as cur:
        cur.execute("DELETE FROM http_history")
        for r in clean:
            hid = r.get("id")
            payload = {k: v for k, v in r.items() if k != "id"}
            ts = float(payload.get("ts") or 0)
            raw = json.dumps(payload, ensure_ascii=False)
            if isinstance(hid, int) and hid > 0:
                cur.execute("INSERT OR REPLACE INTO http_history(id, ts, data) VALUES(?,?,?)", (hid, ts, raw))
            else:
                cur.execute("INSERT INTO http_history(ts, data) VALUES(?,?)", (ts, raw))
    return http_history_rows()


# ---------- 场景运行记录（独立表） ----------

def append_scenario_run(run: dict, max_keep: int = MAX_SCENARIO_RUNS) -> None:
    rid = str(run.get("id") or uuid.uuid4().hex)
    ts = float(run.get("started") or time.time())
    d = _get_db()
    with d.transaction() as cur:
        cur.execute("INSERT OR REPLACE INTO scenario_runs(id, ts, data) VALUES(?,?,?)",
                    (rid, ts, json.dumps(run, ensure_ascii=False)))
        cur.execute("DELETE FROM scenario_runs WHERE seq <= (SELECT COALESCE(MAX(seq),0) FROM scenario_runs) - ?",
                    (max_keep,))


def scenario_runs(limit: int | None = None, newest_first: bool = False) -> list:
    d = _get_db()
    if newest_first:
        sql = "SELECT data FROM scenario_runs ORDER BY seq DESC"
    else:
        sql = "SELECT data FROM scenario_runs ORDER BY seq ASC"
    args: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        args = (int(limit),)
    with d.cursor() as cur:
        rows = cur.execute(sql, args).fetchall()
    out = []
    for r in rows:
        try:
            obj = json.loads(r["data"])
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def scenario_run_get(rid: str) -> dict | None:
    d = _get_db()
    with d.cursor() as cur:
        row = cur.execute("SELECT data FROM scenario_runs WHERE id = ?", (str(rid),)).fetchone()
    if row is None:
        return None
    try:
        obj = json.loads(row["data"])
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def save_scenario_runs(rows: list) -> list:
    clean = [r for r in (rows or []) if isinstance(r, dict)]
    d = _get_db()
    with d.transaction() as cur:
        cur.execute("DELETE FROM scenario_runs")
        for i, r in enumerate(clean):
            cur.execute("INSERT OR REPLACE INTO scenario_runs(id, ts, data) VALUES(?,?,?)",
                        (str(r.get("id") or f"legacy-{i}"), float(r.get("started") or 0),
                         json.dumps(r, ensure_ascii=False)))
    return copy.deepcopy(clean)


def mutate_scenario_runs(fn: Callable[[list], Any]) -> None:
    """兼容旧接口：整表读出→fn 就地修改→整表写回（运行完成写一条时请用 append_scenario_run）。"""
    rows = scenario_runs()
    fn(rows)
    save_scenario_runs(rows)


# ---------- 审计日志（独立表 + 索引） ----------

_AUDIT_COLS = "id, ts, proto, action, target, old_value, new_value, ok, error, host"


def _audit_dict(r) -> dict:
    return {
        "id": int(r["id"]), "ts": r["ts"], "proto": r["proto"], "action": r["action"],
        "target": r["target"], "old_value": r["old_value"], "new_value": r["new_value"],
        "ok": int(r["ok"]), "error": r["error"], "host": r["host"],
    }


def _audit_trim(cur, limit: int = MAX_AUDIT_LOGS) -> None:
    cur.execute("DELETE FROM audit_logs WHERE id <= (SELECT COALESCE(MAX(id),0) FROM audit_logs) - ?", (limit,))


def append_audit(item: dict) -> dict:
    """插入一条审计日志（SQLite 单条 INSERT），回填自增 id；每 100 条裁剪一次上限。"""
    d = _get_db()
    with d.cursor() as cur:
        cur.execute(
            "INSERT INTO audit_logs(ts, proto, action, target, old_value, new_value, ok, error, host) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (float(item.get("ts") or time.time()), str(item.get("proto") or ""), str(item.get("action") or ""),
             str(item.get("target") or ""), str(item.get("old_value") or ""), str(item.get("new_value") or ""),
             1 if item.get("ok") else 0, str(item.get("error") or ""), str(item.get("host") or "")),
        )
        item["id"] = int(cur.lastrowid)
        if item["id"] % 100 == 0:
            _audit_trim(cur)
    return item


def audit_logs() -> list:
    """全部审计日志（按 id 升序）；仅用于导出/兼容调用，日志页请用 audit_dashboard。"""
    d = _get_db()
    with d.cursor() as cur:
        rows = cur.execute(f"SELECT {_AUDIT_COLS} FROM audit_logs ORDER BY id ASC").fetchall()
    return [_audit_dict(r) for r in rows]


def save_audit_logs(rows: list) -> list:
    clean = [r for r in (rows or []) if isinstance(r, dict)]
    d = _get_db()
    with d.transaction() as cur:
        cur.execute("DELETE FROM audit_logs")
        for r in clean:
            vals = (float(r.get("ts") or 0), str(r.get("proto") or ""), str(r.get("action") or ""),
                    str(r.get("target") or ""), str(r.get("old_value") or ""), str(r.get("new_value") or ""),
                    1 if r.get("ok") else 0, str(r.get("error") or ""), str(r.get("host") or ""))
            rid = r.get("id")
            if isinstance(rid, int) and rid > 0:
                cur.execute(f"INSERT OR REPLACE INTO audit_logs({_AUDIT_COLS}) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (rid,) + vals)
            else:
                cur.execute("INSERT INTO audit_logs(ts, proto, action, target, old_value, new_value, ok, error, host) "
                            "VALUES(?,?,?,?,?,?,?,?,?)", vals)
        _audit_trim(cur)
    return audit_logs()


def mutate_audit_logs(fn: Callable[[list], Any]) -> None:
    rows = audit_logs()
    fn(rows)
    save_audit_logs(rows)


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _audit_where(proto: str, host: str, only_failed: bool, minutes: int, keyword: str) -> tuple[str, list]:
    clauses: list[str] = []
    args: list = []
    p = str(proto or "").strip().lower()
    if p:
        clauses.append("lower(proto) = ?")
        args.append(p)
    h = str(host or "").strip()
    if h:
        clauses.append("host LIKE ? ESCAPE '\\'")
        args.append("%" + _like_escape(h) + "%")
    if only_failed:
        clauses.append("ok = 0")
    if minutes and int(minutes) > 0:
        clauses.append("ts >= ?")
        args.append(time.time() - int(minutes) * 60)
    kw = str(keyword or "").strip().lower()
    if kw:
        # 与旧版一致：关键词不匹配 action 字段
        clauses.append(
            "instr(lower(COALESCE(proto,'') || ' ' || COALESCE(target,'') || ' ' || COALESCE(old_value,'') || ' ' || "
            "COALESCE(new_value,'') || ' ' || COALESCE(error,'') || ' ' || COALESCE(host,'')), ?) > 0"
        )
        args.append(kw)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def _clamp_limit(limit, default: int = 300) -> int:
    try:
        return max(1, min(int(limit or default), 5000))
    except (TypeError, ValueError):
        return default


def audit_query(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
                minutes: int = 0, keyword: str = "") -> list:
    where, args = _audit_where(proto, host, only_failed, minutes, keyword)
    lim = _clamp_limit(limit)
    d = _get_db()
    with d.cursor() as cur:
        rows = cur.execute(f"SELECT {_AUDIT_COLS} FROM audit_logs{where} ORDER BY id DESC LIMIT ?",
                           args + [lim]).fetchall()
    return [_audit_dict(r) for r in rows]


def audit_dashboard(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
                    minutes: int = 0, keyword: str = "") -> dict:
    """日志页一次请求的数据：日志（过滤+分页）、统计、主机列表，全部走 SQL。"""
    where, args = _audit_where(proto, host, only_failed, minutes, keyword)
    lim = _clamp_limit(limit)
    t = time.localtime()
    today_start = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    d = _get_db()
    with d.cursor() as cur:
        logs = [_audit_dict(r) for r in cur.execute(
            f"SELECT {_AUDIT_COLS} FROM audit_logs{where} ORDER BY id DESC LIMIT ?", args + [lim]).fetchall()]
        st = cur.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END), 0) AS failed, "
            "COALESCE(SUM(CASE WHEN ts >= ? THEN 1 ELSE 0 END), 0) AS today FROM audit_logs",
            (today_start,),
        ).fetchone()
        hosts = [r["host"] for r in cur.execute(
            "SELECT host, MAX(id) AS mx FROM audit_logs WHERE host <> '' GROUP BY host ORDER BY mx DESC").fetchall()]
    return {
        "logs": logs,
        "stats": {"total": int(st["total"]), "today": int(st["today"]), "failed": int(st["failed"])},
        "hosts": hosts,
    }


def audit_stats() -> dict:
    t = time.localtime()
    today_start = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    d = _get_db()
    with d.cursor() as cur:
        st = cur.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END), 0) AS failed, "
            "COALESCE(SUM(CASE WHEN ts >= ? THEN 1 ELSE 0 END), 0) AS today FROM audit_logs",
            (today_start,),
        ).fetchone()
    return {"total": int(st["total"]), "today": int(st["today"]), "failed": int(st["failed"])}


def audit_hosts() -> list:
    d = _get_db()
    with d.cursor() as cur:
        rows = cur.execute(
            "SELECT host, MAX(id) AS mx FROM audit_logs WHERE host <> '' GROUP BY host ORDER BY mx DESC").fetchall()
    return [r["host"] for r in rows]
