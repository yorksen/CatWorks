"""launcher 退出确认能力测试（spec §3.8 / §1.10）。

覆盖 JsApi 暴露给前端的原生方法：
- has_unsaved_assets：以后端 editor_state 为权威判断是否存在未保存资产；
- confirm_exit：用户在前端确认「继续退出」后置强制关闭标志，由后台守护
  线程延迟销毁窗口（不能在 bridge 调用线程同步销毁，否则其回传 Promise
  结果的 evaluate_js 随 WebView 拆除永不完成、非守护线程挂死、进程无法退出），
  并在超时后 os._exit 硬退出兜底；
- cancel_exit：用户取消后复位「确认中」标志。

以及 closing 拦截回调 _make_on_closing：
- 有未保存内容时返回 False（取消关闭），并在后台线程唤起前端确认框
  （closing 回调在 Cocoa 主线程，同步 evaluate_js 会自锁卡死）；
- 确认框展示期间重复触发 closing 不重复唤起；
- 无未保存内容 / 已确认退出时返回 True。

webview 仅在方法内部 import，用 sys.modules 注入假模块即可，无需真实窗口。
"""

import sys
import threading
import time
import types

import pytest

# macOS 特有：Cmd+Q / AppDelegate.applicationShouldTerminate_ 拦截
# 非 darwin 平台直接跳过（Windows 无 Cocoa AppDelegate）
requires_macos = pytest.mark.skipif(sys.platform != "darwin", reason="macOS 特有（Cocoa/AppDelegate）")


@pytest.fixture()
def launcher(editor_state_module, monkeypatch):
    """导入 launcher 并复位退出标志；用假 webview 隔离原生窗口。"""
    from sources.core import editor_state
    from sources.entry import launcher

    launcher._force_close[0] = False
    launcher._close_confirming[0] = False
    destroyed = []

    fake_win = types.SimpleNamespace(destroy=lambda: destroyed.append(1))
    fake_webview = types.SimpleNamespace(windows=[fake_win])
    monkeypatch.setitem(sys.modules, "webview", fake_webview)

    yield launcher, editor_state, destroyed

    launcher._force_close[0] = False
    launcher._close_confirming[0] = False


def test_has_unsaved_assets_false_when_clean(launcher):
    launcher_mod, _, _ = launcher
    assert launcher_mod.JsApi().has_unsaved_assets() == {"unsaved": False}


def test_has_unsaved_assets_true_when_dirty(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    assert launcher_mod.JsApi().has_unsaved_assets() == {"unsaved": True}


def test_has_unsaved_assets_swallows_errors(launcher, monkeypatch):
    """状态查询本身异常时不得阻断退出流程：返回 unsaved=False 并带 error。"""
    launcher_mod, editor_state, _ = launcher

    def boom():
        raise RuntimeError("state unavailable")

    monkeypatch.setattr(editor_state, "has_any_dirty", boom)
    out = launcher_mod.JsApi().has_unsaved_assets()
    assert out["unsaved"] is False
    assert "state unavailable" in out["error"]


def test_confirm_exit_sets_flag_and_returns_without_destroying(launcher, monkeypatch):
    """返回瞬间只置标志，绝不在 bridge 调用线程内销毁窗口。"""
    launcher_mod, _, destroyed = launcher
    assert launcher_mod._force_close[0] is False
    # 打桩：让兜底线程在测试内快速走完，避免真实 os._exit 杀掉 pytest
    monkeypatch.setattr(launcher_mod, "_QUIT_DESTROY_GRACE", 0.02)
    monkeypatch.setattr(launcher_mod, "_QUIT_HARD_EXIT_TIMEOUT", 0.02)
    exited = []
    monkeypatch.setattr(launcher_mod.os, "_exit", lambda code=0: exited.append(code))

    out = launcher_mod.JsApi().confirm_exit()
    assert out == {"ok": True}
    assert launcher_mod._force_close[0] is True           # closing 拦截将被跳过
    assert destroyed == []                                # 返回瞬间尚未销毁
    deadline = time.time() + 2.0
    while len(destroyed) < 1 and time.time() < deadline:
        time.sleep(0.01)
    while not exited and time.time() < deadline:
        time.sleep(0.01)
    assert destroyed == [1]                               # 宽限后由后台线程销毁
    assert exited == [0]                                  # 并走到硬退出兜底


def test_confirm_exit_destroy_runs_on_daemon_thread_after_grace(launcher, monkeypatch):
    launcher_mod, _, _ = launcher
    monkeypatch.setattr(launcher_mod, "_QUIT_DESTROY_GRACE", 0.05)
    monkeypatch.setattr(launcher_mod, "_QUIT_HARD_EXIT_TIMEOUT", 0.05)
    info = {}
    done = threading.Event()
    exited = threading.Event()
    monkeypatch.setattr(launcher_mod.os, "_exit", lambda code=0: exited.set())

    class Win:
        def destroy(self):
            info["ident"] = threading.get_ident()
            info["daemon"] = threading.current_thread().daemon
            done.set()

    sys.modules["webview"].windows = [Win()]
    launcher_mod.JsApi().confirm_exit()
    assert done.wait(2.0) is True
    assert info["ident"] != threading.get_ident()        # destroy 不在调用线程
    assert info["daemon"] is True                         # 兜底线程为守护线程
    assert exited.wait(2.0) is True                       # 等线程走完，避免泄漏真实 os._exit


def test_do_force_quit_orders_sleep_destroy_sleep_exit(launcher, monkeypatch):
    """宽限睡眠 → destroy → 超时睡眠 → 硬退出，顺序固定。"""
    launcher_mod, _, _ = launcher
    events = []
    monkeypatch.setattr(launcher_mod.time, "sleep",
                        lambda s: events.append(("sleep", s)))
    monkeypatch.setattr(launcher_mod.os, "_exit",
                        lambda code=0: events.append(("exit", code)))
    win = types.SimpleNamespace(
        destroy=lambda: events.append(("destroy", None)))

    launcher_mod._do_force_quit(win)
    assert events == [
        ("sleep", launcher_mod._QUIT_DESTROY_GRACE),
        ("destroy", None),
        ("sleep", launcher_mod._QUIT_HARD_EXIT_TIMEOUT),
        ("exit", 0),
    ]


def test_do_force_quit_destroy_failure_still_hard_exits(launcher, monkeypatch):
    """destroy 本身异常也必须走到 os._exit，不能让退出流程挂死。"""
    launcher_mod, _, _ = launcher
    calls = []
    monkeypatch.setattr(launcher_mod.time, "sleep", lambda s: calls.append("sleep"))
    monkeypatch.setattr(launcher_mod.os, "_exit",
                        lambda code=0: calls.append(("exit", code)))

    class Boom:
        def destroy(self):
            raise RuntimeError("close failed")

    launcher_mod._do_force_quit(Boom())
    assert calls == ["sleep", "sleep", ("exit", 0)]


def test_confirm_exit_without_window_hard_exits(launcher, monkeypatch):
    """无窗口可销毁时（理论边界）直接硬退出，同样置标志。"""
    launcher_mod, _, _ = launcher
    exited = []
    monkeypatch.setattr(launcher_mod.os, "_exit", lambda code=0: exited.append(code))
    sys.modules["webview"].windows = []

    out = launcher_mod.JsApi().confirm_exit()
    assert out == {"ok": True}
    assert launcher_mod._force_close[0] is True
    assert exited == [0]


def test_cancel_exit_clears_confirming_flag(launcher):
    launcher_mod, _, _ = launcher
    launcher_mod._close_confirming[0] = True

    out = launcher_mod.JsApi().cancel_exit()
    assert out == {"ok": True}
    assert launcher_mod._close_confirming[0] is False      # 下次关闭可再次拦截


# ---------------------------------------------------------------- closing 拦截

class _FakeCloseWindow:
    """记录 evaluate_js 调用与其所在线程的假窗口。"""

    def __init__(self):
        self.called = threading.Event()
        self.scripts = []
        self.thread_idents = []

    def evaluate_js(self, script):
        self.scripts.append(script)
        self.thread_idents.append(threading.get_ident())
        self.called.set()


def test_closing_blocked_and_js_fired_from_background_thread(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    fake_win = _FakeCloseWindow()
    on_closing = launcher_mod._make_on_closing(fake_win)
    main_ident = threading.get_ident()

    # closing 回调必须立即返回 False（不阻塞主线程），JS 唤起在后台线程进行
    assert on_closing() is False
    assert launcher_mod._close_confirming[0] is True
    assert fake_win.called.wait(2.0) is True
    assert "__onAppCloseRequest" in fake_win.scripts[0]
    assert fake_win.thread_idents[0] != main_ident         # 非 closing 所在线程 → 不会自锁


def test_closing_reentry_while_confirming_fires_js_once(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")

    # 第一次唤起先挂起不完成，模拟确认框展示中
    entered = threading.Event()
    release = threading.Event()

    class HangingWindow:
        def __init__(self):
            self.count = 0

        def evaluate_js(self, script):
            self.count += 1
            entered.set()
            release.wait(2.0)

    hanging = HangingWindow()
    on_closing = launcher_mod._make_on_closing(hanging)

    assert on_closing() is False
    assert entered.wait(2.0)
    # 用户不处理弹框又点关闭：仍然拦截，但不重复唤起
    assert on_closing() is False
    release.set()
    time.sleep(0.15)
    assert hanging.count == 1


def test_closing_allowed_without_unsaved(launcher):
    launcher_mod, _, _ = launcher

    class Win:  # save_window_state 读不到属性也不影响（异常被吞）
        pass

    on_closing = launcher_mod._make_on_closing(Win())
    assert on_closing() is True
    assert launcher_mod._close_confirming[0] is False


def test_closing_allowed_after_force_close(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    launcher_mod._force_close[0] = True

    class Win:
        pass

    on_closing = launcher_mod._make_on_closing(Win())
    assert on_closing() is True                           # 已确认退出：不再拦截


def test_fire_close_confirm_failure_resets_flag(launcher):
    launcher_mod, _, _ = launcher
    launcher_mod._close_confirming[0] = True

    class BoomWindow:
        def evaluate_js(self, script):
            raise RuntimeError("webkit gone")

    launcher_mod._fire_close_confirm(BoomWindow())
    assert launcher_mod._close_confirming[0] is False     # 唤起失败：允许下次重试


# ---------------------------------------------------------------- Cmd+Q 拦截
# applicationShouldTerminate: 不经过 closing 事件（pywebview 原生实现直接返回
# YES），_patch_should_terminate 打补丁后必须与关闭拦截同样被未保存确认框拦下。

class _FakeCocoa:
    """模拟 webview.platforms.cocoa 的最小结构。"""

    class BrowserView:
        instances = {}

        class AppDelegate:
            pass


def _make_terminate_handler(launcher_mod, win, cocoa):
    launcher_mod._patch_should_terminate(win, cocoa_mod=cocoa)
    return cocoa.BrowserView.AppDelegate.applicationShouldTerminate_


@requires_macos
def test_cmdq_blocked_by_unsaved_and_js_fired(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    inst = types.SimpleNamespace(closing=threading.Event())
    cocoa = _FakeCocoa()
    cocoa.BrowserView.instances = {"w1": inst}
    fake_win = _FakeCloseWindow()
    handler = _make_terminate_handler(launcher_mod, fake_win, cocoa)

    assert handler(object(), object()) is False           # 取消本次退出
    assert launcher_mod._close_confirming[0] is True
    assert inst.closing.is_set() is False                 # 未放行：不得标记 closing
    assert fake_win.called.wait(2.0) is True              # 后台线程唤起前端确认框
    assert "__onAppCloseRequest" in fake_win.scripts[0]


@requires_macos
def test_cmdq_reentry_while_confirming_fires_js_once(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    cocoa = _FakeCocoa()

    entered = threading.Event()
    release = threading.Event()

    class HangingWindow:
        def __init__(self):
            self.count = 0

        def evaluate_js(self, script):
            self.count += 1
            entered.set()
            release.wait(2.0)

    hanging = HangingWindow()
    handler = _make_terminate_handler(launcher_mod, hanging, cocoa)

    assert handler(object(), object()) is False
    assert entered.wait(2.0)
    # 弹框展示中再次 Cmd+Q：仍拦截，不重复唤起
    assert handler(object(), object()) is False
    release.set()
    time.sleep(0.15)
    assert hanging.count == 1


@requires_macos
def test_cmdq_allowed_without_unsaved(launcher, monkeypatch):
    launcher_mod, _, _ = launcher
    saved = []
    monkeypatch.setattr(launcher_mod, "save_window_state",
                        lambda w: saved.append(w))
    inst = types.SimpleNamespace(closing=threading.Event())
    cocoa = _FakeCocoa()
    cocoa.BrowserView.instances = {"w1": inst}
    handler = _make_terminate_handler(launcher_mod, object(), cocoa)

    assert handler(object(), object()) is True
    assert len(saved) == 1                                # 放行前保存窗口位置
    assert inst.closing.is_set() is True                  # 保持 pywebview 原行为
    assert launcher_mod._close_confirming[0] is False


@requires_macos
def test_cmdq_allowed_after_force_close(launcher, tmp_path):
    launcher_mod, editor_state, _ = launcher
    editor_state.EditorState.mark_dirty("s1", "a.md", "改", tmp_path / "a.md")
    launcher_mod._force_close[0] = True
    inst = types.SimpleNamespace(closing=threading.Event())
    cocoa = _FakeCocoa()
    cocoa.BrowserView.instances = {"w1": inst}
    handler = _make_terminate_handler(launcher_mod, object(), cocoa)

    assert handler(object(), object()) is True            # 已确认退出：不再拦截
    assert inst.closing.is_set() is True
