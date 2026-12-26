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
v1.1.21：导出响应新增 secrets_scrubbed（本次清空的敏感键数量）；前端改接本导出接口与导入接口。
v1.1.22：本模块拆为 scenario_rules（规则/归一化/断言）+ scenario_engine（执行引擎混入）+ scenario_io（CRUD/导入导出混入）；
         本文件保留同名符号与 manager 单例，旧调用方无需改动；导出响应 secrets_scrubbed 计入 dataset 中的敏感键。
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
import time
import uuid

from .. import store
from ..contract import ApiError
from . import audit, http_client, kb  # noqa: F401  (兼容旧调用方/测试对 scenario.http_client 的引用)
from .scenario_engine import EngineMixin, StepError, StepStopped, _conn  # noqa: F401
from .scenario_rules import (  # noqa: F401  (对外保持 scenario 模块原命名空间)
    DEFAULT_PARAMS,
    MAX_DATASET_GROUPS,
    MAX_EXECUTIONS,
    MAX_IMPORT_PACKAGES,
    MAX_LOOP_INTERVAL_MS,
    MAX_RUNS_KEPT,
    MAX_STEPS,
    OPS,
    SCHEMA_ID,
    SECRET_KEY_RE,
    TYPES,
    VAR_NAME_RE,
    VAR_RE,
    _TYPE_MAP,
    _fmt_vals,
    _mask_vars,
    _norm_dataset,
    _norm_loop,
    _norm_step,
    _scrub_secrets,
    _subst,
    _subst_str,
    _to_num,
    check_expect,
    json_dumps,
)


class IOMixin:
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
        """导出单个场景为可分享的 JSON 包；敏感键值会被清空并标记 secrets_removed / secrets_scrubbed。

        v1.1.22：secrets_scrubbed 为本次清空的敏感键数量（覆盖步骤参数与变量集），前端据此提示用户；
        secrets_removed 保持为 bool 兼容旧字段。
        """
        sc = self.get_scenario(sid)
        steps = copy.deepcopy(sc.get("steps") or [])
        dataset = copy.deepcopy(sc.get("dataset") or [])
        scrubbed = _scrub_secrets(steps) + _scrub_secrets(dataset)
        return {
            "schema": SCHEMA_ID,
            "exported_at": time.time(),
            "name": str(sc.get("name") or ""),
            "description": str(sc.get("description") or ""),
            "steps": steps,
            "dataset": dataset,
            "secrets_removed": scrubbed > 0,
            "secrets_scrubbed": scrubbed,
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


class ScenarioManager(IOMixin, EngineMixin):
    """场景编排门面：场景 CRUD/导出导入见 scenario.py(IOMixin)，执行引擎见 scenario_engine.EngineMixin。"""


manager = ScenarioManager()
