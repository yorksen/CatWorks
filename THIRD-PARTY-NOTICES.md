# 第三方组件与许可声明

项目：猫工坊（MaoGongFang）
著作权人：yorksen, yangsu, 不屑猫
更新日期：2026-12-23

猫工坊自身代码以 AGPL-3.0 发布，但随包分发或运行时依赖的第三方组件各有其许可。本文件用于履行这些组件的署名与声明义务。分发猫工坊的安装包时，请一并保留本文件与各组件要求的许可文本。

---

## 一、运行时依赖（Python）

| 组件 | 版本 | 许可证 | 用途 |
| --- | --- | --- | --- |
| dashscope | 1.27.7 | Apache-2.0 | 阿里百炼模型调用 |
| openai | 3.24.0 | Apache-2.0 | OpenAI 兼容接口与自定义 endpoint |
| langchain / langchain-core / langchain-community / langchain-openai / langchain-text-splitters / langchain-tavily / langgraph | 见 requirements.txt | MIT | Agent 编排、检索与文档切片 |
| faiss-cpu | 1.15.1 | MIT | 向量检索后端 |
| numpy | 2.4.6 | BSD-3-Clause | 数值计算 |
| jieba | 0.42.1 | MIT | 中文分词 |
| rank-bm25 | 0.2.2 | Apache-2.0 | 关键词检索 |
| pypinyin | 0.55.0 | MIT | 中文拼音排序 |
| python-docx | 1.2.0 | MIT | Word 解析与生成 |
| olefile | 0.47 | BSD-2-Clause | 旧版 .doc 兜底解析 |
| pdfminer.six | 20260107 | MIT | PDF 解析 |
| pypdfium2（含 pdfium） | 5.11.0 | BSD-3-Clause / Apache-2.0 | PDF 版面栅格化 |
| imageio-ffmpeg | 0.6.0 | BSD-2-Clause（包本身） | 媒体处理封装 |
| Send2Trash | 1.8.3 | BSD-3-Clause | 文件移入系统回收站 |
| pywebview | 6.2.1 | BSD-3-Clause | 桌面窗口 |
| pyobjc-framework-Cocoa / UserNotifications | 12.2.2 | MIT | macOS 原生桥接（仅 macOS） |
| pythonnet / clr_loader | 见 requirements_win.txt | MIT | Windows WebView2 后端（仅 Windows） |
| oss2 | 2.19.1 | MIT | 阿里云 OSS 媒体托管 |
| websocket-client | 1.9.2 | Apache-2.0 | ComfyUI 实时进度 |
| requests | 2.34.2 | Apache-2.0 | HTTP 请求 |
| certifi | 2026.7.22 | MPL-2.0 | CA 根证书 |
| edge-tts | 7.3.1 | **LGPL-3.0** | Edge 在线语音合成 |

### edge-tts（LGPL-3.0）说明

`edge-tts` 以 GNU 宽通用公共许可证第 3 版发布。它以未修改的形式作为独立 Python 包被导入使用，未与猫工坊代码合并为同一作品。其许可文本与源码可从其官方发布渠道获取：<https://github.com/rany2/edge-tts>。

## 二、内置二进制

### FFmpeg（GPL-3.0）

猫工坊通过 `imageio-ffmpeg` 随包分发 FFmpeg 可执行文件（`ffmpeg-macos-aarch64-v7.1` / Windows 对应版本）。该二进制为 **`--enable-gpl`** 构建，包含 libx264、libx265、libvpx、libaom、libmp3lame、libopus 等 GPL 组件，因此整体以 **GNU GPL 第 3 版**分发。

- 猫工坊**以独立进程方式调用**该可执行文件（`subprocess`），不与其链接、不与其构成同一作品，属于 GPL 所称的「聚合（aggregate）」。因此猫工坊自身代码不因分发该二进制而受 GPL 约束。
- 分发含该二进制的安装包时，必须一并提供 GPLv3 许可文本，并提供该 FFmpeg 构建对应源码的获取方式。
- 许可证全文：<https://www.gnu.org/licenses/gpl-3.0.txt>
- FFmpeg 源码：<https://ffmpeg.org/download.html>
- 预编译二进制来源：<https://github.com/imageio/imageio-ffmpeg>

### Python 与 PyInstaller 引导器

打包产物内含 CPython 运行时（PSF License）与 PyInstaller 引导器（GPLv2-or-later，附允许打包闭源产物的特别例外）。这两者的许可均允许以猫工坊当前的授权方式分发。

## 三、前端资源

| 组件 | 许可证 | 用途 | 署名要求 |
| --- | --- | --- | --- |
| mermaid（`static/mermaid.min.js`） | MIT | 流程图与图表渲染 | 保留版权声明 |
| highlight.js（`static/highlight.min.js`） | BSD-3-Clause | 代码高亮 | 保留版权声明 |
| Twemoji（`static/twemoji-subset.woff2`） | 图形 CC-BY 4.0，代码 MIT | Emoji 字形 | **必须署名**，详见 [static/LICENSE-Twemoji.md](static/LICENSE-Twemoji.md) |

Twemoji 图形采用 CC-BY 4.0，公开分发猫工坊或其衍生作品时，须保留对 Twitter/X 与 Twemoji 贡献者的署名。项目内已随附署名文件，请勿删除。

## 四、附随资料

- ComfyUI 工作流模板（`sources/comfy_templates/*.json`）为项目自建配置，随猫工坊一同以 AGPL-3.0 发布；其中涉及的第三方节点与模型由其各自许可约束。

## 五、如何更新本文件

新增依赖或更换组件时，必须同步更新本文件：补充组件名、版本、许可证与必要的署名说明；若引入 GPL/AGPL 等强 copyleft 组件，还需评估其与 AGPL-3.0 的兼容性以及对商业许可的影响。