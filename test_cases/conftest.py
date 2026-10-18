"""pytest 公共配置。

把项目根目录加入 ``sys.path``，使 ``test_cases/`` 下的用例可直接
import 顶层模块（``editor_state`` / ``react_agent`` / ``webui.*``）。

同时提供 ``editor_state_module`` fixture：用例前后重置 editor_state 的
全局共享状态（单例），保证用例之间完全隔离。
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def editor_state_module():
    """重置并返回 editor_state 模块（用例间状态隔离）。"""
    from sources.core import editor_state

    editor_state.EditorState.reset()
    yield editor_state
    editor_state.EditorState.reset()
