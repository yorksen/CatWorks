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


def test_video_import_requires_video_media():
    h = _Handler()
    code, body = h.post("/api/video/comfy_templates/import",
                        {"name": "图片模板", "media": "image", "task": "t2i",
                         "graph": _IMAGE_GRAPH})
    assert code == 400 and "video" in body["message"]
