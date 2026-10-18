"""webui.page — 根页面渲染。

读取 static/index.html 模板，注入：
  - __UI_PREFS_INJECT__ → 已保存的 UI 偏好（前端启动无闪烁还原）
  - __ASSET_VER__       → 静态资源版本（文件 mtime），改动即失效浏览器缓存
"""

import json

from sources.core.paths import STATIC_DIR

from .uiprefs import load_ui_prefs

_TEMPLATE = STATIC_DIR / "index.html"
_static_ver_cache = None


def _static_ver() -> str:
    """静态资源版本：取 static 下 js/css 的最大 mtime（进程内缓存）。"""
    global _static_ver_cache
    if _static_ver_cache is None:
        mt = 0
        for p in STATIC_DIR.iterdir():
            if p.suffix in (".js", ".css"):
                try:
                    mt = max(mt, int(p.stat().st_mtime))
                except OSError:
                    pass
        _static_ver_cache = str(mt)
    return _static_ver_cache


def _render_index_html():
    """把已保存的 UI 偏好注入根 HTML，供前端启动时同步读取（无闪烁）。"""
    prefs = load_ui_prefs()
    inject = (
        '<script>window.__UI_PREFS='
        + json.dumps(prefs, ensure_ascii=False)
        + ';</script>'
    )
    return (
        _TEMPLATE.read_text(encoding="utf-8")
        .replace("__UI_PREFS_INJECT__", inject)
        .replace("__ASSET_VER__", _static_ver())
    )
