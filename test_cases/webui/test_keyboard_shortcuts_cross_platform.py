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
"""快捷键跨平台统一测试（specs/快捷键跨平台统一.md）。

覆盖：
- doc-editor.js 事件层：用 _modKey(e) + html.is-mac/is-win 平台打标判定，
  Windows 上 metaKey（WinKey）不会被当成 Cmd 触发快捷键
- boot.js fixShortcutHints：双写格式正则优先于单修饰符正则，避免 Ctrl+P / Ctrl+P 残留
- doc-editor.js 动态注入工具条后调用 window.fixShortcutHints(content)
"""

import re

from sources.core.paths import STATIC_DIR


def _js(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


# ===== doc-editor.js 事件层 =====


def _keydown_block() -> str:
    """取出 _docEditorKeydown 函数体。"""
    js = _js("doc-editor.js")
    start = js.index("function _docEditorKeydown")
    return js[start:start + 12000]


def test_platform_based_modkey_not_event_based():
    """修饰键判定基于 html.is-mac 打标而非 e.metaKey，Windows 上 WinKey 不会触发应用快捷键。"""
    js = _js("doc-editor.js")
    # 不再有 const mac = e.metaKey && !e.ctrlKey / const ctrl = e.ctrlKey && !e.metaKey 旧写法
    assert "const mac = e.metaKey && !e.ctrlKey" not in js
    assert "const ctrl = e.ctrlKey && !e.metaKey" not in js
    # 有新方案：_IS_MAC 常量 + _modKey(e) 函数
    assert "const _IS_MAC = document.documentElement.classList.contains('is-mac')" in js
    assert "function _modKey(e)" in js
    # _modKey 在 Mac 上 metaKey||ctrlKey 双轨，Windows 上只认 ctrlKey
    assert "if (_IS_MAC) return e.metaKey || e.ctrlKey;" in js
    assert "return e.ctrlKey;" in js


def test_mod_key_used_in_all_shortcut_branches():
    """所有快捷键分支统一用 mod = _modKey(e)，不再出现 (mac || ctrl)。"""
    b = _keydown_block()
    assert "const mod = _modKey(e);" in b
    # 不再有任何直接引用 mac / ctrl 变量
    assert "(mac || ctrl)" not in b
    assert "if (mod && k === 'z'" in b  # undo
    assert "if (mod && k === 'y'" in b  # redo
    assert "if (mod && k === 's'" in b  # save
    assert "if (mod && !e.altKey && !e.shiftKey && k === 'b'" in b  # bold


def test_preview_keydown_uses_modkey():
    """_docPreviewKeydown 也统一用 _modKey(e)。"""
    js = _js("doc-editor.js")
    idx = js.index("function _docPreviewKeydown")
    block = js[idx:idx + 800]
    assert "!_modKey(e)" in block
    assert "const mac = e.metaKey && !e.ctrlKey" not in block


def test_ul_ol_shift_lo_dual_track():
    """ul = Ctrl/⌘+Shift+L、ol = Ctrl/⌘+Shift+O（tooltip 里硬写 Ctrl 前缀，boot.js 替换成当前平台）。"""
    b = _keydown_block()
    assert "if (mod && e.shiftKey && !e.altKey && k === 'l')" in b
    assert "if (mod && e.shiftKey && !e.altKey && k === 'o')" in b
    # tooltip 写的是 Ctrl 前缀，boot.js 自动替换成当前平台
    js = _js("doc-editor.js")
    assert "'ul', '无序列表 (Ctrl+Shift+L)'" in js
    assert "'ol', '有序列表 (Ctrl+Shift+O)'" in js


# ===== boot.js 显示层统一 =====


def test_fixShortcutHints_is_global_function_not_IIFE():
    """fixShortcutHints 挂载到 window 上，不是闭包 IIFE，供动态注入模块调用。"""
    js = _js("boot.js")
    assert "window.fixShortcutHints = function (root) {" in js
    assert "(function fixShortcutHints()" not in js  # 旧 IIFE 删掉了
    # 启动时仍会跑一次（对静态 HTML）
    assert "window.addEventListener('DOMContentLoaded'" in js
    # 静态调用 window.fixShortcutHints()
    assert re.search(r"DOMContentLoaded.*?window\.fixShortcutHints\(\)", js, re.DOTALL)


def _first_repl_line(block: str) -> str:
    """从 REPLACEMENTS 正则块里取出第一条真正的 [regex, rep] 定义行。"""
    for line in block.split('\n'):
        s = line.strip()
        if s.startswith('[') and "regex" not in s.lower():
            return s
    return ""


def test_both_platform_repl_tables_have_double_write_first():
    """双写格式正则必须在单修饰符之前——不然 ⌘P / Ctrl+P 先被转成 Ctrl+P / Ctrl+P 就没法再压缩。"""
    js = _js("boot.js")
    # Windows 分支
    m_win = re.search(r"] : \[(.*?)\];", js, re.DOTALL)
    assert m_win, "没找到 Windows 分支 REPLACEMENTS"
    win_block = m_win.group(1)
    first_win = _first_repl_line(win_block)
    # 第一条规则同时含 ⌘ 和 / 和 Ctrl（说明是双写格式）
    assert '⌘' in first_win and '/' in first_win and 'Ctrl' in first_win, f"Windows 第一条不是双写格式: {first_win!r}"
    # Mac 分支同理
    m_mac = re.search(r"const REPLACEMENTS = isMac \? \[(.*?)\] :", js, re.DOTALL)
    assert m_mac
    mac_block = m_mac.group(1)
    first_mac = _first_repl_line(mac_block)
    assert 'Ctrl' in first_mac and '/' in first_mac and '⌘' in first_mac, f"Mac 第一条不是双写格式: {first_mac!r}"


def test_doc_editor_calls_fixShortcutHints_after_inject():
    """工具条 innerHTML 注入后立刻对 content 子树调用 window.fixShortcutHints。"""
    js = _js("doc-editor.js")
    # 在 innerHTML 赋值之后紧接着调用
    idx = js.index("content.innerHTML =")
    snippet = js[idx:idx + 600]
    assert "window.fixShortcutHints(content);" in snippet


def test_fixShortcutHints_handles_all_cases():
    """覆盖 title / aria-label 属性 + .assets-title-hint 文本节点。"""
    js = _js("boot.js")
    assert "allEls.forEach(el => { el.title = _apply(el.title); });" in js
    assert "ariaEls.forEach(el => { el.setAttribute('aria-label'" in js
    assert ".assets-title-hint, .assets-title" in js
    assert "cn.nodeValue = _apply(cn.nodeValue || '')" in js
