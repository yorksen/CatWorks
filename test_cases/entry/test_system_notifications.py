# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
"""桌面原生通知适配测试（AC-16 至 AC-19）。

全部使用假原生模块，不触发真实授权框、Toast 或通知中心。
"""

import base64
import sys
import threading
import types
from pathlib import Path

import pytest

from sources.entry import launcher
from sources.entry import system_notifications as sn


class _Backend:
    def __init__(self, allowed=True, error=None):
        self.allowed = allowed
        self.error = error
        self.permission_calls = 0
        self.calls = []

    def request_permission(self):
        self.permission_calls += 1
        if self.error:
            raise self.error
        return self.allowed

    def notify(self, title, body, key):
        self.calls.append((title, body, key))
        if self.error:
            raise self.error
        return True


def test_service_is_lazy_and_unsupported_platform_rolls_back():
    service = sn.SystemNotificationService(platform="linux")
    assert service._backend is None
    assert service.request_permission() == {"ok": False, "reason": "unsupported"}
    assert service.notify("标题", "正文", "key") is False


@pytest.mark.parametrize("allowed,expected", [
    (True, {"ok": True}),
    (False, {"ok": False, "reason": "denied"}),
])
def test_permission_result_mapping(allowed, expected):
    service = sn.SystemNotificationService()
    service._backend = _Backend(allowed=allowed)
    assert service.request_permission() == expected


def test_native_initialization_error_is_capability_unavailable(capsys):
    service = sn.SystemNotificationService()
    service._backend = _Backend(error=RuntimeError("native missing"))
    assert service.request_permission() == {"ok": False, "reason": "unsupported"}
    assert "初始化失败" in capsys.readouterr().out


def test_native_notify_deduplicates_and_contains_exceptions(capsys):
    service = sn.SystemNotificationService()
    backend = _Backend()
    service._backend = backend
    assert service.notify("标题", "正文", "same") is True
    assert service.notify("标题", "正文", "same") is False
    assert service.notify("标题", "正文", "") is False
    assert backend.calls == [("标题", "正文", "same")]

    service._backend = _Backend(error=RuntimeError("send failed"))
    assert service.notify("标题", "正文", "other") is False
    assert "原生发送异常" in capsys.readouterr().out


def test_js_bridge_exposes_only_permission_result():
    class Service:
        def request_permission(self):
            return {"ok": True}

    assert launcher.JsApi(Service()).request_completion_notification_permission() == {
        "ok": True}
    assert launcher.JsApi().request_completion_notification_permission() == {
        "ok": False, "reason": "unsupported"}


def test_js_bridge_opens_system_settings():
    class Service:
        def open_settings(self):
            return True

    assert launcher.JsApi(Service()).open_completion_notification_settings() == {
        "ok": True}
    assert launcher.JsApi().open_completion_notification_settings() == {"ok": False}


def _fake_appkit(monkeypatch, results):
    """注入伪 AppKit/Foundation，记录原生唤起调用并返回预设结果。"""
    calls = []

    class _NSURL:
        @staticmethod
        def URLWithString_(url):
            return {"url": url}

    class _Workspace:
        def openURL_(self, nsurl):
            calls.append(nsurl["url"])
            return results.pop(0) if results else False

    appkit = types.ModuleType("AppKit")
    appkit.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: _Workspace())
    foundation = types.ModuleType("Foundation")
    foundation.NSURL = _NSURL
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    return calls


def test_macos_open_settings_uses_native_workspace(monkeypatch):
    logs = []
    monkeypatch.setattr(sn, "_log", logs.append)
    calls = _fake_appkit(monkeypatch, [True])
    backend = sn._MacNotificationBackend.__new__(sn._MacNotificationBackend)
    assert backend.open_settings() is True
    assert calls == [sn._MAC_NOTIFICATION_SETTINGS_URLS[0]]
    assert "已打开系统通知设置" in logs[0]


def test_macos_open_settings_falls_back_to_cli(monkeypatch):
    monkeypatch.setattr(sn, "_log", lambda _msg: None)
    calls = _fake_appkit(monkeypatch, [False, False])
    cli = []

    def fake_run(args, **kwargs):
        cli.append(args)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(sn.subprocess, "run", fake_run)
    backend = sn._MacNotificationBackend.__new__(sn._MacNotificationBackend)
    assert backend.open_settings() is True
    assert calls == list(sn._MAC_NOTIFICATION_SETTINGS_URLS)
    assert cli == [["/usr/bin/open", sn._MAC_NOTIFICATION_SETTINGS_URLS[0]]]


def test_macos_open_settings_reports_failure(monkeypatch):
    logs = []
    monkeypatch.setattr(sn, "_log", logs.append)
    _fake_appkit(monkeypatch, [False, False])
    monkeypatch.setattr(sn.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=1))
    backend = sn._MacNotificationBackend.__new__(sn._MacNotificationBackend)
    assert backend.open_settings() is False
    assert any("打开系统通知设置失败" in line for line in logs)


def test_windows_open_settings_uses_ms_settings_uri(monkeypatch):
    calls = []
    monkeypatch.setattr(sn.os, "startfile", calls.append, raising=False)
    assert sn._WindowsNotificationBackend().open_settings() is True
    assert calls == ["ms-settings:notifications"]


def test_windows_open_settings_reports_failure(monkeypatch):
    logs = []
    monkeypatch.setattr(sn, "_log", logs.append)

    def boom(_uri):
        raise OSError("no handler")

    monkeypatch.setattr(sn.os, "startfile", boom, raising=False)
    assert sn._WindowsNotificationBackend().open_settings() is False
    assert any("打开通知设置失败" in line for line in logs)


def test_service_open_settings_delegates_and_reports_unsupported():
    service = sn.SystemNotificationService(platform="linux")
    assert service.open_settings() is False
    calls = []
    service._backend = types.SimpleNamespace(
        open_settings=lambda: calls.append(1) or True)
    assert service.open_settings() is True
    assert calls == [1]


class _FakeToaster:
    instances = []
    # 模拟 windows_toasts 的 toaster.notification_setting：返回一个带 .name 的对象，
    # 或 None（系统尚未认识该 AUMID）。测试可随时改类属性来切换状态。
    setting = types.SimpleNamespace(name="Enabled")

    def __init__(self, app_name, notifierAUMID=None):
        self.app_name = app_name
        self.aumid = notifierAUMID
        self.toasts = []
        self.__class__.instances.append(self)

    @property
    def notification_setting(self):
        return _FakeToaster.setting

    def show_toast(self, toast):
        self.toasts.append(toast)


class _FakeToast:
    def __init__(self, text_fields=None, tag=None):
        self.text_fields = text_fields
        self.tag = tag


def test_windows_toast_registers_stable_aumid_and_icon(monkeypatch, tmp_path):
    registrations = []
    aumid_calls = []
    package = types.ModuleType("windows_toasts")
    package.InteractableWindowsToaster = _FakeToaster
    package.Toast = _FakeToast
    registry = types.ModuleType("windows_toasts.register_hkey_aumid")
    registry.register_hkey = lambda *args: registrations.append(args)
    monkeypatch.setitem(sys.modules, "windows_toasts", package)
    monkeypatch.setitem(sys.modules, "windows_toasts.register_hkey_aumid", registry)

    import ctypes
    windll = types.SimpleNamespace(shell32=types.SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=aumid_calls.append))
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(sn, "RESOURCE_DIR", tmp_path)
    monkeypatch.setattr(sn, "_ensure_windows_shortcut", lambda a, n: True)
    icon = tmp_path / "app_icon.ico"
    icon.write_bytes(b"icon")
    _FakeToaster.instances.clear()

    backend = sn._WindowsNotificationBackend()
    assert backend.request_permission() is True
    assert backend.notify("任务已完成", "任务简介：请求", "turn-1") is True
    assert aumid_calls == [sn.APP_USER_MODEL_ID]
    assert registrations == [(sn.APP_USER_MODEL_ID, sn.APP_NAME, icon)]
    toaster = _FakeToaster.instances[0]
    assert toaster.app_name == "猫工坊"
    assert toaster.aumid == "com.maogongfang.app"
    assert toaster.toasts[0].text_fields == ["任务已完成", "任务简介：请求"]
    assert toaster.toasts[0].tag == "turn-1"

    # 同一进程复用 toaster，不重复写注册表。
    assert backend.request_permission() is True
    assert len(registrations) == 1


def _install_fake_windows_modules(monkeypatch, tmp_path):
    """注入伪 windows_toasts / ctypes，返回 (registrations, aumid_calls)。"""
    registrations = []
    aumid_calls = []
    package = types.ModuleType("windows_toasts")
    package.InteractableWindowsToaster = _FakeToaster
    package.Toast = _FakeToast
    registry = types.ModuleType("windows_toasts.register_hkey_aumid")
    registry.register_hkey = lambda *args: registrations.append(args)
    monkeypatch.setitem(sys.modules, "windows_toasts", package)
    monkeypatch.setitem(sys.modules, "windows_toasts.register_hkey_aumid", registry)
    import ctypes
    windll = types.SimpleNamespace(shell32=types.SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=aumid_calls.append))
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(sn, "RESOURCE_DIR", tmp_path)
    monkeypatch.setattr(sn, "_ensure_windows_shortcut", lambda a, n: True)
    (tmp_path / "app_icon.ico").write_bytes(b"icon")
    _FakeToaster.instances.clear()
    _FakeToaster.setting = types.SimpleNamespace(name="Enabled")
    return registrations, aumid_calls


def test_windows_request_permission_reflects_notification_setting(monkeypatch, tmp_path):
    """Windows 按应用通知开关状态应映射到 request_permission：禁用→False，
    启用/未知→True，使前端能在应用已出现在设置列表后引导用户开启。"""
    _install_fake_windows_modules(monkeypatch, tmp_path)
    backend = sn._WindowsNotificationBackend()

    _FakeToaster.setting = types.SimpleNamespace(name="Enabled")
    assert backend.request_permission() is True

    _FakeToaster.setting = types.SimpleNamespace(name="DisabledForApplication")
    assert backend.request_permission() is False
    _FakeToaster.setting = types.SimpleNamespace(name="DisabledByManifest")
    assert backend.request_permission() is False

    # 系统尚未认识该 AUMID（None）→ 不打断用户，按可用处理。
    _FakeToaster.setting = None
    assert backend.request_permission() is True


def test_windows_registers_start_menu_shortcut_in_source_and_frozen(monkeypatch, tmp_path):
    """开始菜单快捷方式在源码版与打包版都创建：这是应用出现在「设置 → 通知」
    列表的硬性前提，只在打包版创建会导致源码版永远无法验证该功能（此前正是
    因此用户在通知设置里找不到应用）。快捷方式注册异常不得阻断 toaster 初始化。"""
    _install_fake_windows_modules(monkeypatch, tmp_path)
    shortcut_calls = []
    monkeypatch.setattr(sn, "_ensure_windows_shortcut",
                        lambda a, n: shortcut_calls.append((a, n)) or True)

    # 源码运行（无 sys.frozen）也必须创建快捷方式。
    monkeypatch.delattr(sys, "frozen", raising=False)
    sn._WindowsNotificationBackend().request_permission()
    assert shortcut_calls == [(sn.APP_USER_MODEL_ID, sn.APP_NAME)]

    # 打包版（frozen=True）同样创建。
    shortcut_calls.clear()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    sn._WindowsNotificationBackend().request_permission()
    assert shortcut_calls == [(sn.APP_USER_MODEL_ID, sn.APP_NAME)]

    # 快捷方式注册异常不得阻断 toaster 初始化。
    def boom(_a, _n):
        raise RuntimeError("ps failed")

    monkeypatch.setattr(sn, "_ensure_windows_shortcut", boom)
    backend = sn._WindowsNotificationBackend()
    assert backend._get_toaster() is not None


def test_windows_shortcut_created_even_when_toast_lib_missing(monkeypatch, tmp_path):
    """通知库缺失/导入失败时，request_permission 仍先创建开始菜单快捷方式，
    让用户能在「设置 → 通知」里看到猫工坊；toaster 初始化失败向上抛出，由
    SystemNotificationService 兜底为 unsupported，不影响快捷方式已就位。"""
    monkeypatch.setitem(sys.modules, "windows_toasts", None)
    monkeypatch.setitem(sys.modules, "windows_toasts.register_hkey_aumid", None)
    import ctypes
    windll = types.SimpleNamespace(shell32=types.SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=lambda *_: None))
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    monkeypatch.setattr(sn, "_log", lambda _m: None)
    shortcut_calls = []
    monkeypatch.setattr(sn, "_ensure_windows_shortcut",
                        lambda a, n: shortcut_calls.append((a, n)) or True)

    backend = sn._WindowsNotificationBackend()
    with pytest.raises(Exception):
        backend.request_permission()
    # 即便 toaster 初始化失败，快捷方式也已创建，应用可出现在通知列表。
    assert shortcut_calls == [(sn.APP_USER_MODEL_ID, sn.APP_NAME)]


def test_ensure_windows_shortcut_invokes_powershell_encoded_command(monkeypatch, tmp_path):
    """快捷方式通过 base64 编码的 PowerShell 脚本创建，参数走环境变量，
    必须带 CREATE_NO_WINDOW 且脚本内含 AppUserModel.ID 的 PKEY。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["env"] = kwargs.get("env")
        captured["creationflags"] = kwargs.get("creationflags")
        lnk = Path(kwargs["env"]["MG_SHORTCUT_PATH"])
        lnk.parent.mkdir(parents=True, exist_ok=True)
        lnk.write_bytes(b"lnk")
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(sn.subprocess, "run", fake_run)
    assert sn._ensure_windows_shortcut("com.x.test", "猫工坊") is True

    args = captured["args"]
    assert args[:1] == ["powershell.exe"]
    assert "-NoProfile" in args and "-NonInteractive" in args
    assert "-EncodedCommand" in args
    idx = args.index("-EncodedCommand")
    decoded = base64.b64decode(args[idx + 1]).decode("utf-16-le")
    assert "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3" in decoded
    assert "IPropertyStore" in decoded
    assert captured["env"]["MG_AUMID"] == "com.x.test"
    assert captured["env"]["MG_SHORTCUT_PATH"].endswith(
        str(Path("猫工坊") / "猫工坊.lnk"))
    assert captured["creationflags"] == 0x08000000  # CREATE_NO_WINDOW


def test_ensure_windows_shortcut_reports_failure_without_raising(monkeypatch, tmp_path):
    """PowerShell 失败或返回非 UTF-8 字节时只返回 False，不得抛异常。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(sn.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(
                            returncode=1, stdout=b"", stderr=b"\xd5\xfa\xb9\xcb"))
    assert sn._ensure_windows_shortcut("com.x.test", "猫工坊") is False


class _NSObject:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self


class _MacContent(_NSObject):
    def __init__(self):
        self.title = self.body = self.sound = None

    def setTitle_(self, value):
        self.title = value

    def setBody_(self, value):
        self.body = value

    def setSound_(self, value):
        self.sound = value


class _MacRequest:
    identifiers = []

    @classmethod
    def requestWithIdentifier_content_trigger_(cls, identifier, content, trigger):
        cls.identifiers.append(identifier)
        return {"identifier": identifier, "content": content, "trigger": trigger}


class _MacCenter:
    def __init__(self, status):
        self.status = status
        self.delegate = None
        self.authorization_calls = 0
        self.requests = []
        self.add_error = None
        self.authorization_started = threading.Event()
        self.authorization_release = threading.Event()

    def setDelegate_(self, delegate):
        self.delegate = delegate

    def getNotificationSettingsWithCompletionHandler_(self, callback):
        center = self

        class Settings:
            def authorizationStatus(self):
                return center.status

        callback(Settings())

    def requestAuthorizationWithOptions_completionHandler_(self, options, callback):
        self.authorization_calls += 1
        self.authorization_started.set()
        self.authorization_release.wait(1)
        self.status = 2
        callback(True, None)

    def addNotificationRequest_withCompletionHandler_(self, request, callback):
        self.requests.append(request)
        callback(self.add_error)


def _install_mac_modules(monkeypatch, center):
    foundation = types.ModuleType("Foundation")
    foundation.NSObject = _NSObject
    un = types.ModuleType("UserNotifications")
    un.UNUserNotificationCenter = types.SimpleNamespace(
        currentNotificationCenter=lambda: center)
    un.UNMutableNotificationContent = _MacContent
    un.UNNotificationRequest = _MacRequest
    un.UNNotificationSound = types.SimpleNamespace(defaultSound=lambda: "default-sound")
    un.UNAuthorizationStatusNotDetermined = 0
    un.UNAuthorizationStatusDenied = 1
    un.UNAuthorizationStatusAuthorized = 2
    un.UNAuthorizationStatusProvisional = 3
    un.UNAuthorizationOptionAlert = 1
    un.UNAuthorizationOptionSound = 2
    un.UNNotificationPresentationOptionBanner = 4
    un.UNNotificationPresentationOptionList = 8
    un.UNNotificationPresentationOptionSound = 16
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setitem(sys.modules, "UserNotifications", un)
    return un


@pytest.mark.skipif(sys.platform != "darwin", reason="仅 macOS 提供 UserNotifications")
def test_macos_selector_names_match_pyobjc():
    """守护 pyobjc 实际暴露的 ObjC 选择器名，避免再写成 currentUserNotificationCenter。"""
    import UserNotifications as un

    assert hasattr(un.UNUserNotificationCenter, "currentNotificationCenter")
    for name in ("getNotificationSettingsWithCompletionHandler_",
                 "requestAuthorizationWithOptions_completionHandler_",
                 "addNotificationRequest_withCompletionHandler_", "setDelegate_"):
        assert hasattr(un.UNUserNotificationCenter, name), name


def test_macos_authorized_notification_and_foreground_banner(monkeypatch):
    center = _MacCenter(status=2)
    un = _install_mac_modules(monkeypatch, center)
    _MacRequest.identifiers.clear()
    backend = sn._MacNotificationBackend()
    assert backend.request_permission() is True
    assert center.authorization_calls == 0

    presented = []
    backend._delegate.userNotificationCenter_willPresentNotification_withCompletionHandler_(
        center, None, presented.append)
    assert presented == [
        un.UNNotificationPresentationOptionBanner
        | un.UNNotificationPresentationOptionList
        | un.UNNotificationPresentationOptionSound]

    assert backend.notify("任务已完成", "任务简介：请求", "turn-mac") is True
    request = center.requests[0]
    assert request["identifier"] == "turn-mac"
    assert request["content"].title == "任务已完成"
    assert request["content"].body == "任务简介：请求"
    assert request["content"].sound == "default-sound"


def test_macos_first_authorization_requested_once_and_denied_not_reprompted(monkeypatch):
    center = _MacCenter(status=0)
    _install_mac_modules(monkeypatch, center)
    center.authorization_release.set()
    backend = sn._MacNotificationBackend()
    assert backend.request_permission() is True
    assert backend.request_permission() is True
    assert center.authorization_calls == 1

    denied = _MacCenter(status=1)
    _install_mac_modules(monkeypatch, denied)
    denied_backend = sn._MacNotificationBackend()
    assert denied_backend.request_permission() is False
    assert denied_backend.request_permission() is False
    assert denied.authorization_calls == 0
    assert denied_backend.notify("标题", "正文", "denied") is False
    assert denied.requests == []


def test_macos_concurrent_completion_waits_for_same_authorization(monkeypatch):
    center = _MacCenter(status=0)
    _install_mac_modules(monkeypatch, center)
    backend = sn._MacNotificationBackend()
    results = []

    def request():
        results.append(backend.request_permission())

    first = threading.Thread(target=request)
    second = threading.Thread(target=request)
    first.start()
    assert center.authorization_started.wait(1)
    second.start()
    center.authorization_release.set()
    first.join(1)
    second.join(1)
    assert results == [True, True]
    assert center.authorization_calls == 1


def test_macos_submission_error_returns_false(monkeypatch):
    center = _MacCenter(status=2)
    _install_mac_modules(monkeypatch, center)
    center.add_error = "simulated native error"
    backend = sn._MacNotificationBackend()
    assert backend.notify("标题", "正文", "key") is False
