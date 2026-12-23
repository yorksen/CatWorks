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
"""video_io.py — 视频文件工具：MP4 校验、流式下载、落盘与大小格式化

职责单一：把「生成结果 → 目标路径」这一步的文件安全规则集中此处：
  - 只接受 MP4（第 4~8 字节 ftyp）；
  - 1MB 分块流式写入，不把视频读进内存；
  - 单文件上限 1GB、下载整体上限 30 分钟；
  - 失败一律删除半成品，临时目录与资产目录都不留残file。
"""

import time
from pathlib import Path

from sources.core import asset_paths

MAX_VIDEO_BYTES = 1024 * 1024 * 1024          # 单文件 1GB
VIDEO_DOWNLOAD_TIMEOUT = 1800                 # 下载整体上限 30 分钟（不含生成等待）
_CHUNK = 1024 * 1024                          # 1MB 分块


def is_mp4(head):
    """MP4 魔数：第 4~8 字节为 ASCII "ftyp"。"""
    return len(head or b"") >= 8 and head[4:8] == b"ftyp"


def human_size(size):
    """把字节数格式化为便于阅读的 MB / GB。"""
    try:
        n = float(size or 0)
    except (TypeError, ValueError):
        n = 0.0
    if n >= 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024 * 1024):.2f}GB"
    return f"{n / (1024 * 1024):.1f}MB"


def download_to_target(url, root, target, on_chunk=None):
    """流式下载视频到目标路径，返回 (最终 Path, 字节数, 错误文案)。

    target 由 asset_paths.resolve_output_target 解析得到；本函数负责独占创建、
    分块写入、魔数与大小校验，任何失败都删除半成品。on_chunk(received, total)
    用于上报下载进度（total 缺失时为 0）。
    """
    import requests

    fh, final, err = asset_paths.open_exclusive(root, target)
    if err:
        return None, 0, err
    received = 0
    ok = False
    started = time.time()
    try:
        resp = requests.get(url, stream=True, timeout=(60, 60))
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        if total > MAX_VIDEO_BYTES:
            return None, 0, (f"错误：视频文件过大（{human_size(total)}，"
                             f"单文件上限 {human_size(MAX_VIDEO_BYTES)}）。")
        first = True
        with fh:
            for chunk in resp.iter_content(chunk_size=_CHUNK):
                if not chunk:
                    continue
                if time.time() - started > VIDEO_DOWNLOAD_TIMEOUT:
                    return None, 0, ("错误：视频下载超时（超过 "
                                     f"{VIDEO_DOWNLOAD_TIMEOUT // 60} 分钟），已中止。")
                if first:
                    if not is_mp4(chunk):
                        return None, 0, "错误：服务端返回的不是 MP4 视频（缺少 ftyp 标记），已中止。"
                    first = False
                received += len(chunk)
                if received > MAX_VIDEO_BYTES:
                    return None, 0, (f"错误：视频文件过大（超过单文件上限 "
                                     f"{human_size(MAX_VIDEO_BYTES)}），已中止。")
                fh.write(chunk)
                if on_chunk:
                    try:
                        on_chunk(received, total)
                    except Exception:
                        pass
        if first:
            return None, 0, "错误：服务端返回的视频内容为空。"
        ok = True
        return final, received, None
    except Exception as e:
        return None, 0, f"错误：视频下载失败：{type(e).__name__}: {e}"
    finally:
        if not fh.closed:
            fh.close()
        if not ok:
            try:
                Path(final).unlink()
            except OSError:
                pass
