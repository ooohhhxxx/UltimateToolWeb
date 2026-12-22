# -*- coding: utf-8 -*-
"""场景编排：把 SSH / Modbus / S7 / 串口 / HTTP / 等待 串成可复用的检查流程，带断言、重试、变量与诊断。

契约对齐 v1.1.9：
- GET  /api/scenario/types → {"types":[{key,label,protocol,write}], "ops":[...], "max_steps":50,
                              "conn":{ssh,modbus,s7,serial}, "readonly":bool}
- POST /api/scenario/save  → 场景对象（id 10 位 hex、steps 规范化为 {id,name,type,params,save_as,expect,timeout,retries,continue_on_fail,enabled,note}、updated）
- GET  /api/scenario/list  → {"scenarios":[{id,name,description,steps(数量),updated}]}
- GET  /api/scenario/{id}  → 场景对象；不存在 404 {"error": "场景不存在：id"}
- DELETE /api/scenario/{id} → {"ok": true}
- POST /api/scenario/run   → {"run_id"}（请求体 {"scenario": {...}}）；后台线程执行，状态轮询 /status
- GET  /api/scenario/status → {"running", "run", "conn", "readonly"}
- GET  /api/scenario/runs?limit → {"runs":[摘要]}
- GET  /api/scenario/runs/{id} → 运行详情（steps 带 run_id）
- GET  /api/scenario/runs/{id}/report → {"markdown", "filename"}
"""
from __future__ import annotations

import copy
import re
import threading
import time
import uuid

from .. import store
from ..contract import ApiError
from . import audit, http_client, kb
from .modbus import manager as modbus
from .s7 import manager as s7
from .serial_service import manager as serial
from .ssh import manager as ssh

MAX_STEPS = 50
MAX_RUNS_KEPT = 100
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

TYPES: list[dict] = [
    {"key": "ssh_exec", "label": "SSH 执行命令", "protocol": "ssh", "write": False},
    {"key": "modbus_read", "label": "Modbus 读寄存器", "protocol": "modbus", "write": False},
    {"key": "modbus_write", "label": "Modbus 写寄存器", "protocol": "modbus", "write": True},
    {"key": "s7_read", "label": "S7 读变量", "protocol": "s7", "write": False},
    {"key": "s7_write", "label": "S7 写变量", "protocol": "s7", "write": True},
    {"key": "serial_exchange", "label": "串口收发", "protocol": "serial", "write": False},
    {"key": "http_get", "label": "HTTP GET", "protocol": "http", "write": False},
    {"key": "http_request", "label": "HTTP 请求", "protocol": "http", "write": False},
    {"key": "wait", "label": "等待", "protocol": "any", "write": False},
]
_TYPE_MAP = {t["key"]: t for t in TYPES}
OPS = ["eq", "ne", "gt", "lt", "ge", "le", "between", "contains", "not_contains", "regex", "truthy", "empty"]

DEFAULT_PARAMS: dict[str, dict] = {
    "ssh_exec": {"cmd": "", "sid": ""},
    "modbus_read": {"kind": "holding", "addr": 0, "count": 1},
    "modbus_write": {"kind": "holding", "addr": 0, "value": ""},
    "s7_read": {"address": "DB1.DBD0", "count": 1, "vtype": "AUTO"},
    "s7_write": {"address": "DB1.DBD0", "value": "", "count": 1, "vtype": "AUTO"},
    "serial_exchange": {"data": "", "hex": False, "wait_ms": 500},
    "http_get": {"url": "", "headers": {}, "method": "GET"},
    "http_request": {"url": "", "method": "POST", "headers": {}, "body": "",
                     "insecure": True, "auto_request_id": True},
    "wait": {"ms": 500},
}


class StepError(Exception):
    """步骤执行失败（连接未建立、设备异常等）。"""


class StepStopped(Exception):
    pass


def _conn() -> dict:
    try:
        ssh_n = len([s for s in (ssh.sessions().get("sessions") or []) if s.get("connected")])
    except Exception:
        ssh_n = 0
    try:
        mb = bool(modbus.status().get("connected"))
    except Exception:
        mb = False
    try:
        s7c = bool(s7.status().get("connected"))
    except Exception:
        s7c = False
    try:
        sc = bool(serial.status().get("connected"))
    except Exception:
        sc = False
    return {"ssh": ssh_n, "modbus": mb, "s7": s7c, "serial": sc}


def _to_num(s):
    try:
        if isinstance(s, bool):
            return None
        return float(str(s).strip())
    except (TypeError, ValueError):
        return None


def _subst_str(s: str, variables: dict) -> str:
    def rep(m):
        return str(variables.get(m.group(1), m.group(0)))
    return VAR_RE.sub(rep, s)


def _subst(obj, variables: dict):
    if isinstance(obj, str):
        return _subst_str(obj, variables)
    if isinstance(obj, list):
        return [_subst(x, variables) for x in obj]
    if isinstance(obj, dict):
        return {k: _subst(v, variables) for k, v in obj.items()}
    return obj


def check_expect(expect, subject: str) -> tuple[bool, str]:
    """返回 (是否通过, 失败说明)。expect 为空或 op 为空时不做判断。"""
    if not isinstance(expect, dict):
        return True, ""
    op = str(expect.get("op") or "").strip().lower()
    if not op:
        return True, ""
    value = expect.get("value")
    value2 = expect.get("value2")
    text = "" if value is None else str(value)
    subject = "" if subject is None else str(subject)

    def fail(detail: str) -> tuple[bool, str]:
        return False, f"断言失败：期望 {op} {text!r}，实际 {subject[:120]!r}（{detail}）"

    if op == "eq":
        a, b = _to_num(subject), _to_num(text)
        if a is not None and b is not None:
            return (True, "") if a == b else fail("数值不相等")
        return (True, "") if subject.strip() == text.strip() else fail("文本不相等")
    if op == "ne":
        ok, _ = check_expect({"op": "eq", "value": value}, subject)
        return (False, f"断言失败：期望不等于 {text!r}，实际 {subject[:120]!r}") if ok else (True, "")
    if op in ("gt", "lt", "ge", "le", "between"):
        a = _to_num(subject)
        b = _to_num(text)
        if a is None or b is None:
            return fail("不是数字，无法比较大小")
        if op == "gt":
            good = a > b
        elif op == "lt":
            good = a < b
        elif op == "ge":
            good = a >= b
        elif op == "le":
            good = a <= b
        else:
            c = _to_num(value2)
            if c is None:
                return fail("区间上限不是数字")
            good = min(b, c) <= a <= max(b, c)
        return (True, "") if good else fail("数值不在期望范围")
    if op == "contains":
        return (True, "") if text in subject else fail("未包含期望内容")
    if op == "not_contains":
        return (True, "") if text not in subject else fail("不应包含该内容")
    if op == "regex":
        try:
            good = re.search(text, subject) is not None
        except re.error as e:
            return False, f"断言失败：正则表达式无效（{e}）"
        return (True, "") if good else fail("正则未匹配")
    if op == "truthy":
        return (True, "") if subject.strip() else fail("结果为空")
    if op == "empty":
        return (True, "") if not subject.strip() else fail("结果不为空")
    return False, f"断言失败：不支持的判断方式 {op}"


def _fmt_vals(vals) -> str:
    def one(v):
        if isinstance(v, bool):
            return "1" if v else "0"
        return str(v)
    return " ".join(one(v) for v in (vals or []))


def _norm_step(raw: dict, idx: int = 0) -> dict | None:
    if not isinstance(raw, dict):
        return None
    stype = str(raw.get("type") or "").strip()
    if stype not in _TYPE_MAP:
        return None
    params = dict(DEFAULT_PARAMS.get(stype) or {})
    if isinstance(raw.get("params"), dict):
        params.update(raw["params"])
    expect = raw.get("expect")
    if not isinstance(expect, dict):
        expect = {}
    try:
        timeout = float(raw.get("timeout") if raw.get("timeout") not in (None, "") else 10)
    except (TypeError, ValueError):
        timeout = 10.0
    if timeout <= 0:
        timeout = 10.0
    try:
        retries = max(0, int(raw.get("retries") or 0))
    except (TypeError, ValueError):
        retries = 0
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:8]),
        "name": str(raw.get("name") or _TYPE_MAP[stype]["label"])[:120],
        "type": stype,
        "params": params,
        "save_as": str(raw.get("save_as") or ""),
        "expect": expect,
        "timeout": timeout,
        "retries": retries,
        "continue_on_fail": bool(raw.get("continue_on_fail")),
        "enabled": raw.get("enabled") is not False,
        "note": str(raw.get("note") or ""),
    }


class ScenarioManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._run: dict | None = None          # 当前/最近一次运行的完整详情（含 steps）
        self._running = False
        self._stop_evt: threading.Event | None = None
        self._thread: threading.Thread | None = None

    # ---------- 元信息 ----------
    def types(self) -> dict:
        return {
            "types": copy.deepcopy(TYPES),
            "ops": list(OPS),
            "max_steps": MAX_STEPS,
            "conn": _conn(),
            "readonly": audit.readonly(),
        }

    def status(self) -> dict:
        with self._lock:
            run = None
            if self._run is not None:
                run = {k: v for k, v in self._run.items() if k != "steps"}
                run["steps"] = [{k: v for k, v in s.items() if k != "run_id"} for s in self._run.get("steps", [])]
            return {"running": self._running, "run": run, "conn": _conn(), "readonly": audit.readonly()}

    # ---------- 场景 CRUD ----------
    @staticmethod
    def _summary(s: dict) -> dict:
        return {
            "id": s.get("id"),
            "name": s.get("name", ""),
            "description": s.get("description", ""),
            "steps": len(s.get("steps") or []),
            "updated": s.get("updated", 0),
        }

    def list_scenarios(self) -> dict:
        rows = sorted(store.scenarios(), key=lambda s: -float(s.get("updated") or 0))
        return {"scenarios": [self._summary(s) for s in rows]}

    def get_scenario(self, sid: str) -> dict:
        for s in store.scenarios():
            if str(s.get("id")) == str(sid):
                return dict(s)
        raise ApiError(f"场景不存在：{sid}", 404)

    def save_scenario(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
        name = str(body.get("name") or "").strip()
        if not name:
            raise ApiError("场景名称不能为空")
        raw_steps = body.get("steps")
        if not isinstance(raw_steps, list):
            raise ApiError("steps 必须是数组")
        if len(raw_steps) > MAX_STEPS:
            raise ApiError(f"步骤数量不能超过 {MAX_STEPS} 个")
        steps = []
        for i, r in enumerate(raw_steps):
            st = _norm_step(r, i)
            if st is None:
                raise ApiError(f"第 {i + 1} 步的步骤类型不支持：{(r or {}).get('type') if isinstance(r, dict) else ''}")
            steps.append(st)
        with self._lock:
            rows = store.scenarios()
            sid = str(body.get("id") or "").strip()
            rec = next((s for s in rows if str(s.get("id")) == sid), None) if sid else None
            if rec is None:
                sid = sid if (sid and len(sid) <= 32) else uuid.uuid4().hex[:10]
                rec = {"id": sid}
                rows.append(rec)
            rec.update({
                "id": sid,
                "name": name[:200],
                "description": str(body.get("description") or "")[:1000],
                "steps": steps,
                "updated": time.time(),
            })
            store.save_scenarios(rows)
            return copy.deepcopy(rec)

    def delete_scenario(self, sid: str) -> dict:
        with self._lock:
            rows = store.scenarios()
            left = [s for s in rows if str(s.get("id")) != str(sid)]
            if len(left) == len(rows):
                return {"ok": False}
            store.save_scenarios(left)
            return {"ok": True}

    # ---------- 运行 ----------
    def run(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
        scenario = body.get("scenario") if isinstance(body.get("scenario"), dict) else body
        raw_steps = scenario.get("steps") if isinstance(scenario, dict) else None
        steps: list[dict] = []
        if isinstance(raw_steps, list):
            for i, r in enumerate(raw_steps):
                st = _norm_step(r, i)
                if st is not None:
                    steps.append(st)
        enabled = [s for s in steps if s.get("enabled", True)]
        if not enabled:
            raise ApiError("没有可运行的场景内容")
        with self._lock:
            if self._running:
                raise ApiError("已有场景在运行，请等待结束或先停止")
            rid = uuid.uuid4().hex[:12]
            sid = str(scenario.get("id") or "").strip() or uuid.uuid4().hex[:10]
            run = {
                "id": rid, "scenario_id": sid,
                "name": str(scenario.get("name") or "临时场景"),
                "started": time.time(), "finished": None,
                "verdict": "running", "total": len(steps), "passed": 0, "failed": 0,
                "duration_ms": 0, "trigger": "manual", "steps": [],
            }
            self._run = run
            self._running = True
            self._stop_evt = threading.Event()
            t = threading.Thread(target=self._worker, args=(run, copy.deepcopy(steps), self._stop_evt),
                                 name="scenario-run", daemon=True)
            self._thread = t
            t.start()
            return {"run_id": rid}

    def stop(self) -> dict:
        with self._lock:
            if self._running and self._stop_evt is not None:
                self._stop_evt.set()
        return {"ok": True}

    def runs(self, limit: int = 30) -> dict:
        try:
            limit = max(1, min(int(limit or 30), MAX_RUNS_KEPT))
        except (TypeError, ValueError):
            limit = 30
        rows = list(reversed(store.scenario_runs()))
        out = []
        for r in rows[:limit]:
            out.append({k: v for k, v in r.items() if k != "steps"})
        return {"runs": out}

    def run_detail(self, rid: str) -> dict:
        for r in reversed(store.scenario_runs()):
            if str(r.get("id")) == str(rid):
                return dict(r)
        with self._lock:
            if self._run is not None and self._run.get("id") == rid:
                return copy.deepcopy(self._run)
        raise ApiError("运行记录不存在", 404)

    def report(self, rid: str) -> dict:
        run = self.run_detail(rid)
        started = float(run.get("started") or time.time())
        fname = time.strftime("scenario-%Y%m%d-%H%M%S.md", time.localtime(started))
        return {"markdown": self._build_report(run), "filename": fname}

    @staticmethod
    def _status_text(status: str) -> str:
        return {"ok": "通过", "pass": "通过", "fail": "失败", "skip": "跳过",
                "stopped": "已停止", "running": "运行中"}.get(status, status or "未知")

    @staticmethod
    def _one_line(s: str, n: int = 120) -> str:
        t = re.sub(r"\s+", " ", str(s or "")).strip()
        t = t.replace("|", "\\|")
        return t if len(t) <= n else t[: n - 1] + "…"

    def _build_report(self, run: dict) -> str:
        verdict = run.get("verdict")
        mark = {"pass": "✅ 通过", "fail": "❌ 有失败", "stopped": "⏹ 已停止", "running": "⏳ 运行中"}.get(verdict, str(verdict))
        started = float(run.get("started") or 0)
        lines = [
            f"# 场景报告：{run.get('name', '')}",
            "",
            f"- 结果：{mark}",
            f"- 开始时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started))}",
            f"- 用时：{int(run.get('duration_ms') or 0)} ms",
            f"- 步骤：共 {run.get('total', 0)}，通过 {run.get('passed', 0)}，失败 {run.get('failed', 0)}",
            "",
            "| # | 步骤 | 类型 | 结果 | 用时(ms) | 取值 / 错误 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for i, s in enumerate(run.get("steps") or []):
            detail = s.get("error") if s.get("error") else s.get("subject")
            lines.append(
                f"| {i + 1} | {self._one_line(s.get('name', ''), 60)} | {s.get('type', '')} | "
                f"{self._status_text(s.get('status'))} | {int(s.get('duration_ms') or 0)} | {self._one_line(detail, 120)} |"
            )
        return "\n".join(lines) + "\n"

    def _worker(self, run: dict, steps: list[dict], stop_evt: threading.Event) -> None:
        variables: dict = {}
        failed = 0
        passed = 0
        stopped = False
        try:
            for idx, step in enumerate(steps):
                if not step.get("enabled", True):
                    continue
                if stop_evt.is_set():
                    stopped = True
                    break
                entry = self._run_one(run["id"], idx, step, variables, stop_evt, run.get("scenario_id", ""))
                with self._lock:
                    run["steps"].append(entry)
                if entry["status"] == "stopped":
                    stopped = True
                    break
                if entry["status"] == "ok":
                    passed += 1
                else:
                    failed += 1
                    if not step.get("continue_on_fail"):
                        break
                with self._lock:
                    run["passed"] = passed
                    run["failed"] = failed
            with self._lock:
                run["passed"] = passed
                run["failed"] = failed
                run["finished"] = time.time()
                run["duration_ms"] = int((run["finished"] - run["started"]) * 1000)
                run["verdict"] = "stopped" if stopped or stop_evt.is_set() else ("fail" if failed else "pass")
        finally:
            with self._lock:
                self._running = False

                def _append(rows) -> None:
                    if not isinstance(rows, list):
                        return
                    rows.append(copy.deepcopy(run))
                    if len(rows) > MAX_RUNS_KEPT:
                        del rows[: len(rows) - MAX_RUNS_KEPT]

                store.mutate_scenario_runs(_append)

    def _run_one(self, run_id: str, idx: int, step: dict, variables: dict, stop_evt: threading.Event,
                 scenario_id: str) -> dict:
        stype = step["type"]
        name = step.get("name") or _TYPE_MAP[stype]["label"]
        retries = int(step.get("retries") or 0)
        subject = ""
        error = ""
        status = "fail"
        kb_items: list[dict] = []
        attempts = 0
        t0 = time.perf_counter()
        while True:
            attempts += 1
            if stop_evt.is_set():
                status = "stopped"
                error = "已停止"
                break
            try:
                subject = self._exec_one(step, variables, stop_evt)
                ok_expect, exp_err = check_expect(step.get("expect"), subject)
                if ok_expect:
                    status = "ok"
                    error = ""
                else:
                    status = "fail"
                    error = exp_err
            except StepStopped:
                status = "stopped"
                error = "已停止"
                break
            except StepError as e:
                status = "fail"
                error = str(e)
                subject = ""
            except ApiError as e:
                status = "fail"
                error = e.message
                subject = ""
            except Exception as e:  # noqa: BLE001
                status = "fail"
                error = f"{e.__class__.__name__}: {e}"
                subject = ""
            if status == "ok" or attempts > retries:
                break
            time.sleep(0.2)
        dur = int((time.perf_counter() - t0) * 1000)
        if status == "fail":
            proto = _TYPE_MAP[stype]["protocol"]
            try:
                kb_items = kb.match("" if proto == "any" else proto, error or subject, 3)
            except Exception:
                kb_items = []
        if step.get("save_as") and subject:
            variables[str(step["save_as"])] = subject
        return {
            "run_id": run_id, "idx": idx, "name": name, "type": stype, "status": status,
            "duration_ms": dur, "subject": subject, "error": error, "kb": kb_items,
        }

    def _active_sid(self) -> str:
        try:
            return str(ssh.sessions().get("active") or "")
        except Exception:
            return ""

    def _exec_one(self, step: dict, variables: dict, stop_evt: threading.Event) -> str:
        stype = step["type"]
        params = _subst(copy.deepcopy(step.get("params") or {}), variables)
        timeout = float(step.get("timeout") or 10)

        if stype == "wait":
            try:
                ms = int(params.get("ms") or 0)
            except (TypeError, ValueError):
                ms = 0
            ms = max(0, min(ms, 600000))
            end = time.time() + ms / 1000.0
            while time.time() < end:
                if stop_evt.is_set():
                    raise StepStopped()
                time.sleep(min(0.05, max(0.0, end - time.time())))
            return f"等待 {ms}ms"

        if stype in ("http_get", "http_request"):
            url = str(params.get("url") or "").strip()
            if not url:
                raise StepError("HTTP 步骤缺少 URL")
            method = str(params.get("method") or ("GET" if stype == "http_get" else "POST")).upper()
            headers = params.get("headers") if isinstance(params.get("headers"), dict) else {}
            body = params.get("body")
            if isinstance(body, (dict, list)):
                body = json_dumps(body)
            res = http_client.request({
                "method": method, "url": url, "headers": headers, "body": body,
                "timeout": min(timeout, 120), "insecure": bool(params.get("insecure")),
                "auto_request_id": bool(params.get("auto_request_id")), "save_history": False,
            })
            if not res.get("ok"):
                raise StepError(str(res.get("error") or "HTTP 请求失败"))
            text = str(res.get("body") or "")
            return text[:8000]

        if stype == "ssh_exec":
            sid = str(params.get("sid") or params.get("session_id") or "") or self._active_sid()
            cmd = str(params.get("cmd") or "")
            if not cmd.strip():
                raise StepError("SSH 步骤缺少命令")
            r = ssh.exec(sid, cmd, min(timeout, 600))
            out = str(r.get("out") or "")
            err = str(r.get("err") or "")
            return (out + (("\n" + err) if err else "")).strip()

        if stype == "modbus_read":
            r = modbus.read(params.get("kind", "holding"), params.get("addr", 0), params.get("count", 1))
            return _fmt_vals(r.get("values"))

        if stype == "modbus_write":
            modbus.write(params.get("kind", "holding"), params.get("addr", 0), params.get("value"))
            return "写入成功"

        if stype == "s7_read":
            r = s7.read(params.get("address"), params.get("count", 1),
                        params.get("vtype") or params.get("value_type") or "AUTO")
            return _fmt_vals(r.get("values"))

        if stype == "s7_write":
            s7.write(params.get("address"), params.get("value"),
                     params.get("vtype") or params.get("value_type") or "AUTO", params.get("count", 1))
            return "写入成功"

        if stype == "serial_exchange":
            data = params.get("data")
            if data is None:
                data = params.get("text")
            as_hex = bool(params.get("hex"))
            wait_ms = int(params.get("wait_ms") or 500)
            mark = serial.rx_mark()
            serial.send({"text": "" if data is None else data, "hex": as_hex,
                         "newline": bool(params.get("newline"))})
            end = time.time() + max(0, wait_ms) / 1000.0
            while time.time() < end:
                if stop_evt.is_set():
                    raise StepStopped()
                time.sleep(0.03)
            raw = serial.rx_since(mark)
            if as_hex:
                return raw.hex(" ").upper()
            try:
                return raw.decode("utf-8", errors="replace")
            except Exception:
                return raw.hex()

        raise StepError(f"不支持的步骤类型：{stype}")


def json_dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)


manager = ScenarioManager()
