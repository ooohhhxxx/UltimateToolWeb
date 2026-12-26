# -*- coding: utf-8 -*-
"""场景编排的规则与归一化（v1.1.22 自 scenario.py 拆出）：步骤类型表、字段归一化、断言判断、脱敏与掩码。

纯函数、无 IO；被 scenario.py（CRUD/导入导出）与 scenario_engine.py（执行引擎）共用。
"""
from __future__ import annotations

import re
import uuid

from ..contract import ApiError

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


def _scrub_secrets(obj) -> int:
    """递归清空敏感键的值（原地修改），返回清空的键数量（v1.1.22 起返回计数，0 表示无改动）。

    仅做「尽力而为」的键名匹配：用于避免分享场景包时带出 Authorization/令牌类的值；
    正文（如 HTTP body、命令字符串）里的凭据无法可靠识别，需要在导出提示里由用户自查。
    """
    count = 0
    if isinstance(obj, dict):
        for k in list(obj.keys()):
            if isinstance(k, str) and SECRET_KEY_RE.search(k) and not isinstance(obj[k], (dict, list)):
                if obj[k] not in ("", None):
                    obj[k] = ""
                    count += 1
            else:
                count += _scrub_secrets(obj[k])
    elif isinstance(obj, list):
        for item in obj:
            count += _scrub_secrets(item)
    return count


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


def json_dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)
