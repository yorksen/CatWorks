"""桌面系统通知：macOS 用户通知中心与 Windows 原生 Toast。"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from sources.core.paths import BASE, RESOURCE_DIR

APP_NAME = "猫工坊"
APP_USER_MODEL_ID = "com.maogongfang.app"

# 系统设置「通知」面板的深链：新版 System Settings 与旧版系统偏好设置各一。
_MAC_NOTIFICATION_SETTINGS_URLS = (
    "x-apple.systempreferences:com.apple.Notifications-Settings.extension",
    "x-apple.systempreferences:com.apple.preference.notifications",
)


def _log(message):
    """诊断记录：打包版没有控制台，失败原因同时写入 Workspace 日志。"""
    print(f"[完成通知] {message}", flush=True)
    if not getattr(sys, "frozen", False):
        return
    try:
        log_dir = BASE / "Workspace" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "completion_notify.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


class _MacNotificationBackend:
    def __init__(self):
        from Foundation import NSObject
        import UserNotifications as un

        self._un = un
        # ObjC 选择器是 +[UNUserNotificationCenter currentNotificationCenter]
        self._center = un.UNUserNotificationCenter.currentNotificationCenter()
        self._auth_lock = threading.Lock()

        class _ForegroundDelegate(NSObject):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(
                    self, center, notification, completion_handler):
                completion_handler(
                    un.UNNotificationPresentationOptionBanner
                    | un.UNNotificationPresentationOptionList
                    | un.UNNotificationPresentationOptionSound)

        # 保持 delegate 强引用；只作用于通知中心，不触碰窗口/AppDelegate。
        self._delegate = _ForegroundDelegate.alloc().init()
        self._center.setDelegate_(self._delegate)

    def _authorization_status(self):
        finished = threading.Event()
        result = {"status": None}

        def _callback(settings):
            result["status"] = int(settings.authorizationStatus())
            finished.set()

        self._center.getNotificationSettingsWithCompletionHandler_(_callback)
        # 原生回调可能不返回（bundle 未注册等情况）：超时按未知处理，避免阻塞桥接线程
        if not finished.wait(5):
            _log("读取通知授权状态超时")
            return None
        return result["status"]

    def _request_authorization(self):
        finished = threading.Event()
        result = {"granted": False}

        def _callback(granted, error):
            result["granted"] = bool(granted) and error is None
            finished.set()

        options = self._un.UNAuthorizationOptionAlert | self._un.UNAuthorizationOptionSound
        self._center.requestAuthorizationWithOptions_completionHandler_(options, _callback)
        if not finished.wait(120):
            _log("系统授权请求超时未返回")
            return False
        return result["granted"]

    def request_permission(self):
        # 串行化权限检查/申请；并发完成通知与重复开启共享同一次系统申请结果。
        with self._auth_lock:
            status = self._authorization_status()
            if status in (
                    self._un.UNAuthorizationStatusAuthorized,
                    self._un.UNAuthorizationStatusProvisional):
                return True
            if status == self._un.UNAuthorizationStatusDenied:
                return False
            if status == self._un.UNAuthorizationStatusNotDetermined:
                return self._request_authorization()
            return False

    def open_settings(self):
        """打开系统设置的「通知」面板，供用户在拒绝后补授权。"""
        try:
            from AppKit import NSWorkspace
            from Foundation import NSURL
            workspace = NSWorkspace.sharedWorkspace()
        except Exception as e:
            _log(f"加载 AppKit 失败，改用命令行唤起：{type(e).__name__}: {e}")
            workspace = None
        if workspace is not None:
            for url in _MAC_NOTIFICATION_SETTINGS_URLS:
                try:
                    nsurl = NSURL.URLWithString_(url)
                    if nsurl is not None and workspace.openURL_(nsurl):
                        _log(f"已打开系统通知设置：{url}")
                        return True
                except Exception as e:
                    _log(f"原生唤起异常 {url}：{type(e).__name__}: {e}")
        return self._open_settings_via_cli()

    def _open_settings_via_cli(self):
        for url in _MAC_NOTIFICATION_SETTINGS_URLS:
            try:
                done = subprocess.run(
                    ["/usr/bin/open", url], check=False,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as e:
                _log(f"命令行唤起异常：{type(e).__name__}: {e}")
                continue
            if done.returncode == 0:
                _log(f"已通过命令行打开系统通知设置：{url}")
                return True
        _log("打开系统通知设置失败：原生与命令行均未成功")
        return False

    def notify(self, title, body, key):
        if not self.request_permission():
            return False
        content = self._un.UNMutableNotificationContent.alloc().init()
        content.setTitle_(title)
        content.setBody_(body)
        content.setSound_(self._un.UNNotificationSound.defaultSound())
        request = self._un.UNNotificationRequest.requestWithIdentifier_content_trigger_(
            key, content, None)
        finished = threading.Event()
        result = {"error": None}

        def _callback(error):
            result["error"] = error
            finished.set()

        self._center.addNotificationRequest_withCompletionHandler_(request, _callback)
        if not finished.wait(5):
            _log(f"macOS 提交通知超时：{key}")
            return False
        if result["error"] is not None:
            _log(f"macOS 提交失败：{result['error']}")
            return False
        return True


class _WindowsNotificationBackend:
    def __init__(self):
        self._toaster = None
        self._init_lock = threading.Lock()

    def _get_toaster(self):
        if self._toaster is not None:
            return self._toaster
        with self._init_lock:
            if self._toaster is not None:
                return self._toaster
            import ctypes
            from windows_toasts import InteractableWindowsToaster
            from windows_toasts.register_hkey_aumid import register_hkey

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                APP_USER_MODEL_ID)
            icon = Path(RESOURCE_DIR) / "app_icon.ico"
            # 每次启动幂等写入当前用户 AUMID，干净机器与移动后的免安装包均可用。
            register_hkey(APP_USER_MODEL_ID, APP_NAME,
                          icon if icon.is_file() else None)
            self._toaster = InteractableWindowsToaster(
                APP_NAME, notifierAUMID=APP_USER_MODEL_ID)
            return self._toaster

    def request_permission(self):
        self._get_toaster()
        # Windows 无对应运行时授权框；全局通知/专注模式交由系统管理。
        return True

    def open_settings(self):
        """打开 Windows「通知」设置页：无按应用授权，但可检查开关与专注助手。"""
        starter = getattr(os, "startfile", None)
        if starter is None:
            return False
        try:
            starter("ms-settings:notifications")
            return True
        except Exception as e:
            _log(f"打开通知设置失败：{type(e).__name__}: {e}")
            return False

    def notify(self, title, body, key):
        from windows_toasts import Toast

        toast = Toast(text_fields=[title, body], tag=key)
        self._get_toaster().show_toast(toast)
        return True


class SystemNotificationService:
    """桌面对象持有的最小通知接口；原生依赖按平台惰性加载。"""

    def __init__(self, platform=None):
        self._platform = platform or sys.platform
        self._backend = None
        self._backend_lock = threading.Lock()
        self._sent_lock = threading.Lock()
        self._sent_keys = set()

    def _get_backend(self):
        if self._backend is not None:
            return self._backend
        with self._backend_lock:
            if self._backend is not None:
                return self._backend
            if self._platform == "darwin":
                self._backend = _MacNotificationBackend()
            elif self._platform.startswith("win"):
                self._backend = _WindowsNotificationBackend()
            else:
                return None
            return self._backend

    def request_permission(self):
        try:
            backend = self._get_backend()
            if backend is None:
                return {"ok": False, "reason": "unsupported"}
            allowed = backend.request_permission()
            _log(f"通知授权检查：allowed={allowed} platform={self._platform}")
            return ({"ok": True} if allowed else
                    {"ok": False, "reason": "denied"})
        except Exception as e:
            _log(f"初始化失败：{type(e).__name__}: {e}")
            return {"ok": False, "reason": "unsupported"}

    def notify(self, title, body, key):
        key = str(key or "")
        if not key:
            return False
        with self._sent_lock:
            if key in self._sent_keys:
                return False
            self._sent_keys.add(key)
        try:
            backend = self._get_backend()
            if backend is None:
                return False
            return backend.notify(str(title), str(body), key)
        except Exception as e:
            _log(f"原生发送异常：{type(e).__name__}: {e}")
            return False

    def open_settings(self):
        """打开系统的通知权限设置页；平台不支持或唤起失败时返回 False。"""
        try:
            backend = self._get_backend()
            opener = getattr(backend, "open_settings", None)
            return bool(opener and opener())
        except Exception as e:
            _log(f"打开系统设置失败：{type(e).__name__}: {e}")
            return False
