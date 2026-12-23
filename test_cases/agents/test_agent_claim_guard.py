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
- AC-14 文件写入自动转存图片 → 授信 image 域；无转存/失败不授信；
- AC-15 媒体工具跨域产出记账（帧图片/视频/音频文件），未实际产出仍拦截；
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


def test_build_messages_merges_trace_into_user_message():
    """历史轨迹附注并入下一条 user 消息：严格聊天模板不接受中途出现 system 消息。

    本地 DeepSeek 等模型的模板要求 system 只能在首位，中途 system 会直接报
    「System message must be at the beginning」；同时附注不得落进 assistant 正文。
    """
    msgs = ra._build_messages("问题", "auto", [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好呀"},
        {"role": "system", "content": "  [系统附注·上一轮工具结果]  "},
        {"role": "user", "content": "继续"},
    ])
    assert all(role != "system" for role, _ in msgs)
    assert all("系统附注" not in (c or "") for role, c in msgs if role == "assistant")
    assert msgs[2] == ("user", "[系统附注·上一轮工具结果]\n\n继续")


def test_build_messages_never_emits_system_role():
    """任何历史顺序都不产生 system 角色：对所有模型统一保证 system 只在首位。"""
    msgs = ra._build_messages("本轮问题", "auto", [
        {"role": "system", "content": "[系统附注A]"},
        {"role": "user", "content": "上一轮"},
        {"role": "assistant", "content": "上轮回答"},
        {"role": "system", "content": "[系统附注B]"},
    ])
    assert all(role != "system" for role, _ in msgs)
    assert msgs[0] == ("user", "[系统附注A]\n\n上一轮")
    assert msgs[1] == ("assistant", "上轮回答")
    assert msgs[-1] == ("user", "[系统附注B]\n\n本轮问题")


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


# ---- 图片自动转存标记：文件写入隐式保存图片应被识别（spec 工具调用真实性约束）

def test_patch_file_migrating_images_credits_image_claim(monkeypatch):
    """patch_file 写入时自动转存了图片（结果带标记），如实声明「图片已保存」不应拦截。"""
    answer = "已为文档配上对比图，图片已保存到 images/ 目录。"
    agent = _FakeStreamAgent(_events(
        _tool_call("patch_file", {"path": "香椿-百科科普.md"}),
        _tool_end("patch_file",
                  "已应用 4 处修改：香椿-百科科普.md\n（已自动转存 2 张图片到文档目录的 images/）"),
        _final(answer),
    ))
    events = _run_stream(monkeypatch, agent)
    assert "retract" not in [e["type"] for e in events]
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals[0]["text"] == answer


def test_save_asset_file_migrated_images_credits_image_claim(monkeypatch):
    """save_asset_file 落盘时自动转存图片（JSON migrated_images>0），图片声明通过。"""
    answer = "文档已保存，对比图已保存到 images/。"
    out_json = ('{"success": true, "path": "香椿-百科科普.md", '
                '"saved": true, "migrated_images": 2}')
    agent = _FakeStreamAgent(_events(
        _tool_call("save_asset_file", {"path": "香椿-百科科普.md"}),
        _tool_end("save_asset_file", out_json),
        _final(answer),
    ))
    events = _run_stream(monkeypatch, agent)
    assert "retract" not in [e["type"] for e in events]
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert finals[0]["text"] == answer


def test_patch_file_without_migration_still_intercepts_image_claim(monkeypatch):
    """patch_file 成功但未转存任何图片（结果无标记），声称「图片已保存」仍应拦截，避免过度授信。"""
    agent = _FakeStreamAgent(_events(
        _tool_call("patch_file", {"path": "a.md"}),
        _tool_end("patch_file", "已应用 2 处修改：a.md"),
        _final("对比图已保存到 images/ 目录。"),
    ))
    events = _run_stream(monkeypatch, agent)
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "图片生成或保存" in finals[0]["text"]


def test_migrated_images_zero_does_not_credit_image(monkeypatch):
    """migrated_images 为 0 不应授信图片域。"""
    out_json = '{"success": true, "path": "a.md", "saved": true, "migrated_images": 0}'
    agent = _FakeStreamAgent(_events(
        _tool_call("save_asset_file", {"path": "a.md"}),
        _tool_end("save_asset_file", out_json),
        _final("对比图已保存。"),
    ))
    events = _run_stream(monkeypatch, agent)
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert "图片生成或保存" in finals[0]["text"]


def test_record_tool_result_credits_image_on_migration_marker():
    """直接单测：带转存标记的成功结果同时记入 file 与 image 域。"""
    ok, failed = set(), {}
    ra._record_tool_result(
        ok, failed, "patch_file",
        "已应用 1 处修改：a.md\n（已自动转存 3 张图片到文档目录的 images/）")
    assert "file" in ok
    assert "image" in ok
    assert not failed


def test_record_tool_result_failed_does_not_credit_image():
    """失败结果不授信图片域，且把错误记到主域。"""
    ok, failed = set(), {}
    ra._record_tool_result(ok, failed, "patch_file",
                           "错误：未找到 old 匹配片段。文件未改动（原子回滚）。")
    assert "image" not in ok
    assert "file" in failed


# ---- AC-15：跨域产出记账（媒体工具产出图片/视频/音频文件）

def _run_one_tool(monkeypatch, tool, out, answer):
    """单工具成功 + 指定回答，返回最终回答文本。"""
    agent = _FakeStreamAgent(_events(
        _tool_call(tool, {}), _tool_end(tool, out), _final(answer)))
    events = _run_stream(monkeypatch, agent)
    finals = [e for e in events if e["type"] == "finalize_answer"]
    assert len(finals) == 1
    return finals[0]["text"], [e["type"] for e in events]


def test_extract_video_frames_credits_image_claim(monkeypatch):
    """抽帧成功后可如实声明「帧图片已保存」（记 image）。"""
    text, types = _run_one_tool(
        monkeypatch, "extract_video_frames",
        "已提取视频帧：x.mp4\n  - 首帧（资产）：images/x_first.png",
        "已提取首尾帧，帧图片已保存到 images/。")
    assert "retract" not in types
    assert "帧图片已保存" in text


def test_merge_videos_credits_video_claim(monkeypatch):
    """合并视频成功后可如实声明「视频已保存」（记 video）。"""
    text, types = _run_one_tool(
        monkeypatch, "merge_videos",
        "已合并视频（已保存到资产）：videos/合并.mp4（2 段）",
        "已合并视频，视频已保存到资产。")
    assert "retract" not in types


def test_clip_video_credits_video_claim(monkeypatch):
    text, types = _run_one_tool(
        monkeypatch, "clip_video",
        "已截取视频片段（已保存到资产）：\n  输出：videos/c.mp4",
        "已截取视频片段，视频已保存到资产。")
    assert "retract" not in types


def test_clip_audio_credits_file_claim(monkeypatch):
    """截取音频成功后可声明「音频已保存到目录」（记 file）。"""
    text, types = _run_one_tool(
        monkeypatch, "clip_audio",
        "已截取音频片段（已保存到资产）：\n  输出：audios/c.mp3",
        "已截取音频片段，音频已保存到资产目录。")
    assert "retract" not in types


def test_save_image_to_assets_credits_file_claim(monkeypatch):
    """图片落盘到资产目录后可如实说「已保存到 Emilia 目录」（记 file）。

    回归：此前 save_image_to_assets 只记 image 域，回答里的文件完成声明被误判为
    「本轮没有检测到文件/目录操作」而整段替换（截图场景）。
    """
    text, types = _run_one_tool(
        monkeypatch, "save_image_to_assets",
        "已保存到资产：Emilia/Emilia-未来少女战士-黑裙加长版.png"
        "（来源临时图片 images/x.png，大小 3902778 字节）",
        "已保存到 Emilia 目录：Emilia/Emilia-未来少女战士-黑裙加长版.png。")
    assert "retract" not in types
    assert "已保存到 Emilia 目录" in text


def test_save_video_to_assets_credits_file_domain():
    """视频落盘同样产生文件，成功时 file 与 video 两个域都要记账。"""
    ok, failed = set(), {}
    ra._record_tool_result(ok, failed, "save_video_to_assets",
                           "已保存到资产：videos/x.mp4")
    assert {"video", "file"} <= ok


def test_split_audio_credits_file_claim(monkeypatch):
    text, types = _run_one_tool(
        monkeypatch, "split_audio",
        "已切分音频：a.mp3（共 3 段）\n输出位置：资产目录 音频切片（已落盘，计入资产）",
        "已切分音频，切片已保存到资产目录。")
    assert "retract" not in types


def test_generate_video_references_asset_save_credits_file_claim(monkeypatch):
    """参考图生视频落盘资产后，可如实说「已生成并保存到资产目录」（记 file）。

    回归：红瞳会话 seg_002 本轮只有 generate_video_references + extract_video_frames
    成功（无文件写工具），回答被整段替换为「没有检测到文件/目录操作」。
    """
    text, types = _run_one_tool(
        monkeypatch, "generate_video_references",
        "已生成视频（已保存到资产）：视频片段/猜不透_seg_002.mp4（时长 8.71 秒）",
        "第二段已生成并保存到资产目录：视频片段/猜不透_seg_002.mp4。")
    assert "retract" not in types
    assert "已生成并保存到资产目录" in text


def test_extract_video_frames_asset_marker_credits_file_claim(monkeypatch):
    """抽帧输出带「（资产）」标记时，「首帧已保存到衔接帧目录」同样视为有依据。"""
    text, types = _run_one_tool(
        monkeypatch, "extract_video_frames",
        "已提取视频帧：x.mp4\n  - 首帧（资产）：衔接帧/x_first.png",
        "首帧已保存到 衔接帧 目录。")
    assert "retract" not in types


def test_temp_output_without_asset_marker_still_intercepts_file_claim(monkeypatch):
    """产物只写会话临时目录（无资产标记）时，文件落盘声明仍应被拦截。"""
    text, types = _run_one_tool(
        monkeypatch, "generate_video_references",
        "已生成视频（临时）：猜不透_seg_002.mp4（时长 8.71 秒）",
        "第二段已生成并保存到资产目录：视频片段/猜不透_seg_002.mp4。")
    assert "retract" in types
    assert "没有检测到" in text


def test_readonly_tool_asset_text_does_not_credit_file(monkeypatch):
    """只读工具读到的文本含「已保存到资产」字样，不构成文件操作依据。"""
    text, types = _run_one_tool(
        monkeypatch, "read_file",
        "分镜清单内容：上一段已保存到资产：视频片段/猜不透_seg_001.mp4",
        "第二段已生成并保存到资产目录：视频片段/猜不透_seg_002.mp4。")
    assert "retract" in types


def test_extract_video_audio_credits_file_not_video(monkeypatch):
    """提取视频音频：「视频中的音频已保存」按音频(file)判定，不算视频声明。"""
    text, types = _run_one_tool(
        monkeypatch, "extract_video_audio",
        "已提取视频音频片段（已保存到资产）：\n  输出：audios/a.m4a",
        "已提取视频中的音频，音频已保存到资产目录。")
    assert "retract" not in types


def test_cross_domain_claim_still_blocked_without_matching_tool(monkeypatch):
    """只切了音频却声称「图片已保存」：image 域未记账，仍拦截（不过度授权）。"""
    text, types = _run_one_tool(
        monkeypatch, "split_audio",
        "已切分音频：a.mp3（共 3 段）",
        "图片已保存到 images/。")
    assert "retract" in types
    assert "图片生成或保存" in text


def test_record_tool_result_adds_cross_domain_on_success():
    """单测：成功结果按表补记跨域产出域。"""
    ok, failed = set(), {}
    ra._record_tool_result(ok, failed, "merge_videos",
                           "已合并视频（已保存到资产）：videos/合并.mp4")
    assert {"media", "video"} <= ok
    assert not failed


@pytest.mark.parametrize("tool,answer", [
    ("remove_video_audio", "已消除视频音轨，视频已保存到资产。"),
    ("replace_video_audio", "已替换视频音轨，视频已保存到资产。"),
])
def test_audio_edit_success_credits_media_and_video(monkeypatch, tool, answer):
    text, types = _run_one_tool(
        monkeypatch, tool, "已处理视频音轨（已保存到资产）：videos/new.mp4", answer)
    assert "retract" not in types
    assert text == answer


@pytest.mark.parametrize("tool,result", [
    ("remove_video_audio", "无操作：源视频没有音轨，无需消除。"),
    ("replace_video_audio", "错误：视频音轨替换失败：音频损坏。"),
])
def test_audio_edit_failure_or_noop_does_not_credit_claim(monkeypatch, tool, result):
    text, types = _run_one_tool(monkeypatch, tool, result, "已替换视频音轨。")
    assert "retract" in types
    assert "不能确认已完成" in text


def test_audio_edit_summary_contains_video_and_audio_sources():
    summary = ra._tool_input_summary({
        "source": "videos/mv_seg_001.mp4", "audio_source": "audio/seg_001.wav",
        "path": "edited/mv_seg_001.mp4"})
    assert "videos/mv_seg_001.mp4" in summary
    assert "音源=audio/seg_001.wav" in summary
    assert "→ edited/mv_seg_001.mp4" in summary


def test_record_tool_result_no_cross_domain_on_failure():
    """失败结果不补记跨域产出域。"""
    ok, failed = set(), {}
    ra._record_tool_result(ok, failed, "merge_videos", "错误：以下视频无法读取")
    assert "video" not in ok
    assert "media" in failed


def test_search_images_empty_result_is_failure():
    """搜索图片空结果「未搜索到…」应判失败，不授信 image 域。"""
    ok, failed = set(), {}
    ra._record_tool_result(ok, failed, "search_images", "未搜索到可用的真实图片。")
    assert "image" not in ok
    assert "image" in failed


def test_video_claim_does_not_swallow_audio_object(monkeypatch):
    """「视频中的音频已保存」不判为视频声明（video 正则在视频与动词间排除「音」）。"""
    assert ra._detect_unverified_claim("视频中的音频已保存到资产。", set()) != "video"


def test_all_registered_write_tools_are_accounted():
    """防遗漏守卫：所有注册的写工具都必须纳入记账表，新增写工具忘记登记会失败。

    - 注册工具（FILEOPS/IMAGE/VIDEO/MEDIA）中，去掉只读白名单后必须都在
      _WRITE_TOOL_DOMAINS 内；否则记账会漏掉该工具的成功结果。
    - _WRITE_TOOL_DOMAINS / _TOOL_ARTIFACT_DOMAINS 不得引用不存在或非写工具的名字。
    """
    from sources.agents.tools_fileops import FILEOPS_TOOLS
    from sources.imggen.tools import IMAGE_TOOLS
    from sources.video.tools import VIDEO_TOOLS
    from sources.mediaops.tools import MEDIA_TOOLS
    from sources.mtv.tools import MTV_TOOLS

    def names(lst):
        return {getattr(t, "name", None) or getattr(t, "__name__", "") for t in lst}

    registered = (names(FILEOPS_TOOLS) | names(IMAGE_TOOLS)
                  | names(VIDEO_TOOLS) | names(MEDIA_TOOLS) | names(MTV_TOOLS))
    read_only = {
        # fileops：指南 / 列目录 / 读取 / 计数 / 查询，无副作用
        "file_ops_guide", "list_directory", "list_session_files", "read_file",
        "read_lines", "read_ext_file", "read_ext_lines", "read_kb_file",
        "count_file_chars", "count_ext_file_chars", "count_kb_file_chars",
        "get_current_asset_file", "list_unsaved_files",
        # imggen：指南 / 读图 / 图片信息
        "image_gen_guide", "describe_image", "get_image_info",
        # video：指南
        "video_gen_guide",
        # mediaops：只读查询与排序（sort_media 明确不移动/复制/删除）
        "get_video_info", "get_audio_info", "sort_media",
        # mediaops：只读查询当前调色风格，无副作用
        "get_image_color_style", "get_video_color_style",
        # mtv：只解析歌词，不落盘（prepare_mtv_segments 会切出音频片段与 segments.json）
        "parse_lrc",
    }
    # search_images 由工厂函数生成、按需装配，不在模块级工具清单里
    optional_write = {"search_images"}

    missing = registered - set(ra._WRITE_TOOL_DOMAINS) - read_only
    assert not missing, f"以下写工具未纳入记账，请补 _WRITE_TOOL_DOMAINS：{sorted(missing)}"

    stale = set(ra._WRITE_TOOL_DOMAINS) - registered - optional_write
    assert not stale, f"_WRITE_TOOL_DOMAINS 含不存在的工具：{sorted(stale)}"

    assert set(ra._TOOL_ARTIFACT_DOMAINS) <= set(ra._WRITE_TOOL_DOMAINS)


# ---- AC-1：提示词契约

def test_prompt_contains_authenticity_rules():
    text = prompts.SYSTEM_PROMPT_BASE
    assert "动作真实性铁律" in text
    assert "只有本轮工具成功返回，才能宣称完成" in text
    assert "仅适用于只读问答/事实回答" in text
    assert "不要重复调用已经返回过结果的**检索类只读工具**" in text
    assert "禁止伪造或复述工具轨迹" in text
