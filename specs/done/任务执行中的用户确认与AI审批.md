# 任务执行中的用户确认与 AI 审批

## 一、背景与目标

任务模式下，模型执行子任务时可能产生需要用户确认的问题（是否继续、选 A 还是 B、
其他补充信息）。当前实现把反问视为无进展：动作任务重试两次后判失败，答复任务可能把
反问误收编为结果；用户不在座位时任务无法继续。

本特性不禁止模型提问，而是把提问变成**结构化确认流程**：

1. 模型需要用户决定时，通过 `ask_user` 工具提交结构化问题；
2. 服务端把问题归类为「是否类 / 选择类 / 其他类」，生成精简标题与选项；
3. 聊天窗口展示问题卡片与选项按钮，用户可点选，也可在输入框输入其他答复；
4. 新增「人工审批 / AI 审批」胶囊开关，按会话持久化；
5. 人工审批：任务进入 `waiting_for_user`，等用户选择后从当前任务继续；
6. AI 审批：由 AI 代表用户选择，避免任务因询问阻塞；但涉及安全、破坏性操作、
   高成本或严重关键决策的问题，必须阻塞等待人工确认，AI 不得代答。

## 二、术语与状态

### 2.1 问题类型

| `question_type` | 含义 | 选项生成 |
| --- | --- | --- |
| `yes_no` | 是否继续 / 是否执行 | 固定「是」「否」 |
| `choice` | 在 2-6 个方案中选择 | 模型给出的选项，服务端去重、编号 |
| `open` | 需要补充文本、无法枚举 | 无选项，只允许自由文本 |

### 2.2 运行状态

任务运行新增状态：

```text
running -> waiting_for_user -> running -> completed
```

- `waiting_for_user`：存在未回答的确认问题，整个运行暂停，后续任务不启动；
- 任务本身保持 `in_progress`，不标 `failed`；
- 等待期间不自动发送消息队列；
- 用户回答后从当前任务继续，已完成任务不重复执行。

### 2.3 待确认数据结构

白板新增：

```json
{
  "status": "waiting_for_user",
  "pending_input": {
    "step_id": "s2",
    "question_type": "yes_no",
    "title": "是否继续生成第二张图？",
    "summary": "任务 2 需要确认是否继续",
    "options": [
      {"id": "yes", "label": "是"},
      {"id": "no", "label": "否"}
    ],
    "allow_free_text": true,
    "risk": "normal",
    "risk_reason": "",
    "source": "tool",
    "asked_at": 1790000000000,
    "approval_mode": "manual",
    "ai_decision": null
  },
  "resume_cursor": {
    "pass_index": 3,
    "current_step_id": "s2",
    "no_progress_count": 0
  }
}
```

AI 代答后记录：

```json
{
  "ai_decision": {
    "option_id": "yes",
    "answer": "继续",
    "reason": "原请求要求生成两张图，继续符合用户意图",
    "decided_at": 1790000001000
  }
}
```

## 三、问题接入与分类

### 3.1 唯一提问工具 `ask_user`

仅在 `task_run` 模式注册：

```text
ask_user(
  question_type: "yes_no" | "choice" | "open",
  question: str,
  options: list[str] = [],
  allow_free_text: bool = true
) -> str
```

服务端校验：

1. `question` 非空，长度上限 200 字；超出截断并保留完整内容到 `summary`；
2. `yes_no`：选项固定为「是 / 否」，忽略模型传入选项；
3. `choice`：必须 2-6 个非空选项，去重后编号 `a/b/c...`；
4. `open`：忽略选项，`allow_free_text` 强制为 true；
5. 一次只允许一个待确认问题；已有 `pending_input` 时再次调用返回错误；
6. `ask_user` 不是写工具，不计入任务证据，也不交付最终答案。

### 3.2 自由文本反问兜底

若模型未调用 `ask_user`，但一个 pass 以非空候选文本结束且命中反问特征，服务端将其
转为待确认问题，避免判失败或假完成：

- `yes_no`：包含「是否继续 / 要不要 / 是否需要 / 是否执行」等；
- `choice`：出现「A 还是 B / 选 A 或 B / 方案一 / 方案二」等可解析选项；
- 其他：`open`，保留原问题文本；
- 兜底只做保守识别，无法归类时按 `open` 处理；
- 命中后进入与 `ask_user` 相同的等待流程。

### 3.3 问题精简

呈现给用户前统一生成：

- `title`：不超过 40 字，保留核心决策点；
- `summary`：保留模型原问题的完整语义，最多 200 字；
- 选项标签不超过 20 字，重复项去重；
- 不把模型的过程性解释、工具轨迹、代码块放进问题卡片。

## 四、前端呈现与交互

### 4.1 问题卡片

在聊天窗口中以助手侧卡片展示：

```text
┌────────────────────────────────────┐
│ 需要你确认                          │
│ 是否继续生成第二张图？              │
│ [ 是 ]  [ 否 ]                     │
│ 也可以直接在下方输入其他答复         │
└────────────────────────────────────┘
```

规则：

- `yes_no` 显示「是 / 否」按钮；`choice` 按选项顺序显示按钮；`open` 只显示自由输入提示；
- 按钮提供 `aria-label`，键盘可操作；
- 点击选项后卡片立即置灰，显示「已选择：X」，随后恢复执行；
- 自由文本答复通过输入框发送，作为该问题的回答，不创建新的任务运行；
- 用户回答后，问题卡片保留为历史记录，不再可点；
- 等待期间输入框占位提示改为「输入答复后发送，继续当前任务」；
- 任务面板摘要显示「等待用户确认」，并保留当前任务为执行中。

### 4.2 审批方式胶囊与弹出菜单

输入区底行新增胶囊按钮，位于「联网搜索」之前，显示当前审批方式：

```text
[盾牌图标] 手动审批  ⌄
```

- 点击胶囊弹出向上展开的菜单，菜单只提供两项：
  - **手动审批**：重要操作由你确认；
  - **自动审批**：由 AI 审核，必要时再询问你；
- 菜单不显示额外标题、「如何批准 Agent 的操作？」或「了解更多」等说明入口，只保留
  两个审批选项；
- 当前项右侧显示勾选标记；点击任一项立即切换并关闭菜单；
- 菜单字体与图标大小和左侧「＋」号弹出菜单保持一致：主文案 13px 常规字重（不使用粗体）、
  灰色说明 12px、图标 14px，菜单宽度约 232px，内边距与行距同步收紧；
- 胶囊文案与菜单勾选同步为「手动审批 / 自动审批」，按钮带 `aria-haspopup` 与
  `aria-expanded`，支持点击外部或按 Esc 关闭；
- 按会话持久化到 `ui_prefs.approvalMode`，默认 `manual`（手动审批）；
- 切换会话恢复该会话自己的审批方式；
- 运行中可切换，但只影响之后产生的问题；已在等待的问题保持原审批方式；
- 等待中的问题卡片提供「让 AI 代答」按钮，用户可手动把当前问题交给 AI 决策。

## 五、人工审批流程

1. 产生待确认问题后，运行置为 `waiting_for_user`，白板落盘；
2. 当前 pass 结束，执行权释放，SSE 以 `done` 收尾，携带
   `task_run_status=waiting_for_user` 与问题卡事件；
3. 等待期间不启动后续任务，不自动发送队列；
4. 用户点击选项或在输入框输入答复；
5. 服务端校验回答属于当前待确认问题，恢复运行：
   - 注入「用户回答 + 当前任务 + 白板」到下一 pass；
   - 从当前任务继续，已完成任务不重跑；
6. 若用户一直不回答，运行保持等待，不超时判失败。

## 六、AI 审批流程

### 6.1 触发条件

仅在 `approvalMode=ai` 且产生待确认问题时触发。

### 6.2 决策步骤

1. **规则预筛**：对问题文本、任务指令、目标做关键词与领域检查，得到
   `risk=normal|sensitive|critical`；
2. **模型裁决**：需要时用同一模型做一次结构化裁决，只输出 JSON：
   `{risk, option_id, answer, reason}`；
3. **执行**：
   - `risk=normal`：采用 AI 选择，记录 `ai_decision`，立即恢复任务；
   - `risk=sensitive`：优先选择保守、可逆、与原始请求一致的选项；记录理由；
   - `risk=critical`：AI 不得代答，运行进入 `waiting_for_user`，卡片标记
     「需人工确认」并展示风险原因；
4. AI 选择必须是已有选项之一，或自由文本；无法给出安全选择时转人工等待。

### 6.3 AI 不得代答的关键问题

以下任一命中即 `critical`，必须人工确认：

- 删除、覆盖已有数据，或不可撤销的文件/目录操作；
- 执行可能破坏系统、网络、权限或安全设置的命令；
- 处理账号、密码、密钥、令牌、隐私数据；
- 付款、购买、充值、订阅等涉及金钱的决定；
- 对外发送消息、发布、部署、提交等不可撤回的对外动作；
- 法律、医疗、财务等高风险专业决策；
- 明显超出用户原始请求范围的扩权行为；
- 高成本且明显超出用户原始请求范围的生成/调用（不单独配置成本阈值）。

AI 不得以「用户不在」为由自行批准上述操作。

## 七、任务循环与持久化

### 7.1 与监督循环的集成

- `ask_user` 被调用后，当前 pass 立即关闭，不再接受其他业务工具调用；
- 控制器把问题写入 `pending_input`，`no_progress_count` 保持不变；
- 人工模式：`_stream_task_run` 直接以 `waiting_for_user` 收尾；
- AI 模式：先执行 AI 裁决；normal/sensitive 则清空 `pending_input` 并继续循环；
  critical 则进入等待；
- 恢复时复用同一白板与 `resume_cursor`，不重新建板、不重跑已完成任务。

### 7.2 持久化

- 白板 schema 升版，保存 `pending_input`、`approval_mode`、`resume_cursor`、
  `ai_decision`；
- 运行进入等待、AI 裁决、恢复后都原子落盘并递增 `revision`；
- 应用重启后 `GET /api/tasks/active` 仍能返回等待中的运行与问题；
- 会话删除时随 `SessionFiles/<sid>` 一并清理。

## 八、接口与事件

| 接口/事件 | 说明 |
| --- | --- |
| `POST /api/tasks/runs/{run_id}/answer` | 提交选项或自由文本，返回 SSE 继续执行 |
| `task_run_snapshot` | `pending_input` 随快照下发 |
| `task_question` | 新问题产生，携带问题卡片数据 |
| `task_question_resolved` | 问题已由用户或 AI 回答，携带选择与来源 |
| `done.task_run_status` | 新增 `waiting_for_user` |

`answer` 请求体：

```json
{"session_id": "...", "option_id": "yes", "text": ""}
```

校验：

- 运行必须为 `waiting_for_user`，否则 409；
- `option_id` 必须属于当前问题选项；`open` 类型必须提供非空 `text`；
- 重复提交同一问题返回 409 或幂等忽略；
- 跨会话返回 404；
- 取得该会话执行权后才能恢复。

## 九、非目标

- 不做离线后台自动继续执行；等待就是等待用户回来；
- 不把 AI 审批用于工具权限审批；本特性只处理任务执行中的澄清问题；
- 不允许 AI 代答安全关键与不可逆决策；
- 不新增第二套消息队列；等待期间沿用现有队列暂停语义；
- 不做多 Agent 并行或问题广播。

## 十、涉及文件

| 文件 | 改动 |
| --- | --- |
| `sources/tasks/question.py` | 问题分类、精简、选项生成与校验 |
| `sources/tasks/approval.py` | 风险预筛、AI 裁决与安全边界 |
| `sources/tasks/controller.py` | `pending_input`、等待/恢复、`ask_user` 工具 |
| `sources/tasks/board.py` | 白板 schema 升版、等待状态与恢复游标 |
| `sources/agents/react_agent.py` | 注册 `ask_user`、等待中断与恢复续跑 |
| `sources/webui/api_tasks.py` | `answer` 接口 |
| `sources/webui/api_ask.py` | 执行权与等待收尾 |
| `sources/webui/uiprefs.py` | `approvalMode` 默认值与校验 |
| `sources/core/prompts.py` | `ask_user` 使用规则与审批模式说明 |
| `static/index.html` | 审批模式胶囊、问题卡片容器 |
| `static/app.css` | 问题卡片、选项按钮、等待状态样式 |
| `static/app-core.js` | 问题事件、回答发送、审批模式切换 |
| `static/task-board.js` | 等待状态、问题卡片与恢复交互 |
| `static/sessions.js` | 切换会话恢复审批模式 |
| `test_cases/tasks/` | 分类、审批、等待与恢复单元测试 |
| `test_cases/e2e/test_task_question_chain.py` | 人工/AI 审批端到端 |
| `ST/ST测试清单-任务确认与AI审批.md` | 浏览器手工用例 |

## 十一、验收标准

- AC-1：模型调用 `ask_user` 后，聊天窗口出现问题卡片，包含精简问题与对应选项按钮。
- AC-2：`yes_no`、`choice`、`open` 三类问题分别正确渲染；用户可点选，也可输入自由文本。
- AC-3：人工审批下，运行进入 `waiting_for_user`，当前任务不标失败，反问不写入结果。
- AC-4：用户选择后从当前任务继续，已完成任务不重复执行，后续任务继续调度。
- AC-5：AI 审批下，普通问题由 AI 选择并立即继续，白板记录选择理由。
- AC-6：AI 审批遇到删除数据、密钥、付款、对外发布等关键问题时，不代答，
  运行进入 `waiting_for_user` 并标记「需人工确认」。
- AC-7：等待期间消息队列不自动发送；恢复并完成后再按既有规则续发。
- AC-8：应用刷新或重启后，等待中的问题仍可查询并恢复；回答后继续原任务。
- AC-9：重复回答、跨会话回答返回 409/404，不产生重复执行。
- AC-10：审批方式按会话持久化，切换会话恢复各自方式。
- AC-11：新增自动化测试覆盖上述行为，相关模块与全量测试通过。
- AC-12：审批胶囊位于「联网搜索」之前；点击弹出菜单，菜单只含「手动审批」「自动审批」
  两项并勾选当前项，选择后胶囊文案同步更新，不显示标题或「了解更多」等多余内容。
  菜单排版与左侧「＋」号弹出菜单一致：字号 13px/12px、常规字重、图标 14px，不使用粗体。

## 十二、测试映射建议

| 测试文件 | 覆盖 |
| --- | --- |
| `test_cases/tasks/test_task_question.py` | AC-1 至 AC-4：问题归类、精简、选项与答复校验 |
| `test_cases/tasks/test_task_approval.py` | AC-5、AC-6：风险预筛与 AI 代答边界 |
| `test_cases/tasks/test_task_controller.py` | 等待/恢复、无重复执行、AI 裁决落盘 |
| `test_cases/tasks/test_task_board.py` | 白板升版、等待字段、旧版迁移 |
| `test_cases/webui/test_api_tasks.py` | AC-7 至 AC-9：答复接口校验与执行权 |
| `test_cases/webui/test_task_question_ui.py` | AC-1、AC-2、AC-10：胶囊、卡片、等待态 |
| `test_cases/webui/test_uiprefs.py` | AC-10：审批模式按会话持久化 |
| `test_cases/agents/test_agent_task_run.py` | 人工等待、AI 代答继续、关键问题阻塞 |
| `test_cases/e2e/test_task_question_chain.py` | AC-1 至 AC-10 端到端 |
| `ST/ST测试清单-任务确认与AI审批.md` | 真实浏览器人工/AI 审批场景 |

## 十三、已确认决策

1. 审批模式按会话保存（`ui_prefs.approvalMode`），默认人工审批。
2. `open` 类型且 AI 无法给出安全默认值时，转人工等待。
3. 等待中的问题卡片提供「让 AI 代答」按钮，允许用户临时把当前问题交给 AI。
4. 不为高成本生成单独增加风险阈值配置；是否关键按动作是否可逆、是否越权、
   是否属于安全/资金/隐私等固定规则判断。
