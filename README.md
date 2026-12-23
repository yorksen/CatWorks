# 猫工坊（CatWorks）

本地运行的 AI 创作与知识工作台。文档解析、知识库检索、Agent 任务执行、图像与视频生成、语音阅读都在本机完成；模型调用使用你自己的 API Key，用户数据只保存在本机 `Workspace/` 目录。

作者：**yorksen, yangsu, 不屑猫**
更新日期：2026-12-23

---

## 主要能力

- **知识库**：Word / PDF / Markdown / TXT 解析为结构化文本，中文分词 + BM25 + 向量混合检索。
- **Agent 任务**：任务拆分、顺序执行、工具调用、结构化确认与恢复。
- **创作**：图像生成、视频生成、MTV 音乐短片、视频编辑与超分。
- **阅读**：文档与聊天内容的多引擎语音朗读。
- **会话**：本地持久化、导入导出、长期记忆、历史对话压缩。
- **桌面端**：macOS（WKWebView）与 Windows（WebView2）双平台打包。

### 1. 视频生成

一句话描述需求，Agent 自动拆成分段并逐段出片：

![视频生成：按分段清单续写第二段并内嵌播放](assets/readme/video-generation.png)

- 按资产中的「分段清单」（如 `segments.json`）逐段生成，每段独立成片；支持「接着生成第二段视频」这类续写指令，只补当前缺失的段落。
- 生成前自动读取分段清单与对应的配音音频（如 `seg_002.wav`）作为依据，配合参考图控制画面一致性。
- 成品直接内嵌在对话中播放，并标注时长、分辨率、画面比例与文件大小（例如 8.71 秒 / 480P / 16:9 / 2.8 MB），可一键下载。
- 相邻片段可继续拼接为完整成片，分段生成与整片合并走同一套资产流程。

### 2. 图片生成

一句话出图，结果直接回到对话里：

![图片生成：一句话文生图并直接回贴到对话](assets/readme/image-generation.png)

- 文生图：例如输入「生成一张橘白猫趴在窗户边晒太阳的图片」，Agent 调用文生图工具后把成品贴进回答，无需离开当前会话。
- 除文生图外也支持图像编辑与参考图生成，可基于已有角色、场景资产继续产出，保持同一套视觉设定。
- 生成结果自动归档到资产目录（如 `images/`、`角色/`、`场景/`），可直接作为后续视频生成、图文撰写的素材复用。

### 3. 图文文章生成

一句话出稿，自动查资料、配真图、成文并存档：

![图文文章生成：一句话生成图文并茂的百科文档](assets/readme/article-generation.png)

- 示例：输入「写一篇百科文档，介绍一下黑壳虾，包含它从卵到成虾的各个阶段的介绍，图文并茂包含真实的图片」，Agent 会先拆出任务清单，再逐步联网检索资料、按主题搜索真实配图，最后成文。
- 配图会被转存到资产目录（如 `images/`）并在文档中引用本地副本，不依赖外部图片链接，文档离线也能正常显示。
- 产出结构化的 Markdown 文档（如 `黑壳虾百科.md`），含引言、分节要点与图片说明；生成后可直接在右侧编辑器中修改、缩放查看或交给 AI 继续改写。
- 全过程按任务清单逐步执行并回显每一步，完成后汇总「全部任务已完成」，便于核对检索、配图与写作是否都落地。

### 4. 图表绘制

一句话即可完成软件模块概要设计并绘制 UML 类图：

![图表绘制：一句话完成策略模式持久层设计与 UML 类图](assets/readme/diagram-generation.png)

- 示例：输入「利用策略模式设计一个持久层，绘制 UML 类图并介绍每个类的作用，注意沿用简要模型通过 PersistenceLayer 类对外提供存储、删除、恢复和恢复全部的能力，内部用策略模式屏蔽 SQLite 与 Redis 的差异」，Agent 会先给出模块概要设计，再用 Mermaid 渲染出类图。
- 支持类图、流程图、时序图等 Mermaid 图形；图可在对话中放大、缩小、恢复查看，也可切到编辑模式直接修改源码。
- 同一轮会把完整设计写成 Markdown 文档（含各类职责说明）写入资产目录，之后可继续编辑或作为其他文档的素材引用。

## 系统要求

- Python 3.11（开发环境为 3.11.9）
- macOS 12 及以上，或 Windows 10/11（需 Microsoft Edge WebView2 运行时）
- 一个可用的模型服务 API Key（默认阿里百炼 / DashScope，也支持 OpenAI 兼容的自定义 endpoint）

## 从源码运行

依赖一律安装到项目内的虚拟环境，不要使用系统全局 Python。

macOS：

```bash
python3 -m venv venv
./venv/bin/python -m pip install -r requirements.txt
./run.sh start          # 默认端口 50051，可用 --port 指定
```

Windows（PowerShell）：

```powershell
python -m venv venv-win
& ".\venv-win\Scripts\python.exe" -m pip install -r requirements.txt -r requirements_win.txt
.\run.ps1 start
```

首次启动会在用户主目录下创建 `Workspace/`，其中 `config.json` 保存你的 API Key 与本地配置，`sessions/` 保存会话数据。该目录不随仓库分发，也不应提交到版本库。

## 打包

```bash
./build_mac.sh build    # 产物：dist/猫工坊.app
bash build_win.sh build # 产物：dist/猫工坊/猫工坊.exe（在 Git Bash 中执行）
```

打包脚本会先做语法检查、关闭运行中的实例、清理旧产物，再用 PyInstaller 重新构建。

### macOS 未签名产物的启动方式

`dist/猫工坊.app` 只做了 ad-hoc 签名（`codesign --sign -`），没有 Apple Developer ID 签名，也没有经过公证（notarization）。因此当这个 app 带有隔离属性（`com.apple.quarantine`）时——例如从浏览器、微信、AirDrop 下载或解压得到——双击会被系统拦下，提示「无法打开，因为 Apple 无法验证此 App」。

在终端执行一次下面两条命令即可绕过：

```bash
xattr -cr "dist/猫工坊.app"      # 递归清除隔离属性
open "dist/猫工坊.app"           # 正常启动
```

`xattr -cr` 会递归移除该 app 的全部扩展属性，其中最关键的正是 `com.apple.quarantine`。清除之后再双击、或用 Launchpad 打开都不会再被拦截，且只需执行一次。

两点补充：

- **本机自己构建的产物通常不带隔离属性**，只有经过网络传输、打包成 zip/dmg 再解压的方式拿到时才需要这一步。
- 如果清除后仍被拦截，可到「系统设置 → 隐私与安全性」页面底部点击「仍要打开」，或在 Finder 中按住 Control 点击 app 选择「打开」。macOS 15 起右键打开不再绕过校验，「隐私与安全性」里的放行是系统提供的正式路径。

要彻底免掉这一步，需要 Apple Developer Program 账号（每年 99 美元），用 Developer ID 证书签名并提交公证，具体流程不在本文档范围内。

## 目录结构

| 目录 | 用途 |
| --- | --- |
| `sources/` | 全部源代码，按模块分子目录 |
| `specs/` | 功能规格文档，按状态分目录 |
| `test_cases/` | 测试用例，按模块分类，端到端用例在 `e2e/` |
| `ST/` | 系统测试用例与测试清单 |
| `static/` | 前端静态资源 |

## 许可与商业授权

猫工坊采用**双许可**：

- **开源许可**：GNU Affero 通用公共许可证第 3 版（AGPL-3.0），全文见 [LICENSE](LICENSE)。
  个人使用、学习研究，以及任何遵守 AGPL-3.0 的使用，全部免费。
- **商业许可**：需要闭源集成、免除 AGPL 义务、白标发行，或需要合同、发票与支持保障的企业，可购买商业授权，详见 [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md)。

准确的说法是：**个人与符合 AGPL-3.0 的使用免费；需要闭源使用或免除 AGPL 义务时，需取得商业授权。** AGPL-3.0 本身不限制商业使用，任何遵守它的主体都有权免费使用。

如果你计划分发修改版，或把猫工坊作为网络服务提供给外部用户，请先阅读 AGPL-3.0 第 13 条，确认自己需要履行的开源义务范围。

## 第三方组件

随包分发或运行时依赖的第三方组件各有其许可，署名与合规要求在 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) 中列明。请注意其中两项：

- 内置的 FFmpeg 二进制是 GPL 构建，分发安装包时需附 GPLv3 文本与源码获取方式。
- Twemoji 图形为 CC-BY 4.0，分发时须保留署名（见 `static/LICENSE-Twemoji.md`）。

## 参与贡献

欢迎提交 Issue 与 Pull Request。由于项目采用双许可模式，提交代码前需要签署 [CLA.md](CLA.md)，以便著作权人能够在 AGPL-3.0 与商业许可两种方式下分发你的贡献。

## 联系

- 作者：yorksen, yangsu, 不屑猫
- 商业授权与一般咨询：yorksen@sina.com