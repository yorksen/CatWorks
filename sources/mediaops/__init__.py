#!/usr/bin/env python
"""mediaops — 音频切分、视频提帧、编号排序与合并的共享操作层

职责单一：把「按文件名编号自然排序」「本地音频切片」「视频首尾帧提取」
「多视频按编号合并」这些与存储位置无关的媒体操作集中一处，
供 LLM 工具（sources/mediaops/tools.py）与 Web 端右键菜单复用。
"""
