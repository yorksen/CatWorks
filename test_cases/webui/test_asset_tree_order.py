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
"""webui.assets._build_tree：资产树排序规则测试。

覆盖：
- 目录排在文件之前；
- 中文按拼音排序（背景在场景之前），不使用 Unicode 码位顺序；
- 文件名自然序：编号按数值比较（调色2 在 调色10 之前）；
- 主文件排在其编号副本之前（调色.png 在 调色2.png 之前）；
- 跳过 `.` 开头的隐藏项；
- 递归子目录同样按中文拼音与自然序。
"""
from sources.webui.assets import _build_tree


def _names(nodes):
    return [n["name"] for n in nodes]


def _mk(root, *rels):
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")


def test_numeric_suffix_sorted_by_value(tmp_path):
    """编号后缀按数值排序：调色2 在 调色10 之前。"""
    _mk(tmp_path, "调色10.png", "调色2.png", "调色1.png")
    assert _names(_build_tree(tmp_path)) == ["调色1.png", "调色2.png", "调色10.png"]


def test_base_name_before_numbered_copies(tmp_path):
    """无编号的主文件排在带编号的副本之前。"""
    _mk(tmp_path, "调色2.png", "调色.png", "调色10.png")
    assert _names(_build_tree(tmp_path)) == ["调色.png", "调色2.png", "调色10.png"]


def test_copy_suffix_natural_order(tmp_path):
    """「 副本」系列同样按自然序，且无编号的原副本在前。"""
    _mk(tmp_path, "猫 副本 10.png", "猫 副本.png", "猫 副本 2.png")
    assert _names(_build_tree(tmp_path)) == [
        "猫 副本.png", "猫 副本 2.png", "猫 副本 10.png"]


def test_dirs_first_then_files(tmp_path):
    """目录整体排在文件之前，且跳过 `.` 开头的隐藏项与隐藏目录。"""
    _mk(tmp_path, "b.png", "a.png", "sub10/c.txt", "sub2/d.txt", ".hidden.png")
    (tmp_path / ".secret").mkdir()
    nodes = _build_tree(tmp_path)
    assert _names(nodes) == ["sub2", "sub10", "a.png", "b.png"]
    assert nodes[0]["type"] == "dir"
    assert _names(nodes[0]["children"]) == ["d.txt"]
    assert nodes[2]["type"] == "file"


def test_recursive_children_sorted_naturally(tmp_path):
    """子目录内的文件同样按自然序。"""
    _mk(tmp_path, "images/截图11.png", "images/截图2.png", "images/截图.png")
    nodes = _build_tree(tmp_path)
    assert _names(nodes) == ["images"]
    assert _names(nodes[0]["children"]) == ["截图.png", "截图2.png", "截图11.png"]


def test_root_dirs_sorted_by_chinese_pinyin(tmp_path):
    """根目录按中文拼音排序，不再按 Unicode 码位排序。"""
    for name in ("人物设计", "其他", "分段清单", "分镜", "场景背景", "成片",
                 "放大视频片段", "样片", "空镜头素材", "衔接帧", "视频片段",
                 "调色视频", "超分视频片段"):
        (tmp_path / name).mkdir()
    assert _names(_build_tree(tmp_path)) == [
        "场景背景", "超分视频片段", "成片", "放大视频片段", "分段清单", "分镜",
        "空镜头素材", "其他", "人物设计", "视频片段", "调色视频", "衔接帧", "样片",
    ]


def test_nested_files_sorted_by_pinyin_then_number(tmp_path):
    """子目录文件先按中文拼音分组，同组编号再按数值升序。"""
    _mk(tmp_path, "场景背景/场景18.jpg", "场景背景/背景10.jpg",
        "场景背景/场景3.jpg", "场景背景/背景2.jpg", "场景背景/背景1.JPG")
    nodes = _build_tree(tmp_path)
    assert _names(nodes) == ["场景背景"]
    assert _names(nodes[0]["children"]) == [
        "背景1.JPG", "背景2.jpg", "背景10.jpg", "场景3.jpg", "场景18.jpg",
    ]


def test_same_pinyin_names_have_deterministic_order(tmp_path):
    """拼音与编号键相同的名称使用原名兜底，不受目录枚举顺序影响。"""
    _mk(tmp_path, "背景01.png", "背景1.png")
    assert _names(_build_tree(tmp_path)) == ["背景01.png", "背景1.png"]
