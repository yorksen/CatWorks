# Markdown 文档导入与图片解析（外部文件 + 资产库）

## 一、功能描述

### 1. 背景与目标

当前知识库导入 Markdown 存在两个缺口：

1. **外部 Markdown 导入不处理图片**：上传接口仅接受 `.md/.doc/.docx/.pdf`，图片被拒绝。
   `md_parser` 按 `Raw/<src>` 查找图片，找不到则引用原样保留，不复制、不描述、不改写。
2. **资产库 Markdown 无法入库**：资产库侧栏的 `.md` 文件只能拖到聊天框作上下文，不能拖到
   知识库侧边栏入库。

本特性统一解决：**无论外部文件还是资产库文件，导入 Markdown 时一并收集其引用的本地图片，
复制到 `Raw/` 对应子目录，确保 `md_parser` 能找到并解析图片；从知识库删除该 Markdown 时，
其图片子目录一并清除，不残留。**

### 2. 图片目录约定

- 每个 Markdown 文件 `Raw/<name>`（stem = `<stem>`）的引用图片统一存放在
  `Raw/images/<stem>/` 下，与 `Wiki/images/<stem>/` 的解析产物目录形成对称。
- 导入时将 Markdown 中的本地图片引用改写为 `images/<stem>/<filename>`，保证 `md_parser`
  的 `md_file.parent / src` 能命中 `Raw/images/<stem>/<filename>`。
- `Raw/images/` 目录不出现在知识库文件列表中（`list_raw_files` 已过滤 `p.is_file()`），
  也不参与 ingest（`ingest_raw` 同样过滤 `p.is_file()`）。

### 3. 外部文件导入（扩展现有上传）

#### 3.1 前端

- `uploadFiles` 不再过滤掉图片：把拖拽/选择的全部文件（含图片）都通过 FormData 发送。
- 文件名携带 `webkitRelativePath`（文件夹拖拽时浏览器自动填充），供后端按相对路径匹配
  图片引用。
- 上传控件 `accept` 属性保持 `.md,.doc,.docx,.pdf` 不变（用户主动选文件时仍只选文档）；
  拖拽场景下图片随文件夹一并进入。

#### 3.2 后端上传流程

`POST /api/raw_files/upload` 改造为两阶段处理：

**阶段一：文档落盘**
- 遍历上传文件，`.md/.doc/.docx/.pdf` 按现有逻辑落盘到 `Raw/`（净化文件名、同名冲突跳过）。
- 图片文件暂存到内存字典 `{相对路径或基名: bytes}`，不立即写盘。

**阶段二：Markdown 图片收集与改写**（仅对成功落盘的 `.md`）
- 读取已落盘的 `.md` 内容，扫描本地图片引用 `![alt](src)`，排除远程（`http/https/ftp/file:`）
  与内联 dataURL。
- 对每个本地 `src`，在暂存图片字典中按以下顺序匹配：
  1. `src` 相对该 md 所在目录的路径精确匹配（如 md 位于 `目录A/当归.md`、
     `src=images/pic.png` 时匹配 `目录A/images/pic.png`）——多目录同时上传且各目录
     内含同名图片时靠这一步精确分流，不串图；
  2. 全批次相对路径精确匹配（`src` 本身即上传时的相对路径）；
  3. `src` 的基名匹配（如 `images/pic.png` 匹配名为 `pic.png` 的上传图片）。
- 匹配成功的图片写入 `Raw/images/<stem>/<filename>`，并将 `.md` 中的引用改写为
  `images/<stem>/<filename>`。
- 匹配失败的引用原样保留（不阻断导入）。
- 同一张图片被多次引用时只写一次。

**阶段三：触发重建**
- 对成功落盘的文档（含 `.md`）调用 `doc_rebuilder.start_rebuild`，复用现有 per-file 调度。

> 说明：`.doc/.docx/.pdf` 的图片由各自解析器（`word_to_md` / `pdf_to_md`）在解析阶段
> 直接从文档内嵌提取，不走本流程；本流程仅处理 `.md` 的外部图片引用。

### 4. 资产库 Markdown 导入（新增）

#### 4.1 拖拽入口

- 资产库侧栏中的 `.md` 文件（或含 `.md` 的目录）可拖到知识库侧边栏。
- MIME 类型 `application/x-asset-file`（payload 为相对路径 JSON 数组）。
- 侧边栏 `setupSidebarDrop` 放行该 MIME 类型，与外部文件拖拽（`Files` 类型）分流处理。

#### 4.2 后端导入流程

新增接口 `POST /api/raw_files/import_asset`，入参 `{ "session_id": str, "paths": [str] }`：

1. **定位资产文件**：按 `session_id` 获取资产根目录，对每个 `path` 用 `_safe_assets_path`
   安全解析，拒绝越界。
2. **筛选 Markdown**：仅处理 `.md` 文件；拖入目录时递归扫描其中所有 `.md`；非 `.md`
   文件跳过并加入 `skipped`。
3. **落盘到 Raw**：Markdown 基名经 `sanitize_upload_name_for_os` 净化后写入 `Raw/`，
   同名冲突跳过。
4. **图片收集与改写**（与外部导入阶段二逻辑一致，仅图片来源不同）：
   - 扫描 `.md` 的本地图片引用；
   - 在资产目录内按 `src` 相对路径查找图片（`asset_root / src`），拒绝 `..` 越界；
   - 找到则复制到 `Raw/images/<stem>/<filename>`，改写引用为 `images/<stem>/<filename>`；
   - 找不到则引用原样保留。
5. **触发重建**：对成功导入的 `.md` 调用 `doc_rebuilder.start_rebuild`。

### 5. 删除时清理图片子目录

`delete_raw_file` 在现有级联清理（source/SQLite/FAISS）之后，执行两步图片清理：

- **派生图片目录 `Wiki/images/<stem>/`**：`.md` 与 `.doc/.docx/.pdf` 都适用
  （`.md` 的该目录由 `md_parser` 在解析时生成，此前仅对 Word/PDF 清理，导致 .md 残留）；
- **原始图片目录 `Raw/images/<stem>/`**：若存在则递归删除，`Raw/images/` 因此变空也一并删除。

该清理**仅在 `delete_raw_file` 中执行**，不影响 `clear_derived_for_rebuild`（重建前置
清理保留 Raw 文件与图片，供重新解析）。

### 6. Markdown 预览时的图片路径转换

`.md` 文件在知识库列表双击查看时，后端**优先返回解析后的 source**（含术语链接
`[[...]]` 与图片描述），与 `.doc/.docx/.pdf` 行为一致；source 不存在（未重建）时回退
Raw 原文。

- **source 存在**：返回 `Wiki/source/<name>.md`，其中图片引用 `../images/<stem>/<file>`
  改写为 `/wiki_images/<stem>/<file>`，`type=source`。
- **source 不存在**：返回 Raw 原文，其中图片引用 `images/<stem>/<file>` 改写为
  `/raw_images/<stem>/<file>`，`type=md`。
- 新增静态路由 `GET /raw_images/<rel>`：从 `Raw/images/` 目录读取图片，防路径穿越
  （`..` 越界返回 403，文件不存在返回 404），与既有 `/wiki_images/` 路由对称。
- `src=1`（召回文档）仍直接读取 source，走 `/wiki_images/`，不受影响。

### 7. 安全与边界

- **路径安全**：图片路径解析严格限制在上传批次/资产目录内，`..` 越界、绝对路径一律拒绝。
- **同名冲突**：Markdown 基名在 `Raw/` 已存在时跳过该文件（不覆盖），其图片也不复制。
- **图片缺失**：引用图片找不到时引用原样保留，不阻断导入，不视为失败。
- **非图片引用**：远程图片、内联 dataURL、非图片扩展名引用一律原样保留，不复制不描述。
- **多文件导入**：逐个独立处理，单文件失败/跳过不影响其余。
- **会话不存在**：`session_id` 无效或资产目录不存在时返回 404。

## 二、验收标准

| 编号 | 验收标准 | 对应测试用例 / 验证方式 |
| --- | --- | --- |
| AC-1 | 外部 `.md` 上传时，同批次上传的引用图片被复制到 `Raw/images/<stem>/`，Markdown 引用改写为 `images/<stem>/<filename>`，重建后图片被 `md_parser` 解析（复制到 `Wiki/images/<stem>/`、视觉模型描述、引用改写） | `webui/test_api_files.py` 新增上传含图用例 + `docproc/test_md_parser.py` 图片解析回归 |
| AC-2 | 外部 `.md` 上传时未被引用的图片不落盘到 `Raw/`（不污染 Raw） | `webui/test_api_files.py` 新增未引用图片跳过用例 |
| AC-3 | 外部 `.md` 引用图片不在上传批次中时，引用原样保留，不阻断导入 | `webui/test_api_files.py` 图片缺失用例 |
| AC-4 | 资产库 `.md` 拖到知识库侧边栏后被复制到 `Raw/`，引用图片从资产目录复制到 `Raw/images/<stem>/`，引用改写，重建后图片被解析 | `webui/test_api_files.py` 新增资产导入用例 |
| AC-5 | 资产库拖入目录时递归导入其中所有 `.md`，非 `.md` 文件忽略 | `webui/test_api_files.py` 目录导入用例 |
| AC-6 | 远程图片、内联 dataURL、非图片扩展名引用在导入后原样保留，不被复制或描述 | `docproc/test_md_parser.py::test_ref_kept_untouched` |
| AC-7 | 同一张图片被多次引用时只复制一次、描述一次 | `docproc/test_md_parser.py::test_same_image_referenced_twice_copied_once` |
| AC-8 | 从知识库删除 Markdown 时，`Raw/images/<stem>/` 被一并删除；`Raw/images/` 若变空也被删除 | `webui/test_api_files.py` 或 `kb/` 新增删除清理用例 |
| AC-9 | 重建前置清理（`clear_derived_for_rebuild`）不删除 `Raw/images/<stem>/`，重建后图片仍可被重新解析 | `kb/test_doc_rebuilder.py` 重建回归 |
| AC-10 | `Raw/images/` 目录不出现在知识库文件列表中，也不参与 ingest 解析 | `kb/test_ingest_pipeline.py` 回归 |
| AC-11 | 图片路径含 `..` 或为绝对路径时被拒绝，不读取目录外文件 | `webui/test_api_files.py` 安全用例 |
| AC-12 | Markdown 同名冲突时跳过（不覆盖），其图片也不复制 | `webui/test_api_files.py` 同名冲突用例 |
| AC-13 | 全量测试回归通过 | 全量 pytest |
| AC-14 | `.md` 预览时优先返回 source（含图片描述），图片路径走 `/wiki_images/`；source 不存在时回退 Raw，图片路径走 `/raw_images/` | `webui/test_api_files.py::test_md_content_prefers_source_when_exists` + `test_md_content_rewrites_image_path_to_raw_images` |
| AC-15 | `/raw_images/<rel>` 路由从 `Raw/images/` 正确返回图片（200），文件不存在返回 404，`..` 越界返回 403 | `webui/test_api_files.py::test_raw_images_route_*` |
| AC-16 | `+ 添加`按钮点击**直接**弹出文件/文件夹选择窗口（不再先弹菜单）：macOS 桌面端文件与文件夹均可选择（pywebview WKWebView 需补 allowsDirectories 支持）；浏览器端仅能选文件夹；拖拽文件夹时递归读取目录内全部文件（含 images 子目录），图片随 md 一并上传 | 前端手工验证 |
| AC-17 | 一次拖拽多个目录（或多个文件）时，全部目录内的文件都被收集并上传，不出现只导入第一个目录的情况（`webkitGetAsEntry` 须在 drop 事件同步阶段取出全部 entry） | 前端手工验证 |
| AC-18 | 多目录同时上传且各目录内含同名图片时，按各 md 所在目录精确匹配，图片不串到其他文档 | `webui/test_api_files.py::test_upload_multiple_dirs_same_image_name_matches_each_dir` |
| AC-19 | 从知识库删除 Markdown 时，其派生图片目录 `Wiki/images/<stem>/` 一并删除，无残留 | `webui/test_api_files.py::test_delete_raw_md_cleans_wiki_images_subdir` |
| AC-20 | macOS 下用「+ 添加」选择**含空格路径**（如 `.../LLM 猫工坊/原始测试数据/`）中的文件或目录，与无空格路径行为一致：文件正常上传、文件夹内文件全部收集，不出现「空文件」「没有可上传的文件」错误 | `entry/test_launcher_window.py::TestPatchCocoaQuote` |
| AC-21 | Markdown 内图片的视觉模型描述为多行时，source md 中该描述的每一行都带 `> ` 前缀（空行写 `>`），预览时整段描述位于同一个引用块内，不会只显示首行 | `docproc/test_md_parser.py::test_multiline_desc_quoted_line_by_line` |
| AC-22 | 知识库导入的 `.md` 重建时，正文/表格中的非中文外文附中文翻译（与 doc/docx/pdf 同一翻译器与缓存）；管道表格保持 `\|` 管道语法、不转换成 HTML 表格；围栏代码块、行内代码、图片引用、链接地址、HTML 标签与链接定义行不翻译；纯中文内容不产生翻译请求 | `docproc/test_word_to_md.py::test_translate_markdown_*`、`docproc/test_md_parser.py::test_processor_translates_markdown_body` |
| AC-23 | `.txt` 上传时先转为 `<stem>_txt.md`（编码识别、换行归一化）再进入本流程；产物名带 `_txt` 标记，可与已存在的同名 `.md` 共存；因 `.txt` 无图片/表格，不产生 images 子目录，仅按 md 口径做非中文附译 | `webui/test_api_files.py::test_upload_txt_converted_to_md`、`docproc/test_txt_to_md.py` |

## 三、涉及文件

前端：

- `static/settings.js`
  - `uploadFiles`：不再过滤图片，全部发送；保留 `webkitRelativePath`
  - `setupSidebarDrop`：放行 `application/x-asset-file`，资产文件走导入接口
  - 拖拽文件夹时用 `webkitGetAsEntry` 递归读取目录内全部文件（解决 WKWebView 下 `dataTransfer.files` 不含内部文件的问题）
  - drop 事件同步阶段先取出全部 entry 与 files 快照，再递归读取：避免进入 await 后 DataTransfer 失效导致多目录拖拽只收集到第一个
  - `+ 添加`按钮点击直接触发 `folderInput.click()` 弹出选择窗口，不再有中间菜单：经 launcher 补丁后 macOS 桌面端该窗口文件与文件夹均可选择，单独的"添加文件"入口因此多余已移除
- `static/index.html`
  - 仅保留 `folderInput`（`webkitdirectory`）作为"+ 添加"的选择入口；已移除原 `fileInput` 与 `#addMenu` 下拉菜单

后端：

- `sources/webui/api_files.py`
  - `/api/raw_files/upload`：两阶段处理（文档落盘 → Markdown 图片收集改写 → 触发重建）
  - 新增 `/api/raw_files/import_asset`：资产库 Markdown 导入
  - `/api/raw_file/content`：`.md` 预览优先返回 source（`../images/` → `/wiki_images/`），source 不存在时回退 Raw（`images/` → `/raw_images/`）
- `sources/webui/api_pages.py`
  - `_route_get_wiki`：新增 `/raw_images/<rel>` 路由，从 `Raw/images/` 提供图片（防路径穿越）
- `sources/webui/uploads.py`
  - 新增 `_collect_md_image_refs(md_text)`：扫描本地图片引用
  - 新增 `_rewrite_md_images(md_text, image_map)`：改写引用路径
  - 复用 `sanitize_upload_name_for_os`、`atomic_write_bytes`、`_safe_assets_path`
- `sources/docproc/doc_deleter.py`
  - `delete_raw_file`：新增 `Raw/images/<stem>/` 清理；`IMAGE_SUFFIXES` 增加 `.md`，使派生图片目录 `Wiki/images/<stem>/` 也被级联删除
- `sources/docproc/md_parser.py`：解析时先调用 `word_to_md.translate_markdown` 对正文/表格附中文翻译，再复用既有图片解析逻辑
- `sources/docproc/doc_rebuilder.py`：复用 `start_rebuild`，无需改动

桌面原生层（macOS）：

- `sources/entry/launcher.py`
  - monkeypatch `BrowserView.create_file_dialog`：对 `OPEN_DIALOG` 额外打开 `canChooseDirectories=YES`，使 `<input webkitdirectory>` 选中文件夹后"打开"按钮可点击。不替换 delegate 方法，规避 `pyobjc_method_signature` 在打包环境下 `PyObjCMethodSignature_WithMetaData symbol not found` 的崩溃
  - `_patch_cocoa_quote`：包装 `BrowserView.quote`，绝对文件路径（以 `/` 开头）原样返回。pywebview 的 `<input type=file>` delegate 会把选中路径先 quote（空格→`%20`）再传给 `NSURL.fileURLWithPath_`，而后者按字面路径解析，导致含空格目录下的文件读成 0 字节（「空文件」）或文件夹收集不到文件（「没有可上传的文件」）；URL 字符串场景（`load_url` / `load_html`）仍保持百分号编码

测试：

- `test_cases/webui/test_api_files.py`（AC-1 ~ AC-5, AC-7, AC-11, AC-12, AC-14, AC-15, AC-18, AC-19）
- `test_cases/entry/test_launcher_window.py`（AC-20 含空格路径的文件选择 URL）
- `test_cases/docproc/test_md_parser.py`（AC-6, AC-7 既有回归）
- `test_cases/kb/test_doc_rebuilder.py`（AC-9）
- `test_cases/kb/test_ingest_pipeline.py`（AC-10）
- 全量回归（AC-13）

## 四、非目标

- 不改变 `.doc/.docx/.pdf` 的解析行为（其图片由各自解析器从文档内嵌提取）。
- 不支持上传单张图片到知识库（图片仅作为 Markdown 的引用附属物被导入）。
- 不自动下载远程图片到本地（远程引用原样保留）。
- 不提供 Raw 目录的手动浏览/管理（图片子目录对用户透明）。
- 不清理历史遗留的 `Raw/images/` 残留（仅本特性上线后新导入的 Markdown 会走清理逻辑；
  历史残留需用户手动处理或后续提供清理工具）。
