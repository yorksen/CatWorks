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
"""color.py — 图片 / 视频共用的相机风格调色预设与滤镜链

职责单一：
  - 维护 12 个相机风格预设的参数表（唯一数据源，设置页下拉框、选中提示行与
    生成指南共用同一份定义，避免三处文案不一致）；
  - 把预设参数拼成 ffmpeg 滤镜链（图片与视频共用同一套参数，保证观感一致）；
  - 按风格 ID 解析预设，非法 ID 静默回落到 natural（工具不因风格报错）。

预设是对各品牌成像倾向的参数化近似（暗部/高光冷暖分离、饱和度、对比、黑位
四个可测维度），不是官方 LUT，也不代表任何商标授权关系。
"""

# 默认风格：设置页默认值、非法配置的回落目标
DEFAULT_STYLE = "natural"

# 每个预设的可调维度：
#   shadow_rb    暗部 colorbalance 的 (R, B) 偏移，暖度 = R - B
#   highlight_rb 高光 colorbalance 的 (R, B) 偏移
#   saturation   全局饱和度（eq）
#   contrast     全局对比（eq），同时决定 curves 的 S 曲线强度
#   black_lift   黑位抬升量（curves 起点输出值），值越大暗部越「抬」得发灰
#
# 每个相机预设都满足「暗部暖度 < 高光暖度」，即冷暗部 + 暖高光的分色调色特征。
COLOR_STYLE_CHOICES = (
    {"id": "natural", "label": "自然增强",
     "description": "中性提彩，不改变原有冷暖结构",
     "shadow_rb": (-0.010, 0.014), "highlight_rb": (0.008, -0.010),
     "saturation": 1.12, "contrast": 1.03, "black_lift": 0.004},
    {"id": "leica_classic", "label": "徕卡经典",
     "description": "柔和对比、黑位轻抬、中性不偏暖",
     "shadow_rb": (-0.014, 0.020), "highlight_rb": (0.012, -0.014),
     "saturation": 0.98, "contrast": 1.02, "black_lift": 0.008},
    {"id": "leica_chrome", "label": "徕卡铬色",
     "description": "强对比、冷暗部 + 暖高光",
     "shadow_rb": (-0.022, 0.030), "highlight_rb": (0.020, -0.022),
     "saturation": 1.06, "contrast": 1.04, "black_lift": 0.000},
    {"id": "leica_vivid", "label": "徕卡鲜明",
     "description": "浓郁、色彩更实、冷暗部暖高光",
     "shadow_rb": (-0.028, 0.038), "highlight_rb": (0.024, -0.026),
     "saturation": 1.16, "contrast": 1.07, "black_lift": 0.000},
    {"id": "hasselblad", "label": "哈苏",
     "description": "中画幅自然通透、色彩准确、对比克制",
     "shadow_rb": (-0.008, 0.010), "highlight_rb": (0.006, -0.008),
     "saturation": 1.06, "contrast": 1.01, "black_lift": 0.006},
    {"id": "zeiss", "label": "蔡司",
     "description": "高微反差、冷峻、偏蓝调",
     "shadow_rb": (-0.018, 0.024), "highlight_rb": (0.004, -0.006),
     "saturation": 1.14, "contrast": 1.12, "black_lift": 0.000},
    {"id": "fujifilm", "label": "富士",
     "description": "胶片调、青绿暗部、肤色偏粉暖",
     "shadow_rb": (-0.012, 0.022), "highlight_rb": (0.014, -0.010),
     "saturation": 1.08, "contrast": 1.05, "black_lift": 0.006},
    {"id": "ricoh", "label": "理光",
     "description": "高反差低饱和、纪实扫街感",
     "shadow_rb": (-0.006, 0.008), "highlight_rb": (0.002, -0.004),
     "saturation": 0.92, "contrast": 1.14, "black_lift": 0.000},
    {"id": "sony", "label": "索尼",
     "description": "数码感强、锐利、蓝绿偏冷",
     "shadow_rb": (-0.016, 0.022), "highlight_rb": (0.006, -0.010),
     "saturation": 1.10, "contrast": 1.06, "black_lift": 0.000},
    {"id": "kodak", "label": "柯达",
     "description": "暖调胶片、金黄高光",
     "shadow_rb": (0.006, -0.004), "highlight_rb": (0.018, -0.014),
     "saturation": 1.14, "contrast": 1.03, "black_lift": 0.004},
    {"id": "canon", "label": "佳能",
     "description": "肤色粉暖、整体柔和",
     "shadow_rb": (0.002, 0.000), "highlight_rb": (0.018, -0.010),
     "saturation": 1.08, "contrast": 1.00, "black_lift": 0.004},
    {"id": "nikon", "label": "尼康",
     "description": "冷调、锐利、肤色微黄绿",
     "shadow_rb": (-0.014, 0.016), "highlight_rb": (0.000, 0.002),
     "saturation": 1.06, "contrast": 1.09, "black_lift": 0.000},
)

# 风格 ID 序列 / 索引表：归一化校验与解析共用
STYLE_IDS = tuple(item["id"] for item in COLOR_STYLE_CHOICES)
_STYLES = {item["id"]: item for item in COLOR_STYLE_CHOICES}

# vibrance 只加强本来不鲜艳的像素（保护肤色），强度固定
_VIBRANCE = 0.20

# eq 的 contrast 以 0.5 为枢轴线性缩放，满量施加会把近黑像素整段硬切成 0；
# 故 eq 只承担 40% 的对比，剩余的对比由 S 曲线承担，保证暗部截断率足够低。
_EQ_CONTRAST_WEIGHT = 0.4
# S 曲线强度系数：对比 1.00 时为直线，1.14 时约 ±0.042
_CURVE_CONTRAST_WEIGHT = 0.3


def style_choices():
    """设置页下拉框 / 提示行 / 生成指南共用的风格清单（仅暴露展示所需字段）。"""
    return [{"id": item["id"], "label": item["label"], "description": item["description"]}
            for item in COLOR_STYLE_CHOICES]


def resolve_style(style_id):
    """按风格 ID 取预设；非法或空值静默回落到 natural，绝不抛错。"""
    return _STYLES.get(str(style_id or "").strip()) or _STYLES[DEFAULT_STYLE]


def filter_chain(style):
    """按固定顺序把预设拼成 ffmpeg 滤镜链。

    顺序：curves（黑位抬升 + S 曲线）→ colorbalance（暗部/高光分冷暖）
          → eq（饱和、对比）→ vibrance（保护肤色的提彩）
    三通道使用同一条曲线，保证图片与视频同预设观感一致。
    """
    shadow_r, shadow_b = style["shadow_rb"]
    highlight_r, highlight_b = style["highlight_rb"]
    saturation = float(style["saturation"])
    contrast = float(style["contrast"])
    # S 曲线控制点放在 0.2 / 0.8，只轻压暗部、轻提高光，避免把深暗部整段压死
    strength = max(0.0, (contrast - 1.0) * _CURVE_CONTRAST_WEIGHT)
    lift = float(style["black_lift"])
    points = (f"0/{lift:.4f} 0.20/{0.20 - strength:.4f} "
              f"0.80/{0.80 + strength:.4f} 1/1")
    eq_contrast = 1.0 + (contrast - 1.0) * _EQ_CONTRAST_WEIGHT
    # 注意：不要给 colorbalance 加 :pl=1（保留亮度）。实测 ffmpeg 的 pl=1 模式会在
    # 饱和中间调（如橙色毛发）上产生去饱和的暗斑伪影，对比度越高越明显；改用默认
    # pl=0 后整体亮度漂移 <0.3%、暗部/高光分色效果不变，且伪影消失。
    return (
        f"curves=all='{points}',"
        f"colorbalance=rs={shadow_r:.4f}:bs={shadow_b:.4f}"
        f":rh={highlight_r:.4f}:bh={highlight_b:.4f},"
        f"eq=saturation={saturation:.4f}:contrast={eq_contrast:.4f},"
        f"vibrance=intensity={_VIBRANCE:.2f}"
    )


def guide_lines():
    """生成指南用的风格清单（ID、中文名与定位描述与设置页完全一致）。"""
    return [f"  - {item['id']}（{item['label']}）—— {item['description']}"
            for item in COLOR_STYLE_CHOICES]
