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
"""落盘时图片自动迁移测试（specs/真实图片搜索与百科配图.md §4）。

覆盖验收标准：
- create_file / write_file_content / append_file_content / save_asset_file 写入含
  /api/session_ext_image?sid=<当前sid>&key=... 引用的 Markdown 时，图片被复制到
  资产目录 images/<key>，且 Markdown 引用被重写为 ![alt](images/<key>)；
- 同一图片（同一 key）被重复引用时资产目录只产生一份文件（按 key 去重）；
- 引用的 SessionFiles 图片不存在时保留原 URL，写入不中断；
- sid 与当前会话不一致的引用不迁移，原样保留；
- 外部 http(s) URL、资产相对路径引用不受影响；
- 迁移后 SessionFiles 原图保留。
"""

import shutil

import pytest

from sources.agents import react_agent as ra
from sources.agents import tools_fileops as tf
from sources.agents.tools_fileops import _migrate_session_images_in_md
from sources.webui import uploads

_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
)


@pytest.fixture()
def ctx(editor_state_module, tmp_path):
    """注入会话 id、资产根目录，保存一张测试图片到 SessionFiles。"""
    sid = "mig-s1"
    ra._set_session_id(sid)
    ra._set_assets_root(tmp_path)
    ra._reset_file_ops_ctx()
    key = uploads.save_session_ext_image(sid, "photo.png", _PNG)
    yield sid, tmp_path, key
    ra._set_session_id(None)
    ra._set_assets_root(None)
    ra._reset_file_ops_ctx()
    shutil.rmtree(uploads.SESSION_FILES_DIR / sid, ignore_errors=True)


def _ref(sid, key, alt="图"):
    return f"![{alt}](/api/session_ext_image?sid={sid}&key={key})"


# ---- 迁移函数单元测试

def test_migrate_copies_and_rewrites(ctx):
    """迁移：图片复制到 assets/images/，Markdown 重写为相对路径。"""
    sid, root, key = ctx
    md = f"# 标题\n\n{_ref(sid, key)}\n\n正文"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == [f"images/{key}"]
    assert f"images/{key}" in new_md
    assert "session_ext_image" not in new_md
    assert (root / "images" / key).exists()


def test_migrate_skips_sid_mismatch(ctx):
    """sid 不一致：保留原 URL，不复制。"""
    sid, root, key = ctx
    md = _ref("other-session", key)
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == []
    assert "session_ext_image" in new_md
    assert not (root / "images").exists()


def test_migrate_skips_missing_image(ctx):
    """图片不存在：保留原 URL，不中断。"""
    sid, root, _ = ctx
    md = _ref(sid, "nonexistent.png")
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == []
    assert "session_ext_image" in new_md


def test_migrate_preserves_external_url(ctx):
    """外部 http(s) URL 与资产相对路径不受影响。"""
    sid, root, _ = ctx
    md = "![a](https://example.com/x.png)\n![b](images/old.png)"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert new_md == md
    assert migrated == []


def test_migrate_dedup_same_key(ctx):
    """同一 key 引用两次：资产目录只产生一份文件。"""
    sid, root, key = ctx
    md = f"{_ref(sid, key, 'a')}\n{_ref(sid, key, 'b')}"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert len(migrated) == 1
    assert new_md.count(f"images/{key}") == 2


def test_migrate_nested_generated_image_key(ctx):
    """嵌套 key（生成图片 images/<文件>）迁移时不产生 images/images 双层路径。"""
    sid, root, _ = ctx
    nested = uploads.SESSION_FILES_DIR / sid / "images" / "gen.png"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_bytes(_PNG)
    md = _ref(sid, "images/gen.png")
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == ["images/gen.png"]
    assert "![图](images/gen.png)" in new_md
    assert "session_ext_image" not in new_md
    assert (root / "images" / "gen.png").is_file()
    assert not (root / "images" / "images").exists()


# ---- 集成测试：四个写入路径

def test_create_file_migrates(ctx):
    """create_file 写入含临时图片引用的 md：自动迁移。"""
    sid, root, key = ctx
    md = f"# 百科\n\n{_ref(sid, key)}\n"
    ret = tf.create_file.invoke({"path": "article.md", "content": md})
    assert "已创建文件" in ret
    saved = (root / "article.md").read_text(encoding="utf-8")
    assert "session_ext_image" not in saved
    assert f"images/{key}" in saved
    assert (root / "images" / key).exists()


def test_write_file_content_migrates(ctx):
    """write_file_content 覆盖写入：自动迁移。"""
    sid, root, key = ctx
    md = f"# 百科\n\n{_ref(sid, key)}\n"
    ret = tf.write_file_content.invoke({"path": "article.md", "content": md})
    assert "已写入文件" in ret
    saved = (root / "article.md").read_text(encoding="utf-8")
    assert f"images/{key}" in saved
    assert "session_ext_image" not in saved


def test_append_file_content_migrates(ctx):
    """append_file_content 追加含临时图片引用的内容：自动迁移。"""
    sid, root, key = ctx
    (root / "article.md").write_text("# 百科\n\n", encoding="utf-8")
    ret = tf.append_file_content.invoke({"path": "article.md", "content": _ref(sid, key)})
    assert "已追加写入" in ret
    saved = (root / "article.md").read_text(encoding="utf-8")
    assert f"images/{key}" in saved
    assert "session_ext_image" not in saved


def test_save_asset_file_migrates(ctx, editor_state_module):
    """save_asset_file 把编辑态内存内容落盘：自动迁移。"""
    from sources.core import editor_state

    sid, root, key = ctx
    md = f"# 百科\n\n{_ref(sid, key)}\n"
    # 模拟编辑态：先写入内存（模拟前端编辑器内容）
    abs_path = root / "article.md"
    editor_state.mark_dirty(sid, "article.md", md, abs_path)
    ret = tf.save_asset_file.invoke({"path": "article.md"})
    import json
    data = json.loads(ret)
    assert data["success"] is True
    assert data["saved"] is True
    saved = abs_path.read_text(encoding="utf-8")
    assert f"images/{key}" in saved
    assert "session_ext_image" not in saved
    assert (root / "images" / key).exists()


# ---- 返回值带转存标记（供真实性校验识别「图片保存」已发生）

def test_create_file_return_carries_migration_marker(ctx):
    """create_file 迁移了图片 → 返回值带「已自动转存 N 张图片」标记。"""
    sid, root, key = ctx
    ret = tf.create_file.invoke({"path": "article.md", "content": _ref(sid, key)})
    assert "已自动转存 1 张图片" in ret


def test_write_without_images_carries_no_marker(ctx):
    """没有图片引用的写入 → 返回值不带转存标记（不改变无图写入结果）。"""
    sid, root, _ = ctx
    ret = tf.write_file_content.invoke({"path": "a.md", "content": "# 纯文本"})
    assert "已自动转存" not in ret


def test_save_asset_file_json_reports_migrated_images(ctx, editor_state_module):
    """save_asset_file 落盘迁移图片 → JSON 中 migrated_images 为正数。"""
    from sources.core import editor_state
    import json

    sid, root, key = ctx
    editor_state.mark_dirty(sid, "article.md", _ref(sid, key), root / "article.md")
    ret = tf.save_asset_file.invoke({"path": "article.md"})
    assert json.loads(ret)["migrated_images"] == 1


def test_session_files_original_preserved_after_migration(ctx):
    """迁移后 SessionFiles 原图保留。"""
    sid, root, key = ctx
    _migrate_session_images_in_md(_ref(sid, key), root, sid)
    assert (uploads.SESSION_FILES_DIR / sid / key).exists()


# ---- 写入后缺图自检（手写资产路径未转存时即时提醒）

def test_write_warns_when_local_image_missing(ctx):
    """手写不存在的 images/xxx.png：写入成功但结果附带缺图提醒，指引改用临时引用。"""
    sid, root, _ = ctx
    ret = tf.write_file_content.invoke(
        {"path": "article.md", "content": "![图](images/翘嘴鱼-侧视.png)"})
    assert "已写入文件" in ret
    assert "本地图片不存在" in ret and "临时引用" in ret
    assert (root / "article.md").is_file()


def test_create_file_warns_when_local_image_missing(ctx):
    """create_file 同样做缺图自检。"""
    sid, root, _ = ctx
    ret = tf.create_file.invoke(
        {"path": "article.md", "content": "![图](images/不存在.png)"})
    assert "已创建文件" in ret
    assert "本地图片不存在" in ret


def test_write_no_warning_when_image_exists(ctx):
    """引用真实存在的资产图片（转存后）不附加缺图提醒。"""
    sid, root, key = ctx
    ret = tf.create_file.invoke({"path": "article.md", "content": _ref(sid, key)})
    assert "本地图片不存在" not in ret


# ---- 图片引用以「md 所在目录」为基准（Markdown 通用约定）

def test_migrate_writes_images_next_to_md(ctx):
    """md 在子目录时：临时图片落到该子目录的 images/，引用仍是 images/<key>。"""
    sid, root, key = ctx
    rel = "大闸蟹百科/文档.md"
    new_md, migrated = _migrate_session_images_in_md(_ref(sid, key), root, sid, rel)
    assert migrated == [f"images/{key}"]
    assert f"images/{key}" in new_md
    assert (root / "大闸蟹百科" / "images" / key).exists()
    assert not (root / "images").exists()


def test_localize_copies_root_image_into_md_dir(tmp_path):
    """根相对引用在 md 子目录下解析不到时，把根目录图片复制到 md 同目录。"""
    root = tmp_path
    (root / "images").mkdir()
    (root / "images" / "x.png").write_bytes(_PNG)
    md = "![图](images/x.png)"
    out = tf._localize_md_image_refs(md, root, "百科/文档.md")
    assert out == md  # 引用文本不变
    assert (root / "百科" / "images" / "x.png").exists()


def test_localize_keeps_existing_md_local_image(tmp_path):
    """已在 md 目录下的图片不做重复复制。"""
    root = tmp_path
    (root / "百科" / "images").mkdir(parents=True)
    (root / "百科" / "images" / "a.png").write_bytes(_PNG)
    md = "![图](images/a.png)"
    assert tf._localize_md_image_refs(md, root, "百科/文档.md") == md
    assert (root / "images").exists() is False


def test_localize_skips_remote_and_missing(tmp_path):
    """网络图片、绝对路径、根目录也没有的文件均保持原样，不复制。"""
    root = tmp_path
    md = ("![网图](https://a.com/b.png)\n"
          "![绝对](/assets/x/y.png)\n"
          "![缺图](images/missing.png)")
    assert tf._localize_md_image_refs(md, root, "百科/文档.md") == md
    assert not (root / "百科").exists()


def test_localize_noop_when_md_at_root(tmp_path):
    """md 位于资产根时，根相对引用本就正确，不做任何复制。"""
    root = tmp_path
    (root / "images").mkdir()
    (root / "images" / "x.png").write_bytes(_PNG)
    md = "![图](images/x.png)"
    assert tf._localize_md_image_refs(md, root, "文档.md") == md


# ---- 直接写会话临时目录文件名 / 相对路径也能自动转存（AC-30）

def test_migrate_temp_filename_flat(ctx):
    """直接写平铺临时文件名（list_session_files 可见）：自动转存并重写为 images/<name>。"""
    sid, root, key = ctx
    md = f"# 标题\n\n![图]({key})\n"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == [f"images/{key}"]
    assert f"![图](images/{key})" in new_md
    assert (root / "images" / key).is_file()


def test_migrate_temp_filename_nested(ctx):
    """直接写嵌套 images/xxx.png 临时文件名（generate_image 默认临时落盘）：转存且引用文本不变。"""
    sid, root, _ = ctx
    nested = uploads.SESSION_FILES_DIR / sid / "images" / "gen-cat.png"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_bytes(_PNG)
    md = "![图](images/gen-cat.png)"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == ["images/gen-cat.png"]
    assert new_md == md  # basename 相同，引用文本保持不变
    assert (root / "images" / "gen-cat.png").is_file()


def test_migrate_temp_filename_and_url_coexist(ctx):
    """URL 引用与临时文件名引用混用：两者都被转存，互不干扰。"""
    sid, root, key = ctx
    md = f"{_ref(sid, key, 'a')}\n![b]({key})"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    # 同一 key 去重，只迁移一份
    assert migrated == [f"images/{key}"]
    assert new_md.count(f"images/{key}") == 2
    assert "session_ext_image" not in new_md


def test_migrate_temp_filename_missing_keeps_untouched(ctx):
    """临时目录不存在的文件名：不转存、保留原样，由缺图自检提醒。"""
    sid, root, _ = ctx
    md = "![图](images/不存在.png)"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == []
    assert new_md == md
    assert not (root / "images").exists()


def test_create_file_migrates_temp_filename_without_warning(ctx):
    """create_file 直接写临时文件名：自动转存，结果不带缺图提示。"""
    sid, root, key = ctx
    ret = tf.create_file.invoke({"path": "article.md", "content": f"![图]({key})"})
    assert "已创建文件" in ret
    assert "本地图片不存在" not in ret
    saved = (root / "article.md").read_text(encoding="utf-8")
    assert f"images/{key}" in saved
    assert (root / "images" / key).is_file()


def test_write_file_content_migrates_temp_filename_without_warning(ctx):
    """write_file_content 直接写临时文件名：自动转存且不报缺图。"""
    sid, root, key = ctx
    ret = tf.write_file_content.invoke({"path": "article.md", "content": f"![图]({key})"})
    assert "已写入文件" in ret
    assert "本地图片不存在" not in ret
    assert (root / "images" / key).is_file()


def test_migrate_temp_filename_into_subdir(ctx):
    """md 在子目录时：临时文件名转存到该子目录的 images/，不落资产根 images/。"""
    sid, root, key = ctx
    rel = "百科/文档.md"
    new_md, migrated = _migrate_session_images_in_md(f"![图]({key})", root, sid, rel)
    assert migrated == [f"images/{key}"]
    assert (root / "百科" / "images" / key).is_file()
    assert not (root / "images").exists()


def test_migrate_temp_filename_skips_existing_asset(ctx):
    """资产目录 images/ 已存在同名图片：仅修正引用为 images/<name>，不重复复制、不计迁移。"""
    sid, root, key = ctx
    # 资产根 images/ 下已存在同名文件（模拟此前已转存）
    (root / "images").mkdir(parents=True, exist_ok=True)
    (root / "images" / key).write_bytes(_PNG)
    md = f"![图]({key})"
    new_md, migrated = _migrate_session_images_in_md(md, root, sid)
    assert migrated == []
    assert f"![图](images/{key})" in new_md   # 引用被修正为可解析的 images/ 形式
    assert f"![图]({key})" not in new_md      # 原平铺名引用不再残留
