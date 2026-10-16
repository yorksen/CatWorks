#!/usr/bin/env python
"""word_to_md.py — Word 文档（.doc/.docx）解析为多个 Markdown 文件

pipeline 解析步骤的 Word 分支：由 ingest_raw.py 按扩展名调度，将
Workspace/Raw 下的 Word 文档解析后输出到 Workspace/Wiki/source，使后续的
实体提取、链接、索引、向量化步骤无需任何改动即可消费这些文档。

做法参考 word2md参考.py：
  - 章节标题  -> Markdown 标题
  - 正文/列表 -> Markdown 段落（保留 bold/italic）
  - 图片      -> 提取到 Wiki/images/<文档名>/，调用多模态模型生成文字描述（带缓存）
  - 表格      -> HTML 表格（支持合并单元格）
  - 非中文文字 -> 批量调用文本模型附中文翻译（带缓存）
  - 分页      -> 优先使用 Word 分页符；无标记时按字符数估算分页，
                 图片块与 HTML 表格作为原子块不拆分（宁超勿断）

  .doc（旧二进制格式）先用 LibreOffice（若安装）或 macOS 自带 textutil
  转为 .docx 后再解析；均不可用时（如未装 Office 的 Windows）用 olefile
  按 FIB/piece table 抽纯文本兜底；扩展名 .doc 但内容为 ZIP 的伪 .doc
  按真实格式直读（详见 doc_to_md 模块说明）。

用法:
  python word_to_md.py                 # 批量解析 Raw 下全部 doc/docx
  python word_to_md.py <文件.docx>     # 解析单个文件
  python word_to_md.py <目录>          # 批量解析某目录
"""

from paths import BASE

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import parallel_utils
import app_core
import dashscope
from dashscope import Generation, MultiModalConversation
from docx import Document
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

# 轻量转换模块：提供魔数嗅探 / soffice 定位 / 旧版 .doc 纯文本兜底
from doc_to_md import extract_ole_doc_text, find_soffice, sniff_word_format

# ===== 路径配置 =====

RAW_DIR = BASE / "Workspace" / "Raw"
WIKI_DIR = BASE / "Workspace" / "Wiki"
SOURCE_DIR = WIKI_DIR / "source"           # md 输出目录
IMAGES_ROOT = WIKI_DIR / "images"          # 提取图片的根目录（按文档分子目录）
DOC_CONVERT_DIR = WIKI_DIR / ".doc_converted"  # .doc -> .docx 临时目录

# 本解析器负责的扩展名（供 ingest_raw.py 调度注册）
SUPPORTED_EXTENSIONS = (".doc", ".docx")

# 图片描述所用多模态模型的兜底名（实际模型由设置页视觉模型配置决定）
IMAGE_MODEL = "qwen3-vl-plus"
# 文本翻译所用模型（依次回退）
TRANSLATE_MODELS = ["qwen-flash", "qwen-turbo"]
# 无分页符时估算的单页字符数
PAGE_CHAR_LIMIT = 1000

# 图片识别提示词：视觉模型先判断图片类型——结构图输出 Mermaid 源码块；
# 照片/截图/装饰图输出文字描述（两类规则与输出格式二选一）。
IMAGE_PROMPT = (
    "你是图片分析助手。请先判断这张图片属于下面哪一类，然后严格按对应规则输出：\n"
    "一、若图片是结构类图表（流程图、架构图、时序图、类图、状态图、ER 图等"
    "由节点和连线组成的示意图）：请将其转换为 Mermaid 图表代码，只输出一个"
    "以 ```mermaid 开头、``` 结尾的代码块，不要输出任何其他文字。"
    "节点与连线上的文字使用图中可见的原文；若原文含非中文文字"
    "（如英文、日文、韩文等），在该外文后面用中文括号附上对应的中文翻译，"
    "例如：Epcot（艾波卡特）。\n"
    "二、其余图片（照片、截图、装饰图等）：请详细描述图片的内容："
    "1.整体内容与主题；2.图片中全部可见的文字；3.主要元素与布局。"
    "若图片中的文字或你的描述中含有非中文文字，在该外文后面用中文括号附上"
    "对应的中文翻译，例如：Epcot（艾波卡特）。直接输出描述文字，"
    "不要使用代码块。"
)

TRANSLATE_PROMPT = (
    "你是翻译助手。给你一个 JSON 字符串数组，请对数组中每个元素做如下处理：\n"
    "1. 完整保留原文内容（包括 markdown 标记、标点、换行、引用编号如[1]）；\n"
    "2. 仅在其中出现的非中文外文（如英文、日文、韩文等）单词或短语后面，"
    "用中文括号附上对应的中文翻译，例如：Epcot（艾波卡特）；\n"
    "3. 若某外文紧邻的前面或后面已经有对应的中文名称/翻译，则该处无需再添加；\n"
    "4. 纯数字、标点、网址、[1]之类的引用编号无需翻译。\n"
    "直接输出 JSON 字符串数组，长度必须与输入完全一致，不要输出任何其他内容。\n"
    "输入：\n"
)

dashscope.api_key = os.getenv("DASHSCOPE_API_KEY", "")

# 检测非中文外文（拉丁字母词、日文假名、韩文音节）
FOREIGN_RE = re.compile(r"[A-Za-z]{2,}|[぀-ヿ]|[가-힯]")

# 视觉模型判定为结构图时，返回文本中的 ```mermaid 源码块
_MERMAID_FENCE_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)


def extract_mermaid_code(text):
    """若文本含 ```mermaid 源码块则返回其中的代码，否则返回 None。"""
    m = _MERMAID_FENCE_RE.search(text or "")
    return m.group(1).strip() if m else None


def call_with_retry(func, retries=3, base_delay=5):
    """LLM 调用重试封装：网络超时/异常时指数退避重试。"""
    last_err = None
    for attempt in range(retries):
        try:
            return func()
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                delay = base_delay * (2 ** attempt)
                print(f"  [重试] 调用失败（{type(e).__name__}），{delay}s 后重试 "
                      f"({attempt + 1}/{retries - 1})")
                time.sleep(delay)
    raise last_err


# ---------------------------------------------------------------- 基础解析

def iter_block_items(doc):
    """按文档顺序产出 Paragraph / Table 块。"""
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def heading_level(para):
    """返回标题级别(1-6)，非标题返回 None。"""
    name = para.style.name or ""
    m = re.match(r"(?:Heading|标题)\s*(\d+)", name, re.IGNORECASE)
    if m:
        return min(int(m.group(1)), 6)
    if name in ("Title", "标题"):
        return 1
    pPr = para._p.pPr
    if pPr is not None:
        ol = pPr.find(qn("w:outlineLvl"))
        if ol is not None:
            return min(int(ol.get(qn("w:val"))) + 1, 6)
    return None


def para_to_markdown(para):
    """段落内联格式 -> markdown 文本（bold/italic）。

    遍历所有后代 w:r（含超链接 w:hyperlink 内的 run），避免超链接文字丢失。
    """
    parts = []
    for r in para._p.iter(qn("w:r")):
        text = "".join(t.text or "" for t in r.iter(qn("w:t")))
        if not text:
            continue
        rpr = r.find(qn("w:rPr"))
        bold = italic = False
        if rpr is not None:
            b = rpr.find(qn("w:b"))
            i = rpr.find(qn("w:i"))
            bold = b is not None and b.get(qn("w:val")) not in ("0", "false")
            italic = i is not None and i.get(qn("w:val")) not in ("0", "false")
        if bold:
            text = f"**{text}**"
        if italic:
            text = f"*{text}*"
        parts.append(text)
    return "".join(parts).strip()


def list_prefix(para):
    name = (para.style.name or "").lower()
    if "list bullet" in name or "项目符号" in name:
        return "- "
    if "list number" in name or "编号" in name:
        return "1. "
    return ""


def detect_page_break(para):
    """检测段落内的分页标记，返回 (是否有分页, 分页是否在段首)。"""
    has_break = False
    break_before = False
    text_seen = False
    for el in para._p.iter():
        if el.tag == qn("w:t") and el.text and el.text.strip():
            text_seen = True
        elif el.tag == qn("w:lastRenderedPageBreak") or (
            el.tag == qn("w:br") and el.get(qn("w:type")) == "page"
        ):
            if not has_break:
                break_before = not text_seen
            has_break = True
    return has_break, break_before


def extract_images(para, doc):
    """提取段落中嵌入的图片，返回 [(image_bytes, ext), ...]。"""
    images = []
    for blip in para._p.findall(".//" + qn("a:blip")):
        rid = blip.get(qn("r:embed"))
        if not rid:
            continue
        part = doc.part.related_parts.get(rid)
        if part is None:
            continue
        ext = os.path.splitext(part.partname)[1] or ".png"
        images.append((part.blob, ext))
    return images


# INCLUDEPICTURE 域字段模式：匹配完整域字段 INCLUDEPICTURE "url" \* MERGEFORMATINET
# textutil 将 .doc 转为 .docx 时会把这些域字段扁平化为普通 w:t 文本
_INCLUDEPIC_RE = re.compile(
    r'INCLUDEPICTURE\s+"([^"]+)"\s*\\?\*?\s*MERGEFORMATINET?', re.IGNORECASE
)


def extract_include_picture_urls(text):
    """从段落文本中提取 INCLUDEPICTURE 域字段引用的远程图片 URL。

    返回 (urls, cleaned_text) 或 None（不含 INCLUDEPICTURE 时）。
    """
    if not text:
        return None
    matches = list(_INCLUDEPIC_RE.finditer(text))
    if not matches:
        return None
    urls = []
    for m in matches:
        url = m.group(1).strip()
        if url:
            urls.append(url)
    cleaned = _INCLUDEPIC_RE.sub("", text).strip()
    return urls, cleaned


def download_image_bytes(url, timeout=15):
    """下载远程图片，返回 (bytes, ext) 或 None。

    校验下载内容确实是图片（通过 magic number），避免把 HTML 错误页存为图片。
    """
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            blob = resp.read()
        # 校验 magic number：必须是已知图片格式
        _IMAGE_SIGS = (
            b"\xff\xd8\xff",  # JPEG
            b"\x89PNG\r\n\x1a\n",  # PNG
            b"GIF87a", b"GIF89a",  # GIF
            b"BM",  # BMP
            b"RIFF",  # WebP/AVI (进一步检查 WmEB/WE)
        )
        if not blob[:8].startswith(_IMAGE_SIGS):
            # 不是图片（可能是 HTML 错误页/跳转页）
            print(f"  [INCLUDEPICTURE 非图片内容] {url} (前40字节: {blob[:40]})")
            return None
        # 从 URL 路径推断扩展名，默认 .jpg
        from urllib.parse import urlparse
        path = urlparse(url).path
        ext = os.path.splitext(path)[1].lower() or ".jpg"
        if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            ext = ".jpg"
        return blob, ext
    except Exception as e:
        print(f"  [INCLUDEPICTURE 下载失败] {url}: {e}")
        return None


def parse_table(table):
    """Word 表格 -> 单元格网格（原文文本，渲染时才转 HTML），处理合并。"""
    grid_rows = []
    active = {}  # col -> 起始 td（用于累加 rowspan）
    for row in table.rows:
        tds = []
        col = 0
        for tc in row._tr.tc_lst:
            tcPr = tc.tcPr
            span, vm_val = 1, None
            if tcPr is not None:
                if tcPr.gridSpan is not None:
                    span = int(tcPr.gridSpan.val)
                vm = tcPr.find(qn("w:vMerge"))
                if vm is not None:
                    vm_val = vm.get(qn("w:val")) or "continue"
            if vm_val == "continue":
                origin = active.get(col)
                if origin is not None:
                    origin["rowspan"] += 1
                col += span
                continue
            cell = _Cell(tc, table)
            # 含超链接内文字：遍历段落所有后代 w:t
            text = "\n".join(
                t for t in (
                    "".join(n.text or "" for n in p._p.iter(qn("w:t"))).strip()
                    for p in cell.paragraphs
                ) if t
            )
            td = {"content": text, "rowspan": 1, "colspan": span}
            tds.append(td)
            for c in range(col, col + span):
                if vm_val == "restart":
                    active[c] = td
                else:
                    active.pop(c, None)
            col += span
        grid_rows.append(tds)
    return grid_rows


# ---------------------------------------------------------------- LLM：图片描述

class ImageDescriber:
    """调用多模态模型描述图片，按 md5 缓存避免重复调用。

    多线程共享单例：缓存字典与缓存文件的"读-改-写"用锁保护；
    LLM 调用在锁外执行（耗时操作不阻塞其他线程），写入前二次检查。
    """

    def __init__(self, cache_path):
        self.cache_path = Path(cache_path)
        self.cache = {}
        if self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}
        self._lock = threading.Lock()

    def describe(self, image_path, blob, prompt=None):
        """识别图片，返回文字描述或 Mermaid 源码块（结构图）。

        模型与提供方由设置页"视觉模型"配置决定（每次调用实时读取，
        修改配置后无需重启即生效）：
          - DashScope 云端：dashscope 原生 MultiModalConversation 协议；
          - 本地部署：OpenAI 兼容 vision 接口（image_url + base64 dataURL）。
        按 md5 缓存避免重复调用；失败返回带星号的说明文字，不写缓存。
        """
        key = hashlib.md5(blob).hexdigest()
        with self._lock:
            if key in self.cache:
                print(f"  [图片缓存命中] {image_path.name}")
                return self.cache[key]
        prompt = prompt or IMAGE_PROMPT
        vc = app_core.get_vision_config()
        model = vc.get("model") or IMAGE_MODEL
        print(f"  [调用 {model}（{vc['provider']}）] {image_path.name}")
        if vc["provider"] == "local":
            ok, text = self._call_local_vision(vc, image_path, blob, prompt)
        else:
            ok, text = self._call_dashscope_vision(vc, image_path, prompt)
        if not ok:
            return text  # 失败说明（带星号），不写缓存
        desc = text
        with self._lock:
            if key in self.cache:  # 其他线程可能已写入同一图片
                return self.cache[key]
            self.cache[key] = desc
            self._flush()
        return desc

    @staticmethod
    def _call_dashscope_vision(vc, image_path, prompt):
        """DashScope 云端视觉模型：返回 (是否成功, 文本)。"""
        if not (vc.get("api_key") or dashscope.api_key):
            return False, "*（未设置 DASHSCOPE_API_KEY，无法生成图片描述）*"
        dashscope.api_key = vc["api_key"] or dashscope.api_key

        def _call():
            return MultiModalConversation.call(
                model=vc["model"],
                messages=[{
                    "role": "user",
                    "content": [
                        {"image": Path(image_path).resolve().as_uri()},
                        {"text": prompt},
                    ],
                }],
            )

        try:
            resp = call_with_retry(_call)
        except Exception as e:
            return False, f"*（图片描述生成失败：{type(e).__name__}: {e}）*"
        if resp.status_code != 200:
            return False, f"*（图片描述生成失败：{resp.code} {resp.message}）*"
        return True, resp.output.choices[0].message.content[0]["text"].strip()

    # 本地视觉接口支持的图片 MIME 类型
    _MIME_TYPES = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".bmp": "image/bmp", ".webp": "image/webp",
        ".tif": "image/tiff", ".tiff": "image/tiff",
    }

    @classmethod
    def _call_local_vision(cls, vc, image_path, blob, prompt):
        """本地部署 OpenAI 兼容 vision 接口（base64 dataURL）。

        返回 (是否成功, 文本)。
        """
        if not vc.get("base_url"):
            return False, "*（未设置本地视觉模型接口地址，无法生成图片描述）*"
        mime = cls._MIME_TYPES.get(Path(image_path).suffix.lower(), "image/png")
        data_url = (
            f"data:{mime};base64,"
            f"{base64.b64encode(blob).decode('ascii')}"
        )
        messages = [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": prompt},
            ],
        }]

        def _call():
            from openai import OpenAI

            client = OpenAI(base_url=vc["base_url"], api_key=vc["api_key"],
                            timeout=180)
            return client.chat.completions.create(
                model=vc["model"], messages=messages, max_tokens=2048,
            )

        try:
            resp = call_with_retry(_call)
        except Exception as e:
            return False, f"*（图片描述生成失败：{type(e).__name__}: {e}）*"
        content = resp.choices[0].message.content
        return True, (content or "").strip()

    def _flush(self):
        """调用方须已持锁。"""
        self.cache_path.write_text(
            json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# 图片描述器进程内单例（缓存文件全局共享，必须共用同一实例）
_image_describer = None
_singleton_lock = threading.Lock()


def get_image_describer():
    global _image_describer
    if _image_describer is None:
        with _singleton_lock:
            if _image_describer is None:
                _image_describer = ImageDescriber(
                    SOURCE_DIR / ".image_desc_cache.json"
                )
    return _image_describer


# 文本翻译器进程内单例（缓存文件全局共享，必须共用同一实例）
_translator = None


def get_translator():
    global _translator
    if _translator is None:
        with _singleton_lock:
            if _translator is None:
                _translator = BatchTranslator(SOURCE_DIR / ".translate_cache.json")
    return _translator


# ---------------------------------------------------------------- LLM：批量翻译

class BatchTranslator:
    """批量为文本中的非中文内容附中文翻译，结果按 md5 缓存。

    多线程共享单例：translate_all 整体加锁。翻译是"收集-批量"模式，
    串行执行可保证缓存文件与分批逻辑不竞争；最耗时的图片描述已在锁外并行。
    """

    def __init__(self, cache_path):
        self.cache_path = Path(cache_path)
        self.cache = {}
        if self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}
        self._lock = threading.Lock()

    @staticmethod
    def needs_translation(text):
        return bool(FOREIGN_RE.search(text))

    def translate_all(self, texts):
        """texts: 需要去重前的原文列表，返回 {原文: 附翻译后的文本}。"""
        with self._lock:
            uniq = list(dict.fromkeys(t for t in texts if t and self.needs_translation(t)))
            if not uniq:
                return {}
            if not dashscope.api_key:
                print("  [警告] 未设置 DASHSCOPE_API_KEY，跳过文本翻译")
                return {}

            todo = [t for t in uniq if hashlib.md5(t.encode()).hexdigest() not in self.cache]
            # 按条数与总长度分批，尽量少的调用次数
            batches, cur, cur_len = [], [], 0
            for t in todo:
                if cur and (len(cur) >= 25 or cur_len + len(t) > 2500):
                    batches.append(cur)
                    cur, cur_len = [], 0
                cur.append(t)
                cur_len += len(t)
            if cur:
                batches.append(cur)

            for i, batch in enumerate(batches, 1):
                print(f"  [翻译批次 {i}/{len(batches)}] {len(batch)} 条")
                self._translate_batch(batch)
            if todo:
                self.cache_path.write_text(
                    json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            return {t: self.cache[hashlib.md5(t.encode()).hexdigest()] for t in uniq}

    def _translate_batch(self, batch):
        prompt = TRANSLATE_PROMPT + json.dumps(batch, ensure_ascii=False)
        # 本地部署 LLM：走统一的 OpenAI 兼容路由，直接使用设置页配置的模型
        if app_core.get_llm_config()["provider"] == "local":
            content = app_core.call_llm([{"role": "user", "content": prompt}])
            arr = self._parse_json_array(content) if content else None
            if arr is not None and len(arr) == len(batch):
                for orig, anno in zip(batch, arr):
                    self.cache[hashlib.md5(orig.encode()).hexdigest()] = anno
                return
        else:
            self._translate_batch_dashscope(batch, prompt)
            return
        print(f"  [警告] 翻译失败，{len(batch)} 条文本保留原文")
        for orig in batch:
            self.cache[hashlib.md5(orig.encode()).hexdigest()] = orig

    def _translate_batch_dashscope(self, batch, prompt):
        """DashScope 云端：按候选模型列表依次尝试。"""
        for model in TRANSLATE_MODELS:
            try:
                resp = call_with_retry(lambda: Generation.call(
                    model=model,
                    messages=[{"role": "user", "content": prompt}],
                    result_format="message",
                ))
            except Exception:
                continue
            if resp.status_code != 200:
                continue
            content = resp.output.choices[0].message.content
            arr = self._parse_json_array(content)
            if arr is not None and len(arr) == len(batch):
                for orig, anno in zip(batch, arr):
                    self.cache[hashlib.md5(orig.encode()).hexdigest()] = anno
                return
        print(f"  [警告] 翻译失败，{len(batch)} 条文本保留原文")
        for orig in batch:
            self.cache[hashlib.md5(orig.encode()).hexdigest()] = orig

    @staticmethod
    def _parse_json_array(content):
        content = content.strip()
        m = re.search(r"\[.*\]", content, re.DOTALL)
        if not m:
            return None
        try:
            arr = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
        return arr if isinstance(arr, list) and all(isinstance(x, str) for x in arr) else None


# ---------------------------------------------------------------- 解析文档为块

def parse_blocks(doc, images_dir, img_rel, describer, save_images=True):
    """产出块列表：heading / para / image / table，image 与 table 为原子块。

    save_images=False 时跳过图片提取/落盘/LLM 描述（用于临时上下文，只保留
    文本与表格，速度快、不产生图片文件）。
    """
    blocks = []
    img_count = 0
    pending_break_before = False
    for item in iter_block_items(doc):
        if isinstance(item, Table):
            blocks.append({"type": "table", "rows": parse_table(item)})
            continue

        has_break, break_before = detect_page_break(item)
        level = heading_level(item)
        text = para_to_markdown(item)
        images = extract_images(item, doc) if save_images else []

        # 检测 INCLUDEPICTURE 域字段（textutil 将 .doc 的域字段扁平化为文本）
        # 命中时下载远程图片走图片处理流程，不输出域字段文本
        inc_pic = extract_include_picture_urls(text) if save_images else None
        failed_pics = []  # 下载失败的远程图片，保留为 markdown 链接
        if inc_pic is not None:
            urls, cleaned = inc_pic
            for url in urls:
                dl = download_image_bytes(url)
                if dl:
                    images.append(dl)
                else:
                    failed_pics.append(url)
            text = cleaned  # 去掉域字段后的残余文本（通常为空）

        para_blocks = []
        if text:
            prefix = list_prefix(item)
            if level is not None:
                para_blocks.append({"type": "heading", "level": level, "text": text})
            else:
                para_blocks.append({"type": "para", "text": prefix + text})
        for blob, ext in images:
            img_count += 1
            name = f"image_{img_count}{ext}"
            img_path = images_dir / name
            img_path.write_bytes(blob)
            desc = describer.describe(img_path, blob)
            para_blocks.append({
                "type": "image",
                "idx": img_count,
                "rel": f"{img_rel}/{name}",
                "desc": desc,
            })
        # 下载失败的远程图片保留为带链接的 markdown 图片引用
        for url in failed_pics:
            img_count += 1
            para_blocks.append({
                "type": "image",
                "idx": img_count,
                "rel": url,
                "desc": f"[远程图片下载失败] {url}",
            })

        if para_blocks:
            if pending_break_before or (has_break and break_before):
                para_blocks[0]["break_before"] = True
                pending_break_before = False
            if has_break and not break_before:
                para_blocks[-1]["break_after"] = True
            blocks.extend(para_blocks)
        elif has_break:
            # 空段落中的分页符：顺延到下一个块
            pending_break_before = True
    return blocks


# ---------------------------------------------------------------- 翻译应用

def apply_translations(blocks, translator):
    texts = []
    for b in blocks:
        if b["type"] in ("heading", "para"):
            texts.append(b["text"])
        elif b["type"] == "table":
            for row in b["rows"]:
                for td in row:
                    texts.append(td["content"])
    mapping = translator.translate_all(texts)
    for b in blocks:
        if b["type"] in ("heading", "para"):
            b["text"] = mapping.get(b["text"], b["text"])
        elif b["type"] == "table":
            for row in b["rows"]:
                for td in row:
                    td["content"] = mapping.get(td["content"], td["content"])


# ---------------------------------------------------------------- 渲染

def render_table(rows):
    lines = ['<table border="1" cellspacing="0" cellpadding="6">']
    for tds in rows:
        lines.append("  <tr>")
        for td in tds:
            attrs = ""
            if td["colspan"] > 1:
                attrs += f' colspan="{td["colspan"]}"'
            if td["rowspan"] > 1:
                attrs += f' rowspan="{td["rowspan"]}"'
            content = "<br>".join(html.escape(line) for line in td["content"].split("\n"))
            lines.append(f"    <td{attrs}>{content}</td>")
        lines.append("  </tr>")
    lines.append("</table>")
    return "\n".join(lines)


def render_block(b):
    if b["type"] == "heading":
        return f"{'#' * b['level']} {b['text']}\n"
    if b["type"] == "para":
        return f"{b['text']}\n"
    if b["type"] == "image":
        code = extract_mermaid_code(b["desc"])
        if code is not None:
            # 结构图：原图引用与 Mermaid 源码块并存
            return (f"![图片{b['idx']}]({b['rel']})\n\n"
                    f"> **结构图**（视觉模型识别，已转换为 Mermaid 图表，原图见上）：\n\n"
                    f"```mermaid\n{code}\n```\n")
        return f"![图片{b['idx']}]({b['rel']})\n\n> **图片描述**：{b['desc']}\n"
    return render_table(b["rows"]) + "\n"


def block_char_len(b):
    if b["type"] in ("heading", "para"):
        return len(b["text"])
    if b["type"] == "image":
        return len(b["desc"])
    return sum(len(td["content"]) for row in b["rows"] for td in row)


# ---------------------------------------------------------------- 分页与 .doc 转换

def split_pages(blocks, page_char_limit):
    """按分页标记拆分；无标记时按字符数估算。块为原子单位，绝不截断。"""
    has_markers = any(b.get("break_before") or b.get("break_after") for b in blocks)
    pages, cur, cur_len = [], [], 0
    for b in blocks:
        if b.get("break_before") and cur:
            pages.append(cur)
            cur, cur_len = [], 0
        cur.append(b)
        cur_len += block_char_len(b)
        if b.get("break_after"):
            pages.append(cur)
            cur, cur_len = [], 0
        elif not has_markers and cur_len >= page_char_limit:
            pages.append(cur)
            cur, cur_len = [], 0
    if cur:
        pages.append(cur)
    # 合并内容过少的页（如仅剩一个章节标题的尾页）到前一页
    merged = []
    for page in pages:
        page_len = sum(block_char_len(b) for b in page)
        if merged and page_len < page_char_limit * 0.3:
            merged[-1].extend(page)
        else:
            merged.append(page)
    return merged


# .doc -> .docx 转换锁：LibreOffice headless 并发实例会争抢用户配置文件，
# textutil 虽可并发，但统一加锁更稳妥；转换相对耗时很短。
_doc_convert_lock = threading.Lock()


def _is_valid_docx(path):
    """快速校验文件是否为可打开的 docx（ZIP 内含 word/document.xml）。

    用于拦截 .doc_converted 缓存里的陈旧/损坏产物（如其他机器遗留、
    转换中断写坏的文件），避免后续 python-docx 打开时才失败。
    """
    try:
        with zipfile.ZipFile(path) as z:
            return "word/document.xml" in z.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


def ensure_docx(path, convert_dir=None):
    """.doc 文件先转换为 .docx（优先 LibreOffice，回退 macOS textutil），返回 docx 路径。

    convert_dir 可指定转换产物目录（用于临时文件，避免污染正式 .doc_converted）；
    缺省使用模块级 DOC_CONVERT_DIR。
    """
    path = Path(path)
    if path.suffix.lower() == ".docx":
        return path
    target_dir = Path(convert_dir) if convert_dir else DOC_CONVERT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / (path.stem + ".docx")
    with _doc_convert_lock:
        if out.exists():
            if _is_valid_docx(out):
                return out
            # 缓存损坏或来自不可信来源：作废后重新转换/兜底
            print(f"[Word] 忽略无法打开的缓存转换文件：{out}", flush=True)
            try:
                out.unlink()
            except OSError:
                pass
        soffice = find_soffice()
        if soffice:
            subprocess.run(
                [soffice, "--headless", "--convert-to", "docx",
                 "--outdir", str(target_dir), str(path)],
                check=True, capture_output=True, timeout=300,
            )
        elif shutil.which("textutil"):
            subprocess.run(
                ["textutil", "-convert", "docx", "-output", str(out), str(path)],
                check=True, capture_output=True, timeout=300,
            )
        else:
            raise RuntimeError(
                f"无法转换 {path.name}：未找到 LibreOffice(soffice) 或 textutil"
            )
        if not out.exists():
            raise RuntimeError(f".doc 转换失败：{path.name}")
    return out


def _write_plaintext_pages(text, stem, src_dir, page_chars):
    """OLE 兜底路径：把纯文本按段落聚合成约 page_chars 字符的分页 md。

    无图片/表格结构与 LLM 翻译，仅保证旧版 .doc 在缺少系统转换器的
    Windows 上也能入库；输出命名与 docx 路径一致（<stem>_page_NNN.md）。
    """
    pages, buf, total = [], [], 0
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            if buf and buf[-1] != "":
                buf.append("")
            continue
        if total + len(line) > page_chars and buf:
            pages.append("\n".join(buf).strip())
            buf, total = [], 0
        buf.append(line)
        total += len(line)
    if buf:
        pages.append("\n".join(buf).strip())
    pages = [p for p in pages if p] or [""]

    width = max(3, len(str(len(pages))))
    out_files = []
    for i, content in enumerate(pages, 1):
        md_path = src_dir / f"{stem}_page_{i:0{width}d}.md"
        md_path.write_text(content + "\n", encoding="utf-8")
        out_files.append(md_path)
    parallel_utils.log(f"[{stem}] 完成（旧版 .doc 纯文本兜底）：{len(pages)} 个 md 文件")
    return out_files


# ---------------------------------------------------------------- 主流程

def convert_word_to_md(word_path, page_chars=PAGE_CHAR_LIMIT,
                       out_dir=None, images_root=None, convert_dir=None,
                       enhance=True):
    """将单个 .doc/.docx 转为多个 md 文件，返回输出路径列表。

    线程安全前提：每个文档的 stem 唯一，拥有独立的 images/<stem>/ 目录和
    <stem>_page_*.md 输出文件；共享的只有图片描述器/翻译器单例（内部带锁）。

    可选目录参数（缺省走正式 Wiki 目录）：
      out_dir      md 输出目录（默认 SOURCE_DIR）
      images_root  图片根目录（默认 IMAGES_ROOT），其下按 stem 分子目录
      convert_dir  .doc→.docx 临时转换目录（默认 DOC_CONVERT_DIR）
    enhance=False 时跳过图片提取/LLM 描述与翻译，仅解析文本与表格，
    适合"临时文件转 md 作为上下文、即用即删"的快速场景。
    """
    word_path = Path(word_path)
    stem = word_path.stem

    src_dir = Path(out_dir) if out_dir else SOURCE_DIR
    src_dir.mkdir(parents=True, exist_ok=True)

    # 先按魔数判断真实格式：伪 .doc（内容为 ZIP/docx）直接交给 python-docx；
    # 真 OLE .doc 先尝试系统转换器（LibreOffice/textutil），均不可用时用
    # olefile 纯文本兜底，避免无 Office 环境的 Windows 上整批重建失败。
    fmt = sniff_word_format(word_path)
    fallback_text = None
    if word_path.suffix.lower() == ".docx" or fmt == "docx":
        docx_path = word_path
    elif fmt == "ole":
        try:
            docx_path = ensure_docx(word_path, convert_dir=convert_dir)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            parallel_utils.log(
                f"[{stem}] 未找到 LibreOffice/textutil，改用内置纯文本解析（{e}）")
            docx_path = None
            fallback_text = extract_ole_doc_text(word_path)
    else:
        docx_path = ensure_docx(word_path, convert_dir=convert_dir)

    # 清理该文档的旧分页文件，避免残留（glob 模式含 stem，不会动其他文档）
    for old in src_dir.glob(f"{stem}_page_*.md"):
        old.unlink()

    if fallback_text is not None:
        return _write_plaintext_pages(fallback_text, stem, src_dir, page_chars)

    doc = Document(str(docx_path))

    if enhance:
        images_dir = (Path(images_root) if images_root else IMAGES_ROOT) / stem
        images_dir.mkdir(parents=True, exist_ok=True)
        # md 文件到图片目录的相对路径
        img_rel = os.path.relpath(images_dir, src_dir)
        describer = get_image_describer()
        translator = get_translator()

        parallel_utils.log(f"[{stem}] 解析文档...")
        blocks = parse_blocks(doc, images_dir, img_rel, describer, save_images=True)

        parallel_utils.log(f"[{stem}] 翻译非中文内容...")
        apply_translations(blocks, translator)
    else:
        # 快速路径：不碰图片，无需 describer/translator/图片目录
        blocks = parse_blocks(doc, src_dir, ".", None, save_images=False)

    pages = split_pages(blocks, page_chars)
    width = max(3, len(str(len(pages))))
    out_files = []
    for i, page in enumerate(pages, 1):
        md_path = src_dir / f"{stem}_page_{i:0{width}d}.md"
        md_path.write_text("\n".join(render_block(b) for b in page), encoding="utf-8")
        out_files.append(md_path)

    parallel_utils.log(f"[{stem}] 完成：{len(pages)} 个 md 文件")
    return out_files


def convert_all(raw_dir=RAW_DIR):
    """并行解析目录下全部 .doc/.docx（跳过 Word 临时锁文件 ~$ 开头）。

    返回 (成功数, 失败文件名列表)。
    """
    files = sorted(
        p for p in Path(raw_dir).iterdir()
        if p.suffix.lower() in SUPPORTED_EXTENSIONS and not p.name.startswith("~$")
    )
    if not files:
        print(f"未在 {raw_dir} 找到 doc/docx 文件")
        return 0, []

    print(f"批量解析 Word 文档：{len(files)} 个\n")
    results = parallel_utils.run_ordered(files, convert_word_to_md, label="word")
    failed = [f.name for f, r in zip(files, results) if r is None]
    ok = len(files) - len(failed)
    print(f"===== Word 解析结束：成功 {ok}，失败 {len(failed)} =====")
    for name in failed:
        print(f"  失败: {name}")
    return ok, failed


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg:
        src = Path(arg)
        if src.is_dir():
            _, failed = convert_all(src)
            sys.exit(1 if failed else 0)
        if src.suffix.lower() in (".doc", ".docx"):
            convert_word_to_md(src)
            return
        sys.exit("仅支持 .doc/.docx 文件或包含它们的目录")
    _, failed = convert_all(RAW_DIR)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
