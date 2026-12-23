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
"""build_pinned_context 与参考图注册表：图片条目的固定上下文规则。

覆盖《图片资产与图片参考》：
- AC-18 资产图片拖入后固定上下文出现图片资产清单（完整相对路径），不含二进制，
  并指引用 describe_image 识图、edit_image 改图；
- AC-19 外部参考图片清单列出原名与落盘 key，并提示用 describe_image / edit_image；
- AC-20 含图片的资产文件夹：文本正文正常注入，图片仅列路径；
- AC-22 图片不会进入文本读取路径（_read_asset_text 返回 None）。
"""

from sources.agents import react_agent
from sources.webui import uploads


def _doc(**kw):
    kw.setdefault("text", "")
    kw.setdefault("ref", True)
    return kw


def test_image_only_context_is_not_empty():
    """AC-18：只有图片条目时也必须产出图片清单，不能因无文本而整体为空。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="images/cat.png", kind="image-asset",
             image_path="/abs/assets/images/cat.png"),
    ])
    assert "图片资产" in ctx
    assert "images/cat.png" in ctx
    assert "edit_image" in ctx
    assert "describe_image" in ctx
    assert "不要用 read_file 读取图片" in ctx


def test_asset_image_listed_with_full_relative_path():
    """AC-18：清单列出完整相对路径，且不注入图片二进制。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="refs/dog.jpg", kind="image-asset",
             image_path="/abs/assets/refs/dog.jpg"),
        _doc(name="images/cat.png", kind="image-asset",
             image_path="/abs/assets/images/cat.png"),
    ])
    assert "refs/dog.jpg" in ctx
    assert "images/cat.png" in ctx
    assert "PNG" not in ctx and "\\x89" not in ctx
    # 图片条目不进入「文档：」正文区块
    assert "文档：images/cat.png" not in ctx


def test_ext_reference_images_list_name_and_key():
    """AC-19：外部参考图片清单列出原名与落盘 key，并明确用 edit_image。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="cat.png", kind="image-ext", key="cat.1a2b3c4d.png",
             image_path="/tmp/SessionFiles/s1/cat.1a2b3c4d.png"),
    ])
    assert "外部参考图片" in ctx
    assert "cat.png" in ctx
    assert "cat.1a2b3c4d.png" in ctx
    assert "references 可直接传引用名或落盘 key" in ctx
    assert "describe_image" in ctx
    assert "严禁用 read_file 查找这些图片" in ctx


def test_image_entries_dedup_by_name_and_key():
    """同名同 key 的外部参考图片只列一次；同名不同 key 各自列出。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="cat.png", kind="image-ext", key="cat.aaaaaaaa.png",
             image_path="/a"),
        _doc(name="cat.png", kind="image-ext", key="cat.bbbbbbbb.png",
             image_path="/b"),
        _doc(name="cat.png", kind="image-ext", key="cat.aaaaaaaa.png",
             image_path="/a"),
    ])
    assert ctx.count("cat.aaaaaaaa.png") == 1
    assert "cat.bbbbbbbb.png" in ctx


def test_asset_folder_images_only_in_image_section():
    """AC-20：文件夹文本正文照常注入，图片只在图片清单中列路径。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="album", kind="asset-folder", text="这是说明正文",
             image_paths=[{"name": "album/a.png", "path": "/abs/album/a.png"},
                          {"name": "album/sub/b.jpg", "path": "/abs/album/sub/b.jpg"}]),
    ])
    assert "这是说明正文" in ctx
    assert "资产文件夹" in ctx
    assert "album/a.png" in ctx and "album/sub/b.jpg" in ctx
    # 图片不进入「文档」正文
    assert "文档：album/a.png" not in ctx


def test_asset_folder_without_images_unchanged():
    """纯文本资产文件夹不产生图片清单段。"""
    ctx = react_agent.build_pinned_context(None, [
        _doc(name="notes", kind="asset-folder", text="只有文本"),
    ])
    assert "只有文本" in ctx
    assert "图片资产" not in ctx


def test_read_asset_text_skips_images(tmp_path):
    """AC-22：图片不会进入文本读取路径，返回 None 且无异常。"""
    root = tmp_path / "assets"
    root.mkdir()
    (root / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"binary")
    assert uploads._read_asset_text(str(root), "a.png", "asset") is None
    # 目录拼接时图片被排除，只拼文本
    (root / "note.md").write_text("文本", encoding="utf-8")
    assert uploads._read_asset_text(str(root), "", "asset-folder") == "文本"


def test_reference_registry_maps_paths():
    """工具侧注册表：资产 → assets、外部图片 → names/keys。"""
    reg = react_agent._build_reference_registry([
        {"name": "images/cat.png", "kind": "image-asset",
         "image_path": "/abs/images/cat.png"},
        {"name": "ref.png", "kind": "image-ext", "key": "ref.abcd1234.png",
         "image_path": "/abs/ref.abcd1234.png"},
        {"name": "album", "kind": "asset-folder", "text": "x",
         "image_paths": [{"name": "album/dog.jpg", "path": "/abs/album/dog.jpg"}]},
    ])
    assert reg["assets"]["images/cat.png"] == "/abs/images/cat.png"
    assert reg["assets"]["album/dog.jpg"] == "/abs/album/dog.jpg"
    assert reg["names"]["ref.png"] == "/abs/ref.abcd1234.png"
    assert reg["keys"]["ref.abcd1234.png"] == "/abs/ref.abcd1234.png"
