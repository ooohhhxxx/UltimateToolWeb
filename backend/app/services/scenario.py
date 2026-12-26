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

v1.1.20 扩展（向后兼容，旧字段语义不变）：
- GET  /api/scenario/{id}/export → {"schema":"utw.scenario/1", exported_at, name, description,
                                     steps, dataset, secrets_removed}
  导出前递归清空步骤参数与变量集中的敏感键（password / token / authorization 等），并置 secrets_removed。
- POST /api/scenario/import 请求体 {"data"|"packages": 包或包数组, "policy":"rename|overwrite|skip"}
  → {"ok", policy, created, updated, skipped, failed, invalid_steps, items}
  非法步骤丢弃并计数；单次 store.save_scenarios 落库（内含事务，失败整体回滚）。
- POST /api/scenario/run 新增可选字段：
    mode: "single" | "batch"   batch 用变量集 dataset 逐组串行执行
    loop: {"times": N, "interval_ms": M, "stop_on_fail": true}  N=0 表示持续到停止/失败
  批量/循环总计最多 MAX_EXECUTIONS 次执行；一个 run 记录内，steps 仅保留「当前/最后一次执行」的步骤明细，
  各次执行汇总在 items[]，避免记录体积随轮次线性膨胀。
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
VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# 批量/循环上限：既约束单次请求，也约束「持续运行」在无人干预时的资源占用
MAX_EXECUTIONS = 500
MAX_DATASET_GROUPS = 100
MAX_IMPORT_PACKAGES = 200
MAX_LOOP_INTERVAL_MS = 3_600_000
SCHEMA_ID = "utw.scenario/1"
# 导出/汇总时脱敏的键名特征（匹配 params / headers / 变量集里的键）
SECRET_KEY_RE = re.compile(
    r"(password|passwd|passphrase|pwd|secret|token|authorization|cookie|api[_-]?key|private[_-]?key|credential)",
    re.I,
)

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


def _scrub_secrets(obj) -> bool:
    """递归清空敏感键的值（原地修改），返回是否发生过改动。

    仅做「尽力而为」的键名匹配：用于避免分享场景包时带出 Authorization/令牌类的值；
    正文（如 HTTP body、命令字符串）里的凭据无法可靠识别，需要在导出提示里由用户自查。
    """
    changed = False
    if isinstance(obj, dict):
        for k in list(obj.keys()):
            if isinstance(k, str) and SECRET_KEY_RE.search(k) and not isinstance(obj[k], (dict, list)):
                if obj[k] not in ("", None):
                    obj[k] = ""
                    changed = True
            elif _scrub_secrets(obj[k]):
                changed = True
    elif isinstance(obj, list):
        for item in obj:
            if _scrub_secrets(item):
                changed = True
    return changed


def _norm_dataset(raw) -> list[dict]:
    """变量集归一化：每组是一个 {变量名: 标量} 的 dict；非法键/值静默丢弃，最多 MAX_DATASET_GROUPS 组。"""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for grp in raw:
        if len(out) >= MAX_DATASET_GROUPS:
            break
        if not isinstance(grp, dict):
            continue
        clean: dict = {}
        for k, v in grp.items():
            key = str(k or "").strip()
            if not VAR_NAME_RE.match(key):
                continue
            if isinstance(v, (dict, list)):
                continue
            if v is None:
                clean[key] = ""
            elif isinstance(v, (bool, int, float)):
                clean[key] = v
            else:
                clean[key] = str(v)[:2000]
        out.append(clean)
    return out


def _norm_loop(raw) -> dict | None:
    """循环参数归一化。未传 loop 返回 None（单次执行）；times=0 表示持续运行直到停止/失败。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ApiError("loop 参数格式不正确")
    has_times = "times" in raw and raw.get("times") not in (None, "")
    try:
        times = int(raw.get("times") if has_times else 1)
    except (TypeError, ValueError):
        raise ApiError("循环次数必须是整数") from None
    if times < 0:
        raise ApiError("循环次数不能为负数（0 表示持续运行）")
    if times > MAX_EXECUTIONS:
        raise ApiError(f"循环次数不能超过 {MAX_EXECUTIONS}")
    try:
        interval_ms = int(raw.get("interval_ms") or 0)
    except (TypeError, ValueError):
        raise ApiError("循环间隔必须是整数（毫秒）") from None
    interval_ms = max(0, min(interval_ms, MAX_LOOP_INTERVAL_MS))
    return {"times": times, "interval_ms": interval_ms, "stop_on_fail": bool(raw.get("stop_on_fail", True))}


def _mask_vars(variables: dict) -> dict:
    """运行记录里保存的变量值脱敏副本（敏感键显示为 ***，长字符串截断）。"""
    out: dict = {}
    for k, v in (variables or {}).items():
        if SECRET_KEY_RE.search(str(k)):
            out[str(k)] = "***"
        else:
            s = str(v)
            out[str(k)] = s if len(s) <= 200 else s[:199] + "…"
    return out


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
        if "dataset" in body and body.get("dataset") is not None and not isinstance(body.get("dataset"), list):
            raise ApiError("dataset 必须是数组（每个元素是一组变量）")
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
            # 未携带 dataset 字段时保留旧值（旧前端保存场景不会传这个字段）
            if "dataset" in body:
                rec["dataset"] = _norm_dataset(body.get("dataset"))
            else:
                rec.setdefault("dataset", [])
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

    # ---------- 导出 / 导入（v1.1.20） ----------
    def export_scenario(self, sid: str) -> dict:
        """导出单个场景为可分享的 JSON 包；敏感键值会被清空并标记 secrets_removed。"""
        sc = self.get_scenario(sid)
        steps = copy.deepcopy(sc.get("steps") or [])
        dataset = copy.deepcopy(sc.get("dataset") or [])
        removed = _scrub_secrets(steps)
        if _scrub_secrets(dataset):
            removed = True
        return {
            "schema": SCHEMA_ID,
            "exported_at": time.time(),
            "name": str(sc.get("name") or ""),
            "description": str(sc.get("description") or ""),
            "steps": steps,
            "dataset": dataset,
            "secrets_removed": bool(removed),
        }

    def import_scenarios(self, body: dict) -> dict:
        """导入一个或多个场景包。非法步骤丢弃并计数；写库为单次 save_scenarios（事务原子）。"""
        if not isinstance(body, dict):
            raise ApiError("参数格式不正确")
        policy = str(body.get("policy") or "rename").strip().lower()
        if policy not in ("rename", "overwrite", "skip"):
            raise ApiError("冲突策略只能是 rename / overwrite / skip")
        raw = body.get("packages")
        if raw is None:
            raw = body.get("data")
        if raw is None:
            if "steps" in body and "name" in body:
                raw = body  # 也接受直接 POST 单个场景包
            else:
                raise ApiError("缺少要导入的场景数据")
        pkgs = raw if isinstance(raw, list) else [raw]
        if not pkgs:
            raise ApiError("没有可导入的场景")
        if len(pkgs) > MAX_IMPORT_PACKAGES:
            raise ApiError(f"单次最多导入 {MAX_IMPORT_PACKAGES} 个场景")

        items: list[dict] = []
        invalid_total = 0
        created = updated = skipped = failed = 0
        with self._lock:
            rows = store.scenarios()
            names = {str(s.get("name") or "").strip() for s in rows}
            now = time.time()
            for i, pkg in enumerate(pkgs):
                if not isinstance(pkg, dict):
                    failed += 1
                    items.append({"index": i + 1, "name": "", "action": "failed", "error": "场景包格式不正确"})
                    continue
                name = str(pkg.get("name") or "").strip()[:200]
                if not name:
                    failed += 1
                    items.append({"index": i + 1, "name": "", "action": "failed", "error": "场景名称不能为空"})
                    continue
                raw_steps = pkg.get("steps")
                if not isinstance(raw_steps, list):
                    failed += 1
                    items.append({"index": i + 1, "name": name, "action": "failed", "error": "steps 必须是数组"})
                    continue
                steps: list[dict] = []
                invalid = 0
                for j, r in enumerate(raw_steps):
                    st = _norm_step(r, j) if len(steps) < MAX_STEPS else None
                    if st is None:
                        invalid += 1
                    else:
                        steps.append(st)
                invalid_total += invalid
                if not steps:
                    failed += 1
                    items.append({"index": i + 1, "name": name, "action": "failed", "error": "没有有效步骤"})
                    continue
                desc = str(pkg.get("description") or "")[:1000]
                ds = _norm_dataset(pkg.get("dataset"))
                existing = next((s for s in rows if str(s.get("name") or "").strip() == name), None)
                if existing is not None and policy == "skip":
                    skipped += 1
                    items.append({"index": i + 1, "name": name, "id": existing.get("id"),
                                  "action": "skipped", "steps": len(steps), "invalid_steps": invalid})
                    continue
                if existing is not None and policy == "overwrite":
                    existing.update({"name": name, "description": desc, "steps": steps,
                                     "dataset": ds, "updated": now})
                    updated += 1
                    items.append({"index": i + 1, "name": name, "id": existing.get("id"),
                                  "action": "updated", "steps": len(steps), "invalid_steps": invalid})
                    continue
                final = name
                if final in names:
                    base = name[:190]
                    k = 1
                    while True:
                        cand = (base + ("（导入）" if k == 1 else f"（导入{k}）"))[:200]
                        if cand not in names:
                            final = cand
                            break
                        k += 1
                rec = {"id": uuid.uuid4().hex[:10], "name": final, "description": desc,
                       "steps": steps, "dataset": ds, "updated": now}
                rows.append(rec)
                names.add(final)
                created += 1
                items.append({"index": i + 1, "name": final, "id": rec["id"],
                              "action": "created", "steps": len(steps), "invalid_steps": invalid})
            if created or updated:
                store.save_scenarios(rows)
        return {"ok": True, "policy": policy, "created": created, "updated": updated,
                "skipped": skipped, "failed": failed, "invalid_steps": invalid_total, "items": items}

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
        # ---- v1.1.20：批量（数据驱动）与循环参数 ----
        mode = str(body.get("mode") or "single").strip().lower()
        if mode not in ("single", "batch"):
            raise ApiError("运行模式只能是 single 或 batch")
        raw_ds = body.get("dataset") if "dataset" in body else scenario.get("dataset")
        dataset = _norm_dataset(raw_ds)
        if mode == "batch" and not dataset:
            raise ApiError("批量运行需要至少一组变量数据（dataset）")
        loop = _norm_loop(body.get("loop"))
        cases: list[dict | None] = dataset if mode == "batch" else [None]
        if loop is None:
            planned: int | None = len(cases)
        elif loop["times"] == 0:
            planned = None  # 持续运行，执行次数动态统计
        else:
            planned = loop["times"] * len(cases)
        if planned is not None and planned > MAX_EXECUTIONS:
            raise ApiError(f"计划执行 {planned} 次，超过上限 {MAX_EXECUTIONS} 次，请减少循环次数或数据组数")
        # total 沿用旧契约：场景步骤总数（含被禁用的步骤，与 v1.1.19 的 total 语义一致）
        total = len(steps) * (planned if planned is not None else 1)
        with self._lock:
            if self._running:
                raise ApiError("已有场景在运行，请等待结束或先停止")
            rid = uuid.uuid4().hex[:12]
            sid = str(scenario.get("id") or "").strip() or uuid.uuid4().hex[:10]
            run = {
                "id": rid, "scenario_id": sid,
                "name": str(scenario.get("name") or "临时场景"),
                "started": time.time(), "finished": None,
                "verdict": "running", "total": total, "passed": 0, "failed": 0,
                "duration_ms": 0, "trigger": "manual", "steps": [],
                "mode": mode, "loop": dict(loop) if loop is not None else None,
                "executions_planned": planned, "executions_done": 0,
                "items": [], "current": None, "steps_per_exec": len(steps),
            }
            self._run = run
            self._running = True
            self._stop_evt = threading.Event()
            t = threading.Thread(
                target=self._worker,
                args=(run, copy.deepcopy(steps), self._stop_evt, mode, copy.deepcopy(cases), loop),
                name="scenario-run", daemon=True,
            )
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
        rows = store.scenario_runs(limit=limit, newest_first=True)
        out = []
        for r in rows:
            out.append({k: v for k, v in r.items() if k != "steps"})
        return {"runs": out}

    def run_detail(self, rid: str) -> dict:
        r = store.scenario_run_get(rid)
        if r is not None:
            return r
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
        ]
        loop = run.get("loop") if isinstance(run.get("loop"), dict) else None
        multi = run.get("mode") == "batch" or loop is not None
        if multi:
            lines.append(f"- 模式：{'批量（数据驱动）' if run.get('mode') == 'batch' else '单次'} · "
                         f"单次步骤 {int(run.get('steps_per_exec') or 0)} 个")
            if loop is not None:
                cyc = "持续运行（直到停止或失败）" if not loop.get("times") else f"{loop.get('times')} 轮"
                lines.append(f"- 循环：{cyc}，间隔 {int(loop.get('interval_ms') or 0)} ms，"
                             f"{'失败即停' if loop.get('stop_on_fail') else '失败继续'}")
            planned = run.get("executions_planned")
            lines.append(f"- 执行：已完成 {run.get('executions_done', len(run.get('items') or []))}"
                         f"{'' if planned is None else ' / ' + str(planned)} 次")
            if run.get("note"):
                lines.append(f"- 备注：{self._one_line(run.get('note'), 200)}")
        lines += [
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
        items = run.get("items") or []
        if multi and items:
            lines += [
                "",
                "## 执行汇总（批量 / 循环）",
                "",
                "| # | 轮次 | 数据组 | 结果 | 通过 | 失败 | 用时(ms) | 首个失败步骤 | 错误 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
            for it in items:
                lines.append(
                    f"| {it.get('index', '')} | {it.get('round', '')} | {it.get('case') or '-'} | "
                    f"{self._status_text(it.get('verdict'))} | {it.get('passed', 0)} | {it.get('failed', 0)} | "
                    f"{int(it.get('duration_ms') or 0)} | {self._one_line(it.get('failed_step') or '', 40) or '-'} | "
                    f"{self._one_line(it.get('error') or '', 100) or '-'} |"
                )
        return "\n".join(lines) + "\n"

    def _worker(self, run: dict, steps: list[dict], stop_evt: threading.Event,
                mode: str = "single", cases: list[dict | None] | None = None,
                loop: dict | None = None) -> None:
        multi = mode == "batch" or loop is not None
        cases = cases or [None]
        step_n = len(steps)
        passed = 0
        failed = 0
        stopped = False
        exec_done = 0
        try:
            rnd = 0
            while True:
                rnd += 1
                round_failed = 0
                for c_idx, case in enumerate(cases):
                    if stop_evt.is_set():
                        stopped = True
                        break
                    if exec_done >= MAX_EXECUTIONS:
                        stopped = True
                        run["note"] = f"已达到最大执行次数 {MAX_EXECUTIONS}，自动停止"
                        break
                    exec_done += 1
                    variables: dict = {str(k): str(v) for k, v in (case or {}).items()}
                    case_no = c_idx + 1 if mode == "batch" else 0
                    with self._lock:
                        run["steps"] = []  # 只保留当前/最后一次执行的步骤明细
                        run["executions_done"] = exec_done
                        run["current"] = {"round": rnd, "case": case_no, "index": exec_done,
                                          "variables": _mask_vars(variables) if case else {}}
                        if run.get("executions_planned") is None:
                            run["total"] = passed + failed + step_n
                    t_exec = time.perf_counter()
                    exec_passed = 0
                    exec_failed = 0
                    exec_stopped = False
                    first_fail: dict | None = None
                    for idx, step in enumerate(steps):
                        if not step.get("enabled", True):
                            continue
                        if stop_evt.is_set():
                            exec_stopped = True
                            break
                        entry = self._run_one(run["id"], idx, step, variables, stop_evt, run.get("scenario_id", ""))
                        if multi:
                            entry["round"] = rnd
                            entry["case"] = case_no
                        with self._lock:
                            run["steps"].append(entry)
                        if entry["status"] == "stopped":
                            exec_stopped = True
                            break
                        if entry["status"] == "ok":
                            exec_passed += 1
                        else:
                            exec_failed += 1
                            if first_fail is None:
                                first_fail = {"name": entry.get("name") or "",
                                              "error": self._one_line(entry.get("error") or "", 200)}
                            if not step.get("continue_on_fail"):
                                break
                        with self._lock:
                            run["passed"] = passed + exec_passed
                            run["failed"] = failed + exec_failed
                    passed += exec_passed
                    failed += exec_failed
                    round_failed += exec_failed
                    item: dict = {
                        "round": rnd, "index": exec_done, "case": case_no,
                        "variables": _mask_vars(variables) if case else {},
                        "verdict": "stopped" if (exec_stopped or stop_evt.is_set()) else ("fail" if exec_failed else "pass"),
                        "passed": exec_passed, "failed": exec_failed,
                        "duration_ms": int((time.perf_counter() - t_exec) * 1000),
                    }
                    if first_fail:
                        item["failed_step"] = first_fail["name"]
                        item["error"] = first_fail["error"]
                    with self._lock:
                        run["passed"] = passed
                        run["failed"] = failed
                        run["items"].append(item)
                    if exec_stopped:
                        stopped = True
                        break
                if stopped:
                    break
                if loop is None:
                    break
                if loop["times"] and rnd >= loop["times"]:
                    break
                if loop["stop_on_fail"] and round_failed > 0:
                    run["note"] = f"第 {rnd} 轮存在失败，按「失败即停」结束"
                    break
                if loop["interval_ms"] > 0 and stop_evt.wait(loop["interval_ms"] / 1000.0):
                    stopped = True
                    break
            with self._lock:
                run["passed"] = passed
                run["failed"] = failed
                if run.get("executions_planned") is None:
                    run["total"] = passed + failed
                run["finished"] = time.time()
                run["duration_ms"] = int((run["finished"] - run["started"]) * 1000)
                run["verdict"] = "stopped" if stopped or stop_evt.is_set() else ("fail" if failed else "pass")
                run["current"] = None
        finally:
            with self._lock:
                self._running = False
                try:
                    store.append_scenario_run(run, MAX_RUNS_KEPT)
                except Exception:
                    pass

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
            try:
                r = ssh.exec(sid, cmd, min(timeout, 600), stop_evt=stop_evt)
            except ApiError as e:
                # v1.1.20：ssh.exec 收到停止信号会立即关闭通道并抛「已停止」，这里转成步骤级的停止态
                if e.message == "已停止":
                    raise StepStopped() from None
                raise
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
