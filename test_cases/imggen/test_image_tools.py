"""图像生成 / 编辑 @tool 测试（tools.py）。

覆盖《图像生成与编辑工具》AC-1~AC-6、AC-12、AC-16~AC-22、AC-24、AC-27~AC-29：
- 配置 / 会话资产根 / 提示词的前置校验，失败不落盘、不产生 metadata；
- 默认命名、目录参数、无后缀补全、越界拒绝、同名不覆盖（独占创建）；
- 落盘后缀与实际图片内容一致；
- 图生图参考图解析（资产路径 / 外部落盘 key / 原名）、数量与大小限制、
  不支持图生图的模型守卫、可用参考图清单；
- 限流错误透出、指南工具内容。

client.generate_images 一律用替身，不发生真实网络访问。
"""

import pytest

from test_cases.conftest import build_jpeg_bytes, build_png_bytes

CONFIG = {
    "provider": "dashscope",
    "model": "qwen-image-3.0-pro",
    "edit_model": "qwen-image-3.0-pro",
    "api_key": "sk-test",
}


@pytest.fixture()
def tool_env(tmp_path, monkeypatch):
    """注入资产根与图像配置，复位请求级上下文。"""
    from sources.agents import agent_context as ctx
    from sources.core import app_core
    from sources.imggen import tools

    ctx._set_assets_root(tmp_path)
    ctx._set_session_id("s1")
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)
    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(CONFIG))
    yield tools, ctx, tmp_path
    ctx._set_assets_root(None)
    ctx._set_session_id(None)
    ctx._reset_file_ops_ctx()
    ctx._reset_metadata_ctx()
    ctx._set_reference_images(None)


def _install_client(monkeypatch, tools, *, kind="png", exc=None):
    """替身 generate_images，记录调用参数并按需返回一/jpg 结果。"""
    data = build_jpeg_bytes(64, 64) if kind == "jpeg" else build_png_bytes(64, 64)
    calls = []

    def fake(prompt, *, model, api_key, references=None, size="", timeout=300):
        calls.append({"prompt": prompt, "model": model, "api_key": api_key,
                      "references": list(references or []), "size": size})
        if exc is not None:
            raise exc
        return [{"url": "https://example.com/a.png", "width": 64, "height": 64,
                 "bytes": data, "kind": kind}]

    monkeypatch.setattr(tools.client, "generate_images", fake)
    return calls


def _patch_config(monkeypatch, **overrides):
    from sources.core import app_core

    cfg = dict(CONFIG)
    cfg.update(overrides)
    monkeypatch.setattr(app_core, "get_image_config", lambda: dict(cfg))


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file())


# ---- 前置校验 ----

def test_unconfigured_model_returns_error(tool_env, monkeypatch):
    """AC-1：未配置图像模型 → 「错误：」开头，不落盘、无 metadata。"""
    tools, ctx, root = tool_env
    _patch_config(monkeypatch, model="", edit_model="")
    out = tools.generate_image.func("一只猫")
    assert out.startswith("错误：") and "图像生成模型" in out
    assert _files(root) == [] and ctx._metadata_list() == []


def test_unconfigured_api_key_returns_error(tool_env, monkeypatch):
    """AC-24：模型已配置但图像 key 与 LLM key 均为空 → 未配置错误，不发起请求。"""
    tools, ctx, root = tool_env
    _patch_config(monkeypatch, api_key="")
    calls = _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫")
    assert out.startswith("错误：") and "API Key" in out
    assert calls == [] and _files(root) == []


def test_no_assets_root_returns_error(tool_env, monkeypatch):
    """AC-2：无当前会话资产根 → 错误，不落盘。"""
    tools, ctx, root = tool_env
    calls = _install_client(monkeypatch, tools)
    ctx._set_assets_root(None)
    out = tools.generate_image.func("一只猫")
    assert out.startswith("错误：") and "资产目录" in out
    assert calls == []


@pytest.mark.parametrize("prompt,expect", [
    ("   ", "prompt 不能为空"),
    ("x" * 5001, "prompt 过长"),
])
def test_prompt_validation(tool_env, monkeypatch, prompt, expect):
    """空 / 超长提示词直接拒绝，不发起请求。"""
    tools, ctx, root = tool_env
    calls = _install_client(monkeypatch, tools)
    out = tools.generate_image.func(prompt)
    assert out.startswith("错误：") and expect in out
    assert calls == []


def test_invalid_size_returns_error(tool_env, monkeypatch):
    """尺寸格式非法直接返回错误，不发起请求。"""
    tools, ctx, root = tool_env
    calls = _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫", size="10000x10000")
    assert out.startswith("错误：") and "尺寸" in out
    assert calls == []


# ---- 落盘规则 ----

def test_default_path_and_metadata(tool_env, monkeypatch):
    """AC-3 / AC-12：默认写入 images/图片-<时间戳>.png，正文与 metadata 路径一致。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫")
    assert out.startswith("已生成图片：images/图片-")
    assert "尺寸 64x64" in out and "qwen-image-3.0-pro" in out
    created = _files(root)
    assert len(created) == 1 and created[0].startswith("images/图片-")
    assert created[0].endswith(".png")
    assert (root / created[0]).read_bytes() == build_png_bytes(64, 64)
    metas = ctx._metadata_list()
    assert metas[-1]["tool"] == "generate_image"
    assert metas[-1]["images"][0]["path"] == created[0]
    assert ctx._file_ops_list()[-1] == {"tool": "generate_image", "path": created[0]}


def test_same_target_not_overwritten(tool_env, monkeypatch):
    """AC-4：同名目标已存在时追加 (1)，绝不覆盖原文件。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    tools.generate_image.func("第一张", path="images/a.png")
    tools.generate_image.func("第二张", path="images/a.png")
    assert _files(root) == ["images/a (1).png", "images/a.png"]


def test_path_directory_generates_default_name(tool_env, monkeypatch):
    """AC-5：path 以 / 结尾时在该目录内自动命名。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫", path="images/")
    rel = out.split("：", 1)[1].split("（", 1)[0]
    assert rel.startswith("images/图片-") and rel.endswith(".png")


def test_path_without_suffix_appends_actual_suffix(tool_env, monkeypatch):
    """AC-5：path 无后缀 → 按实际类型补 .png 并自动建多级目录。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫", path="a/b/c")
    assert "a/b/c.png" in out
    assert (root / "a" / "b" / "c.png").is_file()


@pytest.mark.parametrize("path", ["../x.png", "/abs/x.png", "a/../../x.png",
                                  "a\\b.png"])
def test_path_traversal_rejected(tool_env, monkeypatch, path):
    """AC-6：绝对路径 / 含 .. / 反斜杠路径一律拒绝，不落盘。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫", path=path)
    assert out.startswith("错误：") and "路径不合法或越界" in out
    assert _files(root) == []


def test_suffix_matches_actual_content(tool_env, monkeypatch):
    """AC-22：落盘后缀以实际图片内容为准（JPEG 内容不用 .png 名）。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools, kind="jpeg")
    out = tools.generate_image.func("一只猫", path="images/a.png")
    assert "images/a.jpg" in out
    assert _files(root) == ["images/a.jpg"]


def test_suffix_png_content_with_jpeg_name(tool_env, monkeypatch):
    """AC-22：指定 a.jpg 但内容是 PNG → 改为 a.png。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools, kind="png")
    tools.generate_image.func("一只猫", path="a.jpg")
    assert _files(root) == ["a.png"]


def test_suffix_same_family_kept(tool_env, monkeypatch):
    """AC-22：JPEG 内容 + .jpeg 后缀属同族，保留用户命名。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools, kind="jpeg")
    tools.generate_image.func("一只猫", path="a.jpeg")
    assert _files(root) == ["a.jpeg"]


# ---- 图生图 ----

def _asset_image(root, rel="images/cat.png"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(build_png_bytes(64, 64))
    return p


def test_edit_image_with_asset_reference(tool_env, monkeypatch):
    """AC-16：接受资产目录图片路径，参考图转为 data URI 后发起编辑。"""
    tools, ctx, root = tool_env
    _asset_image(root)
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("把猫换成蓝色", ["images/cat.png"])
    assert out.startswith("已生成编辑后的图片") and "参考 1 张" in out
    assert calls[0]["model"] == "qwen-image-3.0-pro"
    assert calls[0]["references"][0].startswith("data:image/png;base64,")


@pytest.mark.parametrize("refs,expect", [
    ([], "至少需要 1 张"),
    (["a.png", "b.png", "c.png", "d.png"], "最多支持 3 张"),
])
def test_edit_image_reference_count(tool_env, monkeypatch, refs, expect):
    """AC-17：0 张或超过当前模型上限（默认 qwen-image 系列 3 张）直接拒绝，不发起请求。"""
    tools, ctx, root = tool_env
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", refs)
    assert out.startswith("错误：") and expect in out
    assert calls == []


def test_edit_image_reference_limit_follows_model(tool_env, monkeypatch):
    """AC-17：参考图上限随模型自适应——wan2.7-image-pro 允许 9 张，第 10 张拒绝。"""
    tools, ctx, root = tool_env
    _patch_config(monkeypatch, edit_model="wan2.7-image-pro")
    refs = [f"images/r{i}.png" for i in range(1, 10)]
    for rel in refs:
        _asset_image(root, rel)
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("合成一张", refs)
    assert out.startswith("已生成编辑后的图片") and "参考 9 张" in out
    assert len(calls[0]["references"]) == 9

    out = tools.edit_image.func("合成一张", refs + ["images/r10.png"])
    assert out.startswith("错误：") and "最多支持 9 张" in out
    assert len(calls) == 1


def test_edit_image_resolves_external_name_and_key(tool_env, monkeypatch):
    """AC-18：外部拖入图片的原始文件名与落盘 key 均可解析。"""
    tools, ctx, root = tool_env
    ext = _asset_image(root, "ext/cat.1a2b3c4d.png")
    ctx._set_reference_images({
        "keys": {"cat.1a2b3c4d.png": str(ext)},
        "names": {"猫.png": str(ext)},
        "assets": {},
    })
    calls = _install_client(monkeypatch, tools)
    for ref in ("猫.png", "cat.1a2b3c4d.png"):
        out = tools.edit_image.func("改成蓝色", [ref])
        assert out.startswith("已生成编辑后的图片")
    assert len(calls) == 2


def test_edit_image_lists_available_references(tool_env, monkeypatch):
    """AC-19：参考图不存在时错误信息列出可用资产图片与外部图片名称。"""
    tools, ctx, root = tool_env
    _asset_image(root, "images/cat.png")
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", ["images/missing.png"])
    assert out.startswith("错误：") and "当前可用参考图" in out
    assert "images/cat.png" in out
    assert calls == []


def test_edit_image_rejects_oversized_reference(tool_env, monkeypatch):
    """AC-28：参考图超过 10MB → 「参考图片超过 10MB」，不发起请求。"""
    tools, ctx, root = tool_env
    from sources.imggen import image_io

    big = root / "images" / "big.png"
    big.parent.mkdir(parents=True, exist_ok=True)
    big.write_bytes(build_png_bytes(64, 64)
                    + b"\x00" * (image_io.MAX_REFERENCE_IMAGE_BYTES + 1))
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", ["images/big.png"])
    assert out.startswith("错误：") and "参考图片超过 10MB" in out
    assert calls == []


def test_edit_image_unsupported_model_guard(tool_env, monkeypatch):
    """AC-27：编辑模型为 z-image-turbo 时不发起请求；文生图仍可用。"""
    tools, ctx, root = tool_env
    _patch_config(monkeypatch, edit_model="z-image-turbo")
    _asset_image(root)
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", ["images/cat.png"])
    assert out.startswith("错误：") and "不支持图生图" in out
    assert calls == []
    assert tools.generate_image.func("一只猫").startswith("已生成图片")


def test_edit_image_empty_edit_model_not_fallback(tool_env, monkeypatch):
    """图生图模型留空 = 未设置：不发起请求，也不回退文生图模型（AC-19）。"""
    tools, ctx, root = tool_env
    _patch_config(monkeypatch, edit_model="")
    _asset_image(root)
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", ["images/cat.png"])
    assert out.startswith("错误：") and "尚未设置图生图模型" in out
    assert calls == []
    assert tools.generate_image.func("一只猫").startswith("已生成图片")


# ---- 失败语义 ----

def test_throttle_error_no_file_no_metadata(tool_env, monkeypatch):
    """AC-29：限流错误原样返回中文提示，不落盘、不产生 metadata。"""
    tools, ctx, root = tool_env
    exc = tools.client.ImageGenError("请求过于频繁（RPM 5），请稍后重试")
    _install_client(monkeypatch, tools, exc=exc)
    out = tools.generate_image.func("一只猫")
    assert out.startswith("错误：") and "请求过于频繁（RPM 5）" in out
    assert _files(root) == [] and ctx._metadata_list() == []
    assert ctx._file_ops_list() == []


def test_empty_results_reports_error(tool_env, monkeypatch):
    """服务端未返回图片 → 错误，不落盘。"""
    tools, ctx, root = tool_env
    monkeypatch.setattr(tools.client, "generate_images",
                        lambda prompt, **kw: [])
    out = tools.generate_image.func("一只猫")
    assert out.startswith("错误：") and "未返回图片" in out
    assert _files(root) == []


# ---- 指南 ----

def test_image_gen_guide_content():
    """AC-21：指南含两类工具名与路径规则。"""
    from sources.imggen import tools

    guide = tools.image_gen_guide.func()
    assert "generate_image" in guide and "edit_image" in guide
    assert "images/" in guide and "10MB" in guide
