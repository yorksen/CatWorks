#!/usr/bin/env python
"""osshost — 阿里云 OSS 媒体托管（本地文件转公网 URL 的通用通道）

职责单一：按设置页配置的 RAM AccessKey / Bucket / Endpoint 提供
「测试连接并自动建桶」「上传本地文件并签名」「删除对象」三类操作。
仅当用户在设置页完整填写四项配置时启用，未配置不影响其他功能。
"""
