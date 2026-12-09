from pydantic import BaseModel, Field

from wechat_ops.models.quality import ClaimType, EvidenceRelation, RiskLevel


class ExtractedClaim(BaseModel):
    text: str = Field(min_length=1)
    claim_type: ClaimType
    risk_level: RiskLevel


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
