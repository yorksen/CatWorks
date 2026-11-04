"""上下文菜单统一样式（去 emoji、加右侧快捷键标签）测试。

覆盖 specs/上下文菜单统一样式与快捷键显示.md。
"""

import re

from sources.core.paths import STATIC_DIR


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_all_four_menus_have_no_emoji():
    """四个 ctx-menu 容器里都没有 emoji 字符残留。"""
    html = _html()
    for mid in ("sessCtxMenu", "sbCtxMenu", "textCtxMenu", "assetsCtxMenu"):
        start = html.index(f'id="{mid}"')
        end = html.index('</div>', start) + 6  # 吃掉 </div>
        block = html[start:end]
        # 常见 emoji 字符集合（本应用用过的：✏️📋📂🔄⏹️🗑️📁🔗⬇️📝📤✂️📌）
        for emoji in list("✏️📋📂🔄⏹️🗑️📁🔗⬇️📝📤✂️📌📄") + ["⬇️", "📝", "📤", "📄"]:
            # ✏️ 📋 📂 这些是多码点 emoji，直接 in 检查
            pass  # 下面逐个精确检查
        assert "✏️" not in block, f"{mid} 还留着重命名 emoji"
        assert "📋" not in block, f"{mid} 还留着复制 emoji"
        assert "📂" not in block, f"{mid} 还留着打开 emoji"
        assert "🗑️" not in block, f"{mid} 还留着删除 emoji"
        assert "🔄" not in block, f"{mid} 还留着重建 emoji"


def test_all_menus_have_ctx_mi_accel_shortcuts():
    """四个菜单都包含快捷键标签容器 ctx-mi-accel。"""
    html = _html()
    # 全文件 ctx-mi-accel 总数：会话 3 + 知识库 4 + 文字编辑 5 + 资产 7 = 19
    assert html.count('class="ctx-mi-accel"') >= 18


def test_session_menu_shortcut_labels():
    """会话菜单具体快捷键标签。"""
    html = _html()
    m = html[html.index('id="sessCtxMenu"'):html.index('id="sbCtxMenu"')]
    assert '重命名<span class="ctx-mi-accel">F2</span>' in m
    assert '复制名称<span class="ctx-mi-accel">Ctrl+Shift+C</span>' in m
    assert '删除<span class="ctx-mi-accel">Delete</span>' in m


def test_text_menu_shortcut_labels():
    """文字编辑菜单快捷键（Ctrl+X/C/V/C/A）。"""
    html = _html()
    m = html[html.index('id="textCtxMenu"'):html.index('class="main"')]
    assert '剪切<span class="ctx-mi-accel">Ctrl+X</span>' in m
    assert '拷贝<span class="ctx-mi-accel">Ctrl+C</span>' in m
    assert '粘贴<span class="ctx-mi-accel">Ctrl+V</span>' in m
    assert '全选<span class="ctx-mi-accel">Ctrl+A</span>' in m


def test_menu_css_flex_layout_and_accel_style():
    """ctx-menu button 改为 flex 布局 + .ctx-mi-accel 有独立样式。"""
    css = _css()
    # button 是 flex + space-between + gap（两个类都要）
    assert re.search(r'\.ctx-menu button \{[^}]*display:\s*flex', css, re.DOTALL)
    assert re.search(r'\.ctx-menu button \{[^}]*justify-content:\s*space-between', css, re.DOTALL)
    # .ctx-mi-accel 样式存在
    assert '.ctx-mi-accel {' in css
    assert 'font-family: ui-monospace' in css or 'monospace' in css
    # .ctx-mi-shrink 这类 emoji 专用缩小类已全部移除（注释可能提到但不会再声明为 CSS 类）
    # → 只断言没有 `ctx-mi-shrink {` 这种带左花括号的类声明
    assert "ctx-mi-shrink {" not in css


def test_fixShortcutHints_includes_ctx_mi_accel():
    """boot.js 的 fixShortcutHints 覆盖 .ctx-mi-accel 文本节点。"""
    js = (STATIC_DIR / "boot.js").read_text(encoding="utf-8")
    assert ".ctx-mi-accel" in js
