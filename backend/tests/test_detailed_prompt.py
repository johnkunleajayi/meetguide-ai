"""Canonical Detailed prompt and safe diagnostics; fake providers/fixtures only."""

import asyncio
import json

import pytest
from test_context import library as library
from test_cue_evidence_flow import indexed_preparation as indexed_preparation
from test_cue_relevance import evidence
from test_interview_answers import OPENING, POINTS, PROJECT, request

from app.core.timing import Timing, current
from app.cues import interview
from app.cues.api import get_provider
from app.cues.domain import Draft, InterviewDraft, Turn
from app.cues.prompt import SYSTEM, SYSTEM_GLANCE, user_prompt
from app.cues.provider import ProviderUnavailable
from app.cues.service import generate_cue

LIVE_DISCLAIMER = (
    "The available project details don’t specify challenges or how I handled them, "
    "so I’d keep the example focused on the integration and its purpose rather than "
    "attribute unrelated issues or actions to it."
)


def test_detailed_prompt_is_independent_of_shared_and_glance_instruction_sources(monkeypatch):
    original = interview.DETAILED_SYSTEM
    monkeypatch.setattr(interview, "SYSTEM_GLANCE", "POISON_SHARED_PROMPT")
    monkeypatch.setattr(interview, "AUDIT_INSTRUCTIONS", (("candidate", "POISON_REPLACEMENT"),))
    assert interview.system(False) == original
    assert "POISON" not in interview.system(False)
    for stale in [
        "conditional approach if undocumented",
        "Without personal evidence",
        "acknowledge limits",
        "SESSION:",
        "memory_cues",
    ]:
        assert stale not in original


def test_glance_prompt_construction_is_unchanged_and_independent_of_detailed(monkeypatch):
    expected = SYSTEM_GLANCE
    for old, replacement in interview.AUDIT_INSTRUCTIONS:
        expected = expected.replace(old, replacement)
    expected += interview.INSTRUCTIONS
    monkeypatch.setattr(interview, "DETAILED_SYSTEM", "DETAILED_ONLY_POISON")
    assert interview.system(True) == expected
    assert "DETAILED_ONLY_POISON" not in interview.system(True)


def test_detailed_user_input_keeps_question_conversation_and_complete_role_labelled_sources():
    payload = request()
    payload.context = [Turn(speaker="them", text="A private synthetic conversation marker.")]
    resume = evidence(PROJECT + " Separate CRM automation and governance work.")
    job = evidence("The job requires integration delivery and stakeholder workshops.", "E2")
    job.context_role = "job_description"
    sources = [resume, job]
    data = json.loads(user_prompt(payload, sources))
    assert set(data) == {
        "session_preparation",
        "question",
        "recent_conversation",
        "document_evidence",
    }
    assert data["question"] == payload.question
    assert data["recent_conversation"] == [turn.model_dump() for turn in payload.context]
    assert data["document_evidence"] == [
        {"id": item.id, "context_role": item.context_role, "text": item.text} for item in sources
    ]
    assert data["session_preparation"]["objective"] == payload._preparation.objective
    assert "answer_focus" not in data and "requested_components" not in data


@pytest.mark.parametrize(
    "mode,purpose", [("glance", "job_interview"), ("detailed", "client_meeting")]
)
def test_other_mode_prompts_and_focus_guidance_are_unchanged(mode, purpose):
    calls = []

    class Fake:
        async def generate(self, system, user, response_model=Draft):
            calls.append((system, json.loads(user)))
            return response_model(paragraphs=[OPENING], talking_points=POINTS, evidence_ids=["E1"])

    result = asyncio.run(generate_cue(Fake(), request(mode, purpose), [evidence(PROJECT)]))
    assert "answer_focus" in calls[0][1]
    assert "requested_components" in calls[0][1]["answer_focus"]
    assert calls[0][0] == (interview.system(True) if purpose == "job_interview" else SYSTEM)
    assert result.paragraph_only is False


@pytest.mark.parametrize(
    "commentary",
    [
        LIVE_DISCLAIMER,
        "The available integration details do not describe a challenge or resolution.",
        "The provided project information doesn't establish what I did next.",
        "The documented work does not confirm a particular outcome.",
        "The provided context doesn't show a specific historical action.",
    ],
)
def test_audit_style_variants_cannot_be_spoken_detailed_content(commentary):
    value = InterviewDraft(paragraphs=[OPENING + " " + commentary], evidence_ids=["E1"])
    with pytest.raises(ValueError, match="Spoken/private channel mix"):
        interview.validate(value, [evidence(PROJECT)], False)
    assert interview.preview(value.model_dump_json(), [evidence(PROJECT)], glance=False) == ""


def test_project_modifier_guard_is_detailed_only_and_allows_technical_explanations():
    assert interview.spoken_issue(LIVE_DISCLAIMER) is None  # Preserve existing Glance guard.
    assert interview.spoken_issue(LIVE_DISCLAIMER, glance=False)
    assert (
        interview.spoken_issue(
            "The API documentation doesn't specify a retry policy.", glance=False
        )
        is None
    )


@pytest.mark.parametrize("kind", ["style", "factual"])
def test_retry_feedback_is_scoped_and_keeps_the_same_input_and_attempt_allowance(kind):
    calls, events = [], []
    timing = Timing("q-prompt-retry")

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append((system, user))
            text = OPENING
            if len(calls) == 1:
                text += (
                    " " + LIVE_DISCLAIMER
                    if kind == "style"
                    else " I managed 50 engineers on this integration."
                )
            yield response_model(paragraphs=[text], evidence_ids=["E1"]).model_dump_json()

    async def emit(event):
        events.append(event)

    token = current.set(timing)
    try:
        result = asyncio.run(generate_cue(Fake(), request(), [evidence(PROJECT)], emit))
    finally:
        current.reset(token)
    assert result.answer == OPENING and result.paragraph_only
    assert len(calls) == 2 and calls[0][1] == calls[1][1]
    assert calls[0][0] == interview.DETAILED_SYSTEM
    feedback = calls[1][0].removeprefix(interview.DETAILED_SYSTEM)
    if kind == "style":
        assert "first-person voice" in feedback
        for audit in ["evidence", "grounding", "uncertain", "conservatively"]:
            assert audit not in feedback.casefold()
    else:
        assert "Correct factual support" in feedback
        assert "Remove unsupported" in feedback
    assert timing.values["prompt_version"] == interview.DETAILED_PROMPT_VERSION
    assert timing.values["retry_feedback"] == kind
    assert timing.values["generation_attempt_count"] == 2
    assert any(e["type"] == "reset" for e in events)
    assert all(LIVE_DISCLAIMER not in e.get("answer", "") for e in events)


def test_repeated_style_failure_remains_bounded():
    calls = []

    class Fake:
        async def generate(self, system, user, response_model=Draft):
            calls.append(system)
            return response_model(paragraphs=[OPENING + " " + LIVE_DISCLAIMER], evidence_ids=["E1"])

    with pytest.raises(ProviderUnavailable):
        asyncio.run(generate_cue(Fake(), request(), [evidence(PROJECT)]))
    assert len(calls) == 2


def test_successful_ready_emits_content_free_serving_prompt_version(indexed_preparation, caplog):
    client, _, _, _, token, _ = indexed_preparation
    calls = []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append((system, json.loads(user)))
            assert system == interview.DETAILED_SYSTEM
            assert response_model is InterviewDraft
            data = calls[-1][1]
            assert "answer_focus" not in data
            source = next(e for e in data["document_evidence"] if "HubSpot" in e["text"])
            yield response_model(
                paragraphs=[OPENING], evidence_ids=[source["id"]]
            ).model_dump_json()

    client.app.dependency_overrides[get_provider] = Fake
    response = client.post(
        "/api/cues/generate",
        json={
            **request().model_dump(),
            "preparation_token": token,
        },
        headers={
            "Authorization": "Bearer " + "0" * 43,
            "Accept": "application/x-ndjson",
            "X-MeetGuide-Question-Id": "q-serving-version",
        },
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]["type"] == "ready" and len(calls) == 1
    records = [
        json.loads(record.message.split("[MeetGuide Timing] ")[1])
        for record in caplog.records
        if "[MeetGuide Timing]" in record.message
    ]
    record = next(r for r in records if r["question_id"] == "q-serving-version")
    assert record["prompt_version"] == "job-interview-detailed-v1"
    assert record["generation_attempt_count"] == 1
    assert "retry_feedback" not in record
    for private in [OPENING, "HubSpot", "Summit", token, "0" * 43]:
        assert private not in caplog.text
