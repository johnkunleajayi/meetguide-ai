"""Interview-only contract tests, synthetic evidence and mocked generation only."""

import asyncio
import json
from uuid import uuid4

import pytest
from test_context import library as library
from test_cue_evidence_flow import indexed_preparation as indexed_preparation
from test_cue_relevance import QUESTION, evidence
from test_cues import payload

from app.cues import interview
from app.cues.api import get_provider
from app.cues.domain import Draft, GlanceDraft, InterviewDraft, InterviewGlanceDraft
from app.cues.prompt import SYSTEM, SYSTEM_GLANCE
from app.cues.provider import ProviderUnavailable
from app.cues.service import generate_cue
from app.preparations.domain import PreparedContext

PROJECT = (
    "Summit Professional Education. Synchronized HubSpot and Salesforce through Zapier "
    "to keep lead information aligned."
)
OPENING = (
    "At Summit Professional Education, I worked on connecting HubSpot and Salesforce "
    "through Zapier to keep lead information aligned."
)
POINTS = [
    "I connected the two platforms through Zapier.",
    "My focus was keeping lead information aligned.",
    "For a similar setup, I'd check field ownership.",
]
REMINDER = "Challenge and actions: Recall a real synchronization issue, if any, and your response."


def request(mode="detailed", purpose="job_interview"):
    value = payload(question=QUESTION, assistance_mode=mode)
    value._preparation = PreparedContext(
        preparation_id=uuid4(),
        user_id=uuid4(),
        purpose=purpose,
        objective="Fictional platform interview",
        documents=[],
    )
    return value


class Fake:
    def __init__(self, memory=REMINDER, opening=OPENING):
        self.calls = []
        self.memory, self.opening = memory, opening

    async def stream(self, system, user, response_model=Draft):
        self.calls.append((system, json.loads(user), response_model))
        result = response_model(
            paragraphs=[self.opening],
            evidence_ids=["E1"],
            **(
                {}
                if response_model is InterviewDraft
                else {
                    "talking_points": POINTS,
                    "memory_cues": [self.memory] if self.memory else [],
                }
            ),
        )
        raw = result.model_dump_json()
        for index in range(0, len(raw), 23):
            yield raw[index : index + 23]


@pytest.mark.parametrize("mode", ["glance"])
def test_confirmed_project_spoken_directly_and_missing_history_is_separate(mode):
    provider, events = Fake(), []

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(provider, request(mode), [evidence(PROJECT)], emit))
    assert len(provider.calls) == 1
    system, data, model = provider.calls[0]
    assert model is (InterviewGlanceDraft if mode == "glance" else InterviewDraft)
    assert "HubSpot" in data["document_evidence"][0]["text"]
    assert len(data["answer_focus"]["requested_components"]) == 3
    assert result.answer.startswith(OPENING)
    assert result.memory_cues == [REMINDER]
    assert REMINDER not in result.answer
    assert all(REMINDER not in event.get("answer", "") for event in events)
    assert any(event["type"] == "partial" for event in events)
    assert not any(event["type"] == "reset" for event in events)
    for unwanted in ["can't point", "documented work", "According to", "100,000", "Jira"]:
        assert unwanted not in result.answer
    assert "My focus was keeping lead information aligned" in result.answer
    assert "I'd check field ownership" in result.answer  # General, not past project action.
    assert "put a brief recall reminder in memory_cues" in system
    assert "I can't point to a confirmed" not in system
    if mode == "glance":
        assert len(result.answer.split("\n\n")[0].split()) <= 35
        assert result.answer.count("• ") == 3


@pytest.mark.parametrize("mode", ["glance"])
def test_fully_documented_project_needs_no_memory_cue(mode):
    source = PROJECT + (
        " The challenge was inconsistent status values. I agreed a field mapping and tested "
        "sample records. The outcome was aligned lead information."
    )
    model = InterviewGlanceDraft if mode == "glance" else InterviewDraft
    value = model(
        paragraphs=[OPENING],
        talking_points=[
            "My challenge was inconsistent status values.",
            "I agreed field mappings and tested sample records.",
            "The result was aligned lead information.",
        ],
        evidence_ids=["E1"],
        memory_cues=[],
    )
    result = interview.validate(value, [evidence(source)], mode == "glance")
    assert not result.memory_cues and "inconsistent status values" in result.answer
    assert "I agreed field mappings" in result.answer


def test_no_personal_example_uses_conditional_speech_and_separate_recall():
    value = InterviewGlanceDraft(
        paragraphs=[
            "I would start by clarifying the systems involved, their interfaces "
            "and data ownership, "
            "then validate the mappings before extending the scope."
        ],
        talking_points=[
            "I'd clarify ownership first.",
            "I'd map the interfaces next.",
            "I'd validate a representative exchange.",
        ],
        memory_cues=["Example: Recall a genuine relevant project before claiming past experience."],
    )
    result = interview.validate(value, [], True)
    assert result.grounding == "general_approach" and result.answer.startswith("I would")
    assert "Recall" not in result.answer and result.memory_cues


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_noninterview_instruction_and_contract_unchanged(mode):
    seen = []

    class General:
        async def generate(self, system, user, **kwargs):
            seen.append((system, kwargs))
            model = kwargs.get("response_model", Draft)
            return model(paragraphs=[OPENING], talking_points=POINTS, evidence_ids=["E1"])

    result = asyncio.run(
        generate_cue(General(), request(mode, "client_meeting"), [evidence(PROJECT)])
    )
    assert seen[0][0] == (SYSTEM_GLANCE if mode == "glance" else SYSTEM)
    assert seen[0][1] == ({"response_model": GlanceDraft} if mode == "glance" else {})
    assert result.memory_cues == []


@pytest.mark.parametrize("bad", ["", "x" * 181, "Challenge: Recall.\nHidden content."])
def test_malformed_memory_cues_use_bounded_regeneration(bad):
    provider, events = Fake(memory=bad), []

    # Empty list is valid, but a blank list entry is malformed.
    async def stream(system, user, response_model=Draft):
        provider.calls.append(1)
        yield response_model(
            paragraphs=[OPENING], talking_points=POINTS, evidence_ids=["E1"], memory_cues=[bad]
        ).model_dump_json()

    provider.stream = stream

    async def emit(event):
        events.append(event)

    with pytest.raises(ProviderUnavailable):
        asyncio.run(generate_cue(provider, request("glance"), [evidence(PROJECT)], emit))
    assert len(provider.calls) == 2
    assert sum(e["type"] == "reset" for e in events) >= 1


def test_rejected_personal_fact_can_regenerate_without_auditor_language(caplog):
    provider, events = (
        Fake(
            opening="I worked at InventedEmployer on HubSpot and Salesforce integrations "
            "to keep lead information aligned between the systems."
        ),
        [],
    )
    original = provider.stream

    async def stream(system, user, response_model=Draft):
        if provider.calls:
            provider.opening = OPENING
        async for chunk in original(system, user, response_model):
            yield chunk

    provider.stream = stream

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(provider, request(), [evidence(PROJECT)], emit))
    assert len(provider.calls) == 2 and result.answer.startswith(OPENING)
    assert "Correct factual support" in provider.calls[1][0]
    assert "acknowledge missing facts" not in provider.calls[1][0]
    assert "InventedEmployer" not in caplog.text


@pytest.mark.parametrize("mode", ["glance"])
def test_frozen_preparation_stream_reaches_ready_with_separate_reminders(indexed_preparation, mode):
    client, _, _, _, token, _ = indexed_preparation
    provider = Fake()

    # Evidence IDs remain those from actual BM25 ranking, not an assumed first chunk.
    async def complete_stream(system, user, response_model=Draft):
        data = json.loads(user)
        provider.calls.append((system, data, response_model))
        project = next(e for e in data["document_evidence"] if "HubSpot" in e["text"])
        yield response_model(
            paragraphs=[OPENING],
            talking_points=POINTS,
            evidence_ids=[project["id"]],
            memory_cues=[REMINDER],
        ).model_dump_json()

    provider.stream = complete_stream
    client.app.dependency_overrides[get_provider] = lambda: provider
    result = client.post(
        "/api/cues/generate",
        json={
            **request(mode).model_dump(),
            "preparation_token": token,
        },
        headers={"Authorization": "Bearer " + "0" * 43, "Accept": "application/x-ndjson"},
    )
    events = [json.loads(line) for line in result.text.splitlines()]
    assert events[-1]["type"] == "ready" and len(provider.calls) == 1
    assert events[-1]["result"]["memory_cues"] == [REMINDER]
    assert REMINDER not in events[-1]["result"]["answer"]
    assert events[-1]["result"]["grounding"] == "document_supported"


def test_openai_mock_stream_preserves_interview_schema_and_memory_separation(settings):
    import httpx
    from test_openai_cues import Stream, configure, frames

    from app.cues.openai import OpenAIProvider

    configure(settings)
    value = InterviewGlanceDraft(
        paragraphs=[OPENING], talking_points=POINTS, evidence_ids=["E1"], memory_cues=[REMINDER]
    )
    calls, events = [], []

    def handler(http_request):
        body = json.loads(http_request.content)
        calls.append(body)
        assert body["model"] == settings.openai_live_cue_model
        schema = body["text"]["format"]["schema"]
        assert "memory_cues" in schema["required"]
        assert schema["properties"]["talking_points"]["minItems"] == 3
        assert schema["properties"]["talking_points"]["maxItems"] == 3
        return httpx.Response(200, stream=Stream(frames(value)))

    async def emit(event):
        events.append(event)

    result = asyncio.run(
        generate_cue(
            OpenAIProvider(settings, httpx.MockTransport(handler)),
            request("glance"),
            [evidence(PROJECT)],
            emit,
        )
    )
    assert len(calls) == 1 and result.memory_cues == [REMINDER]
    assert any(e["type"] == "partial" for e in events)
    assert all(REMINDER not in e.get("answer", "") for e in events)


LIVE_OPENING = (
    "At Summit Professional Education, I implemented a HubSpot–Salesforce synchronization "
    "using Zapier to align lead information across the two systems."
)
MISPLACED = (
    "The documented project details don't specify a particular integration challenge or how "
    "I handled it, so I'd want to recall the actual issue before describing that part."
)
LIVE_POINTS = [
    "I also improved CRM data governance with composite-key deduplication, "
    "record standardization, and reporting validation.",
    MISPLACED,
    "In general, I'd trace the mismatch across both systems, check field mapping and "
    "deduplication rules, then test the fix against representative records.",
]


def test_exact_live_documentation_disclaimer_cannot_be_accepted_as_spoken_answer():
    value = Draft(
        paragraphs=[LIVE_OPENING],
        talking_points=LIVE_POINTS,
        evidence_ids=["E1"],
    )
    source = PROJECT + " Separately improved CRM data governance and reporting validation."
    with pytest.raises(ValueError, match="Spoken/private channel mix"):
        interview.validate(value, [evidence(source)], False)


@pytest.mark.parametrize("mode", ["glance"])
def test_live_failure_regenerates_clean_channels_without_rewriting_evidence(mode, caplog):
    source = PROJECT + (
        " Separately improved CRM data governance with composite-key deduplication, "
        "record standardization and reporting validation."
    )
    private = [
        "Challenge: Recall the actual issue, if any.",
        "Action: What steps did you personally take?",
    ]
    clean_points = (
        [
            "I connected HubSpot and Salesforce through Zapier.",
            "My focus was keeping lead information aligned.",
            "The work synchronized information between the two platforms.",
        ]
        if mode == "glance"
        else []
    )
    calls, events = [], []

    class Provider:
        async def stream(self, system, user, response_model=Draft):
            data = json.loads(user)
            calls.append((system, data))
            bad_points = [MISPLACED, POINTS[0], POINTS[1]] if mode == "glance" else LIVE_POINTS
            value = response_model(
                paragraphs=[OPENING],
                evidence_ids=["E1"],
                talking_points=bad_points if len(calls) == 1 else clean_points,
                memory_cues=[REMINDER] if len(calls) == 1 else private,
            )
            raw = value.model_dump_json()
            for start in range(0, len(raw), 19):
                yield raw[start : start + 19]

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(Provider(), request(mode), [evidence(source)], emit))
    assert len(calls) == 2
    assert calls[0][1] == calls[1][1]
    assert calls[0][1]["document_evidence"][0]["text"] == source
    assert "Spoken/private channel mix" in calls[1][0]
    assert result.answer.startswith(OPENING)
    assert result.memory_cues == private
    for unwanted in [MISPLACED, "data governance", "100,000", "Jira", "In general", "I'd trace"]:
        assert unwanted not in result.answer
    assert "HubSpot" in result.answer and "Zapier" in result.answer
    assert all(MISPLACED not in e.get("answer", "") for e in events)
    assert any(e["type"] == "reset" for e in events)
    assert "HubSpot" not in caplog.text and "documented project details" not in caplog.text
    if mode == "glance":
        assert result.answer.count("• ") == 3
    else:
        assert "• " not in result.answer  # No filler points required.


def test_memory_channel_is_independent_and_deduplicates_recall_requests():
    value = InterviewGlanceDraft(
        paragraphs=[
            "I would clarify the requirements and data ownership, map the interfaces, "
            "then validate a small exchange before extending the solution."
        ],
        talking_points=[
            "I'd clarify ownership first.",
            "I'd map the interfaces next.",
            "I'd validate a representative exchange.",
        ],
        memory_cues=[
            "Action: What steps did you personally take?",
            "Action: Recall the steps you took.",
            "Other: WHAT steps did you personally take?",
        ],
    )
    # Private recall questions are not asserted personal history, even with no docs.
    result = interview.validate(value, [], True)
    assert result.memory_cues == [value.memory_cues[0]]
    assert "What steps" not in result.answer


def test_a_personal_assertion_is_not_a_private_recall_prompt():
    value = InterviewGlanceDraft(
        paragraphs=[OPENING], talking_points=POINTS, memory_cues=["I worked at InventedEmployer."]
    )
    with pytest.raises(ValueError, match="Invalid memory cue"):
        interview.validate(value, [evidence(PROJECT)], True)


def test_practical_hypothetical_and_technical_document_statements_remain_valid():
    value = InterviewDraft(
        paragraphs=[
            "I would clarify ownership and interface constraints, validate the field mappings, "
            "and test a representative exchange before extending the scope. "
            "The API documentation does not specify a retry policy, so I would confirm that "
            "constraint before choosing how to handle failures."
        ]
    )
    result = interview.validate(value, [], False)
    assert "I would" in result.answer and not result.memory_cues
    assert interview.spoken_issue("I documented project details and improved the runbook.") is None
    assert interview.spoken_issue("I found the API response doesn't specify a timeout.") is None


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_interview_schema_guidance_and_prompt_do_not_encourage_history_padding(mode):
    model = InterviewGlanceDraft if mode == "glance" else InterviewDraft
    schema = model.model_json_schema()["properties"]
    if mode == "glance":
        assert "speakable" in schema["talking_points"]["description"]
        assert "Private, not spoken" in schema["memory_cues"]["description"]
    else:
        assert set(schema) == {"paragraphs", "evidence_ids"}
        assert schema["paragraphs"]["maxItems"] == 2
    instructions = interview.system(mode == "glance")
    assert "clarify a general approach" not in instructions
    assert "clearly conditional general reasoning" not in instructions
    assert "Aim for 65-110 words" not in instructions
    assert "Source co-location is not project attribution" in instructions
    assert (
        "Do not fill missing history with hypothetical troubleshooting" in instructions
        if mode == "glance"
        else "Do not substitute hypothetical troubleshooting" in instructions
    )


def test_short_confirmed_interview_answer_does_not_require_filler_or_change_other_modes():
    from app.cues.prompt import validate_draft

    value = InterviewDraft(paragraphs=[OPENING], evidence_ids=["E1"])
    assert 12 <= len(OPENING.split()) < 20
    assert interview.validate(value, [evidence(PROJECT)], False).answer == OPENING
    with pytest.raises(ValueError, match="Invalid spoken length"):
        validate_draft(Draft(paragraphs=[OPENING], evidence_ids=["E1"]), [evidence(PROJECT)])


@pytest.mark.parametrize("mode", ["glance"])
def test_stream_ready_contains_only_clean_speech_and_unique_private_reminders(
    indexed_preparation, mode
):
    client, _, _, _, token, _ = indexed_preparation
    calls = []

    class Provider:
        async def stream(self, system, user, response_model=Draft):
            data = json.loads(user)
            calls.append(data)
            source = next(e for e in data["document_evidence"] if "HubSpot" in e["text"])
            if len(calls) == 1:
                points = [MISPLACED, POINTS[0], POINTS[1]]
            elif mode == "glance":
                points = [
                    "I connected HubSpot and Salesforce through Zapier.",
                    "My focus was keeping lead information aligned.",
                    "The work synchronized information between the two platforms.",
                ]
            else:
                points = []
            yield response_model(
                paragraphs=[OPENING],
                talking_points=points,
                evidence_ids=[source["id"]],
                memory_cues=[REMINDER, REMINDER],
            ).model_dump_json()

    client.app.dependency_overrides[get_provider] = Provider
    result = client.post(
        "/api/cues/generate",
        json={
            **request(mode).model_dump(),
            "preparation_token": token,
        },
        headers={"Authorization": "Bearer " + "0" * 43, "Accept": "application/x-ndjson"},
    )
    assert result.status_code == 200
    events = [json.loads(line) for line in result.text.splitlines()]
    assert len(calls) == 2 and calls[0] == calls[1]
    assert events[-1]["type"] == "ready"
    assert events[-1]["result"]["memory_cues"] == [REMINDER]
    assert events[-1]["result"]["answer"].startswith(OPENING)
    assert events[-1]["result"]["grounding"] == "document_supported"
    assert all(MISPLACED not in e.get("answer", "") for e in events)
    assert REMINDER not in events[-1]["result"]["answer"]
    assert sum(e["type"] == "ready" for e in events) == 1
