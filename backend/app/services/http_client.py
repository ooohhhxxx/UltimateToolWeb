# -*- coding: utf-8 -*-
"""HTTP 调试：发送任意 HTTP 请求（现场设备/RCS 接口联调），带模板、历史与设置。

契约对齐 v1.1.9：
- POST /api/http/send → 始终 HTTP 200：
    拿到响应（含 4xx/5xx）→ {"ok": true, "status", "reason", "headers", "body", "body_bytes", "truncated",
                              "binary", "encoding", "content_encoding", "elapsed_ms", "url", "request_id", "value"}
    传输失败/参数错          → {"ok": false, "error", "status": null, "elapsed_ms", "request_id", "body": "", ...}
- GET  /api/http/templates → {"templates": [...]}（4 个 RCS-2000 模板，数据在 app/data/http_templates.json）
- GET  /api/http/settings  → {"form": {...}}；POST → {"ok": true}
- GET  /api/http/history?limit → {"items": [摘要]}；GET /api/http/history/{id} → 详情；DELETE → {"ok": true}
- 历史记录：{id(自增整数), ts, method, url, status, ok(1|0), duration_ms, request_id, req_headers, req_body,
            resp_headers, resp_body, error}
- 审计：proto "http"，action "http_<method>"，target=url，new_value=req_body，host=hostname:port
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .. import store
from ..contract import ApiError
from . import audit

MAX_RESP_BODY = 512 * 1024
MAX_HISTORY = 100

_TEXT_CT = (
    "text/", "application/json", "application/xml", "application/javascript",
    "application/x-www-form-urlencoded", "+json", "+xml", "application/problem+json",
)
_DATA = Path(__file__).resolve().parent.parent / "data" / "http_templates.json"
_lock = threading.RLock()


def _templates() -> list[dict]:
    try:
        return json.loads(_DATA.read_text(encoding="utf-8"))
    except Exception:
        return []


def get_templates() -> dict:
    return {"templates": _templates()}


def get_settings() -> dict:
    return {"form": store.http_form()}


def save_settings(body: dict) -> dict:
    form = (body or {}).get("form", body)
    if not isinstance(form, dict):
        raise ApiError("参数格式不正确")
    # 只更新 SQLite kv 里一行小 JSON，不再重写整个数据文件
    store.save_http_form(form)
    return {"ok": True}


def _summary(h: dict) -> dict:
    return {
        "id": h.get("id"), "ts": h.get("ts"), "method": h.get("method"), "url": h.get("url"),
        "status": h.get("status"), "ok": h.get("ok"), "duration_ms": h.get("duration_ms"),
        "request_id": h.get("request_id") or "", "error": h.get("error") or "",
    }


def history(limit: int = 30) -> dict:
    try:
        limit = max(1, min(int(limit or 30), MAX_HISTORY))
    except (TypeError, ValueError):
        limit = 30
    items = [_summary(h) for h in store.http_history_rows(limit)]
    return {"items": items}


def history_detail(hid) -> dict:
    try:
        want = int(hid)
    except (TypeError, ValueError):
        raise ApiError("历史记录不存在", 404) from None
    h = store.http_history_get(want)
    if h is None:
        raise ApiError("历史记录不存在", 404)
    return h


def clear_history() -> dict:
    store.http_history_clear()
    return {"ok": True}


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
    return (not ct) or any(t in ct for t in _TEXT_CT)


def _charset_of(ct: str) -> str:
    for part in (ct or "").split(";")[1:]:
        k, _, v = part.strip().partition("=")
        if k.strip().lower() == "charset" and v.strip():
            return v.strip().strip('"').strip("'")
    return ""


def _host_of(url: str) -> str:
    try:
        sp = urlsplit(url)
        host = sp.hostname or ""
        if sp.port:
            return f"{host}:{sp.port}"
        return host
    except Exception:
        return ""


def _friendly_error(exc: Exception) -> str:
    name = exc.__class__.__name__.lower()
    text = str(exc) or exc.__class__.__name__
    import httpx

    if isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout)) or isinstance(exc, TimeoutError):
        return "连接超时：网络不通或对方未响应"
    if isinstance(exc, (httpx.ConnectError, ConnectionError, OSError)) and "timed out" in text.lower():
        return "连接超时：网络不通或对方未响应"
    if isinstance(exc, ssl.SSLCertVerificationError) or "certificate" in text.lower() or "CERTIFICATE_VERIFY_FAILED" in text:
        return f"证书校验失败：{text}（可勾选跳过证书校验）"
    if isinstance(exc, httpx.ConnectError):
        low = text.lower()
        if "refused" in low or "拒绝" in text:
            return f"连接被拒绝：{text}"
        if "getaddrinfo" in low or "name or service" in low or "nodename" in low:
            return f"域名解析失败：{text}"
        if "timed out" in low or "timeout" in low:
            return "连接超时：网络不通或对方未响应"
        return f"连接失败：{text}"
    if isinstance(exc, httpx.HTTPError):
        return f"请求失败：{text}"
    return f"请求失败：{text}"


def _add_history(rec: dict) -> None:
    with _lock:
        try:
            store.http_history_add(rec, MAX_HISTORY)
        except Exception:
            pass


def request(body: dict) -> dict:
    """执行一次 HTTP 请求；返回原版契约结构（不抛业务异常，始终 200）。

    例外：只读模式下非 GET/HEAD/OPTIONS 请求会抛 ApiError（400），由全局异常处理器返回 {"error": ...}。
    """
    body = body if isinstance(body, dict) else {}
    method = str(body.get("method") or "GET").upper()
    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        method = "GET"
    url = str(body.get("url") or "").strip()
    headers_in = body.get("headers") if isinstance(body.get("headers"), dict) else {}
    headers = {str(k).strip(): str(v) for k, v in headers_in.items() if str(k).strip()}
    raw_body = body.get("body")
    req_body_text = "" if raw_body is None else (raw_body if isinstance(raw_body, str) else str(raw_body))
    try:
        timeout = float(body.get("timeout") or 10)
    except (TypeError, ValueError):
        timeout = 10.0
    timeout = max(0.1, min(timeout, 120.0))
    insecure = bool(body.get("insecure"))
    auto_rid = bool(body.get("auto_request_id"))
    save_hist = bool(body.get("save_history", True))

    def _record_and_audit(res: dict, req_headers: dict):
        ok_flag = bool(res.get("ok"))
        if save_hist:
            _add_history({
                "ts": time.time(), "method": method, "url": url,
                "status": res.get("status"), "ok": 1 if ok_flag else 0,
                "duration_ms": int(res.get("elapsed_ms") or 0),
                "request_id": res.get("request_id") or "",
                "req_headers": req_headers, "req_body": req_body_text,
                "resp_headers": res.get("headers") or {} if ok_flag else {},
                "resp_body": (res.get("body") or "") if ok_flag else "",
                "error": "" if ok_flag else (res.get("error") or ""),
            })
        try:
            audit.log("http", f"http_{method.lower()}", target=url, new_value=req_body_text[:1000],
                      ok=ok_flag, error="" if ok_flag else (res.get("error") or ""), host=_host_of(url))
        except Exception:
            pass

    def _fail(msg: str, rid: str = "") -> dict:
        res = {
            "ok": False, "error": msg, "status": None, "elapsed_ms": 0, "request_id": rid,
            "body": "", "body_bytes": 0, "reason": "", "headers": {}, "truncated": False,
            "binary": False, "encoding": "", "content_encoding": "", "url": url, "value": "",
        }
        _record_and_audit(res, headers)
        return res

    # URL 校验
    try:
        sp = urlsplit(url)
    except Exception:
        sp = None
    if not sp or sp.scheme.lower() not in ("http", "https") or not sp.hostname:
        return _fail("URL 必须是 http:// 或 https:// 且包含主机名")

    # 只读模式：HTTP 非只读方法可能修改远端资源，统一拦截并记入审计（v1.1.18）
    if method not in ("GET", "HEAD", "OPTIONS"):
        audit.block_if_readonly("http", f"http_{method.lower()}", f"HTTP {method} 请求", target=url)

    # request-id
    request_id = ""
    rid_key = next((k for k in headers if k.lower() == "x-lr-request-id"), None)
    if rid_key and str(headers.get(rid_key) or "").strip():
        request_id = str(headers[rid_key]).strip()
    elif auto_rid:
        request_id = uuid.uuid4().hex
        headers["X-lr-request-id"] = request_id
        rid_key = "X-lr-request-id"

    payload = None
    if method not in ("GET", "HEAD") and raw_body not in (None, ""):
        payload = raw_body.encode("utf-8") if isinstance(raw_body, str) else bytes(raw_body)

    try:
        import httpx
    except Exception as e:  # pragma: no cover
        return _fail(f"HTTP 组件不可用：{e}", request_id)

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout, verify=not insecure, follow_redirects=True) as client:
            with client.stream(method, url, headers=headers, content=payload) as resp:
                # 只读取到 MAX_RESP_BODY+1 字节就关闭连接：避免大响应整包进内存（截断仍有效）
                chunks: list[bytes] = []
                kept = 0
                total_read = 0
                truncated = False
                for part in resp.iter_bytes():
                    if not part:
                        continue
                    if kept < MAX_RESP_BODY:
                        take = part[: MAX_RESP_BODY - kept]
                        chunks.append(take)
                        kept += len(take)
                    total_read += len(part)
                    if total_read > MAX_RESP_BODY:
                        truncated = True
                        break
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            shown = b"".join(chunks)
            body_bytes = len(shown)
            if truncated:
                cl = str(resp.headers.get("content-length") or "").strip()
                if cl.isdigit() and not resp.headers.get("content-encoding"):
                    body_bytes = int(cl)
                else:
                    body_bytes = total_read
            ct = resp.headers.get("content-type", "")
            binary = False
            encoding = ""
            if _is_text_type(ct):
                cs = _charset_of(ct)
                enc = cs or (resp.charset_encoding if getattr(resp, "charset_encoding", None) else None) or "utf-8"
                try:
                    text = shown.decode(enc, errors="replace")
                    encoding = enc
                except LookupError:
                    text = shown.decode("utf-8", errors="replace")
                    encoding = "utf-8"
            else:
                binary = True
                text = _hexdump(shown)
            ce = resp.headers.get("content-encoding", "") or ""
            # 响应头按原版（urllib）风格输出首字母大写，如 Content-Type / Content-Length
            resp_headers = {
                "-".join(w[:1].upper() + w[1:] for w in k.split("-")): v
                for k, v in resp.headers.items()
            }
            res = {
                "ok": True, "status": resp.status_code, "reason": resp.reason_phrase or "",
                "headers": resp_headers, "body": text, "body_bytes": body_bytes,
                "truncated": truncated, "binary": binary, "encoding": encoding if not binary else "hex",
                "content_encoding": ce, "elapsed_ms": elapsed_ms, "url": str(resp.url),
                "request_id": request_id, "value": text,
            }
    except Exception as e:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        msg = _friendly_error(e)
        res = {
            "ok": False, "error": msg, "status": None, "elapsed_ms": elapsed_ms,
            "request_id": request_id, "body": "", "body_bytes": 0, "reason": "", "headers": {},
            "truncated": False, "binary": False, "encoding": "", "content_encoding": "",
            "url": url, "value": "",
        }
    _record_and_audit(res, headers)
    return res
