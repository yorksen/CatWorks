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
"""e2e 链路：md 同目录 images/ 目录创建后上传图片，供编辑态插入引用。

覆盖 specs/done/资产Markdown编辑插入图片.md 的 §4.1 / AC-3 / AC-8 / AC-29：
- 上传接口要求 target_dir 已存在（未创建 images/ 时 400「目标不是目录」）；
- 复用 create（is_dir）创建 docs/images，已存在时返回 409（前端按已存在处理）；
- 上传到 docs/images 时 file_result.path 即插入引用使用的相对资产根路径；
- 文件原样落盘、资产树嵌套可见、/content 按引用路径返回 type=image。
"""

from sources.webui import sessions as sessions_mod


def _upload(helpers, sid, name, data, task_id, target_dir):
    return helpers.post_multipart(
        f"/api/assets/{sid}/upload",
        [(name, data)],
        fields={"task_id": task_id, "target_dir": target_dir})


def test_images_dir_must_exist_then_upload_chain(e2e_ws, helpers, png_bytes):
    sid = helpers.post_json("/api/sessions", {"name": "文档会话"}).json["session"]["id"]

    # 1) 未创建 images/ 时上传被拒绝：前端必须先确保目录存在
    h = _upload(helpers, sid, "cat.png", png_bytes, "e2e-md-img-0", "docs/images")
    assert h.responses[-1][1] == 400
    assert h.responses[-1][0]["error"] == "目标不是目录"

    # 2) 编辑 docs/a.md 时插入图片：前端先创建 docs/images（parents 自动补齐 docs）
    h = helpers.post_json(f"/api/assets/{sid}/create", {"path": "docs/a.md"})
    assert h.json["ok"] is True
    h = helpers.post_json(f"/api/assets/{sid}/create",
                          {"path": "docs/images", "is_dir": True})
    assert h.json["ok"] is True

    # 3) 上传到 docs/images：file_result.path 与 uploaded 均为引用所用路径
    h = _upload(helpers, sid, "cat.png", png_bytes, "e2e-md-img-1", "docs/images")
    assert h.result["ok"] is True
    assert h.result["uploaded"] == ["docs/images/cat.png"]
    file_evts = [e for e in h.events
                 if e.get("type") == "file_result" and e.get("ok")]
    assert [e["path"] for e in file_evts] == ["docs/images/cat.png"]

    # 4) 原样落盘
    root = e2e_ws.assets / sessions_mod.get_session(sid)["assets_dir"]
    assert (root / "docs" / "images" / "cat.png").read_bytes() == png_bytes

    # 5) 资产树嵌套：docs/{a.md, images/cat.png}
    tree = helpers.get_json(f"/api/assets/{sid}/tree").json["tree"]
    docs = next(n for n in tree if n["name"] == "docs")
    assert docs["type"] == "dir"
    assert {n["name"] for n in docs["children"]} == {"a.md", "images"}
    images = next(n for n in docs["children"] if n["name"] == "images")
    assert images["type"] == "dir"
    assert [(n["name"], n["type"]) for n in images["children"]] == [("cat.png", "file")]

    # 6) 引用路径可直接被 /content 解析为图片
    h = helpers.get_json(f"/api/assets/{sid}/content?path=docs/images/cat.png")
    assert h.json["type"] == "image" and "md" not in h.json
    assert h.json["size"] == len(png_bytes)


def test_existing_images_dir_reused_without_recreate(e2e_ws, helpers, png_bytes):
    """AC-29：images/ 已存在时前端按 409 视为已存在，直接复用它上传。"""
    sid = helpers.post_json("/api/sessions", {"name": "复用目录"}).json["session"]["id"]
    helpers.post_json(f"/api/assets/{sid}/create",
                      {"path": "docs/images", "is_dir": True})

    h = helpers.post_json(f"/api/assets/{sid}/create",
                          {"path": "docs/images", "is_dir": True})
    assert h.responses[-1][1] == 409
    assert h.json["error"] == "已存在"

    h = _upload(helpers, sid, "dog.png", png_bytes, "e2e-md-img-2", "docs/images")
    assert h.result["uploaded"] == ["docs/images/dog.png"]
    root = e2e_ws.assets / sessions_mod.get_session(sid)["assets_dir"]
    assert (root / "docs" / "images" / "dog.png").read_bytes() == png_bytes


def test_images_path_occupied_by_file_cannot_become_dir(e2e_ws, helpers):
    """AC-30：images 被同名文件占用时目录创建失败（前端据此放弃插入）。"""
    sid = helpers.post_json("/api/sessions", {"name": "同名文件"}).json["session"]["id"]
    helpers.post_json(f"/api/assets/{sid}/create", {"path": "docs/images"})

    h = helpers.post_json(f"/api/assets/{sid}/create",
                          {"path": "docs/images", "is_dir": True})
    assert h.responses[-1][1] == 409
    # 树中该节点不是目录 → 前端 _treeNodesAt 返回 null，放弃本次插入
    tree = helpers.get_json(f"/api/assets/{sid}/tree").json["tree"]
    docs = next(n for n in tree if n["name"] == "docs")
    images = next(n for n in docs["children"] if n["name"] == "images")
    assert images["type"] == "file"
