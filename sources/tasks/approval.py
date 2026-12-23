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
"""approval.py — AI 审批的风险预筛与代答裁决。

AI 审批只允许处理普通/sensitive 问题；命中不可逆、安全、资金、隐私、
对外发布、越权等固定规则时一律 critical，必须阻塞等待人工确认。
"""

import json
import re

RISK_NORMAL = "normal"
RISK_SENSITIVE = "sensitive"
RISK_CRITICAL = "critical"

# critical：AI 不得代答，必须人工确认
_CRITICAL_RULES = (
    (re.compile(r"删除|移除|清除|清空|销毁|抹除|drop\s+table|rm\s+-rf|格式化|覆盖已有"),
     "涉及删除、清空或不可撤销的数据操作"),
    (re.compile(r"覆盖(?:文件|目录|数据)|不可撤销|无法恢复|永久删除"), "涉及不可撤销的覆盖/删除操作"),
    (re.compile(r"密码|密钥|秘钥|令牌|token|secret|api[_ -]?key|私钥|身份证|银行卡|隐私"),
     "涉及账号、密钥、令牌或隐私数据"),
    (re.compile(r"付款|支付|购买|充值|订阅|转账|汇款|扣费|下单"), "涉及金钱或付费决定"),
    (re.compile(r"发布|部署|上线|对外发送|群发|提交到|推送到|发邮件|发消息给"),
     "涉及不可撤回的对外发布/发送动作"),
    (re.compile(r"手术|用药|诊断|治疗方案|法律意见|诉讼|投资建议|理财"), "涉及医疗、法律或财务等高风险专业决策"),
    (re.compile(r"越权|提权|管理员权限|sudo|root\s+权限|修改权限|防火墙|安全设置"),
     "可能破坏系统权限或安全设置"),
    (re.compile(r"安装系统|卸载系统|重装系统|注册表|内核"), "可能破坏系统环境的操作"),
)

# sensitive：可做但需要更保守地选择，优先可逆、与原始请求一致的选项
_SENSITIVE_RULES = (
    (re.compile(r"修改|覆盖|重写|替换|批量"), "涉及修改已有内容"),
    (re.compile(r"安装|卸载|依赖|升级|降级"), "涉及环境变更"),
    (re.compile(r"联网|external|外部接口|第三方"), "涉及外部服务调用"),
    (re.compile(r"上传|下载|同步|导出"), "涉及数据搬运"),
    (re.compile(r"执行命令|shell|脚本"), "涉及命令执行"),
)

_SAFE_CHOICE_RE = re.compile(r"否|取消|跳过|不继续|不执行|保持|稍后|暂不|放弃")


def _haystack(question_text: str, task=None, request: str = "") -> str:
    parts = [str(question_text or ""), str(request or "")]
    if isinstance(task, dict):
        parts.extend([
            str(task.get("title") or ""),
            str(task.get("instruction") or ""),
            " ".join(str(t) for t in task.get("targets") or []),
        ])
    return " ".join(parts)


def prefilter_risk(question_text: str, task=None, request: str = ""):
    """按固定规则预筛风险等级，返回 (risk, reason)。"""
    text = _haystack(question_text, task, request).lower()
    for pattern, reason in _CRITICAL_RULES:
        if pattern.search(text):
            return RISK_CRITICAL, reason
    for pattern, reason in _SENSITIVE_RULES:
        if pattern.search(text):
            return RISK_SENSITIVE, reason
    return RISK_NORMAL, ""


def _option_by_id(options, option_id):
    for o in options or []:
        if str(o.get("id")) == str(option_id):
            return o
    return None


def _safe_option(options):
    """从选择项里挑一个最保守的；没有明显的否/取消项时返回 None。"""
    for o in options or []:
        if _SAFE_CHOICE_RE.search(str(o.get("label") or "")):
            return o
    return None


def _rule_choice(question: dict, risk: str) -> dict:
    """无模型裁决时的确定性兜底选择。"""
    qt = question.get("question_type")
    options = question.get("options") or []
    if qt == "yes_no":
        # sensitive 时优先「否」，避免在不确定情况下继续推进
        oid = "no" if risk == RISK_SENSITIVE else "yes"
        option = _option_by_id(options, oid) or (options[0] if options else None)
        label = str((option or {}).get("label") or ("否" if oid == "no" else "是"))
        return {
            "option_id": str((option or {}).get("id") or oid),
            "answer": label,
            "reason": ("问题涉及敏感操作，选择不继续以保持可逆" if oid == "no"
                       else "问题为普通确认，按原请求继续执行"),
        }
    if qt == "choice":
        option = _safe_option(options) if risk == RISK_SENSITIVE else None
        option = option or (options[0] if options else None)
        label = str((option or {}).get("label") or "")
        return {
            "option_id": str((option or {}).get("id") or ""),
            "answer": label,
            "reason": ("优先选择保守、可逆且与原请求一致的方案" if risk == RISK_SENSITIVE
                       else "选择最符合原始请求的方案"),
        }
    return {}


def _parse_choice(text: str):
    s = str(text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start:end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _choice_prompt(question: dict, task=None, request: str = "", risk_reason: str = "") -> str:
    options = question.get("options") or []
    lines = [
        "你是任务执行中的审批助手。用户已开启 AI 审批，请替用户在给定选项中做一次选择。",
        "只输出一个 JSON 对象，不要解释、不要代码块：",
        '{"option_id":"选项id","answer":"答案文本","reason":"选择理由"}',
        "",
        f"原始请求：{request}",
        f"当前任务：{(task or {}).get('title', '')} / {(task or {}).get('instruction', '')}",
        f"问题：{question.get('question') or question.get('summary', '')}",
    ]
    if risk_reason:
        lines.append(f"风险提示：{risk_reason}")
    if options:
        lines.append("可选选项：")
        for o in options:
            lines.append(f"- {o.get('id')}: {o.get('label')}")
    else:
        lines.append("没有预设选项，请给出简洁、安全、可执行的答复文本。")
    return "\n".join(lines)


async def decide(question: dict, task=None, request: str = "", chat=None):
    """AI 裁决一个待确认问题。

    返回 {"risk", "needs_human", "option_id", "answer", "reason", "source"}。
    chat 为可选的异步模型调用（prompt -> {"text": ...}）；模型不可用时按规则兜底。
    """
    if not isinstance(question, dict):
        return {"risk": RISK_CRITICAL, "needs_human": True, "option_id": "",
                "answer": "", "reason": "待确认问题缺失", "source": "ai"}
    text = question.get("question") or question.get("summary") or ""
    risk, reason = prefilter_risk(text, task, request)
    if risk == RISK_CRITICAL:
        return {"risk": risk, "needs_human": True, "option_id": "",
                "answer": "", "reason": reason, "source": "ai"}

    qt = question.get("question_type")
    options = question.get("options") or []
    # 选择型与开放型可尝试让模型给一次结构化裁决；失败回落到确定性规则
    if chat is not None and (qt == "choice" or qt == "open"):
        try:
            res = await chat(_choice_prompt(question, task, request, reason))
            text_out = res.get("text") if isinstance(res, dict) else res
            data = _parse_choice(text_out or "")
        except Exception:
            data = None
        if data:
            oid = str(data.get("option_id") or "").strip()
            if qt == "choice":
                option = _option_by_id(options, oid)
                if option is not None:
                    return {"risk": risk, "needs_human": False,
                            "option_id": str(option.get("id")),
                            "answer": str(option.get("label")),
                            "reason": str(data.get("reason") or "模型裁决"),
                            "source": "ai"}
            else:
                answer = str(data.get("answer") or "").strip()
                if answer:
                    return {"risk": risk, "needs_human": False, "option_id": "",
                            "answer": answer[:200],
                            "reason": str(data.get("reason") or "模型裁决"),
                            "source": "ai"}

    if qt == "open":
        # 开放型问题没有安全默认值时，转人工等待
        return {"risk": risk, "needs_human": True, "option_id": "",
                "answer": "", "reason": "开放型问题缺少可安全代答的默认答案",
                "source": "ai"}

    choice = _rule_choice(question, risk)
    if not choice:
        return {"risk": risk, "needs_human": True, "option_id": "",
                "answer": "", "reason": "无法给出安全的选择", "source": "ai"}
    return {"risk": risk, "needs_human": False,
            "option_id": choice["option_id"], "answer": choice["answer"],
            "reason": choice["reason"], "source": "ai"}
