#!/usr/bin/env python
"""tools.py — 图像生成 @tool 定义

职责单一：向 ReAct 智能体暴露文生图 / 图生图工具，并负责：
  - 参数校验与中文错误返回（失败绝不落盘、不记录 metadata）；
  - 生成结果独占创建落盘到当前会话资产目录（防同名覆盖、防并发撞名）；
  - 通过 agent_context 的 file_ops / metadata 把图片路径回流给前端与固定上下文。

所有会话相关路径实时取自 contextvars（assets_root / reference_images），
不保存任何模块级「当前会话」状态，保证 A/B 会话并发互不影响。
"""

from datetime import datetime
from pathlib import Path

from langchain_core.tools import tool

from sources.agents.agent_context import (
    _append_metadata,
    _flag_file_ops,
    _get_assets_root,
    _get_reference_images,
)
from sources.core import app_core
from sources.core import prompt_enhancers
from sources.imggen import client, image_io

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

    need_edit_model=True 时只要求「图生图模型」，用于 edit_image；
    否则要求「文生图模型」。两类模型与 Key 均不回退到其他分组。
    """
    cfg = app_core.get_image_config()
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


def _resolve_output_target(root, path, kind):
    """解析目标落盘路径（允许不存在），返回 (目标 Path, 错误文案)。

    - path 为空 → images/图片-<时间戳>.<实际后缀>
    - path 以 / 结尾或已是目录 → 目录内生成默认文件名
    - 后缀与内容家族不符 / 无后缀 → 按实际后缀补齐
    - 越界（..、绝对路径）→ 错误
    """
    suffix = image_io.kind_suffix(kind) or ".png"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    default_name = f"图片-{stamp}{suffix}"
    rel = (path or "").strip()
    if not rel:
        rel = f"images/{default_name}"
    # 绝对路径 / 带 .. 的路径一律拒绝
    if rel.startswith("/") or "\\" in rel:
        return None, "错误：路径不合法或越界。"
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None, "错误：路径不合法或越界。"
    target = root
    for p in parts:
        target = target / p
    try:
        target.relative_to(root)
    except ValueError:
        return None, "错误：路径不合法或越界。"
    if (path or "").strip().endswith("/") or target.is_dir():
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        return target / default_name, None
    ext = target.suffix.lower()
    if ext not in image_io.IMAGE_OUTPUT_SUFFIXES or \
            image_io.kind_suffix(kind) != _same_family_suffix(ext):
        target = target.with_suffix(suffix)
    return target, None


def _same_family_suffix(ext):
    """把 .jpeg 视作与 .jpg 同族，返回该扩展名对应的内容家族后缀。"""
    return {".jpeg": ".jpg"}.get(ext, ext)


def _write_exclusive(root, target, data):
    """独占创建写入图片字节，返回 (最终 Path, 错误文案)。

    文件已存在则追加 (1)(2) 重试，最多 50 次；绝不覆盖已有文件。
    写入异常时删除半成品，不留残缺图片。
    """
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return None, f"错误：创建目录失败：{type(e).__name__}: {e}"
    stem, suffix = target.stem, target.suffix
    candidate = target
    for i in range(50):
        if i:
            candidate = parent / f"{stem} ({i}){suffix}"
        try:
            with open(candidate, "xb") as f:
                f.write(data)
            return candidate, None
        except FileExistsError:
            continue
        except Exception as e:
            return None, f"错误：写入图片失败：{type(e).__name__}: {e}"
    return None, "错误：同名文件过多，无法写入图片。"


def _rel_posix(root, path):
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except Exception:
        return str(path)


def _finish(root, target, tool_name, prompt, result, prefix):
    """落盘 + 记录 file_ops/metadata + 返回工具正文。"""
    data = result["bytes"]
    final, err = _write_exclusive(root, target, data)
    if err:
        return err
    rel = _rel_posix(root, final)
    w, h = result.get("width") or 0, result.get("height") or 0
    size_text = f"{w}*{h}" if w and h else "未知"
    _flag_file_ops({"tool": tool_name, "path": rel})
    _append_metadata({
        "tool": tool_name,
        "images": [{"path": rel, "prompt": prompt, "size": size_text}],
    })
    return (f"{prefix}：{rel}（尺寸 {w}x{h}，模型 {result.get('model', '')}）\n"
            f"在回答中引用：![生成图片]({rel})")


def _available_refs(root, registry):
    """错误提示用：当前可用参考图清单（资产图片最多 20 条 + 外部图片名称）。"""
    lines = []
    try:
        n = 0
        for p in sorted(root.rglob("*")):
            if n >= 20:
                break
            if p.is_file() and p.suffix.lower() in image_io.IMAGE_INPUT_SUFFIXES:
                try:
                    rel = p.resolve().relative_to(root).as_posix()
                except ValueError:
                    continue
                lines.append(f"  - {rel}")
                n += 1
    except Exception:
        pass
    names = sorted((registry or {}).get("names") or {})
    for name in names[:20]:
        lines.append(f"  - {name}（外部拖入）")
    if not lines:
        return "当前没有可用参考图。"
    return "当前可用参考图：\n" + "\n".join(lines)


def _resolve_reference(ref, root, registry):
    """按顺序解析参考图：资产相对路径 → 外部图片 key → 外部图片原名。"""
    token = (ref or "").strip().strip("/")
    if not token:
        return None, "参考图路径为空"
    # 1) 资产相对路径
    try:
        target = (root / token).resolve()
        target.relative_to(root)
        if target.is_file():
            return target, None
    except (ValueError, OSError):
        pass
    reg = registry or {}
    for bucket in ("assets", "keys", "names"):
        p = (reg.get(bucket) or {}).get(token)
        if p:
            return Path(p), None
    return None, f"找不到参考图「{ref}」"


@tool
def generate_image(prompt: str, path: str = "", size: str = "") -> str:
    """文生图：根据文字提示生成一张图片并保存到当前会话资产目录。

    参数：
      prompt  图片描述（中文或英文均可，越具体越好）；不要超过 5000 字符
      path    可选的资产目录相对路径（如 "images/cat.png"）；留空自动命名；
              传目录（如 "images/"）时在该目录内自动命名
      size    可选尺寸，形如 "1024x1024"；留空由模型按提示词自动推荐

    成功后返回保存路径与尺寸；失败返回以「错误：」开头的中文说明。
    生成结果会自动出现在聊天窗口与资产面板，无需再用写文件工具搬运。"""
    cfg, err = _config_or_error()
    if err:
        return err
    root, err = _root_or_error()
    if err:
        return err
    text, err = _check_prompt(prompt)
    if err:
        return err
    try:
        image_io.normalize_size(size)
    except ValueError as e:
        return f"错误：{e}"
    try:
        results = client.generate_images(
            text, model=cfg["model"], api_key=cfg["api_key"], size=size,
            timeout=cfg.get("gen_timeout") or client.IMAGE_JOB_TIMEOUT)
    except client.ImageGenError as e:
        return f"错误：{e}"
    if not results:
        return "错误：图像生成失败（服务端未返回图片）"
    result = results[0]
    result["model"] = cfg["model"]
    target, err = _resolve_output_target(root, path, result.get("kind") or "png")
    if err:
        return err
    return _finish(root, target, "generate_image", text, result, "已生成图片")


@tool
def edit_image(prompt: str, references: list[str], path: str = "", size: str = "") -> str:
    """图生图：以 1~9 张已有图片为参考（上限随模型：qwen-image 系列 3 张，
    wan2.7-image-pro 9 张），按提示生成一张新图片并保存。

    参数：
      prompt      希望如何修改/生成图片的描述
      references  参考图列表（至少 1 项，上限见上）。每项可以是：
                    - 资产目录中的图片相对路径（如 "images/cat.png"）
                    - 用户本条消息拖入的外部图片原名（如 "cat.png"）
                    - 外部图片的落盘 key（如 "cat.1a2b3c4d.png"）
      path        可选的资产目录相对路径；留空自动命名
      size        可选尺寸，形如 "1024x1024"；留空由模型自动推荐

    成功后返回保存路径与参考图信息；失败返回以「错误：」开头的中文说明。"""
    cfg, err = _config_or_error(need_edit_model=True)
    if err:
        return err
    edit_model = cfg.get("edit_model") or ""
    if edit_model.lower() in _EDIT_UNSUPPORTED_MODELS:
        return (f"错误：模型 {edit_model} 不支持图生图，"
                "请在「设置 → 图像生成模型」中更换编辑模型。")
    root, err = _root_or_error()
    if err:
        return err
    text, err = _check_prompt(prompt)
    if err:
        return err
    refs = [str(r).strip() for r in (references or []) if str(r).strip()]
    if not refs:
        return "错误：图生图至少需要 1 张参考图。"
    limit = _max_edit_refs(edit_model)
    if len(refs) > limit:
        return f"错误：模型 {edit_model} 最多支持 {limit} 张参考图（当前 {len(refs)} 张）。"
    try:
        image_io.normalize_size(size)
    except ValueError as e:
        return f"错误：{e}"
    registry = _get_reference_images() or {}
    resolved, names = [], []
    for ref in refs:
        p, why = _resolve_reference(ref, root, registry)
        if p is None:
            return (f"错误：{why}。\n" + _available_refs(root, registry))
        kind, reason = image_io.validate_reference(p)
        if reason:
            return f"错误：{reason}（{ref}）"
        try:
            resolved.append(image_io.to_data_uri(p))
        except ValueError as e:
            return f"错误：{e}"
        names.append(p.name)
    try:
        results = client.generate_images(
            text, model=edit_model, api_key=cfg["api_key"],
            references=resolved, size=size,
            timeout=cfg.get("edit_timeout") or client.IMAGE_JOB_TIMEOUT)
    except client.ImageGenError as e:
        return f"错误：{e}"
    if not results:
        return "错误：图像生成失败（服务端未返回图片）"
    result = results[0]
    result["model"] = edit_model
    target, err = _resolve_output_target(root, path, result.get("kind") or "png")
    if err:
        return err
    prefix = f"已生成编辑后的图片（参考 {len(names)} 张：{'、'.join(names)}）"
    return _finish(root, target, "edit_image", text, result, prefix)


@tool
def image_gen_guide() -> str:
    """查询图像生成工具的完整使用指南。**在首次生成或编辑图片前应先调用本工具**，
    返回：两个工具的适用场景与参数格式、参考图来源与引用方式、保存路径规则、
    失败语义与禁止事项。务必严格按其指引调用，不要仅凭记忆直接描述生成结果。"""
    return prompt_enhancers.get_image_ops_guide()


IMAGE_TOOLS = [image_gen_guide, generate_image, edit_image]

# 兼容导出：供外部按模块调用（与 client.generate_images 同一实现）
generate_images = client.generate_images
