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
"""osshost — 阿里云 OSS 媒体托管（本地文件转公网 URL 的通用通道）

职责单一：按设置页配置的 RAM AccessKey / Bucket / Endpoint 提供
「测试连接并自动建桶」「上传本地文件并签名」「删除对象」三类操作。
仅当用户在设置页完整填写四项配置时启用，未配置不影响其他功能。
"""
