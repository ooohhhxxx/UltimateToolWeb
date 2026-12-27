# -*- coding: utf-8 -*-
"""v1.1.19 工程化重构测试：Win32 封装拆分、SFTP 混入类拆分、前端补丁资产命名。"""
from __future__ import annotations

import pathlib


def test_winapi_helpers_safe_on_invalid_handles():
    from app import winapi

    assert winapi.find_own_window("不存在的窗口标题") == 0
    assert winapi.get_window_geom(0) is None
    assert winapi.set_window_topmost(0, True) is False
    assert winapi.hide_window(0) is False
    assert winapi.post_close(0) is False
    assert winapi.focus_window(0) is False
    assert winapi.process_exe_name(0) == ""


def test_desktop_wrappers_delegate_to_winapi():
    import desktop
    from app import winapi

    assert desktop._find_own_window() == winapi.find_own_window(desktop.APP_TITLE)
    assert desktop._get_window_geom(0) is None
    assert desktop._set_window_topmost(0, True) is False
    assert desktop._hide_window(0) is False
    assert desktop._post_close(0) is False
    assert desktop._focus_window(0) is False
    handle, created, _err = desktop._create_named_mutex()
    try:
        # 本机已有安装版实例在运行时 CreateMutexW 会返回有效句柄且 created=False（单实例语义）；
        # 无实例时为首次创建 created=True。两种情况下句柄都必须有效。
        assert handle and isinstance(created, bool)
    finally:
        if handle:
            desktop._close_handle(handle)


def test_ssh_manager_uses_sftp_mixin():
    from app.services import sftp_ops
    from app.services.ssh import MAX_TEXT_BYTES, MAX_UPLOAD_RECORDS, MAX_ZIP_BYTES, SSHManager, manager

    assert issubclass(SSHManager, sftp_ops.SftpOpsMixin)
    assert hasattr(manager, "sftp_zip") and hasattr(manager, "sftp_upload")
    assert MAX_TEXT_BYTES == sftp_ops.MAX_TEXT_BYTES == 8 * 1024 * 1024
    assert MAX_ZIP_BYTES == sftp_ops.MAX_ZIP_BYTES == 256 * 1024 * 1024
    assert MAX_UPLOAD_RECORDS == sftp_ops.MAX_UPLOAD_RECORDS == 50


def test_frontend_patch_assets_naming_and_tray_option():
    repo = pathlib.Path(__file__).resolve().parents[2]
    html = (repo / "frontend/v1.1.9-dist/index.html").read_text(encoding="utf-8")
    assert "utw-ui-fix.js" in html and "utw-v116-fix.js" not in html
    helper = repo / "frontend/v1.1.9-dist/assets/utw-ui-fix.js"
    assert helper.is_file()
    text = helper.read_text(encoding="utf-8")
    assert "最小化到托盘" in text and "utw-v117" in text
    patch_doc = (repo / "scripts/patch_frontend.py").read_text(encoding="utf-8")
    assert "utw-ui-fix.js" in patch_doc and "移除未实现的「最小化到托盘」" not in patch_doc
