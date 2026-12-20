# ComfyUI 生视频接入

## 1. 背景与目标

应用已接入 DashScope 视频生成，并已接入 ComfyUI 的文生图 / 图生图。本特性为视频生成增加 ComfyUI 提供方，覆盖三种生成方式：

- 文生视频（t2v）
- 首尾帧生视频（fl2v，支持只给首帧、只给尾帧、首尾都给）
- 参考图生视频（ref2v，可选 1~3 段参考音频）

目标是把「视频提供方」做成统一接口，通过 DashScope / ComfyUI 两个实现屏蔽差异，尤其是参考音频：DashScope 需要 OSS 暂存，ComfyUI 直接上传到其 input 目录，工具层与调用方不感知。

## 2. 范围

### 2.1 本期范围

- 视频生成提供方新增 `comfyui`，与 `dashscope` 并存。
- ComfyUI 支持 t2v、fl2v、ref2v 三种任务。
- 首尾帧支持三种使用方式：只首帧、只尾帧、首尾帧都给。
- 参考图生视频支持 1~9 张参考图、0~3 段参考音频。
- ComfyUI 参考音频不依赖 OSS，直接上传到 ComfyUI。
- 三套内置视频工作流模板，并允许用户导入 / 转换 / 管理自定义视频模板。
- 视频设置界面、模板管理界面、进度、取消、结果落盘与现有生图体验保持一致。

### 2.2 非目标

- 不做 ComfyUI 的视频编辑、视频延长；`edit_video` / `extend_video` 继续只走 DashScope。
- 不支持参考视频、视频换脸、视频重绘、首尾帧 + 参考图混用。
- 不支持只有参考音频、没有参考图的 ref2v（ComfyUI 节点要求至少一个图像/视频参考）。
- 内置模板不支持超过 9 张参考图、3 段参考音频、15 秒或 362 帧；用户模板的上限由模板自身 `limits` 决定，应用只按模板校验，不保证超出内置范围的生成质量。
- 不自动下载 / 安装 ComfyUI 模型或节点，不管理 ComfyUI 进程。
- 不保证参考音频逐样本复用或严格口型对齐；生成结果仍由模型产出音轨。
- 不改变 DashScope 现有能力、模型画像与 OSS 行为。

## 3. 功能描述

### 3.1 提供方与模式

视频提供方由设置项 `video_provider` 控制：

- `dashscope`：默认值，行为与现状一致。
- `comfyui`：t2v / fl2v / ref2v 走 ComfyUI；`edit_video` / `extend_video` 仍固定走 DashScope，并在工具说明中注明。

任务与工具对应关系：

| 任务 | 工具 | 说明 |
| --- | --- | --- |
| `t2v` | `generate_video` | 仅提示词；DashScope 仍可带 1 段参考音频，ComfyUI 不支持 t2v 参考音频 |
| `fl2v` | `generate_video_frames` | 至少给首帧或尾帧之一；ComfyUI 支持三种组合 |
| `ref2v` | `generate_video_references` | 至少 1 张参考图，可选 0~3 段参考音频 |

能力差异：

| 能力 | DashScope | ComfyUI |
| --- | --- | --- |
| 只首帧 | 支持 | 支持 |
| 只尾帧 | 不支持 | 支持 |
| 首帧 + 尾帧 | 支持 | 支持 |
| 参考图上限 | 按模型画像（wan3.0 为 10） | 按模板，内置 9 |
| 参考音频上限 | 1 段 | 3 段 |
| 参考音频本地文件 | 需 OSS | 直接上传 ComfyUI，无 OSS |
| 固定种子 | 不支持 | 支持 |
| 编辑 / 延长 | 支持 | 不支持 |

### 3.2 文生视频（t2v）

- 输入：提示词、时长、分辨率、画幅、可选种子、可选输出文件名。
- ComfyUI 使用内置 `minimax_h3_video_t2v` 模板，等价于原首尾帧工作流去掉首帧 / 尾帧输入。
- 输出为带音轨的 MP4；分辨率、实际时长、帧数、种子写入视频卡片。
- 提示词为空时报错，不提交工作流。

### 3.3 首尾帧生视频（fl2v）

- 输入：提示词、首帧、尾帧、时长、分辨率、画幅、可选种子。
- 三种组合：
  - 只给首帧：只注入 `first_frame`，删除尾帧 `LoadImage` 节点及连接。
  - 只给尾帧：只注入 `last_frame`，删除首帧 `LoadImage` 节点及连接。
  - 首尾都给：两个都注入。
- 首帧、尾帧都为空时报错，提示「首帧和尾帧至少提供一个」。
- 图片支持本地资产、临时文件、公网 URL；ComfyUI 后端统一上传后使用。
- 首帧按 H3 节点内部规则拉伸到画布，尾帧按 cover-crop 处理，应用不做额外裁剪。

### 3.4 参考图生视频（ref2v）

- 参考图：1~9 张（内置模板上限 9）；至少 1 张，否则报错。
- 参考音频：0~3 段，可选；每段 1~15 秒、≤15MB、仅 wav/mp3。
- 参考音频总时长允许超过显式传入的视频时长：工具自动把视频延长到完整覆盖音频（帧对齐后仍不足时按帧步进向上补足），并在返回正文注明自动延长；仅当音频超过模板最长可覆盖时长时报错，提示缩短音频或拆段生成。
- ComfyUI 必须连接 `audio_vae` 才能让参考音频进入 latent；模板缺少 `audio_vae` 时允许运行，但参考音频只参与文本编码，结果卡片与进度提示中必须注明「参考音频仅参与文本编码」。
- 参考图、参考音频按列表顺序映射到 `ref_images.ref_image_0..N`、`ref_audios.ref_audio_0..N`。
- 提示词标签：
  - 模板为 ref2v 时，若提示词中完全没有 `<Picture` 或 `<Audio` 标签，自动在提示词前追加 `<Picture 1> ... <Picture N> <Audio 1> ... <Audio M>`。
  - 若提示词已包含任意参考标签，则不自动追加，完全按用户写法执行。
- 参考音频只做条件引导，不替换输出音轨；不以「复用原音频」为验收目标。
  - 模板 metadata 可声明 `audio.required` 强制音频、`audio.lock` 标记音轨直通语义；内置 MTV 模板（`minimax_h3_video_mtv_ref2v`）保留 `lock: true` 语义标记以标识「音轨直通 + AddGuide 口型锚定」能力，但不再强制 `required: true`，允许不传音频。
  - **MTV 模板音频链**：模板默认 CreateVideo.audio 接 `VAEDecodeAudio(121)`（接采样器输出，模型原生生成环境音/音效），不再硬接 LoadAudio(200) 直通。运行时根据是否传音频与 `silent` 开关动态改写：
    - **有音频时**：代码把 CreateVideo.audio 改接 LoadAudio（直通用户音频，覆盖模型生成），同时 AddGuide / ReferenceToVideo 的音频条件引导链正常注入；
    - **无音频且未传 `silent` 时**：只断开**条件引导链**（AddGuide.audio / AddGuide.audio_vae / ReferenceToVideo.ref_audios.ref_audio_*），CreateVideo.audio 保持模板默认接 VAEDecodeAudio，让模型按提示词原生生成环境音（如海浪声、风声、城市白噪音等）。提示词中的 `overall_soundscape` 段可用来引导模型生成什么环境音。
    - **`silent=true` 时**：移除 CreateVideo.audio 输入（t2v / fl2v / ref2v 三种任务统一处理），成片完全无音轨——既不会直通参考音频，也不会走 VAEDecodeAudio 的模型生音轨；孤立的音频解码 / 加载节点随后被 `_prune_graph` 清理。`silent=true` 与参考音频同时出现时直接报错「静音模式不能同时传入参考音频」，不提交工作流。
  - 若同时无音频 **且** 无首帧衔接（`first_guide_image` 未传），AddGuide 节点的 image / audio 两个锚定输入会同时为空，而 AddGuide 自身要求至少有一个锚定（ComfyUI 报 "needs an image or an audio to anchor"）。后端此时自动旁路 AddGuide：把 BasicGuider 的 conditioning 输入改写为直接接 ReferenceToVideo 的 cond 输出（跳过 AddGuide），然后从 graph 中删除 AddGuide，后续 `_prune_graph` 清理所有孤立节点。

### 3.5 统一参数与能力校验

- 时长：
  - 内置 `minimax_h3_video_*` 模板固定 5~15 秒，内部按 `17k+5` 帧对齐（124~362 帧）；请求超出报错并给出内置范围，范围内就近对齐，卡片展示实际时长。
  - 用户模板按自身 `limits.min_frames` / `max_frames` / `frame_step` 校验与对齐；超出该模板范围时报错并给出该模板的允许范围，不套用内置 5~15 秒限制。
  - 用户视频模板必须声明 `min_frames` / `max_frames` / `frame_step`；`fps` 可选，缺省 24。工具层统一接收秒数，ComfyUI 后端按模板 `fps` 换算帧数后注入 `{{FRAMES}}`。
  - 对齐规则：以 `min_frames` 为起点、`frame_step` 为步进就近取整；内置模板即 `124 + 17k`（等价于 `17k+5`），结果为 124、141…362。
- 分辨率与画幅：
  - 系统预置分辨率档位为 480P / 720P / 1080P；内置 H3 模板开放 480P / 720P / 1080P，480P 用于显存有限或需要更快出片的场景。
  - 内置模板支持 480P / 720P / 1080P 与 16:9 / 9:16 / 1:1；用户模板可在 `limits.resolutions` / `limits.ratios` 中声明支持的子集，未声明时回退系统预置全集（480P / 720P / 1080P）。
  - 模板使用 `{{ASPECT_RATIO}}` / `{{MEGAPIXELS}}` 时，内置映射为：480P ≈ 0.41 MP，720P ≈ 0.92 MP，1080P ≈ 2.07 MP；16:9 → `16:9 (Widescreen)`，9:16 → `9:16 (Portrait Widescreen)`，1:1 → `1:1 (Square)`。
  - 模板使用 `{{WIDTH}}` / `{{HEIGHT}}` 时，按「分辨率 + 画幅」换算像素：480P 为 854×480 / 480×854 / 480×480，720P 为 1280×720 / 720×1280 / 720×720，1080P 为 1920×1080 / 1080×1920 / 1080×1080。
  - 用户模板直接注入 `{{WIDTH}}` / `{{HEIGHT}}` 时，需自行保证宽高符合目标模型的对齐要求；应用不做模型相关的画布取整。内置 H3 模板使用 `ResolutionSelector`，不直接注入像素。
  - 请求的分辨率或画幅不在模板声明内时报错，并列出该模板支持的枚举。
  - **默认值回退优先级**（`_resolution_values`）：① 用户显式传入的 `resolution` / `ratio` 最高；② 其次 `template.defaults` 中声明的 `ASPECT_RATIO` / `MEGAPIXELS`（或 `WIDTH` / `HEIGHT`）；③ 最后硬编码兜底 `16:9` / `720P`。两个参数都省略时不会再返回空字典，而是从 defaults 读取可用值注入占位符，避免模板中 `{{ASPECT_RATIO}}` / `{{MEGAPIXELS}}` 原样残留导致 ComfyUI 节点提交校验失败。
  - 模板未暴露任何分辨率占位符时，分辨率 / 画幅选择不生效，运行结果中提示「该模板未暴露分辨率参数」。
  - 自定义分辨率标签不在本期范围；需要特殊像素尺寸时，在模板内固定宽高。
  - 工具层 `resolution` / `aspect_ratio` 以字符串接收，由当前后端 / 模板的能力校验；不写死全局枚举，用户模板可在此基础上收窄可选值。
- 种子：ComfyUI 支持 `seed`；未指定时每次生成随机 64 位种子并写入卡片，避免同名提示词重复产出相同结果。DashScope 忽略该参数。
- 能力校验顺序：提示词 → 模式必填项 → 提供方能力 → 时长 / 帧数 → 分辨率 / 画幅 → 图片数量与格式 → 音频数量、格式、大小、时长。
- 校验失败必须返回中文可执行提示，不提交任何远程任务。

### 3.6 提供方路由与统一语义

不新增 `backends/` 包，保持现有模块边界与测试兼容：

- `sources/video/client.py` 继续作为 DashScope 专用客户端，行为与接口不变（现有测试仍直接替换其 `generate_video`）。
- `sources/video/comfy_client.py` 提供 ComfyUI 生成入口，参数与返回语义与 `client.generate_video` 对齐（`video_url` / `elapsed` / 附加元数据）。
- `sources/video/tools.py` 的配置校验与生成入口按 `video_provider` 分派：`dashscope` 走 `client`，`comfyui` 走 `comfy_client`；通用校验、素材准备与中文错误文案在工具层统一。
- ComfyUI 能力由当前模板的 `limits` / `reference` / `audio` / `frames` 生成；DashScope 仍由模型画像生成。
- `edit_video` / `extend_video` 不参与分派，固定 DashScope。

素材准备由后端负责：

- DashScope：本地音频按现有逻辑上传 OSS，任务结束删除；公网 URL 直接使用。
- ComfyUI：图片、音频统一上传到 `/upload/image`（`type=input`、`overwrite=true`），返回文件名注入工作流；无 OSS 依赖。
- 工具层只负责把资产 / 临时文件 / URL 解析为可读的本地文件或 URL，并做通用校验。

工具参数调整：

- `generate_video_frames` 的 `first_frame` 改为可选，允许只传 `last_frame`；原有只传首帧、首尾都传的调用不受影响。
- `generate_video_references` 新增 `audio_urls: list[str]`；保留 `audio_url` 单段参数，两者同时出现时合并，数量上限以当前模板 `audio.max` 声明为准（内置 MiniMax H3 系列模板为 1 段），超过模板或提供方上限则报错。多段音频只作条件引导，不按顺序拼接进成片音轨：模板 `audio.lock` 为真时，`CreateVideo` 直通的只有第一段音频。
- `generate_video` 保持现有参数不变。

### 3.7 ComfyUI 工作流模板

内置模板落入 `sources/comfy_templates/`，随应用播种到 `Workspace/comfy_templates/`：

| 文件 | 模板 ID | media | task | 权重 |
| --- | --- | --- | --- | --- |
| `minimax_h3_video_t2v.json` | `minimax_h3_video_t2v` | video | t2v | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` |
| `minimax_h3_video_fl2v.json` | `minimax_h3_video_fl2v` | video | fl2v | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` |
| `minimax_h3_video_ref2v.json` | `minimax_h3_video_ref2v` | video | ref2v | `minimax_h3_ref2va_pruned_int8_convrot.safetensors` |

公共模型文件：

- CLIP：`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`
- 视频 VAE：`minimax_h3_video_vae_fp16.safetensors`
- 音频 VAE：`minimax_h3_audio_vae_fp32.safetensors`

四套原有生视频模板（含 `minimax_h3_video_mtv_ref2v`）各新增一个独立的 4 步 Turbo 内置模板，原模板保持逐字节不变：

| 新模板文件 | 对应原模板 | LoRA | LoRA 节点 |
| --- | --- | --- | --- |
| `minimax_h3_video_t2v_turbo.json` | `minimax_h3_video_t2v` | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | `106` |
| `minimax_h3_video_fl2v_turbo.json` | `minimax_h3_video_fl2v` | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | `106` |
| `minimax_h3_video_ref2v_turbo.json` | `minimax_h3_video_ref2v` | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | `201` |
| `minimax_h3_video_mtv_ref2v_turbo.json` | `minimax_h3_video_mtv_ref2v` | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | `203` |

- 四张新模板的 `steps` 均为 4，`strength_model=1.0`；LoRA 输出同时接入 `BasicScheduler.model` 与实际去噪使用的 `BasicGuider.model`，不允许只改调度器。
- t2v / fl2v 使用现有 fl2v Turbo LoRA，虽然文件名标称 8 步，本功能仍按用户选择统一为 4 步采样；ref2v / MTV 使用 ref2v 4 步 LoRA。
- 除 `id`、`name`、`description`、采样步数、调度器标题、调度器与引导器模型连线、新增 LoRA 节点外，新模板与原模板逐项一致；视频 VAE 继续使用 fp16。
- 四张新模板均声明并通过现有参数注入逻辑支持 480P、720P、1080P；1080P 验收只要求声明与像素映射正确，不要求在 RTX 4060 Ti 16G 上实机生成。
- 新模板只作为设置页可选项，不改变 `DEFAULT_BY_TASK`；LoRA 缺失时由 ComfyUI 返回校验错误，不静默回退原模板。

模板占位符约定：

| 占位符 | 用途 |
| --- | --- |
| `{{PROMPT}}` | 提示词 |
| `{{SEED}}` | 采样种子 |
| `{{FRAMES}}` | 帧数；内置 H3 模板为 `17k+5`，用户模板按 `limits` 校验 |
| `{{ASPECT_RATIO}}` | `ResolutionSelector.aspect_ratio` |
| `{{MEGAPIXELS}}` | `ResolutionSelector.megapixels` |
| `{{WIDTH}}` / `{{HEIGHT}}` | 无 `ResolutionSelector` 时直接指定宽高 |
| `{{FIRST_FRAME}}` | 首帧 LoadImage 文件名 |
| `{{LAST_FRAME}}` | 尾帧 LoadImage 文件名 |
| `{{REF_IMAGE_1}}`..`{{REF_IMAGE_9}}` | 参考图 LoadImage 文件名 |
| `{{REF_AUDIO_1}}`..`{{REF_AUDIO_3}}` | 参考音频 LoadAudio 文件名 |

内置模板改造要求：

- `t2v`：由原首尾帧工作流删除 LoadImage 与 `first_frame` 连接，保留提示词、帧数、分辨率、`SaveVideo`；提示词、种子、帧数、分辨率改为占位符。
- `fl2v`：在原首尾帧工作流上增加第二个 LoadImage 接 `last_frame`；两个 LoadImage 分别使用 `{{FIRST_FRAME}}`、`{{LAST_FRAME}}`；运行时按实际输入裁剪未使用的节点与连接。
- `ref2v`：由原参考图工作流改造，UNET 切换为 Ref2VA；接入一个 LoadAudio 到 `ref_audios.ref_audio_0`，音频占位符为 `{{REF_AUDIO_1}}`；保留 `audio_vae`；删除未使用的 `TruncateText` 等孤立节点；参考图使用 `{{REF_IMAGE_1}}`。
- 三套模板都必须包含可用的 `SaveVideo`，输出 MP4。

视频模板元数据结构在现有图片模板结构上扩展：

```json
{
  "id": "minimax_h3_video_ref2v",
  "name": "MiniMax H3 参考图生视频",
  "media": "video",
  "task": "ref2v",
  "description": "参考图 + 可选参考音频生成视频",
  "defaults": {
    "FRAMES": 124,
    "ASPECT_RATIO": "16:9 (Widescreen)",
    "MEGAPIXELS": 0.92,
    "SEED": 0
  },
  "limits": {
    "min_frames": 124,
    "max_frames": 362,
    "frame_step": 17,
    "fps": 24,
    "resolutions": ["480P", "720P", "1080P"],
    "ratios": ["16:9", "9:16", "1:1"]
  },
  "reference": {
    "max": 9,
    "conditioning_node": "<节点ID>",
    "input_prefix": "ref_images.ref_image_",
    "index_base": 0,
    "branch": { "load": "<LoadImage节点ID>", "chain": [] }
  },
  "audio": {
    "max": 3,
    "conditioning_node": "<节点ID>",
    "input_prefix": "ref_audios.ref_audio_",
    "index_base": 0,
    "audio_vae_node": "<VAELoader节点ID>",
    "lock": true,
    "branch": { "load": "<LoadAudio节点ID>", "chain": [] }
  },
  "graph": {}
}
```

`fl2v` 额外使用 `frames` 描述：

```json
{
  "frames": {
    "conditioning_node": "<H3节点ID>",
    "first_input": "first_frame",
    "last_input": "last_frame",
    "first_load": "<LoadImage节点ID>",
    "last_load": "<LoadImage节点ID>"
  }
}
```

模板管理器扩展点：

- `media` 已支持 `video`；`task` 增加 `t2v`、`fl2v`、`ref2v`。
- `_TASKS_BY_MEDIA`、`DEFAULT_BY_TASK` 增加视频任务与默认模板。
- `limits` 增加 `min_frames`、`max_frames`、`frame_step`、`fps`、`resolutions`、`ratios`；用户模板必须声明前三项。
- `limits` 是用户模板的必填项；内置模板已声明全部字段。`fps` 缺省 24，`resolutions` / `ratios` 缺省回退系统预置全集。
- `reference` 增加 `index_base`，兼容图片模板的 1 基索引与视频的 0 基索引。
- 新增 `audio`、`frames` 描述归一化与校验。
- 导入、转换、恢复内置、删除、列表、按任务解析沿用现有逻辑。

### 3.8 模板管理与用户自定义模板

- 设置页「工作流模版管理」与生图模板管理保持一致：
  - 列出全部视频模板，显示名称、任务、来源（内置 / 用户）、参考图 / 参考音频能力。
  - 每行先提供「查看」，再提供「还原」（内置）或「删除」（用户）、「下载」、「下载ComfyUI(API)模板」。
  - 提供「导入模板」，支持直接导入包装好的应用模板 JSON。
- 「查看」只解析本地模板 `graph`，不连接 ComfyUI。弹窗逐项列出权重文件名与安装路径，覆盖
  UNET、CLIP、VAE、LoRA、Checkpoint、ControlNet、CLIP Vision、Style Model、超分模型等常见
  加载节点；带子目录的权重保留相对子目录，相同文件名与安装目录去重且保持首次出现顺序，空值、
  节点连接、占位符与非法相对路径不列为权重。文本可用光标选择并经应用现有右键菜单复制；标题栏
  提供与聊天气泡相同的复制图标，一键复制含模板名称的完整列表，无权重时显示明确空状态并禁用复制。
- 权重信息首次查看后缓存到 `Workspace/comfy_templates/.weights/<模板ID>.json`，后续直接读取；
  缓存损坏时自动重新解析并原子替换。内置模板自动升级、手动还原、用户模板删除及重新导入同一 ID
  后同步清理对应缓存，清理失败仅记录日志，不阻断模板操作；缓存写入失败时显示错误，磁盘已满时
  显示明确提示。图片与视频共用解析器和缓存目录，但查看接口必须校验模板 `media`，不得跨媒体读取。
- 「下载」导出完整应用模板（含 `id` / `name` / `media` / `task` / `defaults` / `limits` / `reference` / `audio` / `frames` / `graph`），可再次导入；文件名 `<模板名>.json`。
- 「下载ComfyUI(API)模板」只导出 `graph` 纯节点图，不含应用元数据；占位符原样保留，用户可在 ComfyUI 中替换素材 / 数值后再运行；文件名 `<模板名> (ComfyUI API).json`，可被 ComfyUI 导入，也可再次交给转换工具。
- 设置页「工作流模板转换」栏目：
  - 任务类型下拉：文生视频（`t2v`）、首尾帧生视频（`fl2v`）、参考图生视频（`ref2v`）。
  - 「上传ComfyUI(API)模板」选择本地 JSON；服务端解析并返回推断任务与节点数，前端同步任务类型。
  - 「转换并下载」生成应用模板草稿并下载，草稿固定 `media: video`，`task` 按推断或下拉选择写入；`limits` 缺失项以「待用户填写」标记，用户补全后通过「导入模板」入库；导出任务类型以下拉选择为准，允许用户纠正上传时的推断结果。
  - 支持清空或重新上传覆盖待转换工作流；转换缓存按 `media` 隔离，视频转换不覆盖图片转换的待处理工作流。
- 接口：
  - `GET /api/video/comfy_templates`、`GET /api/video/comfy_template?id=...`、`DELETE /api/video/comfy_template?id=...`、`POST /api/video/comfy_templates/import|reset`。
  - `GET /api/video/comfy_template_weights?id=...` 返回 `{ok, template_id, template_name, media,
    weights}`，`weights` 每项为 `{filename, install_path}`；仅限 `media=video`，不存在或跨媒体
    返回 404，缓存写入失败返回 500 与中文错误。
  - `POST /api/video/comfy_convert/upload|export|clear`。
  - 对外提供视频别名，内部复用图片路由处理逻辑，按 `media=video` 隔离数据。
- 模板管理支持「视频」媒体分类；视频设置区内以独立栏目展示，按 `t2v / fl2v / ref2v` 过滤。
- 内置三套模板不可删除，可「恢复内置」。
- 用户上传视频模板支持两种方式：
  1. 直接导入已包装好的模板（包含 `media`、`task`、`defaults`、`limits`、`reference` / `audio` / `frames`、`graph`）。
  2. 上传 ComfyUI「导出 (API)」原始节点图，由转换器推断任务并注入占位符，生成草稿供用户补全后导入。
- 视频转换器规则：
  - 节点含 `MiniMaxH3ReferenceToVideo` 或 `ref_images` / `ref_audios` 连接 → `ref2v`。
  - 节点含 `MiniMaxH3ImageToVideo` 且 `first_frame` / `last_frame` 有连接 → `fl2v`。
  - 其余 → `t2v`。
  - 提示词、种子、帧数、分辨率、首尾帧、参考图、参考音频尽量替换为占位符；无法识别的数值写「待用户填写」；转换草稿必须补全 `limits.min_frames / max_frames / frame_step`（`fps` 缺省 24）后才能导入。
  - 参考图上限：`MiniMaxH3ReferenceToVideo` 默认 9；其他模板按已连接槽位数推断。
  - 参考音频上限：`MiniMaxH3ReferenceToVideo` 默认 3；其他模板按已连接槽位数推断。
- 导入校验：
  - `media` 必须为 `video`，`task` 必须为 `t2v / fl2v / ref2v`，`name` 必填。
  - 节点图必须是 API 格式，不能是 UI 格式。
  - `defaults` / `limits` 不得残留「待用户填写」占位值。
  - 用户视频模板必须声明 `limits.min_frames` / `max_frames` / `frame_step`，且 `min_frames ≤ max_frames`、`frame_step ≥ 1`；缺失或非法时拒绝导入并提示补全。
  - `limits.fps` 可选（缺省 24，必须大于 0）；`limits.resolutions` / `limits.ratios` 可选，声明时必须是系统预置枚举的非空子集。
  - `t2v` 必须有提示词与帧数注入；`fl2v` 必须至少有一个首/尾帧 LoadImage；`ref2v` 必须至少有一个参考图槽位。
  - `reference.max` 1~9，`audio.max` 1~3，`index_base` 只能为 0 或 1，`branch.load` 必须存在。
  - `frames` 描述的节点与输入必须存在。
- 导入后的模板与内置模板共用同一套选择、回退、删除、恢复逻辑。
- 设置中引用的模板被删除后，运行时按「指定模板 → 内置默认 → 同任务第一个」回退；都没有则报错并提示去模板管理恢复。

### 3.9 设置界面

新增视频 ComfyUI 配置项：

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `video_provider` | `dashscope` | `dashscope` / `comfyui` |
| `video_comfy_base_url` | `http://127.0.0.1:8188` | 独立的视频 ComfyUI 地址，与生图地址互不影响 |
| `video_comfy_template_t2v` | `minimax_h3_video_t2v` | 文生视频模板 |
| `video_comfy_template_fl2v` | `minimax_h3_video_fl2v` | 首尾帧模板 |
| `video_comfy_template_ref2v` | `minimax_h3_video_ref2v` | 参考图模板 |
| `video_comfy_gen_timeout` | `1800` | 整体生成超时（秒），可选 600 / 1200 / 1800 / 3600 / 7200 |
| `video_comfy_submit_timeout` | `60` | 提交阶段 HTTP 超时（秒），可选 30 / 60 / 120 / 300 |

界面行为：

- 视频设置区增加提供方选择；选择 `comfyui` 时展示地址、测试连接、三个模板下拉、两个超时；选择 `dashscope` 时展示现有模型与超时配置。
- 视频设置区增加「工作流模版管理」栏目：列表与按钮布局同图片，包含还原 / 删除、下载、下载ComfyUI(API)模板、导入模板。
- 视频设置区增加「工作流模板转换」栏目：任务类型下拉、上传ComfyUI(API)模板、转换并下载、操作说明；说明中提示补全 `limits` 后再导入。
- 转换栏目展示操作步骤：上传 ComfyUI(API) 模板 → 转换并下载 → 补全「待用户填写」字段（视频还需补全 `limits`）→ 通过模板管理导入。
- 图片模板管理与视频模板管理分栏展示，互不混入；图片模板转换栏目的缓存与视频转换互不影响。
- 图片 ComfyUI 设置保持独立，修改视频地址不影响生图。
- 模板下拉通过模板列表接口按 `media=video&task=...` 过滤；列表为空时提示「暂无模板。点击「导入模板」选择 JSON 文件。」。
- 「测试连接」调用 ComfyUI `/system_stats`，只验证地址可达；模板所需节点与模型文件缺失由提交时的 `/prompt` 校验返回中文节点错误（见 §3.11）。
- 配置保存沿用现有设置接口；非法 `video_provider` 归一为 `dashscope`，非法超时回退默认值，空地址回退默认地址。
- 模板管理接口使用视频别名（`/api/video/comfy_templates`、`/api/video/comfy_template`、`/api/video/comfy_templates/import|reset`、`/api/video/comfy_convert/upload|export|clear`），内部复用图片实现，按 `media=video` 隔离；对应的图片端点 `/api/image/comfy_templates` 固定按 `media=image` 过滤，两端互不混入。

### 3.10 进度、取消与结果落盘

- 进度阶段：`submitting`（上传/提交）、`queued`（排队）、`sampling`（执行，含百分比）、`downloading`、`done` / `canceled` / `failed`；同时展示已用秒数。
- 前端以百分比圆环展示进度：采样阶段使用 ComfyUI 事件中的采样百分比，下载阶段使用已下载字节占比；暂无百分比时回落为不定态旋转环。
- ComfyUI 使用 WebSocket 事件更新 `sampling` 百分比；WebSocket 不可用时由轮询兜底，至少能显示排队 / 采样 / 下载三个阶段。
- 取消：
  - 用户删除会话气泡或停止本轮时，ComfyUI 后端调用 `/interrupt`（带 `client_id`）并停止本地轮询。
  - 取消后不落盘半成品，临时文件清理。
- 下载：
  - 从 `/history/{prompt_id}` 的输出节点取视频文件，通过 `/view` 下载。
  - 下载后用 ffprobe 校验是视频，读取宽高、时长、帧率、是否有音轨。
- 落盘：
  - 默认写会话临时目录，文件名 `video_<时间戳>_<短哈希>.mp4`。
  - 用户要求留档时复制到资产目录，沿用 `save_video_to_assets`。
  - 视频卡片包含：提供方、模式、模板 / 模型、提示词、参考图数量、参考音频数量、帧数、实际时长、分辨率、种子、输出路径、耗时。
- 运行中的任务捕获提交时的提供方与模板，中途修改设置不影响已提交任务。

### 3.11 错误处理与降级

| 场景 | 行为 |
| --- | --- |
| ComfyUI 地址不可达 | 报错并给出地址，提示检查 IP、端口、防火墙与 `--listen` |
| 模板不存在 / 任务不匹配 | 按回退顺序解析；仍失败则提示去模板管理恢复或重新选择 |
| 模型文件或节点缺失 | 提交时由 ComfyUI `/prompt` 校验，返回节点错误清单（最多 500 字） |
| 工作流校验失败 | 展示 `/prompt` 返回的节点错误，最多 500 字 |
| 执行失败 / OOM | 展示 ComfyUI 返回的错误摘要 |
| 排队过久 / 超时 | 提示当前超时设置，建议调大 `video_comfy_gen_timeout` 或检查队列；同时尽力终止该 prompt（排队中删除、运行中中断），释放 ComfyUI 资源 |
| 取消 | 状态置为已取消，不产生结果文件 |
| 参考音频超过视频时长 | 报错并给出音频时长与视频时长 |
| 模板缺 `audio_vae` | 允许运行，但在结果卡片提示参考音频仅参与文本编码 |
| WebSocket 不可用 | 自动降级为轮询，不阻塞生成 |
| DashScope 本地音频且未配置 OSS | 保持现有报错与提示 |

### 3.12 安全与兼容

- 视频 ComfyUI 地址只允许 http / https；非法地址保存时回退默认值。
- 上传文件使用内容哈希文件名，过滤路径分隔符，禁止路径穿越；音频只接受 wav / mp3，单文件 ≤15MB。
- 用户导入的工作流会在 ComfyUI 上执行，界面需提示「仅导入可信工作流」。
- 模板 ID 继续以文件名作为唯一标识，只允许 `[A-Za-z0-9_-]`。
- DashScope 行为保持不变：模型画像、参数就近降级、OSS 临时音频、编辑 / 延长均不受影响。
- 生图 ComfyUI 配置、模板、接口和测试不受影响；视频模板与图片模板通过 `media` 隔离。
- 切换 `video_provider` 不清空另一提供方的配置；切回后仍可沿用。

## 4. 验收标准

- **AC-1** 设置项 `video_provider` 支持 `dashscope` 与 `comfyui`，默认 `dashscope`；`video_comfy_base_url` 为独立地址，默认 `http://127.0.0.1:8188`；保存后重启应用仍生效。
- **AC-2** 当 `video_provider=comfyui` 时，`generate_video`、`generate_video_frames`、`generate_video_references` 使用 ComfyUI；`edit_video`、`extend_video` 仍使用 DashScope。
- **AC-3** 选择 ComfyUI 后，文生视频能按提示词、时长、分辨率、画幅生成 MP4，卡片包含提供方、帧数、实际时长、分辨率、种子。
- **AC-4** 首尾帧只给首帧时，只注入 `first_frame`，尾帧 LoadImage 节点及连接被移除，生成成功。
- **AC-5** 首尾帧只给尾帧时，只注入 `last_frame`，首帧 LoadImage 节点及连接被移除，生成成功。
- **AC-6** 首尾帧同时提供时，两个输入都注入，生成成功。
- **AC-7** 首帧、尾帧都为空时，返回「首帧和尾帧至少提供一个」，不提交工作流。
- **AC-8** 内置模板时长在 5~15 秒内按 17k+5 帧就近对齐；5 秒映射 124 帧，15 秒映射 362 帧；卡片展示实际时长；超出范围返回内置允许范围错误。
- **AC-9** 内置模板的 480P / 720P / 1080P 与 16:9 / 9:16 / 1:1 能正确映射到 `ResolutionSelector`；用户模板声明的 `resolutions` / `ratios` 子集能被正确限制；输出视频宽高与选择一致或在模型对齐误差内。
- **AC-10** 未指定种子时每次生成使用不同随机种子；指定种子时结果可复现；卡片记录种子。
- **AC-11** 参考图生视频给 1 张参考图时生成成功，提示词自动补 `<Picture 1>`。
- **AC-12** 参考图最多接受 9 张；第 10 张被拒绝并提示上限。
- **AC-13** 参考图生视频不给参考图时报错，不提交工作流。
- **AC-14** 参考图生视频 0 段参考音频时正常生成。
- **AC-15** 参考图生视频给 1 / 2 / 3 段参考音频时均生成成功，音频按顺序映射到 `ref_audio_0..2`。
- **AC-16** 参考音频超过 3 段时被拒绝并提示上限。
- **AC-17** 参考音频格式不是 wav/mp3、超过 15MB、短于 1 秒或长于 15 秒时被拒绝并给出具体原因。
- **AC-18** ComfyUI 参考音频在未配置 OSS 的情况下可用，且不产生任何 OSS 对象。
- **AC-19** 参考音频总时长超过请求视频时长时，工具自动把视频时长延长到不小于音频时长，并保证帧对齐后仍完整覆盖音频；返回正文注明「已自动把视频延长…」。`duration` 支持小数秒（如 6.93），按精确段长传入时不发生整数截断。未指定时长且传了参考音频时按音频时长生成并注明。仅当音频超过模板最长可覆盖时长时才被拒绝，提示缩短音频或拆段生成。
- **AC-20** 提示词已包含 `<Picture` / `<Audio` 标签时不自动追加；完全不含标签时按参考顺序自动追加全部标签。
- **AC-21** 模板缺少 `audio_vae` 且用户提供参考音频时，生成可完成，但结果卡片明确提示「参考音频仅参与文本编码」。
- **AC-22** 全部内置视频模板随应用首次启动播种到 `Workspace/comfy_templates`；与种子一致的同名副本不动，内容不一致的旧版自动升级并把旧副本备份到 `backup/`；可恢复内置；内置模板不可删除。
- **AC-23** 设置页能按 `t2v / fl2v / ref2v` 列出视频模板；切换媒体分类不会混入图片模板。
- **AC-24** 用户可直接导入包装好的视频模板；媒体、任务、名称、占位符、`limits`、参考 / 音频 / 帧描述非法时被拒绝并给出中文原因。
- **AC-25** 用户上传视频 API 工作流后，转换器能推断 `t2v / fl2v / ref2v`，注入提示词、种子、帧数、分辨率、首尾帧、参考图、参考音频占位符，生成可编辑草稿。
- **AC-26** 视频模板转换对 `MiniMaxH3ReferenceToVideo` 默认参考图上限 9、参考音频上限 3；对其他模板按已连接槽位推断。
- **AC-27** 模板引用的节点或模型文件不存在时，提交返回中文节点错误清单（最多 500 字）；地址不可达由「测试连接」提前发现。
- **AC-28** 生成过程中进度依次体现提交、排队、采样、下载；采样阶段显示百分比圆环，下载阶段显示下载百分比；WebSocket 不可用时仍能通过轮询更新阶段。
- **AC-29** 取消生成会中断 ComfyUI 当前任务，状态置为已取消，不落盘半成品。
- **AC-30** 生成结果落盘为可播放视频，ffprobe 能读出宽高、时长、帧率、音轨；保存到资产目录成功。
- **AC-31** ComfyUI 地址不可达、工作流校验失败、执行失败、超时、无输出等场景均返回中文可执行提示，不产生脏数据；超时后尽力从 `/queue` 删除或中断该视频 prompt，避免继续占用 GPU。
- **AC-32** DashScope 的文生视频、首尾帧、参考图、参考音频、编辑、延长行为与改动前一致；OSS 临时音频清理仍生效。
- **AC-33** 视频 ComfyUI 地址与生图 ComfyUI 地址互不影响；修改视频地址不改变生图设置。
- **AC-34** 用户视频模板按自身 `min_frames` / `max_frames` / `frame_step` 校验与对齐；超出模板范围时报错并列出该模板的允许范围；不套用内置 5~15 秒限制。
- **AC-35** 用户模板声明 `resolutions` / `ratios` 子集后，只接受声明范围内取值；未声明时回退系统预置全集（480P / 720P / 1080P）；模板未暴露分辨率占位符时提示「该模板未暴露分辨率参数」。
- **AC-36** 用户视频模板缺少 `min_frames` / `max_frames` / `frame_step`，或 `fps` / `resolutions` / `ratios` 非法时，导入被拒绝并提示补全。
- **AC-37** 视频模板管理列出全部视频模板，内置模板提供「查看」「还原」、用户模板提供「查看」「删除」，均提供「下载」「下载ComfyUI(API)模板」和「导入模板」。
- **AC-38** 「下载」导出完整应用模板（含元数据与 graph）；「下载ComfyUI(API)模板」只导出纯 `graph`，不含 `id` / `name` / `media` / `task` / `limits` 等元数据，占位符原样保留，导出文件可被 ComfyUI 导入或再次进入转换工具。
- **AC-39** 视频模板转换栏目支持 `t2v / fl2v / ref2v` 任务类型，上传 ComfyUI(API) JSON 后能推断任务并生成 `media=video`、任务正确的可下载草稿；非法 JSON、UI 格式、缺失关键节点时返回中文错误。
- **AC-40** 视频转换草稿中的 `limits` 缺失项以「待用户填写」标记，补全前导入被拒绝；视频与图片的待转换缓存互相隔离，清空 / 重新上传只影响当前媒体。
- **AC-41** 新增与修改的测试全部通过，生图相关既有测试不受影响。
- **AC-42** 三个生成工具均支持 `silent` 参数：`silent=true` 时成片完全无音轨（ComfyUI 侧 t2v / fl2v / ref2v 及用户上传的自定义视频模板统一移除视频合成/保存节点的音轨输入，覆盖 `CreateVideo`、`VHS_VideoCombine`、各类 `*VideoCombine*`、`SaveVideo`、`SaveWEBM`、自定义 `Save*` 视频节点及 `audio_input` 等变体输入；DashScope 接入在落盘后用 ffmpeg 去音轨）；`silent=true` 与参考音频同时传入时返回中文错误且不提交；无音频且未传 `silent` 时成片仍带模型生成的环境音，与改动前一致。
- **AC-43** 图片与视频模板管理互不混入：`GET /api/image/comfy_templates` 固定按 `media=image` 过滤、仅返回图像模板；`GET /api/video/comfy_templates` 固定按 `media=video` 过滤、仅返回视频模板。
- **AC-44** 新增 `minimax_h3_video_t2v_turbo`、`minimax_h3_video_fl2v_turbo`、`minimax_h3_video_ref2v_turbo`、`minimax_h3_video_mtv_ref2v_turbo` 四张内置模板并自动播种，分别与四张原模板并存；每张恰有一个指定 Turbo LoRA，`steps=4`，调度器与引导器均接 LoRA 输出；原模板仍为 20 步、无 LoRA，默认模板配置不变。
- **AC-45** 四张 Turbo 模板继承原模板的 `defaults`、`limits`、`reference`、`audio`、`frames`、`guide_image`（按原模板是否存在）与占位符，均支持 480P / 720P / 1080P；分辨率经 `ResolutionSelector` 的 `megapixels` 注入（480P / 720P / 1080P 分别为 0.41 / 0.92 / 2.07），实际像素由 ComfyUI 按 `multiple=32` 取整决定：16:9 下 480P 实机出片为 **864×480**（不是按 `{{WIDTH}}` / `{{HEIGHT}}` 换算的 854×480），720P / 1080P 为 1280×720 / 1920×1080。1080P 不做 4060 Ti 实机生成验收。
- **AC-46** 所有图片、视频内置模板的唯一源码播种目录为 `sources/comfy_templates/`；模板管理器、测试及两个 PyInstaller 配置均使用该目录，不再引用 `sources/imggen/comfy_templates/`；运行时用户模板目录仍为 `Workspace/comfy_templates/`。
- **AC-47** 视频模板内置行在「还原」前、用户行在「删除」前均有「查看」；弹窗逐项显示去重后的
  权重文件名与安装路径，文本可选择、可右键复制，整体复制图标及成功反馈与聊天气泡一致，空列表
  显示明确提示且禁用复制。
- **AC-48** 首次查看原子写入 `.weights/<模板ID>.json`，后续读取不重复解析，损坏缓存自动重建；
  内置自动升级、手动还原、用户删除和重新导入同 ID 后缓存被清理，缓存清理失败不影响模板操作。
- **AC-49** `GET /api/video/comfy_template_weights?id=` 仅解析本地 `graph`，返回模板名称及
  `{filename, install_path}` 列表；不存在或跨媒体请求返回 404，不连接 ComfyUI，缓存写入失败
  与磁盘已满返回明确错误。

## 5. 测试用例映射建议

| 用例文件 | 覆盖验收标准 |
| --- | --- |
| `test_cases/video/test_comfy_video_config.py` | AC-1、AC-33 |
| `test_cases/video/test_video_provider_routing.py` | AC-2、AC-3、AC-7、AC-32 |
| `test_cases/video/test_comfy_video_core.py` | AC-4~AC-6、AC-8~AC-11、AC-14、AC-15、AC-20、AC-28~AC-31、AC-42 |
| `test_cases/video/test_comfy_video_runtime.py` | AC-3~AC-7、AC-11、AC-14~AC-21、AC-28~AC-31、AC-42 |
| `test_cases/video/test_comfy_video_templates.py` | AC-22~AC-26、AC-34~AC-39 |
| `test_cases/video/test_comfy_video_webapi.py` | AC-40 |
| `test_cases/video/test_video_local_audio.py` | AC-42 |
| `test_cases/mtv/test_mtv_tools.py` | AC-42 |
| `test_cases/video/test_video_turbo_templates.py` | AC-22、AC-44~AC-46 |
| `test_cases/imggen/test_comfy_templates.py` | AC-22~AC-26、AC-36、AC-39、AC-40、AC-48 |
| `test_cases/imggen/test_comfy_weights.py`、`test_cases/webui/test_settings_comfy_weights.py` | AC-47~AC-49 |
| `test_cases/`（全量） | AC-41 |
| `ST/ST测试清单-ComfyUI生视频.md` | 全部 AC 的真机抽样验证 |

## 6. 涉及文件

### 6.1 新增

- `sources/imggen/comfy_weights.py`：图片 / 视频共用的权重解析与 `.weights` 持久化缓存。
- `test_cases/imggen/test_comfy_weights.py`、`test_cases/webui/test_settings_comfy_weights.py`：解析、缓存、接口与前端查看交互测试。
- `sources/video/comfy_client.py`：ComfyUI 视频传输封装（模板注入、素材上传、裁剪、提交、进度、取消、结果解析），复用 `sources/imggen/comfy_client.py` 的 HTTP / WebSocket 能力。
- `sources/comfy_templates/minimax_h3_video_t2v.json`：内置文生视频模板。
- `sources/comfy_templates/minimax_h3_video_fl2v.json`：内置首尾帧模板。
- `sources/comfy_templates/minimax_h3_video_ref2v.json`：内置参考图模板。
- `sources/comfy_templates/minimax_h3_video_t2v_turbo.json`：内置文生视频 4 步 Turbo 模板。
- `sources/comfy_templates/minimax_h3_video_fl2v_turbo.json`：内置首尾帧 4 步 Turbo 模板。
- `sources/comfy_templates/minimax_h3_video_ref2v_turbo.json`：内置参考图 4 步 Turbo 模板。
- `sources/comfy_templates/minimax_h3_video_mtv_ref2v_turbo.json`：内置 MTV 参考图 4 步 Turbo 模板。
- `test_cases/video/test_video_turbo_templates.py`：四模板结构、播种、原模板回归、三分辨率映射与新目录测试。
- `test_cases/video/test_comfy_video_config.py`
- `test_cases/video/test_video_provider_routing.py`
- `test_cases/video/test_comfy_video_core.py`
- `test_cases/video/test_comfy_video_runtime.py`
- `test_cases/video/test_comfy_video_templates.py`
- `test_cases/video/test_comfy_video_webapi.py`
- `ST/ST测试清单-ComfyUI生视频.md`

### 6.2 修改

- `sources/video/tools.py`：工具参数（尾帧可选、多参考音频）、提供方路由、通用校验、编辑 / 延长固定 DashScope、视频指南更新。
- `sources/video/client.py`：保持 DashScope 专用客户端不变，仅供工具层按提供方调用。
- `sources/comfy_templates.py`：视频任务、默认模板、`index_base`、`audio` / `frames` 描述、`limits`（帧数 / 帧率 / 分辨率 / 画幅）、视频转换器、导入与转换校验。
- `sources/core/app_config.py`：新增视频 ComfyUI 配置键、默认值、归一化与选择校验；放开 `video_provider`。
- `sources/core/app_core.py`：`get_video_config()` 按提供方返回 DashScope 或 ComfyUI 配置。
- `sources/webui/api_config.py`：视频 ComfyUI 配置读写、视频模板列表 / 详情 / 删除 / 导入 / 恢复 / 测试连接接口，以及视频模板转换的上传 / 导出 / 清空接口；转换缓存按媒体隔离。
- `static/settings.js`：视频提供方与 ComfyUI 视频设置区、视频模板管理栏目（下载、下载ComfyUI(API)模板、导入、还原 / 删除）、视频模板转换栏目、模板下拉、测试连接。
- `static/index.html`：视频设置区、视频模板管理 / 转换栏目 DOM 与入口。
- `test_cases/imggen/test_comfy_templates.py`：视频 media / task 与导入错误断言同步。
- `specs/done/视频生成.md`：补充提供方与 ComfyUI 能力边界。
- `specs/done/参考音频分段成片与OSS媒体托管.md`：补充 ComfyUI 参考音频不走 OSS 的差异。

### 6.3 依赖与运行

- ComfyUI 需具备 `MiniMaxH3ImageToVideo`、`MiniMaxH3ReferenceToVideo`、`LoadAudio`、`SaveVideo`、`ResolutionSelector`、`ComfyMathExpression` 等节点；当前局域网节点 `http://192.168.110.74:8188`（0.46.2）已满足。
- 模型文件：FL2VA、Ref2VA、Qwen3VL CLIP、视频 VAE、音频 VAE，文件名校验以上表为准。
- 参考音频上传使用 ComfyUI `/upload/image`，不使用 OSS；ComfyUI 无删除接口，上传文件以内容哈希命名并覆盖同名文件，允许在 input 目录留存。

## 7. 相关能力：视频超分

- 视频超分是独立的 ComfyUI 工作流与工具，规格见 `specs/done/视频超分工具.md`。
- 超分使用独立模板 `seedvr2_video_upscale`（`media=video`、`task=upscale`），不复用本文的 t2v / fl2v / ref2v 模板。
- 超分工具 `upscale_video` 只依赖 `video_comfy_base_url`，不受 `video_provider` 影响；本文的生视频、视频编辑、视频延长行为与配置保持不变。
- 超分配置键独立：`video_comfy_template_upscale`、`video_upscale_gen_timeout`、`video_upscale_submit_timeout`。

