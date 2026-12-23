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
"""thinking_strategy.py — 深度思考策略模式

屏蔽不同厂商/模型在「开启深度思考的参数」与「思考过程返回方式」两方面的差异，
对主框架（react_agent）暴露一致接口。

职责：
  - 开启侧：build_extra_body(level, model) 返回希望下发的请求参数
  - 读取侧：extract_reasoning(chunk) 从流式 chunk 提取思考过程文本（基类默认实现）

自适应原则（不维护固定模型清单）：
  - 平台上模型随时可能增删、能力随时可能调整，任何「哪些模型支持思考」的静态名单
    都会过时，因此策略只按厂商协议输出「理想参数」；
  - 「关闭」档一律尝试真实下发关闭参数（enable_thinking=False / thinking.type=disabled），
    而不是只隐藏展示；
  - 参数是否被当前模型接受，不靠名单预判，而由 thinking_capability 在运行时探测
    （400 报错定位）并缓存：被拒绝的参数自动省略、自动降档重试，模型不支持时自然
    降级，无需改代码即可适配平台上的模型变化。
"""

from abc import ABC, abstractmethod


# 用户档位常量
LEVEL_OFF = "off"
LEVEL_LOW = "low"
LEVEL_HIGH = "high"
LEVEL_MAX = "max"
_VALID_LEVELS = (LEVEL_OFF, LEVEL_LOW, LEVEL_HIGH, LEVEL_MAX)


class ThinkingStrategy(ABC):
    """深度思考策略基类。"""

    @abstractmethod
    def matches(self, model: str, provider: str) -> bool:
        """判断该策略是否适配当前模型（按 provider / model 名匹配）。"""

    @abstractmethod
    def build_extra_body(self, level: str, model: str = "") -> dict:
        """返回要注入 ChatOpenAI(extra_body=...) 的参数字典。

        level ∈ {off, low, high, max}。
        - off → 真实关闭参数（是否被接受由运行时的能力探测决定）
        - 其余档位 → 开启参数 + 思考强度参数
        模型实际不接受的参数会在请求失败后被 thinking_capability 记录并剔除。
        """

    def extract_reasoning(self, chunk) -> str:
        """从 LangChain AIMessageChunk 中提取思考过程文本。

        基类默认实现：优先 chunk.reasoning_content，回退 additional_kwargs['reasoning_content']。
        未来模型若用其他字段/方式返回思考过程，由对应策略 override 即可。
        """
        rc = getattr(chunk, "reasoning_content", None)
        if rc:
            return rc
        ak = getattr(chunk, "additional_kwargs", None) or {}
        val = ak.get("reasoning_content", "")
        return val or ""


class NullStrategy(ThinkingStrategy):
    """兜底策略：未知厂商协议，不下发任何思考参数。"""

    def matches(self, model, provider):
        return True  # 兜底，永远匹配（放在注册表末尾）

    def build_extra_body(self, level, model=""):
        return {}


class DashScopeStrategy(ThinkingStrategy):
    """阿里云百炼（DashScope）OpenAI 兼容端点：Qwen / DeepSeek / GLM / Kimi 等。

    统一用 enable_thinking 控制开关，用 reasoning_effort 表达思考强度。
    具体可选值与平台是否接受，交由运行时能力探测决定，不在代码里写死模型清单。
    """

    def matches(self, model, provider):
        return provider == "dashscope"

    def build_extra_body(self, level, model=""):
        level = level or LEVEL_OFF
        if level == LEVEL_OFF:
            return {"enable_thinking": False}
        return {"enable_thinking": True, "reasoning_effort": level}


class MiniMaxStrategy(ThinkingStrategy):
    """百炼上的 MiniMax 模型：开关参数与思考内容的返回方式均与其它厂商不同。

    - thinking={"type": "adaptive"} 开启、{"type": "disabled"} 关闭；
    - reasoning_split=True 让思考内容走 reasoning_content，而非混入 content。
    不可关闭的型号会拒绝 disabled，由能力探测自动剔除该参数。
    """

    def matches(self, model, provider):
        return provider == "dashscope" and "minimax" in (model or "").lower()

    def build_extra_body(self, level, model=""):
        params = {"reasoning_split": True}
        if (level or LEVEL_OFF) == LEVEL_OFF:
            params["thinking"] = {"type": "disabled"}
        else:
            params["thinking"] = {"type": "adaptive"}
            params["reasoning_effort"] = level
        return params


class DeepSeekStrategy(ThinkingStrategy):
    """DeepSeek 官方接口：thinking.type 控制开关，reasoning_effort 控制强度。"""

    def matches(self, model, provider):
        return provider == "local" and "deepseek" in (model or "").lower()

    def build_extra_body(self, level, model=""):
        if (level or LEVEL_OFF) == LEVEL_OFF:
            return {"thinking": {"type": "disabled"}}
        return {"thinking": {"type": "enabled"}, "reasoning_effort": level}


class GLMStrategy(ThinkingStrategy):
    """智谱 GLM 官方接口：thinking.type 控制开关，reasoning_effort 控制强度。"""

    def matches(self, model, provider):
        return provider == "local" and (model or "").lower().startswith("glm")

    def build_extra_body(self, level, model=""):
        if (level or LEVEL_OFF) == LEVEL_OFF:
            return {"thinking": {"type": "disabled"}}
        return {"thinking": {"type": "enabled"}, "reasoning_effort": level}


class OpenAICompatStrategy(DashScopeStrategy):
    """OpenAI 兼容模式下未识别厂商的通用兜底策略。

    不同厂商的开关参数分两套：DashScope 系用 enable_thinking，DeepSeek/GLM/Kimi/
    MiniMax 系用 thinking.type。这里同时下发两套，让接口自己拒绝不认识的那一个：
    能力探测会记录并剔除，之后请求直接用可用的那一套。
    严格校验未知参数的接口首次会多 1~2 次失败请求，结果缓存后不再重复。
    """

    def matches(self, model, provider):
        return provider == "local"

    def build_extra_body(self, level, model=""):
        level = level or LEVEL_OFF
        if level == LEVEL_OFF:
            return {"enable_thinking": False, "thinking": {"type": "disabled"}}
        return {"enable_thinking": True, "thinking": {"type": "enabled"},
                "reasoning_effort": level}


# 策略注册表（顺序敏感：MiniMax 在 DashScope 之前；
# 未知 model 的 DeepSeek/GLM 本地接口先用各自策略，其余 OpenAI 兼容模型走通用兜底）
_STRATEGIES = [
    MiniMaxStrategy(),
    DashScopeStrategy(),
    DeepSeekStrategy(),
    GLMStrategy(),
    OpenAICompatStrategy(),
    NullStrategy(),
]


def select_strategy(model: str, provider: str) -> ThinkingStrategy:
    """按 model + provider 选择适配的策略；无匹配时返回 NullStrategy。"""
    for s in _STRATEGIES:
        if s.matches(model, provider):
            return s
    return NullStrategy()


def normalize_level(level) -> str:
    """把任意输入规范化为合法档位；非法值回退 off。"""
    if level in _VALID_LEVELS:
        return level
    return LEVEL_OFF
