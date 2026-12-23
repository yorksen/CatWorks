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
"""桌面系统通知：macOS 用户通知中心与 Windows 原生 Toast。"""

import base64
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from sources.core.paths import BASE, RESOURCE_DIR

APP_NAME = "猫工坊"
APP_USER_MODEL_ID = "com.maogongfang.app"

# Windows「通知」设置里把发送者判定为「已关闭」的状态集合；命中时需要引导
# 用户去系统设置开启。其余状态（含 None「系统尚未认识该 AUMID」、Enabled）
# 一律按可用处理，避免把专注助手/免打扰等系统静默抑制误判为发送失败。
_WINDOWS_DISABLED_SETTINGS = {
    "DisabledForApplication", "DisabledForUser",
    "DisabledByGroupPolicy", "DisabledByManifest",
}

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


# 通过内置 PowerShell + C# COM 互操作创建带 System.AppUserModel.ID 属性的开始菜单
# 快捷方式。不用 pywin32/ctypes 裸 COM（x64/ARM64 调用约定易栈损坏），也不新增
# Python 依赖；参数经环境变量传入，脚本本体 base64 编码以 -EncodedCommand 执行，
# 彻底规避中文路径与执行策略问题。C# 部分已在 ARM64 Windows 上实测可用。
_PS_SHORTCUT_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class ShortcutMaker {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class ShellLink {}
    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszFile, int cch, IntPtr pfd, uint fFlags);
        int GetIDList();
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszName, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszDir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszArgs, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        short GetHotkey();
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszIconPath, int cch, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }
    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    interface IPropertyStore {
        uint GetCount();
        void GetAt(uint iProp, out PROPERTYKEY pkey);
        void GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
        void SetValue(ref PROPERTYKEY key, ref PROPVARIANT propvar);
        uint Commit();
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct PROPERTYKEY { public Guid fmtid; public uint pid; }
    [StructLayout(LayoutKind.Explicit)]
    struct PROPVARIANT {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr pwszVal;
    }
    public static void Create(string shortcutPath, string targetExe, string workingDir, string iconPath, string aumid) {
        IShellLinkW link = (IShellLinkW)new ShellLink();
        link.SetPath(targetExe);
        link.SetArguments("");
        link.SetWorkingDirectory(workingDir);
        if (!string.IsNullOrEmpty(iconPath)) link.SetIconLocation(iconPath, 0);
        IPropertyStore store = (IPropertyStore)link;
        PROPERTYKEY key = new PROPERTYKEY { fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 };
        PROPVARIANT pv = new PROPVARIANT { vt = 31, pwszVal = Marshal.StringToCoTaskMemUni(aumid) };
        store.SetValue(ref key, ref pv);
        store.Commit();
        Marshal.FreeCoTaskMem(pv.pwszVal);
        ((IPersistFile)link).Save(shortcutPath, true);
    }
}
[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010B-0000-0000-C000-000000000046")]
interface IPersistFile {
    void GetClassID(out Guid pClassID);
    void IsDirty();
    void Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);
    void Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, bool fRemember);
    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);
    void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string ppszFileName);
}
"@
$lnk = $env:MG_SHORTCUT_PATH
$dir = Split-Path -Parent $lnk
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
[ShortcutMaker]::Create($lnk, $env:MG_TARGET_EXE, $env:MG_WORKING_DIR, $env:MG_ICON_PATH, $env:MG_AUMID)
'''


def _ensure_windows_shortcut(aumid: str, app_name: str) -> bool:
    """在当前用户「开始」菜单创建/刷新带 System.AppUserModel.ID 属性的快捷方式。

    微软要求（learn.microsoft.com/windows/win32/shell/enable-desktop-toast-with-
    appusermodelid）：桌面应用必须在「开始」屏幕或「所有应用」中有一个带
    AUMID 属性的有效快捷方式，才能出现在「设置 → 通知」列表并被管理通知权限；
    否则连 Toast 都无法正常引发。猫工坊是免安装目录分发，没有安装器创建它，
    故在首次用到通知时由应用幂等写入。返回是否成功（失败只记日志，不阻塞通知）。
    """
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return False
    shortcut_path = (Path(appdata) / "Microsoft" / "Windows" / "Start Menu"
                     / "Programs" / app_name / f"{app_name}.lnk")
    target = Path(sys.executable).resolve()
    icon = Path(RESOURCE_DIR) / "app_icon.ico"
    icon_path = str(icon) if icon.is_file() else ""

    encoded = base64.b64encode(
        _PS_SHORTCUT_SCRIPT.encode("utf-16-le")).decode("ascii")
    env = dict(os.environ)
    env.update({
        "MG_SHORTCUT_PATH": str(shortcut_path),
        "MG_TARGET_EXE": str(target),
        "MG_WORKING_DIR": str(target.parent),
        "MG_ICON_PATH": icon_path,
        "MG_AUMID": aumid,
    })
    # CREATE_NO_WINDOW：避免 GUI 应用拉起 PowerShell 时闪一下控制台窗口。
    create_no_window = 0x08000000
    try:
        # 不取 text=True：中文 Windows 下 PowerShell 输出可能是 GBK，text 模式
        # 会在后台读线程抛 UnicodeDecodeError；统一按字节捕获，仅失败记录时容错解码。
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-EncodedCommand", encoded],
            env=env, capture_output=True, timeout=30,
            creationflags=create_no_window)
    except Exception as e:
        _log(f"创建开始菜单快捷方式失败：{type(e).__name__}: {e}")
        return False
    if proc.returncode != 0 or not shortcut_path.is_file():
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:200]
        _log(f"创建开始菜单快捷方式未成功 rc={proc.returncode} err={err}")
        return False
    _log(f"已确保开始菜单快捷方式：{shortcut_path}")
    return True


class _WindowsNotificationBackend:
    def __init__(self):
        self._toaster = None
        self._registered = False
        # RLock：_get_toaster 持锁期间会调用 _ensure_app_registration，
        # 允许同一线程重入避免死锁。
        self._init_lock = threading.RLock()

    def _ensure_app_registration(self):
        """把猫工坊注册到 Windows 通知系统，使其出现在「设置 → 通知」列表。

        与能否真正发送 Toast 解耦：仅用 ctypes 与内置 PowerShell，不依赖
        windows_toasts 是否可导入；源码版与打包版都执行。这样即便通知库
        缺失或导入失败，用户也能先在系统设置里看到「猫工坊」并开启权限，
        避免「通知设置里找不到应用、无法开启」的死结。幂等，每进程只写一次。
        """
        if self._registered:
            return
        with self._init_lock:
            if self._registered:
                return
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    APP_USER_MODEL_ID)
            except Exception as e:
                _log(f"设置进程 AUMID 失败：{type(e).__name__}: {e}")
            try:
                _ensure_windows_shortcut(APP_USER_MODEL_ID, APP_NAME)
            except Exception as e:
                _log(f"注册开始菜单快捷方式异常：{type(e).__name__}: {e}")
            self._registered = True

    def _get_toaster(self):
        if self._toaster is not None:
            return self._toaster
        with self._init_lock:
            if self._toaster is not None:
                return self._toaster
            # 先确保应用已注册到系统（开始菜单快捷方式 + 进程 AUMID），即便
            # 后续通知库导入失败，用户也能在「设置 → 通知」里看到猫工坊。
            self._ensure_app_registration()
            from windows_toasts import InteractableWindowsToaster
            from windows_toasts.register_hkey_aumid import register_hkey
            icon = Path(RESOURCE_DIR) / "app_icon.ico"
            # 每次启动幂等写入当前用户 AUMID，干净机器与移动后的免安装包均可用。
            try:
                register_hkey(APP_USER_MODEL_ID, APP_NAME,
                              icon if icon.is_file() else None)
            except Exception as e:
                _log(f"注册 AUMID 注册表项失败：{type(e).__name__}: {e}")
            self._toaster = InteractableWindowsToaster(
                APP_NAME, notifierAUMID=APP_USER_MODEL_ID)
            return self._toaster

    def request_permission(self):
        # 先确保应用已注册到系统（出现在通知列表），再读通知状态；即便通知
        # 库不可用导致 toaster 初始化失败，快捷方式也已就位，用户可去系统
        # 设置开启权限。
        self._ensure_app_registration()
        toaster = self._get_toaster()
        # Windows 没有运行时授权框；读取系统记录的按应用通知状态：
        # 已禁用 → 返回 False，前端据此打开系统设置（快捷方式已确保应用在列表中）；
        # 未知（None，系统尚未认识该 AUMID）或启用 → 按可用处理，不打断用户，
        # 也避免把专注助手/免打扰等系统静默抑制误判为发送失败。
        setting = None
        try:
            setting = toaster.notification_setting
        except Exception as e:
            _log(f"读取通知状态失败：{type(e).__name__}: {e}")
            return True
        if setting is None:
            return True
        name = getattr(setting, "name", None) or str(setting)
        if name in _WINDOWS_DISABLED_SETTINGS:
            _log(f"系统通知已关闭：{name}")
            return False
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
