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
"""视频 ComfyUI 配置归一化测试（AC-1、AC-33）。"""

from sources.core import app_config, app_core


def test_video_provider_and_comfy_defaults():
    out = app_config._coerce({})
    assert out["video_provider"] == "dashscope"
    assert out["video_comfy_base_url"] == "http://127.0.0.1:8188"
    assert out["video_comfy_template_t2v"] == "minimax_h3_video_t2v"
    assert out["video_comfy_template_fl2v"] == "minimax_h3_video_fl2v"
    assert out["video_comfy_template_ref2v"] == "minimax_h3_video_ref2v"
    assert out["video_comfy_submit_timeout"] == 60


def test_video_provider_comfyui_accepted():
    out = app_config._coerce({"video_provider": "comfyui",
                              "video_comfy_base_url": "http://10.0.0.2:8188/",
                              "video_comfy_submit_timeout": 120})
    assert out["video_provider"] == "comfyui"
    assert out["video_comfy_base_url"] == "http://10.0.0.2:8188"
    assert out["video_comfy_submit_timeout"] == 120


def test_video_provider_invalid_falls_back():
    out = app_config._coerce({"video_provider": "local"})
    assert out["video_provider"] == "dashscope"


def test_video_comfy_timeout_only_known_choices():
    out = app_config._coerce({"video_comfy_gen_timeout": 123,
                              "video_comfy_submit_timeout": 999})
    assert out["video_comfy_gen_timeout"] == 1800
    assert out["video_comfy_submit_timeout"] == 60


def test_video_comfy_address_isolated_from_image(monkeypatch):
    monkeypatch.setattr(app_config, "load_config", lambda: {
        "video_provider": "comfyui",
        "video_comfy_base_url": "http://video:8188",
        "image_comfy_base_url": "http://image:8188",
        "video_comfy_gen_timeout": 1800,
        "video_comfy_submit_timeout": 60,
    })
    cfg = app_core.get_video_config()
    assert cfg["provider"] == "comfyui"
    assert cfg["comfy_base_url"] == "http://video:8188"
