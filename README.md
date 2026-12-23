# 猫工坊（MaoGongFang）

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