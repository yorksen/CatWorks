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
"""Markdown 代码块语法高亮静态用例。

覆盖 specs/done/Markdown代码块语法高亮.md 的 AC-1～AC-13 中可在源码层验证的条目：
- 围栏语言输出为安全化的 language-<lang> class（AC-1 / AC-3 / AC-4 / AC-11）；
- mermaid 围栏不进入高亮（AC-5）；
- `_highlightCode` 的库缺失降级、异常兜底、大小/行数保护与幂等标记（AC-8 / AC-9）；
- `_decorateMarkdown` 统一后处理，覆盖聊天定稿与全部文档渲染入口（AC-2 / AC-10）；
- 本地资源与版本参数、无外部 CDN（AC-7 / AC-13）；
- 黑框样式不变、token 配色存在（AC-6 / AC-12）。
"""

import re

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _func(src, name):
    m = re.search(r"(?:async )?function " + re.escape(name) + r"\([^)]*\) \{.*?\n\}", src, re.S)
    assert m, f"未找到函数 {name}"
    return m.group(0)


def test_fence_emits_sanitized_language_class():
    """AC-1 / AC-11：保留语言用于高亮，字符白名单防止属性注入。"""
    src = _read("doc-view.js")
    assert "const hlLang = lang.replace(/[^\\w+#.-]/g, '').slice(0, 32);" in src
    assert "' class=\"language-' + hlLang + '\"'" in src
    assert "'<div class=\"mermaid\">' + buf.join('\\n') + '</div>'" in src


def test_mermaid_fence_is_not_highlighted():
    """AC-5：mermaid 分支直接返回图表占位，不生成 language class。"""
    src = _read("doc-view.js")
    fence = src[src.index("if (fenceOpen)"):src.index("const h = line.match")]
    assert "lang === 'mermaid'" in fence
    assert 'class="mermaid"' in fence
    assert fence.count('class="language-') == 1


def test_highlight_code_guards_missing_library_and_errors():
    """AC-8：库缺失静默返回，单块异常不影响阅读。"""
    body = _func(_read("doc-view.js"), "_highlightCode")
    assert "typeof hljs === 'undefined' || !hljs.highlightElement" in body
    assert "hljs.highlightElement(code)" in body
    assert "catch (e)" in body
    assert "code.dataset.hljsDone === '1'" in body


def test_highlight_code_only_targets_language_blocks():
    """AC-3 / AC-4：只处理带语言 class 的 pre>code，其余保持原样。"""
    body = _func(_read("doc-view.js"), "_highlightCode")
    assert "querySelectorAll('pre > code[class*=\"language-\"]')" in body
    assert "code.dataset.hljsDone = '1'" in body


def test_highlight_code_skips_oversized_block():
    """AC-9：超大代码块跳过高亮，避免阻塞界面。"""
    src = _read("doc-view.js")
    assert "const _HLJS_MAX_CHARS = 200000;" in src
    assert "const _HLJS_MAX_LINES = 5000;" in src
    body = _func(src, "_highlightCode")
    assert "text.length > _HLJS_MAX_CHARS" in body
    assert "text.split('\\n').length > _HLJS_MAX_LINES" in body


def test_decorate_markdown_runs_fallback_mermaid_and_highlight():
    body = _func(_read("doc-view.js"), "_decorateMarkdown")
    order = [body.index("_attachAssetImgFallbacks(root)"),
             body.index("_renderMermaid(root)"),
             body.index("_highlightCode(root)")]
    assert order == sorted(order)


def test_all_document_render_sites_share_decorator():
    """AC-2：资产浏览、预览、知识库、外部文本与 LLM 刷新均走统一后处理。"""
    src = _read("doc-editor.js")
    assert src.count("_decorateMarkdown(") == 5
    assert "_renderMermaid(" not in src
    assert "_attachAssetImgFallbacks(" not in src


def test_chat_highlight_only_after_finalize():
    """AC-10：聊天只在 finalize_answer 后高亮一次，流式增量不重复处理。

    历史重放改走延后队列（_decorateMarkdownDeferred），最终仍由
    _decorateMarkdown 统一装饰，因此 app-core 内共有两处调用。
    """
    src = _read("app-core.js")
    assert src.count("_decorateMarkdown(") == 2
    assert "_highlightCode(" not in src
    seg = src[src.index("case 'finalize_answer'"):src.index("case 'error'")]
    assert "if (rec.replaying) _decorateMarkdownDeferred(rec.curBlock);" in seg
    assert "else _decorateMarkdown(rec.curBlock);" in seg


def test_highlight_js_is_bundled_locally_with_version_param():
    """AC-7 / AC-13：本地打包、defer 加载、带缓存版本参数，无外部 CDN。"""
    html = _read("index.html")
    assert '<script defer src="/static/highlight.min.js?v=__ASSET_VER__"></script>' in html
    assert html.index("mermaid.min.js") < html.index("highlight.min.js")
    assert "cdn.jsdelivr" not in html and "unpkg.com" not in html

    lib = (STATIC_DIR / "highlight.min.js").read_text(encoding="utf-8")
    assert len(lib) > 100000
    assert "Highlight.js v11.11.1" in lib
    assert "BSD-3-Clause" in lib
    assert "var hljs=" in lib


def test_theme_keeps_dark_box_but_adds_token_colors():
    """AC-6 / AC-12：黑框背景不变，只追加 token 配色并让 .hljs 透明。"""
    css = _read("app.css")
    assert ".doc-content pre { background: #1e293b;" in css
    assert ".msg-answer pre { background: #1e293b;" in css
    assert ".doc-content pre code.hljs, .msg-answer pre code.hljs" in css
    assert "background: transparent" in css
    assert "background: #0d1117" not in css
    for token in (".hljs-keyword", ".hljs-string", ".hljs-comment",
                  ".hljs-number", ".hljs-title"):
        assert token in css
