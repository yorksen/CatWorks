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
"""pytest 公共配置。

把项目根目录加入 ``sys.path``，使 ``test_cases/`` 下的用例可直接
import 顶层模块（``editor_state`` / ``react_agent`` / ``webui.*``）。

同时提供 ``editor_state_module`` fixture：用例前后重置 editor_state 的
全局共享状态（单例），保证用例之间完全隔离。

另外提供 ``make_pdf`` fixture 与 ``build_pdf_bytes`` 工具：程序化构造最小但
结构完整的 PDF（含 xref），供 docproc / kb / webui / e2e 各目录的 PDF 用例共用，
避免在每个用例里重复造 PDF。
"""

import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def editor_state_module():
    """重置并返回 editor_state 模块（用例间状态隔离）。"""
    from sources.core import editor_state

    editor_state.EditorState.reset()
    yield editor_state
    editor_state.EditorState.reset()


@pytest.fixture(autouse=True)
def _isolate_session_storage(tmp_path, monkeypatch):
    """全局隔离会话存储，杜绝用例误写真实 ``Workspace``。

    会话库路径由 ``sessions._SESSIONS_FILE`` 推导，资产与日志目录是各自独立的
    模块级常量；``assets`` / ``uploads`` 还用 ``from .sessions import ASSETS_DIR``
    绑定了独立引用，因此必须逐个改到临时目录。缺少这层兜底时，任何漏写隔离的
    用例都可能删改用户的真实会话库与资产目录。
    """
    try:
        from sources.webui import sessions as webui_sessions
        from sources.webui import assets as webui_assets
        from sources.webui import uploads as webui_uploads
    except Exception:  # 依赖缺失时不影响用例本身的收集
        return
    root = tmp_path / "_isolated_workspace"
    assets = root / "Wiki" / "assets"
    monkeypatch.setattr(webui_sessions, "_SESSIONS_FILE", root / "sessions.json")
    monkeypatch.setattr(webui_sessions, "ASSETS_DIR", assets)
    monkeypatch.setattr(webui_sessions, "SESSION_LOGS_DIR", root / "session_logs")
    monkeypatch.setattr(webui_assets, "ASSETS_DIR", assets)
    monkeypatch.setattr(webui_uploads, "ASSETS_DIR", assets)



# ============================== PDF 构造工具 ==============================

PAGE_WIDTH, PAGE_HEIGHT = 612, 792


def _pdf_escape(text):
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def build_pdf_bytes(pages, images=None):
    """构造最小但结构完整的 PDF 字节流（含 xref 表）。

    参数：
      pages  每页一个 dict，键均可省略：
               "texts"  文本：[(x, y, size, text)] 或
                        [{"x","y","size","text","bold"}]
               "lines"  直线：[(x0, y0, x1, y1)]，用于表格网格识别
               "images" 图片：引用 images 中的 XObject，
                        [{"name","x","y","w","h"}]
      images {name: (width, height, rgb_bytes)}，按 FlateDecode / DeviceRGB
             8 位位图嵌入（pdfminer 可无外部依赖解码，解析侧会重编码为 PNG）；
             或 {name: {"width","height","data","filter", 可选 "color","bits"}}，
             按给定过滤器原样嵌入，用于模拟 DCTDecode（JPEG 原样返回）、
             JBIG2Decode（pdfminer 不解码，需渲染兜底）等形态。

    文本仅支持 ASCII（用例文案用英文）；中文需 CID 字体，本工具不构造。
    返回 bytes。
    """
    images = images or {}
    page_count = len(pages)
    font_regular = 3 + page_count            # 1 目录、2 页面树、3..2+P 页面
    font_bold = font_regular + 1
    first_content = font_bold + 1
    first_image = first_content + page_count
    img_no = {name: first_image + i for i, name in enumerate(sorted(images))}
    xobject_res = " ".join(f"/{n} {img_no[n]} 0 R" for n in sorted(images))

    objs = [
        ("<< /Type /Catalog /Pages 2 0 R >>", None),
        (f"<< /Type /Pages /Kids "
         f"[{' '.join(f'{3 + i} 0 R' for i in range(page_count))}] "
         f"/Count {page_count} >>", None),
    ]
    for i in range(page_count):
        res = (f"/Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >>")
        if xobject_res:
            res += f" /XObject << {xobject_res} >>"
        objs.append((f"<< /Type /Page /Parent 2 0 R "
                     f"/MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                     f"/Resources << {res} >> "
                     f"/Contents {first_content + i} 0 R >>", None))
    objs.append(("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", None))
    objs.append(("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
                 None))

    for page in pages:
        parts = []
        for spec in page.get("texts", []):
            if isinstance(spec, (list, tuple)):
                x, y, size, text = spec
                bold = False
            else:
                x, y, size, text = (spec["x"], spec["y"], spec["size"],
                                    spec["text"])
                bold = spec.get("bold", False)
            font = "F2" if bold else "F1"
            parts.append(f"BT /{font} {size} Tf {x} {y} Td "
                         f"({_pdf_escape(text)}) Tj ET")
        for (x0, y0, x1, y1) in page.get("lines", []):
            parts.append(f"0.5 w {x0} {y0} m {x1} {y1} l S")
        for img in page.get("images", []):
            parts.append(f"q {img['w']} 0 0 {img['h']} {img['x']} {img['y']} cm "
                         f"/{img['name']} Do Q")
        body = "\n".join(parts) + "\n"
        objs.append((f"<< /Length {len(body)} >>", body.encode("ascii")))

    for name in sorted(images):
        spec = images[name]
        if isinstance(spec, dict):
            width, height = spec["width"], spec["height"]
            blob = spec["data"]
            color = spec.get("color", "/DeviceRGB")
            bits = spec.get("bits", 8)
            flt = spec["filter"]
        else:
            width, height, rgb = spec
            rows = b"".join(b"\x00" + rgb[y * width * 3:(y + 1) * width * 3]
                            for y in range(height))
            blob = zlib.compress(rows)
            color, bits, flt = "/DeviceRGB", 8, "/FlateDecode"
        objs.append((f"<< /Type /XObject /Subtype /Image /Width {width} "
                     f"/Height {height} /ColorSpace {color} "
                     f"/BitsPerComponent {bits} /Filter {flt} "
                     f"/Length {len(blob)} >>", blob))

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, (dict_str, stream) in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{dict_str}\n".encode("ascii")
        if stream is not None:
            out += b"stream\n" + stream + b"\nendstream\n"
        out += b"endobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode("ascii")
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n").encode("ascii")
    return bytes(out)


@pytest.fixture()
def make_pdf(tmp_path):
    """返回构造函数 ``make_pdf(pages, images=None, path=None) -> Path``。"""
    counter = {"n": 0}

    def _make(pages, images=None, path=None):
        counter["n"] += 1
        target = (Path(path) if path
                  else tmp_path / f"doc{counter['n']}.pdf")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(build_pdf_bytes(pages, images))
        return target

    return _make


# ============================== 图片字节构造工具 ==============================

def build_png_bytes(width=64, height=64):
    """构造最小 PNG 字节（签名 + IHDR + IEND），仅供魔数校验与宽高读取。"""
    import struct

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + ihdr
            + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def build_jpeg_bytes(width=64, height=64):
    """构造最小 JPEG 字节（SOI + SOF0 + EOI），仅供魔数校验与宽高读取。"""
    import struct

    sof = (b"\xff\xc0" + struct.pack(">H", 17) + b"\x08"
           + struct.pack(">HH", height, width))
    return b"\xff\xd8" + sof + b"\xff\xd9"


@pytest.fixture()
def png_bytes():
    """默认 64x64 的 PNG 字节。"""
    return build_png_bytes()


@pytest.fixture()
def jpeg_bytes():
    """默认 64x64 的 JPEG 字节。"""
    return build_jpeg_bytes()
