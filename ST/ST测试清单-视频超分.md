# ST 测试清单 — 视频超分

对应规格：`specs/done/视频超分工具.md`（AC-1~AC-33）。
执行环境：Windows / macOS 各一轮；项目虚拟环境启动应用；
ComfyUI 节点需具备 `SeedVR2Preprocess` / `SeedVR2Conditioning` /
`SeedVR2PostProcessing` / `SeedVR2TemporalChunk` / `SeedVR2TemporalMerge` /
`ResizeImageMaskNode` / `LoadVideo` / `GetVideoComponents` / `CreateVideo` /
`SaveVideo` / `PrimitiveBoolean` / `ComfySwitchNode`。

权重准备（Hugging Face `Comfy-Org/SeedVR2`）：

| 文件 | 目标目录 |
| --- | --- |
| `seedvr2_7b_sharp_fp8_e4m3fn.safetensors` | `ComfyUI/models/diffusion_models/` |
| `seedvr2_ema_vae_fp16.safetensors` | `ComfyUI/models/vae/` |

每轮开始前记录设置页「视频」分类的原始配置，结束后恢复；准备一段 480P、
5~10 秒、带音轨的横屏 MP4，以及一段同规格竖屏 MP4。

## 一、配置与模板播种

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-1 | 删除 `Workspace/comfy_templates/seedvr2_video_upscale.json` 后启动应用 | 内置模板重新播种，`media=video`、`task=upscale`，不影响其它模板 | AC-1 |
| ST-2 | 打开视频模板管理列表 | 出现「SeedVR2 视频超分」，任务标签为「视频超分」，内置不可删除，可还原 | AC-2 |
| ST-3 | 设置 → 视频 → ComfyUI 区域 | 出现「视频超分模板」下拉与「超分最大等待时间 / 提交超时」 | AC-25 |
| ST-4 | 修改超分模板与两个超时后保存并重启 | 三项配置保持，非法值回退默认 | AC-25 |
| ST-5 | 将视频提供方切为 DashScope，保留 ComfyUI 地址 | 仍可通过 `upscale_video` 使用超分；生成 / 编辑 / 延长行为不变 | AC-26 |
| ST-6 | 断开 ComfyUI 地址 | 调用超分返回地址不可达的中文提示，不提交任务 | AC-24 |

## 二、输入解析与校验

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-7 | 传入会话临时视频 key（`videos/…mp4`） | 解析成功并进入超分 | AC-4 |
| ST-8 | 传入资产相对路径（如 `clips/成片.mp4`） | 解析成功并进入超分 | AC-5 |
| ST-9 | 只传附件显示名（如 `成片.mp4`） | 唯一匹配后进入超分 | AC-6 |
| ST-10 | 传入 `https://` / `data:` / `file://` / `oss://` | 拒绝并提示仅支持本地 / 会话视频 | AC-7 |
| ST-11 | 传入 `.gif` / `.m4v` / `.ts` / `.avi` | 拒绝并列出 mp4 / mov / webm / mkv | AC-8 |
| ST-12 | 目标传 `720P` / `720p` / `1080P` / `1080p` / 空串 | 大小写不敏感，空串按 720P；其它值被拒绝并列出档位 | AC-9 |
| ST-13 | 源视频本身已是 720P 或 1080P | 返回「无需超分」，不提交、不产生文件 | AC-10 |
| ST-14 | 源视频为空 / 损坏 / 超过 1GB / 超过 60 秒 | 分别返回中文可执行提示，不提交 | AC-11 |

## 三、分辨率与提交

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-15 | 854×480 横屏超分到 720P | 输出短边 720（±2 px），约 1280×720，画幅保持 | AC-12、AC-13 |
| ST-16 | 864×480 超分到 1080P | 输出约 1944×1080，短边 1080（±2 px） | AC-13 |
| ST-17 | 480×854 竖屏超分到 720P | 输出约 720×1280，短边为宽 | AC-12 |
| ST-18 | 320×180 超分到 1080P | 拒绝并提示需要放大约 6 倍、超过上限 4 倍 | AC-14 |
| ST-19 | 查看提交到 ComfyUI 的节点图 | `{{VIDEO}}` / `{{UPSCALE_FACTOR}}` / `{{SEED}}` / `{{TEMPORAL_CHUNK}}` / `{{FRAMES_PER_CHUNK}}` / `{{TEMPORAL_OVERLAP}}` / `{{OUTPUT_PREFIX}}` 均已替换，磁盘模板未变 | AC-15 |
| ST-20 | 分别以 720P / 1080P 提交超分 | 提交图为 `chunking_mode=manual`：720P 每块 109 帧、1080P 每块 73 帧，`temporal_overlap=1`；16G 显存可完成 720P 与 1080P（1080P 块长 85 帧为临界值，实测会偶发 OOM，不得回调到 85 以上） | AC-16 |

## 四、结果、存储与进度

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-21 | 完成一次 720P 超分 | 输出为可播放 MP4；时长偏差 ≤0.2 秒；帧率一致；源有音轨时保留音轨 | AC-17、AC-18 |
| ST-22 | 不传 `path` | 结果写入会话临时 `videos/超分-…mp4`，卡片含超分标识与源视频、目标档位、宽高、时长、大小、耗时 | AC-20 |
| ST-23 | 传 `path`（目录 / 带扩展名的文件路径） | 写入资产目录；目录自动命名；带扩展名时按该文件名落盘；同名追加 (1)(2) | AC-19 |
| ST-24 | 观察进度圆环 | 依次展示提交、排队、生成（百分比）、下载（字节占比），文案为超分语境 | AC-21 |
| ST-25 | 关闭 WebSocket 或让其不可用 | 自动降级轮询，阶段仍更新 | AC-21 |

## 五、取消、超时与异常

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-26 | 超分进行中删除气泡 / 停止本轮 | ComfyUI 任务被中断，状态为已取消，不落盘半成品 | AC-22 |
| ST-27 | 将超分最大等待时间调到最小值并触发长任务 | 到时自动终止远程任务（排队删除 / 运行中断），返回超时提示 | AC-23 |
| ST-28 | 临时移除 VAE 或主模型权重后提交 | 返回可读的节点 / 权重缺失提示，不产生结果 | AC-24 |
| ST-29 | 人为制造显存不足（并发大分辨率） | 展示 ComfyUI 错误摘要并建议改 720P / 缩短片段 | AC-24 |
| ST-30 | 输出非 MP4 / 无法解析 | 报错并删除半成品，不写 metadata | AC-24 |

## 六、模板导入回归

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-31 | 导入缺少 `upscale` 的 `task=upscale` 模板 | 拒绝并提示必须声明 upscale | AC-27 |
| ST-32 | 导入 `targets` 含 `4K` 或为空 | 拒绝并提示仅支持 720P / 1080P | AC-27 |
| ST-33 | 导入 LoadVideo.file 固定文件名（无 `{{VIDEO}}`） | 拒绝并提示必须使用占位符 | AC-27 |
| ST-34 | 导入缺少 `LoadVideo` 或 `SaveVideo` 的模板 | 拒绝并提示缺失节点 | AC-27 |
| ST-35 | 导入 UI 格式工作流 | 拒绝并提示导出 API 格式 | AC-27 |
| ST-36 | 导入合法超分模板后设为当前超分模板 | 调用超分使用新模板；还原内置后恢复 | AC-27 |

## 七、画质基线

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-37 | 用同一段 480P 运动镜头分别超分到 720P | 画面无块状接缝、无双重曝光残影；块边界无明暗跳变或画面闪缩 | AC-34 |
| ST-38 | 检查提交图与内置模板 | 主模型为 `seedvr2_7b_sharp_fp8_e4m3fn.safetensors`；VAE 为 `VAEEncode` / `VAEDecode`（非 Tiled），`color_correction_method=lab`；`SaveVideo` 为 `mp4/h264/re-encode/crf=12` | AC-34 |
| ST-39 | 分别提交一次 720P 与 1080P 超分 | 均提交成功，不出现「节点 76：Required input is missing」；`SaveVideo` 输入键为 `format` / `format.codec` / `format.codec.encoding` / `format.codec.encoding.crf` | AC-34 |

## 八、时间分块块长配置（对应 specs/done/超分时间分块可配置.md）

| 编号 | 步骤 | 预期 | 对应 AC |
| --- | --- | --- | --- |
| ST-40 | 打开 设置 → 图片视频生成 → 「视频设置」卡片 | 在「视频超分提交超时」下方依次出现「视频超分720P分块帧数」「视频超分1080P分块帧数」两个下拉框；候选为 21、25 … 109 共 23 项，默认 109 / 73 | AC-1、AC-2、AC-3 |
| ST-41 | 把 720P 块长改为 41、1080P 改为 25，保存并重启应用 | 两项仍为 41 / 25；分别以 720P、1080P 提交超分，提交图 `66:99` 的 `chunking_mode.frames_per_chunk` 分别为 41 / 25，两个档位互不影响，`temporal_overlap` 仍为 1 | AC-4、AC-5、AC-9、AC-10 |
| ST-42 | 导入 `defaults` 显式写 `FRAMES_PER_CHUNK=57` 的超分模板并设为当前模板，再提交一次 | 提交图使用 57，用户设置不覆盖模板 | AC-6 |
| ST-43 | 手工把配置改成 22（非 4n+1）后重启并提交 | 回退内置定档（720P=109 / 1080P=73），超分正常完成、不报错 | AC-7、AC-11 |
| ST-44 | 用一段 2 秒、总帧数远小于块长的视频做 720P 超分 | 只生成单块，输出总帧数与源一致 | AC-8 |
