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
"""mediaops — 音频切分、视频提帧、编号排序与合并的共享操作层

职责单一：把「按文件名编号自然排序」「本地音频切片」「视频首尾帧提取」
「多视频按编号合并」这些与存储位置无关的媒体操作集中一处，
供 LLM 工具（sources/mediaops/tools.py）与 Web 端右键菜单复用。
"""
