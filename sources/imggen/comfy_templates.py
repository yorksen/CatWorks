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
"""comfy_templates.py — ComfyUI 工作流模板管理

职责单一：把内置模板播种到唯一运行目录，并提供列表、读取、导入、复制、
恢复、删除与按任务解析。

- 运行期只读 `Workspace/comfy_templates/`；应用资源中的 `sources/comfy_templates/`
  只作为首次播种与「恢复内置模板」的来源。
- 模板为包装结构：{id, name, media, task, description?, defaults?, limits?,
  reference?, graph}，其中 graph 为 ComfyUI「Export (API)」导出的节点图。
- 模板 ID 以**文件名**为准（只用 [A-Za-z0-9_-]，杜绝路径穿越）：资源管理器手工
  拷贝进目录的模板，即使内部 id 与文件名不一致，也按文件名识别，保证列表展示的
  模板与可删除的文件一一对应；文件名含其他字符时自动归一，重名自动加后缀。
- 内置 / 用户身份由「文件名是否出现在播种源文件名中」运行时计算，不写入文件。
"""

import copy
import hashlib
import json
import re
from pathlib import Path

from sources.core.paths import BASE, RESOURCE_DIR
from sources.imggen import comfy_weights

# 内置模板播种源：随应用分发，只读
SEED_DIR = RESOURCE_DIR / "sources" / "comfy_templates"
# 运行时唯一模板目录：内置模板播种到这里，用户模板也在这里
USER_DIR = BASE / "Workspace" / "comfy_templates"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MEDIA_CHOICES = ("image", "video")
# 转换工具导出的模板中，需用户补全的数值字段统一填这个占位值
PLACEHOLDER = "[待用户填写，为数值无需双引号]"
_TASKS_BY_MEDIA = {
    "image": ("t2i", "i2i"),
    "video": ("t2v", "fl2v", "ref2v", "upscale"),
}
# 同类任务的默认模板 ID（配置缺失或指向无效模板时回退）
DEFAULT_BY_TASK = {
    "t2i": "minimax_h3_image_t2i",
    "i2i": "minimax_h3_image_edit",
    "t2v": "minimax_h3_video_t2v",
    "fl2v": "minimax_h3_video_fl2v",
    "ref2v": "minimax_h3_video_ref2v",
    "upscale": "seedvr2_video_upscale",
}
# 超分模板支持的目标分辨率档位
_UPSCALE_TARGETS = ("720P", "1080P")


def _weights_cache_dir():
    return USER_DIR / ".weights"


def _invalidate_weights_cache(template_id):
    try:
        comfy_weights.invalidate_weights(_weights_cache_dir(), template_id)
    except OSError as exc:
        print(f"[comfy_templates] 清理权重缓存失败 {template_id}: {exc}")


def valid_id(template_id) -> bool:
    """模板 ID 是否合法（同时作为文件名，禁止路径穿越）。"""
    return bool(_ID_RE.match(str(template_id or "")))


def _public(template) -> dict:
    """去掉 graph 的轻量视图，供列表接口返回。"""
    return {k: v for k, v in template.items() if k != "graph"}


def _builtin_ids() -> set:
    """内置模板 ID 集合：由播种源文件名计算。"""
    try:
        return {p.stem for p in SEED_DIR.glob("*.json") if p.is_file()}
    except OSError:
        return set()


def ensure_builtin_templates() -> bool:
    """把内置模板播种 / 升级到 USER_DIR。

    - 缺失：直接播种；
    - 已存在且与随应用分发的种子一致：跳过；
    - 已存在但内容不同：先备份旧副本到 `USER_DIR/backup/`，再用种子覆盖。
      应用升级会给内置模板带来新能力（如 MTV 模板的 `guide_image` 首帧锚定），
      若只播种缺失，老工作区会一直停留在旧版模板，新能力静默失效；备份失败时
      不覆盖，避免丢失用户在内置模板上的手动修改（要长期自定义请复制为独立模板）。

    返回是否可写 USER_DIR；失败只记录日志，不阻塞应用启动。
    """
    try:
        USER_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"[comfy_templates] 无法写入 {USER_DIR}：{e}")
        return False
    try:
        seeds = sorted(SEED_DIR.glob("*.json"))
    except OSError:
        return True
    for src in seeds:
        dst = USER_DIR / src.name
        try:
            data = src.read_bytes()
        except OSError as e:
            print(f"[comfy_templates] 读取内置模板 {src.name} 失败：{e}")
            continue
        if dst.exists():
            try:
                if dst.read_bytes() == data:
                    continue
                backup_dir = USER_DIR / "backup"
                backup_dir.mkdir(parents=True, exist_ok=True)
                (backup_dir / src.name).write_bytes(dst.read_bytes())
            except OSError as e:
                print(f"[comfy_templates] 备份旧模板 {src.name} 失败：{e}")
                continue
            print(f"[comfy_templates] 内置模板 {src.stem} 已升级，旧副本备份到 backup/")
        try:
            dst.write_bytes(data)
        except OSError as e:
            print(f"[comfy_templates] 播种 {src.name} 失败：{e}")
            continue
        _invalidate_weights_cache(src.stem)
    return True


def _normalize_reference(ref):
    """校验并归一参考图能力描述；非法返回 (None, 错误文案)。

    None 表示模板显式声明不支持参考图（合法）。
    """
    if ref is None:
        return None, None
    if not isinstance(ref, dict):
        return None, "reference 必须是对象或 null"
    max_refs = ref.get("max")
    if max_refs is not None:
        try:
            max_refs = int(max_refs)
        except (TypeError, ValueError):
            return None, "reference.max 必须是整数"
        if not (1 <= max_refs <= 100):
            return None, "reference.max 必须在 1~100 之间"
    out = {"max": max_refs}
    for key in ("conditioning_node", "input_prefix", "text_node", "text_prefix"):
        if ref.get(key) is not None:
            out[key] = str(ref[key])
    if ref.get("index_base") is not None:
        try:
            index_base = int(ref["index_base"])
        except (TypeError, ValueError):
            return None, "reference.index_base 必须是 0 或 1"
        if index_base not in (0, 1):
            return None, "reference.index_base 必须是 0 或 1"
        out["index_base"] = index_base
    branch = ref.get("branch")
    if isinstance(branch, dict):
        load = str(branch.get("load") or "").strip()
        chain = branch.get("chain") or []
        if load and isinstance(chain, list):
            out["branch"] = {"load": load,
                             "chain": [str(x) for x in chain if str(x).strip()]}
    return out, None


def _normalize_audio(audio):
    """校验并归一参考音频能力描述；None 表示模板显式不支持音频。"""
    if audio is None:
        return None, None
    if not isinstance(audio, dict):
        return None, "audio 必须是对象或 null"
    out = {}
    if audio.get("max") is not None:
        try:
            max_audios = int(audio["max"])
        except (TypeError, ValueError):
            return None, "audio.max 必须是整数"
        if not (0 <= max_audios <= 100):
            return None, "audio.max 必须在 0~100 之间"
        out["max"] = max_audios
    # required：模板声明调用方必须传参考音频（应用层硬校验，不传给 ComfyUI）
    if isinstance(audio.get("required"), bool):
        out["required"] = audio["required"]
    elif audio.get("required") is not None:
        out["required"] = bool(audio["required"])
    # lock：模板声明「音频锚定 + 音轨直通」语义标记（不传给 ComfyUI）
    if isinstance(audio.get("lock"), bool):
        out["lock"] = audio["lock"]
    elif audio.get("lock") is not None:
        out["lock"] = bool(audio["lock"])
    for key in ("conditioning_node", "input_prefix", "audio_vae_node"):
        if audio.get(key) is not None:
            out[key] = str(audio[key])
    if audio.get("index_base") is not None:
        try:
            index_base = int(audio["index_base"])
        except (TypeError, ValueError):
            return None, "audio.index_base 必须是 0 或 1"
        if index_base not in (0, 1):
            return None, "audio.index_base 必须是 0 或 1"
        out["index_base"] = index_base
    branch = audio.get("branch")
    if isinstance(branch, dict):
        load = str(branch.get("load") or "").strip()
        chain = branch.get("chain") or []
        if load and isinstance(chain, list):
            out["branch"] = {"load": load,
                             "chain": [str(x) for x in chain if str(x).strip()]}
    return out, None


def _normalize_guide_image(meta):
    """校验并归一首帧衔接能力描述（AddGuide.image 锚定上一段尾帧）。

    这是可选增强能力：缺失或非法都降级为「不支持」，不拒绝模板导入。
    返回 None 表示不支持。
    """
    if not isinstance(meta, dict):
        return None
    load_node = str(meta.get("load_node") or "").strip()
    if not load_node:
        return None
    placeholder = str(meta.get("placeholder") or "{{GUIDE_IMAGE}}").strip()
    if not (placeholder.startswith("{{") and placeholder.endswith("}}")):
        return None
    return {
        "load_node": load_node,
        "input": str(meta.get("input") or "image").strip() or "image",
        "placeholder": placeholder,
    }


def _normalize_frames(frames):
    """校验并归一 fl2v 的首/尾帧描述。"""
    if frames is None:
        return None, None
    if not isinstance(frames, dict):
        return None, "frames 必须是对象或 null"
    out = {}
    for key in ("conditioning_node", "first_input", "last_input",
                "first_load", "last_load"):
        if frames.get(key) is not None:
            out[key] = str(frames[key])
    return out, None


def _normalize_upscale(upscale):
    """校验并归一视频超分能力描述；非法返回 (None, 错误文案)。"""
    if not isinstance(upscale, dict):
        return None, "upscale 必须是对象"
    raw_targets = upscale.get("targets")
    if not isinstance(raw_targets, list):
        return None, "upscale.targets 必须是非空数组"
    targets = []
    for item in raw_targets:
        value = str(item or "").strip().upper()
        if value not in _UPSCALE_TARGETS:
            return None, "upscale.targets 只能包含 720P / 1080P"
        if value not in targets:
            targets.append(value)
    if not targets:
        return None, "upscale.targets 不能为空"
    default = str(upscale.get("default") or targets[0]).strip().upper()
    if default not in targets:
        return None, "upscale.default 必须属于 upscale.targets"
    try:
        max_factor = float(upscale.get("max_factor", 4.0))
    except (TypeError, ValueError):
        return None, "upscale.max_factor 必须是数字"
    if not (1.01 <= max_factor <= 8.0):
        return None, "upscale.max_factor 必须在 1.01~8.0 之间"
    return {"targets": targets, "default": default,
            "max_factor": round(max_factor, 2)}, None


def _graph_has_class(graph, names) -> bool:
    """判断 API 图中是否包含指定 class_type。"""
    wanted = {str(n) for n in names}
    return any(isinstance(node, dict)
               and str(node.get("class_type") or "") in wanted
               for node in (graph or {}).values())


def _graph_uses_placeholder(graph, placeholder) -> bool:
    """判断 API 图中是否存在与占位符完全相等的字符串值。"""
    target = str(placeholder)

    def walk(node):
        if isinstance(node, dict):
            return any(walk(v) for v in node.values())
        if isinstance(node, list):
            return any(walk(v) for v in node)
        return isinstance(node, str) and node.strip() == target

    return walk(graph)


def _normalize_limits(limits, media="image"):
    """只保留已知限制字段，非法值忽略。

    图片尺寸（min_pixels 等）与视频帧率/分辨率档位并存；视频模板的
    min_frames / max_frames / frame_step 由导入层强制校验。
    """
    if not isinstance(limits, dict):
        return {}
    out = {}
    for key in ("min_pixels", "max_pixels", "min_side", "max_side", "step"):
        try:
            value = int(limits.get(key))
        except (TypeError, ValueError):
            continue
        if value > 0:
            out[key] = value
    for key in ("min_frames", "max_frames", "frame_step", "fps"):
        try:
            value = int(limits.get(key))
        except (TypeError, ValueError):
            continue
        if value > 0:
            out[key] = value
    for key in ("resolutions", "ratios"):
        values = limits.get(key)
        if isinstance(values, list):
            items = [str(v).strip() for v in values if str(v).strip()]
            if items:
                out[key] = items
    return out


def _wrap(data, tid, source) -> dict | None:
    """把包装结构或裸 API 图统一成模板字典；非法返回 None。

    tid 为运行时模板 ID，由调用方按文件名确定（不使用文件内部的 id 字段，
    避免手工拷贝的模板 id 与文件名不一致导致「列表可见但删不掉」）。
    """
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("graph"), dict):
        meta = dict(data)
        graph = meta.pop("graph")
    else:
        meta = {}
        graph = data
    # UI 格式（nodes/links）不是 API 图，直接拒绝
    if not graph or ("nodes" in graph and "links" in graph):
        return None
    tid = str(tid)
    if not valid_id(tid):
        return None
    media = str(meta.get("media") or "image")
    if media not in _MEDIA_CHOICES:
        media = "image"
    task = str(meta.get("task") or _TASKS_BY_MEDIA[media][0])
    if task not in _TASKS_BY_MEDIA[media]:
        return None
    tpl = {
        "id": tid,
        "name": str(meta.get("name") or tid),
        "media": media,
        "task": task,
        "description": str(meta.get("description") or ""),
        "defaults": dict(meta.get("defaults") or {}),
        "limits": _normalize_limits(meta.get("limits"), media),
        "source": source,
        "file": f"{tid}.json",
        "graph": graph,
    }
    # 只有显式声明 reference 才写入；缺省表示「按 graph 已连接槽位回退」
    if "reference" in meta:
        reference, err = _normalize_reference(meta.get("reference"))
        if err:
            return None
        tpl["reference"] = reference
    if "audio" in meta:
        audio, err = _normalize_audio(meta.get("audio"))
        if err:
            return None
        tpl["audio"] = audio
    if "frames" in meta:
        frames, err = _normalize_frames(meta.get("frames"))
        if err:
            return None
        tpl["frames"] = frames
    if "upscale" in meta:
        upscale, err = _normalize_upscale(meta.get("upscale"))
        if err:
            return None
        tpl["upscale"] = upscale
    if "guide_image" in meta:
        guide = _normalize_guide_image(meta.get("guide_image"))
        if guide is not None:
            tpl["guide_image"] = guide
    return tpl


def _load_file(path, source, rid=None) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    tpl = _wrap(data, rid or path.stem, source)
    if tpl:
        tpl["file"] = path.name
    return tpl


def _iter_dir(directory):
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.json"))


def _scan_templates() -> list:
    """扫描运行时目录，返回 [(path, source, runtime_id)]。

    运行时 ID 由文件名确定：合法文件名直接使用；含中文/空格等字符的文件名
    归一为合法 ID；归一后重名自动追加 -2/-3。内置模板先占位，保证其 ID 恒等于
    播种源文件名。
    """
    builtin = _builtin_ids()
    entries = []
    for path in _iter_dir(USER_DIR):
        source = "builtin" if path.stem in builtin else "user"
        entries.append((path, source))
    entries.sort(key=lambda e: (0 if e[1] == "builtin" else 1, e[0].name))
    taken, out = set(), []
    for path, source in entries:
        base = path.stem if valid_id(path.stem) else _slugify(path.stem)
        rid = _unique_id(base, taken)
        taken.add(rid)
        out.append((path, source, rid))
    return out


def list_templates(media=None, task=None) -> list:
    """列出运行时模板（不含 graph），按内置优先排序。"""
    if not ensure_builtin_templates():
        # 目录不可写：返回空列表，由接口层给出可读提示
        return []
    out = []
    for path, source, rid in _scan_templates():
        tpl = _load_file(path, source, rid)
        if not tpl:
            continue
        if media and tpl["media"] != media:
            continue
        if task and tpl["task"] != task:
            continue
        out.append(_public(tpl))
    out.sort(key=lambda t: (0 if t.get("source") == "builtin" else 1,
                            str(t.get("name") or t["id"])))
    return out


def get_template(template_id) -> dict | None:
    """按 ID 取完整模板（含 graph）；找不到返回 None。"""
    if not valid_id(template_id):
        return None
    if not ensure_builtin_templates():
        return None
    for path, source, rid in _scan_templates():
        if rid == template_id:
            return _load_file(path, source, rid)
    return None


def get_template_weights(template_id, media=None):
    """按 ID 查看模版权重；media 用于隔离图片与视频接口。"""
    template = get_template(template_id)
    if template is None or (media is not None and template.get("media") != media):
        return None, "模板不存在"
    return comfy_weights.load_weights(template, _weights_cache_dir())


def resolve_template(task, preferred_id=None) -> dict | None:
    """按任务解析模板：优先指定 ID，其次内置默认，最后同类第一个。"""
    if preferred_id:
        tpl = get_template(preferred_id)
        if tpl and tpl["task"] == task:
            return tpl
    default_id = DEFAULT_BY_TASK.get(task)
    if default_id:
        tpl = get_template(default_id)
        if tpl and tpl["task"] == task:
            return tpl
    candidates = list_templates(task=task)
    if candidates:
        return get_template(candidates[0]["id"])
    return None


def _slugify(name) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(name or "").strip()).strip("-_").lower()
    if not s:
        # 纯中文/符号名：用名称哈希生成稳定 ID，保证列表与删除拿到同一个 ID
        s = "tpl-" + hashlib.sha1(str(name or "").encode("utf-8")).hexdigest()[:10]
    return s[:64]


def _taken_ids() -> set:
    return {t["id"] for t in list_templates()}


def _unique_id(base_id, taken) -> str:
    tid = base_id
    suffix = 2
    while tid in taken:
        tail = f"-{suffix}"
        tid = base_id[: 64 - len(tail)] + tail
        suffix += 1
    return tid


def _save_user(tpl) -> str | None:
    """把模板写入 USER_DIR（原子替换）；失败返回错误文案。"""
    try:
        USER_DIR.mkdir(parents=True, exist_ok=True)
        path = USER_DIR / f"{tpl['id']}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(tpl, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        return f"无法写入 Workspace/comfy_templates：{e}"
    return None


def _parse_payload(payload):
    """从导入载荷取出 (meta, graph, 错误)。兼容包装结构 / 裸 API 图 / json_text。"""
    if not isinstance(payload, dict):
        return None, None, "导入内容格式不正确"
    meta = dict(payload)
    if isinstance(payload.get("graph"), dict):
        return meta, payload["graph"], None
    data = payload.get("data")
    if not isinstance(data, dict) and payload.get("json_text"):
        try:
            data = json.loads(payload["json_text"])
        except ValueError:
            return None, None, "工作流 JSON 解析失败"
    if not isinstance(data, dict):
        return None, None, "缺少工作流内容"
    if isinstance(data.get("graph"), dict):
        merged = {**data, **meta}
        return merged, data["graph"], None
    return meta, data, None


def import_template(payload) -> tuple:
    """导入用户模板，返回 (模板轻量视图, 错误文案)。

    名称 / 媒体 / 任务类型一律取自模板文件本身：media 必须为 image 或 video，
    task 必须属于该媒体的任务集合（图片 t2i/i2i，视频 t2v/fl2v/ref2v/upscale），name 必填；
    名称与现有模板重复时自动追加 (1)、(2)…… 校验失败不落盘，目录中不会留下
    无效模板文件。
    """
    meta, graph, err = _parse_payload(payload)
    if err:
        return None, err
    if not isinstance(graph, dict) or not graph:
        return None, "工作流不能为空"
    if "nodes" in graph and "links" in graph:
        return None, "这是 UI 格式工作流，请在 ComfyUI 中导出 API 格式后再导入"

    name = str(meta.get("name") or "").strip()
    if not name:
        return None, "模板缺少 name 字段，无法导入"
    media = str(meta.get("media") or "").strip()
    if media not in _MEDIA_CHOICES:
        return None, '模板的 media 字段必须为 "image" 或 "video"'
    task = str(meta.get("task") or "").strip()
    if task not in _TASKS_BY_MEDIA[media]:
        allowed = " / ".join(_TASKS_BY_MEDIA[media])
        return None, f"模板的 task 字段必须为 {allowed}"
    for key in ("defaults", "limits", "reference", "audio", "frames", "upscale"):
        if _has_placeholder(meta.get(key)):
            return None, f"请先把 {key} 中的 {PLACEHOLDER} 改成实际数值再导入"

    has_reference = "reference" in meta
    reference = None
    if has_reference:
        reference, ref_err = _normalize_reference(meta.get("reference"))
        if ref_err:
            return None, ref_err
    has_audio = "audio" in meta
    audio = None
    if has_audio:
        audio, audio_err = _normalize_audio(meta.get("audio"))
        if audio_err:
            return None, audio_err
    has_frames = "frames" in meta
    frames = None
    if has_frames:
        frames, frames_err = _normalize_frames(meta.get("frames"))
        if frames_err:
            return None, frames_err
    has_upscale = "upscale" in meta
    upscale = None
    if has_upscale:
        upscale, upscale_err = _normalize_upscale(meta.get("upscale"))
        if upscale_err:
            return None, upscale_err

    raw_limits = meta.get("limits") if isinstance(meta.get("limits"), dict) else {}
    limits = _normalize_limits(raw_limits, media)
    if task == "upscale":
        if not has_upscale:
            return None, ("视频超分模板必须声明 upscale"
                          "（targets / default / max_factor）")
        if not _graph_has_class(graph, ("LoadVideo",)):
            return None, "视频超分模板必须包含 LoadVideo 节点"
        if not _graph_has_class(graph, ("SaveVideo",)):
            return None, "视频超分模板必须包含 SaveVideo 节点"
        if not _graph_uses_placeholder(graph, "{{VIDEO}}"):
            return None, "视频超分模板的 LoadVideo.file 必须使用 {{VIDEO}} 占位符"
    elif media == "video":
        missing = [k for k in ("min_frames", "max_frames", "frame_step") if k not in limits]
        if missing:
            return None, ("视频模板的 limits 必须声明 " + " / ".join(missing)
                          + "（最小帧数、最大帧数、帧步进）")
        if limits["min_frames"] > limits["max_frames"]:
            return None, "limits.min_frames 不能大于 max_frames"
        if "fps" in raw_limits and "fps" not in limits:
            return None, "limits.fps 必须为正整数"
        for key in ("resolutions", "ratios"):
            if key in raw_limits and key not in limits:
                return None, f"limits.{key} 必须为非空字符串数组"
        if task == "fl2v":
            if not frames or not (frames.get("first_load") or frames.get("last_load")):
                return None, ("首尾帧模板必须在 frames 中声明 first_load / last_load "
                              "（至少一个首帧或尾帧 LoadImage 节点 ID）")
        if task == "ref2v":
            if not reference or not reference.get("branch"):
                return None, ("参考图模板必须在 reference 中声明参考图分支"
                              "（branch.load 至少包含一个 LoadImage 节点 ID）")

    name = _unique_name(name, {t["name"] for t in list_templates()})
    raw_id = str(meta.get("id") or "").strip()
    if raw_id and not valid_id(raw_id):
        return None, "模板 ID 只能包含字母、数字、下划线或中划线，长度 1~64"
    base_id = raw_id or _slugify(name)
    tid = _unique_id(base_id, _taken_ids())

    tpl = {
        "id": tid,
        "name": name,
        "media": media,
        "task": task,
        "description": str(meta.get("description") or ""),
        "defaults": dict(meta.get("defaults") or {}),
        "limits": limits,
        "graph": graph,
    }
    if has_reference:
        tpl["reference"] = reference
    if has_audio:
        tpl["audio"] = audio
    if has_frames:
        tpl["frames"] = frames
    if has_upscale:
        tpl["upscale"] = upscale
    save_err = _save_user(tpl)
    if save_err:
        return None, save_err
    _invalidate_weights_cache(tid)
    tpl["source"] = "user"
    tpl["file"] = f"{tid}.json"
    return _public(tpl), None


def _unique_name(name, taken) -> str:
    """名称冲突时追加 (1)、(2)……，保证列表中可区分。"""
    if name not in taken:
        return name
    i = 1
    while f"{name}({i})" in taken:
        i += 1
    return f"{name}({i})"


def _has_placeholder(value) -> bool:
    """递归判断字段里是否残留「待用户填写」占位值。"""
    if isinstance(value, str):
        return PLACEHOLDER in value
    if isinstance(value, dict):
        return any(_has_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_placeholder(v) for v in value)
    return False


def _inject_placeholders(graph, reference) -> tuple:
    """把常见节点的值替换为占位符，返回 (新图, 原始尺寸)。

    只做「值恰好是字面量」的替换；识别不到的节点保留原值，由用户按需自行修改。
    """
    g = copy.deepcopy(graph)
    sizes = {"WIDTH": None, "HEIGHT": None, "OUT_WIDTH": None, "OUT_HEIGHT": None}
    _inject_prompt(g)
    for node in g.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        for key in ("seed", "noise_seed"):
            value = inputs.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                inputs[key] = "{{SEED}}"
        cls = str(node.get("class_type", ""))
        if cls.endswith("ImageScale"):
            pairs = (("width", "OUT_WIDTH"), ("height", "OUT_HEIGHT"))
        elif "Latent" in cls or "Conditioning" in cls:
            pairs = (("width", "WIDTH"), ("height", "HEIGHT"))
        else:
            continue
        for key, name in pairs:
            value = inputs.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                inputs[key] = "{{" + name + "}}"
                if sizes[name] is None:
                    sizes[name] = value
    branch = (reference or {}).get("branch") or {}
    load = g.get(str(branch.get("load") or ""))
    if isinstance(load, dict) and "image" in (load.get("inputs") or {}):
        load["inputs"]["image"] = "{{IMAGE_1}}"
    return g, sizes


def _inject_prompt(graph) -> bool:
    """从采样器的 positive 上游找文本节点，替换为 {{PROMPT}}。"""
    for node in graph.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        link = (inputs or {}).get("positive")
        if not (isinstance(link, list) and len(link) == 2):
            continue
        found = _find_text_node(graph, str(link[0]))
        if found is not None:
            target, key = found
            target["inputs"][key] = "{{PROMPT}}"
            return True
    for node in graph.values():
        cls = str(node.get("class_type", ""))
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if cls.startswith("CLIPTextEncode") and isinstance(inputs, dict) and "text" in inputs:
            inputs["text"] = "{{PROMPT}}"
            return True
    return False


def _find_text_node(graph, start) -> tuple:
    """沿链接向上游广度优先，返回最像提示词的 (节点, 键)。

    优先 CLIPTextEncode.text 与标题含 user_prompt 的节点；跳过 system / negative
    分支，避免把用户提示词写进系统提示词或负向提示词。
    """
    queue = [(start, 0)]
    seen = {start}
    candidates = []
    while queue:
        nid, depth = queue.pop(0)
        node = graph.get(nid)
        if not isinstance(node, dict) or depth > 6:
            continue
        inputs = node.get("inputs") or {}
        cls = str(node.get("class_type", ""))
        title = str((node.get("_meta") or {}).get("title") or "").lower()
        system_like = "system" in title or "系统" in title
        if not system_like:
            if cls.startswith("CLIPTextEncode") and isinstance(inputs.get("text"), str):
                return node, "text"
            if ("user" in title or "用户" in title) and isinstance(inputs.get("value"), str):
                return node, "value"
            for key in ("text", "value"):
                value = inputs.get(key)
                if isinstance(value, str) and len(value) <= 400:
                    candidates.append((len(value), node, key))
        for key, value in inputs.items():
            low = key.lower()
            if system_like or "system" in low or "negative" in low:
                continue
            if isinstance(value, list) and len(value) == 2:
                upstream = str(value[0])
                if upstream in graph and upstream not in seen:
                    seen.add(upstream)
                    queue.append((upstream, depth + 1))
    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, node, key = candidates[0]
        return node, key
    return None


def convert_api_graph(graph, filename="", media="image") -> tuple:
    """把 ComfyUI API 工作流包装成应用模板，返回 (模板字典, 错误文案)。

    仅补全元数据，不改动节点图；无法确定的字段写「待用户填写」，由用户导出后
    补全，再通过「导入模板」导入。media=video 时按视频任务推断并注入占位符。
    """
    if not isinstance(graph, dict) or not graph:
        return None, "工作流不能为空"
    if "nodes" in graph and "links" in graph:
        return None, "这是 UI 格式工作流，请在 ComfyUI 中使用「导出 (API)」后再转换"
    for nid, node in graph.items():
        if not isinstance(node, dict) or "class_type" not in node:
            return None, f"节点 {nid} 缺少 class_type，不是有效的 API 格式工作流"
    if media == "video":
        return _convert_video_graph(graph, filename)

    stem = str(filename or "").strip()
    if stem.lower().endswith(".json"):
        stem = stem[:-5]
    name = stem.strip() or "待用户填写"
    reference = _infer_reference(graph)
    task = "i2i" if (reference or _has_load_image(graph)) else "t2i"
    graph, sizes = _inject_placeholders(graph, reference)
    return {
        "id": _slugify(name),
        "name": name,
        "media": "image",
        "task": task,
        "description": "由 ComfyUI 工作流转换生成：提示词/种子/尺寸/参考图已尽量替换为占位符；"
                       f"请把 defaults、limits 里剩余的 {PLACEHOLDER} 改成实际数值后再通过"
                       "「导入模板」导入。",
        "defaults": {
            "WIDTH": sizes["WIDTH"] if sizes["WIDTH"] is not None else PLACEHOLDER,
            "HEIGHT": sizes["HEIGHT"] if sizes["HEIGHT"] is not None else PLACEHOLDER,
            "OUT_WIDTH": sizes["OUT_WIDTH"] if sizes["OUT_WIDTH"] is not None else PLACEHOLDER,
            "OUT_HEIGHT": sizes["OUT_HEIGHT"] if sizes["OUT_HEIGHT"] is not None else PLACEHOLDER,
            "ENABLE_PE": False,
        },
        "limits": {
            "min_pixels": PLACEHOLDER,
            "max_pixels": PLACEHOLDER,
            "min_side": PLACEHOLDER,
            "max_side": PLACEHOLDER,
            "step": PLACEHOLDER,
        },
        "reference": reference,
        "graph": graph,
    }, None


def _has_load_image(graph) -> bool:
    return any(str(n.get("class_type", "")).endswith("LoadImage")
               for n in graph.values() if isinstance(n, dict))


def _infer_reference(graph):
    """按已连接的 images.image_n 槽位推断参考图能力；推不出来返回 None。"""
    prefix = "images.image_"
    cond_id, slots = None, 0
    for nid, node in graph.items():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        n = sum(1 for k, v in inputs.items()
                if str(k).startswith(prefix) and isinstance(v, list) and len(v) == 2)
        if n > slots:
            cond_id, slots = nid, n
    if not cond_id:
        return None
    first = graph[cond_id]["inputs"].get(prefix + "1")
    branch = _infer_branch(graph, first)
    if not branch:
        return None
    return {
        "conditioning_node": cond_id,
        "input_prefix": prefix,
        "max": min(slots, 100),
        "branch": branch,
    }


def _infer_branch(graph, link):
    """从第一个参考图槽位回溯到 LoadImage，返回 {"load", "chain"}。"""
    chain, seen = [], set()
    node_id = link[0] if isinstance(link, list) and link else None
    while node_id and node_id not in seen:
        seen.add(node_id)
        node = graph.get(node_id)
        if not isinstance(node, dict):
            return None
        if str(node.get("class_type", "")).endswith("LoadImage"):
            return {"load": node_id, "chain": list(reversed(chain))}
        chain.append(node_id)
        nxt = None
        for v in (node.get("inputs") or {}).values():
            if isinstance(v, list) and len(v) == 2 and str(v[0]) in graph:
                nxt = v[0]
                break
        node_id = nxt
    return None


def _find_load_node(graph, link, suffix="LoadImage"):
    """沿链接向上游找到指定类型的加载节点，返回节点 ID 或 None。"""
    node_id = link[0] if isinstance(link, list) and link else None
    seen = set()
    while node_id and node_id not in seen:
        seen.add(node_id)
        node = graph.get(str(node_id))
        if not isinstance(node, dict):
            return None
        if str(node.get("class_type", "")).endswith(suffix):
            return str(node_id)
        node_id = None
        for value in (node.get("inputs") or {}).values():
            if isinstance(value, list) and len(value) == 2 and str(value[0]) in graph:
                node_id = str(value[0])
                break
    return None


def _video_conditioning_node(graph):
    """找视频条件节点 ID：优先含 length / ref_images 槽位的节点。"""
    for nid, node in graph.items():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        cls = str(node.get("class_type", ""))
        if (cls.startswith("MiniMaxH3")
                or "length" in inputs
                or any(str(k).startswith("ref_images.ref_image_") for k in inputs)):
            return str(nid)
    return None


def _inject_video_prompt(graph, cond_inputs):
    """把视频节点的 prompt 或上游文本节点替换为 {{PROMPT}}。"""
    prompt = cond_inputs.get("prompt")
    if isinstance(prompt, str):
        cond_inputs["prompt"] = "{{PROMPT}}"
        return True
    if isinstance(prompt, list) and len(prompt) == 2:
        node = graph.get(str(prompt[0]))
        if isinstance(node, dict):
            inputs = node.get("inputs") or {}
            if isinstance(inputs.get("value"), str):
                inputs["value"] = "{{PROMPT}}"
                return True
            if isinstance(inputs.get("text"), str):
                inputs["text"] = "{{PROMPT}}"
                return True
    return _inject_prompt(graph)


def _convert_video_graph(graph, filename) -> tuple:
    """视频工作流转换：推断 t2v/fl2v/ref2v/upscale 并注入视频占位符。"""
    g = copy.deepcopy(graph)
    cond_id = _video_conditioning_node(g)
    if not cond_id:
        # 超分工作流没有视频生成节点，按 LoadVideo / SaveVideo 结构单独转换
        if _graph_has_class(g, ("LoadVideo",)):
            return _convert_upscale_graph(graph, filename)
        return None, "未找到视频生成节点（含 length 或 ref_images 槽位的节点）"
    cond_inputs = g[cond_id].setdefault("inputs", {})
    _inject_video_prompt(g, cond_inputs)

    for node in g.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        for key in ("seed", "noise_seed"):
            if isinstance(inputs.get(key), int) and not isinstance(inputs.get(key), bool):
                inputs[key] = "{{SEED}}"

    if "length" in cond_inputs:
        cond_inputs["length"] = "{{FRAMES}}"

    has_selector = False
    for node in g.values():
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type", "")).endswith("ResolutionSelector"):
            inputs = node.setdefault("inputs", {})
            if "aspect_ratio" in inputs:
                inputs["aspect_ratio"] = "{{ASPECT_RATIO}}"
                has_selector = True
            if "megapixels" in inputs:
                inputs["megapixels"] = "{{MEGAPIXELS}}"
                has_selector = True
            break
    if not has_selector:
        for key in ("width", "height"):
            value = cond_inputs.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                cond_inputs[key] = "{{" + key.upper() + "}}"

    first_load = last_load = None
    for key, placeholder in (("first_frame", "{{FIRST_FRAME}}"),
                             ("last_frame", "{{LAST_FRAME}}")):
        link = cond_inputs.get(key)
        if not isinstance(link, list) or len(link) != 2:
            continue
        load_id = _find_load_node(g, link)
        if not load_id:
            continue
        g[load_id].setdefault("inputs", {})["image"] = placeholder
        if key == "first_frame":
            first_load = load_id
        else:
            last_load = load_id

    ref_loads = []
    prefix = "ref_images.ref_image_"
    for key in sorted((k for k in cond_inputs if str(k).startswith(prefix)),
                      key=lambda k: str(k)):
        link = cond_inputs.get(key)
        if not isinstance(link, list) or len(link) != 2:
            continue
        load_id = _find_load_node(g, link)
        if not load_id:
            continue
        index = len(ref_loads) + 1
        g[load_id].setdefault("inputs", {})["image"] = "{{REF_IMAGE_%d}}" % index
        ref_loads.append(load_id)

    audio_loads = []
    audio_prefix = "ref_audios.ref_audio_"
    for key in sorted((k for k in cond_inputs if str(k).startswith(audio_prefix)),
                      key=lambda k: str(k)):
        link = cond_inputs.get(key)
        if not isinstance(link, list) or len(link) != 2:
            continue
        load_id = _find_load_node(g, link, suffix="LoadAudio")
        if not load_id:
            continue
        index = len(audio_loads) + 1
        g[load_id].setdefault("inputs", {})["audio"] = "{{REF_AUDIO_%d}}" % index
        audio_loads.append(load_id)

    if ref_loads:
        task = "ref2v"
    elif first_load or last_load:
        task = "fl2v"
    else:
        task = "t2v"

    stem = str(filename or "").strip()
    if stem.lower().endswith(".json"):
        stem = stem[:-5]
    name = stem.strip() or "待用户填写"

    tpl = {
        "id": _slugify(name),
        "name": name,
        "media": "video",
        "task": task,
        "description": "由 ComfyUI 视频工作流转换生成：提示词/种子/帧数/分辨率/参考素材已尽量"
                       "替换为占位符；请把 defaults、limits 中剩余的 "
                       f"{PLACEHOLDER} 改成实际数值后再通过「导入模板」导入。",
        "defaults": {
            "FRAMES": PLACEHOLDER,
            "SEED": 0,
        },
        "limits": {
            "min_frames": PLACEHOLDER,
            "max_frames": PLACEHOLDER,
            "frame_step": PLACEHOLDER,
            "fps": 24,
        },
        "graph": g,
    }
    if has_selector:
        tpl["defaults"]["ASPECT_RATIO"] = PLACEHOLDER
        tpl["defaults"]["MEGAPIXELS"] = PLACEHOLDER
    else:
        tpl["defaults"]["WIDTH"] = PLACEHOLDER
        tpl["defaults"]["HEIGHT"] = PLACEHOLDER
    if ref_loads:
        tpl["reference"] = {
            "conditioning_node": cond_id,
            "input_prefix": "ref_images.ref_image_",
            "index_base": 0,
            "max": min(len(ref_loads), 100),
            "branch": {"load": ref_loads[0], "chain": []},
        }
    if audio_loads:
        tpl["audio"] = {
            "conditioning_node": cond_id,
            "input_prefix": "ref_audios.ref_audio_",
            "index_base": 0,
            "max": min(len(audio_loads), 100),
            "branch": {"load": audio_loads[0], "chain": []},
        }
    if task == "fl2v":
        frames = {"conditioning_node": cond_id,
                  "first_input": "first_frame", "last_input": "last_frame"}
        if first_load:
            frames["first_load"] = first_load
        if last_load:
            frames["last_load"] = last_load
        tpl["frames"] = frames
    return tpl, None


def _convert_upscale_graph(graph, filename) -> tuple:
    """视频超分工作流转换：注入 {{VIDEO}} 等占位符并写入 upscale 元数据。

    超分图没有提示词 / 帧数 / 参考素材，只有「载入视频 → 放大 → 保存」，
    因此不套用生成模板的 defaults / limits，而是给出目标档位与最大倍数。
    """
    g = copy.deepcopy(graph)
    load_ids = [str(nid) for nid, node in g.items()
                if isinstance(node, dict)
                and str(node.get("class_type") or "") == "LoadVideo"]
    save_ids = [str(nid) for nid, node in g.items()
                if isinstance(node, dict)
                and str(node.get("class_type") or "") == "SaveVideo"]
    if not load_ids:
        return None, "视频超分工作流必须包含 LoadVideo 节点"
    if not save_ids:
        return None, "视频超分工作流必须包含 SaveVideo 节点"

    for nid in load_ids:
        inputs = g[nid].setdefault("inputs", {})
        # ComfyUI 不同版本的 LoadVideo 输入名可能是 file 或 video
        key = "file" if "file" in inputs or "video" not in inputs else "video"
        inputs[key] = "{{VIDEO}}"

    has_factor = False
    for node in g.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key in ("seed", "noise_seed"):
            if isinstance(inputs.get(key), int) and not isinstance(inputs.get(key), bool):
                inputs[key] = "{{SEED}}"
        for key in ("resize_type.multiplier", "scale_by"):
            value = inputs.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                inputs[key] = "{{UPSCALE_FACTOR}}"
                has_factor = True
        if (str(node.get("class_type") or "") == "SaveVideo"
                and isinstance(inputs.get("filename_prefix"), str)):
            inputs["filename_prefix"] = "{{OUTPUT_PREFIX}}"

    stem = str(filename or "").strip()
    if stem.lower().endswith(".json"):
        stem = stem[:-5]
    name = stem.strip() or "待用户填写"
    description = ("由 ComfyUI 视频超分工作流转换生成：已把 {{VIDEO}} / {{UPSCALE_FACTOR}} / "
                   "{{SEED}} / {{OUTPUT_PREFIX}} 写入对应节点；目标档位默认 720P / 1080P、"
                   "最大倍数 4 倍，可按需修改后再通过「导入模板」导入。")
    if not has_factor:
        description += ("注意：未识别到缩放倍数输入（resize_type.multiplier / scale_by），"
                        "请确认该工作流确实会按目标分辨率放大。")
    return {
        "id": _slugify(name),
        "name": name,
        "media": "video",
        "task": "upscale",
        "description": description,
        "defaults": {
            "TARGET": "720P",
            "TEMPORAL_CHUNK": True,
            "UPSCALE_FACTOR": 2.0,
            "SEED": 0,
        },
        "limits": {"resolutions": ["720P", "1080P"]},
        "upscale": {
            "targets": ["720P", "1080P"],
            "default": "720P",
            "max_factor": 4.0,
        },
        "graph": g,
    }, None


def reset_builtin_template(template_id) -> tuple:
    """用应用资源覆盖内置模板；返回 (轻量视图, 错误文案)。"""
    if not valid_id(template_id) or template_id not in _builtin_ids():
        return None, "只有内置模板可以恢复"
    src = SEED_DIR / f"{template_id}.json"
    if not src.is_file():
        return None, "应用内置模板缺失，请重新安装应用"
    try:
        USER_DIR.mkdir(parents=True, exist_ok=True)
        (USER_DIR / f"{template_id}.json").write_bytes(src.read_bytes())
    except OSError as e:
        return None, f"无法写入 Workspace/comfy_templates：{e}"
    _invalidate_weights_cache(template_id)
    tpl = get_template(template_id)
    if not tpl:
        return None, "应用内置模板内容无效，请重新安装应用"
    return _public(tpl), None


def delete_template(template_id) -> tuple:
    """删除用户模板；内置模板与不存在的模板返回失败。"""
    if not valid_id(template_id):
        return False, "模板 ID 非法"
    # 内置 ID 一律拒绝（扫描时内置文件优先占位，用户文件不会占用内置 ID）
    if template_id in _builtin_ids():
        return False, "内置模板不可删除"
    for path, source, rid in _scan_templates():
        if rid != template_id:
            continue
        if source == "builtin":
            return False, "内置模板不可删除"
        try:
            path.unlink()
        except OSError as e:
            return False, f"模板删除失败：{e}"
        _invalidate_weights_cache(template_id)
        return True, "已删除"
    return False, "模板不存在"
