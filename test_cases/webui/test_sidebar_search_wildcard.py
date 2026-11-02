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
