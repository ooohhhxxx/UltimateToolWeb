# -*- coding: utf-8 -*-
"""本机敏感字段加密：优先 Windows DPAPI（当前用户级），非 Windows 退化为 base64 标记。

- encrypt(text)：空值返回 ""；已带前缀的值原样返回（幂等）
- decrypt(value)：支持 "dpapi:" / "b64:" 前缀；不带前缀视为旧版明文原样返回（向后兼容）
- is_protected(value)：是否已加密
"""
from __future__ import annotations

import base64
import ctypes
import sys

PREFIX_DPAPI = "dpapi:"
PREFIX_B64 = "b64:"
_IS_WIN = sys.platform == "win32"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


if _IS_WIN:
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(data: bytes, protect: bool) -> bytes:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        inp, _inbuf = _blob(data)
        out = _DataBlob()
        fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(inp), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise OSError("DPAPI 调用失败")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            if out.pbData:
                kernel32.LocalFree(out.pbData)


def is_protected(value) -> bool:
    return isinstance(value, str) and value.startswith((PREFIX_DPAPI, PREFIX_B64))


def encrypt(text) -> str:
    s = "" if text is None else str(text)
    if not s or is_protected(s):
        return s
    raw = s.encode("utf-8")
    if _IS_WIN:
        try:
            return PREFIX_DPAPI + base64.b64encode(_dpapi(raw, True)).decode("ascii")
        except Exception:
            pass
    return PREFIX_B64 + base64.b64encode(raw).decode("ascii")


def decrypt(value) -> str:
    s = "" if value is None else str(value)
    if not s:
        return ""
    try:
        if s.startswith(PREFIX_DPAPI):
            raw = base64.b64decode(s[len(PREFIX_DPAPI):])
            if _IS_WIN:
                return _dpapi(raw, False).decode("utf-8")
            return ""
        if s.startswith(PREFIX_B64):
            return base64.b64decode(s[len(PREFIX_B64):]).decode("utf-8")
    except Exception:
        return ""
    return s  # 旧版明文，向后兼容
