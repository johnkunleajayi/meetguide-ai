"""Paragraph-only interview Detailed Guidance; fixtures and fake streams only."""

import asyncio
import json

import pytest
from pydantic import ValidationError
from test_context import library as library
from test_cue_evidence_flow import indexed_preparation as indexed_preparation
from test_cue_relevance import evidence
from test_interview_answers import OPENING, PROJECT, REMINDER, request

from app.cues import interview
from app.cues.api import get_provider
from app.cues.domain import Draft, InterviewDraft, InterviewGlanceDraft
from app.cues.service import generate_cue


def test_detailed_schema_requests_only_paragraphs_and_source_ids():
    schema = InterviewDraft.model_json_schema()
    assert set(schema["properties"]) == {"paragraphs", "evidence_ids"}
    assert schema["properties"]["paragraphs"]["minItems"] == 1
    assert schema["properties"]["paragraphs"]["maxItems"] == 2
    assert schema["additionalProperties"] is False
    instructions = interview.system(False)
    assert "one coherent paragraph by default" in instructions
    assert "a second short paragraph only" in instructions
    assert "Return JSON with only paragraphs and evidence_ids" in instructions
    assert "memory_cues" not in instructions and "3-5" not in instructions


@pytest.mark.parametrize(
    "extra",
    [
        {"talking_points": ["I added another example."]},
        {"memory_cues": [REMINDER]},
        {"paragraphs": [OPENING, OPENING, OPENING]},
    ],
)
def test_detailed_does_not_silently_hide_generated_coaching_or_excess_paragraphs(extra):
    value = {"paragraphs": [OPENING], "evidence_ids": ["E1"], **extra}
    with pytest.raises(ValidationError):
        InterviewDraft.model_validate(value)


def test_empty_legacy_placeholders_are_compatible_but_not_requested():
    value = InterviewDraft.model_validate(
        {"paragraphs": [OPENING], "evidence_ids": ["E1"], "talking_points": [], "memory_cues": []}
    )
    assert set(value.model_dump()) == {"paragraphs", "evidence_ids"}


@pytest.mark.parametrize(
    "text",
    [
        "• I built an integration.",
        "1. I built an integration.",
        "# Project\nI built an integration.",
    ],
)
def test_list_or_heading_content_cannot_be_a_valid_spoken_paragraph(text):
    with pytest.raises(ValueError):
        interview.validate(InterviewDraft(paragraphs=[text]), [], False)


def test_two_paragraphs_support_a_substantial_documented_explanation():
    source = PROJECT + (
        " The challenge was inconsistent lead statuses. I agreed mappings and tested sample "
        "records with colleagues. The result was consistent lead information."
    )
    second = (
        "The challenge was inconsistent lead statuses, so I agreed the mappings and "
        "tested sample records with colleagues. The result was consistent lead information."
    )
    value = InterviewDraft(paragraphs=[OPENING, second], evidence_ids=["E1"])
    result = interview.validate(value, [evidence(source)], False)
    assert result.answer == OPENING + "\n\n" + second
    assert result.paragraph_only is True and result.memory_cues == []
    assert "•" not in result.answer


def test_flow_answer_does_not_need_another_employer_or_undocumented_impact():
    source = (
        "Summit Professional Education. Built record-triggered and scheduled Salesforce Flows "
        "to automate account engagement and reduce repetitive manual work. "
        "At ExampleWorks, configured separate lead-routing Flows."
    )
    answer = (
        "At Summit Professional Education, I used record-triggered and scheduled Salesforce "
        "Flows to automate account engagement and reduce repetitive manual work. "
        "My focus was making those processes more consistent with less manual intervention."
    )
    value = InterviewDraft(paragraphs=[answer], evidence_ids=["E1"])
    result = interview.validate(value, [evidence(source)], False)
    assert result.answer == answer and not result.memory_cues
    assert "ExampleWorks" not in result.answer and "%" not in result.answer


def test_paragraph_stream_is_visible_before_completion_and_matches_final_answer():
    async def run():
        partial, finish = asyncio.Event(), asyncio.Event()
        events, calls = [], []

        class Paused:
            async def stream(self, system, user, response_model=Draft):
                calls.append(json.loads(user))
                assert response_model is InterviewDraft
                value = response_model(paragraphs=[OPENING], evidence_ids=["E1"])
                raw = value.model_dump_json()
                cut = raw.index('"evidence_ids"')
                yield raw[:cut]
                await finish.wait()
                yield raw[cut:]

        async def emit(event):
            events.append(event)
            if event["type"] == "partial":
                partial.set()

        task = asyncio.create_task(generate_cue(Paused(), request(), [evidence(PROJECT)], emit))
        await asyncio.wait_for(partial.wait(), 1)
        assert not task.done()
        assert events[-1]["answer"] == OPENING
        finish.set()
        result = await task
        assert len(calls) == 1 and result.answer == OPENING
        assert result.paragraph_only and not result.memory_cues
        assert all("•" not in event.get("answer", "") for event in events)

    asyncio.run(run())


def test_detailed_preview_withholds_unexpected_coaching_and_stays_glance_compatible():
    raw = json.dumps(
        {"paragraphs": [OPENING], "talking_points": ["I used Zapier."], "evidence_ids": ["E1"]}
    )
    assert interview.preview(raw, [evidence(PROJECT)], glance=False) == ""
    assert "• I used Zapier." in interview.preview(raw, [evidence(PROJECT)], glance=True)


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_frozen_preparation_ready_uses_the_mode_specific_format(indexed_preparation, mode):
    client, _, _, _, token, _ = indexed_preparation
    calls = []

    class Provider:
        async def stream(self, system, user, response_model=Draft):
            calls.append(json.loads(user))
            project = next(e for e in calls[-1]["document_evidence"] if "HubSpot" in e["text"])
            assert project["context_role"] == "resume"
            fields = {"paragraphs": [OPENING], "evidence_ids": [project["id"]]}
            if mode == "glance":
                assert response_model is InterviewGlanceDraft
                fields.update(
                    talking_points=[
                        "I connected HubSpot and Salesforce through Zapier.",
                        "My focus was keeping lead information aligned.",
                        "The work synchronized information between both platforms.",
                    ],
                    memory_cues=[REMINDER],
                )
            else:
                assert response_model is InterviewDraft
            raw = response_model(**fields).model_dump_json()
            for start in range(0, len(raw), 25):
                yield raw[start : start + 25]

    client.app.dependency_overrides[get_provider] = Provider
    response = client.post(
        "/api/cues/generate",
        json={
            **request(mode).model_dump(),
            "preparation_token": token,
        },
        headers={"Authorization": "Bearer " + "0" * 43, "Accept": "application/x-ndjson"},
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]["type"] == "ready" and len(calls) == 1
    assert any(event["type"] == "partial" for event in events)
    result = events[-1]["result"]
    assert result["grounding"] == "document_supported"
    if mode == "detailed":
        assert result["answer"] == OPENING and result["paragraph_only"] is True
        assert result["memory_cues"] == []
        assert all("•" not in event.get("answer", "") for event in events)
    else:
        assert result["answer"].count("• ") == 3 and result["paragraph_only"] is False
        assert result["memory_cues"] == [REMINDER]


def test_openai_mock_uses_paragraph_only_schema_without_changing_provider(settings):
    import httpx
    from test_openai_cues import Stream, configure, frames

    from app.cues.openai import OpenAIProvider

    configure(settings)
    calls = []

    def handler(http_request):
        body = json.loads(http_request.content)
        calls.append(body)
        assert body["model"] == settings.openai_live_cue_model
        schema = body["text"]["format"]["schema"]
        assert set(schema["properties"]) == {"paragraphs", "evidence_ids"}
        return httpx.Response(
            200, stream=Stream(frames(InterviewDraft(paragraphs=[OPENING], evidence_ids=["E1"])))
        )

    async def emit(event):
        assert "•" not in event.get("answer", "")

    result = asyncio.run(
        generate_cue(
            OpenAIProvider(settings, httpx.MockTransport(handler)),
            request(),
            [evidence(PROJECT)],
            emit,
        )
    )
    assert len(calls) == 1 and result.answer == OPENING
    assert result.paragraph_only and result.memory_cues == []


@pytest.mark.parametrize(
    "text",
    [
        "I worked on the integration. • I mapped the fields and tested records.",
        "I worked on the integration. 1. I mapped the fields and tested records.",
    ],
)
def test_inline_lists_do_not_bypass_paragraph_only_validation_or_preview(text):
    value = InterviewDraft(paragraphs=[text])
    with pytest.raises(ValueError, match="Invalid interview format"):
        interview.validate(value, [], False)
    assert interview.preview(value.model_dump_json(), [], glance=False) == ""
