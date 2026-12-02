# ComfyUI 生视频接入实现计划

## Context

现有应用已支持 DashScope 视频生成（文生、首尾帧、参考图生视频、编辑、延长）与 ComfyUI 图像生成。需求是在不改动 DashScope 现有行为的前提下，为视频生成新增 ComfyUI 提供方，覆盖 t2v / fl2v / ref2v 三类任务，并支持内置模板 + 用户模板的导入、导出、转换与管理。Spec 已完成并位于 `specs/done/ComfyUI生视频接入.md`（AC-1..AC-41）。

关键约束：参考音频最多 3 段且不走 OSS；首尾帧支持只首帧 / 只尾帧 / 首尾都给；运行时按请求裁剪工作流，不修改磁盘模板；ref2v 内置模板必须使用 `minimax_h3_ref2va_pruned_int8_convrot.safetensors`；导出「ComfyUI(API) 模板」为纯 graph；视频 ComfyUI 地址独立于生图；不在源码内置 API Key，不在 UI 硬编码模型参数上限。

## 实施步骤

### 1. 配置层

- `sources/core/app_config.py`
  - 新增 `VIDEO_PROVIDER_CHOICES = ("dashscope", "comfyui")`。
  - `DEFAULTS` 增加 `video_provider`、`video_comfy_base_url`（默认 `http://127.0.0.1:8188`）、`video_comfy_template_t2v/fl2v/ref2v`（默认三套内置模板 ID）、`video_comfy_gen_timeout`、`video_comfy_submit_timeout`。
  - 新增 ComfyUI 超时档位常量，并在 `_coerce` 中做白名单/URL/模板 ID 校验，非法值回落默认。
- `sources/core/app_core.py`
  - `get_video_config()` 按 `video_provider` 返回：DashScope 分支保持现有字段；ComfyUI 分支返回 `comfy_base_url`、三套模板 ID、`timeout`/`submit_timeout`，不要求 `api_key` 与 `model`。
- `sources/webui/api_config.py`
  - `GET /api/config` 返回新字段及候选档位；`POST /api/config` 用 `_pick` 保存新字段。

### 2. 模板体系（含视频）

- `sources/imggen/comfy_templates.py`
  - `_TASKS_BY_MEDIA["video"] = ("t2v", "fl2v", "ref2v")`，`DEFAULT_BY_TASK` 补默认视频模板。
  - `limits` 归一化增加 `min_frames` / `max_frames` / `frame_step` / `fps` / `resolutions` / `ratios`；视频模板必须声明前三项，`fps` 缺省 24，分辨率/画幅缺省回退系统全集。
  - `reference` 增加 `index_base`（图片 1 基、视频 0 基）；新增 `audio` 与 `frames` 描述归一化与校验。
  - `import_template` 支持 `media=video`、视频 task，并校验音频/帧描述与占位符；非法字段继续中文报错且不落盘。
  - `convert_api_graph` 增加 `media` 参数（默认 image，保持现有行为）：视频模式推断 t2v/fl2v/ref2v，注入 `{{PROMPT}}`/`{{SEED}}`/`{{FRAMES}}`/`{{ASPECT_RATIO}}`/`{{MEGAPIXELS}}`/首尾帧/参考图/参考音频占位符，生成含 `limits`、`reference`、`audio`、`frames` 的草稿。
  - 列表/读取/删除/还原/播种逻辑复用，按 `media` 过滤。
- 新增内置模板（`sources/imggen/comfy_templates/`），从 `C:\Mac\Home\Documents\MinMaxH3工作流备份\*_api_备份.json` 派生，不改原备份：
  - `minimax_h3_video_t2v.json`：首尾帧工作流删除 LoadImage 与 first_frame 连接，占位符化。
  - `minimax_h3_video_fl2v.json`：增加第二个 LoadImage 接 `last_frame`，两图分别 `{{FIRST_FRAME}}` / `{{LAST_FRAME}}`；运行时按输入裁剪节点。
  - `minimax_h3_video_ref2v.json`：UNET 切为 `minimax_h3_ref2va_pruned_int8_convrot.safetensors`，接入 LoadAudio → `ref_audios.ref_audio_0`，参考图占位 `{{REF_IMAGE_1}}`，保留 `audio_vae`，删除孤立节点。
  - 三套均保留 `SaveVideo`，`limits` 为 124..362 帧 / step 17 / 24fps / 720P、1080P / 16:9、9:16、1:1。

### 3. ComfyUI 视频后端

- 新增 `sources/video/comfy_client.py`，复用 `sources/imggen/comfy_client.py` 的传输能力（base URL、HTTP 请求、上传、提交、轮询、WS 进度、打断/测试连接），新增：
  - 图片/音频上传：统一走 `/upload/image`（`type=input`、`overwrite=true`），音频按扩展名设置 MIME，返回可注入 `LoadImage`/`LoadAudio` 的文件名。
  - 图处理：深拷贝模板 graph；按请求裁剪未使用的首帧/尾帧 LoadImage 及连线；按参考图/音频数量克隆分支并映射 `ref_images.ref_image_N`、`ref_audios.ref_audio_N`。
  - 参数换算：秒数 → 帧数（按模板 `min_frames`/`frame_step`/`fps`）；分辨率+画幅 → `ASPECT_RATIO`/`MEGAPIXELS` 或 `WIDTH`/`HEIGHT`；随机/指定种子。
  - 提交、WS/轮询进度（`stage`/`percent`）、取消（注册 `media.cancel` 到 ComfyUI interrupt）。
  - 从 history 输出中定位 `SaveVideo` 产物，返回 `/view?...` 视频 URL 与元数据（帧数、种子、宽高、fps、模板 ID）。
  - 所有能力/范围校验失败抛中文异常，不提交任务。
- 新增 `sources/video/provider.py`（或 tools 内路由）：按 `provider` 选择 `video.client`（DashScope，保持原模块以兼容现有测试）或 `comfy_client`；`edit_video`/`extend_video` 固定 DashScope。

### 4. 工具层

- `sources/video/tools.py`
  - `_config_or_error` 按提供方校验：ComfyUI 校验地址与模板，不要求 Key/模型。
  - `generate_video_frames`：`first_frame` 改为可选，首尾至少一个；空则报「首帧和尾帧至少提供一个」。
  - `generate_video_references`：新增 `audio_urls: list[str]`（≤3），与 `audio_url` 合并，超限报错。
  - ComfyUI 分支：图片解析为本地文件（https 下载到临时文件）；音频校验 1~15 秒、≤15MB、wav/mp3，总时长不超过视频时长；ref2v 提示词无 `<Picture`/`<Audio` 时自动前置标签；调用后沿用 `video_io.download_to_target` 落盘，metadata 增加 provider/模板/帧数/种子/「参考音频仅参与文本编码」提示。
  - 编辑/延长在 ComfyUI 下返回中文提示「当前提供方不支持视频编辑/延长」。
- `sources/video/capabilities.py`：DashScope 画像不变；ComfyUI 能力由当前模板元数据生成（供工具校验与错误提示）。

### 5. WebUI

- `sources/webui/api_config.py` 新增 `/api/video/` 接口（与 `/api/image/` 隔离，媒体参数固定 video）：
  - `GET /api/video/comfy_templates`、`GET/DELETE /api/video/comfy_template`、`POST /api/video/comfy_templates/import|reset`。
  - `POST /api/video/comfy_test`（使用视频 ComfyUI 地址）。
  - `POST /api/video/comfy_convert/upload|export|clear`（支持视频任务）。
- `static/index.html`
  - 视频提供方下拉增加「局域网 ComfyUI」；新增 ComfyUI 字段区（地址+测试、三套模板下拉+刷新、生成/提交超时）。
  - 新增「视频工作流模板管理」与「视频工作流模板转换」两个 details 区块，结构与生图一致，元素 ID 加 `video` 前缀。
- `static/settings.js`
  - 新增 `syncVideoProviderUI`、视频模板列表/下拉/导入/还原/删除/下载/「下载ComfyUI(API)模板」、转换上传/导出/清空、测试连接等函数。
  - `openSettings` 填充新字段；保存 payload 增加新键；恢复默认与 provider 联动同步更新。

### 6. 测试与文档联动（AGENTS.md）

- 更新 `test_cases/imggen/test_comfy_templates.py`：视频 media/task、limits、audio/frames、导入校验、视频转换草稿。
- 新增/扩展 `test_cases/video/`：ComfyUI 配置校验、首/尾帧三种组合、参考图+音频上限、时长帧数对齐、分辨率映射、graph 裁剪与占位符注入、上传/提交/轮询/取消（HTTP 替身）、metadata 与落盘。
- 新增/更新 `test_cases/e2e/` 与 `ST/` 清单中视频 ComfyUI 用例（按 Spec AC-1..AC-41 映射）。
- 实现开始时把 Spec 从 `specs/planning/` 移到 `specs/doing/`，完成验证后移到 `specs/done/`。
- 全量测试：`& "venv-win\Scripts\python.exe" -m pytest`。

## 关键复用点

- 模板播种/列表/导入/转换/还原：`sources/imggen/comfy_templates.py` 现有结构。
- ComfyUI 传输、WS 进度、轮询、取消：`sources/imggen/comfy_client.py` 现有 helper。
- 结果落盘与 metadata：`sources/video/tools.py` 现有 `video_io.download_to_target` 与 `_append_metadata` 流程。
- 设置页模板管理的 DOM/CSS/JS 模式：`static/index.html` 592-630、`static/settings.js` 812-1207。

## 验证

1. 单元测试：`& "venv-win\Scripts\python.exe" -m pytest test_cases/imggen test_cases/video -q`。
2. 全量测试：`& "venv-win\Scripts\python.exe" -m pytest`，要求全绿。
3. 手动联调（可选，需 ComfyUI 可达 `http://192.168.110.74:8188`）：
   - 设置页切到 ComfyUI，测试连接成功，三套内置模板可见，导出/导入/转换可用。
   - t2v：生成带音轨 MP4；fl2v：只首帧、只尾帧、首尾都给各一次；ref2v：1~9 图 + 0~3 音频，验证无 OSS 依赖、进度/取消/结果卡片。
4. 回归：DashScope 视频生成与编辑/延长行为不变，生图 ComfyUI 行为不变。
