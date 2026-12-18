# 参考音频分段成片与 OSS 媒体托管

> 状态：done（已实现并验证，全量测试通过）
> 关联：`specs/done/视频生成.md`、`specs/done/图片默认临时落盘与气泡删除清理.md`、`specs/done/视频音轨编辑工具与MTV音频一致性.md`

## 一、功能描述

### 1. 背景与目标

wan3.0-video 的参考音频（`reference_audio`）只接受公网 `https://` / `oss://` URL，且单段限 1~15 秒、≤15MB；模型单次生成上限 15 秒。本地音频（聊天上传或资产文件）无法直接作为参考，长音频也无法一次成片。

本期目标：打通「本地音频 → 切片 → 临时上传 OSS → 逐段参考生成 → 首尾帧衔接 → 音乐类按需逐段写回同号原音频 → 排序合并 → OSS 即删」的完整链路：

1. 设置页新增阿里云 OSS 配置（可选），作为本地媒体转公网 URL 的通用托管通道（后续参考视频、视频编辑复用同一通道）；
2. 新增**音频切分工具**，把本地音频按生效切分长度（默认「跟随模型」，取当前模型画像的音频上限，wan3.0-video=15s）切成编号的子音频，供 LLM 依次参考生成多个编号子视频；
3. 新增**视频首尾帧提取工具**，提取首帧/尾帧图片，用于相邻子视频的衔接（上一段尾帧 = 下一段首帧）；
4. 新增**排序工具 `sort_media`**，把音频/视频按文件名编号升序排好并返回可照抄清单，LLM 逐段引用或合并前必须先调用，不自行推断顺序；
5. 新增**视频合并工具**，把编号子视频按文件名编号从小到大合并为长视频（默认临时、按需落盘），资产面板右键支持多选视频直接合并（结果落资产）；
6. OSS 对象**即传即删**：仅在提交某段生成任务前上传对应切片，该段任务结束（成功或失败）后立即删除，控制存储成本；
7. 资产面板右键菜单新增「切分音频」「合并视频」，支持对选中的 1..N 个资产文件手动处理；
8. 删除联动：会话临时音频被删除时其子音频一并删除；资产音频删除不联动。
9. 音乐类 / MTV 视频需要成片声音与原音频一致时，每段生成后调用 `replace_video_audio` 写回同号原音频片段；全部替换成功后先 `sort_media`，再将返回顺序传给 `merge_videos`。音轨替换直接处理会话本地文件，不经过 OSS。

### 2. 设置页改动

**2.1 OSS 媒体托管组（外部服务卡片）**

- 位置：设置页「外部服务」分类下，Tavily 卡片之后独立成一张「阿里云 OSS 媒体托管（可选）」
  卡片（不再用分割线把两组拼在同一张卡片内）；除 AccessKey Secret 下方外，其余字段不显示说明文字。
- AccessKey Secret 下方提示「没有 AccessKey？」并附 RAM 控制台申请链接
  （`https://ram.console.aliyun.com/manage/ak`，新窗口打开），与其他 DashScope Key 的申请提示样式一致。
- 字段顺序与布局（Bucket 在后、Endpoint 在前，按钮与输入框同行）：

  | 配置键 | 界面 | 说明 |
  | --- | --- | --- |
  | `oss_access_key_id` | 明文输入框 | RAM 子账号 AccessKey ID |
  | `oss_access_key_secret` | password 输入框 | AccessKey Secret |
  | `oss_endpoint` | 下拉（常见地域）+ 可手填；行尾「测试连接」按钮 | 默认 `oss-cn-beijing.aliyuncs.com`；不允许带 `http://` 前缀 |
  | `oss_bucket` | 明文输入框；行尾「创建」按钮 | 默认 `cat-workshop-media`（全局唯一） |

  「测试连接」与「创建」两个按钮宽度、高度一致（96×38），分别与所在行输入框等高。
- **是否启用 OSS 只看 AccessKey ID / AccessKey Secret 是否都已配置**（两者同时非空即视为启用）。
  Bucket 与 Endpoint 具有默认值：保存为空串时归一为默认值（北京节点 + `cat-workshop-media`），
  因此不能以这两个字段是否有值来判断启用状态；只有 AK/SK 为空时才判定为「未配置 OSS」并跳过媒体托管。

- 两个按钮职责分离，状态文案共用一个提示区（Bucket 行下方）：
  1. 「测试连接」（只要求 Endpoint）→ `POST /api/oss/test`：向 `https://<endpoint>/` 发起 HEAD 探测。任何 HTTP 状态码（含 403 匿名拒绝）都视为 Endpoint 可达，提示「连接成功（xxx 可达）」；DNS 解析失败、连接超时、TLS 错误提示「无法连接 xxx」及原因。该操作不依赖 AccessKey，也不检查 Bucket 是否存在。
  2. 「创建」（要求 4 项齐全）→ `POST /api/oss/create`：Bucket 已存在 → 提示「Bucket 已存在，无需创建」；不存在 → 创建（私有 ACL + 生命周期规则：`audio/`、`video/` 前缀的**对象** 7 天后自动删除）后提示「已创建 Bucket」；名称被他人占用 → 提示换名；权限/网络错误 → 中文原因。
     注意：7 天规则只清理 Bucket 内的文件，**Bucket 本身永久有效**，一次创建后无需再触发；该兜底策略是自建规则，非阿里云默认行为。
  3. 所需项未填齐 → 前端直接提示缺哪几项，不发请求。
- 两个按钮均使用界面当前值，无需先点「应用」；但不会自动保存配置。
- **保存设置时自动建桶**：为避免用户填了 Bucket 名称却忘记点「创建」，点「保存设置」时若 OSS 四项本次有变化且 AK/SK 齐全，后端会自动创建该 Bucket（已存在则提示无需创建），建桶结果随保存提示；建桶失败不影响配置保存。OSS 四项未变化或 AK/SK 缺失时不发起任何 OSS 请求。
- 未配置 OSS 不影响其他功能；仅当 LLM 需要把本地音频作为参考时才报错引导（见 §3.4）。

**2.2 音频切分长度下拉（视频生成模型卡片）**

- 位置：「视频生成最大等待时间」下拉正下方。
- 配置键 `audio_split_seconds`，下拉取值 **跟随模型 / 5 / 10 / 15 秒**，默认 **跟随模型**。
- 「跟随模型」= 读取当前所选视频模型能力画像新增字段 `audio_max_seconds`（wan3.0-video = 15s）；切换模型自动跟随，用户无需重设。
- 画像为静态内置表，**不会随 DashScope 新模型自动更新**：未收录的新模型走保守画像（`audio_input=False`），此时「跟随模型」直接提示「当前模型不支持参考音频」，需我们在画像表中补录后才可用。
- 手动选 5/10/15 时，若超过当前画像 `audio_max_seconds`，切分工具与 `generate_video` 均直接报错，不静默提交。
- 非法值读取时归一为「跟随模型」。
- 该长度是切分工具与提示词的唯一依据。

### 3. 新工具（LLM @tool）

新建模块 `sources/mediaops/`（ffmpeg 封装 + 切分/提帧工具）与 `sources/osshost/`（OSS 上传、删除、连接测试）。

**3.1 `split_audio(source, segment_seconds=0, path="")`**

- `source` 支持两种输入（与现有视频工具参考图的解析规则一致）：
  - 会话临时音频 key（聊天上传，`SessionFiles/<sid>/<stem>.<hash8>.<ext>`）；
  - 资产音频相对路径（如 `music/theme.mp3`）。
- `segment_seconds` 缺省（0/空）时解析顺序：配置为「跟随模型」→ 取当前模型画像 `audio_max_seconds`；配置为具体秒数 → 取该值；显式传参则优先于两者，限定 1~60。
- 最终切分长度必须 ≤ 当前模型画像 `audio_max_seconds`（画像不支持音频时直接报错「当前视频模型不支持参考音频」）；超限报错并提示改用更短长度或更换模型。
- 支持输入后缀：`.wav/.mp3/.m4a/.aac`（与聊天上传白名单一致）。
- 输出统一转码为 **wav**（保留源声道与采样率），按 `seg_001.wav, seg_002.wav…` 编号：
  - 默认（`path` 留空）**一律写会话临时目录**，与源是临时音频还是资产音频无关：
    `SessionFiles/<sid>/audio_split/<源引用去后缀>/seg_NNN.wav`（资产音频用其相对路径去后缀做子目录，
    如 `music/theme.mp3` → `audio_split/music/theme/`），**不写资产目录、不触发 `file_ops`**；
  - 仅当 `path` 非空（用户直接或间接要求「落盘 / 保存到资产」）时写入该资产相对目录并触发 `file_ops` 刷新资产树，路径需通过越界校验。
- 时长 ≤ 切分长度时产出 1 段（仍按 seg_001 命名，不报错）；空文件/无法解码/时长读取失败 → 「错误：」开头中文说明。
- 已存在的同名切片会被覆盖重切（只清理目标目录里的旧 `seg_*.wav`，不动目录中其它文件），保证编号连续无残留。
- 返回正文列出：源、切分长度、总时长、**输出位置（明确写「会话临时目录…未写入资产」或「资产目录…已落盘」）**、各切片相对路径与时长；LLM 必须按该行如实告知用户产物是否落盘。

**3.2 `extract_video_frames(source, which="both", path="")`**

- `source` 支持会话临时视频 key 与资产视频相对路径；`which` 取值：
  - `first` / `last` / `both`（默认）：首帧 / 尾帧 / 首尾帧；
  - `at:<秒>`：指定秒数处的帧（支持小数，如 `at:2.5`）；
  - `frame:<N>`：指定序号的帧（0-based，如 `frame:0` 即首帧）。
- 输出 PNG（分辨率同视频），默认写会话临时目录 `SessionFiles/<sid>/images/frames/<视频stem>_<位置>.png`，storage=temp，聊天中以 `/api/session_ext_image` 引用。`at` 位置文件名为 `<stem>_at_<秒>s.png`，`frame` 位置为 `<stem>_frame_<N>.png`。
- `path` 非空（用户直接或间接要求落盘）时写入资产目录（规则与图片落盘一致：传目录自动命名、同名避让、触发 `file_ops`）；已提取的临时帧事后要求落盘时，LLM 复用现有 `save_image_to_assets`，不在本工具内重复实现。
- 返回正文含视频时长（`视频时长 X 秒`），便于 LLM 后续选择 `at:<秒>` 的合法范围。
- 越界校验：`at:<秒>` 大于视频时长 → 返回 `错误：视频时长仅 X 秒，at:Y 超出范围`；`frame:<N>` 大于等于估算总帧数（时长 × 帧率）→ 返回 `错误：视频约 N 帧，frame:M 超出范围`。越界不调用 ffmpeg、不留半成品。
- 提取失败（非 mp4、无法解码）→ 「错误：」开头说明，不留半成品。

**3.2b `get_video_info(source)`**

- `source` 支持会话临时视频 key（`videos/….mp4`）、聊天附件显示名与资产视频相对路径；返回视频时长、分辨率、帧率、码率、估算总帧数。
- 引用解析兜底：精确相对路径找不到时，按「同文件名」或「同净化 stem + 8 位哈希后缀」在资产根与会话临时目录递归唯一匹配（聊天上传的媒体落盘为 `<stem>.<hash8><ext>`，文件可能位于 `videos/` 等子目录）；匹配到多个时返回「匹配到多个文件」并列出候选，要求传完整相对路径。
- 基于 `ffmpeg -i` 的 stderr 解析（imageio-ffmpeg 不带 ffprobe）；估算总帧数 = round(时长 × 帧率)，部分容器无法解析帧率时该项不显示。
- 用于抽帧/截取前了解视频规格与合法时间范围；解析失败返回「错误：」开头说明。

**3.2c `get_audio_info(source)`**

- `source` 支持会话临时音频 key、聊天附件显示名与资产音频相对路径；返回音频时长、编码格式、采样率、声道布局与声道数、码率、文件大小。
- 引用解析规则与 §3.2b 完全一致（共用 `resolve_media_source`），聊天附件直接传显示名即可。
- 与 `get_video_info` 同源：基于 `ffmpeg -i` 的 stderr 解析音频流行；未知声道布局只显示名称、不猜数量，文件大小取本地文件实际字节数。
- 用于 `split_audio` / `clip_audio` 前确认总时长与编码规格；时长无法读取时返回「错误：」开头说明。
- 聊天上下文媒体说明必须给出可用引用方式（附件显示名与落盘 key），提示 LLM 把该值作为 `source` 传给媒体工具，避免其猜测路径后误判「文件不存在」。

**3.3 OSS 上传/删除（内部函数，非 @tool）**

- `sources/osshost/` 暴露：`test_or_create_bucket(cfg) -> (ok, msg)`、`upload_local(path, key_prefix) -> (signed_url, object_key, err)`、`delete_object(object_key)`。
- 依赖官方 `oss2` SDK；签名 URL 有效期 2 小时（覆盖单段最长生成等待）。
- 对象键：`audio/<sid>/<yyyymmdd-HHMMSS>-<rand6>.wav`。
- 读配置失败/未配置 → 返回统一错误「尚未配置 OSS 媒体托管（设置页 → 外部服务）」。

**3.4 参考本地音频的生成链路（改 `generate_video`）**

- `generate_video` 的 `audio_url` 扩展为「音频引用」：除原有公网 URL 外，允许传会话临时音频 key 或资产音频相对路径。
- 判定为本地引用时的流程（全部在工具内完成，LLM 无感）：
  1. 校验 OSS 已配置，否则返回「错误：参考本地音频需先配置 OSS 媒体托管（设置页 → 外部服务），或改传公网音频 URL」；
  2. 校验切片时长 ≤ 当前模型画像 `audio_max_seconds`、大小 ≤15MB、后缀 wav/mp3（超长时提示先调用 `split_audio`，不自动切）；
  3. **时长时间轴对齐校验**：单次生成的 `duration` 不得超过本次传入片段实际时长（容差 0.5 秒）。
     超过时直接报错：「本次参考音频片段只有 X 秒，单次视频时长不能超过该片段长度（请求 Y 秒）。要生成更长的总时长，请按 split_audio 切出的 seg_NNN 逐段生成：每段 duration 与对应子音频长度一致，全部生成完再用 merge_videos 合并；禁止用一段音频一次性生成长于该音频的整段视频。」
     该分支**不发起任务、不上传 OSS**，避免模型把「总时长」当成单段时长、被就近降级成上限后静默丢内容（如 18 秒音频切片 15 秒 + 3 秒后，仍用 15 秒切片请求 duration=18，旧逻辑会静默降级为 15 秒只生成一段）；
  4. `duration` 留空（0）时，自动取该片段实际时长（向上取整为整数秒）作为本次生成时长，保证逐段成片时长与子音频严格对齐，不再落回模型默认 5 秒；
  5. 上传 OSS → 得签名 URL；
  6. 按现有流程提交/轮询/下载；
  7. `finally` 阶段删除 OSS 对象（成功、失败、超时、下载失败均删；删除失败仅记日志，不影响主流程返回）。
- **参考音频与首帧/尾帧互斥**（wan3.0-video 服务端限制：`media` 中 `first_frame` 只能与 `last_frame` 共存）：三者同时出现时工具**自动降级**为「参考图 + 参考音频」——首帧原图移入 `references`、尾帧忽略、音频照常发送，并在正文标注「已降级：首帧不能与参考音频同时使用，已把首帧改为参考图…已忽略尾帧」，不得等到服务端报 `InvalidParameter` 才失败，也不得让模型误以为成片按首帧生成。
- 公网 URL 输入行为完全不变。

**3.5 编号与命名规则（子音频 + 子视频，重要）**

整条分段链路（切分 → 逐段参考生成 → 音乐类按需同号写回原音轨 → 排序合并）的正确性完全依赖编号，必须全链路统一：

- **子音频编号**：`split_audio` 输出统一命名为 `seg_NNN.wav`：
  - 编号**三位补零**起步（`seg_001`、`seg_002`、…）；段数超过 999 时位数自然扩展（`seg_1000`），不截断、不报错；
  - 编号与源音频时间轴严格一一对应：`seg_001` = [0, L)、`seg_002` = [L, 2L)、…（L 为切分长度），跳段/乱序即视为 bug；
  - 目录隔离源：默认全部落在会话临时侧 `SessionFiles/<sid>/audio_split/<源引用去后缀>/seg_NNN.wav`（资产音频用相对路径去后缀做子目录）；仅显式传 `path` 时才落到资产目录 `SessionFiles` 之外的目标目录——多音频并存时靠目录区分，文件名编号不会因来源不同而冲突；
  - 重切同一源先清空目录再写，保证编号连续无残留；
  - `split_audio` 返回正文必须按编号**升序**列出「seg_NNN → 起止时间 → key/相对路径」清单，作为 LLM 逐段引用的唯一依据。
- **逐段引用顺序**：LLM 参考子音频生成视频时，必须按 seg 编号**从小到大依次**作为 `generate_video` 的音频引用（先 seg_001、再 seg_002、…），不得乱序、不得跳段；每段对应的提示词应与该时间段在剧本/动作设计中的分镜对应。
- **子视频命名（由 `path` 表达）**：
  - 产物文件名统一由 `path` 决定：末段带扩展名即按该文件名落盘（如 `视频片段/舞剑_seg_001.mp4`），只传目录则在目录内自动命名；缺省保持现有 `视频-<YYYYMMDD-HHmmss>` 自动命名不变。同名仍按既有规则自动追加 ` (1)`；
  - 分段成片时 LLM 必须为每段传 `path="视频片段/<主题>_seg_NNN.mp4"`，**编号与其参考的子音频完全同号**（参考 `seg_002.wav` 生成的视频就叫 `<主题>_seg_002.mp4`），不得重新从 001 起；
- **排序算法**（工具与右键菜单共用，放 `sources/mediaops/`）：**自然排序**——把文件名切成数字段与非数字段，数字按数值比较、文本按字典序（`seg_2` < `seg_010`）；无数字时退化为文件名字典序。排序只看文件名，不看目录。

**3.6 `sort_media(sources)`（@tool）**

- 用途：把「按编号正确定序」封装成工具，让 LLM **先排序、再依序使用或合并**，不靠模型自己判断。
- `sources`：媒体引用列表（≥2 个），每项为会话临时 key 或资产相对路径；**允许音频、视频混合**，也允许两种来源混合。
- 行为：逐个解析校验（存在性、后缀属于音频/视频白名单），任一不可读 → 「错误：」开头并列出失败项，不返回顺序；校验通过后按 §3.5 自然排序规则重排（与传入顺序无关）。
- 返回正文必须是**机器可照抄的顺序清单**：`排序结果（共 N 项，按文件名编号升序）：1. <key/相对路径>｜2. …`，并附「可直接按此顺序逐段引用或传入 `merge_videos`」提示；若传入顺序与排序结果不同，额外注明「已重排」。
- 本工具只排序与校验，不移动、不复制、不删除任何文件。

**3.7 `merge_videos(sources, path="")`（@tool）**

- `sources`：视频引用列表（≥2 个），每项为会话临时视频 key（`videos/…mp4`）或资产相对路径，**允许两种来源混合**；逐个按现有两级根解析，任一不可读/非 mp4 → 「错误：」开头并列出失败项，不产生输出。
- 合并顺序：内部仍按 §3.5 自然排序重排（**不信任传入顺序**，作为兜底）；返回正文列出实际合并顺序供核对；若传入顺序与排序结果不同，注明「已按编号重排」。
- 合并实现：ffmpeg concat demuxer。合并前先用 `probe_stream_signature` 探测每段的视频（编码/分辨率/帧率/像素格式/时间基）与音频（编码/采样率/声道，含是否有音轨）流参数；**仅当所有片段签名完全一致**（含无音轨对称，如全部片段都没有音轨）时才走 `-c copy` 无损拼接。采样率、声道、分辨率、帧率、像素格式、时间基任一不一致，或有无音轨不对称时，`-c copy` 虽可能退出码为 0，却会在拼接处留下解码失败的损坏流（如 AAC 44100Hz 与 32000Hz 混拼，播放器在拼接点卡住），因此必须**主动跳过重编码**，不得依赖 copy 失败才降级；copy 尝试自身失败时同样降级重编码。重编码统一为 H.264 + AAC，并强制音频 44100Hz 立体声，保证拼接处参数连续、成片可正常播放；返回正文注明「已重编码」。
- 输出位置：默认写会话临时目录 `SessionFiles/<sid>/videos/合并-<YYYYMMDD-HHmmss>.mp4`，storage=temp；`path` 非空（用户直接或间接要求落盘）写资产目录，规则与 `generate_video` 落盘一致（目录自动命名、同名避让、`file_ops` 刷新）。已生成的临时合并结果事后要求落盘时复用 `save_video_to_assets`。
- 源文件不因合并被删除；合并失败不留半成品。
- 进度：合并可能重编码整片（长片可达数分钟），执行期间在视频进度注册表登记 `merge_videos` +
  `stage="encoding"`，总帧数取各源片段估算帧数之和，`-c copy` 与重编码两条路径都上报百分比
  （copy 失败降级重编码时取历史最大值，不回退）；前端把 `merge_videos` 纳入进度轮询集合，
  进度行显示「正在合并视频 <百分比>%… 已用时 N 秒（M 分钟）」，结束原地替换为
  「视频合并完成 / 失败，耗时 …」。

**3.8 `clip_audio(source, start_second, duration, path="")` / `clip_video(...)`（@tool，截取片段）**

- 用途拆分：`clip_audio` 截取音频、`clip_video` 截取视频，两者参数一致、职责互斥，
  不再用单一 `clip_media` 同时承担（视频精度要求与音频不同，混在一起会互相拖累）。
- 参考音频场景由 `clip_audio` 承担。wan3.0-video 等模型的参考音频是**整体对齐**——它能提取音色、
  跟上节拍，但**没有**精确指定时序的 API，不知道伴奏从哪秒结束、歌词从哪秒开始。直接把带前奏的
  完整 BGM 作为 `audio_url`，大概率出现「伴奏刚响角色就跟着瞎唱」。`clip_audio` 就是为解决这个
  时序错位问题新增的工具。
- 公共参数：
  - `source`：媒体引用（会话临时 key 或资产相对路径）。`clip_audio` 只接受
    `AUDIO_SUFFIXES`（.wav/.mp3/.m4a/.aac），`clip_video` 只接受 `VIDEO_SUFFIXES`（.mp4/.m4v）；
    传错类型返回「错误：」开头说明，不调用 ffmpeg。
  - `start_second`：起始秒数（含），支持小数秒（如 3.2 / 2.5），≥ 0。
  - `duration`：截取时长（秒），必须 > 0。参考音频建议不超过 15 秒（模型上限）。
  - `path`：可选。留空（默认）→ 输出到会话临时目录 `SessionFiles/<sid>/clips/`，不污染资产目录；
    传资产相对路径 → 落盘到资产目录（`file_ops` 刷新资产树）。输出后缀跟随源文件。
  - `metadata.tool` 记录实际工具名（`clip_audio` / `clip_video`），`metadata.clip` 结构不变。
- `clip_audio` 底层：调 `ffmpeg.clip_media`，`-c copy` 无损复制原音频流，速度快、不损音质；
  音频帧粒度约 20ms，截取误差可忽略。`split_audio`（§3.1）的等长切分同样复用该原语。
- `metadata` 在 `clip` 之外同时写入卡片数组：`clip_video` 写 `videos`、`clip_audio` 写 `audios`
  （`path/storage/duration/size_bytes`），并把这两个工具纳入 `react_agent._MEDIA_TOOL_NAMES`，
  使结果随 `tool_result` 下发：聊天窗口直接渲染视频/音频卡片（播放器、下载、「临时」标记），
  临时目录的产出无需用户去文件夹里找。
- `clip_video` 底层：调 `ffmpeg.clip_video`，**视频轨重编码**（libx264 veryfast crf20 yuv420p），
  因此可以从任意时间点精确起切，不被关键帧吸附：
  - 起点误差 ≤ 1 帧（帧率越高越精确），时长按帧对齐；
  - 起始时间加 1e-6 秒，避免请求恰好落在帧边界时因浮点取整退到前一帧；
  - 音频轨优先 `-c:a copy` 无损保留，与容器/编码不兼容时自动降级 `-c:a aac -b:a 192k`，
    音画同步与原片一致（实测 2 秒片段音频时长偏差 < 5ms）；
  - 返回正文附「精度：起始按帧对齐（误差 ≤ 1 帧），音频轨已保留」。
  - 与流复制的取舍：`-c copy` 只能按关键帧切（实测关键帧间隔 4 秒时，请求 2 秒实际产出 4.16 秒），
    视频必须重编码才能满足精确截取。
  - 进度：截取属于重编码长任务，工具执行期间在视频进度注册表登记 `clip_video` +
    `stage="encoding"`，按「截取时长 × 源帧率」推算总帧数后上报百分比；前端把 `clip_video`
    纳入进度轮询集合，进度行显示「正在截取视频片段 <百分比>%… 已用时 N 秒（M 分钟）」，
    结束原地替换为「视频截取完成 / 失败，耗时 …」。音频轨 copy 失败降级重截时百分比取历史
    最大值，不回退。
- 典型使用流程（参考音频）：
  1. LLM 先从用户处拿到音频段落结构（前奏从 0s、主歌/歌词从 N 秒、副歌从 M 秒…）；未告知时**先问**，不得自行猜测。
  2. 对要让模型对齐的那段调 `clip_audio(source="bgm.mp3", start_second=N, duration=D)` 截出纯目标片段。
  3. 把截出的片段作为 `generate_video` 的 `audio_url`；片段开头即歌词第一字，模型自然从视频第 0 秒开始对齐唱歌，不会在伴奏段就开唱。
  4. 如果用户明确要「整段音频做背景配乐」，直接用完整音频 + 在 prompt 里写清楚时序（wan3.0 不保证精确，但能大幅缓解错位）。
- 典型使用流程（视频片段）：裁掉片头片尾、截取某个镜头单独复用、为后续片段准备衔接素材时调 `clip_video`；
  它输出的是视频，不能直接当 `audio_url` 使用（需要音频参考时用 `clip_audio`）。
- 失败返回「错误：」开头中文说明，不留半成品。临时产出随会话清理，资产产出触发 `file_ops`。

**3.8b `extract_video_audio(source, start_second=0, duration=0, path="")`（@tool，从视频提取音频）**

- 用途：从指定视频提取第一条音轨并丢弃画面，输出独立音频文件；用于把成片里的 BGM、台词、歌声
  单独取出复用（可直接作为 `generate_video` 的 `audio_url`）。只需要画面片段时用 `clip_video`
  （§3.8），不要拿视频文件当音频引用。
- 参数与 §3.8 使用相同的 `source` / `start_second` / `duration` / `path` 名称，但时间语义如下：
  - `source` 只接受 `VIDEO_SUFFIXES`（.mp4/.m4v），传音频返回「错误：」且不调用 ffmpeg；
  - `start_second` 默认 `0`，必须为非负数字，支持小数；`duration` 默认 `0`，表示从 `start_second`
    一直提取到音轨结尾。`start_second=0, duration=0` 即提取整条音轨，`start_second>0, duration=0`
    即去掉开头后提取到结尾；`duration>0` 时保持原有指定长度片段提取行为；
  - 整轨 / 到结尾模式不向 ffmpeg 传 `-t`，只有正数 `duration` 才传；请求片段超过结尾时允许在
    实际结尾停止，返回与元数据使用产物实际探测时长，不把 `duration=0` 或请求值冒充实际时长；
  - 输出后缀由 `path` 决定：`.mp3`（默认）/ `.wav` / `.m4a` / `.aac`；`path` 后缀不是音频后缀
    （如 `a.mp4`）或没有后缀时，按默认 `.mp3` 归一；
  - `path` 留空 → 输出到会话临时目录 `SessionFiles/<sid>/clips/`，文件名保留源视频主名并带
    「音轨」标识与时间戳；传资产相对路径 → 落盘到资产目录（`file_ops` 刷新资产树），同名自动避让。
- 底层：调 `ffmpeg.extract_audio`，`-ss` 前置定位 + `-map 0:a:0 -vn`，只取第一条音频流并丢弃视频轨：
  - `.m4a` 优先 `-c:a copy` 无损复制，容器/编码不兼容时自动降级 `-c:a aac -b:a 192k`；
  - `.wav` 转 `pcm_s16le`；`.mp3` 转 `libmp3lame 192k`；`.aac`（ADTS 裸流）统一转码
    （复制后 ffmpeg 会把时长估错，实测 1.5 秒读成 2.51 秒）；
  - 不加 `-avoid_negative_ts make_zero`：与「`-ss` 前置 + 流复制」同用会把输出时长撑长；
  - 视频没有音频轨时返回「错误：该视频没有音频轨，无法提取音频。」，不留半成品。
- 返回正文按模式写明「已提取视频音轨」或片段实际起止时间，含源、实际时长、输出相对路径与
  临时 / 资产存储位置，并附「已丢弃视频轨，仅保留音频；输出格式按路径后缀（.mp3 默认 / .wav / .m4a / .aac）」。
- `metadata.tool == "extract_video_audio"`，`metadata.clip` 结构不变，其中 `start_second` 为请求起点、
  `duration` 为产物实际探测时长；同时写入 `metadata.audios` 卡片（`path/storage/duration/size_bytes`），
  聊天窗口直接渲染可播放的音频卡片（临时结果带「临时」标记）。
- 典型使用流程（视频取音频）：默认调用 `extract_video_audio(source="videos/xxx.mp4")` 提取整轨；
  只传 `start_second=3` 表示从第 3 秒提取到结尾；用户要求「把第 3 秒开始的 5 秒音乐取出来」时传
  `start_second=3, duration=5`。需要落盘时再传 `path="audio/xxx.mp3"`，无需为提取到结尾预先查询总时长。

**3.9 提示词引导**

- `video_gen_guide` / `_VIDEO_OPS_GUIDE` 新增「参考音频时序对齐（关键）」章节：
  1. wan3.0-video 的参考音频是**整体对齐**，没有精确指定时序的 API——直接把带前奏的完整 BGM 作为 `audio_url`，大概率出现「伴奏刚响角色就跟着瞎唱」。
  2. **必须先拿到音频段落结构**再调用工具：如果用户没说前奏/主歌/副歌分别从第几秒开始，**先问**，不得自行猜测。
  3. 拿到时间戳后，**用 `clip_audio`（§3.8）先截出要让模型对齐的那段**，再把截出的片段作为 `audio_url`；片段开头即歌词第一字，模型自然从视频第 0 秒开始对齐唱歌，不会错位。
  4. 如果用户明确要「整段音频做背景配乐」，直接用完整音频 + 在 prompt 里写清楚时序（如「前奏阶段角色不开口、歌词从第 N 秒开始张嘴唱歌」）。
  5. 需要从视频取画面片段（裁片头片尾、截某个镜头）时用 `clip_video`（§3.8），起点按帧对齐、音频轨保留；它输出视频，不能直接当 `audio_url`。
  6. 只想从视频里取声音（BGM / 台词 / 歌声）时用 `extract_video_audio`（§3.8b），默认提取整条音轨；
     只传 `start_second` 时从该起点提取到结尾，传正数 `duration` 时提取指定长度片段。输出 mp3（默认）
     或按 `path` 后缀输出 wav/m4a/aac，取出的音频可直接作为 `audio_url`。
- `video_gen_guide` 新增「长音频分段成片流程」：
  1. 用户要求按本地音频（聊天上传/资产文件）生成视频时，先 `split_audio` 切分（长度默认跟随当前视频模型画像的音频上限，用户在设置页选了具体秒数则按该值）；
  2. **需要逐段引用或合并前，先调用 `sort_media` 对相关子音频/子视频排序**，以工具返回的顺序清单为准，不得自行推断顺序；
  3. 严格按 `sort_media` 清单（即 seg 编号从小到大）依次把 `seg_001、seg_002…` 作为 `generate_video` 的音频引用逐段生成，不得乱序跳段；每段必须传 `path="视频片段/<主题>_seg_NNN.mp4"`，编号与参考的子音频完全同号；
  4. **每段 `duration` 必须等于该段子音频的实际时长**（如 seg_001 为 15 秒传 15，seg_002 为 3 秒传 3；留空时工具会自动按片段时长生成）；**单次 `duration` 不得超过本次传入的音频片段长度**——用户要 18 秒成片、模型单段上限 15 秒时，必须切成 15s + 3s 分别生成两个子视频再 `merge_videos` 合并，总时长 = 各段之和；严禁把 18 秒这样的总时长作为单段 `duration`（工具会直接报错拒绝），也不得接受模型自动降级成 15 秒；
  5. 第 2 段起，先对上一段子视频 `extract_video_frames(which="last")` 取尾帧，作为下一段的 `first_frame`，保证衔接；
  6. 每段生成完成/失败后 OSS 切片自动删除，无需手动清理；
  7. 未配置 OSS 时如实告知用户去设置页配置或改用公网 URL；
  8. 各子视频一律 `path` 留空生成到会话临时目录（沿用「默认临时、按需落盘」）；仅当用户直接或间接要求保存时，才在生成时传 `path` 落盘，或对已生成的临时子视频调用 `save_video_to_assets` 拷贝到资产目录；禁止用通用文件工具搬运视频；
  9. 对 MTV / MV、歌词演唱、舞蹈踩点、音乐短片等需要声音内容与原音频一致的音乐类视频，**每段生成后立即调用 `replace_video_audio(source=<该段生成视频>, audio_source=<同号 seg_NNN 原音频片段>)`**，不得错配完整歌曲或其他编号；以工具实际返回路径为准。全部片段替换成功后，**先对替换结果调用 `sort_media`，再把返回顺序传给 `merge_videos`**，不得混入替换前版本。替换始终保留源视频完整时长，原音频超长则截断、较短则末尾补静音；本地替换不调用生成模型、不经过 OSS。用户接受模型生成声音或只要无声画面时不强制替换。用户要求合成完整长视频（或分段全部完成后用户明确表示要合并）时同样遵守上述先排序、再合并规则；合并结果默认临时，落盘规则同上。
- `SYSTEM_PROMPT_VIDEO` 同步补一条：本地音频参考必须先切分再逐段生成，禁止把整段长音频直接提交；每段 `duration` 设为该段音频实际时长，单次时长不得超过本次音频片段长度（18 秒成片须 15s+3s 两段再合并）；逐段引用与合并前必须先调用 `sort_media` 获取编号顺序；分段产物默认临时存储，子视频命名必须带三位编号。音乐类视频需要原音轨一致性时，每段生成后必须先用 `replace_video_audio` 写回同号原音频，再对替换结果排序合并；未成功替换不得声称音轨已与原音频一致，本地替换不使用 OSS。
- 切片/提帧结果均为临时产物，只有用户要求落盘时才写资产，禁止用通用文件工具搬运。

### 4. 资产面板右键菜单「切分音频」与「合并视频」

**4.1 切分音频**

- 位置：资产列表右键菜单「复制路径」项之后，先加菜单分割线，再加「切分音频」项。
- 可见性：仅当选中项**全部为音频文件**（`.wav/.mp3/.m4a/.aac`）时显示；支持多选（1..N）。
- 行为：点击后调 `POST /api/assets/split_audio {sid, paths, segment_seconds}`（长度按生效规则：跟随模型取画像 `audio_max_seconds`，用户选了具体秒数则按该值），后端逐个切分（输出规则：菜单作用于资产文件，固定写入源文件旁 `<源stem>_splits/seg_NNN.wav`，与 @tool 默认临时不同），全部完成后统一 `file_ops` 刷新资产树；部分失败时返回每个文件的成功/失败明细。
- 快捷键：建议 `Ctrl+Shift+A`（实现时如冲突另选并在菜单显示），菜单样式沿用无前置图标 + 尾部快捷键说明的既有规范。
- 切分结果文件名冲突：目标 `_splits` 目录已存在时先清理旧 `seg_*.wav` 再重切，不动目录中其它文件（与工具共用 `split_local_audio`）。

**4.2 合并视频**

- 位置：紧跟「切分音频」菜单项之后，**不再加分割线**。
- 可见性：仅当选中项**全部为视频文件**（`.mp4/.m4v`）且数量 ≥2 时显示。
- 行为：点击后调 `POST /api/assets/merge_videos {sid, paths}`，后端按 §3.5 自然排序（文件编号从小到大）合并（合并实现与 `merge_videos` 工具共用同一套 ffmpeg 逻辑，copy 优先、失败重编码）。
- 输出位置：**资产目录**——第一个源文件所在目录，命名 `<首个源文件stem去编号>_合并.mp4`（如源为 `舞剑_seg_001.mp4…` 则输出 `舞剑_合并.mp4`），同名自动追加 ` (1)`；完成后 `file_ops` 刷新资产树，源文件保留。
- 部分文件不可读/非 mp4 时整体中止并列出失败项，不产生输出；合并失败不留半成品。
- 进度：合并可能重编码整片（长片可达数分钟），后端在视频进度注册表的 **`<sid>#assets`** 独立命名空间登记 `merge_videos` + `stage="encoding"`，按已处理帧数上报百分比（copy 与重编码两条路径均上报，降级重编码时取历史最大值不回退）；结束（含失败）立即清空该命名空间。
  - 独立命名空间的原因：注册表按会话只保留最新一个任务，资产面板合并若直接用 `<sid>` 会把聊天里正在显示的生成/调色/截取进度覆盖掉。
  - 资产面板每 500ms 轮询 `GET /api/video/progress?key=<sid>#assets`（该接口 `key` 缺省回退为 `sid`，向后兼容），把同一条 toast 就地刷新为「正在合并视频 <百分比>%… 已用时 N 秒（M 分钟）」；合并结束由正常/失败提示覆盖。
- 快捷键：建议 `Ctrl+Shift+M`，冲突则实现时另选。

### 5. 删除联动

- **会话临时音频被删除**（chip unlink、`/api/session_ext_files/delete`、会话整体删除）时：同步删除 `SessionFiles/<sid>/audio_split/<该音频key去掉后缀>/` 整个目录。实现上在 `delete_session_ext_file` 与批量删除接口内按命名约定定位切片目录并删除。
- **资产音频删除**：不联动删除右键菜单产出的 `_splits/` 目录，由用户在资产面板自行删除（资产树中可见）；@tool 默认切片在会话临时目录，随会话清理，与资产音频是否存在无关。
- 临时子视频/帧图片的清理沿用既有 `data-temp-key` 气泡删除逻辑，不新增规则。

### 6. 依赖与打包

- 新增 Python 依赖：`oss2`（OSS 客户端）、`imageio-ffmpeg`（自带静态 ffmpeg/ffprobe 二进制，免用户安装；切片与提帧统一调其子进程）。Windows 与 macOS（含 ARM64）均有官方 wheel，打包时随 PyInstaller 一并收集，需验证 macOS 下签名/公证不受影响。
- 不引入 pydub 等纯封装库。

### 7. 非目标

- 不做 OSS 文件管理界面（Bucket 内容仅在阿里云控制台查看）；
- 不做按 DashScope 实时模型列表自动同步画像（官方无能力元数据接口，新模型仍需人工补录画像条目）；
- 不做参考视频（`reference_video`）与视频编辑接入（仅预留 OSS 通道复用）；
- 不改动公网 URL 参考音频的现有行为。

## 二、验收标准

**设置页与配置**

- [x] AC-1 「外部服务」卡片 Tavily 之后出现「阿里云 OSS 媒体托管（可选）」组（不加分割线，4 字段），字段顺序为 AccessKey ID → AccessKey Secret → Endpoint → Bucket；Endpoint 行尾「测试连接」、Bucket 行尾「创建」，两按钮等宽等高（96×38）且与所在行输入框同行等高；仅 AccessKey Secret 下方显示「没有 AccessKey？」RAM 申请链接；刷新后值持久保留，密钥字段以 password 显示。
- [x] AC-2 「测试连接」只探测 Endpoint 是否可达（匿名被 403 拒绝也算可达），不校验 Bucket；「创建」只创建 Bucket：不存在 → 创建（私有 ACL + 7 天生命周期）并提示；已存在 → 「已存在，无需创建」；名被占用/权限不足/网络错误 → 中文原因；缺项 → 提示缺哪几项。
- [x] AC-2b 保存设置时若 OSS 四项本次有变化且 AK/SK 齐全 → 自动创建 Bucket（已存在则提示无需创建），结果随保存响应回传并在界面提示；建桶失败不阻塞配置保存；OSS 四项未变化或 AK/SK 缺失时不发起任何 OSS 网络请求。
- [x] AC-2c 是否启用 OSS 只看 AK/SK 是否同时非空；Bucket / Endpoint 留空保存时归一为默认 `cat-workshop-media` / `oss-cn-beijing.aliyuncs.com`，不得以这两个字段是否有值判断启用状态。
- [x] AC-3 视频模型卡片出现「音频切分长度」下拉（跟随模型 / 5 / 10 / 15，默认跟随模型），保存生效；非法值归一为跟随模型。
- [x] AC-3b 切换视频模型（如 wan3.0-video → 不支持音频的模型）且配置为「跟随模型」：`split_audio` 报「当前视频模型不支持参考音频」；未收录新模型同样走保守画像并报该错误。
- [x] AC-3c 配置手动选 15s 但当前模型画像 `audio_max_seconds` 更低：`split_audio` 与 `generate_video` 均直接报错，不静默提交。
- [x] AC-4 未配置 OSS 时其他功能（含公网 URL 参考音频）完全不受影响。

**音频切分工具**

- [x] AC-5 对会话临时音频切分：按生效长度（跟随模型取画像 `audio_max_seconds`，否则取配置/显式值）产出 `audio_split/<源key无后缀>/seg_001.wav…`，编号三位补零、连续、与时间轴顺序严格一致、统一 wav、时长正确；返回正文按编号升序列出「seg_NNN → 起止时间 → key」清单。
- [x] AC-5b 段数 >999 时编号位数自然扩展（`seg_1000`），不截断不报错，自然排序仍正确（`seg_999` < `seg_1000`）。
- [x] AC-6 对任意来源（会话临时 / 资产）音频切分且不传 `path`：切片一律落在 `SessionFiles/<sid>/audio_split/<源引用去后缀>/`，返回正文明确写「会话临时目录…未写入资产」，资产目录无新增、`file_ops` 不触发——用户说「先不落盘」时同样如此。
- [x] AC-6b 显式传 `path`（用户要求落盘）：切片写入该资产相对目录，返回正文写「资产目录…已落盘」，并触发 `file_ops` 刷新资产树；越界路径报错且不写文件。
- [x] AC-7 时长不足一段时产出 seg_001 且不报错；显式传 `segment_seconds` 覆盖配置；越界（<1 或 >60）报参数错误。
- [x] AC-8 重复切分同一源：先清空目标目录再写，无旧编号残留；非音频后缀/损坏文件/越界路径 → 「错误：」开头，不产生输出。
- [x] AC-9 无会话 ID 或临时目录不可创建 → 错误，不落盘。

**首尾帧提取工具**

- [x] AC-10 对临时/资产视频提取 first/last/both：PNG 写入 `SessionFiles/<sid>/images/frames/`，返回正文含临时引用 URL，聊天可正常显示。
- [x] AC-11 传 `path` 落盘：帧写入资产并刷新资产树；事后落盘可复用 `save_image_to_assets`。
- [x] AC-12 非 mp4/损坏视频 → 「错误：」开头，无半成品。
- [x] AC-12a `which=at:<秒>`：调用 `ffmpeg.extract_frame(at_seconds=...)`，文件名为 `<stem>_at_<秒>s.png`，返回正文标注「X 秒处帧」并含视频时长。
- [x] AC-12b `which=frame:<N>`：调用 `ffmpeg.extract_frame(frame_index=N)`，文件名为 `<stem>_frame_<N>.png`，返回正文标注「第 N 帧」。
- [x] AC-12c `at:<秒>` 超出视频时长 → 返回「错误：视频时长仅 X 秒，at:Y 超出范围」，不调用 ffmpeg；`frame:<N>` 超出估算总帧数 → 返回「错误：视频约 N 帧，frame:M 超出范围」。
- [x] AC-12d `which` 非法值（middle / at:abc / frame:x / 负数）→ 「错误：」开头，不调用 ffmpeg。
- [x] AC-12e `get_video_info(source)`：返回时长、分辨率、帧率、码率、估算总帧数；非视频/无法解析 → 「错误：」开头。
- [x] AC-12f `clip_audio`：只接受音频后缀，调 `ffmpeg.clip_media` 流复制截取；临时/资产落点与命名同 §3.8，`metadata.tool == "clip_audio"`，且 `metadata.audios[0]` 带 `path/storage/duration` 并随 `tool_result` 下发，聊天窗口渲染音频卡片（临时结果带「临时」标记）；资产落盘刷新 `file_ops`。
- [x] AC-12g `clip_video`：只接受视频后缀，调 `ffmpeg.clip_video` 重编码视频轨，起点按帧对齐（误差 ≤ 1 帧）、时长按帧对齐；音频轨优先 copy、失败降级 aac；返回正文含「精度：起始按帧对齐（误差 ≤ 1 帧），音频轨已保留」，`metadata.tool == "clip_video"`，且 `metadata.videos[0]` 带 `path/storage/duration` 并随 `tool_result` 下发，聊天窗口渲染视频卡片（临时结果带「临时」标记）。
- [x] AC-12i `get_audio_info(source)`：返回时长、编码、采样率、声道（含声道数）、码率、文件大小；非音频/时长无法解析 → 「错误：」开头。
- [x] AC-12j 媒体引用按显示名兜底（所有媒体工具共用 `resolve_media_source`：`split_audio`、`clip_audio`、`clip_video`、`extract_video_frames`、`get_video_info`、`get_audio_info`、`sort_media`、`merge_videos`、视频生成的参考音频）：聊天附件（落盘为 `<stem>.<hash8><ext>`）与 `videos/` 等子目录下的临时文件，传显示文件名即可解析；同名文件多处存在时报「匹配到多个文件」并列出候选，要求传完整相对路径。
- [x] AC-12h 类型互斥：`clip_audio` 传视频 / `clip_video` 传音频 → 「错误：」开头，不调用 ffmpeg；`start_second < 0`、`duration ≤ 0` → 同样报错且不产生文件。
- [x] AC-12j `extract_video_audio` 的**显式正数 `duration` 片段调用**：只接受视频后缀（.mp4/.m4v），调 `ffmpeg.extract_audio` 丢弃视频轨提取音频；`path` 留空时产出 `SessionFiles/<sid>/clips/` 下的新 MP3，`path` 后缀为 .wav/.m4a/.aac 时按该格式输出、非音频后缀或无名后缀归一为 .mp3；片段模式返回正文写明实际起止时间与「已丢弃视频轨」，`metadata.tool == "extract_video_audio"`，`metadata.audios[0]` 带 `path/storage/duration` 并随 `tool_result` 下发；资产落盘刷新 `file_ops`，传音频源/非法时间参数 → 「错误：」且不调用 ffmpeg。
- [x] AC-12k `ffmpeg.extract_audio` 编码策略：`.m4a` 先 `-c:a copy`、失败降级 `aac 192k`；`.wav` 转 `pcm_s16le`；`.mp3` 转 `libmp3lame 192k`；`.aac` 统一转码（复制会把时长估错）；视频无音频轨 → 「错误：该视频没有音频轨，无法提取音频。」且不留半成品。
- [x] AC-12l `extract_video_audio(source)` 默认从第一条音轨提取整条音频；`start_second>0, duration=0` 从指定起点提取到结尾，均不传 `-t`；`duration>0` 的既有片段提取不变。返回正文与 `metadata.clip.duration` 使用实际探测时长，整轨模式明确写「已提取视频音轨」。

**OSS 即传即删链路**

- [x] AC-13 `generate_video` 传本地音频引用（临时 key 或资产路径）：上传 OSS → 提交任务 → 结束后 OSS 对象被删除（成功、服务端失败、超时、下载失败四种结局都删，可用 mock 断言 `delete_object` 被调用且对象键匹配）。
- [x] AC-14 未配置 OSS 传本地音频 → 明确错误引导配置或改用公网 URL，不发起上传与任务。
- [x] AC-15 本地音频时长 > 当前模型画像 `audio_max_seconds`（或 >15MB）→ 错误提示先 `split_audio`，不自动切分、不上传。
- [x] AC-15b 本地音频片段 15 秒、显式传 `duration=18`：返回「错误：本次参考音频片段只有 15 秒…请按 seg_NNN 逐段生成…merge_videos 合并」，**不发起任务、不上传 OSS、不静默降级为 15 秒**。
- [x] AC-15c 本地音频片段 15 秒、`duration` 留空：按该片段实际时长 15 秒调用生成（不再落回模型默认 5 秒）；片段 3 秒则按 3 秒生成。
- [x] AC-15d 参考音频与首帧/尾帧互斥（wan3.0 服务端限制）：同时传 `first_frame`/`last_frame` 与 `audio_url` → 工具自动降级为「参考图 + 参考音频」，首帧移入 `references`、尾帧忽略、音频照常发送，正文含「已降级：首帧不能与参考音频同时使用…」「已忽略尾帧」，请求正常发起且不出现服务端 `InvalidParameter`。
- [x] AC-16 OSS 删除失败仅记日志，主流程正常返回生成结果。
- [x] AC-17 公网 URL 音频引用行为与本期前完全一致（不上传、不删除）。

**右键菜单**

- [x] AC-18 资产列表单选音频 → 右键菜单在「复制路径」后显示分割线 +「切分音频」；选中非音频或音视频混选 → 不显示；多选纯音频 → 显示且批量切分。
- [x] AC-19 点击后每个文件生成 `_splits/seg_NNN.wav`，资产树刷新；部分失败时界面给出逐文件明细。

**删除联动**

- [x] AC-20 删除会话临时音频（chip unlink 与气泡删除两条路径）→ 对应 `audio_split/<源key无后缀>/` 目录一并删除；其他音频的切片目录不受影响。
- [x] AC-21 删除资产音频 → `_splits/` 保留；删除会话 → `SessionFiles/<sid>/` 整体清理（含切片目录），资产目录不受影响。

**命名编号与合并工具**

- [x] AC-25 `generate_video` 传 `path="视频片段/舞剑_seg_001.mp4"` 时产物即为该文件名（临时与资产模式均生效）；只传目录时按时间戳自动命名；同名避让；工具签名不含 `name` 参数。
- [x] AC-26 自然排序：`seg_2` 排在 `seg_010` 前；无数字文件按字典序；排序只看文件名不看目录。
- [x] AC-27 `merge_videos` 混合来源（临时 key + 资产路径）乱序传入 ≥2 个 mp4：按自然排序合并，返回正文列出实际顺序；默认写 `SessionFiles/<sid>/videos/合并-<时间戳>.mp4`（storage=temp），资产目录无新增。
- [x] AC-28 源参数一致时 `-c copy` 无损合并；参数不一致（含 `-c copy` 会静默放行的音频采样率/声道差异、有无音轨不对称等）必须在合并前主动检出并重编码，**不得依赖 copy 失败才降级**；重编码统一音频为 44100Hz 立体声；合并结果可正常播放、时长为各段之和（ffmpeg mock 验证 concat 输入顺序、输出参数，以及采样率不一致时跳过重编码）。
- [x] AC-29 `merge_videos` 传 `path` 落盘资产并刷新资产树；少于 2 个源、任一源不可读/非 mp4 → 「错误：」开头列出失败项，不产生输出；源文件合并后保留。
- [x] AC-30 临时合并结果事后落盘可复用 `save_video_to_assets`。

**右键菜单**

- [x] AC-31 资产列表选中 ≥2 个纯视频文件 → 右键菜单「切分音频」后紧跟「合并视频」（无分割线）；含非视频或仅 1 个 → 不显示。
- [x] AC-32 「合并视频」点击后输出落在第一个源文件所在目录，命名 `<首个源文件stem去编号>_合并.mp4`（如 `舞剑_合并.mp4`），同名避让；资产树刷新，源文件保留；任一源失败整体中止并列明细。

**提示词与流程**

- [x] AC-33 `video_gen_guide` 含完整分段成片流程（切分→先 `sort_media` 排序→带三位编号逐段生成→尾帧衔接→OSS 即删→按需合并），`SYSTEM_PROMPT_VIDEO` 含「本地音频必须先切分」「逐段引用与合并前必须先调用 sort_media」「子视频命名必须带三位编号」规则。
- [x] AC-33b `video_gen_guide` 含「每段 duration = 该段子音频实际时长」「单次 duration 不得超过本次音频片段长度」「18 秒成片 → 15s + 3s 两段 → merge_videos」的强制规则与示例。
- [x] AC-34 端到端（mock 模型）：LLM 对 30s 本地音频的成片请求依次调用 `split_audio` → `sort_media` → `generate_video`(path=…_seg_001.mp4) → `extract_video_frames`(last) → `generate_video`(path=…_seg_002.mp4, first_frame=尾帧)；用户要求合并时先 `sort_media` 再调用 `merge_videos`。
- [x] AC-35 分段成片默认临时：各子视频 `metadata.videos[].storage == "temp"`，文件落在 `SessionFiles/<sid>/videos/`，资产目录无新增；用户要求落盘后调用 `save_video_to_assets` 拷贝，资产树刷新且原临时文件保留。
- [x] AC-36 `sort_media` 对乱序传入的音频/视频混合列表返回按编号升序的清单（`seg_2` 在 `seg_010` 前），正文可被 LLM 直接照抄；传入顺序已正确时不标注「已重排」，乱序时标注。
- [x] AC-37 `sort_media` 任一项不可读/后缀非音频视频 → 「错误：」开头列出失败项，不返回顺序；工具不移动/复制/删除任何文件（mock 断言无写操作）。
- [x] AC-38 音乐类视频要求原音轨一致时，每段生成后逐段调用 `replace_video_audio` 写回同号 `seg_NNN` 原音频；全部替换成功后只对替换结果 `sort_media` → `merge_videos`，不混入生成版本。替换直接读取本地会话文件、不经过 OSS，未替换成功不得声称声音已与原音频一致。
- [x] AC-39 `merge_videos` 合并前用 `probe_stream_signature` 比对每段视频（编码/分辨率/帧率/像素格式/时间基）与音频（编码/采样率/声道，含是否有音轨）流签名，仅全部一致才走 `-c copy`；当片段间存在 `-c copy` 会静默放行但破坏播放的差异（典型：音频采样率不同，如一段 44100Hz、一段 32000Hz，或声道数/有无音轨不一致）时，必须跳过重编码，且重编码强制 AAC 44100Hz 立体声；产物在拼接处不得出现解码错误（`ffmpeg -v error` 解码 0 错误），内置播放器可顺畅播过拼接点。回归覆盖：采样率不一致不触发 copy、全片段无音轨仍允许 copy、copy 失败降级重编码、copy 与重编码全失败抛错且不留半成品。
- [x] AC-40 `merge_videos` 执行期间在视频进度注册表登记 `merge_videos` + `stage="encoding"` 并按已处理帧数上报百分比（copy 与重编码两条路径均上报，降级重编码时百分比不回退），前端进度行显示「正在合并视频 <百分比>%… 已用时 …」，结束后原地替换为「视频合并完成 / 失败，耗时 …」，注册表清空。
- [x] AC-41 `clip_video` 截取期间登记 `clip_video` + `stage="encoding"`，总帧数按「截取时长 × 源帧率」推算并上报百分比（源帧率探测失败时只保留耗时行），前端进度行显示「正在截取视频片段 <百分比>%… 已用时 …」，结束后原地替换为「视频截取完成 / 失败，耗时 …」，注册表清空。
- [x] AC-42 资产面板右键「合并视频」执行期间在视频进度注册表的 `<sid>#assets` 独立命名空间登记 `merge_videos` + `stage="encoding"` 并按帧上报百分比（≥99 夹到 99），资产面板每 500ms 轮询 `GET /api/video/progress?key=<sid>#assets` 把同一条 toast 就地刷新为「正在合并视频 <百分比>%… 已用时 N 秒（M 分钟）」，结束后注册表清空、toast 被合并结果覆盖；合并期间聊天里同时存在的生成/调色/截取进度不受影响（按 `sid` 读取仍是原任务）。

## 三、涉及文件

**新增**

- `sources/mediaops/__init__.py`、`sources/mediaops/ffmpeg.py`（时长/规格探测 `probe_duration` / `probe_video_info` + 两条截取原语：`clip_media` 流复制（音频）与 `clip_video` 视频轨重编码（音频优先 copy、失败降级 aac，帧级精确）+ `extract_audio` 视频转音频（丢视频轨，按输出后缀选编码）+ 首尾帧与 `at_seconds` / `frame_index` 提取 + concat demuxer 合并）、`sources/mediaops/naming.py`（自然排序）、`sources/mediaops/resolve.py`（媒体引用解析）、`sources/mediaops/tools.py`（`split_audio` 等长切分 → 循环调 `ffmpeg.clip_media`、`clip_audio` / `clip_video` 两个截取 @tool、`extract_video_audio`（从视频提取音频）、`extract_video_frames`（which 支持 `first|last|both|at:<秒>|frame:<N>`，返回正文含视频时长，越界校验）、`get_video_info`、`sort_media`、`merge_videos`）
- `sources/osshost/__init__.py`、`sources/osshost/client.py`（连接测试/创建、上传、删除）
- `test_cases/mediaops/test_mediaops_tools.py`（编号/切分/排序/合并/提帧/配置归一）
- `test_cases/mediaops/test_ffmpeg.py`（`probe_stream_signature` 流签名解析 + `merge_videos` 流参数预检路由：采样率/声道/有无音轨不一致跳过重编码、copy 失败降级、全失败抛错不留半成品、全片段无音轨仍允许 copy）
- `test_cases/osshost/test_oss_client.py`（配置归一、缺项、签名 URL）
- `test_cases/video/test_video_local_audio.py`（本地音频 OSS 即传即删、name 命名）

**修改**

- `sources/core/app_config.py`（`oss_*` 四项 + `audio_split_seconds` 读写与归一，「跟随模型」用哨兵值如 `0`）
- `sources/video/capabilities.py`（`VideoProfile` 新增 `audio_max_seconds` 字段；wan3.0-video=15，其余=0）
- `sources/webui/api_config.py`（配置下发/保存、`/api/oss/test`）、`sources/webui/api_assets.py`（`/api/assets/split_audio`、`/api/assets/merge_videos`；合并期间在视频进度注册表 `<sid>#assets` 命名空间登记任务并按帧更新百分比，结束清空）
- `sources/video/tools.py`（`audio_url` 本地引用分支与即传即删、`generate_video` 新增 `name` 参数）、`sources/agents/react_agent.py`（注册 `MEDIA_TOOLS`、新增 `_MEDIA_TOOL_NAMES`）
- `sources/core/prompt_enhancers.py`、 `sources/core/prompts.py`（指南与系统提示词）
- `sources/webui/uploads.py`（`delete_session_ext_file` 级联删切片目录；批量删除复用同一函数）
- `static/index.html`（OSS 组 + 切分长度下拉 + 菜单项）、`static/settings.js`（读写/测试按钮）、`static/assets-sidebar.js`（切分/合并请求；合并期间 `_startMergeProgressPoll` 轮询 `/api/video/progress?key=<sid>#assets`，toast 就地刷新百分比与已用时）、`static/app-core.js`（工具中文名；`VIDEO_PROGRESS_TOOL_NAMES` 纳入 `clip_video` / `merge_videos`，补充 `encoding` 阶段文案与「视频截取」「视频合并」耗时行）
- `requirements.txt`（`imageio-ffmpeg`、`oss2`）、打包脚本（收集 imageio-ffmpeg 二进制）
- `test_cases/video/test_video_local_audio.py`、`test_cases/webui/test_session_files.py`（切片联动删除）、`test_cases/agents/test_retrieval_mode_binding.py`
- `specs/done/视频生成.md`（追加 `name` 参数与本地音频/合并入口说明）
- `sources/mediaops/ffmpeg.py`（`merge_videos` 合并前用 `probe_stream_signature` 预检各段视频/音频流参数；采样率/声道/有无音轨/分辨率/帧率/像素格式/时间基任一不一致时主动跳过重编码并强制 AAC 44100Hz 立体声，避免 `-c copy` 静默产出拼接处解码失败、播放卡住的损坏文件；`merge_videos` 与 `clip_video` 新增 `on_percent` 进度回调，改走 `_run_with_progress` 按帧回报百分比，取消/超时清理半成品）

## 四、设计决策（请评审确认）

1. **ffmpeg 依赖选型**：采用 `imageio-ffmpeg`（pip 自带静态二进制），用户无需安装 ffmpeg；如你有其他偏好（如要求系统 ffmpeg）请指出。
2. **OSS SDK**：采用官方 `oss2`。
3. **切片输出统一转码为 wav**：保证参考音频后缀恒合法、避免 mp3 `-c copy` 的帧对齐问题；代价是切片体积略大（15s 立体声约 2.5MB，远低于 15MB 上限）。
4. **@tool 切片默认不落盘**：`split_audio` 无论源文件在临时目录还是资产目录，`path` 留空时切片一律写会话临时目录、不写资产——分段成片是一次性的中间产物，用户说「先不落盘」时更不该产生资产目录；需要长期保留或想在资产树看到切片时显式传 `path`（或改用资产右键「切分音频」，菜单场景本就作用于资产文件，固定落 `<stem>_splits/`）。
5. **右键菜单快捷键**建议 `Ctrl+Shift+A`，冲突则实现时另选。
6. **签名 URL 有效期 2 小时**：覆盖「视频生成最大等待时间」上限 60 分钟 + 冗余；过期自动重新签名（每次生成都新上传新签名）。
7. **OSS 生命周期 7 天自动删除**：作为即传即删之外的兜底（防异常残留累积费用）。该规则只删除 Bucket 内的文件对象，Bucket 容器本身永久有效、无需重复创建；规则是我们自建策略，非阿里云默认行为。
8. **编号规则**：`split_audio` 产物固定 `seg_NNN.wav`（三位补零、与时间轴一一对应、>999 自然扩展位数）；分段成片子视频用 `path="视频片段/<主题>_seg_NNN.mp4"` 强制编号且**编号与参考的子音频同号**；LLM 必须按编号从小到大依次引用子音频；合并排序采用自然排序（数字按数值），兼容用户手动命名的非补零文件。
9. **合并编码策略**：优先 `-c copy` 无损快速；源流参数不一致时自动降级重编码（H.264+AAC）并在返回正文注明。
10. **右键「合并视频」输出落资产**（第一个源文件所在目录），与工具默认临时不同——菜单操作对象本来就是资产文件，结果随源文件可见可管。
11. **切分长度采用「跟随模型优先」**：能力画像新增 `audio_max_seconds`（wan3.0-video=15s、其余=0 表示不支持音频），下拉默认「跟随模型」，可选 5/10/15 覆盖；生效长度不得超过画像值。画像为静态内置表，新模型必须人工补录，不会随 DashScope 自动更新；未收录模型按保守画像（不支持音频）处理。
12. **顺序由工具决定、模型只照抄**：新增 `sort_media` @tool，先生成机器可照抄的升序清单；提示词要求逐段引用与合并前必须先调用它。`merge_videos` 内部仍做自然排序兜底，不信任模型传入顺序。这样模型不承担任何排序判断。
13. **ffmpeg 层按用途保留两个截取原语**：`clip_media` 走流复制（音频用，快且无损），`clip_video` 重编码视频轨（视频用，帧级精确、音频优先 copy 降级 aac）。原 `split_audio` 等长切分曾用 ffmpeg segment filter 一次性切完（`ffmpeg -i src -segment_time N -c copy output_%03d.wav`），现在改成 tools.py 层循环调 `ffmpeg.clip_media(src, out, start, dur)` 实现。好处是：① 避免两套独立实现漂移（修 bug / 加参数只需改一处）；② 音频截取与视频截取互不迁就——音频保持无损快路径，视频得到帧级精度（§3.8）。原 `split_audio` 工具名保留不变，内部实现对上游完全透明。
14. **`clip_media` 的 `audio_codec` 参数**：默认空串用 `-c copy` 无损复制原流，输出后缀跟随源文件；`split_local_audio` 循环调用时传 `"pcm_s16le"` 强制输出 wav（决策 3 要求）。这样同一个原语既能无损截取音频，也能保证等长切分统一输出 wav（分段成片场景），互不妥协。

## 五、补充：ComfyUI 视频提供方的参考音频差异

- 当 `video_provider=comfyui` 时，参考音频**不经过 OSS**：本地 wav / mp3 直接上传到 ComfyUI 的 input 目录，任务结束即从应用侧遗忘（ComfyUI 无删除接口，文件可留存）。
- ComfyUI 参考音频沿用 1~15 秒、≤15MB、wav / mp3 的校验；参考图生视频最多 3 段，按顺序映射到 `ref_audios.ref_audio_0..2`。
- DashScope 的本地音频 → 切片 → OSS 暂存 → 即传即删链路保持不变。
- 详见 `specs/done/ComfyUI生视频接入.md`。
