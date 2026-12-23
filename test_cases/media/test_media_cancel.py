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
"""统一可取消媒体任务注册表测试（sources/media/cancel.py）。

覆盖「删除气泡 / 停止本轮 → 取消后端媒体任务」的底层契约：
- register/cancel/is_cancelled/unregister/active 的基本语义；
- 同会话同类覆盖时旧 token 被置位（避免旧任务继续跑）；
- on_callback 异常不拖垮注册表（provider 差异封在回调里，必须自吞异常）；
- 按 kind / 会话过滤，幂等。
"""

import threading

import pytest

from sources.media import cancel as mc


@pytest.fixture(autouse=True)
def _isolate_registry():
    mc._TASKS.clear()
    yield
    mc._TASKS.clear()


def test_register_returns_token_and_lists_active():
    tok = mc.register("s1", "image", "comfyui", lambda: None)
    assert isinstance(tok, threading.Event)
    assert not tok.is_set()
    active = mc.active()
    assert len(active) == 1
    assert active[0]["sid"] == "s1"
    assert active[0]["kind"] == "image"
    assert active[0]["provider"] == "comfyui"
    assert active[0]["cancelled"] is False


def test_cancel_sets_token_invokes_callback_and_removes():
    calls = []
    tok = mc.register("s1", "image", "dashscope", lambda: calls.append("x"))
    out = mc.cancel("s1")
    assert tok.is_set()
    assert calls == ["x"]
    assert out == [{"provider": "dashscope", "kind": "image"}]
    assert mc.active() == []


def test_cancel_is_idempotent():
    calls = []
    mc.register("s1", "video", "comfyui", lambda: calls.append(1))
    assert len(mc.cancel("s1")) == 1
    assert mc.cancel("s1") == []
    assert calls == [1]  # 只触发一次远程中断


def test_cancel_filters_by_kind():
    mc.register("s1", "image", "dashscope", lambda: None)
    mc.register("s1", "video", "dashscope", lambda: None)
    out = mc.cancel("s1", kind="image")
    assert [t["kind"] for t in out] == ["image"]
    assert [t["kind"] for t in mc.active()] == ["video"]


def test_cancel_no_match_for_other_session():
    mc.register("s1", "image", "dashscope", lambda: None)
    assert mc.cancel("s2") == []
    assert len(mc.active()) == 1


def test_register_overwrite_sets_old_token():
    old_tok = mc.register("s1", "image", "comfyui", lambda: None)
    new_tok = mc.register("s1", "image", "comfyui", lambda: None)
    # 旧任务被覆盖时其 token 必须被置位，让旧轮询尽快退出，不残留运行
    assert old_tok.is_set()
    assert not new_tok.is_set()
    assert len(mc.active()) == 1


def test_unregister_only_matches_own_token():
    tok = mc.register("s1", "image", "comfyui", lambda: None)
    other = threading.Event()
    mc.unregister("s1", "image", other)  # token 不匹配，不得误删新任务
    assert len(mc.active()) == 1
    mc.unregister("s1", "image", tok)
    assert mc.active() == []


def test_on_cancel_exception_does_not_break_registry():
    def boom():
        raise RuntimeError("remote interrupt failed")

    tok = mc.register("s1", "image", "x", boom)
    out = mc.cancel("s1")  # 回调异常被吞，注册表不应抛
    assert tok.is_set()
    assert out == [{"provider": "x", "kind": "image"}]


def test_active_filters_by_session_and_kind():
    mc.register("s1", "image", "dashscope", lambda: None)
    mc.register("s2", "video", "comfyui", lambda: None)
    assert len(mc.active(sid="s1")) == 1
    assert len(mc.active(kind="video")) == 1
    assert mc.active(sid="s1", kind="video") == []
