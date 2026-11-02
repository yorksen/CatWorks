# Markdown 代码块语法高亮

## 一、功能描述

### 1.1 背景

聊天回答、知识库文件浏览、资产文件浏览与编辑预览均复用 `renderMarkdown` 渲染 Markdown。当前实现把 ``` 围栏代码块统一输出为 `<pre><code>…</code></pre>`，丢失了围栏语言，代码只呈现为黑底纯文本。本特性在不改变现有黑框视觉的前提下，为代码块增加按语言的语法高亮。

### 1.2 覆盖入口

以下三处渲染链路都必须生效：

1. 聊天窗口：回答定稿（`finalize_answer`）后的 Markdown 渲染；
2. 知识库文件浏览：主面板加载知识库索引内容；
3. 资产文件浏览与编辑预览：资产文档浏览态、编辑器预览态、外部文本预览、LLM 写入后的预览刷新。

### 1.3 高亮方案

- 使用本地打包的 highlight.js 11.11.1（common 构建，内置 37 种主流语言，含 Go、C/C++、C#、Java、Kotlin、Swift、Rust、PHP、Ruby、Python、TypeScript/JavaScript、SQL、Bash、YAML、JSON、XML 等）。
- 浏览器按围栏语言高亮；highlight.js 自带常见别名（`golang`、`py`、`sh`、`yml`、`c++`、`c#`、`html`、`js`、`ts` 等），无需前端另行映射。
- 未写语言或语言未知时交给 highlight.js 自动识别；库缺失或高亮异常时静默降级为纯文本，不影响正文阅读。
- 单块超过 200,000 字符或 5,000 行时跳过高亮，避免阻塞界面。
- 高亮只在渲染完成/回答定稿时执行一次，不参与流式 token 的增量刷新。

### 1.4 渲染规则

- 围栏语言仅保留 `\w`、`+`、`#`、`.`、`-` 字符并截断到 32 字符，作为 `class="language-<lang>"` 输出，防止拼接出非法 HTML 属性。
- `mermaid` 围栏继续走图表渲染，不参与代码高亮。
- 源码仍先整体 HTML 转义，再由 highlight.js 读取 `textContent` 输出 token span，保持既有防注入策略。
- 黑框背景、圆角、横向滚动与字号保持不变；主题只提供 token 配色，`.hljs` 自身背景与内边距透明化。

### 1.5 非目标

- 不改变 Markdown 解析器支持的语法范围（如 `~~~` 围栏、嵌套缩进代码块仍不支持）。
- 不引入代码行号、语言标签栏、复制按钮等新 UI。
- 不引入在线 CDN 或运行时联网加载；不引入 Shiki 等重量级方案。
- 不处理后端文档导入/Word 导出中的代码高亮。

## 二、验收标准

- AC-1：聊天回答中的 ```go 代码块渲染后包含 `<code class="language-go">`，且生成 `hljs-keyword` 等 token span。
- AC-2：知识库文件浏览、资产文件浏览、编辑器预览、外部文本预览中的代码块同样被高亮。
- AC-3：未写语言的代码块不生成语言 class，仍能正常显示（由 highlight.js 自动识别或保持纯文本）。
- AC-4：未知语言（如 ```foobar）不报错、不破坏正文渲染。
- AC-5：`mermaid` 围栏仍渲染为图表，不进入代码高亮流程。
- AC-6：常见语言别名（`golang`、`py`、`sh`、`yml`、`c++`、`c#`、`html`、`js`、`ts`）均能命中对应语言。
- AC-7：highlight.js 从本地 `/static/highlight.min.js` 加载，离线可用；页面不出现外部 CDN 引用。
- AC-8：highlight.js 未加载或单块高亮抛错时，正文与代码仍完整可读，不产生中断。
- AC-9：超过 200,000 字符或 5,000 行的代码块跳过高亮，不做 token 化。
- AC-10：流式回答过程中不重复执行高亮，只在 `finalize_answer` 时执行一次。
- AC-11：代码内容仍按现有规则整体转义，高亮不会引入未转义的 HTML。
- AC-12：现有黑框样式不变：`pre` 背景仍为 `#1e293b`，`.hljs` 背景透明、内边距为 0。
- AC-13：页面静态资源引用带 `__ASSET_VER__`，升级后浏览器缓存自动失效。

## 三、技术要点

- `static/highlight.min.js`：新增，随应用本地打包（与 mermaid 相同的 defer 本地资源模式），文件头保留 BSD-3-Clause 许可信息。
- `renderMarkdown`：围栏分支输出 `language-<lang>` class（[doc-view.js](../../static/doc-view.js)）。
- `_highlightCode(root)`：遍历 `pre > code[class*="language-"]`，用 `hljs.highlightElement` 高亮；带 `dataset.hljsDone` 幂等标记与大小/行数保护。
- `_decorateMarkdown(root)`：统一后处理入口，按顺序执行图片兜底、mermaid 渲染、代码高亮；替换各调用点原先重复的 `_attachAssetImgFallbacks` + `_renderMermaid`。
- 调用点：聊天 `finalize_answer`、资产内容渲染、编辑器预览、知识库文件浏览、外部文本预览、LLM 写入后的预览刷新。
- `app.css`：追加 github-dark token 配色，`.hljs` 背景透明并保持原有黑框。

## 四、涉及文件

| 文件 | 变更 | 说明 |
| --- | --- | --- |
| `static/highlight.min.js` | 新增 | 本地打包的 highlight.js 11.11.1（common 构建） |
| `static/doc-view.js` | 修改 | 围栏输出语言 class；新增 `_highlightCode` / `_decorateMarkdown` |
| `static/doc-editor.js` | 修改 | 5 处渲染后处理统一改为 `_decorateMarkdown` |
| `static/app-core.js` | 修改 | 聊天回答定稿后调用 `_decorateMarkdown` |
| `static/app.css` | 修改 | 追加 token 配色与 `.hljs` 透明化覆盖 |
| `static/index.html` | 修改 | 引入本地 `highlight.min.js`（defer + 版本参数） |
| `specs/done/文档浏览与编辑.md` | 修改 | 补代码块高亮说明与验收条目 |
| `specs/done/可视化编辑模式特性说明.md` | 修改 | 补预览态代码块高亮说明 |
| `test_cases/webui/test_markdown_code_highlight.py` | 新增 | 渲染输出、后处理链路、降级保护、资源与样式断言 |

## 五、状态

实现与测试完成后从 `doing/` 迁移至 `done/`。
