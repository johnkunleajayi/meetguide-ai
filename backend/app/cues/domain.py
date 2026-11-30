from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from app.preparations.domain import PreparedContext


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    speaker: Literal["them", "you"]
    text: str = Field(min_length=1, max_length=1000, repr=False)


class CodingContext(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    problem: str = Field(min_length=1, max_length=1600, repr=False)
    language: str = Field(default="auto", max_length=40)
    code: str = Field(default="", max_length=8000, repr=False)


class CueInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)
    assistance_mode: Literal["glance", "detailed"] = "detailed"
    cue_kind: Literal["conversation", "code"] = "conversation"
    coding_context: CodingContext | None = Field(default=None, repr=False)
    preparation_token: str | None = Field(default=None, max_length=12000, repr=False)
    _preparation: PreparedContext | None = PrivateAttr(default=None)
    type: Literal["question"]
    speaker: Literal["them"]
    finalized: Literal[True]
    confidence: float = Field(ge=0.82, le=1, allow_inf_nan=False)
    question: str = Field(min_length=4, max_length=1600, repr=False)
    context: list[Turn] = Field(default_factory=list, max_length=6, repr=False)

    @model_validator(mode="after")
    def bounded_context(self):
        if len(self.question) < 8 and not self.context:
            raise ValueError("A short follow-up requires recent conversation context")
        if sum(len(turn.text) for turn in self.context) > 4000:
            raise ValueError("Conversation context is too long")
        return self


class Evidence(BaseModel):
    context_role: str = "other"
    id: str
    document_id: UUID
    chunk_id: UUID
    text: str = Field(repr=False)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    paragraphs: list[str] = Field(min_length=1, max_length=3, repr=False)
    talking_points: list[str] = Field(default_factory=list, max_length=5, repr=False)
    evidence_ids: list[str] = Field(default_factory=list, max_length=3)


class GlanceDraft(Draft):
    paragraphs: list[str] = Field(min_length=1, max_length=1, repr=False)
    talking_points: list[str] = Field(min_length=3, max_length=3, repr=False)


class InterviewDraft(BaseModel):
    """Job Interview Detailed Guidance requests paragraphs, never coaching fields."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    outcome: Literal["answer", "silent"] = "answer"
    paragraphs: list[str] = Field(
        min_length=0,
        max_length=2,
        repr=False,
        description="One coherent first-person paragraph by default. A second short paragraph "
        "only for a substantial explanation. No lists, headings or missing-detail commentary.",
    )
    evidence_ids: list[str] = Field(default_factory=list, max_length=3)

    @model_validator(mode="before")
    @classmethod
    def empty_legacy_fields(cls, value):
        # Accept old empty placeholders without requesting them from the provider.
        # Nonempty coaching fields remain forbidden; never silently discard content.
        if isinstance(value, dict):
            return {
                key: item
                for key, item in value.items()
                if not (key in {"talking_points", "memory_cues"} and item == [])
            }
        return value

    @model_validator(mode="after")
    def consistent_outcome(self):
        if self.outcome == "silent":
            if self.paragraphs or self.evidence_ids:
                raise ValueError("Silent outcome must contain no answer or sources")
        elif not self.paragraphs:
            raise ValueError("Answer outcome requires a paragraph")
        return self


class InterviewGlanceDraft(GlanceDraft):
    paragraphs: list[str] = Field(
        min_length=1,
        max_length=1,
        repr=False,
        description="Exactly one speakable first-person opening; no documentation disclaimers.",
    )
    talking_points: list[str] = Field(
        min_length=3,
        max_length=3,
        repr=False,
        description="Exactly three concise speakable points. For historical questions use "
        "confirmed project aspects, not unrelated achievements or invented details.",
    )
    memory_cues: list[str] = Field(
        default_factory=list,
        max_length=3,
        repr=False,
        description="Private, not spoken. Labelled recall prompts or questions for missing "
        "requested personal details only. No duplicates; empty when unnecessary.",
    )


class CodeAssist(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    language: str = Field(min_length=1, max_length=40)
    approach: str = Field(min_length=1, max_length=1600, repr=False)
    code: str = Field(min_length=1, max_length=8000, repr=False)
    complexity: str | None = Field(default=None, max_length=1000)
    what_to_say: str = Field(min_length=1, max_length=1800, repr=False)


class CodeDraft(CodeAssist):
    evidence_ids: list[str] = Field(default_factory=list, max_length=3)


class SourceReference(BaseModel):
    document_id: UUID
    chunk_id: UUID


class CueResult(BaseModel):
    outcome: Literal["answer", "silent"] = "answer"
    paragraph_only: bool = False
    memory_cues: list[str] = Field(default_factory=list, max_length=3, repr=False)
    code_assist: CodeAssist | None = None
    answer: str = Field(repr=False)
    grounding: Literal["document_supported", "general_approach"]
    sources: list[SourceReference]
