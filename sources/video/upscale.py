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
"""upscale.py — ComfyUI 视频超分协议适配

职责单一：把「上传源视频 → 注入超分模板 → 提交 → 进度 → 产出视频地址」
封装成与视频生成一致的同步语义，供 video/tools.py 的 upscale_video 工具调用。
HTTP / WebSocket / 轮询复用 sources/imggen/comfy_client.py，模板剪枝与产物
定位复用 sources/video/comfy_client.py，避免重复实现。

约定：
  - 只处理本地视频文件，不接受公网 URL；
  - 每次请求深拷贝模板 graph，绝不修改磁盘模板；
  - 失败抛 UpscaleError（继承 VideoGenError），由工具层统一转中文文案。
"""

import copy
import random
import threading
import time
import uuid
from pathlib import Path

from sources.imggen import comfy_client as _ci
from sources.media import cancel as _media_cancel
from sources.video import comfy_client as _video_comfy
from sources.video.client import VideoGenError

# 超分输入格式（与 ComfyUI LoadVideo 常用容器对齐）
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm", ".mkv")
_VIDEO_MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}
# 与 video_io.MAX_VIDEO_BYTES 保持一致：单文件 1GB
MAX_INPUT_BYTES = 1024 * 1024 * 1024
_UPLOAD_READ_TIMEOUT = 600
_TARGET_SHORT_EDGE = {"720P": 720, "1080P": 1080}
# 时间分块方案（16G 显卡实测定档）：SeedVR2 采样显存墙约为 0.55 GiB/(Mpx·latent帧)
# + 8.5 GiB 固定占用，7B Sharp FP8 权重大约 8.2 GiB；每块帧数必须是 4n+1
# （SeedVR2 VAE 时间压缩 4 倍），temporal_overlap 为块间交叉淡化的 latent 帧数
# （0 等于硬拼接，块边界会跳变）。
# 实测（源 864×480、overlap=1）：
#   720P 73/77/81/85/89/93/97/101/105/109 帧全部通过且单帧耗时恒定，109 帧块边界尖峰比
#        0.699 低于 21 帧块的 1.003，故取 109；
#   1080P 109/101/93 帧必 OOM，85 帧一次成功一次 OOM（临界不可靠），81 帧连跑两次均成功
#        但仅余约 5% 显存，故取 73 帧留约 14% 余量。
# 块长超过 21 帧后画质不再提升（周期伪影指标 0.17~0.21 与 21 帧块持平，真正的改善发生在
# 13→21 帧：0.45→0.21），继续加大只减少块边界数量与重叠重算开销。
# overlap 取 1：1 个 latent 帧约等于 4 个像素帧被 Hann 窗混合，取 2 会让块内大比例帧参与
# 跨块淡化，运动画面叠出两个时刻的重影（480P→1080P 实测残影即此原因）。
_TEMPORAL_PLAN = {
    "720P": {"frames_per_chunk": 109, "temporal_overlap": 1},
    "1080P": {"frames_per_chunk": 73, "temporal_overlap": 1},
}
# 尾块最短帧数：实测块长 13→21 帧时周期伪影指标 0.45→0.21，超过 21 帧后画质不再提升，
# 因此 21 帧是尾块可获得完整时序上下文的下限。尾块过短（极端时仅 1~2 帧）时，该块既缺乏
# 时序上下文，后面也没有后继块做交叉淡化，块内误差无法被平均。注意：1080P 嘴部那道细白线
# 已用「整段不分块」对照实验排除与分块的关系（不分块同样出现），属空间通路问题，不由此处解决。
_MIN_TAIL_FRAMES = 21


class UpscaleError(VideoGenError):
    """视频超分失败（中文信息，可直接返回给模型/用户）。"""


def test_connection(base_url):
    """超分 ComfyUI 连通性测试，返回 (是否成功, 中文消息)。"""
    return _ci.test_connection(base_url)


def _round_even(value):
    """四舍五入到最近的偶数，保证编码器可接受的宽高。"""
    return int(round(float(value) / 2.0) * 2)


def plan_scale(width, height, target, max_factor=4.0):
    """计算放大倍数与预期输出尺寸。

    返回 (factor, out_width, out_height, 错误文案)。
    - 按短边确定目标档位：720P=720，1080P=1080；
    - 长边按偶数对齐，避免输出奇数宽高；
    - 源短边已达到目标、或倍数超过模板上限时返回中文错误。
    """
    name = str(target or "").strip().upper()
    if name not in _TARGET_SHORT_EDGE:
        return 0.0, 0, 0, "错误：目标分辨率仅支持 720P / 1080P。"
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return 0.0, 0, 0, "错误：无法读取视频分辨率。"
    if w <= 0 or h <= 0:
        return 0.0, 0, 0, "错误：无法读取视频分辨率。"
    short, long_side = min(w, h), max(w, h)
    target_short = _TARGET_SHORT_EDGE[name]
    if short >= target_short:
        return 0.0, 0, 0, (f"错误：源视频短边已是 {short}，"
                           f"不低于目标 {name}，无需超分。")
    target_long = _round_even(target_short * long_side / short)
    factor = round(target_long / long_side, 4)
    try:
        limit = float(max_factor)
    except (TypeError, ValueError):
        limit = 4.0
    if factor > limit:
        return 0.0, 0, 0, (f"错误：需要放大 {factor:g} 倍，超过当前模板上限 "
                           f"{limit:g} 倍；请选择更低目标或先提升源分辨率。")
    out_w = int(w * factor)
    out_h = int(h * factor)
    if out_w % 2:
        out_w += 1
    if out_h % 2:
        out_h += 1
    return factor, max(2, out_w), max(2, out_h), None


def _upload_video(base, path, timeout=60):
    """流式上传源视频到 ComfyUI input，返回 LoadVideo 可用文件名。"""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise UpscaleError("视频超分仅支持 mp4 / mov / webm / mkv 格式")
    try:
        size = p.stat().st_size
    except OSError:
        raise UpscaleError("源视频读取失败")
    if size <= 0:
        raise UpscaleError("源视频内容为空")
    if size > MAX_INPUT_BYTES:
        raise UpscaleError("源视频超过 1GB，请先用 clip_video 分段后再超分")
    name = f"upscale_{uuid.uuid4().hex[:12]}{suffix}"
    try:
        with p.open("rb") as fh:
            files = {"image": (name, fh, _VIDEO_MIME.get(
                suffix, "application/octet-stream"))}
            resp = _ci._request(
                "POST", f"{base}/upload/image",
                files=files, data={"type": "input", "overwrite": "true"},
                timeout=(_ci._CONNECT_TIMEOUT, max(30, int(timeout))),
            )
    except _ci.ComfyError as e:
        raise UpscaleError(str(e)) from e
    if resp.status_code >= 400:
        raise UpscaleError(f"源视频上传失败（HTTP {resp.status_code}）")
    try:
        info = resp.json()
    except ValueError:
        raise UpscaleError("源视频上传失败（返回内容无法解析）")
    filename = str(info.get("name") or name)
    subfolder = str(info.get("subfolder") or "").strip("/")
    return f"{subfolder}/{filename}" if subfolder else filename


def _max_factor(template):
    data = template.get("upscale") if isinstance(template, dict) else None
    try:
        return float((data or {}).get("max_factor", 4.0))
    except (TypeError, ValueError):
        return 4.0


def _temporal_chunk(template):
    defaults = template.get("defaults") if isinstance(template, dict) else None
    value = (defaults or {}).get("TEMPORAL_CHUNK", True)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def plan_chunk_frames(total_frames, cap):
    """按实际片长在不超过 cap 的前提下选择 4n+1 块长，避免尾块过短。

    cap 是显存实测定档（或用户设置）的块长上限，本函数只向下调整，因此显存占用
    不会超出现有定档。规则：
      - 总帧数未知（<=0）或不超过 cap：保持 cap（单块或原行为）；
      - 总帧数超过 cap：从 cap 起按 4 帧步长向下找第一个「尾块 >= 21 帧」的块长，
        整除时尾块等于块长本身，自然满足；优先保持块数不变（与 cap 方案相同），
        同块数无解时才接受多一块的方案；全部无解时回退 cap（原行为）。

    例：220 帧、cap=73 → 原方案 73/73/73/1（尾块仅 1 帧），本函数给出 65，
    分块为 65/65/65/25，尾块 25 帧具备完整时序上下文。
    """
    try:
        total = int(total_frames)
        cap = int(cap)
    except (TypeError, ValueError):
        return cap
    if total <= 0 or cap < _MIN_TAIL_FRAMES or (cap - 1) % 4:
        return cap
    if total <= cap:
        return cap
    min_chunks = -(-total // cap)
    fallback = None
    candidate = cap
    while candidate >= _MIN_TAIL_FRAMES:
        chunks = -(-total // candidate)
        tail = total - (chunks - 1) * candidate
        if tail >= _MIN_TAIL_FRAMES:
            if chunks == min_chunks:
                return candidate
            if fallback is None:
                fallback = candidate
        candidate -= 4
    return fallback if fallback is not None else cap


def _temporal_plan(template, target, frames_override=None, total_frames=None):
    """返回时间分块的 (每块帧数, 块间重叠 latent 帧数)。

    每块帧数的取值优先级：模板 defaults 显式声明的 FRAMES_PER_CHUNK（自定义模板
    自带定档）→ 外部传入的用户设置（frames_override）→ 内置定档；任一来源不是
    4n+1（或无法解析）就继续向下一优先级回退，最终兜底为内置定档，避免节点报错。
    取到的值作为块长上限，再按 total_frames 做尾块自适应（见 plan_chunk_frames），
    避免尾块帧数过少导致尾段伪影；total_frames 缺省时保持原样。
    temporal_overlap 默认固定为 1，不随块长变化；模板显式声明时仍以模板为准。
    """
    name = str(target or "").strip().upper()
    plan = _TEMPORAL_PLAN.get(name) or _TEMPORAL_PLAN["720P"]
    defaults = template.get("defaults") if isinstance(template, dict) else None
    defaults = defaults if isinstance(defaults, dict) else {}
    candidates = []
    if "FRAMES_PER_CHUNK" in defaults:
        candidates.append(defaults.get("FRAMES_PER_CHUNK"))
    if frames_override is not None:
        candidates.append(frames_override)
    candidates.append(plan["frames_per_chunk"])
    frames = plan["frames_per_chunk"]
    for raw in candidates:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value >= 1 and (value - 1) % 4 == 0:
            frames = value
            break
    try:
        overlap = int(defaults.get("TEMPORAL_OVERLAP", plan["temporal_overlap"]))
    except (TypeError, ValueError):
        overlap = plan["temporal_overlap"]
    return plan_chunk_frames(total_frames, frames), max(0, overlap)


def upscale_video(source_path, *, base_url, template, target, width, height,
                  timeout=3600, submit_timeout=60, frames_per_chunk=None,
                  total_frames=None, on_progress=None, sid=None) -> dict:
    """按超分模板放大视频，返回含 video_url 与超分元数据的字典。

    width / height 为工具层 ffmpeg 探测到的源分辨率，避免重复探测。
    frames_per_chunk 为用户设置的块长覆盖（模板 defaults 显式声明时以模板为准）。
    total_frames 为工具层探测的源总帧数（估计值即可），用于尾块自适应；缺省不调整。
    失败抛 UpscaleError（继承 VideoGenError）。
    """
    if not isinstance(template, dict) or not isinstance(template.get("graph"), dict):
        raise UpscaleError("未找到可用的视频超分模板")
    factor, out_w, out_h, err = plan_scale(
        width, height, target, _max_factor(template))
    if err:
        raise UpscaleError(err)

    try:
        base = _ci._base_url(base_url)
        video_name = _upload_video(base, source_path, timeout=submit_timeout)
        seed = random.randint(0, 2 ** 63 - 1)
        frames_per_chunk, temporal_overlap = _temporal_plan(
            template, target, frames_per_chunk, total_frames=total_frames)
        values = {
            "{{VIDEO}}": video_name,
            "{{UPSCALE_FACTOR}}": factor,
            "{{SEED}}": seed,
            "{{TEMPORAL_CHUNK}}": _temporal_chunk(template),
            "{{FRAMES_PER_CHUNK}}": frames_per_chunk,
            "{{TEMPORAL_OVERLAP}}": temporal_overlap,
            "{{OUTPUT_PREFIX}}": f"video/upscaled_{uuid.uuid4().hex[:10]}",
        }
        graph = _ci._substitute(copy.deepcopy(template["graph"]), values)
        _video_comfy._prune_graph(graph)

        client_id = str(uuid.uuid4())
        cancel_token = _media_cancel.register(
            sid, "video", "comfyui",
            lambda: _ci.interrupt(base, client_id))

        def emit(fields):
            if not on_progress:
                return
            try:
                on_progress(stage=fields.get("stage"),
                            percent=fields.get("percent"))
            except TypeError:
                try:
                    on_progress(stage=fields.get("stage"))
                except Exception:
                    pass
            except Exception:
                pass

        began = time.monotonic()
        try:
            reporter = _ci._ProgressReporter(emit)
            reporter.emit(stage="queued", percent=None)
            ws = _ci._connect_ws(base, client_id)
            try:
                prompt_id = _ci._submit(base, graph, client_id)
            except Exception:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                raise
            stop_event = threading.Event()
            thread = threading.Thread(
                target=reporter.run,
                args=(base, client_id, prompt_id, stop_event, ws),
                daemon=True, name="comfy-upscale-ws")
            thread.start()
            try:
                entry = _ci._poll(
                    base, prompt_id, time.monotonic() + max(1, int(timeout)),
                    on_tick=lambda: _ci._poll_fallback_running(
                        base, prompt_id, reporter),
                    cancel_token=cancel_token,
                    cancel_message="视频超分已取消（用户删除了该任务）",
                    timeout_message=(
                        "视频超分超时（可能仍在排队或生成），请稍后重试或调大"
                        "「视频超分最大等待时间」"))
            finally:
                stop_event.set()
            reporter.emit(stage="done", percent=100)
            video_url = _video_comfy._find_video_url(base, entry)
            return {
                "video_url": video_url,
                "elapsed": int(time.monotonic() - began),
                "factor": factor,
                "width": out_w,
                "height": out_h,
                "target": str(target).strip().upper(),
                "seed": seed,
                "template": str(template.get("id") or ""),
                "provider": "comfyui",
            }
        finally:
            _media_cancel.unregister(sid, "video", cancel_token)
    except UpscaleError:
        raise
    except _ci.ComfyError as e:
        raise UpscaleError(str(e)) from e
