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
"""webui 侧栏搜索框通配符支持静态用例。

覆盖 specs/done/会话管理.md §1.8 与 specs/done/知识库文件管理.md §7：
- app-core.js 提供唯一的 matchWildcard（* → 任意长度、? → 单个字符、大小写不敏感）；
- 会话搜索与知识库搜索（列表渲染 + 全选可见项判定）均改用它；
- 不再残留旧的 includes 子串匹配实现。
"""

from sources.core.paths import STATIC_DIR


def _js(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_match_wildcard_helper_defined_once():
    core = _js("app-core.js")
    assert "function matchWildcard(text, pattern) {" in core
    # 通配符转义与替换：先整体转义正则元字符，再把 \\* / \\? 换成 .* / .
    assert "p.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&')" in core
    assert "escaped.replace(/\\\\\\*/g, '.*').replace(/\\\\\\?/g, '.')" in core
    assert "return rx.test(text || '');" in core
    # 其他脚本不重复定义
    for f in ("sessions.js", "app-history.js"):
        assert "function matchWildcard(" not in _js(f)


def test_session_search_uses_wildcard():
    js = _js("sessions.js")
    assert "sessions.filter(s => matchWildcard(s.name || '', _sessFilter))" in js
    assert ".includes(_sessFilter)" not in js


def test_kb_search_uses_wildcard():
    js = _js("app-history.js")
    # 列表渲染与全选/反选的可见项判定都需使用同一匹配规则
    assert js.count("rawFiles.filter(n => matchWildcard(n, fileFilter))") == 2
    assert ".includes(fileFilter)" not in js


def test_kb_search_input_reset_on_startup():
    """启动即清空知识库搜索框，避免 WebKit 恢复的表单值与未筛选列表错位。"""
    js = _js("app-history.js")
    marker = "搜索条件不跨刷新持久化"
    assert marker in js
    tail = js[js.index(marker):]
    assert "input.value = '';" in tail
    assert "fileFilter = '';" in tail
    assert js.index(marker) < js.index("input.addEventListener('input'")
