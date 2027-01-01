# ComfyUI 生图接入

> 关联 Spec：《图像生成模型配置.md》（配置与模型选择）、《图像生成与编辑工具.md》
> （文生图/图生图工具、异步转同步、聊天呈现）。本篇新增一条与 DashScope 并列的
> 局域网 ComfyUI 图像生成通道，并提供可安装 / 管理 / 选用的工作流模板体系，
> 为后续视频生成 / 编辑模板预留扩展位。

## 一、功能描述

### 1. 概述

在现有 DashScope 图像生成之外，新增「ComfyUI（局域网）」提供方：通过 IP 地址接入
局域网内运行 ComfyUI 的机器（默认端口 8188），复用现有 `generate_image` / `edit_image`
工具、会话临时/资产落盘、聊天图片卡片与进度圈/实时百分比，实现文生图与图生图。

核心原则：

- **用户不接触工作流**：软件内置 MiniMax-H3-Image 模板，用户只需填地址、prompt、
  尺寸、参考图即可出图，体验与 DashScope 一致。
- **执行的是应用内的模板**：本地 ComfyUI 的 `/prompt` 只执行「调用方发过去的节点图」，
  不会按名字选用 ComfyUI 自带模板库。应用内置模板就是用户导出并已调通的 API 图的副本。
- **模板可扩展**：提供模板管理能力，用户可导入、查看、删除、选用自己的模板；
  模板按「媒体类型 + 任务类型」分类，后续视频生成 / 编辑复用同一套体系。
- **模型能力由模板描述**：参考图上限、最小分辨率、尺寸步进等均由模板元数据声明，
  不写死在代码里，换模型 / 换模板时能力自动变化。
- **轻量**：纯 HTTP + `requests` 轮询，不引入 WebSocket、Pillow、OpenCV 等新依赖。

> 技术事实：本地 ComfyUI 没有「按模型名直接生图」的接口，最小调用单元是节点图
> （API 格式工作流）。本方案通过「内置模板 + 模板管理」把工作流透明化，用户无感知。

### 2. 配置项

| 配置键 | 类型/取值 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `image_provider` | `dashscope` \| `comfyui` | `dashscope` | 图像生成提供方；非法值归一为 `dashscope` |
| `image_comfy_base_url` | 字符串 | `http://127.0.0.1:8188` | ComfyUI 地址（局域网填 `http://<IP>:8188`），去尾部 `/` |
| `image_comfy_template_t2i` | 模板 ID | `minimax_h3_image_t2i` | 文生图选用的模板 ID |
| `image_comfy_template_i2i` | 模板 ID | `minimax_h3_image_edit` | 图生图选用的模板 ID |
| `image_comfy_enable_pe` | 布尔 | `false` | 是否启用模板内的 Prompt Expander（提示词扩写） |
| `image_comfy_gen_timeout` | 整数秒（300/600/900/1200/1500/1800） | `300` | ComfyUI 文生图单次最大等待时间 |
| `image_comfy_edit_timeout` | 整数秒（300/600/900/1200/1500/1800） | `300` | ComfyUI 图生图单次最大等待时间 |

- `image_model` / `image_edit_model` / `image_dashscope_api_key` 在 `comfyui` 下不生效，
  但保留其值与设置页控件（切回 dashscope 时立即可用）。
- `image_gen_timeout` / `image_edit_timeout` 归 DashScope 使用；
  `image_comfy_gen_timeout` / `image_comfy_edit_timeout` 归 ComfyUI 使用。
  两组独立保存、互不影响，运行时按 `image_provider` 取对应的一组。
- PE 默认关闭：开启后模板内的文本模型会改写提示词，可能偏离用户原意；默认关闭可保证
  「提示词原样进入图像模型」。
- 模板 ID 为空或指向不存在的模板时，运行时回退到同类内置默认模板；仍不存在则报
  「未找到可用的 ComfyUI 模板」。

### 3. 模板体系与存储

目录：

| 目录 | 归属 | 说明 |
| --- | --- | --- |
| `sources/comfy_templates/` | 内置播种源 | 随应用分发，只读；PyInstaller 作为数据文件收集，仅用于首次播种与恢复 |
| `Workspace/comfy_templates/` | 运行时唯一目录 | 内置模板播种到这里；用户导入的模板也在这里；列表/读取/删除都只扫这个目录 |

模板文件统一为**包装结构**的 JSON：

```json
{
  "id": "minimax_h3_image_t2i",
  "name": "MiniMax-H3-Image 文生图",
  "media": "image",
  "task": "t2i",
  "description": "官方模板：16:9、4.2MP、6 步、CFG=1；PE 默认关闭",
  "defaults": {"WIDTH": 2752, "HEIGHT": 1536, "OUT_WIDTH": 2752, "OUT_HEIGHT": 1536,
               "ENABLE_PE": false},
  "limits": {"min_pixels": 4000000, "max_pixels": 16777216, "min_side": 512,
             "max_side": 16384, "step": 32},
  "reference": null,
  "graph": { "23:24": {"class_type": "PrimitiveStringMultiline",
                        "inputs": {"value": "{{PROMPT}}"}} }
}
```

字段说明：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 模板 ID / 文件名；只允许 `[A-Za-z0-9_-]`，长度 1~64 |
| `name` | 是 | 展示名 |
| `media` | 是 | `image`（当前）/ `video`（预留） |
| `task` | 是 | `t2i` / `i2i`（当前）；`t2v` / `i2v`（预留） |
| `defaults` | 否 | 占位符默认值；`size` 为空或未提供该参数时使用 |
| `limits` | 否 | 尺寸限制：`min_pixels` / `max_pixels` / `min_side` / `max_side` / `step` |
| `reference` | 否 | 参考图能力描述：`max` 为模板级模型上限、`branch` 为分支克隆信息；为 `null` 表示不支持参考图 |
| `graph` | 是 | ComfyUI「Export (API)」导出的节点图 |

- 导入的文件必须是包装结构（含 `name` / `media` / `task` / `graph`）；只有裸 API 图、
  缺少元数据的文件会被拒绝（提示缺少对应字段）。
- 内置模板在 UI 中不可删除；仅「还原」允许用应用资源覆盖。
  用户模板导入时与现有 ID 冲突则自动追加 `-2`、`-3`。
- 手工安装（资源管理器拷贝）：把模板 JSON 直接拷进 `Workspace/comfy_templates/`
  即视为用户模板，无需重启应用。**运行时 ID 以文件名为准**，文件内部的 `id`
  字段被忽略——避免手工拷贝时内部 id 与文件名不一致，出现「列表可见但删除失败」
  或「同名互相遮蔽」。文件名只允许 `[A-Za-z0-9_-]`；含中文、空格等字符时自动
  归一为合法 ID；归一后重名自动追加 `-2`、`-3`。内置模板文件名恒等于内置 ID，
  仍不可删除。
- 未声明 `limits` 的用户模板不做分辨率保护；未声明 `reference` 的用户模板按
  graph 中已连接的 `images.image_n` 数量作为上限。
- `reference.max` 是模板级配置，不是全局常量：不同模型模板可声明不同上限，
  切换模板后运行时上限自动变化。

#### 3.1 打包与运行时路径（macOS / Windows）

两端都用 PyInstaller **onedir** 打包，内置模板作为只读播种源随应用分发：

| 平台 | 构建配置 | 运行时资源根 | 内置播种源位置 |
| --- | --- | --- | --- |
| macOS | `launcher.spec` | `sys._MEIPASS`（`猫工坊.app/Contents/Frameworks`） | `<资源根>/sources/comfy_templates/` |
| Windows | `launcher_win.spec` | `sys._MEIPASS`（`猫工坊/_internal`） | `<资源根>/sources/comfy_templates/` |
| 源码 | — | 项目根 `PROJECT_ROOT` | `sources/comfy_templates/` |

- 两份 spec 的 `datas` 都要加入
  `("sources/comfy_templates", "sources/comfy_templates")`；
  `hiddenimports` 加入 `sources.imggen`、`sources.imggen.comfy_templates`、
  `sources.imggen.comfy_client`。
- 代码统一用 `sources.core.paths.RESOURCE_DIR / "sources/comfy_templates"`
  定位内置播种源；frozen 模式下不依赖 `__file__` 或 `PROJECT_ROOT`。
- macOS `.app` 可能被签名或放在只读卷：**绝不写入 `Contents/`**。
- Windows 是免安装目录，模板随 `dist/猫工坊/` 一起复制即可，不需要注册表或安装器。
- 打包脚本 `build_mac.sh` / `build_win.sh` 不需要改动，继续分别调用两份 spec。
- 运行期**只读取 `Workspace/comfy_templates/`**；`RESOURCE_DIR` 仅由
  `ensure_builtin_templates()` 与 `reset_builtin_template()` 使用。

#### 3.2 启动：内置模板播种与升级

- 应用启动（或首次访问模板）时调用 `ensure_builtin_templates()`：
  遍历 `RESOURCE_DIR/sources/comfy_templates/`，把 **Workspace 中不存在的**
  内置模板文件复制到 `Workspace/comfy_templates/`。
- 启动钩子：`launcher.main()` 在 Workspace 骨架创建后调用一次
  `ensure_builtin_templates()`；失败只记录日志，不阻塞应用启动。
  模板列表接口在返回前也会再 ensure 一次，覆盖旧版本 Workspace 的情况。
- 已存在且内容与随应用分发的种子**一致**的同名文件跳过，不重复复制。
- 已存在但内容**不一致**的同名内置模板（旧版本残留或用户手工改过）：先把旧副本
  备份到 `Workspace/comfy_templates/backup/`，再覆盖为新版；备份失败则不覆盖。
  否则应用升级带来的模板新能力（如 MTV 模板的 `guide_image` 首帧锚定）会在老
  工作区静默失效。「还原」仍可随时从应用资源重新播种。
- `Workspace/comfy_templates/` 是运行时唯一目录：`list_templates()` / `get_template()` /
  `import_template()` / `delete_template()` 都只操作这里，不再同时扫描两个根。
  `backup/` 为子目录，不进入模板列表。
- 首次启动与旧版本升级走同一逻辑：目录不存在先 `mkdir(parents=True)`；
  缺失的内置模板补齐，内容一致的不重复复制。
- 内置/用户身份由运行时计算，不写入模板文件：模板 ID 出现在内置播种源的文件名
  集合中即为 `builtin`，否则为 `user`。
- UI 区分：内置模板只读（不提供删除），提供「还原」覆盖、「下载」导出应用模板与
  「下载ComfyUI(API)模板」导出纯节点图；用户模板可删除，同样提供两种下载。
- 应用升级：新增的内置模板自动补齐；内容变化的内置模板自动升级并备份旧副本到
  `backup/`（在内置模板上的手动修改同样会被覆盖，可从备份找回；要长期自定义请
  复制为独立模板）。用户模板始终保留。
- 内置播种源缺失或为空时：`ensure_builtin_templates()` 不报错，列表为空，
  运行时提示「未找到可用的 ComfyUI 模板」；不影响应用其他功能。

### 4. 内置模板与参数映射

两份内置模板来自用户在目标机器上导出并已调通的 API 图，只把可注入字段改成占位符，
节点、模型文件名与采样参数保持不变。

#### 4.1 文生图 `minimax_h3_image_t2i`

| 参数 | 节点 | 字段 | 注入值 |
| --- | --- | --- | --- |
| 用户提示词 | `23:24` PrimitiveStringMultiline | `value` | `{{PROMPT}}` |
| 种子 | `23:7` KSampler | `seed` | `{{SEED}}` |
| PE 开关 | `23:22` ComfySwitchNode | `switch` | `{{ENABLE_PE}}` |
| 生成宽 / 高 | `23:5` MiniMaxH3ImageConditioning | `width` / `height` | `{{WIDTH}}` / `{{HEIGHT}}` |
| 输出宽 / 高 | `29` ImageScale | `width` / `height` | `{{OUT_WIDTH}}` / `{{OUT_HEIGHT}}` |

- 原 `23:5.width/height` 链接到 `14 ResolutionSelector`；注入字面量后该链接被替换，
  `14` 保留但不再参与执行。
- 默认生成 `2752×1536`（16:9、约 4.2MP、按模型 `step=32` 对齐），输出尺寸与之相同，
  **不再降采样**：MiniMax-H3-Image 官方有效像素区间约 `4~20MP`，低于 4MP 时人脸与
  眼睛细节会糊成一团（实测 2.1MP 生成的瞳孔/虹膜/高光全部糊成灰块，4.2MP 恢复正常），
  原先 1936×1088 → 1280×720 的默认链路既低于有效区间又二次丢细节。
- 采样固定：`6 步 / cfg=1 / euler / simple / denoise=1`（与官方模板一致）；负向由 `23:6` 零化。

#### 4.2 图生图 `minimax_h3_image_edit`

| 参数 | 节点 | 字段 | 注入值 |
| --- | --- | --- | --- |
| 用户提示词 | `43` PrimitiveStringMultiline | `value` | `{{PROMPT}}` |
| 种子 | `38` KSampler | `seed` | `{{SEED}}` |
| PE 开关 | `61` PrimitiveBoolean | `value` | `{{ENABLE_PE}}` |
| 参考图 1 文件名 | `45` LoadImage | `image` | `{{IMAGE_1}}` |
| 生成宽 / 高 | `32` MiniMaxH3ImageConditioning | `width` / `height` | `{{WIDTH}}` / `{{HEIGHT}}` |
| 输出宽 / 高 | `63` ImageScale | `width` / `height` | `{{OUT_WIDTH}}` / `{{OUT_HEIGHT}}` |

- 原 `32.width/height` 链接到 `50 GetImageSize`（跟随输入图）；默认值为 `0`，
  conditioning 对 `0` 的语义是「用 image_1 缩放后的尺寸，无图时 2048×2048」。
- 输出默认 `63.width=0 / height=720`：宽度按比例自适应，高度 720。
- 参考图预处理链：`45 LoadImage → 56（缩到 2.1MP）→ 48（对齐 16）→ 32.images.image_1`。

#### 4.3 占位符与类型

| 占位符 | 类型 | 取值 |
| --- | --- | --- |
| `{{PROMPT}}` | string | 用户提示词 |
| `{{NEGATIVE}}` | string | 恒为空串 |
| `{{SEED}}` | int | 每次随机（0 ~ 2^32-1） |
| `{{ENABLE_PE}}` | bool | 配置 `image_comfy_enable_pe`，默认 `false` |
| `{{WIDTH}}` / `{{HEIGHT}}` | int | 生成尺寸 |
| `{{OUT_WIDTH}}` / `{{OUT_HEIGHT}}` | int | 最终输出尺寸 |
| `{{BATCH}}` | int | 固定 `1` |
| `{{IMAGE}}` / `{{IMAGE_n}}` | string | 上传后的参考图文件名 |

- 仅替换「值恰好等于占位符」的字符串，不替换长字符串中的片段。
- 占位符未在 `defaults` 中声明时：`size` 为空则保留原值或报错，由模板自检提示。

### 5. 尺寸语义与低分辨率保护

#### 5.1 `size` 为空

使用模板 `defaults`：

| 模板 | 生成尺寸 | 输出尺寸 |
| --- | --- | --- |
| 文生图 | `2752×1536`（约 4.2MP） | `2752×1536`（同尺寸，不降采样） |
| 图生图 | `0×0`（跟随输入图） | `0×720`（宽度自适应） |

#### 5.2 `size` 非空

1. 把 `size` 归一为 `W×H`（复用 `image_io.normalize_size`）。
2. 按模板 `limits.step` 对齐（内置模板为 `32`，与 conditioning 节点的 `step=32` 一致）。
3. 校验 `limits`：
   - `min_side` ≤ W/H ≤ `max_side`；
   - `min_pixels` ≤ W×H ≤ `max_pixels`；
   - 不满足时返回明确错误，不发起任务、不落盘。
4. 同时覆盖生成尺寸与最终输出尺寸：
   - 文生图：`WIDTH/HEIGHT = OUT_WIDTH/OUT_HEIGHT = W×H`；
   - 图生图：同上，输出会按用户尺寸缩放（可能改变输入图比例，属预期行为）。

#### 5.3 模板驱动的保护

- 内置 MiniMax 模板：`min_pixels = 4,000,000`（官方有效区间下限）、
  `max_pixels = 16,777,216`、`min_side = 512`、`max_side = 16384`、`step = 32`。
- `min_pixels` 取 4MP 而非 1MP：低于 4MP 时该模型的人脸与眼睛细节明显劣化，
  宁可提前报「建议至少约 4.0 MP」让调用方调大尺寸，也不静默出糊图。
- 用户模板可自行声明更宽松或更严格的 `limits`；例如换用支持低分辨率的
  Qwen-Image 模板时，把 `min_pixels` 调低即可，无需改代码。
- 未声明 `limits` 的用户模板不做分辨率保护。

### 6. 参考图与动态分支

内置图生图模板的 `reference` 元数据：

```json
{
  "conditioning_node": "32",
  "input_prefix": "images.image_",
  "max": 16,
  "branch": {"load": "45", "chain": ["56", "48"]},
  "text_node": "34",
  "text_prefix": "images.image"
}
```

- `max` 是**模板级**能力，不是全局常量：内置 MiniMax-H3-Image 模板为 **16 张**
  （官方模型上限；conditioning 节点本身允许 100 个槽位，但不代表模型支持）。
  用户换用其他模型模板时，在模板里声明自己的 `reference.max` 即可（例如某个
  Qwen-Image 模板声明 6 张），代码不写死任何模型的上限。
- 参考图上限在运行时从「当前选中的模板」读取：切换模板后上限随之变化；
  设置页与工具报错文案都显示当前模板的上限。
- 模板导入时校验 `reference.max` 为整数且 `1 ≤ max ≤ 100`，非法值拒绝导入；
  未声明 `reference` 或 `max` 时，按 graph 中已连接的 `images.image_n` 槽位数量回退。
  图生图模板声明 `reference: null` 时返回「当前模板不支持参考图」。
- 参考图张数 > 当前模板 `reference.max` 时返回「当前模板最多支持 N 张参考图」。
- 第 1 张：替换原 `LoadImage 45.image` 为 `{{IMAGE_1}}`。
- 第 `i`（2 ≤ i ≤ N）张：克隆 `45` + `56` + `48` 三个节点为独立分支，
  设置加载文件名，并把链尾输出接到：
  - `32.images.image_i`；
  - 若 PE 开启，再接到 `34.images.image{i}`（注意 PE 节点用 `image1` 无下划线，
    conditioning 用 `image_1` 有下划线）。
- 克隆节点 ID 使用 `ref_<i>_load` / `ref_<i>_resize1` / `ref_<i>_resize2`，保证图内唯一。
- 未声明 `reference` 的用户模板：不克隆分支，按 graph 中已连接的槽位数量校验上限；
  若一个槽位都没接，则视为不支持参考图。

### 7. 调用链

1. （可选）`GET /system_stats`：测试连接。
2. 图生图：对每张参考图 `POST /upload/image`（multipart：`image`、`type=input`、
   `overwrite=true`），取返回 `name`（含 `subfolder` 时拼成 `subfolder/name`）。
3. 读取模板，按 `defaults` / `limits` / `size` 解析占位符值。
4. 按参考图数量克隆分支并接线（见第 6 节）。
5. `POST /prompt`，body `{"prompt": <graph>, "client_id": <uuid>}`，取 `prompt_id`；
   `node_errors` 非空即报工作流校验失败。
6. 主线程轮询 `GET /history/{prompt_id}` 直到完成，受超时配置约束；**先用
   `client_id` 建立 WebSocket 连接、再 `POST /prompt` 提交**（见 7.1），确保
   `execution_start` 不会因连接时序竞态被遗漏；WebSocket 不可用时仅靠轮询，
   任务不受影响。轮询超时后先尽力终止该 prompt（排队中 `POST /queue {"delete"}`
   删除，运行中 `POST /interrupt` 中断，先确认队列命中再中断以避免误杀），
   再返回超时错误。
7. 遍历 `outputs.*.images`，以 `GET /view?filename=&subfolder=&type=` 下载；
   复用 `image_io` 的魔数校验与尺寸解析，返回统一结构
   `[{"url","width","height","bytes","kind"}]`。

#### 7.1 进度展示：实时百分比 + 进度圈 + 秒数

ComfyUI 通过 WebSocket 推送执行进度；界面**同时保留**两种反馈：

- **实时百分比**：提交任务时生成 `client_id`（UUID），`POST /prompt` body 带上；
  `comfy_client` 连接 `ws://<host>:<port>/ws?clientId=<client_id>`
  （`https` 地址用 `wss://`），处理：
  - `execution_start`：进入运行态，`percent=0`；
  - `progress`：`{value,max,node}`，`percent=round(value/max*100)`，`stage=sampling`；
  - `executing`：`node` 为 `null` 表示执行结束，`percent=100`；
  - `status`：队列剩余数量写入 `queue`，未开始时 `stage=queued`；
  - `execution_error` / `execution_interrupted`：立即结束并映射为失败。
  事件带 `prompt_id` 时按当前任务过滤，忽略其他任务。
- **进度环 + 秒数**：进度元素始终显示圆环与「已用时 N 秒（M 分钟）」。
  - `percent` 非空：圆环按百分比推进，中心显示 `N%`，下方显示已用时；
  - `percent` 为空（排队、加载模型、非采样节点）：圆环不定态旋转，隐藏百分比，
    仍显示已用时；
  - 完成后原地替换为「生成完成，耗时 N 秒（M 分钟）」，失败替换为错误文案。
- **回传链路**：新增 `sources/imggen/progress.py`，复用
  `sources/video/progress.py` 的注册表实现，用 `<sid>#image` 作为隔离键，避免同会话
  视频/图片任务互相覆盖。`tools.py` 在调用前 `begin`、通过 `on_progress` 回调
  `update`、`finally` 中 `finish`。
- **前端轮询**：新增 `GET /api/image/progress?sid=`，返回
  `{active, stage, percent, elapsed, queue}`；前端在图片工具执行期间每 500ms 轮询，
  `active:false` 或 `percent` 缺失时沿用现有「进度圈 + 本地秒数」。
- **兜底**：WebSocket 握手失败或中断时不失败任务，主线程继续轮询 `/history`；
  每轮轮询同时查一次 `GET /queue`，若发现当前 `prompt_id` 已在 `queue_running`
  但 WS 尚未上报 `execution_start`（`started` 仍为 False，例如连接建立晚于事件、
  或 WS 不可用），主动把 `stage` 从 `queued` 切到 `sampling`（不定态环 + 秒数），
  避免界面卡死在「正在排队」；连接正常但 3 秒无事件时先显示不定态环，收到
  `progress` 后恢复百分比；运行中最多重连 3 次，之后不再重试。
- **生命周期**：每个任务一个 WebSocket 连接；完成、失败、超时或取消时关闭；
  不共享连接，不持久化进度。
- **依赖**：新增 `websocket-client`（纯 Python、轻量）到 `requirements.txt`；
  PyInstaller 自动收集，无需额外数据文件。若实施时发现环境中已有等价依赖，
  可复用但需在 Spec 中同步记录。

### 8. 模块职责与分派

- `sources/comfy_templates.py`：扫描、读取、导入、删除、还原、解析模板与元数据。
  ```python
  # 运行期唯一目录 + 内置播种源
  USER_DIR = BASE / "Workspace" / "comfy_templates"
  SEED_DIR = RESOURCE_DIR / "sources" / "comfy_templates"

  ensure_builtin_templates() -> None
  reset_builtin_template(template_id) -> tuple[dict | None, str | None]
  list_templates(media=None, task=None) -> list[dict]
  get_template(template_id) -> dict | None
  resolve_template(task, preferred_id) -> dict
  import_template(payload) -> tuple[dict | None, str | None]
  convert_api_graph(graph, filename="") -> tuple[dict | None, str | None]
  delete_template(template_id) -> tuple[bool, str]
  ```
  - `_wrap()` 与 `import_template()` 必须原样保留 `defaults`、`limits`、`reference`，
    不能只留下 id/name/media/task/description/graph。
  - `ensure_builtin_templates()` 只补缺失、不覆盖已有；`list_templates()` 先 ensure，
    再只扫 `USER_DIR`；播种源缺失时返回空列表而非抛异常。
  - 内置 ID 集合来自 `SEED_DIR` 的文件名；`delete_template()` 拒绝内置 ID，
    `reset_builtin_template()` 只接受内置 ID。
  - 用户目录在写入前惰性创建，兼容旧版本升级上来的 Workspace。
  - `import_template()` 的 `name` / `task` / `media` 只取自模板文件：`media` 必须为
    `image`、`task` 必须为 `t2i` / `i2i`、`name` 必填；名称重复时追加 `(1)`、`(2)`……
    校验失败不落盘。
- `sources/imggen/comfy_client.py`：尺寸解析、占位符替换、参考图分支克隆、上传、
  提交、轮询、下载、错误映射。
  ```python
  class ComfyError(client.ImageGenError): ...
  def generate_images(prompt, *, base_url, template, references=None,
                      size="", enable_pe=False, timeout=300,
                      on_progress=None) -> list[dict]
  def test_connection(base_url) -> tuple[bool, str]
  ```
- `sources/imggen/progress.py`：图片任务进度注册表，复用视频注册表并加
  `<sid>#image` 隔离；提供 `begin/update/finish/snapshot`，字段含
  `stage/percent/elapsed/queue`。
- `sources/core/app_core.get_image_config()` 返回 `comfy_base_url`、
  `comfy_template_t2i`、`comfy_template_i2i`、`comfy_enable_pe`，并按
  `image_provider` 返回生效的 `gen_timeout` / `edit_timeout`：
  DashScope 取 `image_gen_timeout` / `image_edit_timeout`，
  ComfyUI 取 `image_comfy_gen_timeout` / `image_comfy_edit_timeout`。
- `sources/imggen/tools.py` 按 `provider` 分派：
  - `dashscope`：现有逻辑完全不变；
  - `comfyui`：只校验 ComfyUI 地址；参考图上限在运行时从
    `resolve_template(...).reference.max` 读取（不同模板/模型可不同）；
    模板声明 `reference: null` 时报「当前模板不支持参考图」；
    尺寸与低分辨率校验交给 `comfy_client`；调用前 `progress.begin`，
    通过 `on_progress` 写进度，`finally` 中 `finish`。
- 落盘、`metadata`、`file_ops`、进度圈、错误文案链路完全复用。

### 9. 设置页交互

「图片视频生成 → 图像生成模型」卡片：

| 元素 | 类型 | 说明 |
| --- | --- | --- |
| 提供方下拉 | `<select>` | `DashScope 云端` / `ComfyUI（局域网）` |
| ComfyUI 地址 | `<input>` | 如 `http://192.168.1.10:8188` |
| 测试连接 | 按钮 | 调 `/system_stats`，状态就地显示 |
| 文生图模板 | `<select>` + 刷新图标 | 列出 `media=image, task=t2i` 的模板；标题行右侧 `⟳` 图标重新扫描目录 |
| 图生图模板 | `<select>` + 刷新图标 | 列出 `media=image, task=i2i` 的模板；标题行右侧 `⟳` 图标重新扫描目录；参考图上限在模板管理列表中展示 |
| Prompt Expander | 开关 | 对应 `image_comfy_enable_pe`，默认关闭 |
| 超时设置 | 两个下拉 | 文生图/图生图超时；显示并写回当前提供方的两个键，另一提供方保持不变 |
| 模板管理 | 折叠区 | 仅列出 `media=image` 的模板（内置/用户），不混入视频模板；内置行提供「查看」「还原」「下载」「下载ComfyUI(API)模板」，用户行提供「查看」「删除」「下载」「下载ComfyUI(API)模板」；底部「导入模板」按钮打开文件选择框 |
| 工作流模板转换 | 折叠区（默认折叠） | 位于 ComfyUI 区域内、模板管理下方，用分割线与上方分隔，仅选 `comfyui` 提供方时显示；上传单个 API 工作流并「转换并下载」，含任务类型下拉与灰色说明 |

- 选 `dashscope`：显示原有模型与 Key 行，隐藏 ComfyUI 区；选 `comfyui` 相反。
- 切换提供方时，超时下拉显示该提供方已保存的取值；保存只更新当前提供方的两个键。
- 导入模板：点击「导入模板」选择 `.json` 文件；名称、任务类型、媒体类型全部取自文件自身的
  `name` / `task` / `media` 字段，界面不提供手工填写。`media` 必须为 `image`，`task` 必须为
  `t2i` / `i2i`，`name` 必填；缺少字段或取值非法时导入失败并提示，目录中不会留下该文件。
- 名称冲突：与现有模板名称重复时自动改为 `名称(1)`、`名称(2)`…… 后再导入。
- 下载：导出当前模板完整 JSON（去掉运行时字段），优先弹出系统「另存为」让用户选择本地
  保存位置；浏览器不支持时回退为普通下载。
- 下载ComfyUI(API)模板：只导出节点图（不含 `id` / `name` 等包装字段），ComfyUI 可直接
  打开；占位符保留在节点值中。
- 工作流模板转换：上传单个 ComfyUI API 工作流后自动补全包装元数据——`id` / `name` 取
  文件名、`media=image`、`task` 按图中是否加载图片推断、`reference` 按已连接图像槽位
  与回溯链路推断；同时把常见节点的值自动替换为占位符：
  - 采样器 `positive` 上游的文本节点 → `{{PROMPT}}`：优先 `CLIPTextEncode.text`，其次
    标题含 `user_prompt` / 用户的节点；跳过 `system`（系统提示词）与 `negative`
    （负向提示词）分支，避免把用户提示词写进系统提示词；
  - 采样器的 `seed` / `noise_seed` → `{{SEED}}`；
  - `Empty*LatentImage`、含 `Latent` / `Conditioning` 节点的 `width` / `height` → `{{WIDTH}}` / `{{HEIGHT}}`；
  - `ImageScale` 的正数 `width` / `height` → `{{OUT_WIDTH}}` / `{{OUT_HEIGHT}}`；
  - 模板推断出的参考图 `branch.load` 节点的 `image` → `{{IMAGE_1}}`。
  替换时记录原始尺寸填入 `defaults`（`WIDTH` / `HEIGHT` / `OUT_WIDTH` / `OUT_HEIGHT`），
  识别不到的仍写「[待用户填写，为数值无需双引号]」，`limits`（五项）固定写「[待用户填写，为数值无需双引号]」由用户确认；
  `description` 说明剩余待补内容。用户补全后再走「导入模板」；导入时若 `defaults` /
  `limits` 仍含「[待用户填写，为数值无需双引号]」，直接拒绝并提示补全。
- 转换工具的任务类型下拉：自动推断值仅作默认预选（存在 `LoadImage` 类节点判为 i2i，
  否则 t2i），用户可手动纠正，导出以用户选择为准。
- 转换工具上传的内容只缓存在服务进程内存中（仅保留一份），关闭应用即丢失，不写入
  Workspace；上传非 API 节点图（如 UI 格式工作流）会被拒绝。
- 上传成功后「任务类型」下方显示文件信息：第一行为「上传文件」标签，第二行为文件名与
  行尾蓝色下划线的「删除」链接；点击删除后清空已上传内容并禁用「转换并下载」；
  上传失败或删除后整块隐藏。
- 模板列表按钮顺序：内置模板为「查看」→「还原」→「下载」→「下载ComfyUI(API)模板」，
  用户模板为「查看」→「删除」→「下载」→「下载ComfyUI(API)模板」。
- 查看权重：两类模板均提供「查看」，点击后通过本地模板 JSON 的 `graph` 解析权重加载节点，
  不连接 ComfyUI；弹窗逐项显示「权重文件名」与「安装路径」。标准映射包括 UNET 到
  `ComfyUI/models/diffusion_models/`、CLIP 到 `ComfyUI/models/text_encoders/`、VAE 到
  `ComfyUI/models/vae/`、LoRA 到 `ComfyUI/models/loras/`，并覆盖常见 Checkpoint、
  ControlNet、CLIP Vision、Style Model、超分模型等加载节点；带子目录的权重保留相对
  子目录，文件名与安装目录完全相同的项去重且保持节点中的首次出现顺序。空值、节点连接、
  占位符与非法相对路径不列为权重。
- 权重弹窗中的文件名和安装路径均可用光标选择，并通过应用现有右键菜单复制；标题栏提供
  与聊天气泡相同的复制图标，点击复制完整列表（含模板名称及逐项文件名、安装路径），成功后
  图标显示与聊天气泡一致的反馈。无权重时显示「该模版未使用可识别的权重文件」并禁用整体复制。
- 权重缓存：首次查看解析一次并保存到 `Workspace/comfy_templates/.weights/<模板ID>.json`，
  后续查看直接读取缓存，不重复解析；缓存损坏或格式不符时自动重新解析并原子替换。内置模板
  自动升级、手动还原、用户模板删除及重新导入同一 ID 后同步删除对应缓存；缓存清理失败仅记录
  日志，不阻断已经成功的模板操作。缓存写入失败时不返回未持久化的结果，磁盘已满时显示明确提示。
- 还原：仅内置模板可用；确认弹窗明确提示「你在该模板上的修改将丢失」，确认后用应用
  内置版本覆盖当前文件。
- 删除：仅允许删除用户模板；内置模板只显示查看、还原与两种下载。
- 「恢复默认」：提供方回 `dashscope`，地址回默认，模板选择回内置默认值，PE 回关闭。

### 10. 接口

- `GET /api/config`：新增返回 `image_provider`、`image_comfy_base_url`、
  `image_comfy_template_t2i`、`image_comfy_template_i2i`、`image_comfy_enable_pe`、
  `image_comfy_gen_timeout`、`image_comfy_edit_timeout`；原有
  `image_gen_timeout` / `image_edit_timeout` 保持不变。
- `POST /api/config`：接受并保存上述键（部分更新语义不变）；两组超时独立写入。
- `GET /api/image/comfy_templates?task=`：模板列表（不含 graph）；端点固定按 `media=image` 过滤，仅返回图像模板。
- `GET /api/image/comfy_template?id=`：单个模板完整内容（含 graph）。
- `GET /api/image/comfy_template_weights?id=`：返回 `{ok, template_id, template_name, media,
  weights}`；`weights` 每项为 `{filename, install_path}`。仅限 `media=image` 模板，跨媒体或
  模板不存在返回 404，缓存写入失败返回 500 与中文错误。
- `POST /api/image/comfy_templates/import`：body 为模板 JSON 本体，`name` / `task` /
  `media` 取自文件；`media` 非 `image`、`task` 非 `t2i`/`i2i`、缺 `name` 均返回 400
  且不落盘；名称冲突自动追加 `(1)`、`(2)`……
- `POST /api/image/comfy_templates/reset`：body `{id}`，从应用资源还原内置模板；
  非内置 ID 返回失败。
- `POST /api/image/comfy_convert/upload`：body `{filename, data}`，校验为 API 节点图
  后缓存并尝试补全元数据，返回推断出的 `{name, task, nodes}`；非法输入返回 400。
- `POST /api/image/comfy_convert/export`：body `{task?}`，返回转换后的包装模板；
  `task` 为 `t2i` / `i2i` 时覆盖自动推断结果；未上传时返回 400。
- `POST /api/image/comfy_convert/clear`：清空已上传的转换内容。
- `DELETE /api/image/comfy_template?id=`：删除用户模板，内置模板返回失败。
- `POST /api/image/comfy_test`：body `{base_url}`，返回 `{ok, message}`。
- `GET /api/image/progress?sid=`：返回图片任务进度快照
  `{active, stage, percent, elapsed, queue}`；无任务返回 `{active:false}`。

### 11. 异常与降级

| 场景 | 行为 |
| --- | --- |
| 未配置 ComfyUI 地址 | 返回「尚未配置 ComfyUI 地址」；不影响其他功能 |
| 模板不存在 / JSON 非法 / 缺 `graph` | 返回明确中文错误，不发起任务、不落盘 |
| 内置播种源缺失 / 为空 | 列表为空、解析返回 `None`，提示「未找到可用的 ComfyUI 模板」；不影响其他功能 |
| 播种写入失败（权限/磁盘） | 返回「无法写入 Workspace/comfy_templates」，模板列表为空；不影响其他功能 |
| 还原内置模板时源文件缺失 | 返回「应用内置模板缺失，请重新安装应用」 |
| 选用的模板缺失 | 回退同类内置默认模板；仍无则报「未找到可用的 ComfyUI 模板」 |
| ComfyUI 不可达 / 连接超时 | 返回「无法连接 ComfyUI（地址）…请检查 IP、端口、防火墙与 --listen」 |
| 工作流 `node_errors` 非空 | 返回「工作流校验失败：…」包含节点错误信息 |
| 参考图超过模板上限 | 返回「当前模板/模型最多支持 N 张参考图」 |
| 请求尺寸低于模板 `min_pixels` | 返回「当前模板/模型建议至少约 X MP，请调大尺寸」 |
| 请求尺寸超过 `max_pixels` / `max_side` | 返回明确的尺寸上限提示 |
| 模板缺少 `defaults` 且 `size` 为空 | 返回「模板缺少默认尺寸，请填写尺寸或补充模板 defaults」 |
| WebSocket 不可用 / 中断 / 3 秒无事件 | 不失败任务，自动回退为轮询 `/history` + 「进度环 + 已用时秒数」 |
| 轮询超时 | 返回「图像生成超时（可能仍在排队或生成）」，不落盘；同时尽力终止该 prompt（排队中删除、运行中中断），释放 ComfyUI 资源 |
| 任务完成但无图片输出 | 返回「ComfyUI 未返回图片（请确认工作流包含 SaveImage 节点）」 |
| 下载结果非图片 / 超 20MB | 复用 `image_io` 校验报错，不落盘 |
| 切回 dashscope | 原有配置与行为完全不变 |

### 12. 非目标

- 不做全图加权总进度估算：百分比取当前节点 `progress` 的 `value/max`；
  多采样节点时允许百分比随节点重置；无进度事件时回退「不定态进度环 + 已用时秒数」。
- 不做节点/模型能力自动探测并自动生成工作流（模板由内置或用户导入）。
- 不改变 DashScope 的请求协议、参考图上限与错误语义。
- 不做批量出图（仍为单次一张）。
- 不维护两套模板读取路径：运行期只读 `Workspace/comfy_templates/`；应用资源只作为
  首次播种与「还原」的来源。
- 不在启动时静默覆盖已存在的内置模板；更新内置模板需用户点「还原」。
- 不写死任何模型专属的参考图上限、最小分辨率或尺寸步进；这些全部由模板元数据声明。
- 视频生成 / 编辑本期不实现，但模板体系、调用链与接口按媒体类型预留。

## 二、验收标准

- [ ] AC-1 提供方下拉包含 `DashScope 云端` 与 `ComfyUI（局域网）`；切换时正确显隐各区块。
- [ ] AC-2 `POST /api/config` 保存 provider、地址、两个模板 ID、PE 开关后可回读；
      非法 `image_provider` 归一为 `dashscope`。
- [ ] AC-3 内置模板 `minimax_h3_image_t2i` / `minimax_h3_image_edit` 可被列出与读取，
      含完整 `graph`、`defaults`、`limits`、`reference`。
- [ ] AC-4 模板 ID 非法（含 `../`、空格、超长）时导入被拒绝；文件名限制在模板目录内。
- [ ] AC-5 用户导入合法模板 JSON 后保存到 `Workspace/comfy_templates/`，可被列表与选择；
      名称与 ID 冲突自动追加后缀。
- [ ] AC-6 内置模板在 UI 中不可删除；仅「还原」允许覆盖；用户模板可删除。
- [ ] AC-7 `POST /api/image/comfy_test` 在 ComfyUI 可达时成功，不可达时返回地址或错误类型。
- [ ] AC-8 `image_provider=comfyui` 且地址为空时，`generate_image` / `edit_image`
      返回「尚未配置 ComfyUI 地址」，不发起请求、不落盘。
- [ ] AC-9 `image_provider=comfyui` 时不校验 DashScope Key 与模型名，正常调用 ComfyUI，
      并复用临时/资产落盘、`metadata`、`file_ops`。
- [ ] AC-10 文生图模板的 `{{PROMPT}}`、`{{WIDTH}}`、`{{HEIGHT}}`、`{{OUT_WIDTH}}`、
      `{{OUT_HEIGHT}}`、`{{BATCH}}`、`{{SEED}}`、`{{ENABLE_PE}}` 被正确替换且类型正确。
- [ ] AC-11 `size` 为空时使用模板 `defaults`：文生图生成 `2752×1536`、输出同尺寸
      （不降采样，且 W/H 按 `step=32` 对齐、像素数 ≥ 4MP）；
      图生图生成 0×0（跟随输入）、输出 0×720。
- [ ] AC-12 `size` 非空时按模板 `step` 对齐，并同时覆盖生成与输出尺寸。
- [ ] AC-13 请求尺寸低于模板 `min_pixels` 时返回低分辨率提示，不提交任务；
      用户模板未声明 `limits` 时不做该限制。
- [ ] AC-14 请求尺寸超过 `max_pixels` / `max_side` 时返回明确上限提示。
- [ ] AC-15 图生图每张参考图经 `/upload/image` 上传，文件名注入到对应 `LoadImage`。
- [ ] AC-16 参考图数量超过模板 `reference.max` 时返回「最多支持 N 张参考图」，不提交。
- [ ] AC-17 多参考图时按张数克隆 `LoadImage → Resize` 分支，接到
      `Conditioning.images.image_i`；PE 开启时同时接到 `TextGenerateV2.images.imageN`。
- [ ] AC-18 未声明 `reference` 的用户模板按已连接槽位数校验上限，不克隆分支。
- [ ] AC-19 `image_comfy_enable_pe` 默认 `false`；开启后模板内对应节点为 `true`。
- [ ] AC-20 选用的模板 ID 不存在时回退同类内置默认模板；同类都无模板时报错。
- [ ] AC-21 `POST /prompt` 返回 `node_errors` 非空时报工作流校验失败。
- [ ] AC-22 轮询 `GET /history/{prompt_id}` 直到完成；超过配置超时返回超时错误，并尽力从 `/queue` 删除或中断该 prompt（其它任务不受影响）。
- [ ] AC-23 完成结果经 `GET /view` 下载，经魔数校验后按实际类型落盘并返回尺寸；
      非图片内容报错且不落盘。
- [ ] AC-24 `image_provider=dashscope` 时的所有现有验收标准保持不变。
- [ ] AC-25 ComfyUI 地址末尾带 `/` 时接口路径拼接正确。
- [ ] AC-26 模板管理列表不包含完整 graph；`GET /api/image/comfy_template?id=` 返回完整 graph。
- [ ] AC-27 模板结构含 `media` / `task`，可按媒体与任务过滤；`media=video` 模板可被列出与
      选择而不改动现有图像逻辑。
- [ ] AC-28 macOS `猫工坊.app` 与 Windows `dist/猫工坊/` 内均包含
      `sources/comfy_templates/minimax_h3_image_t2i.json` 与
      `minimax_h3_image_edit.json`（路径见 3.1）。
- [ ] AC-29 源码模式与 frozen 模式下 `list_templates()` 都能找到两份内置模板；
      frozen 模式通过 `RESOURCE_DIR` 定位，不依赖 `__file__` / `PROJECT_ROOT`。
- [ ] AC-30 首次启动/首次访问模板时，内置模板被播种到 `Workspace/comfy_templates/`；
      旧 Workspace 也能补齐缺失的内置模板；与种子一致的同名副本保持不变，
      内容不一致的内置模板自动升级为新版并把旧副本备份到 `backup/`（备份失败不覆盖）。
- [ ] AC-31 运行时 `list_templates` / `get_template` / `import_template` /
      `delete_template` 只操作 `Workspace/comfy_templates/`，不再双根扫描。
- [ ] AC-32 UI 用运行时计算的 `builtin/user` 身份区分；内置行按钮顺序为「查看」「还原」「下载」
      「下载ComfyUI(API)模板」，用户行为「查看」「删除」「下载」「下载ComfyUI(API)模板」；
      不再提供「复制为我的模板」入口。
- [ ] AC-33 应用升级时新增内置模板自动补齐，已有内置模板不自动覆盖，
      用户模板原样保留。
- [ ] AC-34 参考图上限在运行时取自当前模板的 `reference.max`；切换模板后上限随之变化，
      用户模板自定义的 `max` 生效。`image_gen_guide` 返回给 LLM 的指南文案同步动态注入
      该上限数字（不写死模型名/张数），切换模板后再次查询即得到新上限。
- [ ] AC-35 图生图模板声明 `reference: null` 时返回「当前模板不支持参考图」；
      未声明 `reference` 时按已连接槽位数量回退。
- [ ] AC-36 模板导入时 `reference.max` 非整数或不在 1~100 范围内被拒绝；
      合法值保存后可读回。
- [ ] AC-37 内置播种源缺失或为空时，列表为空并提示「未找到可用的 ComfyUI 模板」；
      播种写入失败时返回「无法写入 Workspace/comfy_templates」，不影响其他功能。
- [ ] AC-38 `image_gen_timeout` / `image_edit_timeout` 与
      `image_comfy_gen_timeout` / `image_comfy_edit_timeout` 独立保存；
      修改一组不影响另一组。
- [ ] AC-39 设置页切换提供方时，超时控件显示对应提供方的已保存值；
      保存只更新当前提供方的两个键。
- [ ] AC-40 `get_image_config` 按 `image_provider` 返回生效的 `gen_timeout` /
      `edit_timeout`；`generate_image` / `edit_image` 使用该生效值。
- [ ] AC-41 ComfyUI 任务运行中，WebSocket 的 `progress` 事件能实时更新界面百分比；
      圆环按百分比推进，同时显示已用时秒数。
- [ ] AC-42 排队、加载或非采样阶段没有 `progress` 事件时，界面显示不定态进度环 +
      已用时秒数，不出现错误的百分比。
- [ ] AC-43 WebSocket 不可用或中断时任务继续，自动回退到轮询 + 进度环/秒数；
      连接正常但 3 秒无事件时先显示不定态环，收到 `progress` 后恢复百分比。
- [ ] AC-43A WebSocket 连接必须在 `POST /prompt` 提交**之前**建立，避免
      `execution_start` 因连接时序竞态被遗漏导致界面卡死在「正在排队」；
      当 WS 未上报 `execution_start`（`started=False`）但 `GET /queue` 显示
      当前 `prompt_id` 已在 `queue_running` 时，轮询兜底须主动把 `stage`
      从 `queued` 切到 `sampling`，不得持续显示「前面 N 个任务」。
- [ ] AC-44 `GET /api/image/progress?sid=` 返回 `active/stage/percent/elapsed/queue`；
      任务结束、失败或超时后返回 `{active:false}`；DashScope 下仍为不定态环 + 秒数。
- [ ] AC-45 用资源管理器把模板 JSON 拷入 `Workspace/comfy_templates/` 后，
      点击模板标题行右侧的刷新图标即可看到并选用该模板，无需重启应用。
- [ ] AC-46 手工拷贝的模板以**文件名**为运行时 ID：文件内部 `id` 与文件名不一致时，
      列表显示为用户模板、按文件名请求可读到该文件，且删除按钮能成功删除。
- [ ] AC-47 模板文件名含中文/空格时自动归一为合法 ID，可正常选用与删除；
      内置模板（文件名与内置 ID 相同）仍返回「内置模板不可删除」。
- [ ] AC-48 导入只接受含 `name` / `task` / `media` 的模板文件：`media` 非 `image`、
      `task` 非 `t2i`/`i2i`、缺 `name` 均导入失败并提示，目录中不会留下该模板文件。
- [ ] AC-49 导入名称与现有模板重复时自动追加 `(1)`、`(2)`…… 后再保存。
- [ ] AC-50 「下载」导出含 graph 的完整模板 JSON，可再次导入；「还原」二次确认并提示
      修改将丢失，确认后用应用内置版本覆盖。
- [ ] AC-51 「下载ComfyUI(API)模板」只导出节点图，顶层仅节点 ID，ComfyUI 可直接打开。
- [ ] AC-52 工作流模板转换上传 API 节点图后可补全 `id`/`name`/`media`/`task`/
      `reference` 等字段，并把常见节点自动替换为 `{{PROMPT}}` / `{{SEED}}` /
      `{{WIDTH}}` / `{{HEIGHT}}` / `{{OUT_WIDTH}}` / `{{OUT_HEIGHT}}` / `{{IMAGE_1}}`；
      `defaults` 尽量沿用原图尺寸，`limits` 等需用户确认的值写「[待用户填写，为数值无需双引号]」，
      导入时未补全会被拒绝并提示；任务类型下拉预选推断值且可手动纠正，导出以用户
      选择为准；上传成功后显示文件名行与「删除」链接，点击删除后清空并禁用
      「转换并下载」；上传内容仅驻留内存，不写入 Workspace。
- [ ] AC-53 转换工具拒绝非 API 节点图（UI 格式工作流、缺 `class_type` 等），并给出提示。
- [ ] AC-54 ComfyUI 生图任务可被取消：任务提交前以 `kind="image"` 注册到统一取消表
      （`sources/media/cancel.py`），每轮轮询顶部检查取消令牌；用户删除当前轮次气泡或
      点停止触发取消时，置位令牌并向 `{base_url}/interrupt` 发 `POST`（body 带
      `client_id`，无则空对象）请求 ComfyUI 中断当前 prompt，任务以「图像生成已取消」
      报错退出、不产出结果；`interrupt` 的请求异常被吞以保证幂等静默，任务结束（成功
      /失败/取消）后从注册表注销。
- [ ] AC-55 为未来 ComfyUI 生视频预留取消兼容：`comfy_client.interrupt` 与 `kind`
      解耦，后续接入 ComfyUI 视频生成时只需在生成函数中以 `kind="video"` 注册同一表
      并在 `on_cancel` 复用 `interrupt`，即可被删除气泡/停止联动取消，无需改动注册表、
      路由与前端逻辑。
- [ ] AC-56 图片模板内置行在「还原」前、用户行在「删除」前均有「查看」；接口仅解析本地
      `graph`，正确映射并去重权重文件名与安装路径，保留合法子目录，忽略空值、连接、占位符和
      非法路径；弹窗文本可选择并走现有右键复制，整体复制图标及成功反馈与聊天气泡一致，空列表
      显示明确提示且禁用复制。
- [ ] AC-57 首次查看将结果原子写入 `Workspace/comfy_templates/.weights/<模板ID>.json`，
      后续读取不重复解析，损坏缓存自动重建；内置自动升级、手动还原、用户删除和重新导入同 ID
      后缓存被清理，清理失败不影响模板操作；缓存写入失败与磁盘已满返回明确错误。
- [ ] AC-58 `GET /api/image/comfy_template_weights?id=` 返回模板名称与
      `{filename, install_path}` 列表；不存在或跨媒体请求返回 404，不连接 ComfyUI。

## 三、涉及文件

**新增**
- `sources/imggen/comfy_client.py`
- `sources/comfy_templates.py`
- `sources/imggen/comfy_weights.py`（权重加载节点解析与 `.weights` 持久化缓存）
- `sources/imggen/progress.py`（图片任务进度注册表）
- `sources/comfy_templates/minimax_h3_image_t2i.json`（内置，已生成）
- `sources/comfy_templates/minimax_h3_image_edit.json`（内置，已生成）
- `specs/done/ComfyUI 生图接入.md`（本篇）
- `test_cases/imggen/test_comfy_client.py`
- `test_cases/imggen/test_comfy_templates.py`（含权重缓存生命周期）
- `test_cases/imggen/test_comfy_weights.py`（权重映射、去重、缓存复用与损坏恢复）
- `test_cases/webui/test_settings_comfy_weights.py`（查看入口、弹窗选择复制与接口结构）
- `test_cases/imggen/test_comfy_progress.py`（图像/视频进度隔离与快照）

**修改**
- `sources/core/app_config.py`（provider / 地址 / 模板 ID / PE 开关）
- `sources/core/app_core.py`（`get_image_config` 增加 comfy 字段）
- `sources/core/paths.py`（`WORKSPACE_SUBDIRS` 增加 `comfy_templates`）
- `sources/entry/launcher.py`（启动时播种内置模板，失败不阻塞）
- `sources/imggen/tools.py`（按 provider 分派，图片任务写进度注册表；调用
  `generate_images` 传 `sid` 以接入统一取消）
- `sources/imggen/comfy_client.py`（新增 `interrupt`；`generate_images` 注册取消令牌、
  `_poll` 检查令牌，接入统一取消表，为后续 ComfyUI 视频预留）
- `sources/imggen/__init__.py`（模块说明补充 ComfyUI）
- `sources/video/progress.py`（新增 CLEAR 哨兵，供图像进度把百分比重置为 None）
- `sources/webui/api_config.py`（配置读写、模板管理、导入/还原/删除、连通性接口）
- `sources/webui/api_misc.py`（新增 GET /api/image/progress）
- `static/index.html`（提供方、地址、模板选择与刷新图标、PE 开关、模板管理入口）
- `static/settings.js`（显隐联动、模板列表/导入/下载/还原/删除/选择/刷新、工作流模板转换、测试连接、恢复默认）
- `static/app-core.js`（图片进度轮询、百分比圆环与秒数并存）
- `static/app.css`（进度圆环/百分比样式）
- `requirements.txt`（新增 websocket-client）
- `launcher.spec`（datas 增加内置模板目录；hiddenimports 增加 imggen 模块）
- `launcher_win.spec`（datas 增加内置模板目录；hiddenimports 增加 imggen 模块）
- `test_cases/core/test_app_config_images.py`（provider 允许 comfyui、comfy 字段、PE 开关）
- `test_cases/core/test_paths_characterization.py`（Workspace 子目录增加 comfy_templates）
