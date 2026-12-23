#!/usr/bin/env python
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
"""launcher.py — 猫工坊桌面启动器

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
import uuid

from urllib.parse import quote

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

# 窗口状态持久化与屏幕校验（独立职责模块；save_window_state 需留在本模块
# 命名空间，供退出流程调用与测试 monkeypatch）
from sources.entry.window_state import load_window_state, save_window_state, set_maximized

# ---------- 查找可用端口 ----------
def find_free_port(start: int = 50051, count: int = 20) -> int:
    for port in range(start, start + count):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"未找到可用端口（尝试 {start}~{start + count}）")


# ---------- 启动 Web 服务（子线程） ----------
_port = 50051
_notification_service = None

# 原生目录上传的文件筛选：知识库收文档与图片，其余交给后端逐项跳过
_KB_UPLOAD_SUFFIXES = {
    ".md", ".txt", ".doc", ".docx", ".pdf",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg",
}


def iter_dir_upload_files(root_dir, suffixes=None):
    """递归产出 (相对路径, 绝对路径)。

    相对路径以所选目录名为前缀（对齐浏览器的 webkitRelativePath），统一用
    正斜杠；跳过隐藏文件与 Office 临时文件，suffixes 非空时只保留指定扩展名。
    """
    root = os.path.abspath(root_dir)
    base = os.path.basename(root)
    for cur, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or name.startswith("~$"):
                continue
            if suffixes and os.path.splitext(name)[1].lower() not in suffixes:
                continue
            path = os.path.join(cur, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            yield f"{base}/{rel}", path


def iter_dir_upload_dirs(root_dir):
    """递归产出所选目录下全部目录的相对路径（以所选目录名为前缀）。

    与 iter_dir_upload_files 使用同一套相对路径规则；供资产上传在整棵目录
    为空时也能把目录本身（及其空子目录）创建出来。
    """
    root = os.path.abspath(root_dir)
    base = os.path.basename(root)
    for cur, dirs, _names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rel = os.path.relpath(cur, root).replace(os.sep, "/")
        yield base if rel == "." else f"{base}/{rel}"


def build_multipart(fields, files):
    """构造 multipart/form-data 请求体。

    fields: {字段名: 值}；files: [(字段名, 相对路径, bytes)]。
    文件名同时给出 filename 与 RFC5987 filename*（UTF-8），与浏览器一致，
    保证中文文件名在服务端按原样还原。
    """
    boundary = "----CatWorkshop" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
             f"\r\n\r\n{value}\r\n").encode("utf-8"))
    for field, rel, data in files:
        safe = rel.replace('"', "_")
        chunks.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
             f'filename="{safe}"; filename*=UTF-8\'\'{quote(safe)}\r\n'
             "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8"))
        chunks.append(data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class JsApi:
    """暴露给前端 JS 的原生能力：文件对话框、退出确认与系统通知权限。"""

    def __init__(self, notification_service=None):
        self._notification_service = notification_service

    def request_completion_notification_permission(self):
        """桌面端开启「完成通知」时检测/申请系统通知能力。"""
        if self._notification_service is None:
            return {"ok": False, "reason": "unsupported"}
        return self._notification_service.request_permission()

    def open_completion_notification_settings(self):
        """打开系统通知设置页，供用户在拒绝授权后手动开启。"""
        if self._notification_service is None:
            return {"ok": False}
        return {"ok": self._notification_service.open_settings()}

    def save_file_url(self, url, suggested_name):
        """弹出系统保存对话框，将本地服务上的媒体文件另存到用户选择的位置。

        仅允许本地服务路径（/api/ 与 /assets/），避免前端把任意远程地址写盘。
        用于聊天窗口与播放遮罩中的音频/视频下载：WebView2 不支持 <a download>，
        必须由原生侧弹窗并流式写入。
        """
        import webview
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}
        target_url = (url or "").strip()
        if not target_url.startswith(("/api/", "/assets/")):
            return {"ok": False, "error": "不支持的下载地址"}

        result = win.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=(suggested_name or "media").split("/")[-1],
        )
        if not result:
            return {"ok": False, "cancelled": True}
        save_path = result if isinstance(result, str) else result[0]

        try:
            resp = urllib.request.urlopen(
                f"http://127.0.0.1:{_port}{target_url}", timeout=1800)
            with open(save_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
            return {"ok": True, "path": save_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_download(self, sid, paths_json, fmt, output_dir, suggested_name, md_texts_json=""):
        """弹出系统保存对话框，将资产下载到用户选择的路径（旧前端兼容）。"""
        import webview
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}

        result = win.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=suggested_name or "download",
        )
        if not result:
            return {"ok": False, "cancelled": True}
        save_path = result if isinstance(result, str) else result[0]

        try:
            md_texts = {}
            if md_texts_json:
                try: md_texts = json.loads(md_texts_json)
                except Exception: md_texts = {}
            data = json.dumps({
                "paths": json.loads(paths_json) if isinstance(paths_json, str) else paths_json,
                "format": fmt, "output_dir": output_dir or "", "md_texts": md_texts,
            }).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{_port}/api/assets/{sid}/download",
                data=data,
                headers={"Content-Type": "application/json"},
            )
            resp = urllib.request.urlopen(req, timeout=600)
            with open(save_path, "wb") as f:
                f.write(resp.read())
            return {"ok": True, "path": save_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def save_download_task(self, task_id, suggested_name):
        """新前端入口：前端已发 download_start 拿到 task_id，这里只负责弹保存框
        + 轮询直到 ready + download_result 分块写入。打包进度前端并行轮询。"""
        import webview, time as _time
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}
        result = win.create_file_dialog(
            webview.SAVE_DIALOG, save_filename=suggested_name or "download")
        if not result:
            return {"ok": False, "cancelled": True}
        save_path = result if isinstance(result, str) else result[0]
        return self._fetch_download_result(self._current_sid(), task_id, save_path)

    def save_session_export(self, sid, task_id, suggested_name):
        """会话导出：弹保存框 + 拉 export_result 分块写入（打包进度前端并行轮询）。"""
        import webview
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}
        result = win.create_file_dialog(
            webview.SAVE_DIALOG, save_filename=suggested_name or "会话导出.zip")
        if not result:
            return {"ok": False, "cancelled": True}
        save_path = result if isinstance(result, str) else result[0]
        try:
            result_url = (f"http://127.0.0.1:{_port}/api/sessions/"
                          f"{quote(sid)}/export_result?task_id={task_id}")
            resp = urllib.request.urlopen(result_url, timeout=1800)
            with open(save_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 64)
                    if not chunk:
                        break
                    f.write(chunk)
            return {"ok": True, "path": save_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _current_sid(self):
        """尽力猜当前会话 id：去 default.json 里找 opened_session。"""
        default_conf = Path.home() / "MaoGongFang" / "Workspace" / "default.json"
        if default_conf.is_file():
            try:
                d = json.loads(default_conf.read_text(encoding="utf-8"))
                return d.get("opened_session") or ""
            except Exception: pass
        return ""

    def _fetch_download_result(self, sid, task_id, save_path):
        """轮询 status → ready → download_result 分块写 save_path。"""
        import time as _time
        deadline = _time.time() + 600  # 最多等 10 分钟打包
        status_url = f"http://127.0.0.1:{_port}/api/assets/{sid}/download_status?task_id={task_id}"
        while _time.time() < deadline:
            try:
                s = json.loads(urllib.request.urlopen(status_url, timeout=10).read())
            except Exception as e:
                return {"ok": False, "error": f"查询进度失败：{e}"}
            st = s.get("status", "")
            if st == "ready": break
            if st == "error":
                return {"ok": False, "error": s.get("error") or "打包失败"}
            _time.sleep(0.2)
        else:
            return {"ok": False, "error": "等待打包超时"}
        try:
            result_url = f"http://127.0.0.1:{_port}/api/assets/{sid}/download_result?task_id={task_id}"
            resp = urllib.request.urlopen(result_url, timeout=600)
            with open(save_path, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 64)
                    if not chunk: break
                    f.write(chunk)
            return {"ok": True, "path": save_path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def pick_upload_dir(self, kind, params_json=""):
        """原生目录选择 + 递归上传（Windows 桌面端专用）。

        WebView2（Chromium）对 webkitdirectory 目录上传强制弹出「是否将 N 个
        文件上传到此站点」确认框，页面无法关闭；桌面端改由原生侧弹目录选择
        框，递归遍历后按与浏览器相同的 multipart 规则投递到本地上传接口。

        kind: "kb" 知识库 / "assets" 资产面板（需要 sid、target_dir、enhance）。
        返回 {ok, body}（响应正文原样带回，前端复用既有处理逻辑）或
        {ok: False, cancelled: True}。
        """
        import webview
        win = webview.windows[0] if webview.windows else None
        if not win:
            return {"ok": False, "error": "无可用窗口"}
        try:
            params = json.loads(params_json) if params_json else {}
        except Exception:
            params = {}

        result = win.create_file_dialog(webview.FOLDER_DIALOG)
        if not result:
            return {"ok": False, "cancelled": True}
        folder = result if isinstance(result, str) else result[0]

        if kind == "assets":
            sid = str(params.get("sid") or "").strip()
            if not sid:
                return {"ok": False, "error": "请先选择会话"}
            fields = {
                "target_dir": str(params.get("target_dir") or ""),
                "enhance": "true" if params.get("enhance") else "false",
                "task_id": "a" + uuid.uuid4().hex[:24],
                # 目录清单：整棵目录为空时也创建根目录及空子目录
                "dirs": json.dumps(list(iter_dir_upload_dirs(folder)),
                                   ensure_ascii=False),
            }
            suffixes = None          # 资产侧与浏览器一致：全部提交，由后端逐项跳过
            url = f"http://127.0.0.1:{_port}/api/assets/{quote(sid)}/upload"
        else:
            fields = {}
            suffixes = _KB_UPLOAD_SUFFIXES
            url = f"http://127.0.0.1:{_port}/api/raw_files/upload"

        try:
            files = []
            for rel, path in iter_dir_upload_files(folder, suffixes):
                with open(path, "rb") as f:
                    files.append(("files", rel, f.read()))
            if not files and kind != "assets":
                return {"ok": False, "error": "所选目录中没有可上传的文件"}
            body, ctype = build_multipart(fields, files)
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": ctype})
            with urllib.request.urlopen(req, timeout=3600) as resp:
                return {"ok": True, "body": resp.read().decode("utf-8", "replace")}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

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


def _patch_cocoa_quote(cocoa_mod=None):
    """修复 WKWebView 文件选择对含空格路径的处理（macOS）。

    pywebview 的 ``webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_``
    把用户选中的文件绝对路径先经 ``BrowserView.quote()``（只把空格替换成 ``%20``）
    再交给 ``NSURL.fileURLWithPath_``。而 ``fileURLWithPath_`` 把入参当作**字面
    文件路径**，``%20`` 因此成为路径的一部分，指向不存在的文件：

    - 选择文件时浏览器侧得到 0 字节 ``File``，后端报「空文件」；
    - 选择文件夹（``webkitdirectory``）时收集不到任何文件，前端报
      「没有可上传的文件」。

    含空格的目录（如 ``.../LLM 猫工坊/...``）必然触发，桌面等无空格路径则正常。

    ``fileURLWithPath_`` 自身会做百分号编码，不需要预编码；而 ``load_url`` /
    ``load_html`` 走 ``NSURL.URLWithString_``，URL 字符串中的空格必须编码。
    故按入参形态区分：绝对文件路径（以 ``/`` 开头）原样返回，其余保持原逻辑。
    """
    if sys.platform != "darwin":
        return
    if cocoa_mod is None:
        try:
            from webview.platforms import cocoa as cocoa_mod
        except Exception:
            return
    orig_quote = cocoa_mod.BrowserView.quote

    def _quote(string):
        s = str(string)
        if s.startswith("/"):
            return s
        return orig_quote(s)

    cocoa_mod.BrowserView.quote = staticmethod(_quote)


def start_server(port: int):
    """在子线程中启动 gui_main 的 HTTP 服务，不阻塞主线程。

    走 webui.network._server_serve_loop 热切换循环，支持运行时在 127.0.0.1
    与 0.0.0.0 之间切换监听地址（设置页「暴露到网络」开关即时生效）。
    """
    # 导入 gui_main 的组件（会触发 app_config / app_core 初始化）
    from sources.entry import gui_main  # noqa: F401  — 需要其副作用：定义 Handler 等
    from http.server import ThreadingHTTPServer
    from sources.webui.network import _server_serve_loop
    from sources.webui.uploads import cleanup_stale_artifacts_async
    from sources.webui.completion_notifications import set_notification_service

    if _notification_service is not None:
        set_notification_service(_notification_service)

    # 清理上次进程被强杀（关窗/断电/崩溃）时遗留的解析临时目录与 .part 半成品
    cleanup_stale_artifacts_async()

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
    （热切换后 launcher 自身不再持有引用）。

    关窗即退出进程，daemon 请求线程没有机会执行 finally：先给所有在途的
    上传/解析任务打停止标记，让它们在下个检查点抛 ParseAborted 主动收尾
    （清理半成品、避免继续写盘），再关闭监听。
    """
    try:
        from sources.webui.api_ask import _PARSE_TASKS, _parse_tasks_lock
        with _parse_tasks_lock:
            for task in _PARSE_TASKS.values():
                try:
                    task["stop"].set()
                except Exception:
                    continue
    except Exception:
        pass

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
# ---------- 主入口 ----------
def main():
    global _port, _notification_service
    _port = find_free_port()
    from sources.entry.system_notifications import SystemNotificationService
    _notification_service = SystemNotificationService()

    # 启动时把内置 ComfyUI 模板播种 / 升级到 Workspace/comfy_templates
    # （旧副本备份到 backup/，避免老工作区停留在旧版模板）；
    # 失败只记录日志，不阻塞应用启动
    try:
        from sources.imggen.comfy_templates import ensure_builtin_templates
        ensure_builtin_templates()
    except Exception as e:
        print(f"初始化 ComfyUI 模板失败：{e}", file=sys.stderr)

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

    # macOS：pywebview 的 WKWebView 后端在处理 <input type="file" webkitdirectory>
    # 时，弹出的 NSOpenPanel 不允许选目录（canChooseDirectories=NO），导致选中
    # 文件夹后"打开"按钮置灰。这里 monkeypatch BrowserView.create_file_dialog，
    # 对 OPEN_DIALOG 额外打开 canChooseDirectories，使文件与文件夹均可选择。
    # 不替换 delegate 方法，避免触发 pyobjc_method_signature 在打包环境下
    # 的符号查找崩溃（PyObjCMethodSignature_WithMetaData symbol not found）。
    if sys.platform == 'darwin':
        try:
            import webview.platforms.cocoa as _cocoa

            _AppKit = _cocoa.AppKit
            _Foundation = _cocoa.Foundation
            _AppHelper = _cocoa.AppHelper
            _SAVE_DIALOG = _cocoa.SAVE_DIALOG
            _FOLDER_DIALOG = _cocoa.FOLDER_DIALOG

            def _patched_create_file_dialog(self, dialog_type, directory, allow_multiple,
                                            save_filename, file_filter, main_thread=False):
                def create_dialog(*args):
                    dlg_type = args[0]

                    if dlg_type == _SAVE_DIALOG:
                        save_name = args[2]
                        save_dlg = _AppKit.NSSavePanel.savePanel()
                        save_dlg.setTitle_(self.localization['global.saveFile'])
                        if directory:
                            save_dlg.setDirectoryURL_(_Foundation.NSURL.fileURLWithPath_(directory))
                        if save_name:
                            save_dlg.setNameFieldStringValue_(save_name)
                        if save_dlg.runModal() == _AppKit.NSFileHandlingPanelOKButton:
                            self._file_name = save_dlg.filename()
                        else:
                            self._file_name = None
                    else:
                        multi = args[1]
                        open_dlg = _AppKit.NSOpenPanel.openPanel()
                        # 允许选文件
                        open_dlg.setCanChooseFiles_(dlg_type != _FOLDER_DIALOG)
                        # 修复点：OPEN_DIALOG 也允许选目录（webkitdirectory 需要）
                        open_dlg.setCanChooseDirectories_(True)
                        open_dlg.setAllowsMultipleSelection_(multi)
                        if file_filter:
                            open_dlg.setAllowedFileTypes_(file_filter[0][1])
                            if len(file_filter) > 1:
                                chooser = _cocoa.BrowserView.FileFilterChooser.alloc().initWithFilter_(file_filter)
                                open_dlg.setAccessoryView_(chooser)
                                open_dlg.setAccessoryViewDisclosed_(True)
                        if directory:
                            open_dlg.setDirectoryURL_(_Foundation.NSURL.fileURLWithPath_(directory))
                        if open_dlg.runModal() == _AppKit.NSFileHandlingPanelOKButton:
                            files = open_dlg.filenames()
                            self._file_name = tuple(files)
                        else:
                            self._file_name = None

                    if not main_thread:
                        self._file_name_semaphore.release()

                if main_thread:
                    create_dialog(dialog_type, allow_multiple, save_filename)
                else:
                    _AppHelper.callAfter(create_dialog, dialog_type, allow_multiple, save_filename)
                    self._file_name_semaphore.acquire()

                return self._file_name

            _cocoa.BrowserView.create_file_dialog = _patched_create_file_dialog
            # 修复含空格路径：文件选择返回的 URL 不能预先百分号编码（见函数注释）
            _patch_cocoa_quote(_cocoa)
        except Exception:
            # 非 macOS 原生环境或 pywebview 内部结构变化时，跳过不影响启动
            pass

    # 恢复上次窗口位置、大小与最大化状态（首次运行用默认值）。
    # maximized 直接传给 create_window——pywebview 在 WinForms Form 构造阶段
    # 就把 WindowState 设成 Maximized，Show 出来时直接最大化，完全看不到
    # "先普通窗口再变大" 的延迟闪烁（loaded 事件里再调 maximize 会有此问题）。
    state = load_window_state()
    want_max = bool(state.get("maximized")) if (state and sys.platform.startswith("win")) else False
    win_kwargs = dict(
        title="猫工坊",
        url=f"http://127.0.0.1:{_port}/",
        width=state["width"] if state else 1280,
        height=state["height"] if state else 800,
        min_size=(900, 600),
        text_select=True,
        js_api=JsApi(_notification_service),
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
        def _on_maximized(): set_maximized(True)
        def _on_restored():  set_maximized(False)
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
                        set_maximized(st == 2)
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
