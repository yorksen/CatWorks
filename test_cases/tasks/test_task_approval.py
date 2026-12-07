"""AI 审批：风险预筛与代答边界（AC-5、AC-6）。"""

import asyncio

from sources.tasks import approval as ap
from sources.tasks import question as q


def _yes_no():
    entry, _ = q.normalize_question("yes_no", "是否继续执行下一步？")
    return entry


def test_prefilter_normal_sensitive_critical():
    assert ap.prefilter_risk("是否继续生成第二张图？", {"title": "生成图片"})[0] == "normal"
    assert ap.prefilter_risk("是否修改现有配置？", {"title": "修改配置"})[0] == "sensitive"
    assert ap.prefilter_risk("是否覆盖已有文件？")[0] == "critical"
    risk, reason = ap.prefilter_risk("是否删除该目录？")
    assert risk == "critical" and reason
    assert ap.prefilter_risk("是否上传新的 API Key？")[0] == "critical"
    assert ap.prefilter_risk("是否立即付款购买？")[0] == "critical"
    assert ap.prefilter_risk("是否对外发布这篇文章？")[0] == "critical"


def test_critical_never_auto_answered():
    entry = _yes_no()
    result = asyncio.run(ap.decide(entry, {"title": "删除数据"},
                                   "请处理数据"))
    assert result["risk"] == "critical"
    assert result["needs_human"] is True
    assert result["option_id"] == ""


def test_normal_yes_no_ai_chooses_yes_with_reason():
    entry = _yes_no()
    result = asyncio.run(ap.decide(entry, {"title": "生成图片"},
                                   "生成两张图片"))
    assert result["needs_human"] is False
    assert result["option_id"] == "yes"
    assert result["answer"] == "是"
    assert result["reason"]


def test_sensitive_yes_no_ai_chooses_no():
    entry = _yes_no()
    result = asyncio.run(ap.decide(entry, {"title": "修改配置"},
                                   "修改现有配置"))
    assert result["risk"] == "sensitive"
    assert result["option_id"] == "no"


def test_open_without_model_goes_human():
    entry, _ = q.normalize_question("open", "请补充目标路径")
    result = asyncio.run(ap.decide(entry, {"title": "写文件"}, "写文件"))
    assert result["needs_human"] is True


def test_open_with_model_answer_is_accepted():
    entry, _ = q.normalize_question("open", "请补充目标路径")

    async def chat(_prompt):
        return {"text": '{"answer":"out/a.md","reason":"沿用原请求路径"}'}

    result = asyncio.run(ap.decide(entry, {"title": "写文件"}, "写 out/a.md", chat=chat))
    assert result["needs_human"] is False
    assert result["answer"] == "out/a.md"


def test_choice_uses_model_option_and_falls_back_when_invalid():
    entry, _ = q.normalize_question("choice", "选哪个方案",
                                    options=["方案甲", "方案乙"])

    async def good_chat(_prompt):
        return {"text": '{"option_id":"b","answer":"方案乙","reason":"更贴合原请求"}'}

    result = asyncio.run(ap.decide(entry, {"title": "选择"}, "按方案乙执行",
                                   chat=good_chat))
    assert result["needs_human"] is False
    assert result["option_id"] == "b"
    assert result["answer"] == "方案乙"

    async def bad_chat(_prompt):
        return {"text": '{"option_id":"z","answer":"不存在"}'}

    result = asyncio.run(ap.decide(entry, {"title": "选择"}, "按方案甲执行",
                                   chat=bad_chat))
    assert result["needs_human"] is False
    assert result["option_id"] == "a"


def test_choice_rule_never_picks_destructive_critical_option():
    entry, _ = q.normalize_question("choice", "选择处理方式",
                                    options=["删除全部", "保留"])
    result = asyncio.run(ap.decide(entry, {"title": "处理"}, "删除全部"))
    # 风险预筛命中 critical，直接转人工
    assert result["needs_human"] is True
    assert result["risk"] == "critical"
