"""Glance format and grounding use fictional evidence and fake providers only."""

import asyncio

import pytest
from pydantic import ValidationError
from test_cues import draft, evidence, payload

from app.cues.domain import Draft, GlanceDraft
from app.cues.prompt import SYSTEM_GLANCE, validate_glance
from app.cues.provider import ProviderUnavailable
from app.cues.service import generate_cue


def glance():
    return GlanceDraft(
        paragraphs=[
            "I would start with the customer's priorities, then compare practical options "
            "against their constraints."
        ],
        talking_points=[
            "I'd map interfaces, ownership and data volumes.",
            "I'd compare security, cost and support needs.",
            "I'd validate the design in a pilot.",
        ],
    )


@pytest.mark.parametrize("count", [0, 1, 2, 4, 5])
def test_exactly_three_points_required(count):
    data = glance().model_dump()
    data["talking_points"] = ["I'd map interfaces and data ownership."] * count
    with pytest.raises(ValidationError):
        GlanceDraft.model_validate(data)


def test_one_natural_opening_and_compact_points():
    result = validate_glance(glance(), [])
    assert result.answer.count("• ") == 3
    assert len(glance().paragraphs[0].split()) in range(12, 26)
    assert all(4 <= len(p.split()) <= 10 for p in glance().talking_points)
    wrong = glance()
    wrong.paragraphs = ["I would clarify the outcome. I would then explore the options."]
    with pytest.raises(ValueError, match="Invalid glance format"):
        validate_glance(wrong, [])
    assert "EXACTLY THREE" in SYSTEM_GLANCE


def test_personal_grounding_is_not_bypassed():
    value = glance()
    value.talking_points[0] = "I developed Salesforce integrations with external APIs."
    with pytest.raises(ValueError, match="Personal history without evidence"):
        validate_glance(value, [])
    item = evidence("Developed Salesforce integrations with external APIs.")
    value.evidence_ids = [item.id]
    assert validate_glance(value, [item]).grounding == "document_supported"
    value.talking_points[0] = "I worked at InventedCorp and delivered 50 projects."
    with pytest.raises(ValueError):
        validate_glance(value, [item])


def test_service_chooses_strict_glance_schema_and_preserves_streaming():
    events, calls = [], []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append((system, response_model, user))
            raw = glance().model_dump_json()
            yield raw[: raw.index('"talking_points"')]
            assert events and events[0]["type"] == "partial"
            yield raw[raw.index('"talking_points"') :]

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(Fake(), payload(assistance_mode="glance"), [], emit))
    assert calls[0][1] is GlanceDraft
    assert result.answer.count("• ") == 3
    assert len(calls) == 1


def test_detailed_legacy_requests_keep_current_format():
    class Fake:
        async def generate(self, system, user):
            assert "GLANCE MODE overrides" not in system
            return draft()

    request = payload()
    assert request.assistance_mode == "detailed"
    assert asyncio.run(generate_cue(Fake(), request, [])).answer == "\n\n".join(draft().paragraphs)


def test_malformed_glance_output_fails_safely():
    class Fake:
        async def stream(self, system, user, response_model):
            yield (
                '{"paragraphs":["I would start by clarifying the goal."],'
                '"talking_points":[],"evidence_ids":[]}'
            )

    with pytest.raises(ProviderUnavailable):
        asyncio.run(
            generate_cue(Fake(), payload(assistance_mode="glance"), [], lambda e: asyncio.sleep(0))
        )


def test_openai_stream_uses_strict_glance_contract_and_same_model(settings):
    import json

    import httpx
    from pydantic import SecretStr
    from test_openai_cues import Stream, frames

    from app.cues.openai import OpenAIProvider

    settings.openai_api_key = SecretStr("fake-glance-test-key")
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        schema = body["text"]["format"]["schema"]
        assert body["model"] == settings.openai_live_cue_model
        assert body["stream"] and body["store"] is False
        assert schema["properties"]["paragraphs"]["maxItems"] == 1
        assert schema["properties"]["talking_points"]["minItems"] == 3
        assert schema["properties"]["talking_points"]["maxItems"] == 3
        return httpx.Response(200, stream=Stream(frames(glance())))

    events = []

    async def emit(event):
        events.append(event)

    result = asyncio.run(
        generate_cue(
            OpenAIProvider(settings, httpx.MockTransport(handler)),
            payload(assistance_mode="glance"),
            [],
            emit,
        )
    )
    assert len(requests) == 1
    assert result.answer.count("• ") == 3
    assert events[0]["type"] == "partial"


def test_code_assist_keeps_technical_format_in_a_glance_session():
    from test_code_assist import CODE, answer, code_input

    from app.cues.domain import CodeDraft

    class Fake:
        async def generate(self, system, user, response_model):
            assert response_model is CodeDraft
            assert "GLANCE MODE overrides" not in system
            return answer()

    result = asyncio.run(generate_cue(Fake(), code_input(assistance_mode="glance"), []))
    assert result.code_assist.code == CODE
    assert result.code_assist.language == "Python"
