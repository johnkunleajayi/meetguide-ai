"""Representative synthetic projects, never the user's résumé or real provider calls."""

import asyncio
import json
from uuid import uuid4

import pytest
from test_cues import cue_api as cue_api
from test_cues import payload

from app.cues.domain import Draft, Evidence, GlanceDraft
from app.cues.prompt import user_prompt
from app.cues.relevance import focus_for
from app.cues.retrieval_query import retrieval_query
from app.cues.service import generate_cue

QUESTION = (
    "Can you walk me through a Salesforce integration project you have worked on, "
    "what challenges you faced, and how you handled them?"
)
SOURCE = (
    "Summit — I implemented a HubSpot–Salesforce integration using Zapier.\n"
    "This integration's challenge was mismatched lifecycle statuses.\n"
    "I handled this integration by agreeing field mappings and testing webhooks.\n"
    "At Summit I also developed reporting for 100,000+ opportunities.\n"
    "I have no direct Salesforce-to-Jira integration experience."
)
OPENING = (
    "At Summit, I worked on a HubSpot–Salesforce integration using Zapier "
    "to synchronize customer information."
)
POINTS = [
    "Project: HubSpot–Salesforce synchronization through Zapier.",
    "Challenge: mismatched lifecycle statuses between systems.",
    "Response: agreed field mappings and tested webhooks.",
]


def evidence(text=SOURCE, identity="E1"):
    return Evidence(
        id=identity, document_id=uuid4(), chunk_id=uuid4(), text=text, context_role="resume"
    )


def good(mode):
    if mode == "glance":
        return GlanceDraft(paragraphs=[OPENING], talking_points=POINTS, evidence_ids=["E1"])
    return Draft(
        paragraphs=[
            OPENING,
            "The challenge was mismatched lifecycle statuses between systems. "
            "I handled this integration by agreeing field mappings and testing webhooks.",
        ],
        evidence_ids=["E1"],
    )


def test_exact_question_guidance_preserves_all_original_evidence_and_checks_clear_drift():
    item = evidence()
    request = payload(question=QUESTION)
    plan = focus_for(request, [item])
    selected = plan.evidence[0]
    assert "HubSpot–Salesforce" in selected.text and "Zapier" in selected.text
    assert "mismatched lifecycle" in selected.text and "testing webhooks" in selected.text
    assert selected.text == item.text
    assert selected.document_id == item.document_id and selected.chunk_id == item.chunk_id
    assert len(plan.metadata["requested_components"]) == 3
    assert plan.issue("I developed reporting for 100,000+ opportunities.") == "Off-topic evidence"
    assert plan.issue("I haven't worked on Salesforce-to-Jira integration.")
    assert plan.issue(OPENING) is None
    data = json.loads(user_prompt(request, [item]))
    assert data["question"] == QUESTION
    assert data["document_evidence"][0]["text"] == item.text


@pytest.mark.parametrize("mode", ["glance", "detailed"])
@pytest.mark.parametrize("drift", ["report", "disclaimer"])
def test_service_rejects_grounded_but_irrelevant_output_then_regenerates(mode, drift):
    calls, events = [], []
    request = payload(question=QUESTION, assistance_mode=mode)
    valid = good(mode)
    bad = good(mode)
    text = (
        "I developed reporting for 100,000+ opportunities."
        if drift == "report"
        else "I haven't worked on Salesforce-to-Jira integration."
    )
    if mode == "glance":
        bad.talking_points[1] = text
    else:
        bad.paragraphs[1] += " " + text

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            data = json.loads(user)
            calls.append(data)
            assert data["document_evidence"][0]["text"] == SOURCE
            yield (bad if len(calls) == 1 else valid).model_dump_json()

    async def emit(event):
        events.append(event)

    result = asyncio.run(generate_cue(Fake(), request, [evidence()], emit))
    assert len(calls) == 2
    assert any(e["type"] == "reset" for e in events)
    assert "HubSpot–Salesforce" in result.answer
    assert "100,000" not in result.answer and "Jira" not in result.answer
    assert all(
        "100,000" not in e.get("answer", "") and "Jira" not in e.get("answer", "") for e in events
    )
    if mode == "glance":
        assert result.answer.count("• ") == 3


def test_relevance_rules_are_not_vendor_specific_and_allow_requested_comparisons():
    request = payload(
        question=(
            "Describe an Orion inventory integration project you worked on "
            "and how you handled problems."
        )
    )
    context = [
        evidence("Summit — I built revenue reports for 100,000 opportunities."),
        evidence(
            "Orion — I built an inventory integration between Ledger and Warehouse.\n"
            "This project faced inconsistent stock identifiers.\n"
            "I handled this project by validating identifier mappings.",
            "E2",
        ),
    ]
    plan = focus_for(request, context)
    assert plan.evidence == context
    assert plan.metadata["selected_evidence_ids"] == ["E1", "E2"]
    compared = payload(
        question="Compare two integration projects you worked on and their challenges."
    )
    assert len(focus_for(compared, context).evidence) == 2
    assert focus_for(compared, context).issue("I processed 100,000 opportunities.") is None


def test_requested_technology_and_honest_missing_experience_remain_allowed():
    request = payload(question="Have you worked on a salesforce-to-jira integration?")
    plan = focus_for(request, [evidence()])
    assert plan.issue("I haven't worked on Salesforce-to-Jira integration.") is None
    selected = focus_for(
        payload(question="Describe a Jira integration project you worked on."),
        [
            evidence(),
            evidence("Orion — I implemented a Jira integration with an ERP system.", "E2"),
        ],
    )
    assert any("Jira" in item.text for item in selected.evidence)


def test_standalone_project_question_prioritizes_current_topic_not_previous_discussion():
    request = payload(
        question=QUESTION,
        context=[{"speaker": "them", "text": "Tell me about opportunity reporting."}],
    )
    assert "opportunity reporting" not in retrieval_query(request)
    followup = payload(
        question="What challenges did you face on that project?", context=request.context
    )
    assert "opportunity reporting" in retrieval_query(followup)


def test_missing_challenges_are_marked_as_gaps_not_fabricated():
    item = evidence("Summit — I implemented a HubSpot–Salesforce integration using Zapier.")
    plan = focus_for(payload(question=QUESTION), [item])
    assert "challenge" not in plan.evidence[0].text.casefold()
    assert "conditional" in plan.metadata["instruction"]


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_repeated_drift_is_bounded_and_logs_no_private_answer(mode, caplog):
    from app.cues.provider import ProviderUnavailable

    bad = good(mode)
    if mode == "glance":
        bad.talking_points[1] = "I developed reporting for 100,000+ opportunities."
    else:
        bad.paragraphs[1] += " I developed reporting for 100,000+ opportunities."
    calls, events = [], []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append(1)
            yield bad.model_dump_json()

    async def emit(event):
        events.append(event)

    with pytest.raises(ProviderUnavailable):
        asyncio.run(
            generate_cue(
                Fake(), payload(question=QUESTION, assistance_mode=mode), [evidence()], emit
            )
        )
    assert len(calls) == 2
    assert all(e["type"] != "ready" for e in events)
    assert "100,000" not in caplog.text and "HubSpot" not in caplog.text


def test_exact_project_topic_beats_loose_automation_alias_and_role_requirements():
    # Existing lexical retrieval aliases automation to integration; it is not
    # sufficient evidence that an unrelated reporting fact describes this project.
    report = evidence("I developed Salesforce automation for 100,000 opportunity reports.")
    project = evidence(SOURCE, "E2")
    requirements = evidence("The role requires Salesforce integration and project delivery.", "E3")
    requirements.context_role = "job_description"
    plan = focus_for(payload(question=QUESTION), [report, requirements, project])
    assert plan.evidence == [report, requirements, project]
    assert plan.metadata["personal_evidence_ids"] == ["E1", "E2"]
    data = json.loads(user_prompt(payload(question=QUESTION), plan.evidence))
    assert "HubSpot" in data["document_evidence"][2]["text"]


def test_conditional_technical_handling_is_not_misclassified_as_a_past_project_claim():
    context = [evidence(), evidence("At Orion I used REST APIs for another project.", "E2")]
    plan = focus_for(payload(question=QUESTION), context)
    assert (
        plan.issue(
            "I would inspect REST APIs as a possible approach, not a documented past action."
        )
        is None
    )
    assert plan.issue("At Orion I used REST APIs for another project.") == "Off-topic evidence"


def test_unsolicited_missing_technology_is_rejected_even_when_not_in_documents():
    plan = focus_for(
        payload(question=QUESTION),
        [evidence("Summit — I implemented a HubSpot–Salesforce integration using Zapier.")],
    )
    assert (
        plan.issue("I haven't worked on Salesforce-to-Jira integration.")
        == "Unsolicited experience disclaimer"
    )


def test_code_assist_does_not_inherit_conversation_focus_or_new_instructions():
    from app.cues.code_assist import SYSTEM_CODE

    request = payload(question=QUESTION, cue_kind="code")
    item = evidence()
    assert focus_for(request, [item]).evidence == [item]
    data = json.loads(user_prompt(request, [item]))
    assert data["document_evidence"][0]["text"] == SOURCE
    assert "answer_focus" not in data
    assert "RELEVANCE:" not in SYSTEM_CODE


@pytest.mark.parametrize("mode", ["glance", "detailed"])
@pytest.mark.parametrize(
    "source",
    [
        SOURCE + "\nData Quality — I documented data quality checks.",
        SOURCE.replace("Summit — I implemented", "Summit — Salesforce Consultant.\nI implemented"),
    ],
)
def test_grounded_paraphrase_and_employer_heading_complete_without_regeneration(mode, source):
    draft = good(mode)
    if mode == "glance":
        draft.talking_points[2] = "Response: agreed data mappings and tested webhooks."
    else:
        draft.paragraphs[1] = (
            "The challenge was mismatched lifecycle statuses between systems. "
            "I handled this integration by agreeing data mappings and testing webhooks."
        )
    calls, events = [], []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            calls.append(json.loads(user))
            yield draft.model_dump_json()

    async def emit(event):
        events.append(event)

    result = asyncio.run(
        generate_cue(
            Fake(), payload(question=QUESTION, assistance_mode=mode), [evidence(source)], emit
        )
    )
    assert len(calls) == 1
    assert not any(event["type"] == "reset" for event in events)
    assert "HubSpot" in result.answer and "data mappings" in result.answer
    if mode == "glance":
        assert result.answer.count("• ") == 3


def test_shared_technical_words_and_numeric_protocol_are_not_off_topic_claims():
    plan = focus_for(
        payload(question=QUESTION),
        [
            evidence(
                SOURCE + "\nData Mapping and Integration Quality.\n"
                "I built a separate report for 200 customer accounts."
            )
        ],
    )
    assert plan.issue("I handled data mapping and integration testing.") is None
    assert plan.issue("I would check HTTP 200 responses during integration testing.") is None


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_same_selected_chunk_can_corroborate_legitimate_supporting_context(mode):
    source = SOURCE + "\nFor this work I used REST APIs and JSON for data exchange."
    draft = good(mode)
    if mode == "glance":
        draft.talking_points[2] = "Response: used REST APIs and JSON for data exchange."
    else:
        draft.paragraphs[1] += " I used REST APIs and JSON for data exchange."
    calls = []

    class Fake:
        async def generate(self, system, user, **kwargs):
            calls.append(json.loads(user))
            return draft

    result = asyncio.run(
        generate_cue(Fake(), payload(question=QUESTION, assistance_mode=mode), [evidence(source)])
    )
    assert len(calls) == 1 and "REST APIs" in result.answer
    assert calls[0]["document_evidence"][0]["text"] == source
    assert [item["id"] for item in calls[0]["document_evidence"]] == ["E1"]


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_exact_question_stream_reaches_ready_first_attempt(cue_api, mode, caplog):
    from types import SimpleNamespace

    from app.cues.api import get_provider

    client, _, repository, _ = cue_api
    original_rows = repository.scoped_rows

    def rows(owner, documents):
        return [
            (
                doc,
                SimpleNamespace(
                    id=chunk.id,
                    position=0,
                    text=SOURCE.replace(
                        "Summit \u2014 I implemented",
                        "Summit \u2014 Salesforce Consultant.\nI implemented",
                    ),
                ),
            )
            for doc, chunk in original_rows(owner, documents)
        ]

    repository.scoped_rows = rows
    calls = []

    class Fake:
        async def stream(self, system, user, **kwargs):
            calls.append(json.loads(user))
            raw = good(mode).model_dump_json()
            for start in range(0, len(raw), 29):
                yield raw[start : start + 29]

    client.app.dependency_overrides[get_provider] = Fake
    response = client.post(
        "/api/cues/generate",
        json={
            **payload(question=QUESTION, assistance_mode=mode).model_dump(),
            "preparation_token": client.preparation_token,
        },
        headers={"Authorization": "Bearer " + "a" * 43, "Accept": "application/x-ndjson"},
    )
    events = [json.loads(line) for line in response.text.splitlines()]
    assert response.status_code == 200
    assert events[-1]["type"] == "ready"
    assert events[-1]["result"]["grounding"] == "document_supported"
    assert len(calls) == 1 and all(event["type"] != "reset" for event in events)
    assert any(event["type"] == "partial" for event in events)
    assert "HubSpot" not in caplog.text and "Summit" not in caplog.text
    if mode == "glance":
        assert events[-1]["result"]["answer"].count("• ") == 3


def test_factual_grounding_still_rejects_invented_technology_and_employer():
    from app.cues.prompt import validate_draft

    for claim in [
        "I worked at FictionalEmployer and delivered this integration.",
        "I used Kubernetes to build this integration.",
    ]:
        draft = good("detailed")
        draft.paragraphs[1] += " " + claim
        plan = focus_for(payload(question=QUESTION), [evidence()])
        with pytest.raises(ValueError, match="Unsupported"):
            validate_draft(draft, plan.grounding_evidence)


def test_ambiguous_supporting_quantity_is_not_proof_of_a_separate_achievement():
    plan = focus_for(
        payload(question=QUESTION),
        [evidence(SOURCE + "\nI synchronized 200 customer accounts through the connector.")],
    )
    assert plan.issue("I synchronized 200 customer accounts through the connector.") is None
