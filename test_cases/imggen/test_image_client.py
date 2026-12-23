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
"""DashScope 图像协议适配测试（client.py）。

覆盖《图像生成与编辑工具》AC-7/8/9/25/26/29 及协议回退：
- 千问家族走多模态同步接口，文生图不传 image、图生图按顺序传 image；
- 万相家族走异步任务接口（提交 + 轮询），成功/失败/超时语义；
- 旧版 wanx 文生图回退端点；未识别家族先同步后异步；
- 限流（429 / Throttling）转中文错误；网络异常重试一次；
- 结果 URL 立即下载到内存并校验图片内容。

全部通过替身 _request_json / download_image 隔离，不发生真实网络访问。
"""

import pytest

from sources.imggen import client, image_io
from test_cases.conftest import build_jpeg_bytes, build_png_bytes

PNG = build_png_bytes(1024, 1024)


class _FakeTransport:
    """替身：记录请求并按 URL 返回预设响应。"""

    def __init__(self, routes):
        self.routes = routes      # {(method, url前缀): [(status, payload), ...] 或 (status,payload)}
        self.calls = []

    def __call__(self, method, url, api_key, body=None, extra_headers=None,
                 timeout=(10, 90), retry=True):
        self.calls.append({"method": method, "url": url, "body": body,
                           "headers": extra_headers or {}, "api_key": api_key,
                           "timeout": timeout, "retry": retry})
        for (m, prefix), resp in self.routes.items():
            if m == method and url.startswith(prefix):
                if isinstance(resp, list):
                    return resp.pop(0) if len(resp) > 1 else resp[0]
                return resp
        raise AssertionError(f"未预设的请求：{method} {url}")


@pytest.fixture()
def env(monkeypatch):
    """替换下载函数并返回安装替身的工具函数。"""
    def install(routes):
        transport = _FakeTransport(routes)
        monkeypatch.setattr(client, "_request_json", transport)
        monkeypatch.setattr(image_io, "download_image",
                            lambda url, timeout=60: (PNG, "png"))
        return transport
    return install


def _sync_payload(url="https://example.com/a.png"):
    return 200, {"output": {"choices": [
        {"message": {"content": [{"image": url}]}}]}}


# ---- 千问家族：多模态同步（AC-25 / AC-9）----

def test_qwen_text_to_image_sync(env):
    """文生图：请求发往多模态同步端点，n 为整数 1，content 只有 text。"""
    t = env({("POST", client.MULTIMODAL_URL): _sync_payload()})
    out = client.generate_images("一只猫", model="qwen-image-3.0-pro",
                                 api_key="sk-test")
    assert len(t.calls) == 1 and t.calls[0]["url"] == client.MULTIMODAL_URL
    body = t.calls[0]["body"]
    assert body["model"] == "qwen-image-3.0-pro"
    assert body["parameters"]["n"] == 1
    assert body["parameters"]["prompt_extend"] is True
    assert body["parameters"]["watermark"] is False
    assert "size" not in body["parameters"]
    content = body["input"]["messages"][0]["content"]
    assert content == [{"text": "一只猫"}]
    assert out[0]["bytes"] == PNG and out[0]["kind"] == "png"
    assert out[0]["width"] == 1024 and out[0]["height"] == 1024


def test_qwen_size_normalized(env):
    """size 归一为 W*H 后写入 parameters。"""
    t = env({("POST", client.MULTIMODAL_URL): _sync_payload()})
    client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk",
                           size="1024x768")
    assert t.calls[0]["body"]["parameters"]["size"] == "1024*768"


def test_qwen_image_to_image_content_order(env):
    """图生图：同一模型同一端点，content 依次为 image 项 + text 项（AC-26）。"""
    t = env({("POST", client.MULTIMODAL_URL): _sync_payload()})
    refs = ["data:image/png;base64,AAA", "data:image/jpeg;base64,BBB"]
    client.generate_images("改成蓝色", model="qwen-image-3.0-pro",
                           api_key="sk", references=refs)
    content = t.calls[0]["body"]["input"]["messages"][0]["content"]
    assert content == [{"image": refs[0]}, {"image": refs[1]}, {"text": "改成蓝色"}]
    assert t.calls[0]["url"] == client.MULTIMODAL_URL


def test_sync_url_from_string_content(env):
    """同步响应 content 为纯 URL 字符串时也能取到。"""
    env({("POST", client.MULTIMODAL_URL):
         (200, {"output": {"choices": [{"message": {
             "content": "https://example.com/a.png"}}]}})})
    out = client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk")
    assert out[0]["url"] == "https://example.com/a.png"


def test_sync_missing_url(env):
    """同步响应没有图片地址 → 中文错误。"""
    env({("POST", client.MULTIMODAL_URL): (200, {"output": {"choices": []}}),
         ("POST", client.IMAGE_GEN_URL): (400, {"code": "InvalidParameter",
                                                "message": "bad request"})})
    with pytest.raises(client.ImageGenError, match="未返回图片地址"):
        client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk")


# ---- 万相家族：异步任务（AC-7 / AC-8）----

def test_wan_async_poll_until_succeeded(env, monkeypatch):
    """提交任务后轮询 PENDING/RUNNING 直至 SUCCEEDED 并下载。"""
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    t = env({
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): [
            (200, {"output": {"task_status": "PENDING"}}),
            (200, {"output": {"task_status": "RUNNING"}}),
            (200, {"output": {"task_status": "SUCCEEDED",
                              "results": [{"url": "https://example.com/a.png"}]}}),
        ],
    })
    out = client.generate_images("猫", model="wan2.7-image-pro", api_key="sk")
    assert out[0]["kind"] == "png"
    # 提交带异步头
    assert t.calls[0]["headers"].get("X-DashScope-Async") == "enable"
    assert t.calls[0]["url"] == client.IMAGE_GEN_URL
    # 共 3 次轮询
    polls = [c for c in t.calls if c["method"] == "GET"]
    assert len(polls) == 3


def test_wan_async_failed_reports_code_and_message(env):
    """任务 FAILED 时错误信息包含服务端 code 与 message（AC-8）。"""
    env({
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {
            "task_status": "FAILED", "code": "DataInspectionFailed",
            "message": "输入图片包含违规内容"}}),
    })
    with pytest.raises(client.ImageGenError) as ei:
        client.generate_images("猫", model="wan2.7-image-pro", api_key="sk")
    assert "DataInspectionFailed" in str(ei.value)
    assert "输入图片包含违规内容" in str(ei.value)


def test_async_poll_timeout():
    """轮询超出总时限 → 超时错误（提示调大配置）。"""
    import time

    with pytest.raises(client.ImageGenError, match="图像生成超时（已超过设置的最大等待时间"):
        client._poll_task("t1", "sk", time.monotonic() - 1)


def test_wanx_legacy_uses_text2image_endpoint(env, monkeypatch):
    """旧版 wanx 文生图直接走 text2image/image-synthesis 异步端点。"""
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    t = env({
        ("POST", client.WANX_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {
            "task_status": "SUCCEEDED",
            "results": [{"url": "https://example.com/a.png"}]}}),
    })
    client.generate_images("猫", model="wanx2.1-t2i-turbo", api_key="sk")
    assert t.calls[0]["url"] == client.WANX_URL
    assert t.calls[0]["body"]["input"] == {"prompt": "猫"}


# ---- 未识别家族：先同步后异步 ----

def test_unknown_model_falls_back_to_async(env, monkeypatch):
    """未识别模型同步端点失败（404）后按异步协议重试一次并成功。"""
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    t = env({
        ("POST", client.MULTIMODAL_URL): (404, {"code": "ModelNotFound",
                                                "message": "model not found"}),
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {
            "task_status": "SUCCEEDED",
            "results": [{"url": "https://example.com/a.png"}]}}),
    })
    out = client.generate_images("猫", model="my-image-model", api_key="sk")
    assert out[0]["kind"] == "png"
    assert [c["url"] for c in t.calls][0] == client.MULTIMODAL_URL
    assert client.IMAGE_GEN_URL in [c["url"] for c in t.calls]


# ---- 错误与限流 ----

@pytest.mark.parametrize("status,payload", [
    (429, {"code": "Throttling", "message": "Requests rate limit exceeded"}),
    (400, {"code": "Throttling.RateQuota", "message": "Requests rate limit exceeded"}),
])
def test_throttle_maps_to_chinese_error(env, status, payload):
    """429 / Throttling 统一转「请求过于频繁（RPM 5）」（AC-29）。"""
    env({("POST", client.MULTIMODAL_URL): (status, payload),
         ("POST", client.IMAGE_GEN_URL): (status, payload)})
    with pytest.raises(client.ImageGenError) as ei:
        client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk")
    # 千问同步失败会再试异步，异步也失败时抛出同步错误本身
    assert "请求过于频繁（RPM 5）" in str(ei.value)


def test_missing_key_and_model():
    """缺少 key / 模型时直接抛中文错误，不发请求。"""
    with pytest.raises(client.ImageGenError, match="API Key"):
        client.generate_images("猫", model="qwen-image-3.0-pro", api_key="  ")
    with pytest.raises(client.ImageGenError, match="图像生成模型"):
        client.generate_images("猫", model="", api_key="sk")


def test_error_message_fallback():
    """无 code/message 时回退 HTTP 状态或「未知错误」。"""
    assert client._error_message({}, 500) == "图像生成失败（HTTP 500）"
    assert client._error_message(None, None) == "图像生成失败（未知错误）"


def test_download_rejects_non_image(env, monkeypatch):
    """结果 URL 返回非图片内容 → ImageGenError，不返回半成品。"""
    env({("POST", client.MULTIMODAL_URL): _sync_payload(),
         ("POST", client.IMAGE_GEN_URL): (400, {"code": "InvalidParameter",
                                                "message": "bad request"})})
    monkeypatch.setattr(image_io, "download_image",
                        lambda url, timeout=60: (_ for _ in ()).throw(
                            ValueError("生成结果不是有效图片")))
    with pytest.raises(client.ImageGenError, match="不是有效图片"):
        client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk")


def test_download_jpeg_keeps_kind(env, monkeypatch):
    """模型返回 JPEG 时 kind 为 jpeg（供 tools 决定落盘后缀）。"""
    env({("POST", client.MULTIMODAL_URL): _sync_payload()})
    monkeypatch.setattr(image_io, "download_image",
                        lambda url, timeout=60: (build_jpeg_bytes(800, 600), "jpeg"))
    out = client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk")
    assert out[0]["kind"] == "jpeg" and out[0]["width"] == 800


# ---- 长耗时生成：读超时上限与重试策略 ----

def test_qwen_sync_read_timeout_follows_config_and_no_retry(env, monkeypatch):
    """千问同步生成读超时跟随配置的总超时（不再固定 240 秒），且非幂等不重发。"""
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    t = env({("POST", client.MULTIMODAL_URL): _sync_payload()})
    client.generate_images("猫", model="qwen-image-3.0-pro", api_key="sk", timeout=300)
    conn, read = t.calls[0]["timeout"]
    assert conn == 10
    assert 290 < read <= 300  # 读超时 = 配置的总超时（含 deadline 扣除的微小时间）
    assert t.calls[0]["retry"] is False


def test_async_submit_no_retry_but_poll_retries(env, monkeypatch):
    """异步任务提交非幂等（retry=False）；轮询 GET 幂等，保留重试。"""
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    t = env({
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {
            "task_status": "SUCCEEDED",
            "results": [{"url": "https://example.com/a.png"}]}}),
    })
    client.generate_images("猫", model="wan2.7-image-pro", api_key="sk")
    by_method = {}
    for c in t.calls:
        by_method.setdefault(c["method"], c)
    assert by_method["POST"]["retry"] is False
    assert by_method["GET"]["retry"] is True


def test_request_json_retry_toggle(monkeypatch):
    """retry=True 网络异常重试 1 次（共 2 次请求）；retry=False 只发 1 次。"""
    import requests as _rq

    calls = []

    def _raise(*a, **k):
        calls.append(1)
        raise ConnectionError("boom")

    monkeypatch.setattr(_rq, "request", _raise)
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    with pytest.raises(client.ImageGenError, match="网络异常"):
        client._request_json("GET", "https://x", "sk")
    assert len(calls) == 2
    calls.clear()
    with pytest.raises(client.ImageGenError, match="网络异常"):
        client._request_json("POST", "https://x", "sk", retry=False)
    assert len(calls) == 1


# ---- 任务取消（删除气泡 / 停止本轮联动）----

def test_cancel_task_posts_cancel_url(monkeypatch):
    """cancel_task 请求 DashScope /tasks/{id}/cancel；空参数静默不发。"""
    import requests as _rq

    calls = []
    monkeypatch.setattr(_rq, "post", lambda url, **kw: calls.append(url))
    client.cancel_task("sk", "task-1")
    assert calls == ["https://dashscope.aliyuncs.com/api/v1/tasks/task-1/cancel"]
    client.cancel_task("", "task-1")  # 空 key 不发
    client.cancel_task("sk", "")      # 空 task_id 不发
    assert len(calls) == 1


def test_poll_task_raises_when_cancelled(monkeypatch):
    """cancel_token 置位时 _poll_task 立即远程取消并抛 ImageGenError。"""
    import threading
    import time

    import requests as _rq

    posted = []
    monkeypatch.setattr(_rq, "post", lambda url, **kw: posted.append(url))
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    token = threading.Event()
    token.set()
    with pytest.raises(client.ImageGenError) as ei:
        client._poll_task("task-1", "sk", time.monotonic() + 30,
                          cancel_token=token)
    assert "已取消" in str(ei.value)
    assert any("/tasks/task-1/cancel" in u for u in posted)


def test_generate_images_unregisters_after_success(env, monkeypatch):
    """成功路径结束后，可取消注册表中该会话无残留任务。"""
    import time

    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    client._media_cancel.cancel("sReg")  # 清场
    env({
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {
            "task_status": "SUCCEEDED",
            "results": [{"url": "https://example.com/a.png"}]}}),
    })
    client.generate_images("猫", model="wan2.7-image-pro", api_key="sk",
                           sid="sReg")
    assert client._media_cancel.active("sReg") == []


def test_generate_images_unregisters_on_cancel(env, monkeypatch):
    """轮询中被取消时，finally 仍注销注册表，不残留。"""
    import threading
    import time

    import requests as _rq

    monkeypatch.setattr(_rq, "post", lambda url, **kw: None)  # 吞掉远程取消请求
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    client._media_cancel.cancel("sCan")
    # 第一次轮询返回 PENDING；在轮询间隙把 token 置位，模拟外部取消
    fired = {"done": False}
    real_poll = client._poll_task

    def fake_poll(task_id, api_key, deadline, cancel_token=None, task_holder=None):
        if not fired["done"]:
            fired["done"] = True
            if cancel_token is not None:
                cancel_token.set()
            return real_poll(task_id, api_key, deadline,
                             cancel_token=cancel_token, task_holder=task_holder)
        return real_poll(task_id, api_key, deadline,
                         cancel_token=cancel_token, task_holder=task_holder)

    monkeypatch.setattr(client, "_poll_task", fake_poll)
    env({
        ("POST", client.IMAGE_GEN_URL): (200, {"output": {"task_id": "t1"}}),
        ("GET", client.TASKS_URL): (200, {"output": {"task_status": "PENDING"}}),
    })
    with pytest.raises(client.ImageGenError, match="已取消"):
        client.generate_images("猫", model="wan2.7-image-pro", api_key="sk",
                               sid="sCan")
    assert client._media_cancel.active("sCan") == []
