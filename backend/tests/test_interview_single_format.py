"""Single interview answer format and silent outcomes. Fake providers only."""

import asyncio
import json

import pytest
from pydantic import ValidationError
from test_context import library as library
from test_cue_evidence_flow import indexed_preparation as indexed_preparation
from test_cue_relevance import evidence
from test_interview_answers import OPENING, PROJECT, request

from app.cues.api import get_provider
from app.cues.domain import Draft, InterviewDraft
from app.cues.service import generate_cue


@pytest.mark.parametrize("legacy_mode", ["glance", "detailed"])
@pytest.mark.parametrize("complete", [False, True])
def test_supported_and_partially_supported_history_uses_one_format(legacy_mode, complete):
    source = PROJECT
    answer = OPENING
    if complete:
        source += " The challenge was inconsistent statuses. I agreed mappings and tested records."
        answer += " I handled inconsistent statuses by agreeing mappings and testing records."
    calls, events = [], []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append(json.loads(user))
            assert response_model is InterviewDraft
            assert "If any useful part is confirmed" in system
            yield response_model(
                outcome="answer", paragraphs=[answer], evidence_ids=["E1"]
            ).model_dump_json()

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(Fake(), request(legacy_mode), [evidence(source)], emit))
    assert len(calls) == 1 and result.answer == answer and result.outcome == "answer"
    assert result.paragraph_only and result.memory_cues == []
    assert "answer_focus" not in calls[0]
    assert calls[0]["document_evidence"][0]["text"] == source
    assert any(e["type"] == "partial" for e in events)
    assert all("•" not in e.get("answer", "") for e in events)


def test_wholly_unsupported_history_is_a_silent_success_not_an_error_or_retry():
    calls, events = [], []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append(1)
            assert 'outcome="silent"' in system
            yield response_model(outcome="silent", paragraphs=[], evidence_ids=[]).model_dump_json()

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(Fake(), request(), [], emit))
    assert result.outcome == "silent" and result.answer == "" and result.sources == []
    assert result.memory_cues == [] and len(calls) == 1 and events == []


def test_silence_cannot_carry_a_hidden_answer_and_answer_cannot_be_empty():
    with pytest.raises(ValidationError):
        InterviewDraft(outcome="silent", paragraphs=[OPENING])
    with pytest.raises(ValidationError):
        InterviewDraft(outcome="answer", paragraphs=[])


def test_general_technical_question_without_documents_can_still_answer():
    payload = request()
    payload.question = "How would you approach integrating two business systems?"
    answer = (
        "I would clarify data ownership and interface constraints, map the fields, "
        "then test a representative exchange before extending the scope."
    )

    class Fake:
        async def generate(self, system, user, response_model=Draft):
            return response_model(outcome="answer", paragraphs=[answer], evidence_ids=[])

    result = asyncio.run(generate_cue(Fake(), payload, []))
    assert result.outcome == "answer" and result.answer == answer
    assert result.grounding == "general_approach"


def test_silent_outcome_uses_the_existing_stream_protocol(indexed_preparation):
    client, _, _, _, token, _ = indexed_preparation
    calls = []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append(1)
            yield response_model(outcome="silent", paragraphs=[], evidence_ids=[]).model_dump_json()

    client.app.dependency_overrides[get_provider] = Fake
    payload = request()
    payload.question = "Tell me about an SAP payroll implementation you led."
    response = client.post(
        "/api/cues/generate",
        json={**payload.model_dump(), "preparation_token": token},
        headers={"Authorization": "Bearer " + "0" * 43, "Accept": "application/x-ndjson"},
    )
    events = [json.loads(line) for line in response.text.splitlines()]
    assert response.status_code == 200 and events[-1]["type"] == "ready"
    assert events[-1]["result"]["outcome"] == "silent"
    assert events[-1]["result"]["answer"] == "" and len(calls) == 1
    assert not any(e["type"] in {"error", "partial", "reset"} for e in events)


def test_broad_systems_integration_experience_does_not_require_a_project():
    payload = request()
    payload.question = "What experience do you have with systems integration?"
    source = (
        "Experience includes Salesforce integrations, REST/SOAP APIs, enterprise data flows "
        "and integration documentation."
    )
    answer = (
        "My systems integration experience includes Salesforce integrations, REST/SOAP APIs, "
        "enterprise data flows and integration documentation."
    )
    calls = []

    class Fake:
        async def generate(self, system, user, response_model=Draft):
            calls.append(json.loads(user))
            assert "a fully documented project or personal example is not required" in system
            assert "actual question is wholly unsupported" in system
            assert "never invent challenges" in system
            assert calls[0]["question"] == payload.question
            assert calls[0]["document_evidence"][0]["text"] == source
            return response_model(outcome="answer", paragraphs=[answer], evidence_ids=["E1"])

    result = asyncio.run(generate_cue(Fake(), payload, [evidence(source)]))
    assert len(calls) == 1
    assert result.outcome == "answer" and result.answer == answer
    assert result.sources and result.memory_cues == []


def test_direct_hiring_answer_passes_coaching_check_and_grounding():
    from app.cues import interview

    answer = (
        "You should hire me because I worked on connecting HubSpot and Salesforce "
        "through Zapier to keep lead information aligned."
    )
    result = interview.validate(
        InterviewDraft(paragraphs=[answer], evidence_ids=["E1"]), [evidence(PROJECT)], False
    )
    assert result.answer == answer and result.outcome == "answer"
    assert result.grounding == "document_supported"


def test_actual_candidate_coaching_remains_rejected():
    from app.cues import interview

    answer = (
        "You should mention your experience connecting HubSpot and Salesforce through Zapier "
        "to keep lead information aligned."
    )
    with pytest.raises(ValueError, match="^Coaching is not an answer$"):
        interview.validate(
            InterviewDraft(paragraphs=[answer], evidence_ids=["E1"]), [evidence(PROJECT)], False
        )
