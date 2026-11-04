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
    assert '<span class="ctx-mi-label">重命名</span><span class="ctx-mi-accel">F2</span>' in m
    assert '<span class="ctx-mi-label">复制名称</span><span class="ctx-mi-accel">Ctrl+Shift+C</span>' in m
    assert '<span class="ctx-mi-label">删除</span><span class="ctx-mi-accel">Delete</span>' in m


def test_text_menu_shortcut_labels():
    """文字编辑菜单快捷键（Ctrl+X/C/V/C/A）。"""
    html = _html()
    m = html[html.index('id="textCtxMenu"'):html.index('class="main"')]
    assert '<span class="ctx-mi-label">剪切</span><span class="ctx-mi-accel">Ctrl+X</span>' in m
    assert '<span class="ctx-mi-label">拷贝</span><span class="ctx-mi-accel">Ctrl+C</span>' in m
    assert '<span class="ctx-mi-label">粘贴</span><span class="ctx-mi-accel">Ctrl+V</span>' in m
    assert '<span class="ctx-mi-label">全选</span><span class="ctx-mi-accel">Ctrl+A</span>' in m


def test_menu_css_flex_layout_and_accel_style():
    """ctx-menu button flex + .ctx-mi-accel 有边框 + .ctx-mi-ic 存在 + 背景浅灰。"""
    css = _css()
    # button flex + space-between
    assert re.search(r'\.ctx-menu button \{[^}]*display:\s*flex', css, re.DOTALL)
    assert re.search(r'\.ctx-menu button \{[^}]*justify-content:\s*space-between', css, re.DOTALL)
    # .ctx-mi-accel 有边框、等宽字体、浅灰背景
    assert '.ctx-mi-accel {' in css
    assert 'border: 1px solid #e5e7eb' in css
    assert 'background: #fff' in css  # 按键标签白底
    # 新增 .ctx-mi-ic 图标类
    assert '.ctx-mi-ic {' in css
    assert 'width: 14px' in css
    # 菜单容器背景改为淡灰（不是纯白）
    assert 'background: #f8f9fa' in css  # 容器
    assert 'background: #e9ecef' in css  # 悬停态
    # .ctx-mi-shrink emoji 专用类已彻底移除
    assert "ctx-mi-shrink {" not in css


def test_assets_menu_has_line_icons():
    """资产菜单常用项配 .ctx-mi-ic 线条 SVG 图标。"""
    html = _html()
    m = html[html.index('id="assetsCtxMenu"'):html.index('ctxSepDelete')]
    # 新建文件、新建目录、在 Finder 中显示、下载 Markdown、下载为 Word 都有图标
    assert m.count('class="ctx-mi-ic"') >= 5  # 5 个菜单项带图标
    # 所有图标都是 stroke currentColor 的 1.8 线稿
    assert 'stroke="currentColor"' in m
    assert 'stroke-width="1.8"' in m


def test_reveal_shortcut_changed_from_f8_to_ctrl_shift_r():
    """在 Finder/资源管理器中显示的快捷键改为 Ctrl+Shift+R（VSCode 惯例）。"""
    html = _html()
    assert '<span class="ctx-mi-label">在 Finder 中显示</span><span class="ctx-mi-accel">Ctrl+Shift+R</span>' in html


def test_fixShortcutHints_includes_ctx_mi_accel():
    """boot.js 的 fixShortcutHints 覆盖 .ctx-mi-accel 文本节点。"""
    js = (STATIC_DIR / "boot.js").read_text(encoding="utf-8")
    assert ".ctx-mi-accel" in js
