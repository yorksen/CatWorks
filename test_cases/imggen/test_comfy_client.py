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
"""ComfyUI 协议适配测试（specs/done/ComfyUI 生图接入.md §4~§7）。"""

import time
from pathlib import Path

import pytest

from sources.imggen import comfy_client as cc
from sources.imggen.comfy_client import ComfyError


def _template(**extra):
    graph = {
        "23:24": {"class_type": "PrimitiveStringMultiline",
                  "inputs": {"value": "{{PROMPT}}"}},
        "23:7": {"class_type": "KSampler",
                 "inputs": {"seed": "{{SEED}}", "positive": ["23:24", 0]}},
        "23:5": {"class_type": "Cond",
                 "inputs": {"width": "{{WIDTH}}", "height": "{{HEIGHT}}"}},
        "29": {"class_type": "ImageScale",
               "inputs": {"width": "{{OUT_WIDTH}}", "height": "{{OUT_HEIGHT}}"}},
    }
    tpl = {"id": "t", "name": "t", "media": "image", "task": "t2i",
           "defaults": {"WIDTH": 1024, "HEIGHT": 1024,
                        "OUT_WIDTH": 512, "OUT_HEIGHT": 512},
           "limits": {"min_pixels": 1_000_000, "max_pixels": 16_777_216,
                      "min_side": 512, "max_side": 4096, "step": 16},
           "graph": graph}
    tpl.update(extra)
    return tpl


def _edit_template(reference):
    graph = {
        "43": {"class_type": "PrimitiveStringMultiline",
               "inputs": {"value": "{{PROMPT}}"}},
        "45": {"class_type": "LoadImage", "inputs": {"image": "raw.png"}},
        "56": {"class_type": "ImageScale", "inputs": {"image": ["45", 0]}},
        "48": {"class_type": "ImageScale", "inputs": {"image": ["56", 0]}},
        "32": {"class_type": "Cond",
               "inputs": {"images.image_1": ["48", 0]}},
        "34": {"class_type": "Text",
               "inputs": {"images.image1": ["48", 0]}},
    }
    return {"id": "e", "name": "e", "media": "image", "task": "i2i",
            "defaults": {}, "limits": {}, "reference": reference, "graph": graph}


# ---- 地址与连通性 ----

def test_base_url_normalizes_and_validates():
    assert cc._base_url(" http://127.0.0.1:8188/ ") == "http://127.0.0.1:8188"
    with pytest.raises(ComfyError):
        cc._base_url("127.0.0.1:8188")


def test_test_connection_ok_and_fail(monkeypatch):
    class Resp:
        status_code = 200

    monkeypatch.setattr(cc, "_request", lambda *a, **k: Resp())
    assert cc.test_connection("http://x:8188")[0] is True

    def boom(*a, **k):
        raise cc.ComfyError("无法连接 ComfyUI（http://x:8188）")
    monkeypatch.setattr(cc, "_request", boom)
    ok, msg = cc.test_connection("http://x:8188")
    assert ok is False and "无法连接" in msg


# ---- 参考图能力 ----

def test_reference_capacity_explicit_and_fallback():
    assert cc.reference_capacity(_edit_template({"max": 6}))[0] == 6
    limit, err = cc.reference_capacity(_edit_template(None))
    assert limit == 0 and "不支持参考图" in err
    # 未声明 reference：按 graph 已连接槽位数量回退
    tpl = _edit_template({"max": 3})
    tpl.pop("reference")
    assert cc.reference_capacity(tpl)[0] == 1


# ---- 尺寸 ----

def test_size_defaults_when_empty():
    values = cc._resolve_size_values(_template(), "")
    assert values == {"{{WIDTH}}": 1024, "{{HEIGHT}}": 1024,
                      "{{OUT_WIDTH}}": 512, "{{OUT_HEIGHT}}": 512}


def test_size_aligns_and_overrides_output():
    values = cc._resolve_size_values(_template(), "1000x1000")
    assert values["{{WIDTH}}"] == 1008
    assert values["{{OUT_WIDTH}}"] == 1008


@pytest.mark.parametrize("size,fragment", [
    ("600x600", "至少"),
    ("abc", "尺寸"),
])
def test_size_limits_and_invalid(size, fragment):
    with pytest.raises(ComfyError) as ei:
        cc._resolve_size_values(_template(), size)
    assert fragment in str(ei.value)


def test_size_max_pixels_protection():
    tpl = _template()
    tpl["limits"]["max_pixels"] = 1_500_000
    with pytest.raises(ComfyError) as ei:
        cc._resolve_size_values(tpl, "2048x2048")
    assert "上限" in str(ei.value)


def test_missing_defaults_raises():
    tpl = _template()
    tpl["defaults"] = {}
    with pytest.raises(ComfyError) as ei:
        cc._resolve_size_values(tpl, "")
    assert "默认尺寸" in str(ei.value)


# ---- 占位符与参考图分支 ----

def test_substitute_only_exact_matches():
    values = {"{{PROMPT}}": "猫", "{{SEED}}": 7}
    node = {"a": "{{PROMPT}}", "b": "前缀{{PROMPT}}", "c": ["{{SEED}}"]}
    out = cc._substitute(node, values)
    assert out == {"a": "猫", "b": "前缀{{PROMPT}}", "c": [7]}


def test_branch_clone_pe_on_wires_text_node():
    tpl = _edit_template({"max": 16, "conditioning_node": "32",
                          "input_prefix": "images.image_",
                          "branch": {"load": "45", "chain": ["56", "48"]},
                          "text_node": "34", "text_prefix": "images.image"})
    graph = tpl["graph"]
    cc._apply_references(graph, tpl, ["a.png", "b.png"], True)
    assert graph["45"]["inputs"]["image"] == "a.png"
    assert graph["ref_2_load"]["inputs"]["image"] == "b.png"
    assert graph["ref_2_resize1"]["inputs"]["image"] == ["ref_2_load", 0]
    assert graph["ref_2_resize2"]["inputs"]["image"] == ["ref_2_resize1", 0]
    assert graph["32"]["inputs"]["images.image_2"] == ["ref_2_resize2", 0]
    assert graph["34"]["inputs"]["images.image2"] == ["ref_2_resize2", 0]


def test_branch_clone_pe_off_skips_text_node():
    tpl = _edit_template({"max": 16, "conditioning_node": "32",
                          "input_prefix": "images.image_",
                          "branch": {"load": "45", "chain": ["56", "48"]},
                          "text_node": "34", "text_prefix": "images.image"})
    graph = tpl["graph"]
    cc._apply_references(graph, tpl, ["a.png", "b.png"], False)
    assert "images.image2" not in graph["34"]["inputs"]
    assert graph["32"]["inputs"]["images.image_2"] == ["ref_2_resize2", 0]


def test_undeclared_reference_substitutes_placeholders():
    tpl = {"graph": {"45": {"inputs": {"image": "{{IMAGE_1}}"}},
                     "46": {"inputs": {"image": "{{IMAGE_2}}"}}}}
    cc._apply_references(tpl["graph"], tpl, ["a.png", "b.png"], False)
    assert tpl["graph"]["45"]["inputs"]["image"] == "a.png"
    assert tpl["graph"]["46"]["inputs"]["image"] == "b.png"


# ---- 错误解析 ----

def test_node_errors_message():
    payload = {"node_errors": {"23:7": {"errors": [{"message": "seed 非法"}]}}}
    assert "节点 23:7" in cc._node_errors(payload)
    assert cc._node_errors({}) == ""
    # details 里的具体输入名必须带出来，否则「Required input is missing」无法定位缺哪个输入
    payload = {"node_errors": {"76": {"errors": [{
        "type": "required_input_missing",
        "message": "Required input is missing",
        "details": "format.codec.encoding.crf",
    }]}}}
    text = cc._node_errors(payload)
    assert "节点 76" in text and "format.codec.encoding.crf" in text


# ---- 完整调用流程 ----

def test_generate_images_flow(monkeypatch):
    tpl = _template()
    seen = {}

    monkeypatch.setattr(cc, "_upload_image", lambda base, path: "up.png")
    monkeypatch.setattr(cc, "_ProgressReporter",
                        lambda cb: type("P", (), {
                            "emit": staticmethod(lambda **kw: cb(kw)),
                            "run": lambda self, *a: None,
                        })())
    monkeypatch.setattr(cc, "_submit",
                        lambda base, graph, cid: seen.setdefault("graph", graph) and "pid")
    monkeypatch.setattr(cc, "_poll",
                        lambda base, pid, deadline, on_tick=None,
                        cancel_token=None: {"outputs": {}})
    monkeypatch.setattr(cc, "_poll_fallback_running", lambda *a, **k: None)
    monkeypatch.setattr(cc, "_download_outputs",
                        lambda base, entry, timeout: [{"bytes": b"x"}])
    events = []
    out = cc.generate_images("一只猫", base_url="http://x:8188", template=tpl,
                             size="", on_progress=events.append)
    assert out == [{"bytes": b"x"}]
    graph = seen["graph"]
    assert graph["23:24"]["inputs"]["value"] == "一只猫"
    assert isinstance(graph["23:7"]["inputs"]["seed"], int)
    assert events[0]["stage"] == "queued"
    assert events[-1] == {"stage": "done", "percent": 100}


def test_generate_images_rejects_too_many_refs(monkeypatch):
    tpl = _edit_template({"max": 1})
    with pytest.raises(ComfyError) as ei:
        cc.generate_images("x", base_url="http://x:8188", template=tpl,
                           references=["a", "b"])
    assert "最多支持 1 张" in str(ei.value)


def test_generate_images_explicit_null_reference(monkeypatch):
    with pytest.raises(ComfyError) as ei:
        cc.generate_images("x", base_url="http://x:8188",
                           template=_edit_template(None), references=["a"])
    assert "不支持参考图" in str(ei.value)


def test_ws_reporter_parses_progress_events(monkeypatch):
    import json
    import sys
    import types

    messages = [
        {"type": "execution_start", "data": {"prompt_id": "pid"}},
        {"type": "progress", "data": {"prompt_id": "pid", "value": 5, "max": 10}},
        {"type": "executing", "data": {"prompt_id": "pid", "node": None}},
    ]

    class TimeoutExc(Exception):
        pass

    class FakeWS:
        def settimeout(self, t):
            pass

        def recv(self):
            if messages:
                return json.dumps(messages.pop(0))
            raise TimeoutExc()

        def close(self):
            pass

    fake = types.SimpleNamespace(
        create_connection=lambda url, timeout=5: FakeWS(),
        WebSocketTimeoutException=TimeoutExc,
    )
    monkeypatch.setitem(sys.modules, "websocket", fake)
    events = []
    reporter = cc._ProgressReporter(events.append)
    reporter.run("http://x:8188", "cid", "pid", __import__("threading").Event())
    percents = [e.get("percent") for e in events if "percent" in e]
    assert 50 in percents
    assert percents[-1] == 100


def test_poll_timeout_without_request(monkeypatch):
    called = {"request": 0, "terminate": 0}
    monkeypatch.setattr(cc, "_request", lambda *a, **k: called.__setitem__("request", 1))
    monkeypatch.setattr(cc, "_terminate_prompt",
                        lambda *a, **k: called.__setitem__("terminate", 1))
    with pytest.raises(ComfyError) as ei:
        cc._poll("http://x:8188", "pid", time.monotonic() - 1)
    assert "超时" in str(ei.value)
    assert called["request"] == 0
    assert called["terminate"] == 1  # 超时必须尝试终止远程任务


def _queue_response(items_running=(), items_pending=()):
    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"queue_running": list(items_running),
                    "queue_pending": list(items_pending)}
    return _Resp()


def test_terminate_prompt_deletes_pending(monkeypatch):
    """排队中的超时任务：从 /queue 删除，不发送 interrupt。"""
    calls = []
    monkeypatch.setattr(cc, "_request", lambda m, url, **k: (
        calls.append((m, url, k.get("json")))
        or _queue_response(items_pending=[[1, "pid", {}, {}, []]])))
    interrupted = []
    monkeypatch.setattr(cc, "interrupt", lambda *a, **k: interrupted.append(a))
    cc._terminate_prompt("http://x:8188", "pid")
    assert calls[1][0] == "POST" and calls[1][1].endswith("/queue")
    assert calls[1][2] == {"delete": ["pid"]}
    assert interrupted == []


def test_terminate_prompt_interrupts_running(monkeypatch):
    """运行中的超时任务：确认命中后调用 interrupt。"""
    monkeypatch.setattr(cc, "_request", lambda *a, **k: _queue_response(
        items_running=[[3, "pid", {}, {}, []]]))
    interrupted = []
    monkeypatch.setattr(cc, "interrupt", lambda *a, **k: interrupted.append(a))
    cc._terminate_prompt("http://x:8188", "pid")
    assert len(interrupted) == 1


def test_terminate_prompt_ignores_finished_or_foreign(monkeypatch):
    """不在队列（已结束）或不是本任务时，不删除也不中断。"""
    calls = []
    monkeypatch.setattr(cc, "_request", lambda m, url, **k: (
        calls.append((m, url)) or _queue_response(
            items_running=[[1, "other", {}, {}, []]])))
    interrupted = []
    monkeypatch.setattr(cc, "interrupt", lambda *a, **k: interrupted.append(a))
    cc._terminate_prompt("http://x:8188", "pid")
    assert len(calls) == 1  # 只有 GET /queue
    assert interrupted == []


def _png(width, height):
    import struct
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + ihdr
            + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def test_download_outputs_builds_view_urls(monkeypatch):
    def fake_download(url, timeout=None):
        assert "/view?" in url and "filename=a.png" in url
        return _png(32, 16), "png"

    monkeypatch.setattr(cc.image_io, "download_image", fake_download)
    entry = {"outputs": {"9": {"images": [
        {"filename": "a.png", "subfolder": "s", "type": "output"}]}}}
    out = cc._download_outputs("http://x:8188", entry, 300)
    assert out[0]["width"] == 32 and out[0]["height"] == 16
    assert out[0]["kind"] == "png"


def test_download_outputs_empty_raises():
    with pytest.raises(ComfyError) as ei:
        cc._download_outputs("http://x:8188", {"outputs": {}}, 300)
    assert "未返回图片" in str(ei.value)


# ---- 进度兜底：WS 漏事件时轮询把「排队」切到「生成中」----

class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def test_notify_running_emits_sampling_once():
    """notify_running 仅首次把 stage 切到 sampling 并标记 started，重复调用不再 emit。"""
    events = []
    reporter = cc._ProgressReporter(events.append)
    assert reporter.started is False
    reporter.notify_running()
    reporter.notify_running()
    assert reporter.started is True
    stages = [e.get("stage") for e in events]
    assert stages.count("sampling") == 1


def test_is_prompt_running_parses_queue(monkeypatch):
    """_is_prompt_running 只看 queue_running，命中返回 True，未命中/异常返回 False。"""
    monkeypatch.setattr(cc, "_request", lambda *a, **k: _FakeResp(
        200, {"queue_running": [["pid-1", {}]], "queue_pending": [["pid-2", {}]]}))
    assert cc._is_prompt_running("http://x:8188", "pid-1") is True
    assert cc._is_prompt_running("http://x:8188", "pid-2") is False  # pending 不算运行中
    assert cc._is_prompt_running("http://x:8188", "pid-x") is False

    monkeypatch.setattr(cc, "_request", lambda *a, **k: (_ for _ in ()).throw(Exception("x")))
    assert cc._is_prompt_running("http://x:8188", "pid-1") is False


def test_poll_fallback_only_when_not_started(monkeypatch):
    """未 started 且任务在运行 → 触发 notify_running；已 started 则不查队列。"""
    calls = {"queue": 0, "notify": 0}
    monkeypatch.setattr(cc, "_is_prompt_running",
                        lambda *a: calls.__setitem__("queue", calls["queue"] + 1) or True)
    # emit 把字段字典作为单个位置参数传给回调（与生产 lambda p: ... 一致）
    reporter = cc._ProgressReporter(lambda p: calls.__setitem__("notify", calls["notify"] + 1))
    cc._poll_fallback_running("http://x:8188", "pid", reporter)
    assert calls["queue"] == 1 and calls["notify"] == 1
    # 已 started 后不再查队列
    cc._poll_fallback_running("http://x:8188", "pid", reporter)
    assert calls["queue"] == 1  # 未再次查询


def test_poll_invokes_on_tick(monkeypatch):
    """_poll 每轮调用 on_tick（吞异常），不影响主流程。"""
    ticks = {"n": 0}

    def on_tick():
        ticks["n"] += 1
        if ticks["n"] >= 2:
            raise RuntimeError("boom")  # 异常应被吞掉

    monkeypatch.setattr(cc, "_request",
                        lambda *a, **k: _FakeResp(200, {"pid": {"outputs": {"x": {}}}}))
    cc._poll("http://x:8188", "pid", time.monotonic() + 5, on_tick=on_tick)
    assert ticks["n"] >= 1


def test_generate_images_connects_ws_before_submit(monkeypatch):
    """修复竞态：generate_images 必须先建立 WS 再提交，避免 execution_start 被遗漏。"""
    tpl = _template()
    order = []
    monkeypatch.setattr(cc, "_connect_ws",
                        lambda base, cid: order.append("connect") or None)
    monkeypatch.setattr(cc, "_submit",
                        lambda base, graph, cid: order.append("submit") or "pid")
    monkeypatch.setattr(cc, "_ProgressReporter",
                        lambda cb: type("P", (), {
                            "started": False,
                            "emit": staticmethod(lambda **kw: None),
                            "run": lambda self, *a: None,
                        })())
    monkeypatch.setattr(cc, "_poll",
                        lambda base, pid, deadline, on_tick=None,
                        cancel_token=None: {"outputs": {}})
    monkeypatch.setattr(cc, "_download_outputs",
                        lambda base, entry, timeout: [{"bytes": b"x"}])
    cc.generate_images("cat", base_url="http://x:8188", template=tpl, size="")
    assert order == ["connect", "submit"]


# ---- 任务取消（删除气泡 / 停止本轮联动）----

def test_interrupt_posts_to_interrupt_endpoint(monkeypatch):
    """interrupt 向 ComfyUI 发 POST /interrupt，携带 client_id；异常静默。"""
    calls = []

    def fake_request(method, url, **kw):
        calls.append((method, url, kw.get("json")))
        return type("R", (), {"status_code": 200})()

    monkeypatch.setattr(cc, "_request", fake_request)
    cc.interrupt("http://x:8188", "client-1")
    assert calls[0][0] == "POST"
    assert calls[0][1] == "http://x:8188/interrupt"
    assert calls[0][2] == {"client_id": "client-1"}
    # 无 client_id 时 body 为空 dict
    calls.clear()
    cc.interrupt("http://x:8188")
    assert calls[0][2] == {}

    def boom(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr(cc, "_request", boom)
    cc.interrupt("http://x:8188", "c")  # 不得抛出（取消路径幂等静默）


def test_poll_raises_when_cancelled():
    """cancel_token 置位时 _poll 立即抛 ComfyError，不等超时也不查 history。"""
    import threading

    tok = threading.Event()
    tok.set()
    with pytest.raises(ComfyError) as ei:
        cc._poll("http://x:8188", "pid", time.monotonic() + 30, cancel_token=tok)
    assert "已取消" in str(ei.value)


def test_generate_images_cancel_wires_interrupt_and_unregisters(monkeypatch):
    """外部取消会话时，on_cancel 调 interrupt(client_id)，且结束后注册表无残留。"""
    tpl = _template()
    captured = {"calls": []}
    monkeypatch.setattr(cc, "interrupt",
                        lambda base, cid: captured["calls"].append((base, cid)))
    monkeypatch.setattr(cc, "_upload_image", lambda base, path: "up.png")
    monkeypatch.setattr(cc, "_ProgressReporter",
                        lambda cb: type("P", (), {
                            "emit": staticmethod(lambda **kw: None),
                            "run": lambda self, *a: None,
                        })())
    monkeypatch.setattr(cc, "_connect_ws", lambda base, cid: None)
    monkeypatch.setattr(cc, "_submit", lambda base, graph, cid: "pid")

    def fake_poll(base, pid, deadline, on_tick=None, cancel_token=None):
        # 模拟轮询间隙收到外部取消：置位 token 并触发注册表 cancel → 调 interrupt
        cc._media_cancel.cancel("sComfy")
        return {"outputs": {}}

    monkeypatch.setattr(cc, "_poll", fake_poll)
    monkeypatch.setattr(cc, "_poll_fallback_running", lambda *a, **k: None)
    monkeypatch.setattr(cc, "_download_outputs",
                        lambda base, entry, timeout: [{"bytes": b"x"}])
    cc._media_cancel.cancel("sComfy")  # 清场
    cc.generate_images("cat", base_url="http://x:8188", template=tpl,
                       sid="sComfy", size="")
    # on_cancel 回调确实调用了 interrupt，且 client_id 非空
    assert captured["calls"]
    assert captured["calls"][0][0] == "http://x:8188"
    assert captured["calls"][0][1]
    # 任务结束（含被取消路径）后注册表注销，不残留
    assert cc._media_cancel.active("sComfy") == []
