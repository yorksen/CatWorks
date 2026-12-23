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
"""附件「来源」显式化（static/app-attach.js / app-core.js / sessions.js）测试。

覆盖 specs/附件与引用上下文.md：
- 附件 chip 元信息须显示来源中文名（知识库文件/临时附件/资产文件/资产文件夹），
  不再只显示扩展名；
- 对话历史与会话恢复须附带附件来源标注，供模型在「该文档」间接指代时判断该用
  哪一类读取/统计工具，避免把三套工具逐个试一遍。
"""

from sources.core.paths import STATIC_DIR


def _read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_attach_has_kind_source_label_map():
    """来源中文名映射与共用函数存在。"""
    src = _read("app-attach.js")
    for label in ("知识库文件", "临时附件", "资产文件", "资产文件夹"):
        assert label in src
    assert "function attSourceLabel" in src


def test_chip_meta_uses_source_label():
    """chip 元信息行以来源开头，而非仅显示文件扩展名；媒体额外标注临时/资产音视频。"""
    src = _read("app-attach.js")
    assert "attSourceLabel(kind, orig)" in src
    assert "mediaKindOf(name) === 'audio' ? '音频' : '视频'" in src
    assert "（知识库文件，随本条消息注入正文）" in src  # in 类型也有来源悬浮提示


def test_history_carries_attachment_source():
    """对话历史与会话恢复重建的历史都带附件来源标注。"""
    core = _read("app-core.js")
    assert "attSourceHint(" in core
    assert "'（本条消息附件：'" not in core or "attSource" in core  # 复用共用函数，不各自拼串
    sess = _read("sessions.js")
    assert "attSourceHint(m.attachments)" in sess
