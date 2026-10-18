#!/usr/bin/env python
"""launcher.py — 阅师傅桌面启动器

在子线程中启动 gui_main 的 ThreadingHTTPServer，主线程用 pywebview
打开系统原生浏览器控件（macOS: WKWebView）显示 Web 页面。
关闭窗口即停止服务并退出进程。
"""

import json
import os
import socket
import sys
import threading
import time
import urllib.request

# ---------- 定位项目根目录（打包后与源码运行均兼容） ----------
if getattr(sys, "frozen", False):
    # PyInstaller 打包后：资源在 _MEIPASS 或 .app/Contents/MacOS
    BASE_DIR = os.path.dirname(sys.executable)
    # .app 内部时，Workspace 在 Contents/Resources 下
    app_contents = os.path.dirname(BASE_DIR)
    if os.path.basename(app_contents) == "Contents":
        BASE_DIR = os.path.join(app_contents, "Resources")
else:
    # 源码模式：launcher.py 位于 sources/entry/ 下，上溯两级到项目根
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))

os.chdir(BASE_DIR)
sys.path.insert(0, BASE_DIR)

# ---------- 查找可用端口 ----------
def find_free_port(start: int = 8765, count: int = 20) -> int:
    for port in range(start, start + count):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"未找到可用端口（尝试 {start}~{start + count}）")


# ---------- 启动 Web 服务（子线程） ----------
_port = 8765


class JsApi:
    """暴露给前端 JS 的原生能力：文件保存对话框（替代 WKWebView 不支持的 showSaveFilePicker）
    与退出确认（存在未保存资产文件时拦截关闭，由前端确认后再真正退出）。"""

    def save_download(self, sid, paths_json, fmt, output_dir, suggested_name, md_texts_json=""):
        """弹出系统保存对话框，将资产下载到用户选择的路径。"""
        import webview
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}

        # 弹出原生保存对话框
        result = win.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=suggested_name or "download",
        )
        if not result:
            return {"ok": False, "cancelled": True}
        save_path = result if isinstance(result, str) else result[0]

        # 从本地服务拉取下载内容并写入文件
        try:
            md_texts = {}
            if md_texts_json:
                try:
                    md_texts = json.loads(md_texts_json)
                except Exception:
                    md_texts = {}
            data = json.dumps({
                "paths": json.loads(paths_json) if isinstance(paths_json, str) else paths_json,
                "format": fmt,
                "output_dir": output_dir or "",
                "md_texts": md_texts,
            }).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{_port}/api/assets/{sid}/download",
                data=data,
                headers={"Content-Type": "application/json"},
            )
            resp = urllib.request.urlopen(req, timeout=120)
            with open(save_path, "wb") as f:
                f.write(resp.read())
            return {"ok": True, "path": save_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def has_unsaved_assets(self):
        """是否存在未保存的资产文件（前端退出确认流程用于判断/展示）。"""
        try:
            from sources.core import editor_state
            return {"unsaved": editor_state.has_any_dirty()}
        except Exception as e:
            return {"unsaved": False, "error": str(e)}

    def confirm_exit(self):
        """用户在前端确认「继续退出」后调用：强制关闭窗口（跳过未保存拦截）。

        不能在本调用线程内直接 destroy()：本方法由 pywebview JS bridge 的
        **非守护**工作线程执行，方法返回后该线程还要再 evaluate_js 把 Promise
        结果回传页面并等待主线程完成；立即销毁窗口会令回传 JS 永不完成、
        工作线程挂死，解释器退出时等待该线程 → 进程卡死（详见
        ``_do_force_quit`` 注释）。故改为后台线程延迟销毁并兜底硬退出。
        """
        import webview
        _force_close[0] = True
        win = webview.windows[0] if webview.windows else None
        if win:
            threading.Thread(
                target=_do_force_quit, args=(win,), daemon=True).start()
        else:
            os._exit(0)
        return {"ok": True}

    def cancel_exit(self):
        """用户在前端退出确认框选择「取消」：复位确认中状态，下次关闭可再次拦截弹框。"""
        _close_confirming[0] = False
        return {"ok": True}


# 退出拦截开关：True 表示用户已确认继续退出，closing 拦截不再生效
_force_close = [False]
# 退出确认中标志：True 表示已拦截关闭、前端确认框正在展示，
# 期间重复点击关闭按钮直接吞掉，避免重复弹框/重入
_close_confirming = [False]

# Windows 窗口最大化状态缓存：pywebview WinForms backend 在 closing 事件
# 触发前会把 Form.WindowState 自动复位成 Normal，读 .gui.WindowState 永远
# 拿到 0。改用 pywebview 原生 events.maximized / events.restored 在用户操作
# 瞬间记录状态，closing 时直接读此缓存值（仅 Windows 用）。
_win_maximized = [False]

# 确认退出后，留给 JS bridge 回传 Promise 结果（evaluate_js）的宽限秒数：
# 必须在 WebView 被销毁前让回传 JS 在主线程执行完毕
_QUIT_DESTROY_GRACE = 0.2
# 销毁窗口后，若进程仍未退出（cocoa 桥接非守护线程残留等待信号量），
# os._exit 硬退出兜底的超时秒数
_QUIT_HARD_EXIT_TIMEOUT = 2.0


def _do_force_quit(window):
    """后台线程：宽限后销毁窗口，超时后硬退出进程兜底。

    pywebview cocoa 的 JS API 调用链：主线程 WKScriptMessage 回调 →
    ``js_bridge_call`` 派发一个**非守护** Thread 执行 Python 方法 → 方法
    返回后该线程还要再调一次 ``evaluate_js`` 把 Promise 结果回传页面，并在
    信号量上阻塞等待主线程执行完成。若在 API 方法内立即 ``destroy()``：

    1. destroy 把 ``window.close`` 排入主线程队列（先于回传 JS）；
    2. 主线程执行 close → 拆除 WebView / ``app.stop_`` 停掉 runloop；
    3. 后入队的回传 JS 得不到执行、completionHandler 永不回调；
    4. 非守护工作线程挂死在信号量 acquire，解释器退出时等待非守护线程 →
       **进程卡死**（窗口可能已消失但进程残留）。

    故：先宽限让回传 JS 在 WebView 存活时执行完，再 destroy（走 closing
    放行路径，正常保存窗口状态）；之后进程若仍存活，``os._exit(0)`` 兜底。
    """
    time.sleep(_QUIT_DESTROY_GRACE)
    try:
        window.destroy()
    except Exception:
        pass
    time.sleep(_QUIT_HARD_EXIT_TIMEOUT)
    # 正常路径下 webview.start() 已返回并执行 sys.exit(0)，不会走到这里；
    # 走到此处说明有残留线程阻止解释器退出，直接结束进程。
    os._exit(0)


def _fire_close_confirm(window):
    """在后台线程中唤起前端退出确认框。

    closing 回调（Cocoa ``windowShouldClose:``）运行在主线程，而 pywebview 的
    ``evaluate_js`` 内部会把 JS 执行派回主线程，并在调用线程用信号量同步等待
    完成；若在主线程直接调用，排队的 JS 永远得不到执行 → 信号量永不释放 →
    主线程自锁（确认框无法弹出、App 卡死）。故必须在子线程中调用。
    """
    try:
        window.evaluate_js(
            "window.__onAppCloseRequest && window.__onAppCloseRequest()")
    except Exception:
        # 唤起失败（如页面尚未就绪）：复位标志，允许下次关闭重新尝试
        _close_confirming[0] = False


def _make_on_closing(window):
    """构造窗口 closing 回调：存在未保存资产时拦截关闭并交前端确认。"""

    def _on_closing():
        if not _force_close[0]:
            try:
                from sources.core import editor_state
                unsaved = editor_state.has_any_dirty()
            except Exception:
                unsaved = False
            if unsaved:
                # 取消本次关闭，由后台线程唤起前端确认对话框；
                # 用户确认后经 confirm_exit 置 _force_close 并销毁窗口
                if not _close_confirming[0]:
                    _close_confirming[0] = True
                    threading.Thread(
                        target=_fire_close_confirm, args=(window,),
                        daemon=True).start()
                return False
        _close_confirming[0] = False
        save_window_state(window)
        return True

    return _on_closing


def _patch_should_terminate(window, cocoa_mod=None):
    """拦截 macOS Cmd+Q：pywebview 的 AppDelegate.applicationShouldTerminate_
    无条件返回 YES（不经过 closing 事件），未保存确认框会被绕过直接退出丢数据。
    此处 monkey-patch 该方法：存在未保存资产文件时复用前端确认弹框并返回 NO
    取消本次退出；用户在弹框中确认后由 confirm_exit → _do_force_quit 完成退出。
    """
    if sys.platform != "darwin":
        return
    if cocoa_mod is None:
        try:
            from webview.platforms import cocoa as cocoa_mod
        except Exception:
            return

    def applicationShouldTerminate_(self, app):
        if not _force_close[0]:
            try:
                from sources.core import editor_state
                unsaved = editor_state.has_any_dirty()
            except Exception:
                unsaved = False
            if unsaved:
                # 取消本次退出，由后台线程唤起前端确认对话框（主线程同步
                # evaluate_js 会自锁，与 _make_on_closing 同理）；用户确认后
                # 经 confirm_exit 置 _force_close 并销毁窗口真正退出。
                # 弹框确认中重复 Cmd+Q 一并忽略。
                if not _close_confirming[0]:
                    _close_confirming[0] = True
                    threading.Thread(
                        target=_fire_close_confirm, args=(window,),
                        daemon=True).start()
                return False
        _close_confirming[0] = False
        save_window_state(window)
        # 保持 pywebview 原行为：放行前标记所有实例 closing
        for i in cocoa_mod.BrowserView.instances.values():
            i.closing.set()
        return True

    cocoa_mod.BrowserView.AppDelegate.applicationShouldTerminate_ = applicationShouldTerminate_



def start_server(port: int):
    """在子线程中启动 gui_main 的 HTTP 服务，不阻塞主线程。

    走 webui.network._server_serve_loop 热切换循环，支持运行时在 127.0.0.1
    与 0.0.0.0 之间切换监听地址（设置页「暴露到网络」开关即时生效）。
    """
    # 导入 gui_main 的组件（会触发 app_config / app_core 初始化）
    from sources.entry import gui_main  # noqa: F401  — 需要其副作用：定义 Handler 等
    from http.server import ThreadingHTTPServer
    from sources.webui.network import _server_serve_loop

    # 初始监听地址由配置决定
    from sources.core import app_config
    expose = bool(app_config.get("expose_network"))
    host = "0.0.0.0" if expose else "127.0.0.1"

    server = ThreadingHTTPServer((host, port), gui_main.Handler)
    server_thread = threading.Thread(
        target=_server_serve_loop, args=(server, port, gui_main.Handler), daemon=True
    )
    server_thread.start()
    return server_thread


def stop_server():
    """停止 HTTP 服务。从 webui.network 的运行时状态取当前服务实例
    （热切换后 launcher 自身不再持有引用）。"""
    from sources.webui.network import _server_state, _server_lock as _net_lock
    with _net_lock:
        srv = _server_state.get("server")
    if srv is None:
        return
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass


def wait_for_ready(port: int, timeout: float = 15.0):
    import urllib.request
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
            return True
        except Exception:
            time.sleep(0.5)
    return False


# ---------- 本地化：根据系统首选语言，生成 pywebview 原生界面文字 ----------
# 简体中文文案（键定义见 webview/localization.py）。pywebview 在 macOS 上会用
# 该字典设置 NSSavePanel 标题及应用菜单；NSSavePanel 的系统按钮/标签语言则
# 由 bundle 内的 zh_CN.lproj 自动决定。
_ZH_STRINGS = {
    "global.quitConfirmation": "确定要退出吗？",
    "global.ok": "好",
    "global.quit": "退出",
    "global.cancel": "取消",
    "global.saveFile": "保存文件",
    "cocoa.menu.about": "关于",
    "cocoa.menu.services": "服务",
    "cocoa.menu.view": "显示",
    "cocoa.menu.hide": "隐藏",
    "cocoa.menu.hideOthers": "隐藏其他",
    "cocoa.menu.showAll": "全部显示",
    "cocoa.menu.quit": "退出",
    "cocoa.menu.fullscreen": "进入全屏",
    # Windows 系统对话框（WinForms SaveFileDialog/OpenFileDialog）用到的文案
    "windows.fileFilter.allFiles": "所有文件",
    "windows.fileFilter.otherFiles": "其他文件类型",
}


def _preferred_language_macos() -> str:
    """macOS：读取系统首选语言（如 'zh-Hans-CN'）。"""
    try:
        from Foundation import NSLocale
        preferred = NSLocale.preferredLanguages()
        return preferred[0] if preferred else "en"
    except Exception:
        return "en"


def _preferred_language_windows() -> str:
    """Windows：读取当前用户界面语言（Win32 GetUserDefaultUILanguage）。

    仅用标准库 ctypes 调用系统 API（与 mac 的 NSLocale 对应），不新增依赖。
    LANGID 的低 10 位是主语言 ID，中文（简体/繁体/香港）主语言 ID 均为 0x04。
    """
    try:
        import ctypes
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return "zh" if (langid & 0x3FF) == 0x04 else "en"
    except Exception:
        return "en"


def _preferred_language() -> str:
    """按操作系统分别检测系统首选语言；其他平台回退英文。"""
    if sys.platform == "darwin":
        return _preferred_language_macos()
    if sys.platform.startswith("win"):
        return _preferred_language_windows()
    return "en"


def _native_localized_strings():
    """检测系统首选语言：中文返回中文字典，其他语言返回空字典（用 pywebview 默认英文）。"""
    return dict(_ZH_STRINGS) if _preferred_language().startswith("zh") else {}


# ---------- 窗口位置与大小记忆 ----------
# 把上次的窗口位置/大小存在 Workspace/window_state.json，下次启动恢复。
# 轻量级：无额外依赖，仅读写一个 JSON 文件。
def _window_state_path():
    from sources.core.paths import BASE
    return BASE / "Workspace" / "window_state.json"


def _is_on_screen_macos(x, y, w, h):
    """macOS：用 NSScreen 判断窗口中心点是否落在任一屏幕内。"""
    try:
        import AppKit
        cx, cy = x + w / 2, y + h / 2
        for screen in AppKit.NSScreen.screens():
            f = screen.visibleFrame()
            # NSScreen 坐标系原点在左下角，y 向上为正；
            # pywebview 的 y 是窗口左上角 y，向下为正，需换算。
            screen_bottom = f.origin.y
            screen_top = f.origin.y + f.size.height
            screen_left = f.origin.x
            screen_right = f.origin.x + f.size.width
            # 把窗口中心 y（左上角+y偏移）换算成屏幕坐标系
            # 简单处理：只要中心 x 在屏幕横向范围内，且窗口在屏幕纵向范围内即可
            if screen_left <= cx <= screen_right:
                win_bottom_in_screen = screen_top - (y + h)
                win_top_in_screen = screen_top - y
                if win_bottom_in_screen <= screen_top and win_top_in_screen >= screen_bottom:
                    return True
        return False
    except Exception:
        return True  # 无法检测时默认通过，避免误判


def _is_on_screen_windows(x, y, w, h):
    """Windows：用 Win32 枚举显示器判断窗口中心是否落在任一显示器工作区内。

    防止换显示器/拔掉外接屏后窗口落在屏幕外（表现为窗口"打不开"）。
    仅用标准库 ctypes 调用系统 API（与 mac 的 NSScreen 对应），不新增依赖。
    """
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

        user32 = ctypes.windll.user32

        # 与 pywebview(winforms) 一致：窗口坐标上报的是缩放前的逻辑值，
        # 需乘以系统缩放比例换算到显示器物理坐标后再比较。
        try:
            scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100.0
        except Exception:
            scale = 1.0
        if not scale or scale <= 0:
            scale = 1.0
        cx = (x + w / 2) * scale
        cy = (y + h / 2) * scale

        hit = []
        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.POINTER(RECT), ctypes.c_void_p)

        def _cb(hmon, hdc, lprc, lparam):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                if r.left <= cx <= r.right and r.top <= cy <= r.bottom:
                    hit.append(True)
            return 1

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), None)
        return bool(hit)
    except Exception:
        return True  # 无法检测时默认通过，避免误判


def _is_on_screen(x, y, w, h):
    """按操作系统分别判断窗口中心点是否落在屏幕内（防止换显示器后窗口在屏幕外）。"""
    if sys.platform == "darwin":
        return _is_on_screen_macos(x, y, w, h)
    if sys.platform.startswith("win"):
        return _is_on_screen_windows(x, y, w, h)
    return True


def load_window_state():
    """读取上次窗口状态；不存在或异常时返回 None（用默认值）。

    Windows 额外返回 maximized 字段：上次关闭时窗口若处于最大化，
    下次打开直接 maximize() 恢复，忽略坐标校验（最大化窗口必然在屏幕内）。
    """
    p = _window_state_path()
    try:
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        x = int(d.get("x"))
        y = int(d.get("y"))
        w = int(d.get("width"))
        h = int(d.get("height"))
        # 基本合理性校验
        if w < 400 or h < 300:
            return None
        maximized = bool(d.get("maximized", False)) if sys.platform.startswith("win") else False
        # 最大化窗口必然在屏幕内，跳过屏幕外检测
        if not maximized and not _is_on_screen(x, y, w, h):
            return None
        state = {"x": x, "y": y, "width": w, "height": h}
        if sys.platform.startswith("win"):
            state["maximized"] = maximized
        return state
    except Exception:
        return None


def save_window_state(window):
    """保存当前窗口位置、大小及最大化状态（Windows 专属最大化）。

    Windows 下用 _win_maximized 缓存判断最大化（由 events.maximized /
    events.restored 实时维护），避免 closing 回调里读 WinForms Form 时
    WindowState 已被自动复位成 Normal 的时机问题。

    关闭时若窗口处于最大化，x/y/width/height 保留「上次非最大化时的值」，
    只新增 maximized=true 字段——因为最大化状态下读取的坐标是屏幕工作区
    坐标，下次打开用这个坐标恢复会出现怪位置。下次非最大化关闭时再刷新
    这四个字段。macOS 路径不存 maximized（系统 NSWindow 自己维护）。
    """
    try:
        # Windows 专属：读缓存的最大化状态，而不是读 WinForms Form
        is_max = _win_maximized[0] if sys.platform.startswith("win") else False

        prev = load_window_state() or {}
        if is_max and prev.get("maximized"):
            # 还在最大化：保留上次非最大化时的 x/y/w/h
            x = int(prev.get("x", window.x))
            y = int(prev.get("y", window.y))
            w = int(prev.get("width", window.width))
            h = int(prev.get("height", window.height))
        else:
            x = int(window.x)
            y = int(window.y)
            w = int(window.width)
            h = int(window.height)

        d = {"x": x, "y": y, "width": w, "height": h}
        if sys.platform.startswith("win"):
            d["maximized"] = is_max
        _window_state_path().write_text(
            json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass  # 保存失败不影响退出


# ---------- 主入口 ----------
def main():
    global _port
    _port = find_free_port()

    # 启动 Web 服务
    start_server(_port)
    if not wait_for_ready(_port):
        print("服务启动超时", file=sys.stderr)
        stop_server()
        sys.exit(1)

    # Windows (WebView2)：启用 Chromium 原生覆盖式滚动条，滚动停止后自动隐藏，
    # 与 macOS 原生行为一致。
    # pywebview 在 edgechromium.py 的 EdgeChrome.__init__ 中硬编码了
    # props.AdditionalBrowserArguments，会覆盖 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS
    # 环境变量，故必须 monkeypatch EdgeChrome.__init__，在其设置 CreationProperties
    # 并调用 EnsureCoreWebView2Async 之后追加该 flag。由于 EnsureCoreWebView2Async
    # 是异步的，环境创建在后台线程进行，此时同步追加仍来得及。
    if sys.platform.startswith("win"):
        import webview.platforms.edgechromium as _ec
        _orig_ec_init = _ec.EdgeChrome.__init__

        def _patched_ec_init(self, *args, **kwargs):
            _orig_ec_init(self, *args, **kwargs)
            try:
                props = self.webview.CreationProperties
                if props is not None and "OverlayScrollbar" not in (props.AdditionalBrowserArguments or ""):
                    props.AdditionalBrowserArguments = (
                        (props.AdditionalBrowserArguments or "")
                        + " --enable-features=OverlayScrollbar"
                    )
            except Exception:
                pass  # 非关键路径，失败不影响应用启动

        _ec.EdgeChrome.__init__ = _patched_ec_init

    # 打开原生浏览器控件窗口（macOS: WKWebView）
    import webview
    # 注意：JS prompt() 已由前端 appPrompt() 自定义模态框替代，
    # 不再需要补 pywebview 的 prompt 委托（补委托会因 pyobjc block 签名问题崩溃）。

    # 恢复上次窗口位置、大小与最大化状态（首次运行用默认值）。
    # maximized 直接传给 create_window——pywebview 在 WinForms Form 构造阶段
    # 就把 WindowState 设成 Maximized，Show 出来时直接最大化，完全看不到
    # "先普通窗口再变大" 的延迟闪烁（loaded 事件里再调 maximize 会有此问题）。
    state = load_window_state()
    want_max = bool(state.get("maximized")) if (state and sys.platform.startswith("win")) else False
    win_kwargs = dict(
        title="阅师傅",
        url=f"http://127.0.0.1:{_port}/",
        width=state["width"] if state else 1280,
        height=state["height"] if state else 800,
        min_size=(900, 600),
        text_select=True,
        js_api=JsApi(),
    )
    # maximized 仅 Windows pywebview（WinForms 后端）支持；macOS 后端的
    # create_window 无此参数，无条件传入会在构造时 TypeError 导致 app 秒崩，
    # 故必须按平台隔离，只在 Windows 上注入。
    if sys.platform.startswith("win"):
        win_kwargs["maximized"] = want_max   # 构造时就最大化，无闪烁
    # 最大化恢复时不传 x/y（WinForms maximize 会自动占满屏幕，坐标无意义）；
    # 非最大化恢复才传 x/y。
    if state and not want_max:
        win_kwargs["x"] = state["x"]
        win_kwargs["y"] = state["y"]
    window = webview.create_window(**win_kwargs)

    # Windows：用 pywebview 原生事件实时维护最大化状态缓存。
    # 注意：pywebview Event.set() 完全不传参数，回调签名必须是 0 参数，
    # 多一个形参都会被 TypeError 吞掉（pywebview 的 logger.exception 只打后端）。
    # 同时加一个定时轮询兜底——某些 pywebview 版本的 WinForms backend 下
    # events.maximized 可能因 Resize 事件时序被跳过，轮询 window.native（真正
    # 的 BrowserForm）的 WindowState 能覆盖所有情况。
    if sys.platform.startswith("win"):
        def _on_maximized(): _win_maximized[0] = True
        def _on_restored():  _win_maximized[0] = False
        window.events.maximized += _on_maximized
        window.events.restored  += _on_restored

        def _poll_winstate(w=window):
            """每 500ms 直接读 BrowserForm.WindowState 更新缓存。
            Maximized=2, Minimized=1, Normal=0。仅窗口存在时跑。"""
            def _loop():
                import time as _t
                while True:
                    _t.sleep(0.5)
                    try:
                        native = getattr(w, "native", None)
                        if native is None:
                            continue
                        st = int(getattr(native, "WindowState", 0))
                        _win_maximized[0] = (st == 2)
                    except Exception:
                        pass
            import threading as _tmod
            _tmod.Thread(target=_loop, daemon=True).start()
        window.events.loaded += _poll_winstate

    # 窗口关闭前保存位置与大小；存在未保存资产文件时拦截关闭，交前端确认
    window.events.closing += _make_on_closing(window)
    # Cmd+Q（applicationShouldTerminate:）不经过 closing 事件，需单独打补丁拦截
    _patch_should_terminate(window)

    # localization：原生文件对话框标题与应用菜单按系统语言显示
    # （中文系统→中文，其他语言→pywebview 默认英文）
    webview.start(localization=_native_localized_strings())  # 阻塞至窗口关闭
    stop_server()  # 窗口关闭后停止服务
    sys.exit(0)


if __name__ == "__main__":
    main()
