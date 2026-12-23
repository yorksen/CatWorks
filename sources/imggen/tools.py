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
"""tools.py — 图像生成 @tool 定义

职责单一：向 ReAct 智能体暴露文生图 / 图生图工具，并负责：
  - 参数校验与中文错误返回（失败绝不落盘、不记录 metadata）；
  - 默认把生成结果写入会话临时目录，仅当用户要求保存/留档时才写会话资产目录；
  - 独占创建落盘（防同名覆盖、防并发撞名），事后可用 save_image_to_assets 复制到资产；
  - 通过 agent_context 的 file_ops / metadata 把图片路径回流给前端与固定上下文。

所有会话相关路径实时取自 contextvars（assets_root / reference_images）与
SESSION_FILES_DIR，不保存任何模块级「当前会话」状态，保证 A/B 会话并发互不影响。
"""

import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_reference_images,
    _get_session_id,
)
from sources.core import asset_paths
from sources.core import app_core
from sources.core import prompt_enhancers
from sources.imggen import (client, comfy_client, comfy_templates, image_io,
                            progress as image_progress)

MAX_PROMPT_CHARS = 5000
_EDIT_UNSUPPORTED_MODELS = {"z-image-turbo"}

# 图生图参考图数量上限：按模型能力收紧（官方文档 2026-10）
EDIT_REF_LIMIT_DEFAULT = 3          # qwen-image 系列及其它模型：1~3 张
_EDIT_REF_LIMITS = (
    ("wan2.7-image-pro", 9),        # 万相 2.7 旗舰：多图参考最多 9 张
)


def _max_edit_refs(model):
    """返回该图生图模型单次可接受的参考图数量上限。"""
    low = (model or "").lower()
    for prefix, limit in _EDIT_REF_LIMITS:
        if low.startswith(prefix):
            return limit
    return EDIT_REF_LIMIT_DEFAULT


def _config_or_error(need_edit_model=False):
    """读取当前图像配置；未配置时返回 (None, 错误文案)。

    - provider=comfyui：只要求 ComfyUI 地址，不要求 DashScope Key 与模型名；
    - provider=dashscope：need_edit_model=True 时只要求图生图模型，否则要求文生图模型；
      两类模型与 Key 均不回退到其他分组。
    """
    cfg = app_core.get_image_config()
    if cfg.get("provider") == "comfyui":
        if not cfg.get("comfy_base_url"):
            return None, ("错误：尚未配置 ComfyUI 地址，"
                          "请在「设置 → 图像生成模型」中填写 ComfyUI 地址。")
        return cfg, None
    if not cfg.get("api_key"):
        return None, ("错误：尚未配置图像生成的 DashScope API Key，"
                      "请在「设置 → 图像生成模型」中填写（不会复用大模型的 Key）。")
    if need_edit_model:
        if not cfg.get("edit_model"):
            return None, ("错误：尚未设置图生图模型，"
                          "请在「设置 → 图像生成模型」中选择图生图模型。")
    elif not cfg.get("model"):
        return None, ("错误：尚未配置图像生成模型，"
                      "请在「设置 → 图像生成模型」中选择模型并填写 DashScope API Key。")
    return cfg, None


def _check_prompt(prompt):
    text = (prompt or "").strip()
    if not text:
        return None, "错误：prompt 不能为空。"
    if len(text) > MAX_PROMPT_CHARS:
        return None, f"错误：prompt 过长（最多 {MAX_PROMPT_CHARS} 字符）。"
    return text, None


def _root_or_error():
    root = _get_assets_root()
    if root is None:
        return None, "错误：当前没有可用的会话资产目录，无法保存图片。"
    try:
        root = Path(root).resolve()
    except Exception:
        return None, "错误：当前没有可用的会话资产目录，无法保存图片。"
    return root, None


def _output_root_or_error(want_asset):
    """按是否落盘选择根：资产根或会话临时根；返回 (root, storage, 错误)。"""
    if want_asset:
        root, err = _root_or_error()
        return root, "asset", err
    root, err = asset_paths.session_temp_root(_get_session_id())
    return root, "temp", err


def _resolve_output_target(root, path, kind, stem_hint="", append_stamp=True):
    """解析目标落盘路径（图片侧参数）：委托 asset_paths.resolve_output_target。

    stem_hint 为由提示词生成的语义主干，用于默认命名（如「一只猫-2026…png」），
    避免出现纯时间戳文件名的临时产物；复制已有文件到目录时用 append_stamp=False
    沿用原主名，避免出现双时间戳。
    """
    return asset_paths.resolve_output_target(
        root, path,
        default_dir="images",
        default_prefix="图片",
        suffix=image_io.kind_suffix(kind) or ".png",
        allowed_suffixes=image_io.IMAGE_OUTPUT_SUFFIXES,
        families={".jpeg": ".jpg"},
        default_stem=stem_hint,
        append_stamp=append_stamp,
    )


def _write_exclusive(root, target, data):
    """独占创建写入图片字节（图片侧参数）：委托 asset_paths.write_exclusive_bytes。"""
    return asset_paths.write_exclusive_bytes(root, target, data)


def _rel_posix(root, path):
    return asset_paths.rel_posix(root, path)


def _md_url_key(rel):
    """Markdown 图片 URL 中的 key：只转义会破坏 URL/括号解析的字符。"""
    return rel.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _temp_image_md(rel):
    """临时图片在回答正文中的 Markdown 引用（绝对 URL，可直接渲染与迁移）。"""
    sid = str(_get_session_id() or "")
    return f"![生成图片](/api/session_ext_image?sid={sid}&key={_md_url_key(rel)})"


def _finish(root, target, tool_name, prompt, result, prefix, storage="asset"):
    """落盘 + 记录 file_ops/metadata + 返回工具正文。"""
    data = result["bytes"]
    final, err = _write_exclusive(root, target, data)
    if err:
        return err
    rel = _rel_posix(root, final)
    w, h = result.get("width") or 0, result.get("height") or 0
    size_text = f"{w}*{h}" if w and h else "未知"
    if storage == "asset":
        _flag_file_ops({"tool": tool_name, "path": rel})
    _append_metadata({
        "tool": tool_name,
        "images": [{"path": rel, "prompt": prompt, "size": size_text,
                    "storage": storage}],
    })
    if storage == "temp":
        return (f"{prefix}：{rel}（临时结果，随会话清理；尺寸 {w}x{h}，"
                f"模型 {result.get('model', '')}）\n"
                f"在回答中引用：{_temp_image_md(rel)}")
    return (f"{prefix}：{rel}（尺寸 {w}x{h}，模型 {result.get('model', '')}）\n"
            f"在回答中引用：![生成图片]({rel})")


def _ref_roots():
    """参考图可解析的根：资产根（若存在）优先，其次会话临时根。"""
    roots = []
    asset = _get_assets_root()
    if asset is not None:
        try:
            roots.append(Path(asset).resolve())
        except Exception:
            pass
    temp, _ = asset_paths.session_temp_root(_get_session_id())
    if temp is not None and all(str(temp) != str(r) for r in roots):
        roots.append(temp)
    return roots


def _unwrap_session_ref(ref):
    """把 /api/session_ext_image?sid=&key= 形式的引用还原成 key。

    其它会话的 URL 返回 None（不可跨会话取图）；普通路径原样返回。
    """
    text = (ref or "").strip()
    if "session_ext_image?" not in text:
        return text
    key = (parse_qs(urlsplit(text).query).get("key") or [""])[0]
    sid = (parse_qs(urlsplit(text).query).get("sid") or [""])[0]
    if not key:
        return text
    if sid and sid != str(_get_session_id() or ""):
        return None
    return key


def _available_refs(roots, registry):
    """错误提示用：合并各根下的可用参考图清单（同一行去重）。"""
    lines, seen = [], set()
    for root in roots:
        text = asset_paths.available_refs(
            root, registry, image_io.IMAGE_INPUT_SUFFIXES, label="参考图")
        for line in text.splitlines():
            if line in seen:
                continue
            seen.add(line)
            lines.append(line)
    return "\n".join(lines)


def _resolve_reference(ref, roots, registry):
    """按「资产根 → 临时根」顺序解析参考图（委托 asset_paths）。"""
    text = _unwrap_session_ref(ref)
    if text is None:
        return None, "该参考图来自其它会话，无法使用"
    why = ""
    for root in roots:
        p, reason = asset_paths.resolve_reference(text, root, registry)
        if p is not None:
            return p, ""
        why = reason
    if not why:
        why = f"找不到参考图「{ref}」"
    why = why.replace("找不到「", "找不到参考图「", 1)
    return None, why


@tool
def generate_image(prompt: str, path: str = "", size: str = "") -> str:
    """文生图：根据文字提示生成一张图片。

    用户要求画图 / 生成图片 / 出图时必须调用本工具真正生成，禁止用文字描述或
    Markdown 图片占位冒充结果。

    参数：
      prompt  图片描述（中文或英文均可，越具体越好）；不要超过 5000 字符
      path    可选。留空（默认）= 只生成到本次会话的临时目录，随会话清理；
              仅当用户明确或可合理推断要求保存/留档/放进资产时，才传资产相对路径
              （如 "images/cat.png"；只传文件名时落在资产根；传目录则目录内自动命名）
      size    可选尺寸，形如 "1024x1024"；留空由模型按提示词自动推荐

    成功后返回存储位置与尺寸；失败返回以「错误：」开头的中文说明。
    临时结果会出现在聊天窗口；需要长期保存在资产里时，应传 path 或事后调用
    save_image_to_assets，不要用通用写文件工具搬运。"""
    cfg, err = _config_or_error()
    if err:
        return err
    want_asset = bool((path or "").strip())
    root, storage, err = _output_root_or_error(want_asset)
    if err:
        return err
    text, err = _check_prompt(prompt)
    if err:
        return err
    try:
        image_io.normalize_size(size)
    except ValueError as e:
        return f"错误：{e}"
    timeout = cfg.get("gen_timeout") or client.IMAGE_JOB_TIMEOUT
    if cfg.get("provider") == "comfyui":
        template = comfy_templates.resolve_template("t2i", cfg.get("comfy_template_t2i"))
        if template is None:
            return ("错误：未找到可用的 ComfyUI 文生图模板，"
                    "请在「设置 → 图像生成模型」中导入或选择模板。")
        model_label = template.get("name") or "ComfyUI"
        job_id = image_progress.begin(_get_session_id(), "generate_image", model_label)
        try:
            results = comfy_client.generate_images(
                text, base_url=cfg["comfy_base_url"], template=template,
                references=None, size=size, timeout=timeout,
                enable_pe=cfg.get("comfy_enable_pe", False),
                on_progress=lambda p: image_progress.update(job_id, **p),
                sid=_get_session_id())
        except comfy_client.ComfyError as e:
            return f"错误：{e}"
        finally:
            image_progress.finish(job_id)
    else:
        model_label = cfg["model"]
        try:
            results = client.generate_images(
                text, model=cfg["model"], api_key=cfg["api_key"], size=size,
                timeout=timeout, sid=_get_session_id())
        except client.ImageGenError as e:
            return f"错误：{e}"
    if not results:
        return "错误：图像生成失败（服务端未返回图片）"
    result = results[0]
    result["model"] = model_label
    target, err = _resolve_output_target(root, path, result.get("kind") or "png", text)
    if err:
        return err
    return _finish(root, target, "generate_image", text, result, "已生成图片",
                  storage)


@tool
def edit_image(prompt: str, references: list[str], path: str = "", size: str = "") -> str:
    """图生图：以多张已有图片为参考，按提示生成一张新图片。

    用户要求基于已有图片修改 / 换风格 / 合成时必须调用本工具真正生成，
    禁止用文字描述冒充结果。

    参考图上限由当前提供方与所选模型/模板动态决定（ComfyUI 取自当前 i2i 模板的
    reference.max），调用前可先查 image_gen_guide 获取当前上限；超过上限会直接报错。

    参数：
      prompt      希望如何修改/生成图片的描述
      references  参考图列表（至少 1 项，上限见上）。每项可以是：
                    - 资产目录中的图片相对路径（如 "images/cat.png"）
                    - 上一轮生成图片的临时路径（如 "images/一只猫-….png"，
                      不确定时先用 list_session_files("images") 查看）
                    - 用户本条消息拖入的外部图片原名（如 "cat.png"）
                    - 外部图片的落盘 key（如 "cat.1a2b3c4d.png"）
                    - 工具返回的 /api/session_ext_image?sid=&key= 引用
      path        可选。留空（默认）生成到会话临时目录；要求落盘时传资产相对路径
      size        可选尺寸，形如 "1024x1024"；留空由模型自动推荐

    成功后返回保存路径与参考图信息；失败返回以「错误：」开头的中文说明。"""
    cfg, err = _config_or_error(need_edit_model=True)
    if err:
        return err
    provider = cfg.get("provider") or "dashscope"
    edit_model = cfg.get("edit_model") or ""
    if provider != "comfyui" and edit_model.lower() in _EDIT_UNSUPPORTED_MODELS:
        return (f"错误：模型 {edit_model} 不支持图生图，"
                "请在「设置 → 图像生成模型」中更换编辑模型。")
    want_asset = bool((path or "").strip())
    root, storage, err = _output_root_or_error(want_asset)
    if err:
        return err
    text, err = _check_prompt(prompt)
    if err:
        return err
    refs = [str(r).strip() for r in (references or []) if str(r).strip()]
    if not refs:
        return "错误：图生图至少需要 1 张参考图。"
    template = None
    if provider == "comfyui":
        template = comfy_templates.resolve_template(
            "i2i", cfg.get("comfy_template_i2i"))
        if template is None:
            return ("错误：未找到可用的 ComfyUI 图生图模板，"
                    "请在「设置 → 图像生成模型」中导入或选择模板。")
        limit, unsupported = comfy_client.reference_capacity(template)
        if unsupported:
            return f"错误：{unsupported}。"
        if len(refs) > limit:
            return (f"错误：当前模板最多支持 {limit} 张参考图"
                    f"（当前 {len(refs)} 张）。")
    else:
        limit = _max_edit_refs(edit_model)
        if len(refs) > limit:
            return f"错误：模型 {edit_model} 最多支持 {limit} 张参考图（当前 {len(refs)} 张）。"
    try:
        image_io.normalize_size(size)
    except ValueError as e:
        return f"错误：{e}"
    registry = _get_reference_images() or {}
    roots = _ref_roots()
    resolved, paths, names = [], [], []
    for ref in refs:
        p, why = _resolve_reference(ref, roots, registry)
        if p is None:
            return (f"错误：{why}。\n" + _available_refs(roots, registry))
        kind, reason = image_io.validate_reference(p)
        if reason:
            return f"错误：{reason}（{ref}）"
        paths.append(p)
        names.append(p.name)
        if provider != "comfyui":
            try:
                resolved.append(image_io.to_data_uri(p))
            except ValueError as e:
                return f"错误：{e}"
    timeout = cfg.get("edit_timeout") or client.IMAGE_JOB_TIMEOUT
    if provider == "comfyui":
        model_label = template.get("name") or "ComfyUI"
        job_id = image_progress.begin(_get_session_id(), "edit_image", model_label)
        try:
            results = comfy_client.generate_images(
                text, base_url=cfg["comfy_base_url"], template=template,
                references=paths, size=size, timeout=timeout,
                enable_pe=cfg.get("comfy_enable_pe", False),
                on_progress=lambda p: image_progress.update(job_id, **p),
                sid=_get_session_id())
        except comfy_client.ComfyError as e:
            return f"错误：{e}"
        finally:
            image_progress.finish(job_id)
    else:
        model_label = edit_model
        try:
            results = client.generate_images(
                text, model=edit_model, api_key=cfg["api_key"],
                references=resolved, size=size, timeout=timeout,
                sid=_get_session_id())
        except client.ImageGenError as e:
            return f"错误：{e}"
    if not results:
        return "错误：图像生成失败（服务端未返回图片）"
    result = results[0]
    result["model"] = model_label
    target, err = _resolve_output_target(root, path, result.get("kind") or "png", text)
    if err:
        return err
    prefix = f"已生成编辑后的图片（参考 {len(names)} 张：{'、'.join(names)}）"
    return _finish(root, target, "edit_image", text, result, prefix, storage)


@tool
def save_image_to_assets(path: str, target_path: str = "") -> str:
    """把本次会话临时目录里的图片保存（复制）到资产目录。

    用于图片已经生成、用户事后才要求「落盘 / 留档 / 放进资产」的场景；
    不要再重新生成图片，也不要使用通用写文件工具搬运图片。

    参数：
      path         临时图片的相对路径（如 images/一只猫-20261104-212045.png，
                   即 generate_image/edit_image 返回的路径；不确定时先用
                   list_session_files("images") 查看）
      target_path  可选。资产相对路径；留空时按 path 的同名相对位置写入资产；
                   传目录（如 "images/"）则目录内自动命名；后缀不符会补齐；
                   同名不覆盖，自动追加 (1)(2)
    只复制、不删除临时文件，聊天里的临时图片仍可继续显示和作参考图。
    """
    key = (path or "").strip()
    if not key:
        return "错误：请提供要保存的临时图片路径（如 images/一只猫-….png，"
        "可先用 list_session_files(\"images\") 查看）。"
    parts, err = asset_paths.normalize_rel(key)
    if err or not parts:
        return "错误：" + (err or "临时图片路径不合法。")
    suffix = Path(parts[-1]).suffix.lower()
    if suffix not in image_io.IMAGE_OUTPUT_SUFFIXES:
        return "错误：仅支持保存图片文件（png / jpg / jpeg / webp）。"
    temp_root, err = asset_paths.session_temp_root(_get_session_id())
    if err:
        return err
    src = temp_root.joinpath(*parts)
    if not src.is_file():
        return (f"错误：临时图片不存在：{key}。请确认路径来自 generate_image / "
                "edit_image 的返回结果，且会话未被清理。")
    asset_root, err = _root_or_error()
    if err:
        return err
    kind = "jpeg" if suffix in (".jpg", ".jpeg") else suffix.lstrip(".")
    target, err = _resolve_output_target(
        asset_root, (target_path or "").strip() or key, kind, Path(key).stem,
        append_stamp=False)
    if err:
        return "错误：" + err
    fh, final, err = asset_paths.open_exclusive(asset_root, target)
    if err:
        return "错误：" + err
    ok = False
    try:
        with fh:
            with open(src, "rb") as f:
                shutil.copyfileobj(f, fh, 1024 * 1024)
        ok = True
    except Exception as e:
        return f"错误：保存图片到资产失败：{type(e).__name__}: {e}"
    finally:
        if not ok:
            try:
                final.unlink()
            except Exception:
                pass
    rel = _rel_posix(asset_root, final)
    _flag_file_ops({"tool": "save_image_to_assets", "path": rel})
    return (f"已保存到资产：{rel}（来源临时图片 {key}，大小 "
            f"{src.stat().st_size} 字节）\n"
            f"在回答/文档中引用：![图片]({rel})")


@tool
def describe_image(reference: str, question: str = "") -> str:
    """识图：调用视觉模型获取一张已有图片的文字描述，用于回答图片内容相关问题。

    当用户询问「这张图里有什么 / 图上的字是什么 / 帮我看看这张图」等需要理解
    图片内容的问题时调用；只返回文字描述，不修改、不生成图片。

    参数：
      reference  图片引用，取值与 edit_image 的 references 一致：
                    - 资产目录中的图片相对路径（如 "images/cat.png"）
                    - 上一轮生成图片的临时路径（如 "images/一只猫-….png"，
                      不确定时先用 list_session_files("images") 查看）
                    - 用户本条消息拖入的外部图片原名（如 "cat.png"）
                    - 外部图片的落盘 key（如 "cat.1a2b3c4d.png"）
                    - /api/session_ext_image?sid=&key= 引用
      question   可选。针对图片的具体追问（如 "图里第三行文字是什么"）；
                 留空则返回完整描述（含画面内容、文字与结构图的 Mermaid 源码）

    成功后返回中文描述；失败返回以「错误：」开头的中文说明。
    识别结果按图片内容缓存，同一张图重复询问不会重复调用视觉模型。"""
    ref = (reference or "").strip()
    if not ref:
        return "错误：请提供要识别的图片引用（如 images/cat.png）。"
    q = (question or "").strip()
    if len(q) > MAX_PROMPT_CHARS:
        return f"错误：question 过长（最多 {MAX_PROMPT_CHARS} 字符）。"
    roots = _ref_roots()
    registry = _get_reference_images() or {}
    path, why = _resolve_reference(ref, roots, registry)
    if path is None:
        return f"错误：{why}。\n" + _available_refs(roots, registry)
    _kind, reason = image_io.validate_reference(path)
    if reason:
        return f"错误：{reason}（{reference}）"
    try:
        blob = path.read_bytes()
    except OSError as e:
        return f"错误：读取图片失败（{e}）。"
    try:
        from sources.docproc.image_describer import get_image_describer
        text = get_image_describer().describe(path, blob, prompt=q or None)
    except Exception as e:
        return f"错误：图片识别失败（{type(e).__name__}: {e}）"
    text = (text or "").strip()
    if not text:
        return "错误：图片识别失败（视觉模型未返回内容）。"
    if text.startswith("*（"):
        # 视觉模型失败说明形如「*（原因）*」，统一转成工具错误前缀
        return "错误：" + text.strip("*").strip("（）")
    return text


@tool
def get_image_info(reference: str) -> str:
    """查询图片规格信息：格式、像素尺寸、位深、色彩模式、文件大小。

    当用户询问「这张图多大 / 分辨率是多少 / 什么格式 / 多大体积」等规格问题时调用；
    只解析图片头，不调用视觉模型，也不修改图片。要了解画面内容请用 describe_image。

    参数：
      reference  图片引用，取值与 describe_image 一致：
                    - 资产目录中的图片相对路径（如 "images/cat.png"）
                    - 生成图片的临时路径（如 "images/一只猫-….png"）
                    - 用户拖入的外部图片原名或落盘 key（如 "cat.png" / "cat.1a2b3c4d.png"）

    支持 PNG / JPEG / WebP / GIF / BMP；内容不是有效图片时返回「错误：」开头说明。"""
    ref = (reference or "").strip()
    if not ref:
        return "错误：请提供要查询的图片引用（如 images/cat.png）。"
    roots = _ref_roots()
    registry = _get_reference_images() or {}
    path, why = _resolve_reference(ref, roots, registry)
    if path is None:
        return f"错误：{why}。\n" + _available_refs(roots, registry)
    _kind, reason = image_io.validate_reference(path, max_bytes=image_io.MAX_IMAGE_BYTES)
    if reason:
        return f"错误：{reason}（{reference}）"
    info, err = image_io.probe_image_info(path)
    if err:
        return f"错误：{err}（{reference}）"

    size = info["size_bytes"]
    size_text = (f"{size / 1048576:.2f} MB" if size >= 1048576
                 else f"{max(1, size // 1024)} KB")
    pixels = info["width"] * info["height"] / 10000
    lines = [f"图片信息：{reference}",
             f"  格式：{info['format']}",
             f"  尺寸：{info['width']} x {info['height']}（约 {pixels:.0f} 万像素）"]
    if info["bit_depth"]:
        lines.append(f"  位深：{info['bit_depth']} 位")
    if info["color"]:
        lines.append(f"  色彩：{info['color']}")
    lines.append(f"  文件大小：{size_text}")
    return "\n".join(lines)


@tool
def image_gen_guide() -> str:
    """查询图像生成与识图工具的完整使用指南。**在首次生成或编辑图片前应先调用本工具**，
    返回：各工具的适用场景与参数格式、参考图来源与引用方式、临时/资产存储规则、
    事后落盘方式、失败语义与禁止事项。务必严格按其指引调用，
    不要仅凭记忆直接描述生成结果。"""
    return prompt_enhancers.get_image_ops_guide()


IMAGE_TOOLS = [image_gen_guide, describe_image, get_image_info, generate_image,
               edit_image, save_image_to_assets]

# 兼容导出：供外部按模块调用（与 client.generate_images 同一实现）
generate_images = client.generate_images
