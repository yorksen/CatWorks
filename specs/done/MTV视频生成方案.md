# MTV 视频生成方案与 AddGuide 技术验证设计

- 状态：done
- 日期：2026-12-05
- 适用链路：ComfyUI + MiniMax H3 Ref2V
- 前提：用户可在会话资产目录提供歌曲音频与 `.md` 歌词时间文件（原始 `.lrc` 只需把后缀改为 `.md`）

---

## 一、目标与范围

### 1.1 目标

在现有「参考图生视频」能力上，增加一套专门面向 MTV/MV 的内置工作流模板与执行方案，解决复杂歌词下人物乱唱、口型错位的问题。

方案由四部分组成：

1. 专用 MTV 参考图生视频模板：`MiniMaxH3AddGuide` 音频锚定（口型）+ 首帧硬衔接（段间）+ 成片音轨直通。
2. LRC 驱动：用用户提供的行级歌词时间代替 WhisperX 强制对齐。
3. AGENTS.md 工作指南：约束模型按 LRC 分段、逐字歌词、景别与模板选择。
4. 最小工具集：LRC 解析、可选人声分离、按歌词分段、模板选择。

### 1.2 非目标

- 不训练 MTV/口型专用 LoRA。
- 不做逐字/逐音素时间轴强制对齐。
- 不保证 H3 达到确定性音素 TTS 级别；极端快歌仍需二次修复或后期兜底。
- 不改造现有普通 ref2v 模板的行为；两套模板并存。

---

## 二、总体方案

### 2.1 输入

会话资产目录下：

```text
歌曲.wav / 歌曲.mp3
歌曲.md
人物设计/*.png
场景背景/*.jpg
视频片段/                 # 输出
```

### 2.2 流程

```text
读取音频 + LRC
  → 可选：分离人声（Demucs/UVR）
  → 解析 LRC（行级开口时间、歌词、间奏）
  → 按 LRC 行与最终无缝边界合并成目标 2–10 秒段（完整句可小幅超出），输出切片 + segments.json
  → 逐段生成：
      演唱段：MTV 模板 + 本段人声/原曲切片 + 逐字歌词提示词
      间奏段：MTV 模板 + 本段原曲伴奏切片 + 闭口/B-roll
  → 排序、合并
  → 一般无需重配音；仅音轨异常时整条替换完整原曲
  → 输出最终 MV
```

### 2.3 关键设计决策

| 决策 | 选择 | 理由 |
| --- | --- | --- |
| 歌词对齐 | 直接使用 LRC 行级时间 | 省掉 WhisperX；行级精度足够 H3 分段 |
| 音频锁源 | `MiniMaxH3AddGuide` 音频锚定 | 本机已确认存在该节点，原生可用 |
| 成片音轨 | `CreateVideo.audio` 直接接输入音频 | 避免「模型生成音轨 + 后期换音轨」导致口型错位 |
| 分段驱动音源 | 优先隔离人声；没有人声分离时降级为原曲 | 人声锁源更干净，伴奏会干扰口型 |
| 最终混音 | 合并后整条替换完整原曲 | 时间轴一致，只需混一次，避免逐段拼接爆音 |
| 间奏处理 | 普通 ref2v 无音频 + 闭口/B-roll | 避免 H3 在伴奏段自行乱唱 |
| 模板选择 | 保留 `task: ref2v`，独立模板 ID；模板由设置页全局配置，工具不接受覆盖 | 复用现有模板管理，不新增任务体系 |

---

## 三、专用 MTV 模板设计

### 3.1 模板文件

新增内置模板：

```text
sources/comfy_templates/minimax_h3_video_mtv_ref2v.json
```

- `id`: `minimax_h3_video_mtv_ref2v`
- `name`: `MiniMax H3 MTV 参考图生视频（内置）`
- `media`: `video`
- `task`: `ref2v`
- 其余 `defaults` / `limits` / `reference` 沿用现有 ref2v 模板。

启动时由 `ensure_builtin_templates()` 播种到 `Workspace/comfy_templates/`，设置页「参考图生视频模板」下拉自动出现两套，用户可切换。

### 3.2 节点连接

在现有 ref2v 模板基础上增加 `MiniMaxH3AddGuide`：

```text
136 MiniMaxH3ReferenceToVideo
  ├─ conditioning → 201 AddGuide.positive
  └─ latent       → 201 AddGuide.latent
119 video VAE      → 201 AddGuide.vae
120 audio VAE      → 201 AddGuide.audio_vae
200 LoadAudio      → 201 AddGuide.audio
202 LoadImage      → 201 AddGuide.image   # 段间首帧硬衔接：上一段尾帧（运行时注入）
201 AddGuide.positive → 126 BasicGuider.conditioning
200 LoadAudio      → 130 CreateVideo.audio
121 VAEDecodeAudio # 保留但不接 CreateVideo，或删除
```

`frame_idx` 设为 `0`，即锚定本段首帧。`image` 为 optional 输入，可与 `audio` 同时接入，互不排斥：

- **首段 / 不衔接段**：运行时不传尾帧 → 工具层断开 `202 → 201.image` 连线，孤立节点 `202` 由图剪枝自动清理，行为与未接 image 完全一致（无回归）；
- **非首段**：工具层把上一段真实尾帧上传后注入 `202.image`，`frame_idx=0` 锚定首帧向上一段尾帧衔接，显著改善段间连续性。

详见 `specs/doing/MTV段间首帧硬衔接.md`。

### 3.3 模板元数据

```json
"audio": {
  "conditioning_node": "136",
  "input_prefix": "ref_audios.ref_audio_",
  "index_base": 0,
  "max": 1,
  "audio_vae_node": "120",
  "required": true,
  "lock": true,
  "branch": {"load": "200", "chain": []}
}
```

- `required: true`：应用层硬校验，演唱段必须传音频。
- `lock: true`：应用层语义标记，表示该模板声明音频锚定 + 音轨直通；不传给 ComfyUI。
- `max: 1`：MTV 单段只接一条人声，避免多音频干扰。

MTV 模板还声明首帧衔接能力：

```json
"guide_image": {
  "load_node": "202",
  "input": "image",
  "placeholder": "{{GUIDE_IMAGE}}"
}
```

- 工具层 `comfy_client._detect_guide_image` 优先读该元数据，回退扫描 graph 中含 `GUIDE` 的 `{{...}}` 占位符 `LoadImage`（兼容用户上传模板）；命中则模板支持首帧锚定。
- 传 `first_guide_image` 时上传并替换占位符；未传时断开连线并剪枝；元数据缺失或非法时降级为不支持（不拒绝模板导入）。
- 模板不支持 `guide_image`（普通 `ref2v` 等）或提供方为 DashScope 时，`first_guide_image` 不做锚定，而是**退化为一张参考图并入 `references`**（软约束），并计入参考图数量上限（超限报错）；正文标注「已降级」。`fl2v` / `t2v` 无 `references` 概念，`first_guide_image` 被忽略。

### 3.4 间奏段

间奏段同样切出原曲伴奏切片并走 MTV 模板，避免任务中途切换模板：

- 为间奏段生成 `音频片段/seg_NNN.wav`（取自原曲，不是人声）；
- 传 `audio_url` 与该切片，使用设置页选中的 MTV 模板（内置或用户上传）；
- 提示词明确「无歌词、闭口、B-roll/走位」；
- 模板由用户选择：设置页选 MTV 则全程 MTV；选其他模板时按基础参考图/参考音频能力工作，工具不自动切换模板；
- 参考图仍使用人物设计图与场景图。

模板由设置页全局配置决定（生成前请在设置页选中 MTV 模板），工具不接受按调用覆盖。

### 3.5 4 步 Turbo 加速模板（可选内置模板）

新增一个独立内置模板，与 §3.1 的 20 步版**并存**，互不替换：

```text
sources/comfy_templates/minimax_h3_video_mtv_ref2v_turbo.json
```

- `id` / 文件名：`minimax_h3_video_mtv_ref2v_turbo`
- `name`：`MiniMax H3 MTV 参考图生视频（4 步 Turbo 加速）`
- `media`: `video`、`task`: `ref2v`，与 20 步版共用设置页「参考图生视频模板」下拉
- 除下表外，`defaults` / `limits` / `reference` / `audio` / `guide_image` 与 20 步版完全一致，应用层参数注入、音频锚定、音轨直通、段间首帧衔接逻辑不需要为新模板改动。

| 项 | 20 步版 | 4 步 Turbo 版 |
| --- | --- | --- |
| 采样步数 `124.steps` | 20 | 4 |
| 模型链 | `127 UNETLoader` → `124` / `126` | `127` → `203 LoraLoaderModelOnly` → `124` / `126` |
| 视频 VAE `119` | `minimax_h3_video_vae_fp16` | 保持 `minimax_h3_video_vae_fp16` 不变 |
| 外部依赖 | 无 | `ComfyUI/models/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` |

约束：

- 启用该模板要求 ComfyUI 侧已安装上述 LoRA；缺失时由 ComfyUI 的提交校验直接失败并返回中文原因，不做静默降级，也不自动回退到 20 步版。
- 调度器 `124` 与实际采样引导器 `126` 必须同时接 LoRA 节点 `203`，避免仅修改调度而未让 LoRA 参与去噪。
- 480P、720P、1080P 的支持与原模板一致；1080P 只验收声明和参数映射，不要求在 RTX 4060 Ti 16G 上实机生成。
- 不改变任何按任务解析的默认值：`DEFAULT_BY_TASK["ref2v"]` 仍指向 20 步版，必须在设置页显式选择才会启用加速模板。

---

## 四、AGENTS.md 工作指南设计

AGENTS.md 是软约束，关键项仍需工具层硬校验。建议在现有资产目录 AGENTS.md 基础上改写以下条款。

### 4.1 与现有条款的冲突处理

| 现有条款 | 处理 |
| --- | --- |
| 12.3「严禁写歌词原文，也不得写开口/闭口时间点」 | 改为「歌词必须来自用户提供的 LRC，逐字写入 `<d>`；LRC 行时间只做段边界，不写逐字时间点」 |
| 12.3.1「让模型自行判断开口闭口」 | 改为「按 LRC 行时间与分段边界执行；段内不额外写逐字时间」 |
| 12.4「必须传参考音频」 | 保留，并明确传「本段同号人声切片」，不是整首歌、不是完整混音 |
| 13「每段生成后 replace_video_audio」 | 改为「MTV 模板已音轨直通；仅在模板不可用时用 replace_video_audio 兜底」 |
| 新增「逐段裁剪」 | 每段生成后先按 `segments.json` 精确时长裁剪并替代原视频，再从裁剪后的视频取尾帧；否则帧步进补长会逐段累积，合并后整条替换无法对齐 |

### 4.2 新增条款

1. **LRC 先行**：先解析 LRC，确认行数、首句时间、间奏区间；不得自行编造或补全歌词。
2. **按行分段**：以 LRC 行首为切点，按最终无缝边界（包含句间留白与段尾留白）合并相邻行到目标 2–10 秒（允许为唱完整句小幅超出）；不跨间奏空档合并；禁止固定 15 秒机械切分。
3. **间奏判定**：一句演唱结束到下一句开始的静默空档超过阈值（默认 8 秒）判为间奏，走 MTV、传原曲伴奏切片、闭口/B-roll；超长间奏自动均分成 ≤10 秒子段。
4. **模板选择**：设置页选 MTV 时，演唱段与间奏段统一使用设置页当前选中的 MTV 模板（内置或用户上传），任务中不切换、不硬编码具体 ID；选其他模板时按基础参考图/参考音频能力工作。模板之间相互独立，选谁用谁。
5. **音频输入**：所有段都必须传本段同号切片（演唱段为人声/原曲，间奏段为原曲伴奏）；段号 = 切片号；漏传或错号即无效。
6. **提示词结构**：使用 H3 Full-Reference 六段式；逐字歌词放 `<d>[Chinese] ...</d>`；演唱者用 `(S1)`；音频关系写 `<Audio 1>: fully_copy`。
7. **景别**：中近景/特写、正面或 3/4 脸、嘴部完整入画；避免远景、侧脸、遮挡、手持、快速转头。
8. **身份与图片路径**：人物设计图固定；提示词中每次引用人物设计图、场景背景图，都必须在图片引用后用括号写出实际完整资产相对路径（含目录、文件名与扩展名），与 `references` 逐项对应，不得只写用途、只写文件名或使用占位路径；非首段的上一段真实尾帧**不放入 `references`**，而是通过 `generate_video_references` 的 `first_guide_image` 参数注入 `AddGuide.image`（`frame_idx=0` 锚定首帧），提示词中写明本段第一帧延续该尾帧（机位、景别、构图、人物位置与朝向、手脚姿态、服装和光影不变），生成后抽取首帧核对，衔接不上必须重生成；允许某段不衔接（提示词写 `[[不衔接]]`，此时不传尾帧、段首重新构图）。
9. **衣着一致性（硬性门槛）**：生成前从人物设计图提炼一份唯一的「衣着基准」（款式 / 精确颜色 / 材质 / 层次 / 配饰 / 鞋履），写入分镜清单；`subject_definitions` 与 `retention_analysis` 每段必须逐字复用，不得省略、简写或因场景改写。衣着与基准或上一段任一项不符的片段视为无意义（人物已不是同一人），必须作废重生成，原片不得进入 `merge_videos`。
10. **执行顺序**：解析 → 可选人声分离 → 分段 → 逐段生成 → **逐段裁剪并替代原视频 → 从裁剪后视频取尾帧** → 核对 → 排序合并 → 按需整条替换完整原曲。
11. **失败处理**：音频漏传、段号不匹配、时长超限、模板未选中、衣着不符，直接报错或重生成，不得继续或虚假完成。
12. **逐段裁剪（强制）**：每段生成成功后、生成下一段之前，必须按 `segments.json` 的精确时长 `clip_video` 裁剪，删除原视频并把裁剪件重命名为原文件名；随后对裁剪后的视频 `extract_video_frames(which="last")` 取尾帧，供下一段 `first_guide_image`。不得等全部生成完再统一裁剪，也不得用裁剪前的视频抽尾帧。`clip_video` 按帧对齐（24fps 下误差 ≤1 帧），合并总长应等于各段切片时长之和。

### 4.3 示例提示词骨架

```text
subject_definitions:
<Subject 1> is the singer in <Picture 1>（人物设计/主角.png）
Scene references: <Picture 2>（场景背景/夜街.png）, <Picture 3>（场景背景/雨棚.png）
<Subject 1> outfit baseline (reuse verbatim in every segment, do not shorten or rewrite):
  款式 / 精确颜色 / 材质 / 层次 / 配饰 / 鞋履
<Audio 1> is the isolated vocal stem for this segment.

summary:
[reference generation + audio reuse] ...

retention_analysis:
<Audio 1>: fully_copy - the segment audio is reused unchanged.
<Subject 1> outfit must match the baseline above exactly (款式 / 颜色 / 材质 / 层次 / 配饰 / 鞋履);
  any mismatch means the character is no longer the same person → discard and regenerate.

detailed_description:
[Shot 1] Medium close-up, frontal, static camera. <Subject 1> (S1) sings to camera.
非首段：本段第一帧延续上一段最后一帧（已通过 first_guide_image 注入 AddGuide.image，
不在 references 中重复列出），保持相同机位、景别、构图、人物位置与朝向、手脚姿态、
服装和光影，不重新设计开场构图。
Only the mouth and jaw move; the rest of the body stays stable.
The lyrics are: <d>[Chinese] 本段 LRC 歌词原文</d>.

overall_soundscape: ...
non_diegetic_music: ...
```

---

## 五、工具设计

### 5.1 `parse_lrc`

输入：

```text
parse_lrc(source: str, offset: float = 0, gap_threshold: float = 8.0)
```

职责：

- 读取 `.md`（`utf-8-sig` 优先，回退 `utf-8` / `gbk`），过滤 `[ti:]`、`[ar:]`、`[al:]`、`[by:]` 等标签；
- 仅接受 `.md` 后缀；原始 `.lrc` 文件改后缀后即可直接解析，传 `.lrc` 会明确报错并提示改后缀，不维护第二种歌词编辑格式；
- 过滤「作词/作曲/编曲」等制作信息行；
- 解析 `[mm:ss.xx]` 行级时间（只抽取时间戳行；原始 LRC 文本、转换后的表格 + 代码块均可）；
- 按歌词字数估算每行演唱结束时间 `end`（不超过下一行 `start`），据此计算静默空档；
- 识别「演唱结束 → 下一句开始」空档 > 阈值（默认 8 秒）的间奏区间；
- 支持全局 `offset`（秒）校准，叠加在 LRC 自带 `[offset:]` 之上。

输出：

```json
{
  "title": "猜不透",
  "offset": 0.0,
  "lines": [
    {"index": 1, "start": 27.47, "end": 29.52, "text": "猜不透", "sing_seconds": 2.05}
  ],
  "instrumental_ranges": [[0.0, 27.47], [110.98, 123.64]]
}
```

### 5.2 `separate_vocals`（可选）

```text
separate_vocals(source: str, path: str = "")
```

- 调用 Demucs/UVR，输出 `vocals.wav` 与 `instrumental.wav`；
- 失败时返回明确的中文降级提示，不阻塞后续；
- 未安装依赖时不自动安装，提示用户；
- 与 ComfyUI 同卡运行时必须串行，避免 16G 显存叠加 OOM。

### 5.3 `prepare_mtv_segments`

```text
prepare_mtv_segments(source: str, lrc: str, vocal_source: str = "",
                      min_seconds: float = 2, max_seconds: float = 10,
                      gap_threshold: float = 8, path: str = "")
```

职责：

- 按 LRC 行合并相邻行，按最终无缝边界（含普通句间留白与段尾留白）控制目标段长（多句组合段 ≤ `max_seconds + 2` 秒；单句完整段可超出该目标，但仍受 15 秒硬上限约束）；
- 段首取行 `start` 前 0.1 秒，段尾取末句演唱结束 + 0.2 秒（不越下一段、不超 15 秒硬上限）；
- 间奏段（空档 > 阈值）从上一演唱段的段尾留白之后开始，自动均分成 ≤ `max_seconds` 的 B-roll 子段，并切出原曲伴奏切片，保证每段可直接走 MTV；
- 所有段输出同号音频切片：演唱段有 `vocal_source` 取人声，否则取原曲；间奏段取原曲；仅在提供 `vocal_source` 时额外保留演唱段的 `_original.wav` 原曲切片供兜底，避免无人声分离时重复写两份相同音频；
- 清单中的 `source` / `vocal_source` 保留资产或会话临时文件的相对引用，不写本机绝对路径；
- `path` 为空时输出到会话临时目录 `mtv_segments/<源>/`；`path="."` 时输出到资产根目录；其他值作为资产相对输出目录；
- 切片统一写入输出目录下的 `音频片段/`，`segments.json` 写入输出目录下的 `分段清单/`；
- 输出 `分段清单/segments.json`，标记 `is_instrumental`，每段分配 `segment_id` 与 `vocal_path`（演唱段人声/原曲切片，间奏段原曲伴奏切片）；段清单不绑定模板，模板由设置页当前选中的模板决定。

`segments.json` 示例：

```json
{
  "source": "歌曲.wav",
  "vocal_source": "vocals.wav",
  "segments": [
    {
      "segment_id": "seg_001",
      "start": 27.37,
      "end": 31.47,
      "lyrics": "猜不透",
      "is_instrumental": false,
      "vocal_path": "音频片段/seg_001.wav",
      "original_path": "音频片段/seg_001_original.wav"
    }
  ]
}
```

### 5.4 `generate_video_references` 扩展

增加可选参数：

```text
first_guide_image: str = ""
```

- 使用哪个工作流模板由「设置 → 视频生成模型 → 视频工作流模板」全局决定（配置项 `video_comfy_template_ref2v`），工具不接受按调用覆盖；MTV 生成前请先在设置页选中 MTV 模板；
- 若模板 `audio.required=true`，`audio_url` 必填；段音频时长超过请求视频时长时，工具自动延长视频并保证帧对齐后完整覆盖该段音频（返回正文注明）。`duration` 支持小数秒，MTV 段长按 `segments.json` 的精确值传入（如 6.93）即可，不再被整数截断；生成后仍须按逐段裁剪规则裁回该段音频的精确时长，避免帧步进补长在合并后累积；仅当音频超过模板最长可覆盖时长时才报错，提示先 `split_audio` 拆段；
- 所有段（含间奏）`audio_url` 必填；缺失、为空、文件不存在或段号不匹配直接报错，不得用静音、整曲或其他段切片顶替；
- 模板由用户选择，工具不自动切换：设置页选 MTV 就全程 MTV；选其他模板时按基础参考图/参考音频能力校验，不触发 MTV 必填音频规则；
- `first_guide_image`：上一段真实尾帧的资产相对路径。仅当模板声明支持 `guide_image`（`AddGuide.image`）时生效——上传后注入 `AddGuide.image`，`frame_idx=0` 锚定首帧；当前模板/模型不支持 `AddGuide` 锚定（非 MTV 模板，或 DashScope 提供方）时，自动退化为一张普通参考图并入 `references`（软约束），并在返回正文标注「已降级」，**该衔接帧计入参考图数量上限，超限报错**；传空时断开连线并剪枝（首段 / 不衔接段）。提示词含 `[[不衔接]]` / `[[no_link]]` 等标记时，工具层强制忽略该参数并从提示词剔除标记。

### 5.5 复用现有工具

- `describe_image`：识别场景图；
- `clip_video`：每段生成后按该段音频切片精确时长裁剪，并替代原视频；
- `extract_video_frames`：从裁剪后的上一段视频提取尾帧；
- `sort_media`、`merge_videos`：排序合并；
- `replace_video_audio`：合并后整条替换完整原曲；
- `get_audio_info`：核对段长。

---

## 六、端到端 SOP

1. `get_audio_info` 读取歌曲总时长。
2. 可选 `separate_vocals` 得到人声与伴奏；失败则记录降级。
3. `parse_lrc` + `prepare_mtv_segments` 生成切片与 `segments.json`。
4. 逐段执行：
   - 演唱段：
     - `describe_image` 识别本段场景图；
     - 按 AGENTS.md 写六段式提示词，逐字歌词来自该段 `lyrics`，`subject_definitions`/`retention_analysis` 逐字复用「衣着基准」；
     - 非首段先用 `extract_video_frames` 取上一段**裁剪后**尾帧，作为 `first_guide_image` 传入；`generate_video_references(prompt, references, audio_url=该段人声切片, first_guide_image=上一段尾帧)`（用设置页选中的 MTV 模板）；首段 `first_guide_image` 留空；
     - 落盘 `视频片段/歌曲_seg_NNN_mtv.mp4`。
   - 间奏段：
     - 设置页选中的 MTV 模板 + 本段原曲伴奏切片；间奏默认不衔接，`first_guide_image` 留空（提示词可写 `[[不衔接]]` 明确切镜）；
     - 提示词明确闭口/B-roll；
     - 落盘 `视频片段/歌曲_seg_NNN_broll.mp4`。
   - 每段落盘后立即：按 `segments.json` 精确时长 `clip_video` 裁剪 → `delete_file` 原视频 → `rename_file` 裁剪件为原文件名 → 对裁剪后的视频 `extract_video_frames(which="last")` 取尾帧，供下一段使用。
5. 核对（先核衣着）：衣着与基准及上一段完全一致，任一项不符即作废重生成、不得合并；再核音轨是否直通、口型、人物一致性、稳定性；段间衔接：抽取每段首帧与上一段尾帧对比，机位 / 构图 / 人物位置 / 姿态 / 朝向不连续即重生成（提示词含 `[[不衔接]]` 的段除外）。
6. 全部段裁剪替代后，`sort_media` 确认顺序，`merge_videos` 合并；合并前核对每段时长与切片一致（≤1 帧），总长等于各段切片时长之和。
7. 所有段均为 MTV 直通时跳过重配音；仅当旧清单或某段音轨缺失时，才 `replace_video_audio(source=合并视频, audio_source=完整原曲)` 整条替换。
8. 输出最终 MV，记录模板、段数、耗时。

---

## 七、AddGuide 技术可行性验证设计

### 7.1 验证目标

在接入应用前，先在 ComfyUI 手动验证：

1. `MiniMaxH3AddGuide` 能否正常加载、提交、出片；
2. 音频锚定是否真的改善口型；
3. 音轨直通是否可行；
4. 16G 显存与耗时可接受；
5. AddGuide 不达标时的替代决策。

### 7.2 测试素材

- 歌曲：《猜不透》；
- 片段 1：`0:27.47–0:31.57`「猜不透」（4.1 秒，短句）；
- 片段 2：`0:31.57–0:38.64`「你最近时好时坏的沉默」（7.1 秒，长句）；
- 片段 3：`1:46.34–2:03.64` 间奏（验证闭口/B-roll）；
- 参考图：正面/3/4 脸中近景人物设计图 + 场景图；
- 音频版本：隔离人声、完整混音各一份；
- 分辨率：480P；帧数 124；采样：官方 Ref2V Turbo v0.1 4 步，另做 20 步对照。

### 7.3 实验矩阵

| 编号 | 实验 | 变量 | 观测 | 通过标准 |
| --- | --- | --- | --- | --- |
| V0-1 | 节点连通性 | AddGuide 接入 positive/latent/vae/audio_vae/audio | 是否报错、是否出片 | 能稳定出片，无节点参数错误 |
| V0-2 | 音轨直通 | `CreateVideo.audio` 接 `LoadAudio` | 输出音频波形/ASR 与输入是否一致 | 除 AAC 转码外内容一致，无模型新歌声 |
| V0-3 | 口型锚定 A/B | 普通 ref2v vs AddGuide | SyncNet 偏移、人工逐帧 | 中近景正面偏移 ≤2 帧或肉眼无明显错位 |
| V0-4 | frame_idx | 0 vs 段内开唱帧 | 开唱时机是否变化 | 明确 frame_idx 语义；若无效则固定 0 |
| V0-5 | 多帧串联 | 两个 AddGuide（首帧/尾帧） | 稳定性、身份、闪烁 | 无新增双脸/重影，口型不退化 |
| V0-6 | 人声 vs 全混音 | 隔离人声 / 完整混音 | 口型、动作、稳定性 | 人声不差于混音；记录差异 |
| V0-7 | 分辨率/步数 | 480P 4 步 / 480P 20 步 / 720P | 显存、耗时、口型 | 480P 可接受；720P 记录是否 OOM/超时 |
| V0-8 | 失败模式 | 无音频、音频超长、参考图冲突、舞蹈大动作 | 报错与画面退化 | 应用层能提前拦截；画面退化有记录 |

### 7.4 评价指标

- **口型偏移**：SyncNet / LSE-C，记录平均与最大偏移帧（25fps）；
- **音轨一致性**：波形相关性、ASR 转写比对；
- **人工评分**：1–5 分，重点看乱唱、重复、拖拍、切点自然度；
- **身份一致性**：人脸相似度、抽帧检查；
- **稳定性**：手部、脸部、背景闪烁/重影；
- **性能**：单段耗时、峰值显存。

### 7.5 决策点

| 结果 | 决策 |
| --- | --- |
| AddGuide 口型达标、音轨直通成功 | 进入应用接入 |
| AddGuide 有改善但仍不足 | 评估 `VRGDG_MiniMaxH3AudioDrive` 或 T8 `lock_source`，模板 ID 可替换 |
| 音轨直通失败 | 先解决模板音频链路；暂时保留 `replace_video_audio` 兜底 |
| 16G 耗时不可接受 | 缩短段长、480P、4 步 Turbo；必要时减少段数 |
| 720P OOM | 明确 16G 只支持 480P 主力 |

### 7.6 验证记录模板

```text
实验编号：
模板/节点：
输入素材：
参数（分辨率/帧数/步数/seed）：
输出路径：
音轨一致性：
口型偏移（平均/最大）：
人工评分：
稳定性问题：
耗时/峰值显存：
结论：
```

---

## 八、分阶段落地

### 阶段 0：节点验证（不改应用）

- 在 ComfyUI 手动搭 MTV 模板原型；
- 完成 V0-1 ~ V0-8；
- 产出验证记录与决策。

### 阶段 1：离线分段

- 实现 `parse_lrc`、`prepare_mtv_segments`；
- 用《猜不透》验证行数、间奏、切片边界；
- 不接 ComfyUI，先确认 `segments.json` 正确。

### 阶段 2：应用接入

- 新增 MTV 内置模板；
- `audio.required` 归一化与工具层校验；
- `generate_video_references` 新增 `first_guide_image` 段间硬衔接；模板统一走设置页全局配置，工具不接受覆盖；
- 注册新工具；
- 更新 `prompt_enhancers` 与 AGENTS.md。

### 阶段 3：端到端 A/B

- Baseline：现有链路；
- A：LRC 分段 + 普通 ref2v + 逐字歌词；
- B：LRC 分段 + MTV 模板（AddGuide + 音轨直通）；
- 用 15 秒 3 句对比口型、音轨、耗时。

---

## 九、验收标准

- **AC-1** LRC 解析能过滤标签与制作信息行，输出行级 `start/end/text`。
- **AC-2** 分段边界落在 LRC 行首/停顿，最终无缝边界按目标 2–10 秒控制；为唱完整句可小幅超出，单段不超过 15 秒硬上限。
- **AC-3** 行间空档超过阈值时标记间奏，走 MTV 并传本段原曲伴奏切片，提示词闭口/B-roll；所有段（含间奏）`audio_url` 必填；模板由设置页全局决定。
- **AC-4** 任一模板要求音频时，未传音频或段号不匹配必须报错，不得自动切换或降级为无音频生成。
- **AC-5** MTV 模板成片音轨与输入音频一致（允许 AAC 转码）。
- **AC-6** 中近景正面镜头口型偏移 ≤2 帧或人工无明显错位。
- **AC-7** 人物造型与参考图一致，无新增闪烁、重影、双脸。
- **AC-8** 每段生成后按 `segments.json` 精确时长裁剪并替代原视频（误差 ≤1 帧），尾帧取自裁剪后的视频；合并总长与各段切片时长之和一致。需要兜底时整条替换完整原曲，音画同步，无爆音/半句截断。
- **AC-9** 480P 单段生成耗时被记录；超过设定上限时给出可执行建议。
- **AC-10** 失败时返回中文原因，不虚假声明完成。
- **AC-11** 生成前建立唯一「衣着基准」，每段 `subject_definitions`/`retention_analysis` 逐字复用；任一段衣着（款式/颜色/材质/层次/配饰/鞋履）与基准或上一段不符即作废重生成，原片不得进入 `merge_videos`。
- **AC-12** 提示词每处图片引用后均以括号标注实际完整路径（含目录、文件名与扩展名），且与 `references` 一致；非首段通过 `first_guide_image` 注入上一段真实尾帧锚定首帧（不放入 `references`），生成后核对机位、构图、人物位置、姿态与朝向，衔接不上必须重生成；提示词含 `[[不衔接]]` 的段不传尾帧、不锚定。
- **AC-13** 4 步 Turbo 版 MTV 模板作为独立内置模板随启动播种，与 20 步版并存；其 `reference` / `audio` / `guide_image` / `limits` / `defaults` 与 20 步版逐项一致，仅「步数 4」「LoRA 节点同时接在 UNETLoader 与调度器/实际采样引导器之间」及相关说明文字不同，视频 VAE 仍为 fp16；原 20 步模板的图（无 LoRA 节点、20 步、fp16 视频 VAE）不得被本次改动修改，`DEFAULT_BY_TASK["ref2v"]` 仍指向 20 步版。

---

## 十、涉及文件

| 文件 | 改动 |
| --- | --- |
| `sources/comfy_templates/minimax_h3_video_mtv_ref2v.json` | 新增 MTV 内置模板 |
| `sources/comfy_templates/minimax_h3_video_mtv_ref2v_turbo.json` | 新增 MTV 4 步 Turbo 加速内置模板（与 20 步版并存） |
| `sources/comfy_templates.py` | 模板元数据归一化（`audio.required` / `lock` / `guide_image`） |
| `sources/video/comfy_client.py` | 模板音频必填校验；`guide_image` 能力探测、注入、剪枝与降级 |
| `sources/video/tools.py` | `generate_video_references` 新增 `first_guide_image` 段间硬衔接与音频必填校验；模板走设置页配置，不接受覆盖 |
| `sources/agents/react_agent.py` | 注册 `parse_lrc`、`prepare_mtv_segments`（`separate_vocals` 为可选项，本期不实现） |
| `sources/mtv/`（新模块：`lrc.py` / `tools.py`） | LRC 解析、分段工具实现 |
| `static/app-core.js` | 新增 `parse_lrc` / `prepare_mtv_segments` 中文显示名 |
| `ST/ST测试清单-MTV视频生成.md` | 系统测试清单 |
| `sources/core/prompt_enhancers.py` | H3 MTV 六段式提示词指南 |
| 资产目录 `AGENTS.md` | 改写冲突条款，新增 LRC/模板/音频规则 |
| `test_cases/mtv/` | 单元与端到端用例 |
| `test_cases/video/test_video_turbo_templates.py` | 四套 4 步 Turbo 内置模板的结构、能力保留、三分辨率映射与原模板回归用例 |

---

## 十一、风险与边界

1. **AddGuide 不是锁源**：它是条件引导，可能改善口型但不保证逐音素；需 V0 验证后决定是否升级 AudioDrive。
2. **音轨直通与画面**：把 `CreateVideo.audio` 改成输入音频后，需确认 H3 仍正常生成画面；若模型依赖自身音频 latent，可能出现画面退化。
3. **16G 分段耗时**：段数增加 2–3 倍，总耗时上升；480P + 4 步是现实档位，720P 不作为主力。
4. **人声分离可选**：未安装 Demucs 时用全混音锁源，口型效果会打折，必须在返回中注明降级。
5. **LRC 精度**：行级时间通常 ±0.2–0.5 秒；可能有整体偏移；句尾静音会算入本段。
6. **模板来源**：模板由设置页全局配置，工具不接受段级覆盖；切换 MTV / 普通模板需在设置页操作。
7. **版权**：使用真实歌曲与人物形象时，确认授权。
