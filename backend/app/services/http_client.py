# -*- coding: utf-8 -*-
"""HTTP 调试：发送任意 HTTP 请求（现场设备/RCS 接口联调），带模板、历史与设置。

与其它模块不同：网络层失败（连不上、超时、证书错误）是「请求结果」而不是接口错误，
所以 send() 始终返回 200 + {"ok": false, "error": ...}，前端会把 error 显示在响应区。
"""
from __future__ import annotations

import json
import time
import uuid

from ..contract import fail, ok
from ..store import http_data, save_http_data
from . import audit

MAX_RESP_BODY = 200 * 1024  # 200KB，超出截断
MAX_HISTORY = 100

_TEXT_CT = (
    "text/", "application/json", "application/xml", "application/javascript",
    "application/x-www-form-urlencoded", "+json", "+xml", "application/problem+json",
)


def _templates() -> list[dict]:
    rcs_headers = {
        "Content-Type": "application/json",
        "Accept": "*/*",
        "X-lr-version": "4.1",
    }
    return [
        {
            "id": "rcs-task-submit",
            "name": "RCS 提交搬运任务",
            "method": "POST",
            "basePath": "/rcs/rtas",
            "path": "/api/robot/controller/task/submit",
            "headers": dict(rcs_headers),
            "bodyText": json.dumps({
                "reqCode": "REQ-001",
                "reqTime": "2026-12-19 10:00:00",
                "clientCode": "WCS001",
                "tokenCode": "TOKEN001",
                "warehouseCode": "WH01",
                "taskCode": "TASK001",
                "type": "1",
                "priority": "0",
                "podCode": "P001",
                "startNode": "N001",
                "endNode": "N002",
                "action": "up",
            }, ensure_ascii=False, indent=2),
            "insecureDefault": True,
            "autoRequestId": True,
        },
        {
            "id": "rcs-task-cancel",
            "name": "RCS 取消任务",
            "method": "POST",
            "basePath": "/rcs/rtas",
            "path": "/api/robot/controller/task/cancel",
            "headers": dict(rcs_headers),
            "bodyText": json.dumps({"reqCode": "REQ-002", "taskCodes": ["TASK001"]}, ensure_ascii=False, indent=2),
            "insecureDefault": True,
            "autoRequestId": True,
        },
        {
            "id": "rcs-agv-status",
            "name": "RCS 查询 AGV 状态",
            "method": "POST",
            "basePath": "/rcs/rtas",
            "path": "/api/robot/controller/agv/status",
            "headers": dict(rcs_headers),
            "bodyText": json.dumps({"reqCode": "REQ-003"}, ensure_ascii=False),
            "insecureDefault": True,
            "autoRequestId": True,
        },
        {
            "id": "basic-get",
            "name": "简单 GET 探测",
            "method": "GET",
            "basePath": "",
            "path": "/",
            "headers": {"Accept": "*/*"},
            "bodyText": "",
            "insecureDefault": True,
            "autoRequestId": False,
        },
    ]


def get_templates() -> dict:
    return ok(templates=_templates())


def get_settings() -> dict:
    return ok(form=http_data().get("form") or {})


def save_settings(body: dict) -> dict:
    form = (body or {}).get("form", body)
    if not isinstance(form, dict):
        return fail("参数格式不正确", validation=True)
    data = http_data()
    cur = dict(data.get("form") or {})
    for k in ("host", "insecure", "auto_request_id", "base_path", "timeout"):
        if k in form:
            cur[k] = form[k]
    data["form"] = cur
    save_http_data(data)
    return ok(form=cur)


def _history() -> list:
    return http_data().get("history") or []


def history(limit: int = 30) -> dict:
    try:
        limit = max(1, min(int(limit or 30), MAX_HISTORY))
    except (TypeError, ValueError):
        limit = 30
    items = []
    for h in reversed(_history()[-MAX_HISTORY:]):
        items.append({
            "id": h.get("id"), "ts": h.get("ts"),
            "ok": h.get("ok"), "status": h.get("status"),
            "method": h.get("method"), "url": h.get("url"),
            "duration_ms": h.get("duration_ms"),
        })
        if len(items) >= limit:
            break
    return ok(items=items)


def history_detail(hid: str) -> dict:
    for h in _history():
        if h.get("id") == hid:
            return ok(**h)
    return fail("历史记录不存在")


def clear_history() -> dict:
    data = http_data()
    data["history"] = []
    save_http_data(data)
    return ok(cleared=True)


def _hexdump(data: bytes) -> str:
    lines = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        hexs = " ".join(f"{b:02X}" for b in chunk)
        ascii_ = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{off:08X}  {hexs:<47}  {ascii_}")
    return "\n".join(lines)


def _is_text_type(ct: str) -> bool:
    ct = (ct or "").lower()
    return any(t in ct for t in _TEXT_CT)


def request(body: dict, *, record_history: bool | None = None) -> dict:
    """执行一次 HTTP 请求。返回值 ok=True 表示拿到了响应（无论状态码），ok=False 表示传输层失败。"""
    if not isinstance(body, dict):
        return fail("参数格式不正确", validation=True)
    method = str(body.get("method") or "GET").upper()
    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        return fail(f"不支持的请求方法：{method}", validation=True)
    url = str(body.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return fail("URL 必须以 http:// 或 https:// 开头", validation=True)
    headers_in = body.get("headers") if isinstance(body.get("headers"), dict) else {}
    headers = {str(k).strip(): str(v) for k, v in headers_in.items() if str(k).strip()}
    raw_body = body.get("body")
    payload = None
    if raw_body not in (None, "") and method not in ("GET", "HEAD"):
        payload = raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body)
    try:
        timeout = float(body.get("timeout") or 10)
    except (TypeError, ValueError):
        timeout = 10.0
    timeout = max(0.5, min(timeout, 120.0))
    insecure = bool(body.get("insecure"))
    auto_rid = bool(body.get("auto_request_id"))
    if record_history is None:
        record_history = body.get("save_history", True)
    save_hist = bool(record_history)

    request_id = ""
    lower_keys = {k.lower(): k for k in headers}
    manual_rid = headers.get(lower_keys.get("x-lr-request-id", ""), "") if "x-lr-request-id" in lower_keys else ""
    if auto_rid and not str(manual_rid).strip():
        request_id = str(uuid.uuid4())
        headers["X-lr-request-id"] = request_id
    elif str(manual_rid).strip():
        request_id = str(manual_rid).strip()

    def _remember(result: dict) -> None:
        if not save_hist:
            return
        data = http_data()
        rows = list(data.get("history") or [])
        rows.append({
            "id": uuid.uuid4().hex[:10],
            "ts": int(time.time()),
            "ok": bool(result.get("ok")),
            "status": result.get("status") or 0,
            "reason": result.get("reason") or "",
            "method": method,
            "url": url,
            "duration_ms": result.get("elapsed_ms") or 0,
            "request_id": result.get("request_id") or "",
            "req_headers": headers,
            "req_body": raw_body if isinstance(raw_body, str) else ("" if raw_body is None else str(raw_body)),
            "resp_headers": result.get("headers") or {},
            "resp_body": result.get("body") or "",
            "body_bytes": result.get("body_bytes") or 0,
            "encoding": result.get("encoding") or "",
            "binary": bool(result.get("binary")),
            "truncated": bool(result.get("truncated")),
            "error": result.get("error") or "",
        })
        data["history"] = rows[-MAX_HISTORY:]
        try:
            save_http_data(data)
        except Exception:
            pass

    def _audit(res: dict) -> None:
        try:
            desc = f"{method} {url}"
            if res.get("ok"):
                desc += f" -> {res.get('status')} ({res.get('elapsed_ms')}ms, {res.get('body_bytes')}B)"
            else:
                desc += f" -> 失败：{res.get('error', '')}"
            audit.log("http", "HTTP 请求", desc)
        except Exception:
            pass

    try:
        import httpx
    except Exception as e:  # pragma: no cover
        return fail(f"HTTP 组件不可用：{e}")

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout, verify=not insecure, follow_redirects=True) as client:
            resp = client.request(method, url, headers=headers, content=payload)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            raw = resp.content or b""
            body_bytes = len(raw)
            ct = resp.headers.get("content-type", "")
            encoding = ""
            binary = False
            truncated = body_bytes > MAX_RESP_BODY
            shown = raw[:MAX_RESP_BODY]
            if _is_text_type(ct) or not ct:
                try:
                    resp.encoding  # httpx 自动推断
                    enc = resp.encoding or "utf-8"
                    text = shown.decode(enc, errors="replace")
                    encoding = enc
                except Exception:
                    binary = True
            else:
                binary = True
            if binary:
                text = _hexdump(shown)
                encoding = "hex"
            result = ok(
                status=resp.status_code,
                reason=resp.reason_phrase or "",
                elapsed_ms=elapsed_ms,
                url=str(resp.url),
                headers=dict(resp.headers),
                body=text,
                body_bytes=body_bytes,
                encoding=encoding,
                binary=binary,
                truncated=truncated,
                request_id=request_id,
            )
    except Exception as e:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        msg = str(e) or e.__class__.__name__
        result = {
            "ok": False,
            "error": f"请求失败：{msg}",
            "elapsed_ms": elapsed_ms,
            "url": url,
            "method": method,
            "request_id": request_id,
        }
    _remember(result)
    _audit(result)
    return result


def public_send(body: dict) -> dict:
    """给 /api/http/send 用：无论成功失败都走 200。"""
    return request(body)
