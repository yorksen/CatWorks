# PDF 文档解析

## 一、功能描述

### 1. 概述

将 PDF 解析为 Markdown，行为对齐现有 `.doc` / `.docx` 链路。解析结果为分页 Markdown
源文档，可进入知识库建索引，或作为会话临时上下文。解析层为纯 Python（pdfminer.six），
不加平台专属分支，Windows 与 macOS 行为一致。PDF 的矢量图形（线条绘制的框图、流程图）
与 pdfminer 无法解码的扫描页位图（JBIG2 等）在重量级档位由 pypdfium2（Chromium pdfium
绑定）按原样渲染为图片，两端同样共用一份逻辑。

### 2. 入口与行为边界

| 入口 | 解析档位 | 是否入库 | 图片 | 表格 | 调用模型 |
| --- | --- | --- | --- | --- | --- |
| 上传知识库 | 重量级（`enhance=True`） | 是 | 提取落盘 + 视觉模型描述 | 转 HTML | 是（描述、翻译） |
| 外部文件拖入 / 「+」菜单选择 | 轻量级（`enhance=False`） | 否 | 仅 `[图片]` 占位 | 转 HTML | 否 |
| 上传会话资产 | 轻量级（`enhance=False`） | 否 | 仅 `[图片]` 占位 | 转 HTML | 否 |

边界说明：

- 仅接受扩展名 `.pdf` 且文件魔数为 `%PDF-` 的文件；两者不一致时按魔数判定，非 PDF 直接失败。
- 轻量级链路仅产出文本，不写盘图片、不加载 pypdfium2、不调用任何模型，用于需要快速返回的场景。
- 重量级与轻量级共用同一解析模块与同一套分页、表格逻辑，仅以 `enhance` 参数区分，不存在第二份实现。

### 3. 类型识别

- `sniff_pdf_format` 按文件头魔数 `%PDF-` 判定，不依赖扩展名；扩展名与实际格式不符时按实际格式处理。
- 扩展名为 `.pdf` 但内容非 PDF 时抛出明确错误，由上层转成用户可见提示，不静默产出空文档。

### 4. 分页与召回粒度

- 一个 PDF 物理页对应一个源文档，命名 `<emit_stem>_page_<NNN>.md`；`emit_stem` 默认取
  文件名 stem，知识库重建传入带源扩展名的 stem（`out_stem="a_pdf"`），使同名
  `a.docx` / `a.pdf` 的产物互不覆盖。
- 序号补零宽度 `width = max(3, 位数)`，与 `word_to_md` 产物命名规则一致。
- 知识库按这些分页源文档召回，与 `.doc` / `.docx` 的「按页召回」粒度相同。
- PDF 页为真实物理页，不再按字数做二次切分。

### 5. 关键流程（重量级）

1. 魔数校验，判定为 PDF。
2. 逐页解析：以 `LAParams` 做版面分析，取得每页的文本块、线条、图片。
3. 每页构建块序列：`heading` / `para` / `image` / `table`（块结构与 `word_to_md` 一致）。
   - 标题由字号相对正文显著更大或加粗的启发式映射 H1-H6。
4. 图片处理（重量级）：取内嵌图片的原始码流或重编码为 PNG，矢量图形与 pdfminer
   无法解码的位图（JBIG2 等）改用 pdfium 按区域渲染（细节见第 6 节）；落盘至
   `Wiki/images/<emit_stem>/image_N.<ext>`，交由视觉模型（复用 `image_describer`，
   模型 qwen3-vl-plus）生成描述文字；识别为框图的图片额外转 Mermaid 源码。
5. 表格处理：按页面内的横竖线条构建网格，文本块按中心点归位到单元格，转 HTML 表格；
   网格填充率过低（单元格几乎全空）时视为矢量图形而非表格，不做表格重建。
6. 渲染该页 Markdown，并对非中文内容执行翻译（复用 `batch_translator` 的检测与分批策略）。
7. 写入 `<emit_stem>_page_<NNN>.md`，逐页产出，返回输出路径列表（写入前清理该 stem
   的新旧两套旧分页产物，避免页数变少时残留）。

### 6. 图片提取与图形渲染（重量级）

图片块按来源分为四类，均复用同一套落盘与描述流程：

| 来源 | 判定条件 | 处理方式 |
| --- | --- | --- |
| 内嵌位图（可解码） | 无过滤器 / `FlateDecode` / `LZWDecode` / `CCITTFaxDecode` 等 | 按位深与色彩空间重编码为 PNG（支持 1 位灰度、8 位灰度、8 位 RGB，其余跳过） |
| 内嵌位图（原始编码） | `DCTDecode` / `JPXDecode` | 原样取流数据落盘为 `.jpg` / `.jp2` |
| 矢量图形 | 页面内 ≥4 条线条聚成区域，区域边长 ≥30pt、面积 ≤页面 75%、区域内文本面积占比 ≤30%，且不与已识别表格/图片重叠 | 由 pdfium 按该区域渲染为 PNG（四周留 6pt 余量），缩放比 = min(2.0, √(2.56M / 区域面积)) |
| 无法解码的内嵌位图 | `JBIG2Decode` 等 pdfminer 不解码的滤镜 | 改用其图片区域由 pdfium 渲染为 PNG |

关键约束：

- pdfminer 的流过滤器名是 `PSLiteral`，必须取 `.name` 再与字符串比较，否则 JPEG /
  JBIG2 等过滤器会被漏判，导致图片取不到数据。
- pdfium 的 `crop` 参数是「从各边裁掉多少」（原点左上、y 轴向下），与 pdfminer 的
  bbox（原点左下、y 轴向上）换算为 `crop = (x0, y0, 页宽 - x1, 页高 - y1)`。
- 矢量图形内的文字标签仍照常作为文本输出，保证纯文本档位不丢字。
- 表格网格填充率门槛：有文本的单元格数 / 全部单元格数 ≥ 0.30，否则放弃表格重建
  （线条绘制的图形框会被正确识别为图形区域，而不是成片空表格）。
- pdfium 渲染器仅在重量级档位按需创建，且与 pdfminer 页数一致时方启用。

### 7. 关键流程（轻量级）

1. 魔数校验。
2. 逐页解析并构建块序列，其中图片块直接记为 `[图片]` 占位，不落盘。
3. 渲染并拼接各页文本返回；不写盘、不调用视觉模型与翻译。

### 8. 异常与降级处理

| 场景 | 处理方式 |
| --- | --- |
| 魔数非 `%PDF-`（含伪装 `.pdf`） | 抛错并给出明确提示，不产出文件 |
| 加密 / 需密码的 PDF | 明确失败提示，不产出空文档 |
| 单页解析异常 | 该页输出占位提示并记日志，其余页继续；任务整体上报失败清单，不静默成功 |
| 空文档（0 页） | 产出 0 个文件并上报失败 |
| 内嵌图片无法解码 | 改用 pdfium 按图片区域渲染；渲染亦不可用才跳过该图并记日志，不阻断该页其余内容 |
| pypdfium2 未安装 / 加载失败 / 与 pdfminer 页数不一致 | 停用图形渲染，退回「仅文字 + 可解码图片」，不影响整篇解析 |
| 图形区域渲染失败、旋转页（rotation ≠ 0） | 跳过该区域并记日志，该页其余内容照常 |
| 视觉模型描述失败 | 沿用既有策略：指数退避重试 3 次后降级为占位，不阻断整篇 |
| 表格无规则线条或网格填充率过低 | 不做表格重建，文本按段落正常输出，不报错 |
| 无文本层且无图片 | 该页输出占位提示 |

### 9. 接口约定

模块 `sources/docproc/pdf_to_md.py`，对外接口与 `word_to_md` 对齐：

- `SUPPORTED_EXTENSIONS = (".pdf",)`
- `sniff_pdf_format(path) -> "pdf" | None`
- `convert_pdf_to_md(pdf_path, out_dir=None, images_root=None, enhance=True) -> list[Path]`
  - 默认 `out_dir` 为知识库源文档目录、`images_root` 为知识库图片根目录
- `extract_pdf_text(path) -> str`：轻量纯文本抽取，供会话资产读取等复用
- `convert_all(raw_dir) -> (成功数, 失败文件名列表)`
- `process_file(file_path)`：知识库摄入约定的单文件入口，转调 `convert_pdf_to_md`

栅格化能力单独成模块 `sources/docproc/pdf_render.py`：

- `PdfRenderer(pdf_path)`：惰性加载 pypdfium2；`page_count()`、`render_region(page_no, bbox)`、
  `close()`；`render_region` 返回 `(宽, 高, 位深, 颜色类型, 行)` 或 `None`
  （任何异常均返回 `None`，由调用方降级），PNG 编码仍由 `pdf_to_md` 复用自己的编码器完成。

渲染、分页命名、翻译等公共能力直接复用 `word_to_md` 的既有函数，不另起实现。

### 10. 非目标

- 不做扫描件的逐字 OCR：无文本层的页面按原样渲染为图片，并由视觉模型给出描述，
  不产出逐字文本，也不保证描述逐字准确。
- 不重建无规则线条或填充率过低的表格：此类表格降级为普通段落输出。
- 不保证标题层级与原文完全一致：标题由字号 / 加粗启发式推断。
- 不支持 `.ppt` / `.xls` 等其他格式；本次仅新增 `.pdf`。

## 二、验收标准

| 编号 | 验收标准 | 对应测试用例 / 验证方式 |
| --- | --- | --- |
| AC-1 | 知识库上传、外部文件拖入、「+」菜单选择、会话资产上传四处均接受 `.pdf`，不再提示「不支持的扩展名」；各前端文件选择器可选中 `.pdf` | `webui/test_uploads.py::test_upload_accepts_pdf`、`webui/test_assets_api.py::test_asset_upload_pdf`、`kb/test_ingest_pipeline.py::test_pdf_ingested` |
| AC-2 | 仅按魔数 `%PDF-` 判定；扩展名为 `.pdf` 而内容非 PDF 时给出明确失败提示，不静默产出空文档 | `docproc/test_pdf_to_md.py::test_sniff_pdf_magic`、`::test_fake_pdf_raises` |
| AC-3 | 现有 `.md` / `.doc` / `.docx` 的解析、上传、召回行为完全不变 | `docproc/test_word_to_md.py`、`webui/test_uploads.py` 等既有用例全量回归 |
| AC-4 | 上传多页 PDF 后生成 `<emit_stem>_page_001.md` … 分页文件，数量等于实际页数，命名与补零宽度与 Word 产物一致；知识库重建使用 `out_stem=a_pdf`，与同名 `a.docx`（`a_docx_page_*.md`）互不覆盖 | `docproc/test_pdf_to_md.py::test_page_count_and_naming`、`::test_out_stem_keeps_same_stem_docs_apart` |
| AC-5 | 页面内嵌图片提取至 `Wiki/images/<emit_stem>/`：JPEG / JPEG2000 原样落盘，其余位图重编码为 PNG；每张图的描述文字出现在对应页 Markdown 中；相同图片命中描述缓存不重复调用模型 | `::test_heavy_extracts_images_and_inserts_desc`、`::test_image_desc_cache_hit`、`::test_dct_image_extracted_as_jpeg` |
| AC-6 | 带规则线条的表格转为 HTML `<table>`，行列内容与原文对应；无线条表格降级为段落且不报错 | `::test_table_with_lines_to_html`、`::test_table_without_lines_falls_back` |
| AC-7 | 无文本层页不报错：含整页内嵌图片时将其（含 JBIG2 等 pdfminer 不解码的扫描页）渲染落盘并交视觉模型生成描述；既无文本也无图片时输出占位提示 | `::test_no_text_page_uses_embedded_image`、`::test_no_text_no_image_placeholder`、`::test_jbig2_image_falls_back_to_render` |
| AC-8 | 解析全程不逐字 OCR，不引入 OCR 引擎 | `::test_no_ocr_engine_imported` |
| AC-9 | 单页解析失败不影响其余页产出，失败原因写日志，任务整体上报失败信息而非静默成功 | `::test_single_page_failure_does_not_abort`、`kb/test_ingest_pipeline.py::test_pdf_partial_failure_reported` |
| AC-10 | 外部拖入或资产上传的 PDF 解析为文本上下文，不生成图片文件、不加载 pypdfium2、不调用视觉模型与翻译，图片位置为 `[图片]` 占位 | `::test_light_no_model_calls_and_placeholder`、`::test_light_path_does_not_create_renderer`、`webui/test_uploads.py::test_extract_pdf_light_conversion` |
| AC-11 | 轻量级与重量级共用同一解析模块，不存在第二套分页或表格逻辑 | `::test_light_and_heavy_share_module` |
| AC-12 | 对含 PDF 的知识库「重建索引」后可按页召回，命中源文档名 `<stem>_page_<NNN>.md` | `e2e/test_pdf_chain.py::test_upload_index_retrieve_by_page` |
| AC-13 | 知识库列表双击 PDF 查看内容，展示为分页源文档按页码顺序拼接的结果 | `webui/test_api_files.py::test_pdf_content_concatenates_pages` |
| AC-14 | 对 Raw 目录中的 PDF 执行重建可重新生成分页源文档，不产生重复或残留分页文件 | `kb/test_doc_rebuilder.py::test_rebuild_pdf_regenerates_pages` |
| AC-15 | 删除 Raw 中的 PDF 后，派生分页源文档、对应图片目录、索引与向量记录均被级联清理，无残留 | `docproc/test_doc_deleter.py::test_delete_pdf_cleans_pages_images_vectors` |
| AC-16 | 功能在 Windows 与 macOS 上均完整可用，不存在因平台而跳过的 PDF 用例 | 双平台各跑一次全量测试；`docproc/test_pdf_to_md.py::test_cross_platform_parse` |
| AC-17 | 两端打包产物中 PDF 解析均可用：含 CJK 编码的 PDF 能正确解析（CMap 数据），矢量图形与扫描页渲染所需的 pdfium 二进制在两端打包配置中也已收集 | 打包冒烟验证（人工）：Windows 与 macOS 各构建一次，在打包应用中上传并解析含图形与扫描页的 PDF |
| AC-18 | 本功能不改变 macOS 端既有功能的表现 | macOS 全量测试回归 |
| AC-19 | 线条绘制的矢量图形（框图/流程图）识别为图形区域并渲染为 PNG 落盘，页面 Markdown 中给出图片引用与描述；图形内文字仍作为文本保留，不因图形化而丢字 | `docproc/test_pdf_to_md.py::test_vector_figure_rendered_as_image` |
| AC-20 | 线条网格几乎全空（来自矢量图形）时不判为表格，不输出成片空表格 | `docproc/test_pdf_to_md.py::test_low_fill_line_grid_not_table` |
| AC-21 | 栅格化能力仅在重量级档位启用；pypdfium2 缺失、页数不一致、旋转页或渲染失败时静默降级，不影响其余内容解析，且任何异常都不向上抛出 | `docproc/test_pdf_render.py`、`docproc/test_pdf_to_md.py::test_light_path_does_not_create_renderer` |

## 三、涉及文件

新增：

- `sources/docproc/pdf_to_md.py`
- `sources/docproc/pdf_render.py`
- `test_cases/docproc/test_pdf_to_md.py`
- `test_cases/docproc/test_pdf_render.py`
- `test_cases/e2e/test_pdf_chain.py`

修改（解析与知识库）：`sources/kb/ingest_raw.py`、`sources/docproc/doc_rebuilder.py`、`sources/docproc/doc_deleter.py`

修改（Web 层）：`sources/webui/uploads.py`、`sources/webui/api_files.py`、`sources/webui/api_assets.py`

修改（前端）：`static/index.html`、`static/settings.js`、`static/app-attach.js`、`static/doc-editor.js`

修改（依赖与打包）：`requirements.txt`、`launcher_win.spec`、`launcher.spec`

修改（既有 Spec 联动）：`specs/done/文档解析与格式转换.md`、`specs/done/知识库文件管理.md`、
`specs/done/会话资产管理.md`、`specs/done/知识库重建流水线.md`、`specs/done/附件与引用上下文.md`、
`specs/done/外部附件落盘与文档标题标识.md`
