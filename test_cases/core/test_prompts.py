#!/usr/bin/env python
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
"""test_prompts.py — 内置系统提示词组装（specs/检索模式与工具绑定.md 相关）

覆盖行为：
- build_system_prompt 按 联网开关 / Tavily 可用性 / 知识库启停 组装系统提示词
- 禁用知识库时派生 none 版：替换检索相关小节、保留文件资产等无关小节
- 用户自定义提示词始终追加到内置提示词之后
- 内置 BASE 首句被调整时 build_none_system_prompt 兜底为最小可用提示词
"""

from pathlib import Path

import pytest

from sources.core import prompts


# ---- build_system_prompt 组合分支 ----

def test_default_returns_base_prompt():
    """默认（无联网、知识库启用、无自定义）返回 BASE + 视频 + 提问工具说明。"""
    assert prompts.build_system_prompt() == (
        prompts.SYSTEM_PROMPT_BASE + prompts.SYSTEM_PROMPT_VIDEO
        + prompts.SYSTEM_PROMPT_ASK)


def test_web_search_appended_only_when_available():
    """联网提示词仅在 开关开启 且 Tavily 可用 时追加。"""
    with_web = prompts.build_system_prompt(web_search=True, web_search_available=True)
    assert with_web == (prompts.SYSTEM_PROMPT_BASE + prompts.SYSTEM_PROMPT_WEB
                        + prompts.SYSTEM_PROMPT_VIDEO + prompts.SYSTEM_PROMPT_ASK)

    unavailable = prompts.build_system_prompt(web_search=True, web_search_available=False)
    assert unavailable == (prompts.SYSTEM_PROMPT_BASE + prompts.SYSTEM_PROMPT_VIDEO
                           + prompts.SYSTEM_PROMPT_ASK)


def test_kb_disabled_uses_none_prompt():
    """知识库禁用时派生 none 版：首句替换、不再声称拥有检索工具。"""
    text = prompts.build_system_prompt(kb_enabled=False)
    assert text.startswith("你是「小橘」")
    assert "基于知识库文档回答用户问题" not in text
    assert "没有任何知识库检索工具" in text


def test_kb_disabled_keeps_unrelated_sections():
    """禁用知识库时，与检索无关的小节（文件资产管理等）逐字沿用。"""
    text = prompts.build_system_prompt(kb_enabled=False)
    assert "## 文件资产管理能力" in text
    assert "## 图表绘制（当用户希望画图时）" in text
    assert "## 回答要求" in text


def test_kb_disabled_with_web_appends_web_none():
    """知识库禁用且联网可用时，末尾追加 none 版联网说明。"""
    text = prompts.build_system_prompt(
        web_search=True, web_search_available=True, kb_enabled=False)
    assert "联网搜索能力（当前已开启，知识库已禁用）" in text
    # 不应包含依赖知识库检索前提的联网说明
    assert "联网搜索能力（当前已开启）" not in text


def test_custom_prompt_appended_after_builtin():
    """用户自定义提示词始终追加到内置提示词（含视频能力与提问说明）之后。"""
    text = prompts.build_system_prompt(custom="  始终用表格回答。  ")
    assert text == (prompts.SYSTEM_PROMPT_BASE + prompts.SYSTEM_PROMPT_VIDEO
                    + prompts.SYSTEM_PROMPT_ASK
                    + "\n\n## 用户自定义系统提示词\n始终用表格回答。")


def test_blank_custom_prompt_ignored():
    """空白自定义提示词不追加。"""
    assert prompts.build_system_prompt(custom="   ") == (
        prompts.SYSTEM_PROMPT_BASE + prompts.SYSTEM_PROMPT_VIDEO
        + prompts.SYSTEM_PROMPT_ASK)


def test_task_mode_uses_task_prompt_instead_of_ask_prompt():
    """任务模式追加任务提示词，且不重复追加 direct 模式的 ask_user 说明。"""
    text = prompts.build_system_prompt(task_mode=True)
    assert text.endswith(prompts.SYSTEM_PROMPT_TASK)
    assert prompts.SYSTEM_PROMPT_ASK not in text


def test_video_prompt_always_appended():
    """AC-1：视频能力说明无条件追加，包含默认临时、按需落盘与首帧/参考图互斥规则。"""
    p = prompts.SYSTEM_PROMPT_VIDEO
    assert "generate_video" in p and "video_gen_guide" in p
    assert "默认临时、按需落盘" in p and "公网" in p
    assert "首帧与参考图二选一" in p and "互斥" in p
    assert "references" in p and "edit_image" in p
    assert "已有材料必须优先复用" in p and "read_file" in p
    # AC-33b：分段时长规则必须进入系统提示词，避免把总时长塞给单段
    assert "clip_audio" in p and "clip_video" in p
    assert "extract_video_audio" in p
    assert "remove_video_audio" in p and "replace_video_audio" in p
    assert "本地视频音轨后处理" in p and "不经过生成模型" in p
    assert "参考生成不等于音轨一致" in p
    assert "同号原音频片段" in p and "sort_media" in p
    assert "单次时长不得超过本次传入的音频片段长度" in p
    assert "18 秒" in p and "merge_videos" in p


def test_video_guide_contains_mtv_audio_consistency_workflow():
    """视频指南包含同号写回、替换后排序合并、一致性边界与按需使用规则。"""
    from sources.core import prompt_enhancers
    from sources.mediaops import tools

    guide = prompt_enhancers.get_video_ops_guide()
    assert "extract_video_audio(source, start_second=0, duration=0" in guide
    assert "remove_video_audio(source" in guide
    assert "replace_video_audio(source, audio_source" in guide
    assert "音乐类 / MTV 音频一致性" in guide
    assert "逐段参考生成" in guide and "逐段写回原音轨" in guide
    assert "同源同号" in guide and "完整歌曲" in guide
    assert "替换后再合并" in guide and "sort_media" in guide and "merge_videos" in guide
    assert "参考生成只表示模型参考了音频" in guide
    assert "只有本轮 replace_video_audio 成功后" in guide
    assert "AAC 转码不保证文件字节" in guide
    assert "本地替换不经过 OSS" in guide
    assert "不强制增加替换步骤" in guide
    assert "同号原音频片段" in tools.replace_video_audio.description


def test_mtv_guide_requires_trim_before_tail_frame():
    """MTV 逐段生成后先裁剪替代原视频，再从裁剪后的视频取尾帧。"""
    from sources.core import prompt_enhancers

    guide = prompt_enhancers.get_video_ops_guide()
    assert "clip_video(source=<该段生成视频>" in guide
    assert "用裁剪件替代原视频" in guide
    assert "先裁剪、后抽尾帧" in guide
    assert "未裁剪片段不得合并" in guide
    assert guide.index("用裁剪件替代原视频") < guide.index("禁止用未裁剪视频抽尾帧")


def test_mtv_agents_md_requires_trim_and_tail_frame():
    """MTV 工作指南模板包含逐段裁剪替代与裁后取尾帧的强制顺序。"""
    path = (Path(__file__).resolve().parents[2]
            / "agents_md_files" / "mtv" / "AGENTS.md")
    text = path.read_text(encoding="utf-8")
    assert "裁剪并替代原视频" in text
    assert "先裁剪、后抽尾帧" in text
    assert text.index("裁剪并替代原视频") < text.index("从裁剪后的视频取尾帧")


# ---- build_none_system_prompt 兜底 ----

def test_none_prompt_fallback_when_base_head_changed(monkeypatch):
    """内置 BASE 首句被调整时，兜底返回最小可用提示词（不做派生替换）。"""
    monkeypatch.setattr(prompts, "SYSTEM_PROMPT_BASE", "全新的开头。")
    text = prompts.build_none_system_prompt()
    assert text.startswith(prompts._NONE_HEAD)


def test_none_prompt_append_web(monkeypatch):
    """append_web 为 True 时末尾追加 none 版联网说明。"""
    text = prompts.build_none_system_prompt(append_web=True)
    assert text.endswith(prompts.SYSTEM_PROMPT_WEB_NONE)


# ---- 图片引用复用（specs/done/真实图片搜索与百科配图.md） ----

def test_drawing_requests_must_call_image_tools():
    """画图/改图请求必须真实调用图像工具，禁止用文字描述或「临时预览」冒充结果。"""
    p = prompts.SYSTEM_PROMPT_BASE
    assert "## 绘画与改图（必须真实调用图像工具，最高优先级）" in p
    assert "generate_image" in p and "edit_image" in p
    assert "不得用文字描述代替" in p
    assert "临时预览" in p
    assert "image_gen_guide" in p
    assert "分别多次调用" in p


def test_drawing_prompt_kept_when_kb_disabled():
    """禁用知识库派生版同样保留绘画/改图必须调用工具的小节。"""
    text = prompts.build_system_prompt(kb_enabled=False)
    assert "## 绘画与改图（必须真实调用图像工具，最高优先级）" in text


def test_self_intro_lists_drawing_video_audio_edit_and_grading():
    """自我介绍覆盖绘画、视频生成、本地音轨后处理与图片/视频调色，禁用知识库时同样保留。"""
    p = prompts.SYSTEM_PROMPT_BASE
    assert "画图表" in p and "Mermaid" in p
    assert "绘画：AI 文生图与改图" in p
    assert "生成短视频" in p
    assert "编辑、延长已有视频" in p
    assert "超分到 720P / 1080P" in p
    assert "从视频提取音轨" in p
    assert "消除视频声音" in p
    assert "用指定音频替换视频音轨" in p
    assert "调色：给图片或视频套用镜头风格" in p
    assert "徕卡经典" in p and "哈苏" in p and "索尼" in p
    assert "源文件不会被改动" in p
    assert "不是 Mermaid 图表" in p

    derived = prompts.build_none_system_prompt()
    for text in ("从视频提取音轨", "消除视频声音", "用指定音频替换视频音轨",
                 "调色：给图片或视频套用镜头风格", "超分到 720P / 1080P"):
        assert text in derived


def test_image_search_prompt_allows_reusing_history_refs():
    """同一会话的上轮图片引用可直接复用，避免落盘时重复搜索。"""
    p = prompts.SYSTEM_PROMPT_IMAGE_SEARCH
    assert "复用已有引用" in p
    assert "可以直接写进文件工具的 content" in p
    # 旧规则「把历史对话里看到的临时 URL 复制过来」已放宽为同会话可复用
    assert "把历史对话里看到的临时 URL 复制过来" not in p


def test_file_naming_rule_in_base_prompt():
    """落盘文件（含图片）命名要求进入系统提示词，禁止无意义名称。"""
    p = prompts.SYSTEM_PROMPT_BASE
    assert "文件命名要求" in p
    assert "翘嘴鱼-侧视.png" in p
    assert "img_1234" in p and "纯时间戳" in p


def test_patch_file_large_edit_split_guidance():
    """批量编辑参数过大易被截断：系统提示词要求拆分调用/改用小粒度工具。"""
    p = prompts.SYSTEM_PROMPT_BASE
    assert "单次工具参数要小" in p
    assert "拆成多次较小的 `patch_file` 调用" in p
    assert "800 字符" in p


def test_image_search_prompt_asks_for_meaningful_names():
    """搜索图片作为资产长期保留时：先转存，再 rename_file 改名 + replace_text 同步引用。"""
    p = prompts.SYSTEM_PROMPT_IMAGE_SEARCH
    assert "转存后再规范图片文件名" in p
    assert 'rename_file("images/<旧名>"' in p
    assert "replace_text" in p


def test_image_search_prompt_forbids_handwritten_asset_paths():
    """写入图片必须用临时引用，禁止手写 images/xxx.png（否则不会转存、引用失效）。"""
    p = prompts.SYSTEM_PROMPT_IMAGE_SEARCH
    assert "严禁手写" in p
    assert "禁止手写资产图片路径" in p
    assert "本地图片不存在" in p          # 写入工具缺图提示的联动指引
    assert "list_directory" in p          # 配图后自检


def test_image_search_prompt_checks_existing_before_search():
    """调用 search_images 前必须先检查会话临时目录与资产目录，已有则复用、不重复搜索。"""
    p = prompts.SYSTEM_PROMPT_IMAGE_SEARCH
    assert "先检查已有图片" in p
    assert "避免重复搜索" in p
    assert "list_session_files" in p and "list_directory" in p
    assert "严禁再次调用 `search_images`" in p
    assert "重新搜索" in p  # 用户明确要求时的例外


def test_chat_preview_allowed_without_saving():
    """用户要求只在聊天里看时，允许贴完整图文且不受 5 行限制。"""
    p = prompts.SYSTEM_PROMPT_IMAGE_SEARCH
    assert "允许在回答正文里直接贴图片" in p
    assert "不要落盘" in p
    assert "不受 5 行限制" in prompts.SYSTEM_PROMPT_BASE
    assert "不受 5 行限制" in prompts.build_none_system_prompt(append_web=False)
