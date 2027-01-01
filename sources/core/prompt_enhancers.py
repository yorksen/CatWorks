#!/usr/bin/env python
# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
"""prompt_enhancers.py — LLM 提示词增强资源库

当前职责：托管 Mermaid 语法知识库，供 react_agent 中的 @tool `mermaid_syntax`
按需查询。相比把全部语法塞进系统提示词（每次请求都耗费 token），工具化让
LLM 仅在真正画图时才获取对应图型的语法参考与正误示例。

扩展方式（新增其他特殊任务的参考资源）：
  1. 在本模块新增一组常量 + 查询函数（如 get_xxx_reference(topic)）
  2. 在 react_agent.py 增加对应的 @tool 并在 LLM 可见的提示词中说明用法
"""

from sources.mediaops import color

# ---------------------------------------------------------------------------
# Mermaid 语法知识库（与当前打包的 Mermaid 10.9.1 对齐）
# ---------------------------------------------------------------------------

# 通用规则：任何图型都适用，随每次工具查询一并提供
_MERMAID_GENERAL = """【通用规则（适用所有图型）】
1. 代码块用 ```mermaid 围栏，首行必须是图型声明（如 classDiagram），每张图只用一种图型
2. 注释只能用 %% 且必须独占一行；文本中严禁 <!-- -->、//、# 等注释写法
3. 节点/成员/边文本含 ( ) [ ] { } : | , " 等特殊字符时必须整体用双引号包裹；需显示双引号时写成 &quot;
4. 文本换行：flowchart 用 <br/>；类图/时序图不支持换行，不要用 \\n
5. 中文文本可直接使用；箭头符号各图型专属，严禁跨图型混用"""

# 输出前自查清单：随每次工具查询一并提供
_MERMAID_CHECKLIST = """【输出前自查】
1. 声明行正确：类图=classDiagram、时序=sequenceDiagram、状态=stateDiagram-v2、流程=flowchart、ER=erDiagram
2. 全篇无 <!-- --> 注释、无跨图型混用的箭头
3. 特殊字符文本已加双引号；flowchart 边标签 |文字| 内无括号
4. 类图成员每行一个；时序图 alt/loop/par 片段都有 end"""

# 各图型语法分节。键为标准图型名，值为该图型的完整参考文本
_MERMAID_SECTIONS = {
    "类图": """【类图 classDiagram】
声明：首行写 classDiagram。绝对禁止用 graph/flowchart 画类图（它们没有类成员、接口概念）

成员写法（类块内每个成员独占一行，类型在前）：
- 属性：可见性+类型+名称，如 -String name、+int age
- 方法：+create()；带返回类型：+getInstance() Singleton（返回类型写在括号后空格分隔）
- 构造函数：-Singleton()（可与类同名）
- 接口：类块内第一行写 <<interface>>
- 泛型：List~int~（必须用波浪号，严禁 List<int>）

关系箭头只允许（父类/接口在左）：
- A <|-- B 继承（实线三角）
- A <|.. B 实现（虚线三角；也可写 B ..|> A）
- A *-- B 组合（实心菱形）
- A o-- B 聚合（空心菱形）
- A --> B 关联（实线箭头）
- A ..> B 依赖（虚线箭头）
- A -- B 普通连线

基数只能用引号写在线两端：Student "1" -- "*" Course : 选修
基数取值："1" 一个、"*" 多个、"1..*" 一到多个、"0..1" 零或一个

正确示例：
```mermaid
classDiagram
    class Animal {
        <<interface>>
        +String name
        +makeSound() String
    }
    class Dog {
        +String breed
        +bark() void
    }
    Animal <|-- Dog
    Dog "1" --> "*" Bone : 拥有
    note for Dog "宠物类"
```

常见错误：
- 用 graph TB/flowchart 画类图（最常见的致命错误）
- 编造箭头：<|!--、|-->、--|>（方向相反）等均不存在
- 在类名/文本后写 HTML 注释 <!-- -->
- 类成员写成一行；或把类型写在名称后面（如 age: int 的写法属于其他图风格）
- 在类图里用鸦脚符 ||--o{（那是 erDiagram 语法）""",
    "时序图": """【时序图 sequenceDiagram】
声明：首行写 sequenceDiagram
参与者：participant U as 用户（别名用 as，后接名字，不用方括号）
消息格式：A->>B: 文本（冒号必需）
消息箭头只允许：
- A->>B 实线同步（带箭头）
- A-->>B 虚线返回
- A-)B 异步消息
- A--)B 异步返回
- A->B 实线无箭头
组合片段：alt/else/end、opt/end、loop/end、par/and/end（都必须有 end）
说明：Note over A,B: 文本 或 Note right of A: 文本

正确示例：
```mermaid
sequenceDiagram
    participant U as 用户
    participant S as 系统
    U->>S: 请求(id=1)
    S-->>U: 返回结果
    alt 命中缓存
        S-->>U: 缓存数据
    else 未命中
        S->>DB: 查询
    end
    Note over U,S: 全流程说明
```

常见错误：
- 使用 -->、->|> 等不存在的箭头
- 消息缺冒号；participant[用户] 方括号写法
- alt/loop/par 忘写 end""",
    "状态图": """【状态图 stateDiagram-v2】
声明：首行写 stateDiagram-v2（必须带 -v2 后缀）
转移：A --> B: 事件（冒号后写触发事件/条件）
起点终点：[*]
说明：note right of A: 文本

正确示例：
```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running: start()
    Running --> Paused: pause
    Paused --> Running: resume
    Running --> [*]
    note right of Running: 运行中
```

常见错误：
- 漏掉 -v2 后缀（会按旧语法渲染，特性缺失）
- 用 graph/flowchart 画状态图；转移标签缺冒号""",
    "流程图": """【流程图 flowchart】
适用：流程图、架构图、活动图、组件图、用例图、通讯图（协作图）、部署图、对象图
——Mermaid 10.9.1 没有活动图/组件图/用例图/通讯图的原生语法，这些图一律用 flowchart 表达
声明：首行写 flowchart TB（纵向）或 flowchart LR（横向）
节点形状：[矩形] (圆角) {菱形判断} [(数据库)] [[子流程]] ((圆形))
箭头只允许：--> 实线箭头、--- 实线、-.-> 虚线箭头、==> 加粗箭头
边标签两种写法：A -- 文本 --> B 或 A -->|文本| B
 边标签 |文字| 内禁止出现括号：写 A -->|create| B，不要写 A -->|create()| B（括号会导致整图解析失败）

正确示例：
```mermaid
flowchart TB
    A[开始] --> B{是否登录?}
    B -- 是 --> C["显示主页(欢迎)"]
    B -->|否| D[登录页]
    C --> E[(数据库)]
    D -.-> A
```

常见错误：
- 节点文本含括号/冒号/逗号却不加双引号 → 必须写 C["显示主页(欢迎)"]
- 把 classDiagram 的 <|-- 用进 flowchart
- 通讯图里用 sequenceDiagram 的 ->> 箭头
- 泳道（swimlane）用 subgraph 表达：subgraph 模块名 ... end""",
    "ER图": """【ER图 erDiagram】
声明：首行写 erDiagram
实体关系：CUSTOMER ||--o{ ORDER : places（关系标签前必须有冒号）
基数符号由 |o、||、}o、}|、o| 等组合而成
实体属性块：实体名 { 类型 名称 } 每行一个属性

正确示例：
```mermaid
erDiagram
    CUSTOMER ||--o{ ORDER : places
    ORDER ||--|{ LINE-ITEM : contains
    ORDER {
        int id
        string status
    }
```

常见错误：
- 在 classDiagram 里用 ||--o{（类图不支持鸦脚符）
- 关系标签缺冒号；属性写成 name: int 形式（应为 int name）""",
    "其他图型": """【其他图型】
思维导图 mindmap（层级缩进表达，无箭头）：
```mermaid
mindmap
  root((主题))
    分支一
      子项
    分支二
```
甘特图 gantt：
```mermaid
gantt
    title 项目计划
    dateFormat YYYY-MM-DD
    section 阶段一
    任务A :a1, 2026-01-01, 10d
    任务B :after a1, 5d
```
时间线 timeline：
```mermaid
timeline
    title 发展历程
    2024 : 事件一
    2025 : 事件二
```
饼图 pie：
```mermaid
pie
    title 占比
    "甲" : 40
    "乙" : 60
```""",
}

# 查询别名 → 标准图型名（小写、去空格后匹配）
_MERMAID_ALIAS = {
    "类图": "类图", "classdiagram": "类图", "class": "类图", "uml类图": "类图",
    "时序图": "时序图", "序列图": "时序图", "顺序图": "时序图",
    "sequencediagram": "时序图", "sequence": "时序图",
    "状态图": "状态图", "状态机": "状态图", "statediagram": "状态图",
    "statediagram-v2": "状态图", "state": "状态图",
    "流程图": "流程图", "flowchart": "流程图", "流程": "流程图", "graph": "流程图",
    "活动图": "流程图", "组件图": "流程图", "用例图": "流程图",
    "通讯图": "流程图", "通信图": "流程图", "协作图": "流程图",
    "架构图": "流程图", "部署图": "流程图", "对象图": "流程图", "泳道图": "流程图",
    "泳道": "流程图",
    "er图": "ER图", "erdiagram": "ER图", "er": "ER图", "e-r": "ER图", "实体关系": "ER图",
    "其他": "其他图型", "其他图型": "其他图型", "思维导图": "其他图型", "mindmap": "其他图型",
    "脑图": "其他图型", "甘特图": "其他图型", "gantt": "其他图型",
    "时间线": "其他图型", "timeline": "其他图型", "饼图": "其他图型", "pie": "其他图型",
}


def get_mermaid_syntax(topic: str = "all") -> str:
    """查询 Mermaid 语法参考。topic 为图型名（如"类图"）或 all。

    返回：通用规则 + 指定图型语法/正误示例 + 自查清单；
    topic 无法识别时返回可用图型列表提示；all 返回全部分节。
    """
    t = (topic or "").strip().lower().replace(" ", "")
    if t in ("", "all", "全部", "所有", "*"):
        body = "\n\n".join(_MERMAID_SECTIONS[k] for k in
                           ("类图", "时序图", "状态图", "流程图", "ER图", "其他图型"))
        return _MERMAID_GENERAL + "\n\n" + body + "\n\n" + _MERMAID_CHECKLIST
    key = _MERMAID_ALIAS.get(t)
    if key is None:
        return ("未识别的图型「" + topic + "」。可用图型：类图、时序图、状态图、流程图（含活动图/"
                "组件图/用例图/通讯图等替代画法）、ER图、其他图型（思维导图/甘特图/时间线/饼图）；"
                "或传 all 获取全部。")
    return _MERMAID_GENERAL + "\n\n" + _MERMAID_SECTIONS[key] + "\n\n" + _MERMAID_CHECKLIST


# ---------------------------------------------------------------------------
# 文件操作指南（供 react_agent 中的 @tool `file_ops_guide` 按需查询）
# ---------------------------------------------------------------------------

_FILE_OPS_GUIDE = """【文件操作工具指南（精简版）】

 重要：本指南返回后，你必须**立即调用下方对应的文件操作工具**真正执行用户请求，
严禁只查询本指南就直接输出最终回答——查询指南本身不改变任何文件。

- 工具一览
- 目录类：create_directory(path)｜delete_directory(path)｜rename_directory(path,new_name)｜copy_directory(path,target_dir="")｜move_directory(path,target_dir="")｜list_directory(path="")｜list_session_files(path="")（只读，列会话临时目录）｜delete_session_file(path)（删除会话临时目录中的单个文件）
- 文件类：create_file(path,content)（新建文本文件，支持 .md/.txt/.json/.lrc，未指定或其他扩展名补 .md，已存在则覆盖）｜write_file_content(path,content)（按路径覆盖，不存在则创建；**若目标是当前打开的编辑态文件则只写内存**）｜append_file_content(path,content)（在文件末尾追加，不存在则创建；**长文档分段写入用**）｜read_file(path,offset=0,limit=8000)（可分页读取，长文件按 offset 续读）｜count_file_chars(path)（只统计资产文件的总字符数/字数，不返回正文）｜rename_file(path,new_name)｜copy_file(path,target_dir="")｜move_file(path,target_dir="")｜delete_file(path)
- 局部编辑类（只传差异、不传全文，改大文件优先用）：replace_text(path,old,new="",count=1)（精确字符串替换，count=1 要求唯一匹配、count=-1 替换全部、new 为空即删除）｜insert_after(path,anchor,content)（在唯一锚点字符串之后插入）｜insert_before(path,anchor,content)（在唯一锚点字符串之前插入）｜read_lines(path,start=1,end=0)（按行号读取，返回「行号| 正文」）｜replace_lines(path,start,end,content="")（按行号区间替换，content 为空即删除该区间）｜patch_file(path,diffs)（一次提交多处修改，任一失败整体回滚）
- 协同编辑/当前文件：get_current_asset_file()（返回 path/filename/editing/dirty，**不含内容**）｜list_unsaved_files()（列出当前会话所有已编辑未保存文件的相对路径）｜save_current_edit_file()（存档**当前打开的资产文件**，无需路径）｜save_asset_file(path)（存档**指定文件**：该文件有未保存内容才写盘，否则什么都不做；可存档任意文件）

- 复制 / 移动规则（copy_*、move_*）
1. 两个参数都是**完整相对路径**：path 是源文件/文件夹；target_dir 是**已存在的目标目录**（留空=资产根目录；不存在先 create_directory，不能把目标写成带文件名的路径）。
2. 复制到**同一目录**（target_dir 等于源所在目录）：自动生成「原名 副本.ext」，重复执行递增「 副本 2」；复制到**其他目录**保留原名，目标已有同名时退化为「 副本」，绝不覆盖。
3. **移动不改名、不覆盖**：目标目录已存在同名项会报错；目标不能与源所在目录相同；文件夹不能移入自身或自身子目录。
4. copy/move 支持任意类型文件与整个文件夹（递归），这是它们与 read+create 变通方案的区别——移动/复制 .docx、图片等非 Markdown 文件只能用这四个工具。
5. 移动正在编辑或有未保存内容的文件/文件夹时，编辑状态自动迁移，不会丢失内容。

- 选用规则
1. 路径一律用**完整相对路径**（如 "docs/a.md"）；不确定就先 list_directory("") 查看结构。
2. list_directory 只列**资产目录**；要看上一轮生成/搜索到、尚未落盘的图片或视频，用
   list_session_files("")（或 list_session_files("images")），返回的临时相对路径可直接
   作为参考素材传给图片/视频工具，不要凭空猜测临时文件名。
   用户明确要求删除某个临时文件时用 delete_session_file(path)；仍被回答或文档引用的
   临时文件不要删，用户上传的附件也仅在明确要求时删除。
3. 改「当前打开的文件」：先 get_current_asset_file 取 **path**，再 write_file_content(path, content=完整内容)；切勿传 filename。若该文件有已编辑未保存内容（含面板已关闭但未存档），系统会只改内存缓存、不落盘，需再 save_asset_file(path) 才会写入磁盘；你无需关心当前写入内存还是磁盘。修改前用 read_file(path) 读取，它会优先返回未保存的最新内容。
4. 改「其他指定文件」同样用 write_file_content(path,content)；新建文件用 create_file(path,content)。新建 .txt/.json/.lrc 时直接传入对应扩展名，系统原样保留；不传扩展名或其他扩展名会补成 .md。
5. 重命名/删除文件用 rename_file / delete_file；目录操作同理。复制/移动到其他目录用 copy_file/copy_directory/move_file/move_directory（见上方规则，不要用 read+create 变通处理文件夹或非 Markdown 文件）。**rename_file 的 new_name 必须带扩展名**（如 "01_clip.mp4"、"笔记.md"），省略扩展名会报错，不会自动补全。delete_file / delete_directory 会优先移入系统回收站（可在系统回收站还原）；回收站不可用时才直接删除，回答用户时按工具返回结果如实说明是「移到回收站」还是「直接删除」。
6. 用户要求「保存/存档当前编辑内容」时：直接调用 save_current_edit_file()（无需先取路径）。
7. 用户要求存档某个指定路径的文件时：调用 save_asset_file(path)。
8. 读外部附件正文：按字符分页用 read_ext_file(name,key,offset,limit)；想看「第几行到
   第几行」用 read_ext_lines(name,key,start,end)（与资产 read_lines 一致，1-based 含首含尾）。
9. 用户要求「保存所有文件」时：先 list_unsaved_files() 取全部未保存路径，再**逐个**调用 save_asset_file(path)（逐个调用，勿与 list_unsaved_files 同批并发发出）。
10. 用户询问某个文件「有多少字 / 共多少字符」时：资产文件用 count_file_chars(path)；外部附件用 count_ext_file_chars(名称)；知识库文件用 count_kb_file_chars(名称)。只统计、不要为拿数字而整篇读取。

- 局部编辑规则（修改已有文件，尤其是大文件时必读）
1. 只改一处文字 / 一个参数值 / 一个术语 → 用 `replace_text(path, old, new)`，old 必须与原文逐字符一致（含空格、标点、全半角、换行）。count 默认 1 要求唯一匹配；匹配多处时报错并给出候选行号，此时请加长 old 或改用 count=-1 替换全部；new 留空即删除该片段。
2. 在某小节 / 标题后新增一段 → 用 `insert_after(path, anchor, content)`；在某标题前插入 → 用 `insert_before(path, anchor, content)`。anchor 要求唯一匹配（建议取一整行）；**系统会自动在插入内容与前后文本之间补换行分隔**，保证标题、分隔线（---）、列表等块级元素各自独占一行、不会粘连失效，无需自行在 content 首尾补「\n」。插入位置按**字符**计算（after=锚点末尾、before=锚点开头），不是整行行尾/行首。
3. 这些工具**只传差异、不传全文**，比「read_file 读全文 → write_file_content 写全文」省 token、少往返、不易错位；修改前先用 read_file / read_lines 定位锚点或行号，写入落点（内存 / 磁盘）同样由系统按编辑态自动判断，无需关心。
4. 需要按行号操作（如「第 120~135 行整段替换 / 删掉第 8~10 行」）→ 先用 `read_lines(path, start, end)` 看清行号与内容，再用 `replace_lines(path, start, end, content)`；行号 1-based、含首含尾，content 留空即删除该区间。
5. 同一文件有多处分散修改 → 优先用 `patch_file(path, diffs)` 一次原子提交。diffs 每项按 op 区分字段：replace 用 old/new（new 省略即删除）；delete 用 old；insert_after / insert_before 用 anchor/content（与同名单条工具语义一致：在锚点末尾/开头的字符位置插入，不是行尾/行首；系统自动在插入内容与前后文本之间补换行分隔，无需自行补 \n）；replace_lines 用 start/end/content（1-based 含首含尾，end 超出总行数自动截断，content 为空即删除该区间）。diffs 也可直接传 JSON 数组文本；全部校验通过后按位置从后往前应用，同一位置的多个插入按数组顺序生效；任一操作失败（锚点不唯一、行号越界、区间重叠）整体回滚、文件不变，按返回的失败项序号修正后重试。
6. 仅当要**整篇重写**或文件尚不存在时，才用 write_file_content / create_file。

- 长文档分段读写（内容较长时必读）
1. 写入：预计正文超过阈值（约 3000 字符 / 2500 汉字）时**禁止在单次工具调用里写完**。先用 create_file 写入首段，再对**同一路径**多次调用 append_file_content 追加后续段落，按章节/段落等语义边界切分。注意 write_file_content 是**覆盖**语义，重复调用会冲掉前面内容，追加务必用 append_file_content。
2. 绝对不得用「……（略）」「此处省略」等省略正文；再长也必须逐段写完，不得遗漏任何条目。
3. 读取：read_file 或读取外部/知识库附件时，若返回「共 N 字符、未读完」，按提示的 offset 继续读取，直到读全；不要只读一段就作答。
4. 完成后自查：累计写入的字符数是否与预期一致；读取的区间是否已覆盖全文；需要给出精确字数时用 count_file_chars / count_ext_file_chars / count_kb_file_chars 核对，不要估算。

- 高频错误
× 只调 get_current_asset_file 或 file_ops_guide 就回复"已完成"——实际没写任何内容
× 只传文件名而非完整路径
× 改已有文件却用 create_file（报错）
× 编辑态写完忘记 save_asset_file（内容只在内存，关闭即丢失）

- 完成后自查：是否真的调用了写入类工具？路径是否完整？用户要保存是否已 save？
"""


def get_file_ops_guide() -> str:
    """返回精简版文件操作工具指南。"""
    return _FILE_OPS_GUIDE


# ---------------------------------------------------------------------------
# 图像生成指南（供 react_agent 中的 @tool `image_gen_guide` 按需查询）
# ---------------------------------------------------------------------------

_IMAGE_OPS_GUIDE = """【图像生成工具指南】

 重要：本指南返回后，必须立即调用对应工具真正执行生成；只查询指南不产生任何图片。

- 触发规则（必须先执行）
  用户提出「画一张 / 生成图片 / 出图 / 改图 / 换风格 / 合成图片」等请求时，必须立即调用
  generate_image / edit_image 真正生成；禁止用文字描述画面、Markdown 图片占位或
  「临时预览」「几款方案」等说法冒充结果。查完本指南后也必须继续调用生成工具。
  用户要多个方案时分别调用（角色多视角定妆图等要求合成到同一张图的场景除外）。

- 工具一览
1) generate_image(prompt, path="", size="") —— 文生图：根据文字描述生成一张新图片。
2) edit_image(prompt, references=[...], path="", size="") —— 图生图：以多张已有图片为参考，
   按描述修改或生成新图片。{ref_limit_hint}
3) save_image_to_assets(path, target_path="") —— 图片已生成、用户事后才要求落盘/留档时，
   把会话临时目录里的图片复制到资产目录；不要重新生成。
4) describe_image(reference, question="") —— 识图：调用视觉模型获取一张已有图片的
   文字描述，用于回答「图里是什么 / 图上的文字 / 帮我看这张图」等问题；
   只读不写，不修改、不生成图片。
5) get_image_info(reference) —— 查询图片规格：格式、像素尺寸、位深、色彩模式、文件大小。
   用户问「这图多大 / 分辨率多少 / 什么格式 / 占多大体积」时用它，不要用 describe_image。
6) image_gen_guide() —— 本指南。
7) grade_image(source, path="", quality=95, keep_alpha=True) —— **图片调色**：
   按设置页选定的相机风格给已有图片调色，产出新图；**不接受风格参数**，
   只在用户明确要求调色时使用。

- 先检查已有图片，避免重复生成（必须先执行）
  在调用 `generate_image`（文生图）之前，必须先检查当前会话临时目录与资产目录是否已有
  可复用的图片，严禁为拿图而重复生成、浪费算力：
  1. 先用 `list_session_files("images")` 查看当前会话临时目录的图片，再用
     `list_directory("images")` 查看资产目录的图片；
  2. 若其中已有满足本次需求的图片（同主题 / 同内容，且用户未要求更新），**直接复用**：
     临时图用其临时相对路径或工具返回的 `/api/session_ext_image?sid=...&key=...` 引用，
     资产图用相对路径，写入文档时系统会自动转存——**严禁再次调用 `generate_image`**；
  3. 仅当临时目录与资产目录中都没有符合需求的图片时，才按下方选择规则调用生成工具；
  4. 例外：用户**明确要求**「重新生成 / 换一张 / 再画一张不同的」时，才允许重新生成，
     此时应先告知用户将重新生成而非复用已有图片。
  注：`edit_image` 是基于已有参考图做修改，本就需要参考图，不属于「重复生成」，不受此限。

- 选择规则
1. 用户只说「画一张 / 生成一张图」→ generate_image。
2. 用户要「基于这张图改 / 换风格 / 把这张图变成…」→ edit_image，并把参考图放进 references。
3. 用户询问图片内容（图里有什么、图上文字、看看这张图）→ describe_image，
   reference 传图片引用；需要聚焦某处时可带 question。
4. 用户询问图片规格（尺寸、分辨率、格式、体积）→ get_image_info，不要调用 describe_image。
5. 需要参考多张图时，把所有相关参考图按重要性顺序传入 references，**不要自行删减**
   用户明确要求参考的图片；只有总数超过上方上限时才须告知用户并请其取舍，
   不得擅自只选其中几张。
6. 识图与生成互不影响：describe_image 只取文字描述，不会改动原图；需要改图仍走 edit_image。

- 角色定妆图 / 多视角合成规则（重要）
  用户要求生成角色的多视角定妆图（含正面、左侧面、右侧面、背面、全身三视图等）时，
  **严禁为每个方向分别调用一次 generate_image**，必须在一次调用中把所有方向合成到
  **同一张图片**里。具体做法：
  1. prompt 里明确写：「角色定妆设定图 / character sheet / turnaround sheet，
     同一角色在一张图里展示 正面、左侧面、右侧面、背面 四个视角，
     所有角度角色外观、服装、发型、配色完全一致，白色或中性灰背景，
     标注 FRONT / LEFT / RIGHT / BACK，均匀排布整齐排列。」
  2. size 建议用 "2048x2048"（方图）或 "2752x1536"（横版排四个视角更宽裕），不要用 1024x1024；
     ComfyUI 文生图模板要求至少约 400 万像素（低于会被直接拒绝），因为低分辨率下人脸与
     眼睛细节会糊成一团。
  3. 一次生成四个角度合成图，后续如需单独裁切某一视角，再用 edit_image 裁切。
  4. 这样做比四次独立生成省 3/4 的算力，且四视角天然保持同一角色外观（独立生成易漂移）。
  5. 违反判断：当用户说「角色定妆」「角色设定」「character sheet」「turnaround」
     或同时列出多个方向（正面+侧面+背面 / 前+后+左+右）时，一律按本规则合成到一张图。

- 图片命名规则（重要）
1. 保存到资产目录时（generate_image / edit_image 的 path、save_image_to_assets 的
   target_path），文件名必须能体现画面内容，如 "images/翘嘴鱼-侧视.png"、
   "images/西湖-日落-海报.png"；严禁 img_1234、a1b2c3d4、随机串、纯时间戳等无意义名称。
2. 名称保持简短（建议不超过 20 个汉字或 40 个字符），用「-」或「_」分词，保留正确
   扩展名；同一主题多张图用序号区分，如 "翘嘴鱼-侧视-01.png"。
3. 用户要求保存/留档时不要只传 "images/" 交给系统自动命名；仅当用户明确只要临时
   预览、不落盘时才留空 path。

- 参数格式
1. prompt：直接写画面内容与风格要求，避免空泛；超过 5000 字符会被拒绝。
2. size：形如 "1024x1024"（宽x高，64~4096）；留空交给模型按提示词自动推荐，通常更好。
   ComfyUI 文生图建议留空或给足像素（如 2752x1536、2048x2048），低于约 400 万像素会被拒绝。
3. path：资产目录相对路径。留空（默认）→ 只生成到本次会话临时目录
   （images/<提示词摘要>-<时间戳>.<后缀>，系统自动按内容命名），随会话清理；
   仅当用户明确或可合理推断要求保存/留档/放进资产时，才传资产路径，如 "images/cat.png"。
   传 "images/" 表示保存到该资产目录并自动命名；传 "a/b/c"（无后缀）会自动补 .png/.jpg；
   不允许绝对路径或含 ".." 的路径。同名文件不会覆盖，会自动追加 (1)(2)。

- 参考图来源（edit_image）
1. 资产目录中的图片：references 传完整相对路径，如 "images/cat.png"。
2. 上一轮生成的临时图片：传其临时相对路径
   （可先用 list_session_files("images") 查实际文件名）或工具返回的
   /api/session_ext_image?sid=&key= 完整引用均可。
3. 用户本条消息拖入的图片：references 可传原始文件名（如 "cat.png"）或落盘 key
   （如 "cat.1a2b3c4d.png"），两者都有效。
4. 参考图单张不得超过 10MB；超限或不是有效图片会直接报错，不会发起生成。
5. 严禁用 read_file 读取图片（读不出内容且会误判）；参考图由系统在工具内部读取。
6. 识图（describe_image）的 reference 与上述参考图取值完全一致；
   识图只读，不占用图生图参考图数量上限，也不会改动原图。

- 保存与呈现
1. 默认是临时结果：只出现在聊天窗口，不写入资产面板，随会话删除清理。
2. 传了 path 的结果才写入资产目录，并刷新资产面板。
3. 临时结果在回答中必须使用工具返回的 /api/session_ext_image?sid=&key= 完整引用
   （不要改写成相对路径，否则会指向错误的资产位置）；资产结果用相对路径引用。
4. 用户事后才要求「落盘 / 留档 / 放进资产」时，直接调用 save_image_to_assets
   复制临时图片，不要重新生成；只复制不删除临时文件，聊天里的图片仍可查看。
5. 不得用 create_file / write_file_content 等通用文件工具搬运生成的图片。
6. 写入资产 md 时，图片引用按「相对该 md 所在目录」解析（与导入知识库的规则一致）；
   临时图片引用（含嵌套 images/ key）由系统自动复制到 md 同目录并改写，无需手工处理。

- 图片调色（grade_image）
1. 触发：用户明确说「调色 / 换个色调 / 统一成某风格 / 调成某相机那种感觉」时才调用；
   用户没要求时不得自动调色，也不要在生成后顺手加一步调色。
2. 分工：先有图片成品再调色；不要为了调色重新生成图片，也不得用调色替代生成。
3. 风格：由「设置 → 图片视频生成 → 调色 → 图片调色风格」决定，
   **工具调用时无法临时指定**。可用预设（ID（中文名）—— 风格定位）：
{color_styles}
4. 命名：写入资产目录的调色产物，文件名末尾附 `_调色(<风格中文名>)`，如
   `调色图片/主角_调色(哈苏).png`；风格中文名**先调用 get_image_color_style 查询**，
   不得凭记忆或从清单里猜测。只传目录走自动命名时不含风格后缀，
   需要带风格名时必须显式传完整文件名。
5. 用户要求「换成富士 / 徕卡那种风格」时：明确告知需先在设置页把「图片调色风格」
   改为目标风格，再重新调用本工具；不得声称工具能直接按指定风格调色。
6. 参数：source 支持会话临时图片或资产图片（png / jpg / jpeg / webp / bmp）；
   quality 仅影响 JPG / WEBP（默认 95；PNG 输出无损）；keep_alpha 仅对 PNG / WEBP 有意义
   （默认 true）。
7. 存储：path 留空 → 会话临时目录 videos/调色-<源stem>-<时间戳>；path 非空 → 资产目录，
   末段带扩展名视为完整文件名（仅 png / jpg / webp），否则视为目录并自动命名。
8. 安全：产出的是新文件，源图不会被修改；同名已存在时自动避让。
9. 批量：多张图要统一风格时逐个调用，同一批风格自然一致（都取自同一份设置）。
10. 失败：工具本身不因风格报错；观感不符合预期时提示用户在设置页换风格后重跑，
   不要反复调用同一工具盲试。

- 失败语义与禁止事项
1. 工具返回以「错误：」开头时，表示本次没有生成任何图片；必须据实告知用户并说明原因，
   不得声称已生成、不得编造路径。
2. 未配置模型/Key、无会话资产目录、触发限流（RPM 5）、超时（300 秒）都会以错误返回。
3. 一次调用只生成 1 张图片；需要多张时分别多次调用。
4. 不得把他人图片 URL 当作生成结果；结果链接由服务端下载后落盘，24 小时后原链接失效。
"""


def _current_image_ref_limit():
    """返回当前图生图参考图上限（张）；无法确定时返回 None。

    运行时从当前配置与所选模板/模型动态读取，不在文案中硬编码任何模型名或张数：
    - comfyui：取当前 i2i 模板声明的 reference.max（未声明则按 graph 已连槽位回退）；
    - 其它提供方：按当前编辑模型查能力上限（未知模型回退默认值）。
    任何异常都吞掉返回 None，避免指南查询影响主流程。
    """
    try:
        from sources.core import app_core
        cfg = app_core.get_image_config()
    except Exception:
        return None
    provider = (cfg.get("provider") or "dashscope")
    if provider == "comfyui":
        try:
            from sources.imggen import comfy_client, comfy_templates
            template = comfy_templates.resolve_template(
                "i2i", cfg.get("comfy_template_i2i"))
            if template is None:
                return None
            limit, unsupported = comfy_client.reference_capacity(template)
            if unsupported or not limit or limit <= 0:
                return None
            return int(limit)
        except Exception:
            return None
    try:
        from sources.imggen import tools
        return int(tools._max_edit_refs(cfg.get("edit_model") or ""))
    except Exception:
        return None


def get_image_ops_guide() -> str:
    """返回图像生成 / 编辑工具指南。参考图上限按当前配置动态注入，不写死模型与张数。"""
    limit = _current_image_ref_limit()
    if limit is not None:
        hint = (
            f"当前图生图参考图上限为 {limit} 张：超过会直接报错且不生成图片。"
            f"用户上传了多张参考图并要求参考时，应把所有相关参考图都传入 references"
            f"（只要总数不超过 {limit} 张），不要自行删减；若用户要求参考的图片超过"
            f" {limit} 张，须如实告知上限并请用户取舍，不得擅自只选其中几张。"
        )
    else:
        hint = (
            "参考图上限由当前提供方与所选模型/模板决定（可再次调用本指南时获取）；"
            "超过上限会直接报错。用户上传多张参考图并要求参考时，应把所有相关参考图"
            "传入 references（不超过上限），不要自行删减。"
        )
    return (_IMAGE_OPS_GUIDE.replace("{ref_limit_hint}", hint)
            .replace("{color_styles}", "\n".join(color.guide_lines())))


# ---------------------------------------------------------------------------
# 视频生成指南（供 react_agent 中的 @tool `video_gen_guide` 按需查询）
# ---------------------------------------------------------------------------

_VIDEO_OPS_GUIDE = """【视频生成工具指南】

 重要：本指南返回后，若本次要生成视频，必须立即调用对应工具真正执行；
 若只是把已生成的临时视频落盘，直接调用 save_video_to_assets，不要重新生成。

- 工具一览（按用途选，**一次只选一个**）
1) generate_video(prompt, path="", duration=0, resolution="", ratio="",
   audio_url="", silent=False) —— **文生视频**：只靠提示词生成，**不接受任何图片输入**。
2) generate_video_frames(prompt, first_frame, last_frame="", path="",
   duration=0, resolution="", ratio="", audio_url="", silent=False)
   —— **首尾帧生视频**：以指定图片控制开场/结束画面，**不接受 references**。
3) generate_video_references(prompt, references, path="", duration=0,
   resolution="", ratio="", audio_url="", silent=False)
   —— **参考图生视频**：提供 1 张或多张图片作主体/风格参考，**不接受 first_frame/last_frame**。
4) save_video_to_assets(path, target_path="") —— 把已生成的临时视频复制到资产目录
   （用于事后「落盘 / 留档 / 放进资产」；不要重新生成，也不要改用写文件工具）。
5) split_audio(source, segment_seconds=0, path="") —— 把本地音频按生效长度切成编号子音频
   seg_NNN.wav。切片默认写会话临时目录、**不写资产也不计入资产树**；只有用户明确要求
   「落盘 / 保存到资产」时才传 path（资产相对目录）。
6) clip_audio(source, start_second, duration, path="", max_duration=0, max_size_mb=0)
   —— 从音频中截取指定时间段（流复制无损），参考音频场景下用来先截出「纯歌词片段」
   再传给 audio_url，避免模型在伴奏段就开唱；max_duration / max_size_mb 为可选的
   时长上限与大小上限（0 = 不限）。
7) clip_video(source, start_second, duration, path="", max_duration=0, max_size_mb=0)
   —— 从视频中截取指定时间段，起点与时长按帧对齐、音频轨保留（起点误差 ≤ 1 帧）；
   用于裁掉片头片尾、截取某个镜头单独复用，或为视频编辑 / 延长准备合规素材。
8) extract_video_audio(source, start_second=0, duration=0, path="") —— 从视频中提取音频、
   丢弃画面；默认提取整条音轨，start_second>0 且 duration=0 时从起点提取到结尾，
   duration>0 时提取指定片段。输出独立音频文件（.mp3 默认 / .wav / .m4a / .aac）。
9) remove_video_audio(source, path="") —— 另存不含任何音轨的无声 MP4；视频流无损复制，
   源视频不变；源视频没有音轨时返回「无操作」，不复制文件。
10) replace_video_audio(source, audio_source, path="") —— 保留源视频画面，用指定音频完整
    替换全部旧音轨并另存 MP4；视频流无损复制，新音频为 AAC 192k。音频超长则截断、
    较短则末尾补静音，不循环、不混音、不裁短画面，源视频与源音频均不变。
11) sort_media(sources) —— 按文件名编号自然排序，返回可照抄的升序清单（引用/合并前必须先调用）。
12) extract_video_frames(source, which="both", path="") —— 提取视频帧 PNG。
   which 取值：first / last / both（默认）/ at:<秒>（如 at:2.5，支持小数）
   / frame:<N>（0-based 帧序号，如 frame:0 即首帧）。
   返回正文含视频时长，便于选择 at:<秒> 的合法范围。
13) merge_videos(sources, path="") —— 把编号子视频按文件名升序合并为长视频。
14) get_video_info(source) —— 读取视频时长、分辨率、帧率、码率、估算总帧数，
    clip_video / extract_video_audio / 抽帧前调用可了解画面规格与合法时间范围。
15) get_audio_info(source) —— 读取音频时长、编码、采样率、声道、码率、文件大小，
    split_audio / clip_audio 前调用可确认总时长与编码规格。
16) video_gen_guide() —— 本指南。
17) edit_video(prompt, source_video, reference_images=None, path="", duration=-1,
    resolution="") —— **视频编辑**：用自然语言指令修改已有视频，
    未被点名的部分保持不变；可增删改元素、换风格 / 光线、改台词。
18) extend_video(prompt, source_video, reference_images=None, path="", duration=-1,
    resolution="") —— **视频延长**：在已有视频基础上向前 / 向后 / 双向延长。
19) upscale_video(source_video, resolution="720P", path="") —— **视频超分**：
    把已有视频提升到 720P / 1080P（SeedVR2），只提升分辨率与细节，不改内容。
20) grade_video(source, path="", crf=12, keep_audio=True) —— **视频调色**：
    按设置页选定的相机风格给整段视频调色，产出新视频；**不接受风格参数**，
    只在用户明确要求调色时使用。
21) resize_video(source_video, resolution="720P", path="") —— **视频改分辨率**：
    只用本地 ffmpeg 插值把画面放大到 720P / 1080P，不做 AI 超分、不增强画质，
    只在用户明确要求「放大 / 改分辨率」而非「超分」时使用。

- 何时生成视频而不是图片
1. 用户明确要「视频 / 片段 / 动起来 / 几秒钟的画面」→ 视频生成。
2. 只要静态画面、海报、插画 → 用图像生成，不要调用视频工具。

- 参数格式（三个工具共享的通用参数）
1. prompt：视频内容、镜头、动作与风格，越具体越好；超过 5000 字符会被拒绝。
2. duration：秒；0 表示用模型默认。超出模型范围会自动取最近档位并告知「已降级」。
3. resolution：480P / 720P / 1080P；ratio：16:9 / 9:16 / 1:1。
   480P 出片更快、显存占用更低；720P / 1080P 更清晰但更慢。用户要求「快一点」或设备显存有限时优先 480P。
4. audio_url：参考音频，支持公网 https:// 或 oss:// 的 wav / mp3，
   时长 1~15 秒、单文件 ≤15MB；也接受会话临时音频 key 或资产相对路径
   （工具会在提交前自动上传 OSS、本轮结束立即删除对象，需先在设置页配置 OSS）。
   长音频不能整段提交，必须先 split_audio 切分后逐段引用。
5. path：产物落盘位置。留空 = 只输出到会话临时目录；传资产相对路径 = 落到资产目录。
   末段带扩展名即按该文件名落盘（分段成片时用 "视频片段/<主题>_seg_NNN.mp4"，
   编号与所参考的子音频完全同号，便于后续按编号合并）；只传目录则在目录内自动命名。
   三个生成工具都没有 name 参数，文件名一律由 path 表达。
6. silent：为 true 时成片完全不带音轨（既不会直通参考音频，也不会由模型生成环境音）；
   仅在用户明确要求「静音 / 不要任何声音」时传 true，且此时禁止同时传 audio_url / audio_urls。
   用户只是说「这一段不用配音」时不要传 silent——不传音频即可，模型会按提示词原生生环境音。
   三个生成工具（generate_video / generate_video_frames / generate_video_references）都支持该参数。

- 图片参数（按工具不同而不同）
1. generate_video_frames 专属：
   - first_frame（必填）：首帧图片；资产相对路径、会话临时 key、外部拖入原名均可。
   - last_frame（可选）：尾帧图片；填写则必须与 first_frame 同时提供，
     且模型需支持首尾帧（名称含 kf2v 或画像有 last_frame 能力）。
2. generate_video_references 专属：
   - references（必填，list）：参考图列表；数量上限以当前模型画像为准
     （wan3.0-video 最多 10 张、单张 ≤20MB）。
     prompt 里请写明「角色外观参考第 1 张图、服装参考第 2 张图」等关系。

- 落盘与临时（强制）
1. 用户说「先不落盘 / 不要保存 / 临时用一下 / 不要放进资产」时，所有媒体工具一律**不要传 path**，
   让产物留在会话临时目录（随会话清理）。
2. 是否落盘只看工具返回正文里的「输出位置」：写明「会话临时目录…未写入资产」才是没落盘；
   不得凭工具说明或自己的猜测向用户断言「没有落盘」。
3. 工具正文若显示「资产目录…已落盘」，回答用户时必须如实说明已写入资产，并告知可随时删除。

- 降级与如实汇报（强制）
1. 工具返回正文若含「已降级：…」，必须在回答中原样转述该条说明并写清最终生效值。
   例如首帧模式下工具提示「画幅由首帧决定，已忽略 ratio」时，要明确告知用户
   本次画幅以首帧为准、其指定的比例未生效。
2. 严禁按用户请求值描述结果：用户要 16:9 而工具返回「画幅 默认」时，
   回答中不得出现「画幅为 16:9」这类与工具结果矛盾的表述。
3. 时长、分辨率、画幅、模型、文件大小等字段一律以工具返回正文为准，不得用请求值覆盖。

- 生成方式选择（先看用户怎么说，再选工具）
判定口诀：先看用户有没有明确说「首帧 / 开场画面 / 从这张图开始」。
1. 没说 → **参考图模式** generate_video_references：把所有图片放进 references，
   无论 1 张还是多张都用这个工具；绝不调用 generate_video_frames。
   用户只给了图片但没提首帧，即便是单张图也属于参考图模式。
2. 明确说「开场画面 / 从这张图开始 / 作为开场」→ **首尾帧模式** generate_video_frames：
   传 first_frame（需要衔接时再加 last_frame）。
3. 用户没给图片 → **纯文生** generate_video。
4. 三种工具签名已从根本上互斥：generate_video 没有图片参数、
   generate_video_frames 没有 references、generate_video_references 没有首尾帧参数。
   只要选对工具，就不可能混用两种模式；选错工具会直接收到「错误：…请改用 XXX」的明确提示。
5. 用户给了多张图、但没提首帧 → 全部放进 generate_video_references 的 references，
   不要拆成「第一张当首帧、其余当参考图」——那会触发工具的互斥校验而报错。
6. 既想固定首帧又想用多张角色参考 → 先用 edit_image 以参考图合成首帧，
   再把合成图作为 first_frame 调用 generate_video_frames；不要混用两种工具。

- 视频编辑与延长（专用工具）
1. 适用：用户要对已有视频做修改（换角色、增删元素、换风格 / 光线、改台词）→ edit_video；
   要在原片基础上向前 / 向后 / 双向延长 → extend_video。
   两者都需要用户提供源视频；用户只有文字描述、没有素材时必须先追问，不得凭空生成。
2. 严禁用 generate_video / generate_video_frames / generate_video_references 冒充编辑或延长结果。
3. source_video 支持：会话临时视频 key、资产相对路径、聊天附件显示名、公网 https URL；
   格式仅 mp4 / mov。提示词中统一称「源视频」，不要编号成「视频1」。
4. reference_images（可选，0~10 张、单张 ≤20MB）用于替换主体、延续角色 / 服装 / 风格；
   按传入顺序称「图1、图2…」，例如「把源视频中的人物换成图1的角色」。
   超过 10 张或单张 >20MB 会直接报错，不会静默截断。
5. 画幅固定 adaptive（保持原视频宽高比）；duration=-1（默认）表示跟随源视频，
   显式值限制在 [2, min(30, 30-源视频时长)]，超出自动降级并如实告知。
6. 编辑 / 延长结果默认临时；用户要求留档时用 save_video_to_assets，不要重新生成。

- 视频编辑 / 延长调用前预检（强制）
1. 拿到源视频先调用 get_video_info(source) 读取时长、大小、分辨率、帧率，与当前模型
   限制比较（wan3.0 系列：单段 ≤15 秒、单文件 ≤100MB、≥16fps、单边 ≤4096、长宽比 ≤8:1）。
   仅当明确满足时才直接调用 edit_video / extend_video。
2. 超限必须先分段（不得已知超限仍硬调等报错）：
   clip_video(source, start_second=k×15, duration=15, max_duration=15, max_size_mb=100)
   逐段截取，起点按累计时长推进；段数与每段起止时间要在回答中告知用户。
3. 逐段编辑：每段调用 edit_video / extend_video，prompt 使用同一条指令；
   duration 保持默认 -1；各段 resolution 保持一致；path="<目录>/<主题>_seg_NNN.mp4"，编号与裁剪顺序一致；
   使用参考图时每一段都传同一组、同顺序的 reference_images，否则跨段角色 / 风格会漂移。
4. 合并：全部子视频生成后先调用 sort_media 排序，再把排序结果传给 merge_videos；
   不得跳过 sort_media 自行推断子视频顺序，也不得声称分段结果「与直接编辑整片完全一致」。
5. 回答中必须说明「源视频已按 N 段分别编辑后合并」，并提示分段之间可能存在人物外观、
   光线、运动衔接上的不一致（模型不保证跨段一致性），由用户决定是否接受。
6. 延长场景的分段规则：
   - 向后延长：只取尾段（最后 ≤15 秒）作为 extend_video 的源，成功后按
     「原片主体 + 延长结果」合并，不得把整片逐段延长后拼接；
   - 向前延长：只取首段（开头 ≤15 秒）作为源，合并顺序为「延长结果 + 原片主体」；
   - 双向延长：分别对首段、尾段执行向前 / 向后延长，再按
     「前置延长 + 原片主体 + 后置延长」合并；
   - 原片 ≤15 秒且只要整片延长时，直接单次调用 extend_video，不分段。

- 视频超分（upscale_video）
1. 适用：用户要求把**已有视频**提升到 720P / 1080P、变清晰、放大分辨率；不是重新生成，
   也不是编辑、延长、补帧。要改内容用 edit_video，要新画面用 generate_video*。
2. source_video 只支持会话临时视频 key、资产相对路径、聊天附件显示名；
   **不支持公网 URL、oss://、data:、file://**，用户只给链接时先提示上传 / 下载到会话。
3. resolution 只接受 720P / 1080P（大小写不敏感，默认 720P）；按短边计算并保持原画幅：
   横屏按高度、竖屏按宽度、方形按边长。源短边已达到目标时工具会直接返回「无需超分」。
4. 单次输入上限 60 秒 / 1GB；超长先用 clip_video 分段，逐段超分后用 merge_videos 合并。
5. 所需放大倍数超过模板上限（默认 4 倍）时会拒绝；此时建议改 720P 或先提升源分辨率。
6. 超分通常比生成更耗时（5 秒 720P 约数分钟，1080P 更久），调用前告知用户耐心等待；
   默认输出到会话临时目录，用户要求留档时再传 path。
7. 输出保持源帧率、时长与画幅，源有音轨时保留音轨；实际分辨率以工具返回为准。

- 视频改分辨率（resize_video）
1. 适用：用户说「放大 / 改分辨率 / 拉到 1080P / 只是把尺寸变大 / 不要 AI 处理」时使用；
   用户说「超分 / 提升画质 / 增强细节 / 变清晰」时用 upscale_video，两者不得混用。
2. 本工具只做 lanczos 插值重采样，不生成新细节、不接 AI 模型、不占 GPU，秒级完成；
   因此画质上限取决于源分辨率，追求真实细节时仍需 upscale_video。
3. 参数与 upscale_video 完全一致：source_video 同样不支持公网 URL；resolution 只接受
   720P / 1080P，按短边计算并保持原画幅；源短边已达到或超过目标时直接报错（不做缩小）。
4. 典型组合：先用 upscale_video 超分到 720P，再用 resize_video 放大到 1080P，
   可避开 AI 在 1080P 档可能出现的生成伪影；两段调用按顺序执行，不要合并成一次。
5. 输出保持源帧率、时长与画幅，音轨以 -c:a copy 原样透传；产物流参数与超分产物一致，
   可与超分片段用 merge_videos 无损合并。单次输入上限 1GB，超长先 clip_video 分段。

- 视频调色（grade_video）
1. 触发：用户明确说「调色 / 换个色调 / 统一成某风格 / 调成某相机那种感觉」时才调用；
   用户没要求时不得自动调色，超分与生成流程都不会自动调色。
2. 分工：先有视频成品再调色；不要为了调色重新生成，也不得用调色替代编辑或超分。
3. 风格：由「设置 → 图片视频生成 → 调色 → 视频调色风格」决定，
   **工具调用时无法临时指定**。可用预设（ID（中文名）—— 风格定位）：
{color_styles}
4. 命名：写入资产目录的调色产物，文件名末尾附 `_调色(<风格中文名>)`，如
   `调色视频/猜不透_MTV_1080P_优化_调色(蔡司).mp4`；风格中文名
   **先调用 get_video_color_style 查询**，不得凭记忆或从清单里猜测。
   只传目录走自动命名时不含风格后缀，需要带风格名时必须显式传完整文件名。
5. 用户要求「换成富士 / 徕卡那种风格」时：明确告知需先在设置页把「视频调色风格」
   改为目标风格，再重新调用本工具；不得声称工具能直接按指定风格调色。
6. 参数：crf 默认 12（12~23，与原超分产物一致）；keep_audio 默认 true，音轨 -c:a copy
   原样透传，false 时产物无音轨；整段调色，不支持只调某个时间段。
7. 存储：path 留空 → 会话临时目录 videos/调色-<源stem>-<时间戳>；path 非空 → 资产目录，
   末段带扩展名视为完整文件名，否则视为目录并自动命名。
8. 安全：产出新文件，源视频不会被修改，同名自动避让；单次输入上限 1GB，
   超长先用 clip_video 分段，逐段调色后用 merge_videos 合并。
9. 批量：多段视频要统一风格时逐段调用，同批风格自然一致（都取自同一份设置）。
10. 失败：工具本身不因风格报错；观感不符合预期时提示用户在设置页换风格后重跑，
   不要反复调用同一工具盲试。

- 已有材料优先（强制）
1. 生成视频前，先检查当前会话资产里是否已有本次要用的材料：
   角色定妆图（如「角色定妆」「角色设定」目录）、场景图（如「背景图」「场景」目录）、
   剧本与动作设计（如「剧本」「动作设计」「分镜」等 .md/.txt 文件）。
   不确定路径时先 list_directory("") 逐层查看，不要假设材料不存在。
2. 只要存在剧本或动作设计文档，**必须先用 read_file 读取相关章节**，把其中的分镜、
   招式/动作顺序、镜头运动、节奏、时长节点写进 prompt；严禁不看文档、仅凭用户一句话
   自行重写动作设计。
3. 只要存在角色定妆图，**必须作为 references 传入 generate_video_references**
   （未指定首帧时），并在 prompt 中写明角色外观、服装、发型与参考图一致；
   存在场景图时，按用户要求一并作为 references，保证背景一致。
4. 用户明确指定某张场景图/定妆图作为开场画面时，改用 generate_video_frames 传 first_frame；
   不要再调用 generate_video_references。
5. 复用前先确认文件内容与本次主题相关；不相关或仅为旧版本时不要硬套，改用其中可复用的
   角色/场景/动作片段，并在回答中说明取舍。
6. 生成完成后，在回答中说明本次使用了哪些材料（例如「参考角色定妆图 3 张、剧本与动作设计」），
   便于用户核对。

- 参考音频时序对齐（关键）
1. wan3.0-video 的参考音频是**整体对齐**：模型能提取音色、跟上节拍、让角色张嘴，
   但**没有**精确指定时序的 API——它不知道伴奏从哪秒结束、歌词从哪秒开始。
   直接把带前奏的完整 BGM 作为 audio_url，大概率出现「伴奏刚响角色就跟着瞎唱」。
2. **必须拿到音频段落结构**后再调用工具。如果用户没说前奏/主歌/副歌分别在第几秒，
   **先问**：「请告诉我前奏、主歌（歌词）、副歌分别从第几秒开始，我会按段落截取并生成。」
   不要盲猜时间戳。
3. 拿到时间戳后，**用 clip_audio 先截出要让模型对齐的那段**，再把截出的片段作为 audio_url：
   clip_audio(source="bgm.mp3", start_second=3.2, duration=5.0)
   → 截出的片段开头就是歌词第 1 个字，模型自然从视频第 0 秒开始对齐唱歌，
   不会出现「伴奏前奏就开唱」的错位。
4. 如果用户明确要「整段音频做背景配乐」，那就直接用完整音频作为 audio_url，
   但 prompt 里必须写明：「前奏阶段角色不开口、只做肢体动作；歌词从第 N 秒开始，
   角色张嘴唱歌」——wan3.0 不保证精确，但能大幅缓解错位。
5. 需要从视频里取画面片段（裁片头片尾、截某个镜头）用 clip_video：起点与时长按帧
   对齐、音频轨保留；它输出的是视频，不能直接当 audio_url 使用。
   只想从视频里取声音（BGM / 台词 / 歌声）用 extract_video_audio：默认提取整条音轨，
   也可指定起点，duration=0 提到结尾或传正数提取片段；输出 mp3（默认）或按 path 后缀
   输出 wav/m4a/aac。要无声画面用 remove_video_audio，要完整换声音用 replace_video_audio。
6. **首帧/尾帧与参考音频互斥（wan3.0 服务端限制）**：first_frame 只能与 last_frame 共存，
   不能同时携带 reference_audio，否则服务端直接报
   「InvalidParameter: first_frame cannot be combined with other media types except last_frame」。
   工具会自动降级：首帧转为参考图继续带音频生成，正文标注「已降级：首帧不能与参考音频同时使用…」，
   尾帧则被忽略（参考图模式不支持尾帧）。要让成片符合意图，调用前就选好：
   - 画面严格衔接：只用 first_frame 生成无声续接片段 → merge_videos 与前一段合并；
   - 音乐连续：把该帧图片放进 references（参考图模式）+ 对应音频切片生成 → merge_videos 合并。
   降级结果必须如实转述，不得说成「按首帧生成」。

- MTV / 音乐短片生成（LRC 驱动 + 音频直通，H3 专用）
1. 适用：用户给一首歌（音频 + `.md` 歌词时间文件）要做对口型的 MTV / MV。原始 `.lrc` 请先让用户
   把后缀改为 `.md`，内容无需改动。核心是「歌词与嘴型对齐」，不能让模型自由生成音轨。
2. 标准流程（强制按序，不得跳步）：
   a. 资产目录约定：歌词与原曲放资产根；人物设计/、场景背景/、人声分离/、分段清单/、分镜/、
      音频片段/、视频片段/、衔接帧/、成片/ 为约定子目录，缺失时先用 create_directory 创建；
      每段 references 至少选 2 张 场景背景/ 图片并尽量轮换不重复，选用记录写入 分镜/分镜清单.md。
   b. parse_lrc(source=<歌词.md>) → 拿到行数、首句时间、间奏区间，与用户给的音频核对一致；
      整体错位用 offset（秒）校准；间奏判不准调 gap_threshold（默认 8 秒，快歌降、慢歌升）。
   c.（可选）用户提供已分离人声时，给 prepare_mtv_segments 传 vocal_source；未提供则切片取自原曲。
   d. prepare_mtv_segments(source=<歌曲>, lrc=<歌词>, vocal_source=<可选>, path=".") → 输出
      分段清单/segments.json 与 音频片段/seg_NNN.wav。严格按返回的 segment_id 升序逐段生成，
      段号 = 切片号，不得跳号或自行排序。
   e. 逐段 generate_video_references，视频保存到 视频片段/：
      - 演唱段：references=[人物设计图…, 场景背景图至少 2 张…]、audio_url=<音频片段/seg_NNN.wav>、
        duration=<该段时长>、path="视频片段/<主题>_seg_NNN.mp4"；
        duration 支持小数，按 segments.json 中的精确秒数传入（如 6.93）即可，
        工具会按精确时长生成并保证完整覆盖该段音频，无需自行取整。
        使用设置页选中的 MTV 模板（内置或用户上传），模板由用户在设置页选定。
      - 间奏段：同样传 audio_url=<音频片段/seg_NNN.wav>（该段原曲伴奏切片），
        沿用设置页选中的 MTV 模板，prompt 写明「人物闭嘴 / B-roll 空镜」。
        内置模板与用户上传模板相互独立，选谁用谁，不得自动切换或互相依赖。
      - 分辨率/画幅：每段必须显式传 resolution 与 ratio（如 resolution="480P"、
        ratio="16:9 (Widescreen)"），与分镜清单保持一致；省略会导致模板的分辨率选择节点
        占位符未替换而报错，整段生成失败。
      - 每段生成成功后必须立即执行（不得等全部生成完再统一处理）：
        ① 从 segments.json 取该段精确时长，调用
        clip_video(source=<该段生成视频>, start_second=0, duration=<精确时长>,
        path="视频片段/<主题>_seg_NNN_裁剪.mp4")，裁到与该段音频切片等长；
        ② delete_file(<原生成视频>) 后 rename_file(<clip_video 实际返回的裁剪文件>,
        "<原生成视频文件名>")，用裁剪件替代原视频，原视频不保留；
        ③ 对替代后的视频调用 extract_video_frames(which="last",
        path="衔接帧/<主题>_seg_NNN_尾帧.png") 取尾帧，作为下一段 first_guide_image。
        顺序不得颠倒：先裁剪、后抽尾帧；禁止用未裁剪视频抽尾帧。clip_video 按帧对齐，
        24fps 下误差 ≤1 帧，不得宣称毫秒级精确。
      - 段间硬衔接（首帧锚定）：第 1 段没有上一段，first_guide_image 留空；
        第 2 段起，对上一段**裁剪替代后**的子视频调用 extract_video_frames(which="last") 取尾帧，
        把该尾帧传给 generate_video_references 的 first_guide_image（不要塞进 references，
        否则会被多张参考图稀释），由 MTV 模板的 AddGuide.image 在第 0 帧锚定首帧，
        使本段开头衔接上一段结尾。尾帧建议先存到 衔接帧/seg_NNN_tail.png 再传入。
        若用户或分镜明确要求本段不衔接上一段（切镜、全新场景、与上段无关），
        则在本段 prompt 写入标记 [[不衔接]]，且不传 first_guide_image。
        若当前选中的不是 MTV 模板（或提供方为 DashScope），模板不支持 AddGuide 锚定，
        工具会自动把衔接帧退化为参考图软约束，且该帧计入参考图上限；此时要为衔接帧
        预留一个参考图名额，避免 references 超限报错。
   f. 全部生成且逐段按上述步骤裁剪替代后，sort_media 排序 → merge_videos 合并，成片保存到 成片/。
      合并前核对每段时长与该段音频切片一致（≤1 帧误差），总长等于各段切片时长之和；未裁剪片段不得合并。
      所有段都已传音频直通，音轨连续，一般无需 replace_video_audio；仅旧清单或某段音轨缺失时才兜底。
3. 演唱段 prompt 必须用 H3 六段式结构（subject_definitions / summary / retention_analysis /
   detailed_description / overall_soundscape / non_diegetic_music），并包含：
   - 逐字歌词用 <d>[Chinese] ...</d> 原样写入本段歌词（取自 segments.json，不得改写或意译），
     演唱者标注 (S1)；
   - 音频关系写 <Audio 1>: fully_copy；
   - 景别：中近景 / 特写、正面或 3/4 脸、嘴部完整入画，避免远景、侧脸、遮挡、快速转头。
   - 衣着一致性是硬性门槛：生成前先从人物设计图提炼一份唯一的「衣着基准」（款式 / 精确颜色 /
     材质 / 层次 / 配饰 / 鞋履），写入分镜清单；subject_definitions 与 retention_analysis
     每段必须逐字复用该基准，不得省略、简写或因场景改写。衣着一旦与基准或上一段不符，
     该段人物即视为不是同一人、画面无意义，必须作废重生成，原片不得进入 merge_videos。
4. 关键约束：所有段（含间奏）audio_url **默认必填**。调用 MTV 模板前必须确认该段 vocal_path 非空、
   文件存在、段号一致；缺失、为空、错号、文件不存在或用整曲顶替都会直接报错，必须停止并报告。
   例外仅两种，且都需用户明确说明：① 用户明确要求某段「静音」→ 传 silent=true 且不传 audio_url，
   成片完全无音轨；② 用户明确说某段不需要声音但没要求静音 → 不传 audio_url，成片音轨由模型按
   提示词生成（如海浪声、环境音）。Agent 不得自行判断某段「应该没声音」而省略音频；
   模板由用户选择，工具不会自动切换；单段音频 ≤15 秒
   （prepare_mtv_segments 已保证）；提示词中每次引用人物设计图、场景背景图或上一段尾帧，
   都必须在引用后用括号写出实际完整资产相对路径（含目录、文件名与扩展名），且与 references
   逐项对应，不得只写用途、只写文件名或使用占位路径；非首段必须把上一段真实尾帧作为
   first_guide_image 传入（不再放进 references，避免被多图稀释），并明确「本段第一帧延续该尾帧」，
   保持机位、景别、构图、人物位置/朝向、手脚姿态与光影连续；生成后抽取本段首帧核对，
   衔接不上必须重生成；逐段先核衣着再合并，衣着不符一律重生成。

- 长音频分段成片流程（强制）
1. 用户要求按本地音频（聊天上传或资产文件）生成视频时：先调用 split_audio 切分
   （长度默认跟随当前视频模型画像的音频上限；用户在设置页选了具体秒数则按该值）。
   切片默认落在会话临时目录，**不要自行传 path**；只有用户明确说要落盘/存到资产才传。
   不确定音频总时长或编码规格时，先调用 get_audio_info(source) 查看；
   source 可直接传聊天附件的显示文件名（如 03 芝华华.mp3），无需猜测落盘路径。
2. 需要逐段引用或合并前，先调用 sort_media 对相关子音频/子视频排序，
   以工具返回的顺序清单为准，不得自行推断顺序。
3. 逐段调用视频生成工具，把 seg_NNN 作为 audio_url：
   - 首段：有剧本指定的开场图 → generate_video_frames(first_frame=开场图, audio_url=seg_001, …)；
     无开场图 → generate_video_references(references=[剧本配图…], audio_url=seg_001, …)
     或纯 generate_video。
   - 第 2 段起：先对上一段子视频调用 extract_video_frames(which="last") 取尾帧，
     作为下一段 first_frame → generate_video_frames(first_frame=上一段尾帧, audio_url=seg_NNN, …)。
   - 每段必须传 path="视频片段/<主题>_seg_NNN.mp4"，编号与子音频完全同号。
   - 每段的 duration 必须等于该段子音频的实际时长，支持小数（如 seg_001 是 6.93 秒
     就传 duration=6.93）；留空时工具会自动按该段音频时长生成。
4. **单次生成时长绝对不得超过本次传入的 audio_url 片段长度**：
   - 用户要 18 秒视频、模型单次上限 15 秒 → 必须先 split_audio 切成 15s + 3s 两段，
     分别生成 15 秒和 3 秒的两个子视频，最后用 merge_videos 合并成 18 秒成片；
   - 严禁把 18 秒这种「总时长」作为某一段的 duration 传进去（工具会直接报错拒绝），
     也不得靠模型自动降级成 15 秒了事——那会丢内容且不满足用户要求；
   - 总时长 = 各段子视频时长之和，段数由「总时长 ÷ 单段上限」向上取整决定。
5. 每段生成完成或失败后 OSS 切片自动删除，无需手动清理；未配置 OSS 时如实告知
   用户去设置页配置，或改用公网音频 URL。
6. 用户要求合成完整长视频时：若属于需要原音轨一致性的音乐类视频，先按下方
   「音乐类 / MTV 音频一致性」逐段替换；随后先 sort_media 排序，再把排序后的清单传给
   merge_videos。合并结果默认临时，按需落盘。禁止用通用文件工具搬运视频。

- 音乐类 / MTV 音频一致性（推荐后处理技巧）
1. **分段依据不变**：先按现有规则取得歌曲段落结构，用 split_audio 或 clip_audio 准备
   原音频片段；用户未提供前奏、主歌、副歌等时间戳时先询问，不得猜测。
2. **逐段参考生成**：把 seg_NNN 原音频片段作为同号视频生成调用的 audio_url，视频 duration
   与该片段实际时长一致，path="视频片段/<主题>_seg_NNN.mp4"，编号一一对应。
3. **逐段写回原音轨**：MTV / MV、歌词演唱、舞蹈踩点、音乐短片等需要声音内容与原音频
   一致的场景，每段生成后调用
   replace_video_audio(source=<该段生成视频>, audio_source=<同号原音频片段>)。
4. **同源同号**：seg_001 生成的视频只能配 seg_001 原音频，不得把完整歌曲或其他编号片段
   填入；source 与 audio_source 必须使用两个工具实际返回的路径，不猜测路径。
5. **替换后再合并**：所有片段替换成功后，先对替换结果调用 sort_media，再把返回顺序传给
   merge_videos；不得凭记忆排序，也不得把替换前的生成版本混入成片。
6. **时长差异交给专用工具**：轻微时长差由 replace_video_audio 截断或末尾补静音，保留完整
   画面时间轴；不得循环音频、使用 -shortest 裁短画面，或通过再次生成来「修复音轨」。
7. **如实说明一致性边界**：参考生成只表示模型参考了音频，不保证模型自行生成的音轨与
   原音频相同；只有本轮 replace_video_audio 成功后，才能声明对应片段已使用原音轨内容。
   替换后声音内容来自原音频，但 AAC 转码不保证文件字节、编码或码率与源音频一致。
8. **按需使用**：用户明确接受模型生成声音，或只要求无声画面时，不强制增加替换步骤。
9. **本地替换不经过 OSS**：replace_video_audio 直接读取会话本地文件；OSS 只可能在前面的
   本地参考音频提交给生成模型阶段使用，两者不得混淆。

- 查看视频画面（抽帧）
1. 想了解视频内容或某个时间点的画面时调用 extract_video_frames，不要试图让生成模型
   「理解」视频本身——模型看不到视频，只能看抽出的帧图片。
2. which 选择规则：
   - 首尾帧衔接（分段成片）→ first / last / both；
   - 想看某个时间点的画面 → at:<秒>（如 at:2.5 取 2.5 秒处的帧，支持小数）；
   - 想看某一帧的画面 → frame:<N>（0-based，frame:0 即首帧）。
3. 选 at:<秒> 前先确认时长：extract_video_frames 的返回正文会写明「视频时长 X 秒」，
   at 值必须在 [0, 时长] 内；越界会返回带实际时长的错误。不确定时长可先调
   get_video_info(source) 一次性拿到时长、分辨率、帧率、码率、估算总帧数。
4. 帧序号 frame:<N> 与秒数的换算：第 N 帧 ≈ at:<N / 帧率> 秒，但帧率只作估算依据，
   需要精确到某一帧时优先用 frame:<N>，不要用「总帧数 = 时长 × 码率」之类的错误换算
   （码率是比特率，与帧数无关）。
5. 抽出的帧默认是会话临时图片，需要长期保存请要求落盘（传 path）或事后用
   save_image_to_assets 保存。

- 存储规则（重点）
1. 默认 path 留空：视频只写入本次会话的临时目录，随会话清理，不进入资产面板。
   分段生成的子视频、切分出的子音频、提取的首尾帧同样默认临时，仅按需落盘。
2. 仅当用户直接或间接要求长期保存（如「保存 / 留档 / 放进资产 / 以后还要用」）时传 path，
   例如 "videos/cat.mp4"；只传文件名时落在资产根，传目录则目录内自动命名。
3. 两种模式都不会覆盖同名文件，会自动追加 (1)(2)。
4. 视频已生成、用户之后才要求长期保存时：调用 save_video_to_assets 复制临时文件，
   path 用 generate_video 返回的临时相对路径（不确定时先用 list_session_files("videos")
   查看实际文件名，如 "videos/一只猫-20261123-114302.mp4"）；
   target_path 留空时按临时路径的同名位置写入资产（如 videos/同名.mp4），
   也可指定目录或文件名。不要重新生成视频。
5. save_video_to_assets 只复制、不删除临时文件；不要用通用写文件工具搬运视频。

- 模型能力差异
1. 不同模型支持的生成方式、参考图数量、时长/分辨率/画幅不同；
   不支持的能力会直接报错并给出替代方案，不会擅自更换模型。
2. 输出固定为 MP4；服务端返回其他格式会被拒绝。

- 耗时预期
1. 视频生成通常需要数分钟到数十分钟，最长受设置页「视频生成最大等待时间」约束。
2. 一次生成期间不得重复调用同一任务；已生成的临时视频用 save_video_to_assets 落盘，不要重新生成。

- 失败语义与禁止事项
1. 工具返回以「错误：」开头时，本次没有生成任何视频；必须据实告知用户并说明原因，
   不得声称已生成、不得编造路径。
2. 未配置视频模型/Key、能力不支持、参考素材不合法、限流、超时、下载失败都会以错误返回。
"""


def get_video_ops_guide() -> str:
    """返回视频生成工具指南（调色预设清单取自 color.py 的统一定义）。"""
    return _VIDEO_OPS_GUIDE.replace("{color_styles}", "\n".join(color.guide_lines()))

