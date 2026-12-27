# -*- coding: utf-8 -*-
"""Win32 原生文件对话框（v1.1.24）：另存为 / 选择文件夹。

仅在 Windows 桌面会话可用；其他平台 ``is_supported()`` 返回 False，由调用方回退到浏览器下载。
直接用 ctypes 调 comdlg32 / shell32 / ole32，不引入额外依赖，也不依赖 pywebview。
注意：这些调用会阻塞当前线程直到用户关闭对话框，路由层必须放到工作线程（asyncio.to_thread）。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

OFN_READONLY = 0x00000001
OFN_OVERWRITEPROMPT = 0x00000002
OFN_HIDEREADONLY = 0x00000004
OFN_NOCHANGEDIR = 0x00000008
OFN_PATHMUSTEXIST = 0x00000800
OFN_EXPLORER = 0x00080000

BIF_RETURNONLYFSDIRS = 0x0001
BIF_EDITBOX = 0x0010
BIF_NEWDIALOGSTYLE = 0x0040
BFFM_INITIALIZED = 0x0001
BFFM_SETSELECTIONW = 0x0400 + 2  # WM_USER + 2

COINIT_APARTMENTTHREADED = 0x2
MAX_PATH_BUF = 32768


def is_supported() -> bool:
    """当前平台是否可用原生文件对话框（仅 Windows）。"""
    return sys.platform == "win32"


def _owner_hwnd() -> int:
    """取当前前台窗口作为对话框 owner（仅当属于本进程时），让对话框显示在应用窗口之上。"""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return 0
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return hwnd if int(pid.value) == os.getpid() else 0
    except Exception:
        return 0


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


def save_file_dialog(title: str = "保存文件", initial_name: str = "", initial_dir: str = "") -> str | None:
    """弹出系统「另存为」对话框；用户取消返回 None。

    Args:
        title: 对话框标题。
        initial_name: 预填文件名。
        initial_dir: 初始目录（为空则用系统默认位置）。

    Returns:
        用户选择的完整路径，取消时返回 None。
    """
    if not is_supported():
        raise RuntimeError("当前平台不支持系统保存对话框")
    try:
        comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
        buf = ctypes.create_unicode_buffer(initial_name or "", MAX_PATH_BUF)
        # 过滤器必须是双 NUL 结尾的成对字符串
        flt = ctypes.create_unicode_buffer("所有文件 (*.*)\0*.*\0\0")
        ofn = _OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
        ofn.hwndOwner = _owner_hwnd()
        ofn.lpstrFilter = ctypes.cast(flt, wintypes.LPCWSTR)
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
        ofn.nMaxFile = MAX_PATH_BUF
        ofn.lpstrInitialDir = initial_dir or None
        ofn.lpstrTitle = title or None
        ofn.Flags = (OFN_EXPLORER | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST
                     | OFN_HIDEREADONLY | OFN_NOCHANGEDIR)
        comdlg32.GetSaveFileNameW.argtypes = [ctypes.POINTER(_OPENFILENAMEW)]
        comdlg32.GetSaveFileNameW.restype = wintypes.BOOL
        if not comdlg32.GetSaveFileNameW(ctypes.byref(ofn)):
            return None
        chosen = (buf.value or "").strip()
        return chosen or None
    except Exception:
        raise


class _BROWSEINFOW(ctypes.Structure):
    _fields_ = [
        ("hwndOwner", wintypes.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", wintypes.LPWSTR),
        ("lpszTitle", wintypes.LPCWSTR),
        ("ulFlags", wintypes.UINT),
        ("lpfn", ctypes.c_void_p),
        ("lParam", wintypes.LPARAM),
        ("iImage", ctypes.c_int),
    ]


def pick_folder_dialog(title: str = "选择文件夹", initial_dir: str = "") -> str | None:
    """弹出系统「选择文件夹」对话框；用户取消返回 None。

    Args:
        title: 对话框标题。
        initial_dir: 初始定位目录（存在时才用于定位，失败不影响对话框打开）。

    Returns:
        用户选择的文件夹完整路径，取消时返回 None。
    """
    if not is_supported():
        raise RuntimeError("当前平台不支持文件夹选择对话框")
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    com_inited = False
    try:
        try:
            hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
            com_inited = hr in (0, 1)  # S_OK / S_FALSE
        except Exception:
            com_inited = False

        display = ctypes.create_unicode_buffer(260)
        init_buf = None
        callback = None
        if initial_dir:
            try:
                norm = os.path.abspath(initial_dir)
                if os.path.isdir(norm):
                    init_buf = ctypes.create_unicode_buffer(norm)
                    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                                 wintypes.WPARAM, wintypes.LPARAM)

                    def _cb(hwnd, msg, wparam, lparam):
                        try:
                            if msg == BFFM_INITIALIZED and init_buf is not None:
                                user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                                                wintypes.WPARAM, wintypes.LPARAM]
                                user32.SendMessageW.restype = ctypes.c_ssize_t
                                user32.SendMessageW(hwnd, BFFM_SETSELECTIONW, 1,
                                                    ctypes.cast(init_buf, ctypes.c_void_p).value or 0)
                        except Exception:
                            pass
                        return 0

                    callback = WNDPROC(_cb)
            except Exception:
                callback = None
                init_buf = None

        bi = _BROWSEINFOW()
        bi.hwndOwner = _owner_hwnd()
        bi.pidlRoot = None
        bi.pszDisplayName = ctypes.cast(display, wintypes.LPWSTR)
        bi.lpszTitle = title or "选择文件夹"
        bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX
        if callback is not None:
            try:
                bi.lpfn = ctypes.cast(callback, ctypes.c_void_p).value
            except Exception:
                bi.lpfn = None
        bi.lParam = 0
        bi.iImage = 0

        shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(_BROWSEINFOW)]
        shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
        if not pidl:
            return None
        try:
            path_buf = ctypes.create_unicode_buffer(MAX_PATH_BUF)
            shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
            ok = shell32.SHGetPathFromIDListW(ctypes.c_void_p(pidl),
                                              ctypes.cast(path_buf, ctypes.c_void_p))
            chosen = (path_buf.value or "").strip() if ok else ""
            return chosen or None
        finally:
            try:
                ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
                ole32.CoTaskMemFree(ctypes.c_void_p(pidl))
            except Exception:
                pass
    finally:
        if com_inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass
