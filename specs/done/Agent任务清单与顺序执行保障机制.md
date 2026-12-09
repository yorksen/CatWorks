# Agent 任务清单与顺序执行保障机制

## 一、背景与目标

当前 ReAct 问答链路由模型自主决定是否继续调用工具。模型返回不带 `tool_calls` 的消息后，
系统就把它当作最终回答收尾。因此用户一次下发多个任务时，经常出现：

1. 只完成其中一部分，却直接总结结束；
2. 文字说“继续下一项”，实际没有继续调用工具；
3. 把“已计划”“已调用一次工具”当成整个任务完成；
4. 用户必须反复发送“继续”，否则本轮就停住。

本特性只解决一个核心问题：**用户一次下发的多个任务，必须被服务端监督着逐项执行到明确结果，
不能因为模型提前停止而漏项。** 任务分解、白板、顺序推进、结束门禁与逐项汇报均以服务端记录为准。

## 二、主流 Agent 白板机制调研

### 2.1 官方实现

| 产品/框架 | 官方机制 | 可借鉴点 | 不能单独解决的问题 |
| --- | --- | --- | --- |
| Claude Code 任务工具 | 当前默认提供 `TaskCreate` / `TaskGet` / `TaskList` / `TaskUpdate`，旧版为 `TodoWrite`。任务状态为 `pending`、`in_progress`、`completed`，可通过 `TaskUpdate` 设置 `deleted`；任务可依赖其他任务，未完成前在列表中显示为 blocked，协作者不会自行认领 blocked 任务。Claude 在 3 步以上、用户给出多任务清单、长操作或用户明确要求时建立任务。[1][2][5] | 固定任务清单、三态状态机、依赖阻塞、界面进度 | 任务状态由模型通过工具自述，服务端不据此强制完成 |
| Claude Agent SDK | `TodoWrite` 的任务生命周期为 `pending → in_progress → completed`；每项含 `content`、`status`、`activeForm`；应用从 `tool_use` 流读取并渲染进度。[1] | 三态、activeForm、实时 tool_use 事件 | 同上；工具是否被调用、何时结束仍由模型决定 |
| LangChain Deep Agents | `TodoListMiddleware` 提供 `write_todos(todos)`；每项 `{content, status}`；整表替换；每个模型回合最多调用一次；提示模型开始前置 `in_progress`、完成后立即置 `completed`、不要批量完成；并明确 `write_todos` 本身不交付答案。[3][4] | 工具 schema、整表替换、提示词规则、最终回答与白板分离 | Todo 状态存在 graph state，不持久化到业务会话，也不阻止模型提前结束 |

### 2.2 调研结论

1. **主流方案的核心是「计划进入上下文 + 工具更新状态 + 界面实时展示」。** Claude 与 LangChain 都要求模型在开始任务前把当前项置为 `in_progress`、完成后立即置 `completed`，并且不要批量完成。
2. **主流白板本身不保证完成。** 它依赖模型自觉；对于能力较弱或提前停止的模型，仍会出现漏项。本项目要补的正是服务端独立状态与结束门禁。
3. **采用与主流一致的 `write_todos` 交互。** 整表替换、三态、逐步推进；差异是任务由服务端预建，标题、顺序、依赖不可变，模型只更新状态、结果与错误。
4. **依赖阻塞语义参考 Claude 的任务列表。** 依赖未完成的项不可执行；本项目由服务端自动标 `blocked`，不引入多 Agent 认领与文件锁。
5. **`write_todos` 不交付最终答案。** 主流要求模型在最后一次 `write_todos` 之后另写最终文本；本项目为避免弱模型漏项，改由服务端按白板生成逐项汇总。

### 2.3 与当前代码的结合点

- 当前 `sources/agents/react_agent.py` 使用 `create_agent` + 单次 `astream_events`；
  任务模式只在 `stream_query` 外层增加有限循环，复用现有工具、事件流与停止信号，不另建 Agent 框架。
- 项目已使用 `langchain==1.4.3`，`create_agent` 支持 middleware，且自带 `TodoListMiddleware`；
  但它的 todos 只存在 graph state，不持久化到业务会话，也不提供结束门禁。因此只借鉴其
  `write_todos` schema 与提示词规则，白板、证据和门禁落在 `sources/tasks/`。
- 现有 `_stream_once` 的 `ok_domains` 是单 pass 局部变量；任务模式需提升到 run 级别跨 pass 保留，
  避免把前面真实写操作误判为“本轮未执行”。
- 现有 `_build_messages` 已把历史中的 `system` 附注并入相邻 `user`；内部续跑指令沿用同一方式，
  避免中途 `system` 导致本地模型聊天模板报错。
- 现有 `sources/webui/api_ask.py` 的 `_ASK_TURNS` 只按 `turn_id` 取消；新增按 `session_id`
  的进程内执行权，供普通发送、队列 `take`、强行插入共用。
- 前端已有 `#msgQueuePanel` 与 `msg_queue_collapsed` 偏好；任务视图在原容器内扩展，
  不新建第二套浮框。

## 三、功能描述

### 3.1 机制总览

```text
/api/ask/stream
→ TaskIntake（同一模型，结构化拆解）
→ direct：走原 ReAct 路径，不建白板
→ task_run：建任务白板
→ 循环：
    注入原始请求 + 白板 + 当前任务
    → 一个 ReAct pass（工具 + write_todos）
    → 当前任务有明确结果？是则推进下一项
    → 否则自动续跑当前项（连续 2 次无进展则记失败并继续其他独立项）
→ 全部任务都有终态
→ 服务端按白板生成逐项最终回答
→ done（携带 task_run_id / task_run_status）
```

关键不变量：

- 任意时刻最多一个任务处于 `in_progress`；
- 仍存在可执行的 `pending/in_progress` 任务时，不得发送最终 `finalize_answer`/`done`；
- 自动续跑由服务端触发，不需要用户再次输入；
- 任务是否完成由白板记录与真实工具证据决定，不由模型一句“已完成”决定。

### 3.2 TaskIntake：任何任务副作用之前先形成清单

`POST /api/ask/stream` 收到请求后，先使用当前会话配置的模型做一次轻量结构化接入，
再进入原 ReAct 执行。不得用关键词正则猜测任务数量。接入时携带**最近少量对话**，
仅用于理解「它们 / 这些 / 继续 / 依次」等指代，不作为任务来源；`source_spans` 仍必须
来自本次用户原文（最后一条用户消息）。

接入结果必须符合固定 schema：

| 字段 | 含义 |
| --- | --- |
| `mode` | `direct`：单一即时请求，不建白板；`task_run`：一个或多个需要跟踪的任务 |
| `direct_reason` | `direct` 的分类原因，仅用于诊断 |
| `tasks[]` | `task_run` 时的有序任务列表 |
| `title` | 简短任务标题（建议不超过 20 字） |
| `instruction` | 该任务的完整执行指令 |
| `source_spans[]` | 该任务对应的用户原文片段，必须是原文精确子串 |
| `expects` | `answer`：回答型任务；`action`：必须产生真实工具副作用的动作型任务 |
| `targets[]` | 动作任务需要触及的目标文件、产物路径或对象名称；可选 |
| `expected_writes` | 动作任务至少需要的成功写工具次数；可选，`targets` 非空时默认取其数量 |
| `depends_on[]` | 依赖的前置任务下标（0 起始，只能引用更早的任务）；无依赖表示独立任务 |

校验规则：

1. 用户一次交代多个可辨识任务时必须返回 `task_run`，不得以 `direct` 绕过；最后一条消息
   通过「它们 / 这些 / 继续 / 依次 / 逐个」等指代上文时，结合最近对话还原指代对象，
   能拆成多个动作就拆成多个任务，不得因为当前句缺少对象而退回 `direct` 或只建一个任务。
2. `source_spans` 必须是非空原文精确子串，不得编造用户没有交代的任务；`source_spans`
   取自本次用户原文（最后一条用户消息），短句指代时多个任务可重复使用该整句。模型漏填
   或留空时，服务端按固定规则从 `title`/`instruction` 与本次原文的最长公共片段回填
   （片段不足 3 个字符视为无原文依据）；带历史上下文的短句指代仍无法截取时，允许用
   本次整句原文作为锚点；无历史的普通请求与完全无关的任务仍判失败。
3. 明确编号、项目符号或等效清单的输入，服务端额外校验：每个清单项至少被一个任务覆盖；
   任务顺序与清单项顺序一致；一个清单项包含多个独立动作时拆成多个任务并共同映射该项。
4. 接入结果不得携带 `completed`、状态、历史成功声明或伪造工具证据；所有任务初始均为 `pending`。
5. schema 校验失败时允许同一模型修正一次。仍失败或接入调用异常、超时时，按保守降级处理：
   - 输入包含显式编号/项目符号清单，或无效结果中已出现 2 个以上任务 → 视为高风险多任务，
     向用户返回明确错误，本轮不得执行原始任务，不得产生写操作或付费调用；
   - 其他普通单请求 → 使用原始请求创建**单项 `task_run`** 兜底，仍进入监督循环；
     不得静默退回无白板的 `direct`。兜底单项任务的指令必须要求逐项完成原始请求中的全部要求，
     并在 `result` 中逐项说明，不能因为只有一个 step 就只完成其中一部分。兜底任务
     `targets` 为空、`expected_writes=1`，`expects` 按 `answer` 处理；若执行过程中产生了
     成功写工具证据，则完成时同时按 `action` 校验，模型声称的写操作仍受现有真实性校验约束。
6. `direct` 请求不创建白板、不发送任务事件、不改变原 ReAct 与事件协议。
7. 接入与执行使用同一模型配置，不引入第二模型。接入的 token 用量计入本轮 metadata。
8. `expects=action` 时，`targets` 若存在必须是非空字符串数组；`expected_writes` 若存在必须是
   正整数；未声明 `targets` 且未声明 `expected_writes` 时默认按 1 次成功写工具校验。
   `expects=answer` 忽略这两个字段。目标数量由 TaskIntake 结构化给出，服务端不用关键词或正则
   从指令文本猜测。
9. 用户提到的工具名（如 `write_todos`、`write_todo`、`create_file`）只是执行方式说明，
   不是动作目标：`targets` 中出现工具名（含去掉反引号/括号/「工具」后缀后为 snake_case
   标识符的值）时服务端将其过滤；过滤后没有真实目标时，任务按 `answer` 处理并清空
   `expected_writes`，避免因永远无法提供该「目标」的写证据而反复重试。
   生成文案、方案、总结、诗句等纯文本产出一律为 `answer`。

### 3.3 任务白板

白板是任务状态的唯一事实源，持久化在：

```text
Workspace/SessionFiles/<session_id>/tasks/<run_id>/run.json
```

`run.json` 结构：

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 数据结构版本 |
| `run_id` / `session_id` | 运行与所属会话 |
| `request` | 本次用户请求原文 |
| `status` | `running` / `waiting_for_user` / `completed` / `completed_with_errors` / `blocked` / `stopped` / `failed` |
| `revision` | 单调递增版本，每次状态变化先落盘再公布 |
| `current_step_id` | 当前 `in_progress` 任务；无则为 `null` |
| `no_progress_count` | 当前任务连续无进展的续跑次数 |
| `tasks[]` | 有序任务列表，字段见下 |
| `created_at` / `updated_at` | 创建与更新时间 |

每个任务至少包含：

```text
step_id, ordinal, title, instruction, expects, source_spans, targets,
expected_writes, depends_on, status, result, error, tool_evidence[], updated_at
```

`tool_evidence[]` 只记录当前任务内真实成功的写工具证据，每条至少包含工具名、能力域
（`file`/`image`/`video`/`media`）与可解析的目标路径/名称；由 Agent 层在工具执行结束时按既有
`_WRITE_TOOL_DOMAINS` 与失败判定写入，但排除只读检索类工具（至少 `search_images`）。
只读工具、其他任务和历史轮次的工具结果不得计入。

状态机：

```text
pending -> in_progress -> completed
              |
              v
            failed

pending -> blocked       # 所依赖任务失败，尚未执行
```

持久化要求：

- 使用同目录临时文件后原子替换 `run.json`，崩溃不得留下半个 JSON；
- 每次任务状态、结果或错误变化递增 `revision`；
- 白板损坏、版本不支持或结构不合法时，运行置为 `failed`，不得继续执行工具；
- 会话删除时随 `SessionFiles/<session_id>` 整体清理，不新增独立清理入口。

孤儿运行对账（防止退出后任务永远卡在「执行中」）：

- 进程（重新）启动时不存在仍在推进任务的 worker，因此任何 `status == running` 的 run
  都属于上一进程异常退出的残留，必须在启动时落为终态 `stopped`，其当前 `in_progress`
  任务标记为 `failed` 并写入原因（「应用退出或异常中断，任务未完成，请重新发起」），
  清除 `current_step_id`，使其不再被 `find_active_run` 当作活跃运行、也不会挡住本会话
  后续的新请求。对账失败不得阻断应用启动。
- `waiting_for_user` 是合法的等待用户暂停态，允许跨进程重启保留并在用户答复后续跑，
  对账不得改动它；已终态运行同样不动。
- 进程内兜底：任务执行生成器异常退出或被关闭时，若运行仍为 `running`，通过
  `finally` 落为上述终态，避免同一次启动内也产生残留。

### 3.4 唯一 Agent 工具：write_todos

新增通用工具 `write_todos(todos)`，与 Claude Code / LangChain Deep Agents 的白板工具保持相同
交互方式：一次提交完整任务列表，整表替换当前白板。

```text
todos: [
  {"step_id": "s1", "status": "completed", "result": "回答型任务为完整答案正文；动作型任务为完成摘要"},
  {"step_id": "s2", "status": "pending"},
  {"step_id": "s3", "status": "pending"}
]
```

说明：回答型任务的 `result` 就是最终交付内容本身，必须写完整答案正文（可含换行），
不能只写「已完成/已生成」这类摘要或复述任务要求；最终回答直接取自 `result`。

说明：`s1` 完成被接受后，服务端自动把下一项置为 `in_progress`，因此模型入参中下一项仍是
`pending`；工具只负责提交当前项结果，不负责切换当前项。

与主流实现的对应关系：

- 任务状态沿用 `pending/in_progress/completed`，失败使用 `failed`；
- 与 LangChain 一样整表替换，不提供逐项增量更新接口；
- 每个模型回合最多调用一次；现有 LLM 已设置 `parallel_tool_calls=False`，每回合最多一个工具调用；
- 主流提示模型“开始前置 `in_progress`、完成后立即置 `completed`、不要批量完成”；
  本项目由服务端自动把当前项置为 `in_progress`，模型只在完成时提交 `completed`；
- `write_todos` 只更新白板，不交付最终答案；最终回答由服务端按白板生成。

`write_todos` 只在 `task_run` 模式注册；`direct` 模式不注册该工具，保持原工具集不变。

服务端校验：

1. 必须一次提交完整任务列表，`step_id` 集合必须与白板完全一致；不能新增、删除任务，
   不能修改标题、顺序或依赖；注入模型的白板文本与【当前任务】必须显式标注 `step_id`
   （如 `1. [执行中] 标题（step_id: s1）`、`【当前任务】第 1 项（step_id: s1）`），
   否则模型会按序号猜 `"1"` 导致整表被拒、同一动作被重做；模型误用纯序号 `"1"` 时
   等价识别为 `"s1"`，未知 id 的报错需列出可用 `step_id`；
2. 只有当前 `in_progress` 任务可以变为 `completed` 或 `failed`；一次调用最多推进当前一项，
   禁止批量勾选多项，保证串行顺序与证据归属；
3. 未来任务只能保持 `pending`；当前任务不得回退为 `pending`；依赖失败导致的 `blocked`
   由服务端自动设置，模型不得自行填写；
4. `completed` 必须提供非空 `result`；`failed` 必须提供非空 `error`；
5. `expects=answer` 的任务变为 `completed` 时，`result` 必须是真实交付内容：若只是与
   `title` 完全相同、或与 `instruction` 高度相似（近似复述任务要求），拒绝更新并要求模型
   给出完整答案正文，避免任务显示完成但用户看不到答案；若 `result` 只是「已在上方给出」
   「见正文」这类指代摘要，而本 pass 正文有明显更完整的答案，则以正文覆盖 `result`；
6. `expects=action` 的任务变为 `completed` 时，按以下顺序校验：
   - 当前任务至少有一条真实成功的写工具结果（沿用既有 `_WRITE_TOOL_DOMAINS` 与失败判定，
     不新增第二套工具分类；但排除只读检索类工具，至少排除 `search_images`）；
   - 所有产生真实副作用的工具都必须登记为写域（如 `prepare_mtv_segments` 会切出音频片段与
     `segments.json`），只排序/校验或只读的工具（如 `sort_media`、`read_file`）不得登记；
   - 若声明 `targets[]`，每个 target 必须被至少一条成功写工具证据覆盖；路径匹配前统一
     路径分隔符并允许相对路径与绝对路径互为后缀；
   - 若声明 `expected_writes`，当前任务成功写工具证据数量不得少于该值；`targets` 非空时
     默认取其数量，因此需同时满足“每个 target 被覆盖”和“证据数量达标”；
   - 未声明两者时，默认至少 1 条成功写工具证据；
   - 模型摘要、计划文字或 `write_todos` 自身不能替代上述证据；
7. 校验失败时拒绝更新，白板保持不变，并把缺少的证据返回给模型；同一 pass 内若同一错误
   连续出现 3 次，说明模型已陷入无效重试，立即结束本轮：回答型任务若已有正文则收编为结果，
   其余情况将当前任务标记失败并继续后续独立任务，禁止继续以相同参数反复调用 `write_todos`；
8. `write_todos` 本身不是文件、图片、媒体等业务写操作证据，不得计入真实性账本；
9. 工具返回紧凑白板摘要与下一任务指令，供模型在同一轮内继续；它不是最终回答。

### 3.5 监督执行循环与结束门禁

`stream_query` 在 `task_run` 模式下由一个服务端循环驱动，每个 pass 仍复用现有 ReAct 工具：

1. 取第一个可执行的 `pending` 任务置为 `in_progress`，发送 `task_run_snapshot`；
2. 每个 pass 的消息包含：原始用户请求、完整任务清单、当前任务指令、当前任务已有工具结果；
   内部续跑指令并入 user 消息，不新增中途 `system` 消息，不写入用户气泡，不增加对话轮数。
   注入内容示例：

   ```text
   【任务白板】
   1. [已完成] 修改文件 —— 结果：……
   2. [执行中] 生成图片
   3. [待执行] 整理总结

   【当前任务】第 2 项：生成图片
   【指令】……
   【已有证据】……
   【规则】只处理当前任务；完成后调用 write_todos 更新状态；不要提前结束。
   ```

   与主流一致：除非所有任务完成，否则白板中始终有且只有一个 `in_progress`；本项目由服务端保证。
3. 一个 pass 结束后：
   - `write_todos` 已被接受：推进下一项；
   - 当前任务为 `expects=answer`，且本 pass 以无 `tool_calls` 的非空候选回答结束时：
     服务端将该候选回答收编为任务结果并推进；
   - 当前任务为 `expects=action` 且本 pass 产生了新的成功写工具证据：重置无进展计数并继续当前项；
   - 以上都不成立：`no_progress_count += 1`；
4. `write_todos` 被接受后当前 pass 立即关闭：同一 pass 内不再接受其他业务工具调用，
   下一任务在新的 pass 中开始，保证工具证据只归属当前任务；
5. 当前任务连续 2 次续跑无进展时，将该任务标记为 `failed`（原因：连续两次未产生有效进展），
   继续执行下一个不依赖它的任务，避免整个请求卡死；
6. 模型调用异常、白板损坏属于运行级故障：运行置为 `blocked`/`failed`，停止自动推进；
7. 单轮 pass 仍受现有 Graph 递归上限约束；另设运行级 pass 安全上限（建议 30），超过则置
   `blocked`，防止异常空转。

结束门禁：

- 只要还存在可执行的 `pending/in_progress` 任务，禁止最终收尾，控制器自动续跑；
- 全部任务为 `completed` 时为 `completed`；
- 所有可执行独立任务均已尝试但存在 `failed`/`blocked` 时为 `completed_with_errors`；
- `blocked`/`failed` 运行允许错误说明，但不得使用成功口径；
- 用户停止时运行置为 `stopped`，后续任务不得启动。

### 3.6 失败、依赖与无进展

1. 通用多任务默认 `continue_independent`：当前任务明确失败后继续执行不依赖它的下一项；
2. 直接或间接依赖失败任务的后续任务由服务端标为 `blocked`，不得拿缺失结果继续执行；
3. 无进展上限只作用于当前任务，不放弃其他独立任务；
4. 失败任务保留真实失败记录，不得为了形成“漂亮清单”改成完成；
5. 首版不自动重试付费生成类工具，也不提供失败项重试接口。

### 3.7 最终回答

最终回答由服务端按白板生成，确保每项用户任务都有对应条目：

```text
[完成] 任务一：结果摘要
[完成] 任务二：结果摘要
[失败] 任务三：失败原因
[阻塞] 任务四：依赖任务三失败，未执行
```

- 只有全部 `completed` 才显示“全部完成”；
- 存在失败或阻塞时明确列出数量与原因，禁止用一句“全部完成”掩盖；
- 模型本 pass 的候选文本不作为任务模式的最终回答；服务端先发送 `task_run_reset` 清空本轮
  已流出的过程文本，再下发白板汇总，避免模型漏项或夸大；
- 主流 Claude/LangChain 要求模型在最后一次 `write_todos` 之后另写最终文本；本项目改为
  服务端按白板生成，原因是弱模型可能漏项或夸大，且白板才是唯一事实源；
- 任务专属结果保存在 `tasks[].result`，最终回答与白板一致；回答型任务的 `result` 作为
  交付内容原样展示（保留换行、不截断），动作型任务的结果压成一行并限长。

### 3.8 单会话执行权

后端在现有 `turn_id` 取消登记之上增加按 `session_id` 隔离的进程内原子执行权：

- 普通发送、队列自动发送、强行插入在真正启动前都必须取得同一执行权；已占用时返回 409；
- 队列 `take` 前先预检；预检后发生竞态被拒绝时，保留队列条目与附件，不丢消息；
- 执行权在收尾、停止生效、启动失败或请求处理结束（含 SSE 断线导致的处理结束）后释放；
- 不同会话各自持有执行权，互不影响。

首版不实现恢复、重试和后台续跑接口。SSE 断线时后端在下一个事件边界结束本轮并释放执行权，
白板保留最后状态；页面刷新或断线后仅通过查询接口查看已持久化的白板，不重新启动执行。

### 3.9 前端任务视图

复用现有等待发送浮框作为共享外壳，不再上下叠放两个面板：

```text
#msgQueuePanel
├── #msgQueueView     等待发送（展开时显示队列列表，保留现有交互）
├── #taskBoardView    任务清单（展开时显示 Todo 列表）
└── #sharedPanelFooter
    ├── #taskBoardTab      图标按钮：任务清单（勾选列表，固定第一位）
    ├── #msgQueueTab       图标按钮：等待发送（文档 + 加号，固定第二位）
    ├── #sharedPanelSummary “等待发送...” 或 “N/M 个任务已完成”
    └── #sharedPanelCollapse 折叠箭头
```

界面按以下参考状态实现：

- **等待发送视图**：第二个图标（文档 + 加号）高亮，摘要为“等待发送...”；队列为空时显示
  “暂无等待发送的消息”占位。
- **任务清单视图**：第一个图标（勾选列表）高亮，摘要为“N/M 个任务已完成”；任务为空时显示
  “暂无任务清单”占位。

规则：

- footer 左侧是一组紧凑的图标按钮，**位置固定不交换**：第一个是任务清单，第二个是等待发送；
  点击第一个切换到任务列表，点击第二个切换到消息队列列表，当前视图的按钮高亮；
  两个按钮**始终可点击**，不受对应列表是否为空影响；
- 两个图标按钮均提供可访问名称和悬停提示：等待发送提示“N 个文件需要审查”等队列数量，
  任务清单提示“N 个任务待完成”；列表为空时提示“暂无等待发送的消息”/“暂无任务清单”；
  数量优先通过悬停提示与摘要表达，不强制数字角标；
- 摘要文字不是按钮，点击不切换视图；等待发送视图显示“等待发送...”或空态
  “暂无等待发送的消息”，任务视图显示“N/M 个任务已完成”或空态“暂无任务清单”，
  存在失败或阻塞时追加“，X 项失败/阻塞”；
- 右侧折叠箭头只负责折叠/展开当前共享浮框，不清空队列或任务；折叠偏好沿用
  `/api/layout` 的 `msg_queue_collapsed`，不新增偏好字段；
- 两个视图互斥显示；切到空列表时展示对应空态占位，不因列表为空禁用按钮；
  两类内容都为空时整个浮框隐藏；
- **自动跟随内容切换视图**：白板新增子任务（新 Task Run 创建，或同一运行内任务数增加）时，
  若浮框当前不在任务视图则自动切到任务视图并展开折叠态；新消息加入等待发送队列时，
  若当前不在等待发送视图则自动切到等待发送视图并展开，保证用户立即看到新增内容；
  当前已在目标视图时不打断（不重复切换、不强制改变折叠态）；
- 除上述内容新增事件外，用户手动选择的视图保持不变，即使该列表后来清空也停留在该视图
  并显示空列表，只有用户点击另一页签或上述自动切换才改变视图；
- **全部任务成功完成**（每个任务均为 `completed`）后，任务列表自动清空；此时
  `/api/tasks/active` 对最近一次运行返回 `null`，刷新页面也不会重新出现。
  只要存在失败、阻塞、停止、部分完成（`completed_with_errors`）中的任一项，就保留
  整个任务列表，供用户查看失败/阻塞情况；清空只影响任务视图，不删除白板文件，
  仍可按 `run_id` 查询历史运行；
- 任务视图按 Todo 风格逐行展示状态图标与标题：完成项绿色对勾、待执行灰色空心圆、
  执行中蓝色进行中图标、失败红色叉、阻塞灰色暂停；图标形状与 `aria-label` 共同表达状态，
  不得只靠颜色区分；
- 任务行默认单行省略，点击展开只读详情（指令、结果、失败/阻塞原因），再次点击收起；
  列表默认最多显示 5 项，超出后内部滚动，不带动聊天区滚动；
- 不提供手动完成、删除任务、拖拽改序或修改原文映射的入口；
- 任务视图的停止按钮复用输入框既有停止流程（`stopAsk`），不新增第二套停止逻辑；
- 快照由 `task_run_snapshot` 与查询接口驱动，忽略旧 `revision`；
- 任务视图只管理当前用户消息内部的任务，不读取或消费消息队列；新消息仍进入原队列；
- 本轮结束只有 `task_run_status=completed` 才按既有可能自动发送队首；
  `completed_with_errors`、`blocked`、`failed` 与 `stopped` 均保留队列并暂停自动发送。

只读查询接口：

| 接口 | 用途 |
| --- | --- |
| `GET /api/tasks/active?session_id=<sid>` | 返回当前 `running` / `waiting_for_user`；无活动运行时返回该会话最近一次运行用于展示。最近一次运行的全部任务均成功完成时返回 `null`（任务列表已自动清空）；存在失败/阻塞/停止/部分完成时保留返回 |
| `GET /api/tasks/runs/{run_id}?session_id=<sid>` | 返回指定运行的完整只读白板；跨会话返回 404 |

首版不提供停止、恢复、重试、事件订阅接口；任务视图停止复用输入框现有停止流程。

### 3.10 与现有链路的集成顺序

```text
请求校验、会话补建
→ 取得该 session_id 的执行权
→ TaskIntake
→ direct：原 ReAct 路径
   或 task_run：原子建板并进入监督执行循环
→ 一个或多个 pass / 工具调用 / write_todos 更新
→ 全部任务终态
→ 服务端按白板生成最终回答
→ 持久化会话回答
→ 释放执行权
→ finalize_answer → done（取消时以 stopped 替代 done）
```

- 任务门禁在前，现有「工具调用真实性校验」在后；两者都通过才允许正常最终回答；
- 同一 Task Run 的多个 pass 属于同一用户轮次，工具证据账本跨 pass 保留；
- `task_run_snapshot` 携带完整白板与 `revision`；`task_run_reset` 清空本轮中间过程文本；
- `done` 增加可选 `task_run_id`、`task_run_status`
  （`completed`/`completed_with_errors`/`blocked`/`failed`）；`direct` 请求省略这些字段；
- 一次 Task Run 只写一条原始用户消息和一条最终助手回答；内部 pass 与续跑不写用户气泡，不重复自动命名。

### 3.11 首版非目标

- 不做多 Agent 并行、任务认领、动态 DAG 与领域适配器；
- 不做崩溃对账、`dispatch_started` 日志、付费调用防重放；
- 不做失败项恢复/重试接口，不做 SSE 断线后台继续执行与事件补发；
- 不用第二模型裁决完成，不把“已执行”当作内容质量保证；
- 同步 `/api/ask` 保持原行为，不隐式创建任务。

## 四、涉及文件

### 4.1 预计新增

| 文件 | 职责 |
| --- | --- |
| `sources/tasks/__init__.py` | 任务包入口，避免导入副作用 |
| `sources/tasks/board.py` | 状态常量、白板创建、结构校验、原子读写、依赖映射 |
| `sources/tasks/intake.py` | 结构化任务接入、原文映射与清单覆盖校验 |
| `sources/tasks/controller.py` | 监督执行循环、结束门禁、`write_todos` 工具与 `TASK_TOOLS` |
| `sources/webui/execution_lock.py` | 按 `session_id` 的进程内原子执行权 |
| `sources/webui/api_tasks.py` | `GET /api/tasks/active` 与按 `run_id` 查询 |
| `static/task-board.js` | 任务视图、图标页签切换、摘要、折叠与快照渲染 |
| `test_cases/tasks/` | 接入、白板、控制器单元测试 |
| `test_cases/e2e/test_multi_task_chain.py` | 多任务监督执行端到端用例 |

### 4.2 预计修改

| 文件 | 改动 |
| --- | --- |
| `sources/webui/api_ask.py` | 流式入口接入 TaskIntake、执行权、任务控制器、`done` 字段与错误收尾 |
| `sources/webui/app.py` | 启动时调用孤儿运行对账，把残留 `running` 的任务落为终态 |
| `sources/webui/api_msg_queue.py` | `take` 前执行权预检，冲突时保留队列条目 |
| `sources/webui/handler.py` | 组装 `TasksApiMixin` 并注册任务查询路由 |
| `sources/agents/react_agent.py` | 任务模式下注册 `write_todos`、多 pass 续跑、跨 pass 工具账本、`task_run_snapshot` |
| `sources/core/prompts.py` | 通用逐项执行、`write_todos` 使用与如实汇总规则 |
| `static/index.html` | 将既有队列浮框改为双页签共享容器 |
| `static/app.css` | 任务列表、状态、角标、摘要与折叠样式 |
| `static/msg-queue.js` | 原队列内容迁入 `#msgQueueView`，接入共享图标页签与摘要 |
| `static/app-core.js` | 处理 `task_run_snapshot`、`done.task_run_*` 与任务视图生命周期 |
| `static/sessions.js` | 切换会话时加载该会话任务白板 |
| `specs/done/问答与流式输出.md` | 统一接入、任务事件、自动续跑与部分完成语义 |
| `specs/done/消息排队与强行插入.md` | 任务运行中的执行权与队列完成语义 |
| `specs/done/界面布局与偏好持久化.md` | 共享浮框、双页签与共用折叠偏好 |

## 五、验收标准

- **AC-1 多任务自动建板**：用户一次提出“修改文件、生成图片、整理总结”三个任务时，
  任何写操作前自动形成三个有序步骤，无需用户确认后开始。会话后续消息使用“依次删除它们”
  等指代上文的多动作请求时，接入携带最近对话并拆成对应数量的新任务，不得因缺少对象或
  复用上一轮白板而不建新板。
- **AC-2 原文覆盖**：每个任务具有精确 `source_spans`；编造无原文依据任务、漏映射编号清单项时
  接入无效，不产生任务副作用。模型仅漏填 `source_spans` 时，服务端从任务标题/指令与原文的
  公共片段确定性回填（不少于 3 个字符且为原文精确子串），避免简单请求因字段遗漏直接失败；
  与原文无足够交集的任务仍判无效。
- **AC-3 接入失败保守降级**：首次无效可修正一次；仍无效或接入异常时，显式编号/项目符号清单
  或已出现 2 个以上任务的请求返回明确错误，不得执行原始任务；普通单请求创建单项 `task_run`
  兜底，不得静默退回无白板的 `direct`。
- **AC-4 direct 隔离**：单一即时问答使用 `direct`，不创建白板、不发送任务事件，
  除统一接入调用外 ReAct 行为与事件协议保持不变。
- **AC-5 顺序与归属**：任务按原顺序串行，最多一个 `in_progress`；`write_todos` 被接受后
  同一 pass 不再接受其他业务工具调用；其他任务和历史轮次工具结果不能作为当前任务的完成证据。
- **AC-6 自动连续执行**：当前任务完成或明确失败后，服务端自动选择下一可执行独立任务，
  无需用户再次输入，不得中途停下来询问是否继续。
- **AC-7 独立失败不吞后续**：三个独立任务中第一项失败后，第二、第三项仍依次执行；
  第一项保留 `failed`，不得改成成功。
- **AC-8 依赖失败传播**：依赖失败任务的后续任务标为 `blocked` 且不执行；不依赖该失败项的
  其他任务仍继续。
- **AC-9 结束门禁**：只要仍有可执行 `pending/in_progress` 项，模型无工具调用的候选回答
  不得触发最终 `finalize_answer`/`done`，控制器自动续跑。
- **AC-10 答复型任务兜底**：`expects=answer` 的任务在模型未调用 `write_todos`、但本 pass
  以无 `tool_calls` 的非空候选回答结束时，服务端将该候选回答收编为任务结果并推进，
  避免纯问答任务卡住。
- **AC-11 动作任务证据**：`expects=action` 的任务缺少当前步骤真实成功写工具结果
  （只读检索类工具如 `search_images` 不算），或未覆盖声明的 `targets[]` / `expected_writes` 时，
  `write_todos` 不得将其置为 `completed`；只有模型摘要不能完成该任务。
- **AC-12 部分完成收尾**：所有独立项均有结果但存在失败/阻塞时，运行状态为
  `completed_with_errors`，最终回答逐项列出成功、失败与未执行原因。
- **AC-13 全部成功收尾**：全部任务完成时才允许 `completed` 和成功 `done`；最终汇总中的
  任务数量、状态与白板一致。
- **AC-14 无进展防卡死**：当前任务连续 2 次续跑无有效工具证据或非空回答时标记为 `failed`，
  继续其他独立任务；不得无限空转，也不得因此放弃整个请求。
- **AC-15 持久化与恢复展示**：白板原子落盘，`revision` 单调递增；页面刷新或切换会话后
  可通过查询接口恢复任务状态与结果；损坏白板不执行工具。
- **AC-16 单会话执行权**：普通发送与队列自动发送并发竞争时，同一会话只有一个请求取得执行权，
  其余返回 409；冲突不得丢失已排队消息或附件。
- **AC-17 前端任务视图**：共享浮框 footer 左侧为一组图标按钮（等待发送=文档+加号，
  任务清单=勾选列表），当前视图按钮高亮并位于左侧，点击任一按钮切换视图；摘要分别为
  “等待发送...”与“N/M 个任务已完成”（存在异常时追加数量）；右侧折叠箭头只折叠不清空。
  两个按钮始终可点击，对应列表为空时切过去显示“暂无等待发送的消息”/“暂无任务清单”空态，
  不自动跳回另一视图；白板新增子任务（新运行创建或同运行内任务数增加）时，若当前不在
  任务视图则自动切换并展开；新消息入队时，若当前不在等待发送视图则自动切换并展开。
  全部任务成功完成后任务列表
  自动清空（`/api/tasks/active` 返回 `null`，刷新不恢复）；存在失败/阻塞/停止/部分完成时
  保留整个任务列表。任务行显示状态图标与标题，完成/待执行/执行中/失败/阻塞通过图标形状
  与可访问文字区分，最多 5 项内部滚动，可展开只读详情，不提供手动完成、删除或改序入口。
- **AC-18 队列完成语义**：只有 Task Run `completed` 按既有规则自动发送队首；
  `completed_with_errors`、`blocked`、`failed` 与手动 `stopped` 均保留队列并暂停自动发送。
- **AC-19 现有链路不回归**：`direct` 路径、停止流程、工具调用真实性校验、会话日志与自动命名
  行为保持不变；任务模式内部 pass 不增加用户对话轮数，不重复自动命名。
- **AC-20 write_todos 白板约束**：必须提交与白板一致的完整 `step_id` 列表，不能新增、删除、
  改标题、改顺序或改依赖；一次调用最多推进当前一项；未来任务不能提前完成；当前任务不能回退；
  每回合最多一次调用。
- **AC-21 计划注入与上下文**：每个 pass 都获得原始用户请求、完整任务清单、当前任务、
  已有工具结果与完成要求；注入内容并入 user 消息，不新增中途 `system` 消息，不写入用户气泡，
  不增加对话轮数。
- **AC-22 全量验证**：每条 AC 至少对应自动化测试或明确 ST 用例，相关模块及项目全量测试通过。
- **AC-23 回答型任务交付完整答案**：回答型任务的 `result` 必须写入完整答案正文（可含换行），
  仅复述 `title`/`instruction` 或写「已完成/已生成」类摘要时 `write_todos` 拒绝将其置为
  `completed`；若 `result` 只写「已在上方给出/见正文」等指代摘要，而本 pass 正文更完整，
  服务端以正文覆盖 `result`；最终回答完整展示该 `result`（保留换行、不截断），不得出现
  任务显示完成但看不到答案的情况。
- **AC-24 工具名不作动作目标与重试上限**：用户只说「用 write_todos 生成方案」时，接入器
  不得把工具名写入 `targets`，服务端过滤工具名并在无真实目标时按 `answer` 处理；同一 pass
  内 `write_todos` 同一错误连续被拒 3 次时立即结束本轮，不得无限循环调用。所有产生真实
  写副作用的工具必须登记写域（含 `prepare_mtv_segments`），只读/仅校验工具不得登记，并由
  自动化测试守护该清单完整性。
- **AC-25 新增内容自动跟随页签**：浮框当前不在等待发送视图时，新消息加入队列（`enqueuePayload`
  入队成功）后自动切到等待发送视图并展开折叠态；浮框当前不在任务视图时，白板新增子任务
  （新 Task Run 的首次快照，或同一运行内 `tasks` 数量增加的快照）后自动切到任务视图并展开。
  当前已在目标视图时不重复切换、不改变折叠态；会话恢复/查询刷新只切换页签不强制展开。
- **AC-26 孤儿运行对账**：应用启动时必须扫描所有会话，把残留为 `running` 的运行落为
  终态 `stopped`（当前 `in_progress` 任务标记 `failed` 并清除 `current_step_id`），
  使其不再显示为执行中、也不阻挡后续新请求；`waiting_for_user` 与已终态运行不得被改动；
  损坏/半写入的 `run.json` 被跳过且不抛异常，对账失败不阻断启动。任务执行生成器异常退出
  或被关闭时，若运行仍为 `running`，同样通过 `finally` 落为终态。
- **AC-27 step_id 可见与序号别名**：注入模型的白板文本每行必须带 `（step_id: sN）`，
  【当前任务】行必须带 `（step_id: sN）`；`write_todos` 收到纯序号（如 `"1"`）时按
  `"s1"` 等价识别并正常更新，收到未知 id 时报错须列出全部可用 `step_id`。目的是避免
  模型因看不到 id 写错导致整表被拒、进而重复执行同一动作（如重复合并视频）。

## 六、测试映射建议

| 测试文件 | 覆盖验收标准 |
| --- | --- |
| `test_cases/tasks/test_task_intake.py` | AC-1 至 AC-4 |
| `test_cases/tasks/test_task_board.py` | AC-2、AC-5、AC-8、AC-15、AC-23、AC-26、AC-27 |
| `test_cases/tasks/test_task_controller.py` | AC-5 至 AC-14、AC-20、AC-23、AC-26、AC-27 |
| `test_cases/agents/test_agent_stream_events.py` | AC-4、AC-6、AC-9 至 AC-11、AC-19、AC-21、AC-23 |
| `test_cases/webui/test_api_tasks.py` | AC-15 至 AC-18 |
| `test_cases/webui/test_task_panel.py` | AC-17、AC-18 |
| `test_cases/webui/test_msg_queue_ui.py` | AC-16 至 AC-18、AC-25（入队/新增子任务自动跟随页签） |
| `test_cases/webui/test_api_ask.py` | AC-1、AC-3、AC-4、AC-16、AC-19 |
| `test_cases/e2e/test_multi_task_chain.py` | AC-1、AC-6 至 AC-14、AC-17 至 AC-21 |
| `ST/ST测试清单-Agent任务清单与顺序执行.md` | 真实浏览器多任务、双页签、部分完成与停止场景 |

自动化测试使用假模型与受控工具替身，不调用真实付费服务。至少包含：

1. 三个独立任务全部成功；
2. 第一项失败、后两项仍成功；
3. 第二项依赖第一项、第三项独立，第一项失败后第二项阻塞而第三项执行；
4. 模型第一轮只回答最后一项，服务端不允许结束并补齐其他任务；
5. 答复型任务不调用 `write_todos` 时由服务端收编回答并继续下一项；
6. TaskIntake 失败/异常时，显式清单请求报错，普通单请求创建单项 `task_run` 兜底并继续；
7. `expects=action` 任务声明两个 `targets`，只完成一个时 `write_todos` 拒绝，补齐后才允许完成。

## 七、交接说明

- 本文是首版实现的完整基线，替代此前过度展开的版本；没有对应代码的功能不得写成已实现。
- 本版按 Claude Code 的 Task 工具 / `TodoWrite` 与 LangChain `TodoListMiddleware` 的官方语义
  刷新；采纳点与差异点见 §2.2，资料来源见 §八。
- 首版优先保证“多任务不漏、不中途停”；崩溃对账、付费重试、断线后台续跑属于后续迭代，
  不得为它们提前引入独立数据库、消息队列或第二模型。
- “接入失败时普通单请求用单项 `task_run` 兜底”与“动作任务按 `targets`/`expected_writes`
  校验”是本版的兼容性与完成质量保障，不得在实现时省略。
- 实现调整必须先同步本 Spec 与 Test Cases，再改代码；相关模块及全量测试通过后才可移入 `done/`。
- 界面不依赖外部截图；视觉样式沿用现有浅色浮框与线条图标。
- 用户未明确要求时，不自行创建 Git 提交或推送远程。

## 八、官方资料来源

- [1] Claude Code — Track todos:
  https://code.claude.com/docs/en/agent-sdk/todo-tracking
- [2] Claude Code — Agent teams（共享任务列表、依赖与 blocked）:
  https://code.claude.com/docs/en/agent-teams
- [3] LangChain — TodoListMiddleware（`write_todos` 与三态规则）:
  https://reference.langchain.com/python/langchain/agents/middleware/todo/TodoListMiddleware
- [4] LangChain — Deep Agents Todo list 前端模式:
  https://docs.langchain.com/oss/python/deepagents/frontend/todo-list
- [5] Claude Code — Tools reference（TaskCreate / TaskUpdate / TodoWrite）:
  https://code.claude.com/docs/en/tools-reference
