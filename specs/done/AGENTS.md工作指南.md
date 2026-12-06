# AGENTS.md 工作指南

## 一、背景与调研

### 1. 其他 Agent 对 AGENTS.md 的支持方式

| 产品 / 标准 | 读取文件 | 加载方式 | 作用域 |
| --- | --- | --- | --- |
| AGENTS.md 标准（agents.md） | 仓库根目录 `AGENTS.md` | 自动读取，无需用户 @ 引用 | 支持 monorepo 嵌套，越靠近当前文件的 `AGENTS.md` 优先级越高 |
| OpenAI Codex | `~/.codex/AGENTS.md`、项目根及各层目录 `AGENTS.md` | 沿目录树构建指令链，合并进 `instructions`（system/developer 级指令） | 用户级 + 项目级 + 子目录级 |
| Claude Code | `CLAUDE.md`（新版本在无 `CLAUDE.md` 时读取 `AGENTS.md`） | 官方文档明确：**不修改 system prompt，而是作为 project context 注入对话**；会话启动时加载 | 项目根 + 子目录 |
| Cursor | `.cursor/rules/*.mdc`、User Rules | 注入 agent 的 system prompt | 用户级 + 项目级 |
| Cline | `.clinerules` | 追加到 system prompt | 项目级 |
| GitHub Copilot | `.github/copilot-instructions.md` 等 | 作为自定义指令注入 | 仓库级 |

调研结论：

1. 主流 Agent 的共同做法是「自动发现文件 → 在请求/会话开始时把内容注入上下文 → 模型当作长期工作约定遵守」，不需要用户在每条消息里手动引用。
2. 注入位置并不统一：Codex/Cursor/Cline 走 system/developer 指令，Claude Code 则明确把 `CLAUDE.md` 作为 conversation 中的 project context 注入，而不是改 system prompt。
3. 文件作用域普遍按「离当前工作目录最近的 AGENTS.md 优先」，本项目没有代码仓库概念，只有会话资产目录，因此只取资产目录根目录这一份。

### 2. 本项目采用「当前请求的 user 消息前置上下文」方案

**结论：AGENTS.md 内容作为当前请求 user 消息最前面的一个工作指南区块注入，不放 system，也不放 assistant。**

理由：

1. **与现有 system 约束和 agent 缓存冲突最小**：项目硬约束要求 system 消息只能出现在消息列表最开头；而 `react_agent` 的 agent 按 `(web_search, mode, level, extra_body)` 全局缓存，system prompt 在 agent 构建时一次性生成。若把每个会话的 AGENTS.md 塞进 system prompt，必须把会话/文件内容纳入缓存键（缓存数量随会话数膨胀），或每次请求重建 agent（失去缓存意义，长提示词预处理更慢）。
2. **符合 Claude Code 的官方实践**：官方文档明确 `CLAUDE.md` 不改变 system prompt，而是作为 project context 注入对话；本项目采用同类的「对话内项目上下文」语义。
3. **assistant 角色不可取**：把工作指南放进 assistant 消息，模型会把它当成自己此前已经说过的话，容易在回答中复述或在历史重放时被误认为真实回答；也会干扰现有的工具调用真实性校验与跨轮轨迹逻辑。
4. **与现有上下文机制一致**：当前已有 `build_pinned_context` / `_build_user_msg` 把用户指定文档放在当前 user 消息最前的做法；工作指南沿用同一位置，语义清晰（用户侧提供的长期约定）。
5. **不污染会话持久化**：注入块只进入本次下发给模型的消息，不写入 `sessions.json` 中的用户问题，也不会出现在前端下一轮传给后端的 `history` 里，避免每轮重复累积。

### 3. 本项目的能力边界

- 只检查**当前会话资产目录根目录**下名为 `AGENTS.md` 的普通文件，不递归子目录，不扫描项目源码目录。
- 不自动创建、不提供 AGENTS.md 编辑界面；文件由用户通过资产面板自行创建/上传。
- 不支持 Codex 式的多层 `AGENTS.md` 合并与优先级链。

## 二、功能描述

### 1. 设置项

- 位置：设置页「通用」页签，位于「系统提示词」卡片之后，作为独立的「工作指南」卡片存在（不嵌套在系统提示词卡片内），包含一个开关「开启 AGENTS.md」。
- 默认状态：关闭（配置默认值 `False`）。
- 开关文案与说明需明确：开启后每次发送消息时读取当前会话资产目录根目录下的 `AGENTS.md`；文件不存在时不附加、不报错。
- 配置字段：`agents_md_enabled`（布尔）。
- 保存语义：与现有设置一致，点击「应用」或「确定」后写入配置并立即生效；未保存关闭设置页则不生效。「恢复默认配置」将其恢复为关闭。
- 该开关只影响后续请求，不回溯修改已发送的历史消息。

### 2. 请求时读取

- 触发时机：每次通过聊天窗口发起新请求（`/api/ask/stream` 流式入口，以及兼容的 `/api/ask` 同步入口）时都重新检查，不使用跨请求缓存，保证用户修改 `AGENTS.md` 后下一条消息立即生效。
- 定位规则：
  - 仅在 `agents_md_enabled=True` 时执行检查。
  - 用会话 ID 取得该会话资产目录根路径（`_assets_root(sid)`）；无会话、无资产目录时跳过。
  - 目标文件固定为 `<资产目录根>/AGENTS.md`，必须是普通文件（`is_file()`）；路径解析后必须仍位于资产目录内（防符号链接越界）。
- 读取规则：
  - 以 UTF-8 读取，无法解码的字节以替换字符处理；去除 BOM 与首尾空白。
  - 内容为空或仅空白时视为未提供工作指南。
  - 完整读取并注入正文，不设置工作指南独立字符上限，不因文件过长截断，也不追加截断说明；应用层不得用 `MAX_TOTAL_CONTEXT` 等其它上下文预算裁剪工作指南。
- 异常降级：文件不存在、不是普通文件、权限/IO 异常、内容为空时一律静默跳过；不阻断问答、不弹错误提示；仅在服务端日志记录一行原因。

### 3. 注入方式

- 注入到**当次请求的 user 消息**；顺序为：

  ```
  [跨轮历史工具附注（如有，沿用现有规则，仍置于最前）]
  [检索模式指令（如启用）]
  工作指南区块（AGENTS.md）
  用户指定文档上下文（pinned_context，如有）
  用户本次问题 / 附件说明
  ```

  即工作指南位于「文档上下文 + 用户问题」之前；既有的检索模式指令与历史附注顺序不变。

- 工作指南区块格式（实现可微调措辞，但必须包含以下语义）：

  ```
  【工作指南 · AGENTS.md】
  以下是本会话资产目录根目录下的 AGENTS.md 内容，是本会话的长期工作约定。
  请在本次及后续回答中遵守；若与用户本次提问冲突，以用户本次提问为准。
  （AGENTS.md 正文）
  【工作指南结束】
  ```

- 只注入当前请求，不注入历史消息；`run_query` 与 `stream_query` 两条执行路径行为一致。
- 不改变既有 `pinned_context`、检索模式指令、跨轮 system 附注并入 user 消息的逻辑；不新增中途 system 消息。
- 不改变 agent 缓存键与缓存策略。

### 4. 气泡提示

- 流式入口在读到 AGENTS.md 后、任何思考/工具/回答事件之前，向 SSE 流发送新事件：

  ```json
  {"type": "work_guide", "path": "AGENTS.md", "truncated": false}
  ```

  - `path` 为相对**当前会话资产目录根**的路径；文件固定在根目录，因此即为 `AGENTS.md`。不得包含 `Workspace/Wiki/assets/...` 等完整路径信息。
- 前端在气泡内创建灰色小字提示，并**插入到气泡最前面**（`bubble.insertBefore(el, bubble.firstChild)`），保证位于深度思考、工具调用、回答等所有信息之前。
- 文案：`工作指南：<path>`（即 `工作指南：AGENTS.md`）；`title` 使用同一资产目录相对路径。新请求的 `truncated` 固定为 `false`，不因文件长度追加「（已截断）」。
- 样式：灰色（与现有 `msg-deep-thinking` 同色系）、小字号、单行可换行、可选中复制，不参与 Markdown 渲染。
- 持久化与重放：`work_guide` 事件随本轮 `turn_events` 写入会话；切换会话、刷新页面、重启应用后重放时仍显示在气泡最前。未附带工作指南的历史消息不显示该行。
- 同步 `/api/ask` 不产生气泡事件（无流式事件通道），只做内容注入；其返回结构不变。

### 5. 异常与降级汇总

| 场景 | 行为 |
| --- | --- |
| 开关关闭 | 不读取文件，不注入，不显示灰色提示 |
| 无会话 / 无资产目录 | 跳过，不影响问答 |
| AGENTS.md 不存在 | 跳过，不提示 |
| AGENTS.md 是目录 / 非普通文件 / 越出资产目录 | 跳过，日志记录 |
| 内容为空 | 跳过，不提示 |
| 读取异常（权限/IO/编码） | 不注入，不阻断问答，日志记录 |
| 内容超过历史字符预算 | 仍完整注入正文，不追加截断说明；灰色提示保持「工作指南：AGENTS.md」 |
| 本轮被停止 / 被强行插入 | 已发出的 `work_guide` 事件照常持久化，恢复会话仍可见；尚未读取即停止则无该事件 |

### 6. 非目标

- 不实现仓库级/嵌套 `AGENTS.md` 自动发现与优先级合并。
- 不自动生成 `AGENTS.md` 模板，不提供在线编辑、预览或校验。
- 不改变知识库、附件引用、`@文件` 等现有上下文机制。
- 不在每条历史消息中重复注入工作指南。
- 不按模型或 provider 做差异化处理。

## 三、验收标准

- AC-1 设置页「通用」页签存在独立的「工作指南」卡片（位于「系统提示词」卡片之后，不嵌套在系统提示词卡片内），卡片内有「开启 AGENTS.md」开关；默认关闭；保存后再次打开设置页保持勾选状态，重启应用后仍保持。
- AC-2 开关关闭时，即使当前会话资产目录根目录存在 `AGENTS.md`，请求消息中也不包含其内容，气泡内不显示「工作指南」灰色提示。
- AC-3 开关开启且资产目录根目录存在非空 `AGENTS.md` 时，每次发起新请求（流式与非流式入口）都会重新读取该文件当前内容，并注入当次 user 消息最前面。
- AC-4 注入内容不写入会话持久化的用户问题，不出现在下一轮前端传入的 `history` 中；同一问题连续多轮不会重复累积工作指南。
- AC-5 工作指南区块位于当次 user 消息的用户问题、附件上下文与文档上下文之前；既有检索模式指令、跨轮历史工具附注顺序不变，内容均完整保留；提示词中明确「与用户本次提问冲突时以用户提问为准」。
- AC-6 开关开启但 `AGENTS.md` 不存在、不是普通文件、内容为空或路径越出资产目录时：不注入、不报错、不弹提示，问答正常进行。
- AC-7 读取 `AGENTS.md` 发生权限/IO/编码异常时：不阻断问答，不注入，服务端日志有记录，前端无错误提示。
- AC-8 `AGENTS.md` 超过历史 12000 字符预算时，读取结果与当次 user 消息中的工作指南正文仍逐字完整（除既有 BOM/首尾空白清理），包含开头与末尾规则；不追加截断说明，`truncated=false`。测试：`test_work_guide_agents_md.py::test_load_work_guide_never_truncates`、`test_work_guide_block_never_adds_truncated_hint`。
- AC-9 流式请求附带 `AGENTS.md` 时，SSE 事件流包含 `work_guide` 事件，携带相对当前会话资产目录根的路径（根目录文件即为 `AGENTS.md`）；事件出现在本轮所有思考、工具调用、回答事件之前。
- AC-10 气泡内「工作指南：AGENTS.md」灰色小字位于所有工具调用、深度思考与回答信息之前；文案不得包含 `Workspace/Wiki/assets/...` 等完整路径信息；新请求不因文件长度显示截断标识。
- AC-11 会话恢复/重放：`work_guide` 事件随 `turn_events` 持久化，切换会话、刷新页面或重启后，气泡最前的灰色提示仍在；未附带工作指南的轮次不显示该提示。
- AC-12 本轮被手动停止或被强行插入时，已读取并发送的 `work_guide` 事件仍随会话持久化，恢复后可见。
- AC-13 不新增中途 system 消息，不改变 agent 缓存键；不同会话的 `AGENTS.md` 内容不会互相串用。
- AC-14 配置字段 `agents_md_enabled` 在默认配置、配置归一化、`GET /api/config`、`POST /api/config` 中一致；`POST` 未携带该字段时沿用旧值，显式传 `false` 时正确关闭。
- AC-15 每个 AC 至少对应一条测试用例，全量测试通过；同步更新本 Spec 与测试用例。

## 四、涉及文件

### 后端

- `sources/core/app_config.py`：`DEFAULTS` 新增 `agents_md_enabled: False`；配置归一化新增布尔处理（AC-14）。
- `sources/webui/api_config.py`：`GET /api/config` 返回 `agents_md_enabled`；`POST /api/config` 以部分更新语义保存（AC-14）。
- `sources/agents/react_agent.py`：
  - `load_work_guide(assets_root)`：校验开关、定位并完整读取 `<assets_root>/AGENTS.md`，返回未截断正文、资产目录相对路径（固定为 `AGENTS.md`）与固定为 `False` 的截断状态；异常静默降级（AC-3、AC-6、AC-7、AC-8）。
  - `_build_user_msg` / `_build_messages` 增加工作指南参数，把区块放在当前 user 消息最前（AC-5、AC-13）。
  - `_run_once` / `run_query` / `_stream_once` / `stream_query` 增加工作指南参数并透传（AC-3）。
- `sources/webui/api_ask.py`：
  - `/api/ask` 与 `/api/ask/stream` 在请求开始时读取工作指南并传入 agent（AC-3）。
  - 流式入口先把 `work_guide` 事件写入 `turn_events` 并下发给前端，再输出其它事件（AC-9、AC-11、AC-12）。

### 前端

- `static/index.html`：在系统提示词卡片之后新增独立的「工作指南」卡片与「开启 AGENTS.md」开关（AC-1）。
- `static/settings.js`：加载配置、恢复默认配置快照、保存 payload 增加 `agents_md_enabled`（AC-1、AC-14）。
- `static/app-core.js`：`applyStreamEvent` 新增 `work_guide` 分支，插入气泡最前；持久化重放复用同一分支（AC-10、AC-11）。
- `static/app.css`：新增 `.msg-work-guide` 灰色小字样式（AC-10）。

### 测试与 ST

- `test_cases/agents/test_work_guide_agents_md.py`（新增）：AC-2 至 AC-8、AC-13。
- `test_cases/webui/test_api_config.py`（补充）：AC-1、AC-14。
- `test_cases/webui/test_api_ask.py`（补充）：AC-3、AC-9、AC-11、AC-12。
- `test_cases/webui/test_work_guide_ui.py`（新增，静态结构断言）：AC-1、AC-10。
- `ST/ST测试清单-AGENTS.md工作指南.md`（新增）：覆盖开关、注入、气泡提示、会话恢复的手工系统测试清单。

### 测试用例映射

| AC | 对应测试 |
| --- | --- |
| AC-1 | `test_api_config.py`、`test_work_guide_ui.py`、ST 清单 |
| AC-2 | `test_work_guide_agents_md.py` |
| AC-3 | `test_work_guide_agents_md.py`、`test_api_ask.py` |
| AC-4 | `test_work_guide_agents_md.py` |
| AC-5 | `test_work_guide_agents_md.py` |
| AC-6 | `test_work_guide_agents_md.py` |
| AC-7 | `test_work_guide_agents_md.py` |
| AC-8 | `test_work_guide_agents_md.py` |
| AC-9 | `test_api_ask.py`、ST 清单 |
| AC-10 | `test_work_guide_ui.py`、ST 清单 |
| AC-11 | `test_api_ask.py`、ST 清单 |
| AC-12 | `test_api_ask.py` |
| AC-13 | `test_work_guide_agents_md.py` |
| AC-14 | `test_api_config.py` |
| AC-15 | 全量测试执行结果 |
