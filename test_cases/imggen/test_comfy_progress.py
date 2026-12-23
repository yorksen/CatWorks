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
"""图像生成进度注册表测试（specs/done/ComfyUI 生图接入.md §8）。"""

import pytest

from sources.imggen import progress as ip
from sources.video import progress as vp


@pytest.fixture(autouse=True)
def _clean_jobs():
    vp._JOBS.clear()
    yield
    vp._JOBS.clear()


def test_image_progress_isolated_from_video():
    job = ip.begin("sid1", "generate_image", "MiniMax")
    ip.update(job, stage="sampling", percent=42, queue=0)
    snap = ip.snapshot("sid1")
    assert snap["active"] is True
    assert snap["percent"] == 42
    assert snap["stage"] == "sampling"
    assert vp.snapshot("sid1") == {"active": False}
    ip.finish(job)
    assert ip.snapshot("sid1") == {"active": False}


def test_percent_none_resets_to_indeterminate():
    job = ip.begin("sid2", "edit_image", "MiniMax")
    ip.update(job, percent=80)
    assert ip.snapshot("sid2")["percent"] == 80
    ip.update(job, percent=None)
    assert ip.snapshot("sid2")["percent"] is None


def test_video_clear_sentinel_still_works():
    job = vp.begin("vid", "generate_video", "wan")
    vp.update(job, percent=50)
    assert vp.snapshot("vid")["percent"] == 50
    vp.update(job, percent=vp.CLEAR)
    assert vp.snapshot("vid")["percent"] is None
