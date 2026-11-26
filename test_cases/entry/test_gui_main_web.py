"""test_gui_main_web.py — 纯 Web 服务模式入口（gui_main.main）前置检查测试

覆盖 specs/桌面应用壳与窗口生命周期.md 第 9 节的验收标准：
- 缺少 DASHSCOPE_API_KEY 时以明确错误退出
- 缺少索引数据库文件时以明确错误退出
- 正常启动：按 --port 绑定 ThreadingHTTPServer，expose_network 决定监听地址

HTTP 服务与模型列表刷新全部打桩，不真实监听/联网。
"""

import sys
from types import SimpleNamespace

import pytest

from sources.core import app_config
from sources.core import app_core
from sources.entry import gui_main
from sources.webui import app as webui_app


# ---- 前置检查 ----

class TestPrechecks:
    def test_missing_dashscope_key_exits(self, monkeypatch):
        monkeypatch.setattr(app_core, "get_dashscope_key", lambda: "")
        with pytest.raises(SystemExit, match="DASHSCOPE_API_KEY"):
            gui_main.main()

    def test_missing_index_db_exits(self, tmp_path, monkeypatch):
        monkeypatch.setattr(app_core, "get_dashscope_key", lambda: "test-key")
        monkeypatch.setattr(app_core, "DB_PATH", tmp_path / "不存在.db")
        with pytest.raises(SystemExit, match="索引数据库"):
            gui_main.main()


# ---- 正常启动（全部打桩）----

@pytest.fixture()
def web_harness(tmp_path, monkeypatch):
    db = tmp_path / "wiki_index.db"
    db.write_bytes(b"sqlite")
    monkeypatch.setattr(app_core, "get_dashscope_key", lambda: "test-key")
    # 其他模块可能清空 SDK 全局 key；启动检查必须以配置源为准。
    monkeypatch.setattr(app_core.dashscope, "api_key", None)
    monkeypatch.setattr(app_core, "DB_PATH", db)
    monkeypatch.setattr(app_core, "auto_refresh_model_lists_on_startup",
                        lambda: None)
    captured = {}

    class FakeServer:
        def __init__(self, addr, handler):
            captured["addr"] = addr
            captured["handler"] = handler

    monkeypatch.setattr(webui_app, "ThreadingHTTPServer", FakeServer)
    monkeypatch.setattr(webui_app, "_server_serve_loop",
                        lambda server, port, handler: captured.setdefault(
                            "served", port))
    monkeypatch.setattr(webui_app, "_lan_ip", lambda: "192.168.1.2")
    return captured


class TestWebModeStartup:
    def test_binds_default_loopback(self, web_harness, monkeypatch):
        monkeypatch.setattr(app_config, "get", lambda key: False)
        monkeypatch.setattr(sys, "argv", ["gui_main", "--port", "9999"])
        gui_main.main()
        assert web_harness["addr"] == ("127.0.0.1", 9999)
        assert web_harness["served"] == 9999

    def test_expose_network_binds_all_interfaces(self, web_harness, monkeypatch):
        monkeypatch.setattr(
            app_config, "get",
            lambda key: True if key == "expose_network" else None)
        monkeypatch.setattr(sys, "argv", ["gui_main"])
        gui_main.main()
        assert web_harness["addr"] == ("0.0.0.0", 50051)     # 默认端口 50051
        assert web_harness["handler"] is gui_main.Handler
