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
