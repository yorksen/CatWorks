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
"""图像生成 / 编辑 @tool 测试（tools.py）。

覆盖《图像生成与编辑工具》AC-1~AC-6、AC-11、AC-12、AC-16~AC-22、AC-24、
AC-27~AC-29、AC-41、AC-44、AC-45：
- 配置 / 会话 / 提示词的前置校验，失败不落盘、不产生 metadata；
- 默认写会话临时目录、path 才落资产；默认命名、目录参数、无后缀补全、越界拒绝、
  同名不覆盖（独占创建）；落盘后缀与实际图片内容一致；
- 图生图参考图解析（资产路径 / 临时路径与完整 URL / 外部落盘 key / 原名）、
  数量与大小限制、不支持图生图的模型守卫、可用参考图清单；
- `save_image_to_assets` 事后复制临时图片到资产；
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
    """注入资产根、会话临时根与图像配置，复位请求级上下文。"""
    from sources.agents import agent_context as ctx
    from sources.core import app_core, asset_paths
    from sources.imggen import tools

    monkeypatch.setattr(asset_paths, "SESSION_FILES_DIR", tmp_path / "SessionFiles")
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


def _temp_files(tmp_path):
    """当前用例会话临时根下（sid=s1）的全部文件。"""
    return _files(tmp_path / "SessionFiles" / "s1")


def _install_client(monkeypatch, tools, *, kind="png", exc=None):
    """替身 generate_images，记录调用参数并按需返回一/jpg 结果。"""
    data = build_jpeg_bytes(64, 64) if kind == "jpeg" else build_png_bytes(64, 64)
    calls = []

    def fake(prompt, *, model, api_key, references=None, size="", timeout=300,
             sid=None):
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
    """资产根下的文件清单（排除放在同级 SessionFiles 的临时产物）。"""
    out = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if rel.parts and rel.parts[0] == "SessionFiles":
            continue
        out.append(rel.as_posix())
    return sorted(out)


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
    """AC-2：落盘模式无资产根 → 错误；默认临时模式不受影响。"""
    tools, ctx, root = tool_env
    calls = _install_client(monkeypatch, tools)
    ctx._set_assets_root(None)
    out = tools.generate_image.func("一只猫", path="images/a.png")
    assert out.startswith("错误：") and "资产目录" in out
    assert calls == []
    assert tools.generate_image.func("一只猫").startswith("已生成图片：images/")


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
    """AC-3 / AC-11 / AC-12：默认写会话临时目录，临时引用用完整 URL。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫")
    assert out.startswith("已生成图片：images/一只猫-")
    assert "临时结果" in out and "尺寸 64x64" in out
    assert "/api/session_ext_image?sid=s1&key=images/" in out
    created = _temp_files(root)
    assert len(created) == 1 and created[0].startswith("images/一只猫-")
    assert created[0].endswith(".png")
    assert (root / "SessionFiles" / "s1" / created[0]).read_bytes() == build_png_bytes(64, 64)
    assert _files(root) == []
    metas = ctx._metadata_list()
    assert metas[-1]["tool"] == "generate_image"
    assert metas[-1]["images"][0]["path"] == created[0]
    assert metas[-1]["images"][0]["storage"] == "temp"
    assert ctx._file_ops_list() == []


def test_path_mode_writes_asset_and_flags_file_ops(tool_env, monkeypatch):
    """AC-11 / AC-12：path 非空时写资产目录、标记 storage=asset 并刷新资产树。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    out = tools.generate_image.func("一只猫", path="images/a.png")
    assert out.startswith("已生成图片：images/a.png")
    assert _files(root) == ["images/a.png"]
    assert _temp_files(root) == []
    assert ctx._metadata_list()[-1]["images"][0]["storage"] == "asset"
    assert ctx._file_ops_list()[-1] == {"tool": "generate_image", "path": "images/a.png"}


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
    assert rel.startswith("images/一只猫-") and rel.endswith(".png")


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


def test_edit_image_resolves_temp_path_and_full_url(tool_env, monkeypatch):
    """AC-16 / AC-18：上一轮临时图片的相对路径与完整 URL 均可作参考图。"""
    tools, ctx, root = tool_env
    temp_img = root / "SessionFiles" / "s1" / "images" / "gen.png"
    temp_img.parent.mkdir(parents=True, exist_ok=True)
    temp_img.write_bytes(build_png_bytes(64, 64))
    calls = _install_client(monkeypatch, tools)
    for ref in ("images/gen.png",
                "/api/session_ext_image?sid=s1&key=images/gen.png"):
        out = tools.edit_image.func("改成蓝色", [ref])
        assert out.startswith("已生成编辑后的图片")
    assert len(calls) == 2
    # 其它会话的临时 URL 不可用
    out = tools.edit_image.func(
        "改一下", ["/api/session_ext_image?sid=s2&key=images/gen.png"])
    assert out.startswith("错误：") and "当前可用参考图" in out
    assert len(calls) == 2


def test_edit_image_lists_available_references(tool_env, monkeypatch):
    """AC-19：参考图不存在时错误信息列出资产图片、临时图片与外部图片名称。"""
    tools, ctx, root = tool_env
    _asset_image(root, "images/cat.png")
    temp_img = root / "SessionFiles" / "s1" / "images" / "gen.png"
    temp_img.parent.mkdir(parents=True, exist_ok=True)
    temp_img.write_bytes(build_png_bytes(64, 64))
    calls = _install_client(monkeypatch, tools)
    out = tools.edit_image.func("改一下", ["images/missing.png"])
    assert out.startswith("错误：") and "当前可用参考图" in out
    assert "images/cat.png" in out
    assert "images/gen.png" in out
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


# ---- 事后落盘 ----

def test_save_image_to_assets_copies_temp(tool_env, monkeypatch):
    """AC-44：把默认生成的临时图片复制到资产同名路径，临时文件保留。"""
    tools, ctx, root = tool_env
    _install_client(monkeypatch, tools)
    tools.generate_image.func("一只猫")
    rel = ctx._metadata_list()[-1]["images"][0]["path"]
    assert rel.startswith("images/")
    out = tools.save_image_to_assets.func(rel)
    assert out.startswith(f"已保存到资产：{rel}")
    assert "来源临时图片" in out and "字节" in out
    assert _files(root) == [rel]
    assert (root / rel).read_bytes() == build_png_bytes(64, 64)
    assert _temp_files(root) == [rel]
    assert ctx._file_ops_list()[-1] == {"tool": "save_image_to_assets", "path": rel}
    # 再次保存同名不覆盖，追加 (1)
    again = tools.save_image_to_assets.func(rel)
    assert " (1).png" in again
    assert len(_files(root)) == 2


def test_save_image_to_assets_target_and_errors(tool_env, monkeypatch):
    """AC-44 / AC-45：目标目录参数与各类错误语义。"""
    tools, ctx, root = tool_env
    temp_img = root / "SessionFiles" / "s1" / "images" / "gen.png"
    temp_img.parent.mkdir(parents=True, exist_ok=True)
    temp_img.write_bytes(build_png_bytes(64, 64))
    out = tools.save_image_to_assets.func("images/gen.png", "saved/")
    assert out.startswith("已保存到资产：saved/")
    rel = out.split("（")[0].replace("已保存到资产：", "").strip()
    # 传目录时沿用临时文件主名，不再叠加新时间戳
    assert rel == "saved/gen.png" and (root / rel).is_file()
    # 临时 .jpg 保存时沿用 .jpg，不会被改写为 .png
    jpg = root / "SessionFiles" / "s1" / "images" / "gen.jpg"
    jpg.parent.mkdir(parents=True, exist_ok=True)
    jpg.write_bytes(build_jpeg_bytes(64, 64))
    jout = tools.save_image_to_assets.func("images/gen.jpg")
    assert jout.startswith("已保存到资产：images/gen.jpg")
    for path, expect in [
        ("", "请提供"),
        ("../escape.png", "错误："),
        ("images/gen.txt", "仅支持保存图片"),
        ("images/missing.png", "临时图片不存在"),
    ]:
        err = tools.save_image_to_assets.func(path)
        assert err.startswith("错误：") and expect in err


# ---- 指南 ----

# ---- 识图 ----

def _install_describer(monkeypatch, text="一只橘猫趴在窗台，窗外在下雨。"):
    """替身视觉模型：记录 describe 调用参数并按需返回文本。"""
    from sources.docproc import image_describer as idr

    calls = []

    class Fake:
        def describe(self, image_path, blob, prompt=None):
            calls.append({"path": image_path, "blob": blob, "prompt": prompt})
            return text

    monkeypatch.setattr(idr, "get_image_describer", lambda: Fake())
    return calls


def test_describe_image_resolves_external_name_and_key(tool_env, monkeypatch):
    """AC-48：外部拖入图片的原名与落盘 key 均可识图，描述原样返回、不落盘。"""
    tools, ctx, root = tool_env
    ext = _asset_image(root, "ext/cat.1a2b3c4d.png")
    ctx._set_reference_images({
        "keys": {"cat.1a2b3c4d.png": str(ext)},
        "names": {"猫.png": str(ext)},
        "assets": {},
    })
    calls = _install_describer(monkeypatch)
    for ref in ("猫.png", "cat.1a2b3c4d.png"):
        out = tools.describe_image.func(ref)
        assert out == "一只橘猫趴在窗台，窗外在下雨。"
    assert len(calls) == 2
    assert calls[0]["blob"] == ext.read_bytes()
    assert calls[0]["prompt"] is None
    assert _files(root) == ["ext/cat.1a2b3c4d.png"]
    assert ctx._file_ops_list() == [] and ctx._metadata_list() == []


def test_describe_image_resolves_bare_basename(tool_env, monkeypatch):
    """抽帧产物等临时图片只传文件名也能识图（同名唯一匹配兜底）。"""
    tools, ctx, root = tool_env
    frame = root / "SessionFiles" / "s1" / "images" / "frames" / "主题_first.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(build_png_bytes(64, 64))
    calls = _install_describer(monkeypatch)
    out = tools.describe_image.func("主题_first.png")
    assert out == "一只橘猫趴在窗台，窗外在下雨。"
    assert calls[0]["blob"] == frame.read_bytes()
    assert ctx._file_ops_list() == []


def test_describe_image_asset_path_and_question(tool_env, monkeypatch):
    """AC-48：资产图片相对路径可用；question 作为视觉模型提示词。"""
    tools, ctx, root = tool_env
    _asset_image(root, "images/cat.png")
    calls = _install_describer(monkeypatch, "第三行是 TOTAL 128")
    out = tools.describe_image.func("images/cat.png", "图里第三行文字是什么")
    assert out == "第三行是 TOTAL 128"
    assert calls[0]["prompt"] == "图里第三行文字是什么"


def test_describe_image_errors(tool_env, monkeypatch):
    """AC-49：空引用、不存在、非图片、超限、视觉失败均返回「错误：」，不产生文件。"""
    tools, ctx, root = tool_env
    from sources.imggen import image_io

    _install_describer(
        monkeypatch, "*（未设置 DASHSCOPE_API_KEY，无法生成图片描述）*")
    assert tools.describe_image.func("").startswith("错误：")
    missing = tools.describe_image.func("images/missing.png")
    assert missing.startswith("错误：") and "找不到参考图" in missing
    note = root / "images" / "note.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("文本", encoding="utf-8")
    assert tools.describe_image.func("images/note.md").startswith("错误：")
    _asset_image(root, "images/cat.png")
    fail = tools.describe_image.func("images/cat.png")
    assert fail.startswith("错误：") and "DASHSCOPE_API_KEY" in fail
    big = root / "images" / "big.png"
    big.write_bytes(build_png_bytes(64, 64)
                    + b"\x00" * (image_io.MAX_REFERENCE_IMAGE_BYTES + 1))
    assert "参考图片超过 10MB" in tools.describe_image.func("images/big.png")
    assert ctx._file_ops_list() == [] and ctx._metadata_list() == []


def test_get_image_info_reports_specs(tool_env):
    """AC-52：查询图片规格（格式/尺寸/色彩/大小），不调用视觉模型、不产生文件。"""
    tools, ctx, root = tool_env
    p = _asset_image(root, "images/cat.png")
    out = tools.get_image_info.func("images/cat.png")
    assert out.startswith("图片信息")
    assert "格式：PNG" in out
    assert "尺寸：64 x 64" in out
    assert "色彩：" in out
    assert f"文件大小：{max(1, p.stat().st_size // 1024)} KB" in out
    assert ctx._file_ops_list() == [] and ctx._metadata_list() == []


def test_get_image_info_errors(tool_env):
    """AC-52：空引用、找不到、非图片内容均返回「错误：」。"""
    tools, _, root = tool_env
    assert tools.get_image_info.func("").startswith("错误：")
    missing = tools.get_image_info.func("images/missing.png")
    assert missing.startswith("错误：") and "找不到参考图" in missing
    fake = root / "images" / "fake.png"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_bytes(b"not an image")
    out = tools.get_image_info.func("images/fake.png")
    assert out.startswith("错误：") and "不是有效图片" in out


def test_image_gen_guide_content():
    """AC-21：指南含各工具名、临时/资产规则与路径规则。"""
    from sources.imggen import tools

    guide = tools.image_gen_guide.func()
    assert "generate_image" in guide and "edit_image" in guide
    assert "save_image_to_assets" in guide
    assert "describe_image" in guide
    assert "images/" in guide and "10MB" in guide
    assert "临时" in guide and "session_ext_image" in guide


def test_image_gen_guide_requires_meaningful_names():
    """AC-53：指南要求落盘图片使用能体现内容的描述性文件名，禁止无意义名称。"""
    from sources.imggen import tools

    guide = tools.image_gen_guide.func()
    assert "图片命名规则" in guide
    assert "翘嘴鱼-侧视.png" in guide
    assert "img_1234" in guide and "纯时间戳" in guide
