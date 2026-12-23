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
"""资产路径与语义命名（asset_paths）测试。

覆盖：
- semantic_slug：保留中英文与数字、标点/空白折叠为 "-"、超长截断、无内容回退；
- resolve_output_target：default_stem 用于默认命名，为空时回退 default_prefix。
"""

from sources.core import asset_paths


def test_semantic_slug_keeps_cjk_and_normalizes_separators():
    assert asset_paths.semantic_slug("一只橘猫，坐在窗台上！") == "一只橘猫-坐在窗台上"
    assert asset_paths.semantic_slug("blue cat  side-view") == "blue-cat-side-view"


def test_semantic_slug_truncates_and_falls_back():
    assert asset_paths.semantic_slug("", fallback="图片") == "图片"
    assert asset_paths.semantic_slug(" 。！ ", fallback="视频") == "视频"
    slug = asset_paths.semantic_slug("很长的提示词" * 10, 10)
    assert 0 < len(slug) <= 10 and not slug.endswith("-")


def test_resolve_output_target_uses_semantic_stem(tmp_path):
    target, err = asset_paths.resolve_output_target(
        tmp_path, "", default_dir="images", default_prefix="图片",
        suffix=".png", allowed_suffixes={".png"}, default_stem="一只猫")
    assert err is None
    assert target.parent.name == "images"
    assert target.name.startswith("一只猫-") and target.name.endswith(".png")


def test_resolve_output_target_falls_back_to_prefix(tmp_path):
    target, err = asset_paths.resolve_output_target(
        tmp_path, "", default_dir="videos", default_prefix="视频",
        suffix=".mp4", allowed_suffixes={".mp4"})
    assert err is None
    assert target.parent.name == "videos"
    assert target.name.startswith("视频-") and target.name.endswith(".mp4")


def test_resolve_output_target_can_skip_stamp(tmp_path):
    """复制已命名文件到目录时沿用原主名，不叠加新时间戳。"""
    target, err = asset_paths.resolve_output_target(
        tmp_path, "saved/", default_dir="images", default_prefix="图片",
        suffix=".png", allowed_suffixes={".png"},
        default_stem="一只猫-20261123-114302", append_stamp=False)
    assert err is None
    assert target == tmp_path / "saved" / "一只猫-20261123-114302.png"
