from app.core.services.manuscripts import normalize_claims, prepare_draft
from app.infrastructure.models import LocalLLM


async def test_health_column_and_care_content_need_no_evidence():
    brief = {"column": "宠物健康科普", "requirements": "日常健康检查，整理疫苗接种记录"}
    draft = await LocalLLM().write_draft(brief, {"title": "养猫的健康习惯"})
    claims = normalize_claims(draft["body"], draft["claims"])
    assert all(claim["risk"] == "general" for claim in claims)
    revised = await LocalLLM().write_draft(brief, {"title": "养猫的健康习惯"}, "补充清单", draft)
    for content in (draft, revised):
        assert "兽医" not in content["body"]
        assert "专业人士" not in content["body"]
    assert not normalize_claims("带好疫苗接种记录。记录用药史。治疗方案由兽医决定。", [])


def test_only_clinical_sentences_are_reviewed_with_their_full_text():
    body = "每天梳毛有助于保持健康。建议每月驱虫一次。用药剂量按体重计算。"
    claims = normalize_claims(body, [{"id": "a", "text": "每月驱虫", "risk": "general"}])
    assert [claim["text"] for claim in claims if claim["risk"] == "medical"] == [
        "建议每月驱虫一次。", "用药剂量按体重计算。"
    ]
    assert claims[0]["id"] == "a"


def test_unlisted_medical_sentence_becomes_reviewable():
    claims = normalize_claims("示例病例确诊为某疾病。", [])
    assert len(claims) == 1
    assert claims[0]["risk"] == "medical"


def test_existing_general_medical_claim_is_upgraded():
    claims = normalize_claims("示例病例确诊为某疾病。", [{"id": "a", "text": "示例病例确诊为某疾病", "risk": "general"}])
    assert [claim["id"] for claim in claims] == ["a"]
    assert claims[0]["risk"] == "medical"



def test_unknown_risk_alone_does_not_require_veterinary_evidence():
    claims = normalize_claims("待核对的主张。", [{"id": "a", "text": "待核对的主张", "risk": "uncertain"}])
    assert claims[0]["risk"] == "general"


def test_ordinary_content_keeps_care_advice_and_removes_model_boilerplate():
    care = "重要的是给它稳定的日常、足够的活动空间和可选择的躲藏处。"
    advice = "至于猫的行为是否正常、是否需要调整，如果你拿不准，建议咨询专业兽医或动物行为专业人士，他们的判断不能替代你日常的观察，但能帮你更全面地理解猫的状态。"
    disclaimer = "本文内容仅供日常照护参考，不能替代专业兽医诊疗。"
    draft = prepare_draft({
        "body": care + advice + disclaimer,
        "claims": [{"id": str(i), "text": text, "risk": "medical"} for i, text in enumerate([care, advice, disclaimer])],
    })
    assert draft["body"] == care
    assert draft["claims"] == [{"id": "0", "text": care, "risk": "general"}]


def test_recording_doses_and_consulting_are_not_treatment():
    body = "就诊时请记录上次用药剂量。带好疫苗接种记录。"
    draft = prepare_draft({"body": body + "如果有疑问，请咨询专业人士。", "claims": [
        {"id": "a", "text": "请记录上次用药剂量", "risk": "medical"}
    ]})
    assert draft["body"] == body
    assert draft["claims"][0]["risk"] == "general"


def test_actual_treatment_in_mixed_content_requires_evidence_and_one_notice():
    action = "猫咪有这些症状，建议喂阿莫西林。"
    draft = prepare_draft({"body": "观察猫咪的状态。" + action, "claims": [
        {"id": "a", "text": "观察猫咪的状态", "risk": "medical"},
        {"id": "b", "text": "建议喂阿莫西林", "risk": "general"},
        {"id": "c", "text": "喂阿莫西林", "risk": "medical"},
    ]})
    assert [claim["text"] for claim in draft["claims"] if claim["risk"] == "medical"] == [action]
    assert draft["body"].count("不能替代专业兽医诊疗") == 1
    assert prepare_draft(draft) == draft
