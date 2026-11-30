"""Sanitized PDF-style structure; real upload/extraction/chunking/BM25, fake generation.

Matches the inspected preparation's six resume chunks and five requirement chunks.
No personal document text, database credentials or real provider calls are used.
"""

import json
from uuid import UUID

import pytest
from test_context import ORIGIN, upload
from test_context import library as library

from app.cues.api import get_provider
from app.cues.domain import CueInput, Draft
from app.cues.grounding import grounding_issue
from app.cues.prompt import user_prompt
from app.cues.relevance import focus_for
from app.cues.service import retrieve_evidence
from app.preparations.domain import PreparationView
from app.preparations.snapshot import freeze, resolve

QUESTION = (
    "Can you walk me through a Salesforce integration project you have worked on, "
    "what challenges you faced, and how you handled them?"
)


def block(text, size=850):
    return text + " " + ("Routine documentation and collaboration. " * 30)[: size - len(text)]


@pytest.fixture
def indexed_preparation(library):
    client, repo, _, users = library
    # One project chunk contains many PDF lines, generic automation and a real
    # cross-system synchronization fact. Sentence-level alias matching lost it.
    project = "\n".join(
        [
            "Workflow automation using Zapier.",
            "Configuration responsibilities.",
            "Record administration.",
            "Customer documentation.",
            "Team collaboration.",
            "Salesforce Consultant.",
            "Application support.",
            (
                "Built record-triggered and scheduled Flows in Salesforce "
                "to automate account engagement."
            ),
            "Prepared workflow documentation.",
            "Reviewed process configuration.",
            "Summit Professional Education",
            "Synchronized customer information between HubSpot and Salesforce using Zapier.",
            "Also built reporting for 100,000+ opportunities.",
        ]
    )
    resume = "\n\n".join(
        block(part)
        for part in [
            "Professional summary and qualifications.",
            project,
            "Supported customer case management and service processes.",
            "Training: explained application features to colleagues.",
            "Maintained reports and operational records.",
            "Education and professional development.",
        ]
    )
    requirements = "\n\n".join(
        block(part)
        for part in [
            (
                "Role requires Salesforce integration project experience "
                "and delivery of enterprise integrations."
            ),
            "Responsibilities include Salesforce integration design and implementation projects.",
            "The candidate should understand Salesforce security and customer requirements.",
            "Required skills include architecture and communication.",
            "Responsibilities include stakeholder workshops and technical presentations.",
        ]
    )
    resume_response = upload(client, resume.encode(), "fictional-resume.txt")
    jd_response = upload(client, requirements.encode(), "fictional-requirements.txt")
    assert resume_response.status_code == jd_response.status_code == 201
    resume_id, jd_id = resume_response.json()["id"], jd_response.json()["id"]
    result = client.post(
        "/api/preparations",
        headers=ORIGIN,
        json={
            "purpose": "job_interview",
            "objective": "Fictional platform consultant interview",
            "documents": [
                {"document_id": resume_id, "context_role": "resume"},
                {"document_id": jd_id, "context_role": "job_description"},
            ],
        },
    )
    assert result.status_code == 201
    view = PreparationView.model_validate(result.json())
    token = freeze(client.app, users[0].id, view)
    snapshot = resolve(client.app, users[0].id, token)
    rows = repo.scoped_rows(users[0].id, [UUID(resume_id), UUID(jd_id)])
    assert sum(doc.id == UUID(resume_id) for doc, _ in rows) == 6
    assert sum(doc.id == UUID(jd_id) for doc, _ in rows) == 5
    return client, repo, users[0], snapshot, token, UUID(resume_id)


@pytest.mark.parametrize("mode", ["glance", "detailed"])
def test_indexed_resume_reaches_prompt_and_streaming_ready_without_losing_project(
    indexed_preparation, mode, caplog
):
    client, repo, user, snapshot, token, resume_id = indexed_preparation
    request = CueInput(
        type="question",
        speaker="them",
        finalized=True,
        confidence=0.99,
        question=QUESTION,
        context=[],
        assistance_mode=mode,
    )
    request._preparation = snapshot
    evidence = retrieve_evidence(repo, user.id, request)
    project = next(e for e in evidence if "HubSpot" in e.text)
    assert project.document_id == resume_id and project.context_role == "resume"
    assert "Flows" in project.text and "Zapier" in project.text
    plan = focus_for(request, evidence)
    assert plan.evidence == evidence
    prompt = json.loads(user_prompt(request, evidence))
    assert (
        next(e for e in prompt["document_evidence"] if e["id"] == project.id)["text"]
        == project.text
    )
    if mode == "glance":
        assert project.id in prompt["answer_focus"]["personal_evidence_ids"]
        assert all(
            e.id not in prompt["answer_focus"]["personal_evidence_ids"]
            for e in evidence
            if e.context_role == "job_description"
        )
    else:
        assert "answer_focus" not in prompt
    calls = []

    class Fake:
        async def stream(self, system, user, response_model=Draft):
            data = json.loads(user)
            calls.append(data)
            assert data["session_preparation"]["objective"] == snapshot.objective
            source = next(e for e in data["document_evidence"] if "HubSpot" in e["text"])
            assert source["context_role"] == "resume"
            if mode == "glance":
                assert "Missing challenge" in data["answer_focus"]["instruction"]
            else:
                assert "answer_focus" not in data
            opening = (
                "At Summit Professional Education, I worked on HubSpot–Salesforce "
                "synchronization through Zapier to connect customer information."
            )
            points = [
                "Project: synchronized customer information between HubSpot and Salesforce.",
                "For challenges, I'd confirm the actual issue first.",
                "I'd explain documented actions without inventing a resolution.",
            ]
            value = response_model(
                paragraphs=[opening],
                evidence_ids=[source["id"]],
                **({"talking_points": points} if mode == "glance" else {}),
            )
            raw = value.model_dump_json()
            for index in range(0, len(raw), 31):
                yield raw[index : index + 31]

    client.app.dependency_overrides[get_provider] = Fake
    response = client.post(
        "/api/cues/generate",
        json={
            **request.model_dump(),
            "preparation_token": token,
        },
        headers={"Authorization": "Bearer " + "0" * 43, "Accept": "application/x-ndjson"},
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]["type"] == "ready"
    assert len(calls) == 1 and not any(e["type"] == "reset" for e in events)
    assert any(e["type"] == "partial" for e in events)
    answer = events[-1]["result"]["answer"]
    assert "HubSpot" in answer and "Zapier" in answer
    assert "100,000" not in answer and "Jira" not in answer
    assert "can't point" not in answer and "Flows" not in answer
    if mode == "glance":
        assert "I'd confirm" in answer and "I'd explain" in answer
    else:
        assert "I'd confirm" not in answer and "I'd explain" not in answer
        assert events[-1]["result"]["paragraph_only"] is True
        assert events[-1]["result"]["memory_cues"] == []
    assert "HubSpot" not in caplog.text and "Summit" not in caplog.text
    if mode == "glance":
        assert answer.count("• ") == 3


@pytest.mark.parametrize(
    "question,expected",
    [
        ("Tell me about an integration project you worked on.", "HubSpot"),
        ("How did you use Salesforce Flows for account engagement?", "Flows"),
        ("Describe your experience training colleagues.", "Training"),
        ("What enterprise integration skills does this role require?", "requires"),
    ],
)
def test_adjacent_questions_retain_relevant_sources(indexed_preparation, question, expected):
    _, repo, user, snapshot, _, _ = indexed_preparation
    request = CueInput(
        type="question",
        speaker="them",
        finalized=True,
        confidence=0.99,
        question=question,
        context=[],
    )
    request._preparation = snapshot
    evidence = retrieve_evidence(repo, user.id, request)
    plan = focus_for(request, evidence)
    assert plan.evidence == evidence
    assert any(expected.casefold() in e.text.casefold() for e in plan.evidence)


def test_job_requirements_are_not_personal_history_evidence():
    from test_cue_relevance import evidence

    requirement = evidence("The role requires HubSpot and Salesforce integration expertise.")
    requirement.context_role = "job_description"
    resume = evidence("I supported customer case management.", "E2")
    claim = "I implemented HubSpot and Salesforce integrations."
    assert grounding_issue(claim, [requirement]) == "Personal history without evidence"
    assert grounding_issue(claim, [requirement, resume]) == "Unsupported technology"
    assert grounding_issue("I would assess the integration requirements.", [requirement]) is None
