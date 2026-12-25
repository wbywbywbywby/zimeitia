from app.core.services.manuscripts import normalize_claims


def test_unlisted_medical_sentence_becomes_reviewable():
    claims = normalize_claims("示例病例确诊为某疾病。", [])
    assert len(claims) == 1
    assert claims[0]["risk"] == "medical"


def test_existing_general_medical_claim_is_upgraded():
    claims = normalize_claims("示例病例确诊为某疾病。", [{"id": "a", "text": "示例病例确诊为某疾病", "risk": "general"}])
    assert [claim["id"] for claim in claims] == ["a"]
    assert claims[0]["risk"] == "medical"



def test_unknown_risk_needs_evidence_review():
    claims = normalize_claims("待核对的主张。", [{"id": "a", "text": "待核对的主张", "risk": "uncertain"}])
    assert claims[0]["risk"] == "medical"
