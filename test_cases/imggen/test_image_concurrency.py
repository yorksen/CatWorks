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
"""图像工具并发与多会话隔离测试。

覆盖《图像生成与编辑工具》AC-30 / AC-31 / AC-35 / AC-36：
- 两个线程各自设置不同 assets_root / reference_images，产物只落在自己的资产目录；
- 同一会话两次并发生成使用同一默认文件名时，独占创建得到 ` (1)` 新名，原文件不覆盖；
- 生成进行中修改配置：已发起的调用按发起时取值完成，新调用使用新配置。

所有 client.generate_images 调用均为替身，不发生真实网络访问。
"""

import contextvars
import threading
from datetime import datetime

import pytest

from test_cases.conftest import build_png_bytes

CONFIG = {
    "provider": "dashscope",
    "model": "qwen-image-3.0-pro",
    "edit_model": "qwen-image-3.0-pro",
    "api_key": "sk-test",
}


def _install_client(monkeypatch, tools, calls=None):
    """替身：返回固定 PNG，记录调用参数（线程安全追加）。"""
    calls = calls if calls is not None else []
    data = build_png_bytes(64, 64)
    lock = threading.Lock()

    def fake(prompt, *, model, api_key, references=None, size="", timeout=300,
             sid=None):
        with lock:
            calls.append({"prompt": prompt, "model": model,
                          "references": list(references or [])})
        return [{"url": "https://example.com/a.png", "width": 64, "height": 64,
                 "bytes": data, "kind": "png"}]

    monkeypatch.setattr(tools.client, "generate_images", fake)
    return calls


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file())


@pytest.fixture()
def clean_ctx(tmp_path, monkeypatch):
    """每个用例隔离会话临时根并复位请求级上下文。"""
    from sources.agents import agent_context as ctx
    from sources.core import asset_paths

    monkeypatch.setattr(asset_paths, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)
    yield ctx
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _run_in_thread(fn, errors, *args):
    """在新线程里执行 fn（contextvars 在新线程中独立），异常收集到 errors。"""
    def _wrap():
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - 测试需汇总线程内异常
            errors.append(e)

    # 复制调用方上下文：与生产环境（copy_context 后在线程池执行工具）保持一致
    ctx = contextvars.copy_context()
    t = threading.Thread(target=ctx.run, args=(_wrap,))
    t.start()
    return t


# ---- AC-30 / AC-36：两会话并发，资产根与参考图互不串用 ----

def test_two_sessions_concurrent_isolation(tmp_path, monkeypatch, clean_ctx):
    """A、B 两线程各自设置 assets_root 与 reference_images，产物互不越界。"""
    from sources.core import app_core
    from sources.imggen import tools

    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(CONFIG))
    _install_client(monkeypatch, tools)
    root_a, root_b = tmp_path / "A", tmp_path / "B"
    ref_a, ref_b = tmp_path / "extA.png", tmp_path / "extB.png"
    ref_a.write_bytes(build_png_bytes(64, 64))
    ref_b.write_bytes(build_png_bytes(64, 64))
    barrier = threading.Barrier(2)
    errors = []
    results = {}

    def worker(name, root, ref):
        clean_ctx._set_assets_root(root)
        clean_ctx._set_session_id(name)
        clean_ctx._reset_file_ops_ctx()
        clean_ctx._reset_metadata_ctx()
        clean_ctx._set_reference_images({"names": {"参考.png": str(ref)}})
        barrier.wait()
        out = tools.edit_image.func(f"{name} 的图", ["参考.png"], path="images/out.png")
        results[name] = {"out": out, "meta": clean_ctx._metadata_list(),
                         "ops": clean_ctx._file_ops_list()}

    t1 = _run_in_thread(worker, errors, "A", root_a, ref_a)
    t2 = _run_in_thread(worker, errors, "B", root_b, ref_b)
    t1.join(5)
    t2.join(5)
    assert not errors
    assert results["A"]["out"].startswith("已生成编辑后的图片")
    assert results["B"]["out"].startswith("已生成编辑后的图片")
    assert len(_files(root_a)) == 1 and len(_files(root_b)) == 1
    assert all(p.startswith("images/") for p in _files(root_a))
    assert results["A"]["meta"][-1]["tool"] == "edit_image"
    assert results["B"]["meta"][-1]["tool"] == "edit_image"
    # 元数据路径属于各自资产根
    assert results["A"]["meta"][-1]["images"][0]["path"] in _files(root_a)
    assert results["B"]["meta"][-1]["images"][0]["path"] in _files(root_b)


# ---- AC-31：同会话同秒撞名，独占创建不覆盖 ----

def test_same_second_conflict_gets_suffix(tmp_path, monkeypatch, clean_ctx):
    """两次并发生成使用同一默认文件名时，第二次落盘为 ` (1)`，原文件完整保留。"""
    from sources.core import app_core
    from sources.imggen import tools

    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(CONFIG))
    _install_client(monkeypatch, tools)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 30, 12, 0, 0)

    # 时间戳生成已迁移到 sources.core.asset_paths，固定时间为同一秒以触发撞名
    monkeypatch.setattr(tools.asset_paths, "datetime", _FixedDatetime)
    clean_ctx._set_assets_root(tmp_path)
    clean_ctx._set_session_id("s1")

    barrier = threading.Barrier(2)
    errors = []
    outs = []

    def worker():
        barrier.wait()
        outs.append(tools.generate_image.func("一只猫"))

    t1 = _run_in_thread(worker, errors)
    t2 = _run_in_thread(worker, errors)
    t1.join(5)
    t2.join(5)
    assert not errors
    assert len(outs) == 2
    assert _files(tmp_path / "SessionFiles" / "s1") == [
        "images/一只猫-20261030-120000 (1).png",
        "images/一只猫-20261030-120000.png"]
    assert len(set(outs)) == 2


# ---- AC-35：配置热切换 ----

def test_config_change_affects_only_new_calls(tmp_path, monkeypatch, clean_ctx):
    """已发起的调用按发起时模型完成；后续调用使用新配置。"""
    from sources.core import app_core
    from sources.imggen import tools

    cfg = {"model": "qwen-image-3.0-pro", "edit_model": "qwen-image-3.0-pro",
           "api_key": "sk-test", "provider": "dashscope"}
    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(cfg))
    calls = _install_client(monkeypatch, tools)
    clean_ctx._set_assets_root(tmp_path)
    clean_ctx._set_session_id("s1")

    # 发起时读取配置（工具在调用开始时快照 cfg），随后配置变更
    original = tools.client.generate_images

    def slow_fake(prompt, *, model, api_key, references=None, size="", timeout=300,
                  sid=None):
        result = original(prompt, model=model, api_key=api_key,
                          references=references, size=size, sid=sid)
        cfg["model"] = "wan2.7-image-pro"   # 生成进行中改配置
        return result

    monkeypatch.setattr(tools.client, "generate_images", slow_fake)
    assert tools.generate_image.func("第一张").startswith("已生成图片")
    assert calls[0]["model"] == "qwen-image-3.0-pro"
    assert tools.generate_image.func("第二张").startswith("已生成图片")
    assert calls[1]["model"] == "wan2.7-image-pro"
