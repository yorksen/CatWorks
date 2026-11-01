"""拖拽把手五点圆珠样式（static/app.css）测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- 四个拖拽把手（sb/assets/editor/chat）图形为统一的五点圆珠（圆点非长条），
  与滚动条长条形态区分
- 悬停/拖拽时变紫并整体放大
"""

from sources.core.paths import STATIC_DIR


def _css() -> str:
    return (STATIC_DIR / "app.css").read_text(encoding="utf-8")


def test_all_resizers_share_dot_glyph():
    """四处把手 ::before 共用同一条圆点基础规则（圆点 + 淡灰底色）。"""
    css = _css()
    assert (".sb-resizer::before, .assets-resizer::before, "
            ".editor-resizer::before, .chat-resizer::before") in css
    assert "border-radius: 50%" in css
    assert "#b8bfd8" in css


def test_dot_glyph_cluster_directions():
    """竖向把手 box-shadow 纵向投射圆点，chat-resizer 横向投射。"""
    css = _css()
    # 竖向：中心点上下各两颗（±8.1px / ±16.2px）
    assert "0 -16.2px 0 #b8bfd8" in css
    assert "0 16.2px 0 #b8bfd8" in css
    # 横向（chat-resizer）：中心点左右各两颗
    assert "-16.2px 0 0 #b8bfd8" in css
    assert "16.2px 0 0 #b8bfd8" in css


def test_hover_dragging_highlight():
    """悬停/拖拽态变紫并整体放大（scale 1.25）。"""
    css = _css()
    assert ".sb-resizer:hover::before" in css
    assert ".chat-resizer.dragging::before" in css
    assert "scale(1.25)" in css
    assert "0 -16.2px 0 #667eea" in css
    assert "-16.2px 0 0 #667eea" in css
