# -*- coding: utf-8 -*-
"""场景编排：把 SSH / Modbus / S7 / 串口 / HTTP / 等待 串成可复用的检查流程，带断言、重试、变量与诊断。

- 每次运行后台线程执行，前端每 400ms 轮询 /api/scenario/status 拿实时进度
- 断言针对「这一步主要取到的值」：SSH 取输出、读寄存器取数值、串口/HTTP 取回包文本
- 失败/出错时会自动到诊断知识库匹配可能原因与处理建议
- 运行结果落在 data_dir/scenario_runs.json，可回看、可导出 Markdown 报告
"""
from __future__ import annotations

import copy
import re
import threading
import time
import uuid

from ..contract import fail, ok
from ..store import scenario_runs, save_scenario_runs, scenarios, save_scenarios, settings
from . import audit, http_client, kb
from .modbus import manager as modbus
from .s7 import manager as s7
from .serial_service import manager as serial
from .ssh import manager as ssh

MAX_STEPS = 50
MAX_RUNS_KEPT = 50
VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

TYPES: list[dict] = [
    {"key": "ssh_exec", "label": "SSH 执行命令", "group": "ssh", "write": False},
    {"key": "modbus_read", "label": "Modbus 读", "group": "modbus", "write": False},
    {"key": "modbus_write", "label": "Modbus 写", "group": "modbus", "write": True},
    {"key": "s7_read", "label": "S7 读", "group": "s7", "write": False},
    {"key": "s7_write", "label": "S7 写", "group": "s7", "write": True},
    {"key": "serial_exchange", "label": "串口收发", "group": "serial", "write": True},
    {"key": "http_get", "label": "HTTP GET", "group": "http", "write": False},
    {"key": "http_request", "label": "HTTP 请求", "group": "http", "write": True},
    {"key": "wait", "label": "等待", "group": "wait", "write": False},
]
_TYPE_MAP = {t["key"]: t for t in TYPES}

DEFAULT_PARAMS: dict[str, dict] = {
    "ssh_exec": {"cmd": "", "sid": ""},
    "modbus_read": {"kind": "holding", "addr": 0, "count": 1},
    "modbus_write": {"kind": "holding", "addr": 0, "value": ""},
    "s7_read": {"address": "DB1.DBD0", "count": 1, "vtype": "AUTO"},
    "s7_write": {"address": "DB1.DBD0", "value": "", "count": 1, "vtype": "AUTO"},
    "serial_exchange": {"data": "", "hex": False, "wait_ms": 500},
    "http_get": {"url": ""},
    "http_request": {"url": "", "method": "POST", "headers": {}, "body": "",
                     "insecure": True, "auto_request_id": True},
    "wait": {"ms": 500},
}


class StepError(Exception):
    """步骤执行失败（连接未建立、设备异常等）。"""


class StepStopped(Exception):
    """场景被手动停止。"""


def _conn() -> dict:
    try:
        sess = ssh.sessions().get("sessions") or []
        n = sum(1 for s in sess if s.get("connected"))
    except Exception:
        n = 0
    try:
        mb = bool(modbus.status().get("connected"))
    except Exception:
        mb = False
    try:
        s7c = bool(s7.status().get("connected"))
    except Exception:
        s7c = False
    try:
        se = bool(serial.status().get("connected"))
    except Exception:
        se = False
    return {"ssh": n, "modbus": mb, "s7": s7c, "serial": se}


def _fmt_vals(vals) -> str:
    def one(v):
        if isinstance(v, bool):
            return "1" if v else "0"
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v)
    return ", ".join(one(v) for v in (vals or []))


def _subst_str(s: str, variables: dict) -> str:
    def rep(m):
        name = m.group(1)
        if name in variables:
            return str(variables[name])
        return m.group(0)
    return VAR_RE.sub(rep, s)


def _subst(obj, variables: dict):
    if isinstance(obj, str):
        return _subst_str(obj, variables)
    if isinstance(obj, list):
        return [_subst(x, variables) for x in obj]
    if isinstance(obj, dict):
        return {k: _subst(v, variables) for k, v in obj.items()}
    return obj


def _to_num(s):
    try:
        return float(str(s).strip())
    except (TypeError, ValueError):
        return None


def _short(s: str, n: int = 160) -> str:
    s = str(s or "").replace("\r", "").replace("\n", "\\n")
    return s if len(s) <= n else s[: n - 1] + "…"


def check_expect(expect: dict, subject: str) -> tuple[bool, str]:
    """按断言规则校验。返回 (是否通过, 失败说明)。"""
    if not isinstance(expect, dict):
        return True, ""
    op = str(expect.get("op") or "").strip().lower()
    if not op:
        return True, ""
    raw_v = expect.get("value")
    raw_v2 = expect.get("value2")
    want = "" if raw_v is None else str(raw_v)
    want2 = "" if raw_v2 is None else str(raw_v2)
    subj = "" if subject is None else str(subject)
    subj_s = subj.strip()
    num_s = _to_num(subj_s)
    num_w = _to_num(want)
    num_w2 = _to_num(want2)

    if op == "truthy":
        return (subj_s != ""), ("期望非空，实际为空" if subj_s == "" else "")
    if op == "empty":
        return (subj_s == ""), ("" if subj_s == "" else f"期望为空，实际为「{_short(subj_s)}」")
    if op == "eq":
        good = (num_s is not None and num_w is not None and num_s == num_w) or subj_s == want.strip()
        return good, ("" if good else f"期望等于「{_short(want, 60)}」，实际「{_short(subj_s)}」")
    if op == "ne":
        good = not ((num_s is not None and num_w is not None and num_s == num_w) or subj_s == want.strip())
        return good, ("" if good else f"期望不等于「{_short(want, 60)}」，实际相同「{_short(subj_s)}」")
    if op in ("gt", "lt", "ge", "le"):
        if num_s is not None and num_w is not None:
            a, b = num_s, num_w
        else:
            a, b = subj_s, want.strip()
        good = {"gt": a > b, "lt": a < b, "ge": a >= b, "le": a <= b}[op]
        names = {"gt": "大于", "lt": "小于", "ge": "≥", "le": "≤"}
        return good, ("" if good else f"期望{names[op]}「{_short(want, 60)}」，实际「{_short(subj_s)}」")
    if op == "between":
        if num_s is None or num_w is None or num_w2 is None:
            return False, f"区间断言需要数值：期望 {_short(want, 30)}~{_short(want2, 30)}，实际「{_short(subj_s)}」"
        lo, hi = min(num_w, num_w2), max(num_w, num_w2)
        good = lo <= num_s <= hi
        return good, ("" if good else f"期望在 {_short(want, 30)}~{_short(want2, 30)} 之间，实际「{_short(subj_s)}」")
    if op == "contains":
        good = want in subj
        return good, ("" if good else f"期望包含「{_short(want, 60)}」，实际「{_short(subj_s)}」")
    if op == "not_contains":
        good = want not in subj
        return good, ("" if good else f"期望不包含「{_short(want, 60)}」，实际「{_short(subj_s)}」")
    if op == "regex":
        try:
            good = re.search(want, subj) is not None
        except re.error as e:
            return False, f"正则表达式无效：{e}"
        return good, ("" if good else f"期望匹配 /{_short(want, 60)}/，实际「{_short(subj_s)}」")
    return True, ""


class ScenarioManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._run: dict | None = None
        self._running = False
        self._scenario: dict | None = None

    # ---------------- 元信息 ----------------
    def types(self) -> dict:
        return ok(
            types=[{"key": t["key"], "label": t["label"]} for t in TYPES],
            max_steps=MAX_STEPS,
            readonly=audit.readonly(),
            conn=_conn(),
        )

    def status(self) -> dict:
        with self._lock:
            run = copy.deepcopy(self._run) if self._run else None
            running = self._running
        return ok(running=running, run=run, conn=_conn(), readonly=audit.readonly())

    # ---------------- 场景 CRUD ----------------
    @staticmethod
    def _summary(s: dict) -> dict:
        steps = s.get("steps") or []
        return {
            "id": s.get("id"), "name": s.get("name", ""), "description": s.get("description", ""),
            "steps_count": len(steps), "updated_at": s.get("updated_at", 0),
        }

    def list_scenarios(self) -> dict:
        rows = scenarios()
        rows = sorted([r for r in rows if isinstance(r, dict)], key=lambda r: -int(r.get("updated_at") or 0))
        return ok(scenarios=[self._summary(r) for r in rows])

    def get_scenario(self, sid: str) -> dict:
        for r in scenarios():
            if isinstance(r, dict) and r.get("id") == sid:
                return ok(id=r.get("id"), name=r.get("name", ""), description=r.get("description", ""),
                          steps=r.get("steps") or [], created_at=r.get("created_at", 0),
                          updated_at=r.get("updated_at", 0))
        return fail("场景不存在")

    def save_scenario(self, body: dict) -> dict:
        if not isinstance(body, dict):
            return fail("参数格式不正确")
        name = str(body.get("name") or "").strip() or "未命名场景"
        if len(name) > 80:
            return fail("场景名称过长（最多 80 字）")
        raw_steps = body.get("steps")
        if not isinstance(raw_steps, list):
            return fail("steps 必须是数组")
        if len(raw_steps) > MAX_STEPS:
            return fail(f"步骤数超过上限（最多 {MAX_STEPS} 步）")
        steps = []
        for i, st in enumerate(raw_steps):
            if not isinstance(st, dict):
                return fail(f"第 {i + 1} 步格式不正确")
            stype = str(st.get("type") or "")
            if stype not in _TYPE_MAP:
                return fail(f"第 {i + 1} 步的类型不受支持：{stype}")
            params = st.get("params") if isinstance(st.get("params"), dict) else {}
            merged = copy.deepcopy(DEFAULT_PARAMS.get(stype, {}))
            merged.update({k: v for k, v in params.items() if k != "_headersText"})
            exp = st.get("expect") if isinstance(st.get("expect"), dict) else {}
            steps.append({
                "id": str(st.get("id") or uuid.uuid4().hex[:8]),
                "type": stype,
                "name": str(st.get("name") or _TYPE_MAP[stype]["label"])[:80],
                "params": merged,
                "save_as": str(st.get("save_as") or "").strip()[:40],
                "expect": {"op": str(exp.get("op") or ""), "value": str(exp.get("value") or ""),
                           "value2": str(exp.get("value2") or "")},
                "retries": max(0, min(int(st.get("retries") or 0), 5)),
                "timeout": max(1, min(float(st.get("timeout") or 10), 120)),
                "continue_on_fail": bool(st.get("continue_on_fail")),
                "enabled": st.get("enabled") is not False,
                "note": str(st.get("note") or "")[:500],
            })
        now = int(time.time())
        rows = scenarios()
        sid = str(body.get("id") or "").strip()
        saved = None
        if sid:
            for i, r in enumerate(rows):
                if isinstance(r, dict) and r.get("id") == sid:
                    rows[i] = {**r, "name": name, "description": str(body.get("description") or ""),
                               "steps": steps, "updated_at": now}
                    saved = rows[i]
                    break
            if saved is None:
                return fail("场景不存在")
        else:
            saved = {"id": uuid.uuid4().hex[:10], "name": name, "description": str(body.get("description") or ""),
                     "steps": steps, "created_at": now, "updated_at": now}
            rows.append(saved)
        save_scenarios(rows)
        return ok(id=saved["id"], scenario=self._summary(saved) | {"steps": saved["steps"]})

    def delete_scenario(self, sid: str) -> dict:
        rows = scenarios()
        left = [r for r in rows if not (isinstance(r, dict) and r.get("id") == sid)]
        if len(left) == len(rows):
            return fail("场景不存在")
        save_scenarios(left)
        return ok(removed=sid)

    # ---------------- 运行 ----------------
    def run(self, body: dict) -> dict:
        if not isinstance(body, dict):
            return fail("参数格式不正确")
        sc = body.get("scenario")
        if not isinstance(sc, dict):
            return fail("缺少 scenario")
        name = str(sc.get("name") or "").strip() or "临时场景"
        raw_steps = sc.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return fail("场景没有步骤")
        if len(raw_steps) > MAX_STEPS:
            return fail(f"步骤数超过上限（最多 {MAX_STEPS} 步）")
        for i, st in enumerate(raw_steps):
            if not isinstance(st, dict):
                return fail(f"第 {i + 1} 步格式不正确")
            if str(st.get("type") or "") not in _TYPE_MAP:
                return fail(f"第 {i + 1} 步的类型不受支持：{st.get('type')}")
        with self._lock:
            if self._running:
                return fail("已有场景在运行，请等待结束或先停止")
            run = {
                "id": uuid.uuid4().hex[:10],
                "scenario_id": str(sc.get("id") or ""),
                "name": name,
                "description": str(sc.get("description") or ""),
                "started": int(time.time()),
                "finished": 0,
                "duration_ms": 0,
                "total": len(raw_steps),
                "passed": 0,
                "failed": 0,
                "verdict": "running",
                "steps": [],
                "variables": {},
            }
            self._run = run
            self._scenario = copy.deepcopy(sc)
            self._stop = threading.Event()
            self._running = True
            t = threading.Thread(target=self._worker, args=(run, self._scenario, self._stop),
                                 name="scenario-run", daemon=True)
            self._thread = t
            t.start()
        try:
            audit.log("scenario", "场景运行", f"开始：{name}（{len(raw_steps)} 步）")
        except Exception:
            pass
        return ok(run_id=run["id"])

    def stop(self) -> dict:
        with self._lock:
            if not self._running:
                return ok(stopping=False)
            self._stop.set()
            return ok(stopping=True)

    def runs(self, limit: int = 30) -> dict:
        try:
            limit = max(1, min(int(limit or 30), 100))
        except (TypeError, ValueError):
            limit = 30
        rows = [r for r in scenario_runs() if isinstance(r, dict)]
        out = []
        for r in reversed(rows[-limit:]):
            out.append({
                "id": r.get("id"), "name": r.get("name", ""), "started": r.get("started", 0),
                "finished": r.get("finished", 0), "duration_ms": r.get("duration_ms", 0),
                "total": r.get("total", 0), "passed": r.get("passed", 0), "failed": r.get("failed", 0),
                "verdict": r.get("verdict", ""),
            })
        return ok(runs=out)

    def run_detail(self, rid: str) -> dict:
        rows = [r for r in scenario_runs() if isinstance(r, dict)]
        for r in reversed(rows):
            if r.get("id") == rid:
                return ok(**r)
        with self._lock:
            if self._run and self._run.get("id") == rid:
                return ok(**copy.deepcopy(self._run))
        return fail("运行记录不存在")

    def report(self, rid: str) -> dict:
        rows = [r for r in scenario_runs() if isinstance(r, dict)]
        run = next((r for r in reversed(rows) if r.get("id") == rid), None)
        if run is None:
            with self._lock:
                if self._run and self._run.get("id") == rid:
                    run = copy.deepcopy(self._run)
        if run is None:
            return fail("运行记录不存在")
        md = self._build_report(run)
        fname = f"scenario-report-{time.strftime('%Y%m%d-%H%M%S')}.md"
        return ok(markdown=md, filename=fname)

    # ---------------- 内部：执行 ----------------
    @staticmethod
    def _build_report(run: dict) -> str:
        verdict_txt = {"pass": "通过", "fail": "有失败", "stopped": "已停止", "running": "运行中"}.get(
            run.get("verdict"), str(run.get("verdict") or "未知"))
        status_txt = {"ok": "通过", "fail": "断言失败", "error": "出错", "skipped": "跳过", "running": "运行中"}
        started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(run.get("started") or 0)))
        lines = [
            f"# 场景运行报告：{run.get('name') or '未命名'}",
            "",
            f"- 运行 ID：`{run.get('id', '')}`",
            f"- 开始时间：{started}",
            f"- 耗时：{run.get('duration_ms', 0)} ms",
            f"- 结论：**{verdict_txt}**",
            f"- 步骤：共 {run.get('total', 0)} 步，通过 {run.get('passed', 0)}，失败 {run.get('failed', 0)}",
            "",
            "## 步骤明细",
            "",
            "| # | 步骤 | 类型 | 结果 | 耗时(ms) | 关键取值 | 说明 |",
            "|---|---|---|---|---|---|---|",
        ]
        def cell(s, n=80):
            s = _short(str(s or ""), n).replace("|", "\\|")
            return s
        for st in run.get("steps") or []:
            lines.append(
                f"| {int(st.get('idx', 0)) + 1} | {cell(st.get('name'))} | {cell(st.get('type'))} | "
                f"{status_txt.get(st.get('status'), st.get('status'))} | {st.get('duration_ms', 0)} | "
                f"{cell(st.get('subject'), 120)} | {cell(st.get('error') or st.get('note') or '', 160)} |"
            )
        problems = [s for s in (run.get("steps") or []) if s.get("status") in ("fail", "error")]
        if problems:
            lines += ["", "## 失败与诊断", ""]
            for st in problems:
                lines.append(f"### 第 {int(st.get('idx', 0)) + 1} 步：{st.get('name')}")
                lines.append("")
                if st.get("error"):
                    lines.append(f"- 失败原因：{st.get('error')}")
                if st.get("subject"):
                    lines.append(f"- 实际取值：`{_short(st.get('subject'), 300)}`")
                for item in st.get("kb") or []:
                    lines.append(f"- 诊断建议【{item.get('title', '')}】：{item.get('remedy', '')}")
                    if item.get("cause"):
                        lines.append(f"  - 可能原因：{item.get('cause')}")
                lines.append("")
        lines.append("")
        return "\n".join(lines)

    def _worker(self, run: dict, scenario: dict, stop: threading.Event) -> None:
        t0 = time.perf_counter()
        variables: dict = {}
        steps = scenario.get("steps") or []
        try:
            for i, step in enumerate(steps):
                st0 = time.perf_counter()
                stype = str(step.get("type") or "")
                meta = _TYPE_MAP.get(stype, {"label": stype, "group": "any", "write": False})
                name = str(step.get("name") or meta["label"])
                res = {
                    "idx": i, "name": name, "type": stype, "status": "ok",
                    "duration_ms": 0, "subject": "", "error": "", "kb": [], "note": str(step.get("note") or ""),
                }
                if step.get("enabled") is False:
                    res["status"] = "skipped"
                    res["note"] = res["note"] or "未启用"
                elif stop.is_set():
                    res["status"] = "skipped"
                    res["error"] = "场景已手动停止"
                else:
                    try:
                        self._run_step(step, stype, meta, variables, stop, res, stop_event=stop)
                    except StepStopped:
                        res["status"] = "skipped"
                        res["error"] = "场景已手动停止"
                    except StepError as e:
                        res["status"] = "error"
                        res["error"] = str(e)
                    except Exception as e:  # noqa: BLE001
                        res["status"] = "error"
                        res["error"] = f"步骤执行异常：{e}"
                    if res["status"] in ("fail", "error"):
                        try:
                            text = f"{res.get('error', '')} {res.get('subject', '')} {name}"
                            res["kb"] = kb.match(meta.get("group", "any"), text, limit=2)
                        except Exception:
                            res["kb"] = []
                res["duration_ms"] = int((time.perf_counter() - st0) * 1000)
                with self._lock:
                    run["steps"].append(res)
                    run["passed"] = sum(1 for s in run["steps"] if s.get("status") == "ok")
                    run["failed"] = sum(1 for s in run["steps"] if s.get("status") in ("fail", "error"))
                    run["duration_ms"] = int((time.perf_counter() - t0) * 1000)
                    run["variables"] = dict(variables)
                    stopped_now = stop.is_set()
                if res["status"] in ("fail", "error") and not step.get("continue_on_fail") and not stopped_now:
                    # 后续步骤标记为跳过
                    for j in range(i + 1, len(steps)):
                        s2 = steps[j]
                        m2 = _TYPE_MAP.get(str(s2.get("type") or ""), {"label": str(s2.get("type") or "")})
                        with self._lock:
                            run["steps"].append({
                                "idx": j, "name": str(s2.get("name") or m2["label"]), "type": str(s2.get("type") or ""),
                                "status": "skipped", "duration_ms": 0, "subject": "",
                                "error": f"前一步（第 {i + 1} 步）未通过，未继续执行", "kb": [],
                                "note": str(s2.get("note") or ""),
                            })
                    break
        finally:
            elapsed = int((time.perf_counter() - t0) * 1000)
            with self._lock:
                # 补齐任何缺失的步骤（理论上不会发生）
                done_idx = {s.get("idx") for s in run["steps"]}
                for j in range(len(steps)):
                    if j not in done_idx:
                        run["steps"].append({"idx": j, "name": str(steps[j].get("name") or ""),
                                             "type": str(steps[j].get("type") or ""), "status": "skipped",
                                             "duration_ms": 0, "subject": "", "error": "未执行", "kb": [], "note": ""})
                run["steps"].sort(key=lambda s: int(s.get("idx", 0)))
                run["passed"] = sum(1 for s in run["steps"] if s.get("status") == "ok")
                run["failed"] = sum(1 for s in run["steps"] if s.get("status") in ("fail", "error"))
                run["duration_ms"] = elapsed
                run["finished"] = int(time.time())
                if stop.is_set():
                    run["verdict"] = "stopped"
                elif run["failed"] > 0:
                    run["verdict"] = "fail"
                else:
                    run["verdict"] = "pass"
                snapshot = copy.deepcopy(run)
                self._run = snapshot
                self._running = False
            try:
                rows = [r for r in scenario_runs() if isinstance(r, dict)]
                rows.append(snapshot)
                rows = rows[-MAX_RUNS_KEPT:]
                save_scenario_runs(rows)
            except Exception:
                pass
            try:
                verdict_txt = {"pass": "通过", "fail": "有失败", "stopped": "已停止"}.get(snapshot["verdict"], "")
                audit.log("scenario", "场景运行",
                          f"结束：{snapshot.get('name')} -> {verdict_txt}（通过 {snapshot['passed']} / 失败 {snapshot['failed']} / 共 {snapshot['total']}，{elapsed}ms）")
            except Exception:
                pass

    def _run_step(self, step: dict, stype: str, meta: dict, variables: dict, stop: threading.Event,
                  res: dict, stop_event: threading.Event) -> None:
        params = _subst(copy.deepcopy(step.get("params") or {}), variables)
        expect = _subst(copy.deepcopy(step.get("expect") or {}), variables)
        try:
            timeout = float(step.get("timeout") or 10)
        except (TypeError, ValueError):
            timeout = 10.0
        timeout = max(1.0, min(timeout, 120.0))
        try:
            retries = max(0, min(int(step.get("retries") or 0), 5))
        except (TypeError, ValueError):
            retries = 0

        if meta.get("write"):
            blocked = audit.ensure_writable(f"场景步骤：{res['name']}")
            if blocked:
                raise StepError(blocked.get("error") or "当前为只读模式")

        last_err = ""
        for attempt in range(retries + 1):
            if stop.is_set():
                raise StepStopped()
            try:
                subject, detail = self._exec_one(stype, params, timeout, stop)
            except StepError as e:
                last_err = str(e)
                if attempt < retries:
                    stop.wait(0.5)
                    continue
                raise
            ok_assert, msg = check_expect(expect, subject)
            if ok_assert:
                res["status"] = "ok"
                res["subject"] = subject if isinstance(subject, str) else str(subject)
                res["detail"] = detail
                res["error"] = ""
                res["attempts"] = attempt + 1
                save_as = str(step.get("save_as") or "").strip()
                if save_as and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", save_as):
                    variables[save_as] = subject
                return
            last_err = msg
            if attempt < retries:
                stop.wait(0.5)
                continue
            res["status"] = "fail"
            res["subject"] = subject if isinstance(subject, str) else str(subject)
            res["detail"] = detail
            res["error"] = msg
            res["attempts"] = attempt + 1
            return

    def _active_sid(self) -> str:
        try:
            s = ssh.sessions()
        except Exception:
            return ""
        if s.get("active_id"):
            return str(s.get("active_id"))
        for item in s.get("sessions") or []:
            if item.get("connected"):
                return str(item.get("id") or "")
        return ""

    def _exec_one(self, stype: str, params: dict, timeout: float, stop: threading.Event) -> tuple[str, dict]:
        if stype == "ssh_exec":
            cmd = str(params.get("cmd") or "")
            if not cmd.strip():
                raise StepError("命令不能为空")
            sid = str(params.get("sid") or "").strip() or self._active_sid() or "default"
            r = ssh.exec(sid, cmd, timeout)
            if not r.get("ok"):
                raise StepError(r.get("error") or "SSH 执行失败")
            out = str(r.get("stdout") or "")
            err = str(r.get("stderr") or "")
            subject = out.strip()
            if not subject and err.strip():
                subject = err.strip()
            detail = {"exit_status": r.get("exit_status"), "stdout": out, "stderr": err, "session_id": sid}
            res = subject
            if not res and r.get("exit_status") not in (0, None):
                res = f"exit {r.get('exit_status')}"
            return res, detail

        if stype == "modbus_read":
            r = modbus.read(params.get("kind") or "holding", params.get("addr", 0),
                            params.get("count", 1), params.get("unit_id", 1))
            if not r.get("ok"):
                raise StepError(r.get("error") or "Modbus 读取失败")
            vals = r.get("values") or []
            return _fmt_vals(vals), {"values": vals, "kind": r.get("kind"), "addr": r.get("addr")}

        if stype == "modbus_write":
            r = modbus.write(params.get("kind") or "holding", params.get("addr", 0),
                             params.get("value"), params.get("unit_id", 1))
            if not r.get("ok"):
                raise StepError(r.get("error") or "Modbus 写入失败")
            return _fmt_vals([r.get("value")]), {"kind": r.get("kind"), "addr": r.get("addr")}

        if stype == "s7_read":
            r = s7.read(params.get("address") or "", params.get("count", 1), params.get("vtype") or "AUTO")
            if not r.get("ok"):
                raise StepError(r.get("error") or "S7 读取失败")
            vals = r.get("values") or []
            return _fmt_vals(vals), {"values": vals, "type": r.get("type"), "address": r.get("address")}

        if stype == "s7_write":
            r = s7.write(params.get("address") or "", params.get("value"), params.get("vtype") or "AUTO",
                         params.get("count", 1))
            if not r.get("ok"):
                raise StepError(r.get("error") or "S7 写入失败")
            return str(params.get("value") or ""), {"address": params.get("address")}

        if stype == "serial_exchange":
            st = serial.status()
            if not st.get("connected"):
                raise StepError("串口未打开，请先在串口页面连接")
            data = str(params.get("data") or "")
            as_hex = bool(params.get("hex"))
            try:
                wait_ms = int(float(params.get("wait_ms") or 500))
            except (TypeError, ValueError):
                wait_ms = 500
            wait_ms = max(0, min(wait_ms, 30000))
            mark = serial.rx_mark()
            r = serial.send({"text": data, "hex": as_hex, "newline": False})
            if not r.get("ok"):
                raise StepError(r.get("error") or "串口发送失败")
            if stop.wait(wait_ms / 1000.0) and wait_ms > 0:
                raise StepStopped()
            raw = serial.rx_since(mark)
            enc = str((st.get("meta") or {}).get("encoding") or "utf-8")
            try:
                text = raw.decode(enc, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            return text, {"tx_hex": r.get("hex"), "rx_hex": raw.hex(" ").upper(), "rx_bytes": len(raw),
                          "wait_ms": wait_ms}

        if stype == "http_get":
            url = str(params.get("url") or "").strip()
            if not url:
                raise StepError("URL 不能为空")
            r = http_client.request({
                "method": "GET", "url": url, "timeout": timeout,
                "insecure": bool(params.get("insecure", True)),
                "auto_request_id": bool(params.get("auto_request_id", False)),
                "save_history": False,
            }, record_history=False)
            if not r.get("ok"):
                raise StepError(r.get("error") or "HTTP 请求失败")
            return str(r.get("body") or ""), {"status": r.get("status"), "elapsed_ms": r.get("elapsed_ms"),
                                               "reason": r.get("reason")}

        if stype == "http_request":
            url = str(params.get("url") or "").strip()
            if not url:
                raise StepError("URL 不能为空")
            headers = params.get("headers") if isinstance(params.get("headers"), dict) else {}
            r = http_client.request({
                "method": str(params.get("method") or "POST").upper(), "url": url,
                "headers": headers, "body": params.get("body") or None, "timeout": timeout,
                "insecure": bool(params.get("insecure", True)),
                "auto_request_id": bool(params.get("auto_request_id", True)),
                "save_history": False,
            }, record_history=False)
            if not r.get("ok"):
                raise StepError(r.get("error") or "HTTP 请求失败")
            return str(r.get("body") or ""), {"status": r.get("status"), "elapsed_ms": r.get("elapsed_ms"),
                                               "reason": r.get("reason"), "request_id": r.get("request_id")}

        if stype == "wait":
            try:
                ms = int(float(params.get("ms") or 500))
            except (TypeError, ValueError):
                ms = 500
            ms = max(0, min(ms, 60000))
            if stop.wait(ms / 1000.0) and ms > 0:
                raise StepStopped()
            return "", {"ms": ms}

        raise StepError(f"不支持的步骤类型：{stype}")


manager = ScenarioManager()
