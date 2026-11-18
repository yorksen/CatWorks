"""webui.page 模块测试。

覆盖 specs/界面布局与偏好持久化.md 的验收标准：
- _render_index_html 注入 __UI_PREFS（避免闪烁）
- _render_index_html 注入 __ASSET_VER__（缓存破坏）
"""

import json
import os

import pytest

from sources.webui import page


@pytest.fixture()
def static_dir(tmp_path, monkeypatch):
    """创建临时 static 目录并替换 _TEMPLATE / STATIC_DIR。"""
    d = tmp_path / "static"
    d.mkdir()
    (d / "index.html").write_text(
        "<html><head></head><body>__UI_PREFS_INJECT__<script src=\"app.js?v=__ASSET_VER__\"></script></body></html>",
        encoding="utf-8")
    (d / "app.js").write_text("console.log(1)", encoding="utf-8")
    (d / "app.css").write_text("body{}", encoding="utf-8")
    monkeypatch.setattr(page, "_TEMPLATE", d / "index.html")
    monkeypatch.setattr(page, "STATIC_DIR", d)
    return d


def test_render_injects_ui_prefs(static_dir, monkeypatch):
    """渲染结果包含 window.__UI_PREFS 注入（上次会话 + 该会话的输入区配置）。"""
    monkeypatch.setattr(page, "load_last_session_id", lambda: "s1")
    monkeypatch.setattr(page, "load_session_prefs",
                        lambda sid: {"mode": "hybrid", "webSearch": True})
    html = page._render_index_html()
    assert "window.__UI_PREFS=" in html
    assert '"sessionId": "s1"' in html
    assert '"prefs":' in html
    assert '"mode": "hybrid"' in html
    assert '"webSearch": true' in html
    assert "__UI_PREFS_INJECT__" not in html


def test_render_injects_asset_ver(static_dir):
    """渲染结果包含 __ASSET_VER__（js/css 最大 mtime）。"""
    html = page._render_index_html()
    assert "__ASSET_VER__" not in html
    # 版本号应替换到 script 标签中
    assert "app.js?v=" in html
    ver = html.split("app.js?v=")[1].split('"')[0]
    assert ver.isdigit()


def test_asset_ver_updates_when_static_changes(static_dir):
    """版本号不进程内缓存：静态文件 mtime 变化后立即换新版本（避免浏览器用旧脚本）。"""
    v1 = page._static_ver()
    target = static_dir / "app.css"
    os.utime(target, (target.stat().st_mtime + 10, target.stat().st_mtime + 10))
    assert page._static_ver() != v1


def test_render_missing_template_raises(static_dir):
    """模板缺失时抛出异常（由调用方处理）。"""
    (static_dir / "index.html").unlink()
    with pytest.raises(OSError):
        page._render_index_html()
