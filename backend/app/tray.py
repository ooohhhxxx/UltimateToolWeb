# -*- coding: utf-8 -*-
"""Windows 系统托盘图标（v1.1.17）。

纯 Win32 实现（Shell_NotifyIconW + 隐藏顶层窗口 + 消息循环），不依赖第三方库：
- 左侧单击/双击托盘图标：恢复主窗口并移除托盘图标
- 右侧单击：弹出菜单「显示主窗口 / 退出程序」
- 隐藏窗口期间可通过 RegisterWindowMessage 广播唤醒（用于单实例重复启动时激活已有窗口）
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes

log = logging.getLogger("utw.tray")

WM_APP = 0x8000
WM_TRAYICON = WM_APP + 1
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO = 0x1
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
SW_HIDE, SW_SHOW, SW_RESTORE = 0, 5, 9
IMAGE_ICON = 1
LR_LOADFROMFILE, LR_DEFAULTSIZE = 0x10, 0x40
IDI_APPLICATION = 32512
HWND_BROADCAST = 0xFFFF
RESTORE_MESSAGE_NAME = "UltimateToolWeb_RestoreMainWindow_v1"
TASKBAR_CREATED_MESSAGE = "TaskbarCreated"
_ICON_UID = 1

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HANDLE),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HANDLE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def restore_message_id() -> int:
    """获取唤醒隐藏窗口的注册消息号（不可用时返回 0）。"""
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        return int(user32.RegisterWindowMessageW(RESTORE_MESSAGE_NAME) or 0)
    except Exception:
        return 0


def broadcast_restore() -> None:
    """广播唤醒隐藏到托盘的已有实例（隐藏窗口是顶层窗口，能收到广播）。"""
    if sys.platform != "win32":
        return
    msg = restore_message_id()
    if not msg:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostMessageW(ctypes.c_void_p(HWND_BROADCAST), msg, 0, 0)
    except Exception:
        pass


class TrayIcon:
    """系统托盘图标控制器（Windows 专用；其他平台所有方法安全返回 False）。"""

    def __init__(self, title: str = "调试工具", icon_path: str | None = None):
        self.title = title or "调试工具"
        self.icon_path = icon_path
        self._user32 = None
        self._shell32 = None
        self._k32 = None
        self._wndproc = None
        self._hwnd = 0
        self._hmod = 0
        self._hclass = 0
        self._hicon = 0
        self._icon_owned = False
        self._restore_msg = 0
        self._taskbar_msg = 0
        self._want_visible = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.RLock()
        self._visible = False
        self._on_show = None
        self._on_exit = None
        self._running = False

    # ---------- 公开接口 ----------
    def start(self, on_show, on_exit) -> bool:
        """启动消息线程（只启动一次）。on_show/on_exit 分别在恢复窗口、退出时调用。"""
        if sys.platform != "win32":
            return False
        with self._lock:
            self._on_show = on_show
            self._on_exit = on_exit
            if self._thread is not None and self._thread.is_alive():
                return True
            self._ready.clear()
            self._thread = threading.Thread(target=self._thread_main, name="utw-tray", daemon=True)
            self._thread.start()
        self._ready.wait(3.0)
        return bool(self._hwnd)

    def show_icon(self, balloon: bool = True) -> bool:
        """添加/刷新托盘图标并可弹出气泡提示。"""
        if sys.platform != "win32" or not self._hwnd:
            return False
        try:
            with self._lock:
                nid = self._build_nid(balloon=balloon)
                if not self._visible:
                    ok = bool(self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
                    if not ok:
                        log.warning("添加托盘图标失败（错误码 %s）", ctypes.get_last_error())
                        return False
                    self._visible = True
                    self._want_visible = True
                    # 确保再次隐藏时可收到鼠标消息/支持气泡
                    return True
                self._want_visible = True
                self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                return True
        except Exception:
            log.warning("显示托盘图标异常", exc_info=True)
            return False

    def set_tip(self, text: str) -> None:
        if text:
            self.title = text

    def hide_icon(self) -> None:
        if sys.platform != "win32" or not self._hwnd:
            return
        try:
            with self._lock:
                if self._visible:
                    nid = NOTIFYICONDATAW()
                    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                    nid.hWnd = ctypes.c_void_p(self._hwnd)
                    nid.uID = _ICON_UID
                    self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                    self._visible = False
                self._want_visible = False
        except Exception:
            pass

    def stop(self) -> None:
        """移除托盘图标并结束消息线程（可在任意线程调用）。"""
        if sys.platform != "win32":
            return
        self.hide_icon()
        hwnd = self._hwnd
        if hwnd:
            try:
                self._user32.PostMessageW(ctypes.c_void_p(int(hwnd)), WM_CLOSE, 0, 0)
            except Exception:
                pass
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(1.5)

    @property
    def visible(self) -> bool:
        return bool(self._visible)

    @property
    def hwnd(self) -> int:
        return int(self._hwnd)

    # ---------- 内部 ----------
    def _api(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        s = ctypes.WinDLL("shell32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u.RegisterClassW.restype = wintypes.ATOM
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        u.CreateWindowExW.restype = wintypes.HWND
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.DestroyWindow.restype = wintypes.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u.RegisterWindowMessageW.restype = wintypes.UINT
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 wintypes.UINT]
        u.LoadImageW.restype = wintypes.HANDLE
        u.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        u.LoadIconW.restype = wintypes.HANDLE
        u.DestroyIcon.argtypes = [wintypes.HANDLE]
        u.DestroyIcon.restype = wintypes.BOOL
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u.AppendMenuW.restype = wintypes.BOOL
        u.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     wintypes.HWND, wintypes.LPVOID]
        u.TrackPopupMenu.restype = wintypes.UINT
        u.DestroyMenu.argtypes = [wintypes.HMENU]
        u.DestroyMenu.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        s.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        s.Shell_NotifyIconW.restype = wintypes.BOOL
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HANDLE
        self._user32, self._shell32, self._k32 = u, s, k

    def _thread_main(self) -> None:
        try:
            self._api()
            u = self._user32
            self._hmod = int(self._k32.GetModuleHandleW(None) or 0)
            self._restore_msg = int(u.RegisterWindowMessageW(RESTORE_MESSAGE_NAME) or 0)
            self._taskbar_msg = int(u.RegisterWindowMessageW(TASKBAR_CREATED_MESSAGE) or 0)
            self._hicon = self._load_icon()
            self._wndproc = WNDPROC(self._wndproc_impl)
            wc = WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p).value
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = ctypes.c_void_p(self._hmod)
            wc.hIcon = 0
            wc.hCursor = 0
            wc.hbrBackground = 0
            wc.lpszMenuName = None
            wc.lpszClassName = "UltimateToolWebTrayWindow"
            atom = u.RegisterClassW(ctypes.byref(wc))
            if not atom and ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                log.warning("注册托盘窗口类失败（错误码 %s）", ctypes.get_last_error())
                return
            hwnd = u.CreateWindowExW(0, "UltimateToolWebTrayWindow", "UltimateToolWebTray", 0,
                                     0, 0, 0, 0, None, None, ctypes.c_void_p(self._hmod), None)
            if not hwnd:
                log.warning("创建托盘隐藏窗口失败（错误码 %s）", ctypes.get_last_error())
                return
            self._hwnd = int(hwnd)
            self._running = True
            self._ready.set()
            msg = wintypes.MSG()
            while True:
                ret = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            log.warning("托盘消息线程异常", exc_info=True)
        finally:
            self._running = False
            self._visible = False
            hwnd, self._hwnd = self._hwnd, 0
            if hwnd:
                try:
                    self._user32.DestroyWindow(ctypes.c_void_p(hwnd))
                except Exception:
                    pass
            if self._hicon and self._icon_owned:
                try:
                    self._user32.DestroyIcon(ctypes.c_void_p(self._hicon))
                except Exception:
                    pass
            self._hicon = 0

    def _load_icon(self) -> int:
        u = self._user32
        path = self.icon_path
        if path and os.path.isfile(path):
            try:
                h = u.LoadImageW(None, path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
                if h:
                    self._icon_owned = True
                    return int(h)
            except Exception:
                pass
        try:
            h = u.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))
            if h:
                return int(h)
        except Exception:
            pass
        return 0

    def _build_nid(self, balloon: bool = False) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = ctypes.c_void_p(self._hwnd)
        nid.uID = _ICON_UID
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = ctypes.c_void_p(self._hicon) if self._hicon else None
        tip = (self.title + "（点击恢复窗口，右键菜单可退出）")[:127]
        nid.szTip = tip
        if balloon:
            nid.uFlags |= NIF_INFO
            nid.szInfoTitle = self.title[:63]
            nid.szInfo = "已最小化到托盘，单击托盘图标可恢复窗口"
            nid.dwInfoFlags = NIIF_INFO
        return nid

    def _popup_menu(self) -> None:
        u = self._user32
        hwnd = self._hwnd
        menu = u.CreatePopupMenu()
        if not menu:
            return
        try:
            u.AppendMenuW(menu, MF_STRING, 1, "显示主窗口")
            u.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            u.AppendMenuW(menu, MF_STRING, 2, "退出程序")
            pt = POINT()
            u.GetCursorPos(ctypes.byref(pt))
            u.SetForegroundWindow(ctypes.c_void_p(hwnd))
            cmd = int(u.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0,
                                       ctypes.c_void_p(hwnd), None))
            u.PostMessageW(ctypes.c_void_p(hwnd), WM_NULL, 0, 0)
            if cmd == 1:
                self._do_show()
            elif cmd == 2:
                self._do_exit()
        finally:
            u.DestroyMenu(menu)

    def _do_show(self) -> None:
        try:
            self.hide_icon()
        except Exception:
            pass
        cb = self._on_show
        if cb:
            try:
                cb()
            except Exception:
                log.warning("恢复主窗口回调异常", exc_info=True)

    def _do_exit(self) -> None:
        try:
            self.hide_icon()
        except Exception:
            pass
        cb = self._on_exit
        if cb:
            try:
                cb()
            except Exception:
                log.warning("托盘退出回调异常", exc_info=True)

    def _wndproc_impl(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAYICON:
                ev = int(lparam) & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._do_show()
                elif ev == WM_RBUTTONUP:
                    self._popup_menu()
                return 0
            if self._restore_msg and msg == self._restore_msg:
                self._do_show()
                return 0
            if self._taskbar_msg and msg == self._taskbar_msg:
                # Explorer 重启后托盘区重建：若当前应显示图标则重新注册（v1.1.18）
                if self._want_visible:
                    try:
                        with self._lock:
                            self._visible = False
                            nid = self._build_nid(balloon=False)
                            if self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                                self._visible = True
                    except Exception:
                        log.debug("任务栏重建后恢复托盘图标失败", exc_info=True)
                return 0
            if msg == WM_COMMAND:
                cmd = int(wparam) & 0xFFFF
                if cmd == 1:
                    self._do_show()
                elif cmd == 2:
                    self._do_exit()
                return 0
            if msg == WM_CLOSE:
                self.hide_icon()
                self._user32.DestroyWindow(ctypes.c_void_p(int(hwnd)))
                return 0
            if msg == WM_DESTROY:
                self._user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.debug("托盘窗口消息处理异常", exc_info=True)
        return self._user32.DefWindowProcW(ctypes.c_void_p(int(hwnd)), msg, wparam, lparam)


_default_tray: TrayIcon | None = None
_default_lock = threading.Lock()


def get_tray(title: str = "调试工具", icon_path: str | None = None) -> TrayIcon:
    """进程级单例托盘控制器。"""
    global _default_tray
    with _default_lock:
        if _default_tray is None:
            _default_tray = TrayIcon(title=title, icon_path=icon_path)
        elif icon_path and not _default_tray.icon_path:
            _default_tray.icon_path = icon_path
        return _default_tray
