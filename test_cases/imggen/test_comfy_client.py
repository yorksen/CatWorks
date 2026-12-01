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
    monkeypatch.setattr(cc, "_poll", lambda base, pid, deadline: {"outputs": {}})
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
    called = {"n": 0}
    monkeypatch.setattr(cc, "_request", lambda *a, **k: called.__setitem__("n", 1))
    with pytest.raises(ComfyError) as ei:
        cc._poll("http://x:8188", "pid", time.monotonic() - 1)
    assert "超时" in str(ei.value)
    assert called["n"] == 0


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
