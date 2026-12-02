import logging
import time

from pydantic import ValidationError

from app.context.repository import ContextRepository
from app.context.retrieval import LocalLexicalIndex
from app.core.timing import current, measure
from app.cues import code_assist, interview
from app.cues.domain import (
    CodeDraft,
    CueInput,
    Draft,
    Evidence,
    GlanceDraft,
    InterviewDraft,
)
from app.cues.preview import preview
from app.cues.prompt import SYSTEM, SYSTEM_GLANCE, user_prompt, validate_draft, validate_glance
from app.cues.provider import CueProvider, ProviderUnavailable
from app.cues.relevance import focus_for
from app.cues.retrieval_query import interview_introduction, retrieval_query
from app.cues.stream_timing import mark

logger = logging.getLogger(__name__)
GROUNDING_REASONS = {
    "Unsupported evidence",
    "Off-topic evidence",
    "Unsolicited experience disclaimer",
    "Invalid spoken length",
    "Invalid paragraph",
    "Incomplete spoken text",
    "Invalid glance format",
    "Invalid memory cue",
    "Invalid interview format",
    "Spoken/private channel mix",
    "Coaching is not an answer",
    "Personal history without evidence",
    "Unsupported technology",
    "Unsupported named fact",
    "Unsupported numeric fact",
    "Unsupported sole credit",
}


def retrieve_evidence(repository: ContextRepository, user_id, payload: CueInput) -> list[Evidence]:
    query = (
        (
            payload.question
            + " "
            + (payload.coding_context.problem if payload.coding_context else "")
        )
        if payload.cue_kind == "code"
        else retrieval_query(payload)
    )
    scope = payload._preparation
    selections = scope.documents if scope is not None and scope.user_id == user_id else []
    roles = {entry.document_id: entry.context_role for entry in selections}
    rows = repository.scoped_rows(user_id, list(roles)) if roles else []
    rows = [(doc, chunk) for doc, chunk in rows if doc.id in roles]
    introduction = payload.cue_kind != "code" and interview_introduction(payload)
    ranked = LocalLexicalIndex().rank(query, rows, len(rows) if introduction else 3)
    if introduction:
        # Lead with the best matching selected resume; keep the other highest-ranked
        # excerpts for role context. Never substitute unselected or nonmatching text.
        resume = next((row for row in ranked if roles[row[1].id] == "resume"), None)
        if resume is not None:
            ranked = [resume] + [row for row in ranked if row[2].id != resume[2].id]
        ranked = ranked[:3]
    return [
        Evidence(
            id=f"E{index}",
            document_id=doc.id,
            chunk_id=chunk.id,
            text=chunk.text[:1200],
            context_role=roles.get(doc.id, "other"),
        )
        for index, (_, doc, chunk) in enumerate(ranked, 1)
    ]


async def generate_cue(
    provider: CueProvider, payload: CueInput, evidence: list[Evidence], emit=None
):
    coding = payload.cue_kind == "code"
    interviewing = not coding and bool(
        payload._preparation and payload._preparation.purpose == "job_interview"
    )
    # Interview sessions have one answer format; accept legacy mode fields but ignore them.
    detailed_interview = interviewing
    focus = None if coding else focus_for(payload, evidence)
    validation_evidence = (focus.grounding_evidence or evidence) if focus else evidence
    if focus is not None:
        evidence = focus.evidence
    glance = not coding and not interviewing and payload.assistance_mode == "glance"
    response_model = (
        CodeDraft
        if coding
        else InterviewDraft
        if interviewing
        else GlanceDraft
        if glance
        else Draft
    )
    base_system = code_assist.SYSTEM_CODE if coding else SYSTEM_GLANCE if glance else SYSTEM
    if interviewing:
        base_system = interview.system(glance)
    if detailed_interview and (timing := current.get()):
        timing.values["prompt_version"] = interview.DETAILED_PROMPT_VERSION
    system = base_system
    make_prompt = (
        code_assist.prompt if coding else lambda p, e: user_prompt(p, e, focus=focus.metadata)
    )
    stream_started = time.perf_counter()
    for attempt in range(2):
        if timing := current.get():
            timing.values["generation_attempt_count"] = attempt + 1
        with measure("live_cue_generation_ms"):
            if emit is None:
                draft = await provider.generate(
                    system,
                    make_prompt(payload, evidence),
                    **(
                        {"response_model": response_model}
                        if coding or glance or interviewing
                        else {}
                    ),
                )
            else:
                if timing := current.get():
                    timing.values.setdefault(
                        "live_cue_request_started_at", round(time.time() * 1000)
                    )
                raw, shown = "", ""
                async for fragment in provider.stream(
                    system,
                    make_prompt(payload, evidence),
                    **(
                        {"response_model": response_model}
                        if coding or glance or interviewing
                        else {}
                    ),
                ):
                    raw += fragment
                    if len(raw.encode()) > (32768 if coding else 16384):
                        raise ProviderUnavailable("RESPONSE_TOO_LARGE")
                    text = (
                        code_assist.preview(raw, evidence)
                        if coding
                        else interview.preview(raw, validation_evidence, glance=glance)
                        if interviewing
                        else preview(raw, validation_evidence)
                    )
                    if not coding and text and focus.issue(text):
                        text = ""
                    if text and text != shown:
                        mark("first_displayable_text")
                        if timing := current.get():
                            if timing.values.get("live_cue_first_output_at") is None:
                                now = round(time.time() * 1000)
                                timing.values["live_cue_first_output_at"] = now
                                timing.values["live_cue_time_to_first_output_ms"] = (
                                    time.perf_counter() - stream_started
                                ) * 1000
                        await emit(
                            {
                                "type": "partial",
                                "answer": text.get("what_to_say", "")
                                or text.get("approach", "")
                                or "Code Assist draft",
                                "code_assist": text,
                            }
                            if coding
                            else {"type": "partial", "answer": text}
                        )
                        shown = text
                    elif shown and not text:
                        await emit({"type": "reset"})
                        shown = ""
                mark("generation_completed")
                try:
                    draft = response_model.model_validate_json(raw)
                except ValidationError:
                    raise ProviderUnavailable("RESPONSE_SCHEMA_REJECTED") from None
        try:
            with measure("validation_ms"):
                try:
                    if not coding:
                        rejection = focus.rejection(
                            "\n".join(draft.paragraphs + getattr(draft, "talking_points", []))
                        )
                        if rejection:
                            logger.warning("Live Cue relevance: rule=%s", rejection[1])
                            raise ValueError(rejection[0])
                    result = (
                        code_assist.validate(draft, evidence)
                        if coding
                        else interview.validate(draft, validation_evidence, glance)
                        if interviewing
                        else validate_glance(draft, validation_evidence)
                        if glance
                        else validate_draft(draft, validation_evidence)
                    )
                finally:
                    if emit is not None:
                        mark("validation_completed")
                if timing := current.get():
                    timing.values["cue_outcome"] = result.outcome
                return result
        except ValueError as error:
            reason = str(error) if str(error) in GROUNDING_REASONS else "VALIDATION_REJECTED"
            # Fixed categories only. No answer/evidence, exception detail or token logging.
            logger.warning("Live Cue validation: attempt=%s reason=%s", attempt + 1, reason)
            if timing := current.get():
                timing.values["validation_rejection"] = reason
            if emit is not None:
                await emit({"type": "reset"})
            if attempt:
                raise ProviderUnavailable("VALIDATION_REJECTED") from None
            # One conservative regeneration, not a second LLM judge. The prior output is
            # not resent; both attempts share the API's existing overall deadline/cancellation.
            if detailed_interview:
                if timing := current.get():
                    timing.values["retry_feedback"] = (
                        "style" if reason in interview.STYLE_FAILURES else "factual"
                    )
                system = interview.detailed_retry(reason)
                continue
            system = base_system + (
                "\nREGENERATE CONSERVATIVELY: previous output failed a local check: "
                + reason
                + ". Omit uncertain personal details and metrics. Use only clearly supported "
                "experience; "
                + (
                    "put missing requested historical details in memory_cues. "
                    if interviewing and glance
                    else "include only confirmed historical details, without gap commentary. "
                    if interviewing
                    else "acknowledge missing facts and use a general approach for gaps. "
                )
                + (
                    ""
                    if coding
                    else "Stay with the requested example and components; "
                    "omit unrelated achievements and unasked missing-experience disclaimers. "
                )
                + (
                    "Return the required structured Code Assist fields and valid evidence IDs."
                    if coding
                    else "Return only paragraphs and evidence_ids; no lists or private reminders. "
                    if interviewing and not glance
                    else "Return exactly one opening sentence and three short talking_points. "
                    if glance
                    else "Return a complete short opening, useful talking_points "
                    "and valid evidence IDs."
                )
            )
