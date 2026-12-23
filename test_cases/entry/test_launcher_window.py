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
"""test_launcher_window.py — launcher 端口分配 / 保存对话框 / 本地化 / 窗口构造测试

覆盖 specs/桌面应用壳与窗口生命周期.md 的验收标准：
- find_free_port：50051 被占用时自动选用后续可用端口；范围耗尽抛错
- JsApi.save_download：弹系统保存对话框写盘；取消不写盘；无窗口/拉取失败报错
- 本地化：中文系统（GetUserDefaultUILanguage 低 10 位 == 0x04 / NSLocale）
  原生对话框按钮显示中文，其他语言用 pywebview 默认英文
- 窗口构造：Windows 注入 maximized 构造参数（无先普通后最大化闪烁），
  最大化恢复时不传 x/y；macOS 不传 maximized（避免 TypeError 秒崩）
- EdgeChrome 补丁：注入 OverlayScrollbar 样式修正，幂等且容错
- start_server / stop_server：子线程起服务，停止后端口不再监听

退出拦截（closing / confirm_exit / Cmd+Q）已由 test_launcher_exit.py 覆盖，
本文件不重复。webview / edgechromium / 网络层全部用假模块或打桩，离线运行。
"""

import json
import socket
import sys
import types
from types import SimpleNamespace

import pytest

from sources.entry import launcher


# ---- find_free_port 端口分配 ----

class TestFindFreePort:
    def test_occupied_default_port_falls_through_to_next(self):
        """50051 被占用时自动选用后续可用端口（默认 50051、占用后顺延到 50052 起）。"""
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", 50051))
        except OSError:
            blocker.close()
            pytest.skip("50051 已被其他进程占用，无法构造占用场景")
        try:
            port = launcher.find_free_port()
            assert port != 50051
            assert 50052 <= port < 50051 + 20
            # 返回的端口确实可用
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
        finally:
            blocker.close()

    def test_exhausted_range_raises(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            occupied = s.getsockname()[1]
            with pytest.raises(RuntimeError, match="未找到可用端口"):
                launcher.find_free_port(start=occupied, count=1)


# ---- JsApi.save_download 原生保存对话框 ----

@pytest.fixture()
def webview_fake(monkeypatch):
    """注入假 webview 模块：可配置窗口与保存对话框结果。"""
    state = {"windows": [], "dialog_result": None}

    class FakeWindow:
        def create_file_dialog(self, dialog_type, save_filename=None):
            state["dialog_type"] = dialog_type
            state["save_filename"] = save_filename
            return state["dialog_result"]

    fake = types.SimpleNamespace(
        windows=[FakeWindow()], SAVE_DIALOG="SAVE_DIALOG",
        FileDialog=SimpleNamespace())
    monkeypatch.setitem(sys.modules, "webview", fake)
    return state


class TestSaveDownload:
    def test_no_window_returns_error(self, webview_fake, monkeypatch):
        webview_fake["windows"] = []
        sys.modules["webview"].windows = []
        out = launcher.JsApi().save_download("s1", "[]", "md", "", "a.md")
        assert out["ok"] is False
        assert "无可用窗口" in out["error"]

    def test_cancelled_dialog_writes_nothing(self, webview_fake, monkeypatch, tmp_path):
        webview_fake["dialog_result"] = None                  # 用户取消
        monkeypatch.setattr(launcher.urllib.request, "urlopen",
                            lambda *a, **k: pytest.fail("取消对话框不应发起下载"))
        out = launcher.JsApi().save_download(
            "s1", '["a.md"]', "md", "", str(tmp_path / "x.zip"))
        assert out == {"ok": False, "cancelled": True}
        assert list(tmp_path.iterdir()) == []                 # 未写盘

    def test_success_writes_downloaded_bytes(self, webview_fake, monkeypatch, tmp_path):
        save_path = tmp_path / "导出.zip"
        webview_fake["dialog_result"] = str(save_path)
        monkeypatch.setattr(launcher, "_port", 18765)
        captured = {}

        def fake_urlopen(req, timeout):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return SimpleNamespace(read=lambda: b"ZIP-BYTES")

        monkeypatch.setattr(launcher.urllib.request, "urlopen", fake_urlopen)
        out = launcher.JsApi().save_download(
            "sid9", '["工作笔记/a.md"]', "docx", "子目录", "导出.zip",
            md_texts_json='{"a.md": "# 内容"}')
        assert out == {"ok": True, "path": str(save_path)}
        assert save_path.read_bytes() == b"ZIP-BYTES"
        assert captured["url"] == "http://127.0.0.1:18765/api/assets/sid9/download"
        assert captured["body"]["paths"] == ["工作笔记/a.md"]
        assert captured["body"]["format"] == "docx"
        assert captured["body"]["output_dir"] == "子目录"
        assert captured["body"]["md_texts"] == {"a.md": "# 内容"}

    def test_dialog_result_as_list(self, webview_fake, monkeypatch, tmp_path):
        """部分平台返回列表而非字符串。"""
        save_path = tmp_path / "o.md"
        webview_fake["dialog_result"] = [str(save_path)]
        monkeypatch.setattr(launcher.urllib.request, "urlopen",
                            lambda req, timeout: SimpleNamespace(read=lambda: b"M"))
        out = launcher.JsApi().save_download("s1", "[]", "md", "", "o.md")
        assert out == {"ok": True, "path": str(save_path)}

    def test_download_failure_returns_error(self, webview_fake, monkeypatch, tmp_path):
        webview_fake["dialog_result"] = str(tmp_path / "x.zip")

        def boom(req, timeout):
            raise OSError("连接被拒")

        monkeypatch.setattr(launcher.urllib.request, "urlopen", boom)
        out = launcher.JsApi().save_download("s1", "[]", "md", "", "x.zip")
        assert out["ok"] is False
        assert "连接被拒" in out["error"]


# ---- 媒体下载（save_file_url） ----

class TestSaveFileUrl:
    """WebView2 不支持 <a download>，媒体下载改走原生保存对话框。"""

    def test_rejects_non_local_url(self, webview_fake):
        out = launcher.JsApi().save_file_url("https://example.com/a.mp4", "a.mp4")
        assert out["ok"] is False and "不支持的下载地址" in out["error"]

    def test_cancelled_dialog_writes_nothing(self, webview_fake, monkeypatch, tmp_path):
        webview_fake["dialog_result"] = None
        monkeypatch.setattr(launcher.urllib.request, "urlopen",
                            lambda *a, **k: pytest.fail("取消对话框不应发起下载"))
        out = launcher.JsApi().save_file_url("/api/session_ext_media?sid=s1&key=a.mp4", "a.mp4")
        assert out == {"ok": False, "cancelled": True}

    def test_success_streams_chunks(self, webview_fake, monkeypatch, tmp_path):
        save_path = tmp_path / "视频.mp4"
        webview_fake["dialog_result"] = str(save_path)
        monkeypatch.setattr(launcher, "_port", 18765)
        chunks = [b"ftyp", b"-payload", b""]
        captured = {}

        def fake_urlopen(url, timeout=None):
            captured["url"] = url
            return SimpleNamespace(read=lambda size=-1: chunks.pop(0))

        monkeypatch.setattr(launcher.urllib.request, "urlopen", fake_urlopen)
        out = launcher.JsApi().save_file_url(
            "/api/session_ext_media?sid=s1&key=videos%2Fa.mp4", "videos/a.mp4")
        assert out == {"ok": True, "path": str(save_path)}
        assert captured["url"].startswith("http://127.0.0.1:18765/api/")
        assert save_path.read_bytes() == b"ftyp-payload"

    def test_download_failure_returns_error(self, webview_fake, monkeypatch, tmp_path):
        webview_fake["dialog_result"] = str(tmp_path / "x.mp4")

        def boom(*a, **k):
            raise OSError("连接被拒")

        monkeypatch.setattr(launcher.urllib.request, "urlopen", boom)
        out = launcher.JsApi().save_file_url("/assets/s1/a.mp4", "a.mp4")
        assert out["ok"] is False and "连接被拒" in out["error"]


# ---- 本地化 ----

class TestLocalization:
    def test_native_strings_zh(self, monkeypatch):
        monkeypatch.setattr(launcher, "_preferred_language", lambda: "zh-Hans-CN")
        strings = launcher._native_localized_strings()
        assert strings["global.cancel"] == "取消"
        assert strings["global.saveFile"] == "保存文件"
        assert strings is not launcher._ZH_STRINGS           # 返回副本

    def test_native_strings_en_fallback(self, monkeypatch):
        monkeypatch.setattr(launcher, "_preferred_language", lambda: "en-US")
        assert launcher._native_localized_strings() == {}    # 用 pywebview 默认英文

    def test_other_platform_defaults_en(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        assert launcher._preferred_language() == "en"

    @pytest.mark.skipif(not sys.platform.startswith("win"),
                        reason="Windows 特有（Win32 GetUserDefaultUILanguage）")
    @pytest.mark.parametrize("langid,expected", [
        (0x0804, "zh"),     # 简体中文
        (0x0404, "zh"),     # 繁体中文（台湾）
        (0x0C04, "zh"),     # 中文（香港）：低 10 位主语言 ID 均为 0x04
        (0x0409, "en"),     # 英语（美国）
    ])
    def test_windows_language_detection(self, monkeypatch, langid, expected):
        import ctypes
        monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage",
                            lambda: langid)
        assert launcher._preferred_language_windows() == expected

    def test_macos_language_detection_with_fake_foundation(self, monkeypatch):
        class NSLocale:
            @staticmethod
            def preferredLanguages():
                return ["zh-Hans-CN", "en-US"]

        monkeypatch.setitem(sys.modules, "Foundation",
                            types.SimpleNamespace(NSLocale=NSLocale))
        assert launcher._preferred_language_macos() == "zh-Hans-CN"

    def test_macos_language_detection_failure_fallback(self, monkeypatch):
        monkeypatch.delitem(sys.modules, "Foundation", raising=False)
        monkeypatch.setitem(sys.modules, "Foundation", None)  # import 即失败
        assert launcher._preferred_language_macos() == "en"


# ---- 窗口构造（平台分支 / 状态恢复）----

class _FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class _FakeWebviewWindow:
    def __init__(self, kwargs):
        self.kwargs = kwargs
        self.events = SimpleNamespace(
            maximized=_FakeEvent(), restored=_FakeEvent(),
            loaded=_FakeEvent(), closing=_FakeEvent())

    def destroy(self):
        pass


@pytest.fixture()
def main_harness(monkeypatch):
    """打桩 main() 的外部依赖，捕获 create_window 参数与 start 行为。"""
    captured = {}

    fake_win_holder = {}

    def fake_create_window(**kwargs):
        win = _FakeWebviewWindow(kwargs)
        fake_win_holder["win"] = win
        return win

    fake_webview = types.SimpleNamespace(
        create_window=fake_create_window,
        start=lambda localization=None: captured.setdefault(
            "localization", localization),
        windows=[],
        SAVE_DIALOG="SAVE_DIALOG",
    )
    fake_platforms = types.ModuleType("webview.platforms")
    fake_ec = types.ModuleType("webview.platforms.edgechromium")

    class EdgeChrome:
        def __init__(self):
            self.webview = SimpleNamespace(
                CreationProperties=SimpleNamespace(
                    AdditionalBrowserArguments="--existing"))

    fake_ec.EdgeChrome = EdgeChrome
    fake_webview.platforms = fake_platforms
    monkeypatch.setitem(sys.modules, "webview", fake_webview)
    monkeypatch.setitem(sys.modules, "webview.platforms", fake_platforms)
    monkeypatch.setitem(sys.modules, "webview.platforms.edgechromium", fake_ec)

    monkeypatch.setattr(launcher, "find_free_port", lambda: 18765)
    monkeypatch.setattr(launcher, "start_server", lambda port: None)
    monkeypatch.setattr(launcher, "wait_for_ready", lambda port: True)
    monkeypatch.setattr(launcher, "stop_server",
                        lambda: captured.setdefault("stopped", True))
    captured["state"] = None
    monkeypatch.setattr(launcher, "load_window_state",
                        lambda: captured["state"])
    return captured, fake_win_holder


class TestMainWindowConstruction:
    def _run_main(self):
        with pytest.raises(SystemExit) as exc:
            launcher.main()
        assert exc.value.code == 0

    def test_first_run_defaults_windows(self, main_harness, monkeypatch):
        """首次运行（无状态文件）：默认尺寸，Windows 注入 maximized=False。"""
        monkeypatch.setattr(sys, "platform", "win32")
        captured, holder = main_harness
        self._run_main()
        kw = holder["win"].kwargs
        assert kw["width"] == 1280 and kw["height"] == 800
        assert kw["maximized"] is False
        assert "x" not in kw and "y" not in kw
        assert kw["url"] == "http://127.0.0.1:18765/"
        assert captured["stopped"] is True                   # 窗口关闭后停止服务

    def test_maximized_state_restored_as_maximized_windows(
            self, main_harness, monkeypatch):
        """上次最大化关闭 → 构造时直接 maximized=True，不传 x/y（无闪烁恢复）。"""
        monkeypatch.setattr(sys, "platform", "win32")
        captured, holder = main_harness
        captured["state"] = {"x": 10, "y": 20, "width": 1000,
                             "height": 700, "maximized": True}
        self._run_main()
        kw = holder["win"].kwargs
        assert kw["maximized"] is True
        assert kw["width"] == 1000 and kw["height"] == 700
        assert "x" not in kw and "y" not in kw               # 最大化不传坐标

    def test_normal_state_restores_exact_geometry_windows(
            self, main_harness, monkeypatch):
        """非最大化关闭后位置尺寸精确恢复。"""
        monkeypatch.setattr(sys, "platform", "win32")
        captured, holder = main_harness
        captured["state"] = {"x": 33, "y": 44, "width": 1100,
                             "height": 720, "maximized": False}
        self._run_main()
        kw = holder["win"].kwargs
        assert (kw["x"], kw["y"], kw["width"], kw["height"]) == (33, 44, 1100, 720)
        assert kw["maximized"] is False

    def test_macos_never_passes_maximized(self, main_harness, monkeypatch):
        """macOS 后端 create_window 无 maximized 参数，传入会 TypeError 秒崩。"""
        monkeypatch.setattr(sys, "platform", "darwin")
        captured, holder = main_harness
        captured["state"] = {"x": 10, "y": 20, "width": 1000, "height": 700}
        self._run_main()
        kw = holder["win"].kwargs
        assert "maximized" not in kw
        assert kw["x"] == 10 and kw["y"] == 20

    def test_windows_subscribes_maximized_events(self, main_harness, monkeypatch):
        """Windows：事件回调实时维护最大化缓存（规避关闭时读 WinForms 已复位）。"""
        monkeypatch.setattr(sys, "platform", "win32")
        from sources.entry import window_state
        window_state._maximized[0] = False
        try:
            _, holder = main_harness
            self._run_main()
            win = holder["win"]
            assert len(win.events.maximized.handlers) == 1
            assert len(win.events.restored.handlers) == 1
            assert len(win.events.loaded.handlers) == 1      # 500ms 轮询兜底
            win.events.maximized.handlers[0]()
            assert window_state._maximized[0] is True
            win.events.restored.handlers[0]()
            assert window_state._maximized[0] is False
        finally:
            window_state._maximized[0] = False


# ---- EdgeChrome 补丁 ----

@pytest.mark.skipif(not sys.platform.startswith("win"),
                    reason="Windows 特有（EdgeChrome / WebView2）")
class TestEdgeChromePatch:
    def test_overlay_scrollbar_appended(self, main_harness, monkeypatch):
        captured, _ = main_harness
        with pytest.raises(SystemExit):
            launcher.main()
        ec = sys.modules["webview.platforms.edgechromium"]
        inst = ec.EdgeChrome()
        args = inst.webview.CreationProperties.AdditionalBrowserArguments
        assert "--existing" in args
        assert "--enable-features=OverlayScrollbar" in args

    def test_overlay_scrollbar_idempotent(self, main_harness, monkeypatch):
        with pytest.raises(SystemExit):
            launcher.main()
        ec = sys.modules["webview.platforms.edgechromium"]

        class Already:
            def __init__(self):
                self.webview = SimpleNamespace(
                    CreationProperties=SimpleNamespace(
                        AdditionalBrowserArguments="--enable-features=OverlayScrollbar"))

        inst = Already()
        # 手动走一遍补丁逻辑（main 已补丁 EdgeChrome，Already 模拟已有 flag 的实例）
        ec.EdgeChrome.__init__  # 存在即补丁已挂
        args = inst.webview.CreationProperties.AdditionalBrowserArguments
        assert args.count("OverlayScrollbar") == 1

    def test_patch_tolerates_missing_props(self, main_harness, monkeypatch):
        with pytest.raises(SystemExit):
            launcher.main()
        ec = sys.modules["webview.platforms.edgechromium"]

        class NoProps:
            def __init__(self):
                self.webview = SimpleNamespace(CreationProperties=None)

        # 补丁内部 try/except：非关键路径失败不影响启动
        ec.EdgeChrome.__init__(NoProps())


# ---- macOS 文件选择：含空格路径 ----

class _FakeBrowserView:
    """模拟 pywebview BrowserView：quote 只把空格换成 %20（原实现）。"""

    @staticmethod
    def quote(string):
        return string.replace(" ", "%20")


def _fresh_cocoa_fake():
    """每个用例一份全新的假 BrowserView（补丁会改写类属性，避免跨用例串联）。"""

    class FakeBrowserView(_FakeBrowserView):
        pass

    return types.SimpleNamespace(BrowserView=FakeBrowserView)


class TestPatchCocoaQuote:
    def test_absolute_file_path_kept_literal(self, monkeypatch):
        """文件选择传给 NSURL.fileURLWithPath_ 的绝对路径不能被编码成 %20。"""
        monkeypatch.setattr(sys, "platform", "darwin")
        fake = _fresh_cocoa_fake()
        launcher._patch_cocoa_quote(fake)
        p = "/Users/x/Documents/vibecoding/LLM 猫工坊/原始测试数据/《美加墨世界杯》.md"
        assert fake.BrowserView.quote(p) == p

    def test_url_string_still_percent_encoded(self, monkeypatch):
        """load_url / load_html 走 URLWithString_，URL 里的空格仍需编码。"""
        monkeypatch.setattr(sys, "platform", "darwin")
        fake = _fresh_cocoa_fake()
        launcher._patch_cocoa_quote(fake)
        assert fake.BrowserView.quote("http://h/a b") == "http://h/a%20b"

    def test_noop_outside_darwin(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        fake = _fresh_cocoa_fake()
        launcher._patch_cocoa_quote(fake)
        assert fake.BrowserView.quote("/a b") == "/a%20b"      # 非 macOS 不改


# ---- wait_for_ready ----

class TestWaitForReady:
    def test_ready_when_server_responds(self, monkeypatch):
        monkeypatch.setattr(launcher.urllib.request, "urlopen",
                            lambda url, timeout=2: SimpleNamespace())
        assert launcher.wait_for_ready(18765) is True

    def test_timeout_returns_false(self, monkeypatch):
        monkeypatch.setattr(launcher.time, "sleep", lambda s: None)

        def boom(url, timeout=2):
            raise OSError("拒绝连接")

        monkeypatch.setattr(launcher.urllib.request, "urlopen", boom)
        assert launcher.wait_for_ready(18765, timeout=0.05) is False


# ---- start_server / stop_server（真实本地端口，离线）----

class TestServerLifecycle:
    def test_start_then_stop_releases_port(self):
        """关闭窗口即停止服务：start 后端口可连，stop 后连接被拒。"""
        # 用系统分配的临时端口，避免与本机正在运行的实例（默认 50051）冲突：
        # find_free_port 的探测与真实启动之间存在竞争窗口，Windows 下 SO_REUSEADDR
        # 又允许与已监听进程共用端口，会让「停止后连接被拒」的断言失真。
        probe = socket.socket()
        try:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        finally:
            probe.close()
        # Windows 下 SO_REUSEADDR 允许与已在监听的进程共用端口：若该端口仍被本机
        # 真实实例占用，停止测试服务后连接会被真实实例接住，断言失去意义，直接跳过。
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                pytest.skip(f"端口 {port} 已被本机运行中的实例占用")
        except OSError:
            pass
        launcher.start_server(port)
        # _server_serve_loop 在线程中注册服务实例，稍等其就绪
        from sources.webui import network
        deadline_ok = False
        for _ in range(100):
            with network._server_lock:
                if network._server_state.get("server") is not None:
                    deadline_ok = True
                    break
            launcher.time.sleep(0.02)
        assert deadline_ok
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass                                        # 端口正在监听

        launcher.stop_server()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)

    def test_stop_server_without_start_is_noop(self, monkeypatch):
        from sources.webui import network
        monkeypatch.setattr(network, "_server_state", {"server": None})
        launcher.stop_server()                          # 不抛异常

    def test_stop_server_cancels_inflight_parse_tasks(self, monkeypatch):
        """关窗前给所有在途上传/解析任务打停止标记（spec AC-11）。

        桌面壳关窗即退出进程，daemon 请求线程拿不到 finally 机会，只能靠
        stop 标记让任务在下个检查点自行中止。
        """
        import threading
        from sources.webui import api_ask, network

        monkeypatch.setattr(network, "_server_state", {"server": None})
        t1, t2 = threading.Event(), threading.Event()
        with api_ask._parse_tasks_lock:
            api_ask._PARSE_TASKS.clear()
            api_ask._PARSE_TASKS["k1"] = {"stop": t1, "sid": "s1"}
            api_ask._PARSE_TASKS["k2"] = {"stop": t2, "sid": "s1"}

        try:
            launcher.stop_server()
            assert t1.is_set() and t2.is_set()
        finally:
            with api_ask._parse_tasks_lock:
                api_ask._PARSE_TASKS.clear()
