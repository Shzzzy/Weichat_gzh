from pydantic import BaseModel, Field

from wechat_ops.models.quality import ClaimType, EvidenceRelation, RiskLevel


class ExtractedClaim(BaseModel):
    text: str = Field(min_length=1)
    claim_type: ClaimType
    risk_level: RiskLevel = Field(
        description="模型给出的初始风险等级，后端会执行独立风险下限校验",
    )


class ClaimExtractionResult(BaseModel):
    claims: list[ExtractedClaim]


class EvidenceMatch(BaseModel):
    claim_index: int = Field(ge=0)
    source_index: int = Field(ge=0)
    relation: EvidenceRelation
    evidence_quote: str = ""
    reason: str = ""
    numeric_consistent: bool = True
    subject_consistent: bool = True
    time_consistent: bool = True
    conditions_consistent: bool = True


class EvidenceAssessmentResult(BaseModel):
    matches: list[EvidenceMatch]
