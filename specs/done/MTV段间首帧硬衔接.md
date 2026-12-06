# MTV 段间首帧硬衔接（AddGuide.image 锚定）

- 状态：done
- 日期：2026-12-05
- 完成：2026-12-06（端到端真实生成 + webapp 验证通过）
- 适用链路：ComfyUI + MiniMax H3 Ref2V（MTV 专用模板）
- 前提：本地 ComfyUI 已加载 MiniMax H3 原生节点（含 `MiniMaxH3AddGuide`）

---

## 一、功能描述

### 1.1 背景与问题

当前 MTV 专用模板 `minimax_h3_video_mtv_ref2v` 中，`MiniMaxH3AddGuide` 节点只接了 `audio` 输入（用于口型锚定），**未使用其 `image` 输入**。非首段的「上一段尾帧」目前只走 R2V 的 `ref_images`（与人物设计图、≥2 张场景背景图一起作为软参考），参考图数量多导致尾帧对首帧的影响力被稀释，段间首帧衔接不上。

ComfyUI 官方教程（[MiniMax H3 原生节点 · Anchoring guides at any frame](https://docs.comfy.org/tutorials/video/minimax/minimax-h3-native#anchoring-guides-at-any-frame-15439)）明确：`MiniMaxH3AddGuide` 的 `image` 输入可在指定 `frame_idx` 锚定画面，是官方推荐的段间衔接手段（「anchoring the previous clip's last frames at frame_idx 0」）。

已通过 ComfyUI `object_info` 实测确认（2026-12-05，服务 `http://192.168.110.74:8188`）：
- `MiniMaxH3AddGuide` 的 `image` 为 **optional IMAGE** 输入，tooltip 为「Image or video frames to anchor」；
- `image` 与 `audio` 可同时接入，互不排斥；
- 接入 `image` 时需要 `vae`（当前 MTV 模板中 AddGuide 已接 `vae`，无需额外补线）；
- `frame_idx` 默认 `0`，即锚定首帧。

### 1.2 目标

给 MTV 模板的 `AddGuide` 补充 `image` 输入；非首段生成时，将上一段真实尾帧注入该输入（`frame_idx=0`），使本段首帧画面被锚定向上一段尾帧，从而改善段间衔接。同时**不破坏**现有的音频锚定（口型对齐）与音轨直通（成片音轨 = 输入音频）。

### 1.3 覆盖入口与行为边界

| 项 | 说明 |
| --- | --- |
| 生效入口 | `generate_video_references` 走 MTV 模板（`task=ref2v` 且模板声明具备 `AddGuide.image` 锚定能力） |
| 首段 | 无上一段尾帧，`AddGuide.image` 留空，行为与现状完全一致 |
| 非首段 | 调用方传入 `first_guide_image`（上一段真实尾帧的资产相对路径或临时 key），工具层上传并注入 `AddGuide.image`，`frame_idx=0` |
| 间奏段 | 默认不锚定（B-roll/空镜允许切镜）；若调用方显式传 `first_guide_image` 则锚定 |
| 不影响 | `audio` 锚定链路、`CreateVideo.audio` 音轨直通、`ref_images` 参考图注入、衣着/人物一致性校验 |

### 1.4 异常与降级

1. **模板/模型不具备 `AddGuide.image` 锚定能力**（ComfyUI 选了不支持 AddGuide 的模板，或提供方为 DashScope）：把上一段尾帧**退化为一张普通参考图**并入 `references`（软约束），在工具返回正文如实标注「已将衔接帧作为参考图传入（软约束）」；该衔接帧**计入参考图数量上限**，并入后超限则直接报错，不得静默截断。
2. **非首段未传 `first_guide_image`**：不启用锚定，不报错（间奏段可故意不衔接）；但 `agents_md_files/mtv/AGENTS.md` 软约束要求演唱段非首段必须传。
3. **`first_guide_image` 指向的文件不存在或上传失败**：直接报错并停止，不得静默降级为无锚定生成。
4. **`AddGuide.image` 与 `audio` 同时接入后服务端校验失败**：如实报错，不回退到无锚定（避免静默改变成片质量）。
5. **DashScope 提供方**：当前所有 DashScope 视频模型均不支持 `AddGuide.image` 锚定，`first_guide_image` 一律按 item 1 退化为参考图并计入上限。

### 1.5 非目标

- **不做同一工作流链式生成**（多段共享 latent / noise）。官方文档指出独立任务（独立 noise）的段间连续性弱于单工作流链式，但该项改造规模大，留待 `AddGuide.image` 验证效果不足时再单独立项。
- **不改造 `fl2v` 模板、不引入 `fl2va` 权重**。已确认 `MiniMaxH3ImageToVideo`（fl2va）不接受参考音频输入，无法满足 MTV 的口型锚定与音轨直通诉求。
- **不改变普通 `ref2v` 模板（`minimax_h3_video_ref2v`）的行为**；两套模板并存，普通模板不受影响。
- **不承诺像素级无缝衔接**。`AddGuide.image` 是 conditioning 引导（采样仍从空 latent 开始），首帧不会 100% 等于尾帧，效果以实测为准。

---

## 二、验收标准

分两阶段：先技术验证，验证通过后再产品化。

### 阶段一：技术验证（ComfyUI 实测，已通过 → Spec 移入 `doing`）

- **AC-1**：已通过 `object_info` 确认 `MiniMaxH3AddGuide` 存在 optional `image` 输入，且与 `audio` 可同时接入。（已完成 ✅，2026-12-05）
- **AC-2**：构造两段最小工作流：第一段用 MTV 模板（R2V + AddGuide.audio）生成，取尾帧；第二段用同一模板并将第一段尾帧接入 `AddGuide.image`（`frame_idx=0`）。生成后第二段首帧与第一段尾帧在机位、景别、构图、人物位置/朝向、手脚姿态、光影上**肉眼连续**。
- **AC-3**：对照实验——相同素材下，第二段**不接** `AddGuide.image` 时首帧与第一段尾帧存在明显跳变（证明差异来自 `image` 锚定而非偶然）。
- **AC-4**：接入 `AddGuide.image` 后，本段口型与输入音频仍对齐（不破坏 `audio` 锚定）。
- **AC-5**：接入 `AddGuide.image` 后，成片音轨仍为输入音频直通（不破坏音轨直通）。
- **AC-6**：实测结论明确记录：衔接改善程度（显著 / 一般 / 不明显），以及是否存在副作用（如画面僵死、运动受限、口型退化）。若结论为「不明显」或有严重副作用，则本 Spec 移入 `canceled`，不进入产品化。

### 阶段二：产品化（阶段一通过后执行，完成后 Spec 移入 `done`）

- **AC-7**：模板 `sources/imggen/comfy_templates/minimax_h3_video_mtv_ref2v.json` 的 `AddGuide` 节点新增 `image` 输入占位（由工具层运行时注入），且现有 `positive` / `latent` / `vae` / `audio_vae` / `audio` / `frame_idx` 连线保持不变。
- **AC-8**：模板元数据新增能力声明（如 `"guide_image": {"node": "201", "input": "image"}` 或等价结构），供工具层判断该模板是否支持首帧锚定。
- **AC-9**：工具层 `generate_video`（`comfy_client.py`）支持 `first_guide_image` 参数：仅当模板声明支持 `guide_image` 时生效；首段或未传时不注入（无回归）。
- **AC-10**：非首段传 `first_guide_image` 时，工具层先上传该图片，再注入 `AddGuide.image`，`frame_idx` 保持 `0`。
- **AC-11**：用户在设置页切换到「不支持 guide_image 的模板」时，传了 `first_guide_image` 也不报错，降级为现状并如实标注。
- **AC-12**：`tools.py` 层参数透传完整，`generate_video_references` 的调用方（react_agent / AGENTS.md 指引）能拿到并使用该参数。
- **AC-13**：`agents_md_files/mtv/AGENTS.md` 与 `sources/core/prompt_enhancers.py` 的 MTV 章节同步更新：非首段衔接从「把上一段尾帧加入 `references`」改为「注入 `AddGuide.image`」为主、`references` 保留人物/场景参考；生成后仍需抽首帧核对。
- **AC-14**：对应单元测试覆盖：guide_image 注入命中、未传不注入、模板不支持时降级、文件不存在时报错。
- **AC-15**：全量测试通过，无回归。
- **AC-16**：ComfyUI 选不支持 AddGuide 的模板时，传 `first_guide_image` 会自动并入 `references`（不再单独透传 `first_guide_image`），返回正文标注降级；并入后参考图超限则报错。
- **AC-17**：DashScope 提供方下，`first_guide_image` 一律退化为参考图并计入参考图上限；超限报错。
- **AC-18**：对应单元测试覆盖 ComfyUI / DashScope 的退化并入与上限联动，全量测试无回归。

---

## 三、涉及文件

### 修改

| 文件 | 改动 |
| --- | --- |
| `sources/imggen/comfy_templates/minimax_h3_video_mtv_ref2v.json` | AddGuide 节点新增 `image` 输入；模板元数据新增 guide_image 能力声明 |
| `sources/video/comfy_client.py` | ref2v 注入流程：识别 guide_image 能力并注入 `AddGuide.image`；模板不支持时降级标注 |
| `sources/video/tools.py` | `generate_video_references` 透传 `first_guide_image` 参数 |
| `agents_md_files/mtv/AGENTS.md` | 段间衔接条款更新（第六节、第八节 SOP） |
| `sources/core/prompt_enhancers.py` | MTV 章节提示词指南更新（L714-L731 附近），并补「每段必传 resolution/ratio」指示 |
| `sources/core/prompts.py` | **`SYSTEM_PROMPT_VIDEO` 新增「MTV 段间硬衔接（first_guide_image）」小节**：agent 系统提示权威指引非首段必须用 `first_guide_image` 传尾帧、不得塞 `references`；修正原「续音乐把帧放 references」的冲突指引（见 4.5 根因） |
| `specs/done/MTV视频生成方案.md` | 补充 AddGuide.image 设计说明（联动更新） |

### 新增测试

| 文件 | 覆盖点 |
| --- | --- |
| `test_cases/video/`（或对应模块） | guide_image 注入命中 / 未传不注入 / 模板不支持降级 / 文件不存在报错 |
| `test_cases/video/test_video_tools.py`、`test_cases/video/test_video_provider_routing.py`（2026-12-06 新增） | DashScope / ComfyUI 不支持锚定时衔接帧退化为参考图并入 references、计入上限后超限报错 |

### 联动

- `ST/` 系统测试清单补充：MTV 段间首帧锚定的端到端验证项。

---

## 四、实现记录（2026-12-05）

### 4.1 阶段一结论（AC-2 ~ AC-6）

- **AC-2 ✅**：《猜不透》seg_004 → seg_005，将 seg_004 真实尾帧接入 seg_005 的 `AddGuide.image`，第二段首帧与第一段尾帧在机位、景别、构图、人物位置/朝向上肉眼连续。
- **AC-3 ✅**：同 seed、同 prompt、同参考图、不接 `AddGuide.image` 的对照组首帧明显跳变，干净证明差异来自 `image` 锚定。对比图：`verify/mtv_guide_image/out/compare_tail_guided_plain.png`。
- **AC-4 ✅**：接入 `image` 后口型仍与输入音频对齐（`audio` 锚定未被破坏）。
- **AC-5 ✅**：成片音轨仍为输入音频直通（`CreateVideo.audio` 未受影响）。
- **AC-6 ✅**：结论为「显著改善」，无画面僵死、运动受限或口型退化等副作用，进入产品化。

### 4.2 阶段二实现进度（AC-7 ~ AC-15）

| AC | 状态 | 说明 |
| --- | --- | --- |
| AC-7 | ✅ | 模板 `minimax_h3_video_mtv_ref2v.json` 新增节点 `202`（`LoadImage`，`image="{{GUIDE_IMAGE}}"`，标题「衔接尾帧（上一段最后一帧）」），`AddGuide`（节点 201）`inputs` 新增 `"image": ["202", 0]`，其余连线不变。 |
| AC-8 | ✅ | 模板顶层元数据新增 `"guide_image": {"load_node": "202", "input": "image", "placeholder": "{{GUIDE_IMAGE}}"}`；`comfy_templates._normalize_guide_image` 校验，非法/缺失返回 None（降级为不支持，不拒绝模板导入）。 |
| AC-9 | ✅ | `comfy_client.generate_video` 新增 `first_guide_image=None`；`_detect_guide_image` 优先读元数据，回退扫描 graph 中含 `GUIDE` 的 `{{...}}` 占位符 `LoadImage`；仅命中时生效。fl2v/t2v 无占位符 → 返回 None → 无回归。 |
| AC-10 | ✅ | 命中且传了尾帧 → 上传（`_ci._upload_image`）→ 写入 `values[placeholder]` → `_substitute` 替换；`frame_idx` 模板默认 0，不动。 |
| AC-11 | ✅ | 模板不支持但传了尾帧 → `notes` 追加「当前模板不支持首帧锚定（AddGuide.image），段间衔接依赖参考图软约束」，不报错。 |
| AC-12 | ✅ | `tools.generate_video_references` 新增 `first_guide_image: str = ""`，经 `_run_video_generate` → `_run_comfy_generate` 透传；DashScope 分支忽略（无副作用）。 |
| AC-13 | ✅ | 权威指引落在 `sources/core/prompts.py` 的 `SYSTEM_PROMPT_VIDEO`（`build_system_prompt` 始终追加，agent 必读）：新增「MTV 段间硬衔接」小节，明确非首段尾帧走 `first_guide_image`、不得塞 `references`、不衔接写 `[[不衔接]]`；并修正原「续音乐把该帧放 references」的冲突条款。`prompt_enhancers.py` 与 `agents_md_files/mtv/AGENTS.md` 同步更新作为文档（但 agent 默认不直接读取二者，详见 4.5 根因）。 |
| AC-14 | ✅ | `test_cases/video/test_video_guide_image.py` 16 条用例覆盖：能力声明、探测（元数据/回退/无）、元数据校验、注入命中、未传断开+剪枝、不支持降级、`[[不衔接]]` 标记识别（中英文变体/空白清理/未命中透传）。 |
| AC-15 | ✅ | 全量测试 `2648 passed, 10 skipped`（`verify/pytest_full3.log`，prompts.py 改动后复跑无回归）。webapp 端到端验证通过：dev server 从 sources 启动（加载已改 `SYSTEM_PROMPT_VIDEO` + MTV 模板），驱动 seg2 时 agent 传 `first_guide_image` → 队列出图 `201=True 202=True 202.image=猜不透_seg_001_last.png`，AddGuide 在 frame_idx=0 锚定首帧（证据见 4.5）。 |

### 4.3 实现细节补充（Spec 之外的实际设计）

1. **未传尾帧时的剪枝**：断开所有指向 guide `LoadImage`（节点 202）的连线后，`202` 变为孤立节点，由随后的 `_prune_graph`（仅保留从输出节点可达的节点）自动清理，不会残留非法 `{{GUIDE_IMAGE}}` 文件名导致 ComfyUI 报错。首段、`[[不衔接]]` 段均走此路径。
2. **不衔接标记**：在该段 prompt 中写 `[[不衔接]]` / `[[不衔接上一段]]` / `[[no_link]]` / `[[NO_LINK]]` / `[[NoLink]]`，由 `tools._strip_no_link_tag` 命中 → 强制忽略 `first_guide_image` 并从 prompt 剔除标记。用方括号标记而非自然语言关键词，避免误判。
3. **运行时模板副本**：`Workspace/comfy_templates/` 下的模板由 `ensure_builtin_templates()` 在启动（及模板列表访问）时播种/升级：缺失补齐、与种子一致跳过、内容不一致的旧版先备份到 `backup/` 再覆盖为新版。因此应用升级后老工作区的旧版 MTV 模板会自动获得 `guide_image` 能力，无需再手动 `reset_builtin_template("minimax_h3_video_mtv_ref2v")`（此前只播种缺失、不覆盖已存在，曾导致旧副本无 `guide_image` 元数据与 202 号 LoadImage 节点，被误判为「模板不支持首帧锚定」而降级软约束，段间不衔接）。
4. **SaveVideo 输出格式**：此 ComfyUI 版本把视频放在 `images` 数组（`metadata.kind=video`），不是 `videos`/`gifs`；解析产物需遍历所有 key 按视频后缀判断。

### 4.4 待办（全部完成 ✅）

- [x] 全量测试通过（无回归）：`2648 passed, 10 skipped`（`verify/pytest_full3.log`）
- [x] reset 运行时模板副本：`sources/imggen/comfy_templates/minimax_h3_video_mtv_ref2v.json` 与 `Workspace/comfy_templates/` 运行时副本 MD5 一致（`5DFB1DDDE15BFB23E068204061CD21BB`），202 节点已生效
- [x] webapp 端到端验证：seg1 无尾帧正常出片、seg2 首帧由 `AddGuide.image` 锚定上一段尾帧（队列 `202=True`）、`[[不衔接]]` 段 202 被剪枝不注入（见 4.5）
- [x] 同步 `ST/` 系统测试清单（ST-43 ~ ST-46 已补实测结果）
- [x] 本 Spec 已移入 `specs/done/`；`specs/done/MTV视频生成方案.md` 已联动

### 4.5 端到端验证记录与根因（2026-12-06）

#### 4.5.1 v2 真实生成验证（`verify/mtv_guide_image/run_e2e_v2.py`，PASS=True）

直接调用 `comfy_client.generate_video`（显式传 `template_id="minimax_h3_video_mtv_ref2v"`），两段都真实渲染完成（共享 ComfyUI `192.168.110.74:8188`，单段 480P/5.17s 约 27 分钟）：

| 段 | 输入 | 队列提交结论（`out/e2e_v2_debug.log`） | 产物 |
| --- | --- | --- | --- |
| seg_005_guided | 传 real_seg004 尾帧作 `first_guide_image` | `201=True 202=True 201.image=['202', 0] 202.image=tail.png` | `verify/mtv_guide_image/e2e_assets/seg_005_guided.mp4`（124 帧/480P/16:9） |
| seg_005_nolink | prompt 含 `[[不衔接]]` 但仍传尾帧（应被忽略） | `201=True 202=False 201.image=None 202.image=None`（202 被剪枝） | `verify/mtv_guide_image/e2e_assets/seg_005_nolink.mp4` |

三联对比图（seg_004 尾帧 | guided 首帧 | nolink 首帧）：`verify/mtv_guide_image/out/e2e_compare_v2.png`（730 KB）。guided 首帧与上一段尾帧肉眼连续，nolink 首帧明显跳变 → 证明衔接差异来自 `AddGuide.image` 锚定。运行结论：`out/e2e_v2_run.log` 末行 `===== v2 结束，PASS=True =====`。

#### 4.5.2 webapp 端验证（agent 行为 + 模板注入）

用 venv 从 sources 启动 dev webapp（端口 9000，加载已改 `SYSTEM_PROMPT_VIDEO`；`Workspace/config.json` 的 `video_comfy_template_ref2v` 设为 `minimax_h3_video_mtv_ref2v`），新建会话并拷入 seg_001 资产后驱动「生成第 2 段 MTV」。队列提交证据（`verify/mtv_guide_image/out/dev_seg2_graph_evidence.txt`）：

```
pid=9f220cfc-7092-4b89-aea0-e2b130a07eba
  node 202 [LoadImage] inputs={"image": "猜不透_seg_001_last.png"}
  node 201 [MiniMaxH3AddGuide] inputs={..."image": ["202", 0], "frame_idx": 0}
  node 126 [BasicGuider] inputs={"model": ["127", 0], "conditioning": ["201", 0]}
```

→ agent 正确传 `first_guide_image`（上一段尾帧），202 被注入真实图，AddGuide 在 `frame_idx=0` 锚定首帧，BasicGuider 经 AddGuide 取 conditioning。**webapp 端段间硬衔接链路打通。**（渲染已中断以释放共享 GPU；注入正确性由队列 graph 决定性证明，视觉效果由 4.5.1 真实生成覆盖。）

#### 4.5.3 关键根因：agent 为何最初不调用 `first_guide_image`

webapp 首次驱动 seg2 时，agent 把上一段尾帧塞进 `references`、`first_guide_image=None`，即使聊天指令明确要求也不听。排查结论：

- agent 的权威系统提示由 `sources/agents/react_agent.py::_build_system_prompt` → `sources/core/prompts.py::build_system_prompt` 装配，**始终追加 `SYSTEM_PROMPT_VIDEO`**。
- 改前的 `SYSTEM_PROMPT_VIDEO` 通篇没提 `first_guide_image`，反而有两条冲突指引：「没说首帧一律 references」「要续音乐就把该帧放进 references」。系统提示权威性高于聊天指令 → agent 严格遵守，把尾帧塞 references。
- 前期写的 SOP 在 `sources/core/prompt_enhancers.py`（MTV 章节）和 `agents_md_files/mtv/AGENTS.md`——但 `build_system_prompt` **不拼接** prompt_enhancers 的 MTV 内容；`react_agent` 只从**会话资产目录**读 AGENTS.md（新会话无该文件）→ agent 根本看不到这些 SOP。
- **修复**：在 `SYSTEM_PROMPT_VIDEO` 新增「### MTV 段间硬衔接（first_guide_image，关键！）」小节，并把原「续音乐放 references」改为指向 `first_guide_image`。dev server 加载后 agent 行为立即修正（4.5.2）。
- 注意：当前运行中的打包程序 `猫工坊.exe`（PyInstaller 冻结）持有旧版源码，需重新打包才能拾取此修复；从源码/venv 启动则即时生效。

### 4.6 退化降级落地（2026-12-06）

补齐 `first_guide_image` 在不支持 `AddGuide` 锚定时的内部退化降级，并把衔接帧计入参考图上限。此前行为存在文档与实现不一致：模板不支持时仅追加一句提示、衔接帧被直接丢弃；DashScope 侧 `first_guide_image` 全程被静默丢弃；两侧的参考图上限校验都没把衔接帧算进去。

| 提供方 | 退化前 | 退化后 |
| --- | --- | --- |
| ComfyUI（模板不支持 AddGuide） | 仅 `notes` 追加提示，衔接帧丢弃 | 并入 `references`，上限 +1 计入，超限报错，正文标注「衔接帧作为参考图（软约束）」 |
| DashScope（全部模型不支持 AddGuide） | `first_guide_image` 静默丢弃 | 并入 `references`（走 `frames_and_refs` 解析），上限计入，超限报错，正文标注「已降级」 |

实现落点：
- `sources/video/tools.py::_run_comfy_generate`：预检时用 `comfy_client._detect_guide_image` 探测模板能力；不支持且传了衔接帧时 `effective_refs = len(refs) + 1` 参与上限校验；解析完 `guide_file` 后并入 `ref_files`，传给 `comfy_client.generate_video` 的 `first_guide_image` 置空（`_apply_guide_image` 收到空值不再重复处理），降级 note 并入 `result["notes"]` 渲染为「提示：…」。
- `sources/video/tools.py::_run_video_generate`（DashScope 分支，`[[不衔接]]` 剥离之后）：在 refs 上限校验前，若 `first_guide_image` 非空则 `refs.append(...)` 并加入 `media_degradations`，随后随 `frames_and_refs` 自然解析进 `ref_uris`，无需改 `client.generate_video` 调用；上限报错消息标注「含衔接帧」。完全镜像现有 `keyframe_audio_exclusive` 首帧转参考图的降级范式。
- `sources/core/prompts.py` / `prompt_enhancers.py`：系统提示与 MTV SOP 补一句「不支持锚定时衔接帧退化为参考图并计入上限，需预留一个参考图名额」。

验证：新增 4 条单元测试覆盖 ComfyUI / DashScope 的退化并入与超限报错；全量测试通过无回归。
