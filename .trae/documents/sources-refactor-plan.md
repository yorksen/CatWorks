# 猫工坊项目目录重构计划（特征测试法）

## Context

当前项目所有源码平铺于根目录（30 个 .py 文件），webui/ 作为唯一子目录也散落在根。模块间通过平铺 `import xxx` 互相引用，没有包级结构。随着功能扩展，根目录日益臃肿，不利于维护、阅读和打包管理。本次重构将代码迁入 `sources/` 并按业务域划分子目录，同步把测试收拢到 `test_cases/` 的子目录下，并统一日志到 `logs/`。采用"特征测试"（Characterization Test）方法：先为关键行为编写/补充测试锁定现状，再分步迁移，每步跑全量测试验证无回归。

## 推荐方案

### 1. sources/ 子目录划分

```
sources/
├── __init__.py
├── core/              # 基础设施：paths, app_config, app_core, prompts, prompt_enhancers, editor_state, parallel_utils
├── retrieval/         # 检索四件套：auto_retrieval, entity_retrieval, vector_retrieval, hybrid_retrieval
├── agents/            # Agent：react_agent, simple_agent
├── kb/                # 知识库 pipeline：pipeline, ingest_raw, extract_terms, link_terms, gen_index, build_index_db, build_vector_db
├── docproc/           # 文档处理：doc_to_md, word_to_md, md_to_word, md_parser, doc_rebuilder, doc_deleter
├── webui/             # 前端模块整体迁入
└── entry/             # 入口：launcher.py（打包主入口）、gui_main.py（开发运行入口）
```

构建脚本（launcher.spec / launcher_win.spec / build_*.sh / run.bat / run.sh / requirements*.txt）、前端资源（static/）、图标（app_icon.*）和数据目录（Workspace/）继续留在根目录。

### 2. import 迁移策略（推荐：sources 包绝对导入）

所有内部引用改为包绝对导入，例如：
- `from paths import BASE` → `from sources.core.paths import BASE`
- `import app_core` → `from sources.core import app_core`
- `from webui import uploads` → `from sources.webui import uploads`
- `import doc_deleter` → `from sources.docproc import doc_deleter`

webui 包内部现有的相对导入（`from .handler import ...`）保持不变。

理由：避免"sys.path 平铺注入"导致的模块单例身份分裂风险（editor_state 是全局单例，双重加载会直接破坏测试隔离和未保存拦截逻辑）；PyInstaller hiddenimports 仅需把模块名改为点分形式，无需额外路径注入；pytest conftest.py 只需锚定项目根一处即可。

### 3. paths.py 调整

paths.py 迁入 `sources/core/paths.py` 后，`__file__` 所在层级深了两级，因此源码运行时的根目录解析需从 `Path(__file__).resolve().parent`（项目根）改为 `Path(__file__).resolve().parents[2]`（`paths.py` → `core` → `sources` → 项目根）。打包运行分支（frozen）不受影响。

`_resolve_base()` 与 `_resolve_resource_dir()` 的源码分支统一使用 `PROJECT_ROOT` 常量（源码模式上溯两级），保证 `BASE == 项目根`、`STATIC_DIR == 项目根/static`、`static/` 仍在项目根。spec 的 `datas` 无需改动。

### 4. test_cases/ 重组

```
test_cases/
├── conftest.py
├── core/
│   ├── test_editor_state.py
│   ├── test_editor_save_all.py
│   └── test_paths_characterization.py       ← 新增特征测试
├── retrieval/
│   └── test_gui_main.py                     ← 从根目录迁入
├── agents/
│   ├── test_react_agent_tools.py
│   └── test_agent_copy_move.py
├── docproc/
│   ├── test_doc_deleter.py                  ← 从根目录迁入
│   └── test_pinned_context.py
├── kb/
│   └── test_pipeline_characterization.py    ← 新增特征测试
├── entry/
│   └── test_launcher_exit.py
└── webui/
    ├── test_editor_api.py
    ├── test_asset_copy.py
    └── test_session_files.py
```

conftest.py 的 `ROOT` 计算保持 `Path(__file__).resolve().parent.parent`（项目根），sys.path 插入项目根即可覆盖全部子目录用例。所有测试文件只做 import 行替换和位置移动，**不改任何断言语句**（特征测试法的纪律）。

### 5. logs/ 统一方案

本次重构采用最小改动：仅调整 run 脚本的日志重定向目标，不引入 Python logging FileHandler（避免打包版行为变化）。

- `run.bat`：`LOG_FILE` 从 `.gui_main.log` 改为 `logs\gui_main.log`，启动前 `mkdir` 该目录。
- `run.sh`：同理改为 `logs/gui_main.log`，启动前 `mkdir -p`。
- 根目录已有的 5 个 .log：`.gui_main.log`（空文件）直接删除；其余 4 个手动重定向的历史日志移入 `logs/` 保留观察。

### 6. 关键配置文件改动

| 文件 | 改动内容 |
|---|---|
| `launcher.spec` / `launcher_win.spec` | `Analysis(["launcher.py"])` → `Analysis(["sources/entry/launcher.py"])`；全部 hiddenimports 改为点分形式（如 `sources.core.paths`、`sources.webui.assets` 等）；datas 不变；`pathex=[os.getcwd()]` 不变。 |
| `run.bat` | `PY_SCRIPT` 改 `sources\entry\gui_main.py`；`LOG_FILE` 改 `logs\gui_main.log` 并预建目录。 |
| `run.sh` | `PY_SCRIPT` 改 `sources/entry/gui_main.py`；`LOG_FILE` 改 `logs/gui_main.log` 并 `mkdir -p`。 |
| `build_win.sh` / `build_mac.sh` | 语法检查 `compileall` 范围从根目录 `*.py` 改为递归 `sources/`。 |
| `test_cases/conftest.py` | fixture 中 `import editor_state` 改为 `from sources.core import editor_state`。 |

### 7. 分步执行顺序

全程遵循"每步改完即测、测绿才提交"的纪律。任何一步失败立即回滚该步。

**阶段 0 — 基线锁定**
1. 确认工作区干净（当前已提交提示词重构，干净）。
2. 跑全量现有测试：`venv\Scripts\python.exe -m pytest test_cases test_gui_main.py test_doc_deleter.py -q --tb=short`，记录通过数。
3. 导入冒烟：`venv\Scripts\python.exe -c "import gui_main, launcher; print(gui_main.APP_VERSION)"`。

**阶段 1 — 补充特征测试（迁移前写，锁定平铺布局行为）**
4. 新增 `test_paths_characterization.py`：锁定 `paths.BASE == 项目根`、`STATIC_DIR == 项目根/static`、WORKSPACE_SUBDIRS 内容。
5. 新增 `test_pipeline_characterization.py`：锁定 `pipeline.STEPS` 顺序与 `clean_wiki` 可调用。
6. 新增 `test_import_graph_characterization.py`：用 importlib 逐个 import 全部 30 个平铺模块名，得到模块清单（迁移后核对 hiddenimports 的依据）。
7. 复跑全量测试，确认新增测试通过 → commit。

**阶段 2 — 分步迁移（每步 = git mv 文件 + 全仓 import 重写 + spec 同步 + 全量测试 + commit）**
8. **步骤 A（core）**：移入 7 个模块；重写约 60 处引用；更新 spec hiddenimports。
9. **步骤 B（docproc）**：移入 6 个模块；重写引用；更新 spec。
10. **步骤 C（retrieval）**：移入 4 个模块；重写引用；更新 spec。
11. **步骤 D（agents）**：移入 2 个模块；重写引用；更新 spec。
12. **步骤 E（kb）**：移入 7 个模块；重写引用；更新 spec；同时把 `pipeline.py` 的 STEPS 表从文件名改为模块名，`run_step` 改为 `python -m sources.kb.<mod>` + `cwd=PROJECT_ROOT`，顺带修复用户主目录模式下子进程定位的既有缺陷。
13. **步骤 F（webui）**：`git mv webui sources/webui`；全仓 `from webui` / `import webui` 改为 `from sources.webui` / `import sources.webui`；webui 内部相对导入不动；更新 spec。
14. **步骤 G（entry + 脚本/日志）**：移入 launcher.py、gui_main.py；调整 launcher.py 的 `BASE_DIR` 上溯逻辑；更新 spec Analysis 入口；改 run.bat/run.sh 路径和 LOG_FILE；移入并调整 test_launcher_exit.py。

**阶段 3 — 全量回归与打包验证**
15. `venv\Scripts\python.exe -m pytest test_cases -q`，通过数与阶段 0 基线严格对齐。
16. 导入冒烟：`venv\Scripts\python.exe -c "from sources.entry import gui_main, launcher; print(gui_main.APP_VERSION)"`。
17. `run.bat start` → 浏览器访问首页 → `run.bat stop`，确认日志写入 `logs/gui_main.log`。
18. 打包验证（Windows）：`bash build_win.sh build`，启动产物确认窗口打开、设置页可渲染。
19. 清理：删除根目录与 sources 下残留 `__pycache__`；删除空日志；`.gitignore` 补 `.gui_main.pid`（现状未忽略）。

## 风险点

1. **模块单例身份分裂**：editor_state 是全局单例，严禁"包导入 + sys.path 平铺注入"混用。conftest.py 只插入项目根一处即可。
2. **hiddenimports 漏项**：打包后 console=False，缺模块只在功能触达时崩溃且无终端报错。通过阶段 1 的 import 清单与 spec 逐项核对来预防。
3. **paths.py 层级错算**：源码分支 `parents[2]` 必须精准对应 `sources/core/paths.py → core → sources → 项目根`；如有误算会导致 Workspace 定位错误。
4. **pipeline 子进程定位**：`python -m sources.kb.pipeline` 需 `cwd=PROJECT_ROOT`，否则模块查找失败。
5. **launcher.py 顶层副作用**：`os.chdir(BASE_DIR)` 在 import 时执行，源码模式下 BASE_DIR 必须指向项目根而非 `sources/entry/`。
6. **webui 对外的平铺引用**：webui 内文件也大量引用 `app_core`、`doc_deleter`、`pipeline` 等，每步全仓替换必须覆盖 webui/ 目录。
7. **jieba/faiss 隐式资源路径**：这些第三方包的 collect_all/collect_submodules 与项目模块解耦，不受影响。
8. **测试文件 basename 全局唯一**：现 test_cases 下无重名，pytest 无需 `__init__.py`；若今后新增同名测试需启用 importmode。

## 验证方式

- **单元/集成测试**：`venv\Scripts\python.exe -m pytest test_cases -q --tb=short`
- **导入冒烟**：`venv\Scripts\python.exe -c "from sources.entry import gui_main, launcher; print(gui_main.APP_VERSION)"`
- **运行时冒烟**：`run.bat start` → 浏览器访问 `http://localhost:50051/` → `run.bat stop`，确认日志写入 `logs/gui_main.log`
- **打包验证**：`bash build_win.sh build`，双击 `dist\猫工坊\猫工坊.exe` 启动，确认首页渲染
