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
"""test_md_parser.py — md_parser（Raw 下 .md 透传到 Wiki/source）测试

覆盖 specs/文档解析与格式转换.md 与 word_to_md 对齐的 md 分支行为：
- 正文/表格结构原样保留，不做清洗；非中文外文附中文翻译（代码块/网址不翻译）
- 本地图片复制到 images/<文档stem>/ 并改写引用为相对路径，追加视觉模型
  描述（结构图追加 Mermaid 源码块）
- 网络图片 / 缺失文件 / 非图片扩展名的引用原样保留
- 同名同内容幂等复用；同名不同内容追加序号；同一图片多次引用只复制一次
- convert_all 只处理 .md、跳过 ~$ 与点开头文件，返回 (成功数, 失败列表)

视觉模型描述器与翻译器均以假对象替换，离线运行。
"""

import os
from pathlib import Path

import pytest

from sources.docproc import image_describer
from sources.docproc import md_parser
from sources.docproc import word_to_md


# ---- 路径与假描述器 ----

@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """把 md_parser 的输出目录绑到临时 Wiki，并替换图片描述器/翻译器单例。"""
    out_dir = tmp_path / "Wiki" / "source"
    images_root = tmp_path / "Wiki" / "images"
    monkeypatch.setattr(md_parser, "OUT_DIR", out_dir)
    monkeypatch.setattr(md_parser, "IMAGES_ROOT", images_root)

    class FakeDescriber:
        def __init__(self):
            self.calls = []
            self.next_desc = "一段图片描述"

        def describe(self, path, blob):
            self.calls.append(path.name)
            return self.next_desc

    fake = FakeDescriber()
    monkeypatch.setattr(image_describer, "get_image_describer", lambda: fake)

    class FakeTranslator:
        def translate_all(self, texts):
            return {}

    monkeypatch.setattr(word_to_md, "get_translator", lambda: FakeTranslator())
    return out_dir, images_root, fake


def _run(sandbox, tmp_path, name, content, images=()):
    """构造 Raw 侧输入并执行 process_one，返回输出 md 文本。"""
    raw_dir = tmp_path / "Raw"
    raw_dir.mkdir(exist_ok=True)
    for img_name, payload in images:
        (raw_dir / img_name).write_bytes(payload)
    md = raw_dir / name
    md.write_text(content, encoding="utf-8")
    md_parser.process_one(md)
    return (sandbox[0] / name).read_text(encoding="utf-8")


# ---- 正文透传 ----

class TestPassthrough:
    def test_text_and_table_preserved(self, sandbox, tmp_path):
        out = _run(sandbox, tmp_path, "笔记.md",
                   "# 标题\n\n正文保留。\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n")
        assert "# 标题" in out
        assert "正文保留。" in out
        assert "| a | b |" in out

    def test_output_named_same_as_input(self, sandbox, tmp_path):
        _run(sandbox, tmp_path, "同名.md", "内容")
        assert (sandbox[0] / "同名.md").is_file()


# ---- 正文附中文翻译 ----

class TestTranslation:
    def test_processor_translates_markdown_body(self, sandbox, tmp_path,
                                                 monkeypatch):
        """知识库 md 解析：正文/表格外文附译，代码块与管道表格结构不变。"""
        class AnnotatingTranslator:
            def translate_all(self, texts):
                return {t: t.replace("Hello", "Hello（你好）") for t in texts}

        monkeypatch.setattr(word_to_md, "get_translator",
                            lambda: AnnotatingTranslator())
        out = _run(sandbox, tmp_path, "t.md",
                   "# Hello\n\n| Name | Note |\n| --- | --- |\n| Hello | 中文 |\n"
                   "\n```python\nprint(\"Hello\")\n```\n")
        assert "# Hello（你好）" in out
        assert "| Hello（你好） | 中文 |" in out
        assert "<table" not in out          # 管道表格不转 HTML
        assert 'print("Hello")' in out      # 代码块不翻译


# ---- 本地图片处理 ----

class TestLocalImages:
    def test_image_copied_and_ref_rewritten(self, sandbox, tmp_path):
        out_dir, images_root, fake = sandbox
        out = _run(sandbox, tmp_path, "报告.md", "![猫](cat.png)\n",
                   images=[("cat.png", b"\x89PNG-cat")])
        stem_dir = images_root / "报告"
        assert (stem_dir / "cat.png").read_bytes() == b"\x89PNG-cat"   # 复制落盘
        rel = Path(os.path.relpath(stem_dir, out_dir)).as_posix()      # 正斜杠引用
        assert f"![猫]({rel}/cat.png)" in out                           # 引用改写
        assert "> **图片描述**（猫）：一段图片描述" in out               # 描述追加
        assert fake.calls == ["cat.png"]

    def test_title_preserved_in_rewritten_ref(self, sandbox, tmp_path):
        out = _run(sandbox, tmp_path, "d.md", '![a](x.png "标题")\n',
                   images=[("x.png", b"\x89PNG-x")])
        assert '"标题"' in out

    def test_multiline_desc_quoted_line_by_line(self, sandbox, tmp_path):
        """多行描述逐行补引用前缀，后续行不得脱离描述引用块。"""
        _, _, fake = sandbox
        fake.next_desc = "1. 整体内容与主题：\n画面说明文字。\n\n2. 可见文字：\n- 标题"
        out = _run(sandbox, tmp_path, "多行.md", "![图](a.png)\n",
                   images=[("a.png", b"\x89PNG-a")])
        assert "> **图片描述**（图）：1. 整体内容与主题：" in out
        assert "> 画面说明文字。" in out
        assert "> 2. 可见文字：" in out
        assert "> - 标题" in out
        assert "\n\n画面说明文字。" not in out

    def test_mermaid_desc_appends_code_block(self, sandbox, tmp_path):
        _, _, fake = sandbox
        fake.next_desc = "```mermaid\ngraph LR\nA-->B\n```"
        out = _run(sandbox, tmp_path, "流程.md", "![框图](f.png)\n",
                   images=[("f.png", b"\x89PNG-f")])
        assert "结构图" in out
        assert "```mermaid" in out and "A-->B" in out

    def test_same_image_referenced_twice_copied_once(self, sandbox, tmp_path):
        """同一图片多次引用只复制一次（目标复用）；描述按引用逐处追加。

        （视觉模型侧有 md5 缓存兜底，重复 describe 不会产生重复模型调用。）
        """
        _, images_root, fake = sandbox
        out = _run(sandbox, tmp_path, "d.md", "![一](p.png)\n\n![二](p.png)\n",
                   images=[("p.png", b"\x89PNG-p")])
        files = list((images_root / "d").iterdir())
        assert [f.name for f in files] == ["p.png"]         # 只复制一份
        assert fake.calls == ["p.png", "p.png"]             # 每处引用各描述一次
        assert out.count("一段图片描述") == 2                 # 两处引用都追加描述

    def test_same_name_same_content_reused(self, sandbox, tmp_path):
        """同名且内容相同视为同一图片：幂等复用，不追加序号。"""
        _, images_root, _ = sandbox
        raw_dir = tmp_path / "Raw"
        raw_dir.mkdir()
        (raw_dir / "a.png").write_bytes(b"\x89PNG-same")
        md = raw_dir / "d.md"
        md.write_text("![x](a.png)\n", encoding="utf-8")
        md_parser.process_one(md)
        md_parser.process_one(md)                           # 二次重建
        files = list((images_root / "d").iterdir())
        assert [f.name for f in files] == ["a.png"]         # 不产生 a_2.png

    def test_same_name_diff_content_gets_suffix(self, sandbox, tmp_path):
        """同名不同内容才追加序号，避免相互覆盖。"""
        _, images_root, _ = sandbox
        raw_dir = tmp_path / "Raw"
        raw_dir.mkdir()
        (raw_dir / "a.png").write_bytes(b"\x89PNG-old")
        md = raw_dir / "d.md"
        md.write_text("![x](a.png)\n", encoding="utf-8")
        md_parser.process_one(md)
        (raw_dir / "a.png").write_bytes(b"\x89PNG-new")     # 内容变化
        md_parser.process_one(md)
        names = sorted(f.name for f in (images_root / "d").iterdir())
        assert names == ["a.png", "a_2.png"]


# ---- 原样保留 ----

class TestKeepAsIs:
    @pytest.mark.parametrize("src", [
        "https://a.com/x.png",      # 网络图片
        "data:image/png;base64,AA",  # 内联 dataURL
        "missing.png",              # 引用文件不存在
        "doc.txt",                  # 非图片扩展名
    ])
    def test_ref_kept_untouched(self, sandbox, tmp_path, src):
        _, _, fake = sandbox
        line = f"![alt]({src})"
        out = _run(sandbox, tmp_path, "d.md", line + "\n")
        assert line in out
        assert fake.calls == []                             # 不调用视觉模型
        assert "图片描述" not in out


# ---- 批量入口 ----

class TestConvertAll:
    def test_filters_and_counts(self, sandbox, tmp_path, monkeypatch):
        raw_dir = tmp_path / "Raw"
        raw_dir.mkdir()
        (raw_dir / "a.md").write_text("甲", encoding="utf-8")
        (raw_dir / "b.md").write_text("乙", encoding="utf-8")
        (raw_dir / "~$lock.md").write_text("锁", encoding="utf-8")
        (raw_dir / ".hidden.md").write_text("隐", encoding="utf-8")
        (raw_dir / "c.docx").write_bytes(b"PK")

        ok, failed = md_parser.convert_all(raw_dir)
        assert (ok, failed) == (2, [])
        assert (sandbox[0] / "a.md").is_file()
        assert (sandbox[0] / "b.md").is_file()
        assert not (sandbox[0] / "~$lock.md").exists()
        assert not (sandbox[0] / ".hidden.md").exists()

    def test_empty_dir_returns_zero(self, sandbox, tmp_path):
        raw_dir = tmp_path / "Raw"
        raw_dir.mkdir()
        assert md_parser.convert_all(raw_dir) == (0, [])
