# ComfyUI 生图接入 — 实现计划

## Context

`specs/planning/ComfyUI 生图接入.md` 已确认：在保留 DashScope 现有行为的前提下，新增局域网 ComfyUI 图像提供方（文生图 / 图生图），内置 MiniMax-H3-Image 模板，模板统一存 `Workspace/comfy_templates/`，支持模板导入/复制/恢复/删除，WebSocket 实时百分比 + 进度环 + 秒数，DashScope 与 ComfyUI 超时独立配置。不做节点能力自动探测。

当前仓库已有一版**早于 Spec 的草稿代码**（`comfy_templates.py` 双根扫描、`comfy_client.py` 纯轮询、`tools.py` 简单分派），需要按最新 Spec 审查重写；`app_config.py`/`app_core.py`/`api_config.py` 也已部分改动，需要补齐。

## 实施步骤

### 1. 配置层

- `sources/core/paths.py`：`WORKSPACE_SUBDIRS` 增加 `comfy_templates`。
- `sources/core/app_config.py`
  - `DEFAULTS` 增加 `image_comfy_enable_pe=False`、`image_comfy_gen_timeout=300`、`image_comfy_edit_timeout=300`（现有 provider/地址/模板 ID 字段保留）。
  - `_coerce()`：PE 归一为 bool；两个 comfy 超时只接受 `IMAGE_TIMEOUT_CHOICES`，非法回默认；地址去尾 `/`、模板 ID 正则校验（已有逻辑保留）。
- `sources/core/app_core.py` 的 `get_image_config()`：
  - 增加 `comfy_enable_pe`；
  - `gen_timeout`/`edit_timeout` 按 `image_provider` 选取：comfyui 用 `image_comfy_*`，dashscope 用 `image_gen_timeout`/`image_edit_timeout`。

### 2. 模板体系 `sources/imggen/comfy_templates.py`（重写）

- 常量：`SEED_DIR = RESOURCE_DIR / "sources/imggen/comfy_templates"`、`USER_DIR = BASE / "Workspace" / "comfy_templates"`。
- `ensure_builtin_templates()`：遍历 `SEED_DIR/*.json`，把 `USER_DIR` 中不存在的复制过去；不覆盖；写失败不抛异常（记录日志/返回状态）。
- `_builtin_ids()`：由播种源文件名（stem）计算；内置/用户身份运行期计算，不写文件。
- `_wrap()`：完整保留 `id/name/media/task/description/defaults/limits/reference/graph`；校验 `reference.max` 为 1~100 整数；拒绝 UI 格式（`nodes`+`links`）。
- `list_templates(media, task)`：先 ensure，只扫 `USER_DIR`，返回不含 graph 的轻量视图；过滤媒体/任务。
- `get_template(id)`：只读 `USER_DIR`。
- `resolve_template(task, preferred_id)`：指定 ID 优先（任务匹配）→ 同类内置默认 → 同类第一个 → `None`。
- `import_template(payload)`：支持 `graph` / `data` / `json_text`；校验媒体、任务、参考图元数据；ID 冲突自动 `-2/-3` 后缀；原子写入 `USER_DIR`。
- `duplicate_to_user(id, new_name=None)`：仅内置模板可复制；用新 ID 写入用户目录并返回轻量视图。
- `reset_builtin_template(id)`：仅内置 ID；从 `SEED_DIR` 覆盖写入 `USER_DIR`；源缺失返回「应用内置模板缺失，请重新安装应用」。
- `delete_template(id)`：内置 ID 拒绝；用户模板删除。
- 删除旧的双根扫描逻辑与测试中的 `BUILTIN_DIR` 引用。

### 3. 协议层 `sources/imggen/comfy_client.py`（重写）

- `generate_images(prompt, *, base_url, template, references=None, size="", enable_pe=False, timeout=300, on_progress=None)`。
- 占位符：`PROMPT/NEGATIVE/SEED/ENABLE_PE/WIDTH/HEIGHT/OUT_WIDTH/OUT_HEIGHT/BATCH/IMAGE_n`；仅整值替换。
- 尺寸：`size` 为空用模板 `defaults`；非空时 `normalize_size` + `limits.step` 对齐 + `min_side/max_side/min_pixels/max_pixels` 校验；同时覆盖生成与输出尺寸；缺 defaults 报「模板缺少默认尺寸…」。
- 参考图：
  - `reference is None` 且传图 → 「当前模板不支持参考图」；
  - `reference.max` 为上限；未声明 `reference` 时按 graph 中已连接的 `images.image_n` / `{{IMAGE_n}}` 槽位数量回退；
  - 上传 `/upload/image`（`type=input`、`overwrite=true`，拼接 `subfolder/name`）；
  - 第 1 张替换 `branch.load.image`；第 i 张克隆 `load + chain` 为 `ref_<i>_load/ref_<i>_resize1/...`，链尾接 `conditioning_node.input_prefix + i`；PE 开启时再接 `text_node.text_prefix + i`；
  - 未声明 `reference` 的模板不克隆，仅按槽位替换。
- 提交：`POST /prompt` 带 `client_id`；`node_errors` 非空 → 工作流校验失败。
- 进度：
  - 新增 `websocket-client` 连接 `ws(s)://host/ws?clientId=`，解析 `execution_start/progress/executing/status/execution_error/execution_interrupted`，按 `prompt_id` 过滤；
  - `percent=round(value/max*100)`；3 秒无事件回调 `percent=None`（回落不定态）；断线最多重连 3 次，失败仅记录日志；
  - 主线程继续轮询 `/history/{prompt_id}`，超时按配置报错；
  - 完成/失败/超时关闭连接。
- 下载：遍历 `outputs.*.images`，`GET /view` 下载，复用 `image_io.download_image` 的魔数/大小校验，返回 `[{url,width,height,bytes,kind}]`；无图片报「ComfyUI 未返回图片…」。
- `test_connection(base_url)` 保留并统一地址归一/错误文案。

### 4. 进度注册表 `sources/imggen/progress.py`（新增）

- 复用 `sources/video/progress.py`，用 `<sid>#image` 作为隔离键，提供 `begin/update/finish/snapshot`，字段含 `stage/percent/elapsed/queue`。
- 为支持「3 秒无事件回到不定态」，在 `sources/video/progress.py` 增加最小 `CLEAR` 哨兵：`update(job_id, percent=CLEAR)` 可把字段置回 `None`，不影响现有视频调用。
- `snapshot()` 复用视频实现中按 `began_at` 实时推进 `elapsed` 的逻辑。

### 5. 工具分派 `sources/imggen/tools.py`

- `_config_or_error` 的 comfyui 分支保留（只校验地址）。
- `generate_image` / `edit_image` 的 comfyui 分支：
  - `comfy_templates.resolve_template(...)`，缺失回退/报「未找到可用的 ComfyUI 模板」；
  - `edit_image` 在解析模板后校验参考图能力：`reference is None` 报「当前模板不支持参考图」；超过 `reference.max` 报「当前模板最多支持 N 张参考图」；
  - 调用 `progress.begin`，`on_progress` 写 `progress.update`，`finally` 中 `progress.finish`；
  - 传入 `enable_pe`、`timeout`（来自 `get_image_config` 的生效值）；
  - 落盘、metadata、file_ops 链路保持不变。
- DashScope 分支逻辑不动。

### 6. WebUI 接口 `sources/webui/api_config.py`

- `GET /api/config`：返回真实 `image_provider` 与全部 `image_comfy_*` 字段。
- `POST /api/config`：接收并保存 `image_provider/image_comfy_base_url/image_comfy_template_*/image_comfy_enable_pe/image_comfy_gen_timeout/image_comfy_edit_timeout`，两组超时独立写入。
- 新增图片模板/连通性接口（沿用现有 `_route_get_*` / `_route_post_*` / `_route_delete_*` 约定）：
  - `GET /api/image/comfy_templates?media=&task=`（轻量列表）
  - `GET /api/image/comfy_template?id=`（含 graph）
  - `POST /api/image/comfy_templates`（导入）
  - `POST /api/image/comfy_templates/duplicate`
  - `POST /api/image/comfy_templates/reset`
  - `DELETE /api/image/comfy_template?id=`
  - `POST /api/image/comfy_test`
- `sources/webui/api_misc.py`：新增 `GET /api/image/progress?sid=`，调用 `sources.imggen.progress.snapshot`。

### 7. 前端

- `static/index.html`：图像生成卡片增加提供方选项（DashScope / ComfyUI）、ComfyUI 地址 + 测试连接、两个模板下拉、PE 开关、模板管理入口；DashScope 区可整体显隐。
- `static/settings.js`：提供方显隐联动；加载/保存 comfy 字段；超时控件按提供方显示对应值；模板列表/导入/复制/恢复/删除/测试连接；「恢复默认」回到 dashscope + 默认地址/模板/PE 关闭。
- `static/app-core.js`：图像工具执行期间每 500ms 轮询 `/api/image/progress?sid=`；进度元素同时显示圆环、百分比与「已用时 N 秒」；`percent` 为空显示不定态环；3 秒无事件回不定态；完成后原地替换耗时行。
- `static/app.css`：百分比圆环 / 不定态旋转样式。

### 8. 启动与打包

- `sources/entry/launcher.py`：`main()` 在 Workspace 骨架创建后调用 `ensure_builtin_templates()`，失败只记录日志，不阻塞启动。
- `requirements.txt`：新增 `websocket-client`。
- `launcher.spec` / `launcher_win.spec`：`datas` 增加 `("sources/imggen/comfy_templates", "sources/imggen/comfy_templates")`；`hiddenimports` 增加 `sources.imggen.comfy_templates`、`sources.imggen.comfy_client`、`websocket`。

### 9. 测试与文档联动

- 重写 `test_cases/imggen/test_comfy_templates.py`：适配 `SEED_DIR/USER_DIR`、播种、身份计算、复制/恢复、参考图元数据校验。
- 重写/扩展 `test_cases/imggen/test_comfy_client.py`：尺寸 defaults/对齐/上下限、参考图分支克隆、PE、WebSocket 事件解析（mock）、轮询超时、下载、地址归一。
- 新增 `test_cases/imggen/test_comfy_progress.py`：`<sid>#image` 隔离、快照字段、`CLEAR` 行为。
- 更新 `test_cases/core/test_app_config_images.py`：新增 comfy 字段默认值/回读、PE、两组超时独立、`get_image_config` 生效超时。
- 将 Spec 从 `specs/planning/` 移至 `specs/doing/`；实现完成并跑通全量测试后移至 `specs/done/`。

## 验证

```powershell
& ".\venv-win\Scripts\python.exe" -m pip install websocket-client
& ".\venv-win\Scripts\python.exe" -m pytest
```

- 单测覆盖：模板播种/导入/复制/恢复/删除、尺寸保护、参考图上限与分支克隆、`node_errors`、超时、下载校验、进度快照、配置回读。
- 手工验证：设置页切换 DashScope/ComfyUI 显隐与超时值独立；粘贴 API JSON 导入模板；ComfyUI 可达/不可达测试连接；图生图多参考图上传与百分比/秒数双反馈；切回 DashScope 行为不变。
