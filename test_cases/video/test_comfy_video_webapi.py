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
"""视频 ComfyUI 模板接口测试（sources/webui/api_config.py）。

覆盖 AC-40 的「视频与图片待转换缓存互相隔离」以及视频路由的媒体守卫。
"""

import json

import pytest

from sources.webui.api_config import ConfigApiMixin, _COMFY_CONVERT_PENDING

_IMAGE_GRAPH = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "cat"}}}
_VIDEO_GRAPH = {
    "1": {"class_type": "MiniMaxH3ImageToVideo",
          "inputs": {"length": 124, "prompt": "hi"}},
    "2": {"class_type": "SaveVideo", "inputs": {"video": ["1", 0]}},
}


class _Handler(ConfigApiMixin):
    def __init__(self):
        self.sent = []

    def _send_json(self, data, code=200):
        self.sent.append((code, data))

    def post(self, path, payload=None):
        body = json.dumps(payload or {}).encode("utf-8")
        assert self._route_post_config(path, body) is True
        return self.sent[-1]


@pytest.fixture(autouse=True)
def _clean_pending():
    for bucket in _COMFY_CONVERT_PENDING.values():
        bucket.clear()
    yield
    for bucket in _COMFY_CONVERT_PENDING.values():
        bucket.clear()


def test_convert_cache_isolated_by_media():
    h = _Handler()
    code, _ = h.post("/api/image/comfy_convert/upload",
                     {"filename": "img.json", "data": _IMAGE_GRAPH})
    assert code == 200
    code, _ = h.post("/api/video/comfy_convert/upload",
                     {"filename": "vid.json", "data": _VIDEO_GRAPH})
    assert code == 200

    code, body = h.post("/api/image/comfy_convert/export", {"task": "t2i"})
    assert code == 200 and body["template"]["media"] == "image"
    code, body = h.post("/api/video/comfy_convert/export", {"task": "t2v"})
    assert code == 200 and body["template"]["media"] == "video"
    assert body["template"]["task"] == "t2v"

    # 清空视频只影响视频缓存，图片缓存仍可导出
    code, _ = h.post("/api/video/comfy_convert/clear")
    assert code == 200
    code, _ = h.post("/api/video/comfy_convert/export", {"task": "t2v"})
    assert code == 400
    code, body = h.post("/api/image/comfy_convert/export", {"task": "t2i"})
    assert code == 200 and body["template"]["media"] == "image"


_UPSCALE_GRAPH = {
    "1": {"class_type": "LoadVideo", "inputs": {"file": "a.mp4"}},
    "2": {"class_type": "SaveVideo", "inputs": {"video": ["1", 0]}},
}


def test_video_export_upscale_task():
    """AC-33：超分工作流可选中 upscale 导出，且带完整 upscale 元数据。"""
    h = _Handler()
    code, _ = h.post("/api/video/comfy_convert/upload",
                     {"filename": "up.json", "data": _UPSCALE_GRAPH})
    assert code == 200
    code, body = h.post("/api/video/comfy_convert/export", {"task": "upscale"})
    assert code == 200
    assert body["template"]["task"] == "upscale"
    assert body["template"]["upscale"]["targets"] == ["720P", "1080P"]


def test_video_export_upscale_rejects_generate_graph():
    """AC-33：把生成工作流导成超分模板会被拒绝，避免产出无法使用的模板。"""
    h = _Handler()
    h.post("/api/video/comfy_convert/upload",
           {"filename": "v.json", "data": _VIDEO_GRAPH})
    code, body = h.post("/api/video/comfy_convert/export", {"task": "upscale"})
    assert code == 400 and "LoadVideo" in body["message"]


def test_video_import_requires_video_media():
    h = _Handler()
    code, body = h.post("/api/video/comfy_templates/import",
                        {"name": "图片模板", "media": "image", "task": "t2i",
                         "graph": _IMAGE_GRAPH})
    assert code == 400 and "video" in body["message"]


def test_comfy_templates_list_filtered_by_media(monkeypatch):
    """AC-43：图片模板管理只列图像模板、视频模板管理只列视频模板，两端互不混入。"""
    from sources.imggen import comfy_templates as ct
    fake = [
        {"id": "img", "name": "图", "media": "image", "task": "t2i",
         "source": "builtin", "file": "img.json"},
        {"id": "vid", "name": "视", "media": "video", "task": "t2v",
         "source": "builtin", "file": "vid.json"},
    ]
    last = {}

    def fake_list(media=None, task=None):
        last["media"] = media
        last["task"] = task
        return [t for t in fake
                if (not media or t["media"] == media)
                and (not task or t["task"] == task)]

    monkeypatch.setattr(ct, "list_templates", fake_list)
    monkeypatch.setattr(ct, "ensure_builtin_templates", lambda: True)

    h = _Handler()
    h.path = "/api/image/comfy_templates"
    assert h._route_get_config("/api/image/comfy_templates") is True
    _, body = h.sent[-1]
    assert last["media"] == "image"
    assert [t["id"] for t in body["templates"]] == ["img"]

    h2 = _Handler()
    h2.path = "/api/video/comfy_templates"
    assert h2._route_get_config("/api/video/comfy_templates") is True
    _, body2 = h2.sent[-1]
    assert last["media"] == "video"
    assert [t["id"] for t in body2["templates"]] == ["vid"]


def test_comfy_template_weights_api_and_media_isolation(tmp_path, monkeypatch):
    from sources.imggen import comfy_templates as ct

    templates = {
        "image_demo": {
            "id": "image_demo", "name": "图片模版", "media": "image",
            "graph": {"1": {"class_type": "VAELoader", "inputs": {"vae_name": "image.safetensors"}}},
        },
        "video_demo": {
            "id": "video_demo", "name": "视频模版", "media": "video",
            "graph": {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "video.safetensors"}}},
        },
    }
    monkeypatch.setattr(ct, "get_template", lambda tid: templates.get(tid))
    monkeypatch.setattr(ct, "USER_DIR", tmp_path)

    image = _Handler()
    image.path = "/api/image/comfy_template_weights?id=image_demo"
    assert image._route_get_config("/api/image/comfy_template_weights") is True
    code, body = image.sent[-1]
    assert code == 200
    assert body["template_name"] == "图片模版"
    assert body["weights"] == [{
        "filename": "image.safetensors", "install_path": "ComfyUI/models/vae/",
    }]

    video = _Handler()
    video.path = "/api/video/comfy_template_weights?id=video_demo"
    assert video._route_get_config("/api/video/comfy_template_weights") is True
    code, body = video.sent[-1]
    assert code == 200
    assert body["weights"] == [{
        "filename": "video.safetensors", "install_path": "ComfyUI/models/diffusion_models/",
    }]
    assert (tmp_path / ".weights" / "image_demo.json").is_file()
    assert (tmp_path / ".weights" / "video_demo.json").is_file()

    wrong_media = _Handler()
    wrong_media.path = "/api/video/comfy_template_weights?id=image_demo"
    assert wrong_media._route_get_config("/api/video/comfy_template_weights") is True
    assert wrong_media.sent[-1][0] == 404
    missing = _Handler()
    missing.path = "/api/image/comfy_template_weights?id=missing"
    assert missing._route_get_config("/api/image/comfy_template_weights") is True
    assert missing.sent[-1][0] == 404


def test_comfy_template_weights_api_reports_cache_failure(monkeypatch):
    from sources.imggen import comfy_templates as ct

    template = {"id": "demo", "name": "演示", "media": "image", "graph": {}}
    monkeypatch.setattr(ct, "get_template", lambda tid: template)
    monkeypatch.setattr(
        ct.comfy_weights, "load_weights",
        lambda tpl, cache_dir: (None, "磁盘空间不足，无法保存权重信息缓存"),
    )
    handler = _Handler()
    handler.path = "/api/image/comfy_template_weights?id=demo"
    assert handler._route_get_config("/api/image/comfy_template_weights") is True
    code, body = handler.sent[-1]
    assert code == 500
    assert "磁盘空间不足" in body["message"]
