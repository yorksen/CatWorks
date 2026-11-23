"""工具调用真实性校验测试（specs/done/工具调用真实性约束.md）。

覆盖验收标准：
- AC-3 声称文件写操作完成但本轮无成功 file 工具结果 → retract + 如实说明；
- AC-4 声称图片/视频/媒体处理完成但无对应成功结果 → 同上；
- AC-5 本轮写工具失败、回答却声称成功 → 同上，并带失败原因；
- AC-6 不发起重跑：同一轮 agent 只被调用一次；
- AC-7 普通回答不含完成声明时事件序列不变；
- AC-8 正文复述工具轨迹 → 按违规处理；
- AC-9 同域有成功工具结果时正常 finalize；
- AC-10 同步 run_query 同样校验；
- AC-13 delete_session_file 纳入 file 域：成功不拦截，失败声称成功被拦截；
- AC-1 系统提示包含动作真实性铁律，豁免已限定为只读场景。

所有 agent 调用均由假 agent 隔离，不发生真实网络访问。
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from sources.agents import react_agent as ra
from sources.core import prompts


class _FakeStreamAgent:
    """假流式 agent：回放预设事件序列，并统计调用次数。"""

    def __init__(self, stream_fn):
        self._stream_fn = stream_fn
        self.calls = 0

    def astream_events(self, payload, version=None, config=None):
        self.calls += 1
        return self._stream_fn()


class _FakeInvokeAgent:
    """假同步 agent：返回预设消息列表。"""

    def __init__(self, result):
        self.result = result

    def invoke(self, payload, config=None):
        return self.result


def _ai(content="", tool_calls=None):
    return SimpleNamespace(type="ai", content=content, tool_calls=tool_calls or [])


def _tool_msg(name, content):
    return SimpleNamespace(type="tool", name=name, content=content)


def _events(*items):
    async def _gen():
        for it in items:
            yield it

    return _gen


def _final(content):
    return {"event": "on_chat_model_end",
            "data": {"output": SimpleNamespace(tool_calls=[], content=content)}}


def _tool_call(name, inp=None):
    return {"event": "on_tool_start", "name": name, "data": {"input": inp or {}}}


def _tool_end(name, out):
    return {"event": "on_tool_end", "name": name,
            "data": {"output": SimpleNamespace(content=out)}}


def _run_stream(monkeypatch, agent):
    monkeypatch.setattr(ra, "get_agent", lambda **kwargs: agent)

    async def _collect():
        return [ev async for ev in ra.stream_query("问题")]

    return asyncio.run(_collect())


@pytest.fixture(autouse=True)
def _clean_ctx():
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)
    yield
    ra._reset_metadata_ctx()
    ra._reset_file_ops_ctx()
    ra._set_assets_root(None)
    ra._set_session_id(None)


# ---- AC-3 / AC-4 / AC-5：虚假完成声明被拦截

def test_file_claim_without_tool_is_retracted(monkeypatch):
    """声称已插入但本轮没有任何工具结果：retract + 如实说明。"""
    agent = _FakeStreamAgent(_events(_final("两张图已插入到「深圳时刻」章节开头")))
    events = _run_stream(monkeypatch, agent)

    types = [e["type"] for e in events]
    assert "retract" in types
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert len(finals) == 1
    assert "不能确认已完成" in finals[0]["text"]
    assert "已插入" not in finals[0]["text"]


def test_short_claim_after_correction_is_retracted(monkeypatch):
    """用户指出没做后，回答「现在真插了」但没有工具结果：同样拦截。"""
    agent = _FakeStreamAgent(_events(_final("现在真插了，刚验证过：")))
    events = _run_stream(monkeypatch, agent)
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "不能确认已完成" in finals[0]["text"]


def test_failed_tool_then_claim_is_retracted(monkeypatch):
    """写工具失败但回答声称成功：拦截并给出真实失败原因。"""
    agent = _FakeStreamAgent(_events(
        _tool_call("patch_file", {"path": "a.md"}),
        _tool_end("patch_file", "错误：第 0 项操作失败：未找到 old 匹配片段。文件未改动（原子回滚）。"),
        _final("两处修改已写入文档 a.md"),
    ))
    events = _run_stream(monkeypatch, agent)

    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "没有成功执行" in finals[0]["text"]
    assert "原子回滚" in finals[0]["text"]


def test_image_claim_without_tool_is_retracted(monkeypatch):
    """声称已生成图片但无图片工具成功结果：拦截。"""
    agent = _FakeStreamAgent(_events(_final("已生成图片并保存到 images/ 目录")))
    events = _run_stream(monkeypatch, agent)
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "图片生成或保存" in finals[0]["text"]


# ---- AC-7 / AC-9：正常回答与有成功结果时不拦截

def test_plain_answer_is_not_touched(monkeypatch):
    """纯问答不含完成声明：事件序列与改造前一致，无 retract。"""
    agent = _FakeStreamAgent(_events(_final("梅西是阿根廷球员。")))
    events = _run_stream(monkeypatch, agent)

    assert [e["type"] for e in events] == ["finalize_answer", "done"]
    assert events[0] == {"type": "finalize_answer", "text": "梅西是阿根廷球员。"}


def test_claim_with_successful_tool_passes(monkeypatch):
    """同域有成功工具结果：正常 finalize，不拦截。"""
    answer = "两张图已插入到对应章节"
    agent = _FakeStreamAgent(_events(
        _tool_call("patch_file", {"path": "a.md"}),
        _tool_end("patch_file", "已应用 2 处修改：a.md\n- [0] insert_after 行 12（+30 字符）"),
        _final(answer),
    ))
    events = _run_stream(monkeypatch, agent)

    assert "retract" not in [e["type"] for e in events]
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals[0]["text"] == answer


def test_delete_session_file_success_claim_passes(monkeypatch):
    """delete_session_file 成功删除临时文件后，声称「已删除」不被拦截（AC-13）。"""
    answer = "已删除这些临时图片，临时目录已清理完毕"
    agent = _FakeStreamAgent(_events(
        _tool_call("delete_session_file", {"path": "images/泥鳅-01.png"}),
        _tool_end("delete_session_file", "已删除临时文件：images/泥鳅-01.png（12 KB）"),
        _final(answer),
    ))
    events = _run_stream(monkeypatch, agent)

    assert "retract" not in [e["type"] for e in events]
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals[0]["text"] == answer


def test_delete_session_file_failed_claim_is_retracted(monkeypatch):
    """delete_session_file 失败却声称成功：拦截并给出失败原因（AC-13）。"""
    agent = _FakeStreamAgent(_events(
        _tool_call("delete_session_file", {"path": "ghost.png"}),
        _tool_end("delete_session_file", "错误：临时文件不存在：ghost.png"),
        _final("已删除这些临时图片，请放心"),
    ))
    events = _run_stream(monkeypatch, agent)

    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "不能确认已完成" in finals[0]["text"]
    assert "不存在" in finals[0]["text"]


def test_negated_and_instructional_text_not_flagged():
    """普通叙述与指令性文字不误判为完成声明。"""
    assert ra._detect_unverified_claim("已删除的文件可以恢复。", set()) == ""
    assert ra._detect_unverified_claim("无需修改，文件内容正确。", set()) == ""
    assert ra._detect_unverified_claim("如何插入图片到文档？", set()) == ""
    assert ra._detect_unverified_claim("这个概念历史上已经出现过。", set()) == ""


# ---- AC-8：复述工具轨迹

def test_trace_block_echo_is_retracted(monkeypatch):
    """回答正文复述工具轨迹：按违规处理，最终不展示该轨迹内容。"""
    agent = _FakeStreamAgent(_events(
        _final("[上轮工具调用记录（真实执行过，请勿怀疑为编造）]\n- 调用 patch_file(a.md)"),
    ))
    events = _run_stream(monkeypatch, agent)

    assert "retract" in [e["type"] for e in events]
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "工具调用记录由系统展示" in finals[0]["text"]
    assert "请勿怀疑为编造" not in finals[0]["text"]


# ---- 轨迹复述：只剔除轨迹段，不丢弃有效回答

def test_valid_answer_with_trace_block_is_kept_without_trace(monkeypatch):
    """回答本身有效、只是误复述了轨迹段：只去掉轨迹段，保留回答。"""
    answer = ("这两张图片在文档中的位置已经列出。\n\n"
              "[系统附注·上一轮工具结果（供核对，非本轮；禁止据此声称本轮已完成任何操作）]\n"
              "- 成功 list_directory()")
    agent = _FakeStreamAgent(_events(_final(answer)))
    events = _run_stream(monkeypatch, agent)

    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals[0]["text"] == "这两张图片在文档中的位置已经列出。"
    assert "系统附注" not in finals[0]["text"]


def test_build_messages_keeps_trace_as_system_role():
    """历史里的轨迹附注必须以 system 角色传给模型，不能落在 assistant 正文。"""
    msgs = ra._build_messages("问题", "auto", [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好呀"},
        {"role": "system", "content": "  [系统附注·上一轮工具结果]  "},
    ])
    assert ("system", "[系统附注·上一轮工具结果]") in msgs
    assert all("系统附注" not in (c or "") for role, c in msgs if role == "assistant")


# ---- AC-6：不重跑

def test_violation_does_not_retry(monkeypatch):
    """拦截后不发起任何重跑：agent 只被调用一次。"""
    agent = _FakeStreamAgent(_events(_final("文件已写入完成")))
    _run_stream(monkeypatch, agent)
    assert agent.calls == 1


# ---- AC-10：同步链路

def test_run_query_replaces_unverified_claim(monkeypatch):
    """同步问答：无工具结果却声称完成时改为如实说明。"""
    agent = _FakeInvokeAgent({"messages": [_ai("两张图已插入到章节")]})
    monkeypatch.setattr(ra, "get_agent", lambda **kwargs: agent)
    out = ra.run_query("问题")
    assert "不能确认已完成" in out["answer"]


def test_run_query_keeps_verified_claim(monkeypatch):
    """同步问答：同域工具成功时保留原答案。"""
    agent = _FakeInvokeAgent({"messages": [
        _ai("", tool_calls=[{"name": "patch_file"}]),
        _tool_msg("patch_file", "已应用 2 处修改：a.md"),
        _ai("两张图已插入到章节"),
    ]})
    monkeypatch.setattr(ra, "get_agent", lambda **kwargs: agent)
    out = ra.run_query("问题")
    assert out["answer"] == "两张图已插入到章节"


# ---- AC-1：提示词契约

def test_prompt_contains_authenticity_rules():
    text = prompts.SYSTEM_PROMPT_BASE
    assert "动作真实性铁律" in text
    assert "只有本轮工具成功返回，才能宣称完成" in text
    assert "仅适用于只读问答/事实回答" in text
    assert "不要重复调用已经返回过结果的**检索类只读工具**" in text
    assert "禁止伪造或复述工具轨迹" in text
