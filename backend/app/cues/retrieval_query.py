"""Local query expansion for broad interview profiles, never scope expansion."""

import re

from app.cues.domain import CueInput
from app.cues.relevance import single_example

INTRODUCTION = re.compile(
    r"(?:(?:please|can you|could you|would you) )?"
    r"(?:tell (?:me|us) (?:a (?:little|bit) )?about yourself|introduce yourself|"
    r"(?:walk|take) (?:me|us) through your (?:resume|cv|background|career)|"
    r"give (?:me|us) (?:a |an )?(?:brief )?overview of your (?:background|career|experience))"
)
SUITABILITY = re.compile(
    r"(?:why should (?:we|i) hire you\b|"
    r"what (?:are your|skills|strengths|qualifications)\b.*"
    r"(?:strengths|qualifications|bring|offer|suitable|fit)|"
    r"what makes you\b.*(?:suitable|fit|qualified)|"
    r"why (?:are|would) you\b.*(?:suitable|fit|qualified))"
)
PROFILE_TERMS = (
    "professional summary profile background career employment skills qualifications education"
)


def interview_introduction(payload: CueInput) -> bool:
    scope = payload._preparation
    normalized = " ".join(re.findall(r"[^\W_]+", payload.question.casefold()))
    return bool(
        scope
        and scope.purpose == "job_interview"
        and re.search(r"\b(?:" + INTRODUCTION.pattern + r")\b", normalized)
    )


def retrieval_query(payload: CueInput) -> str:
    # Preserve the existing bounded follow-up topic query for other requests.
    previous = " ".join(turn.text for turn in payload.context)[-1200:]
    # A standalone request for one example should not retrieve an unrelated earlier topic.
    if single_example(payload.question) and not re.search(
        r"\b(this|that|it)\b", payload.question, re.I
    ):
        previous = ""
    query = payload.question + " " + previous
    scope = payload._preparation
    normalized = " ".join(re.findall(r"[^\W_]+", payload.question.casefold()))
    if interview_introduction(payload):
        # The objective provides topic terms, not evidence or asserted personal facts.
        query += " " + scope.objective + " " + PROFILE_TERMS
    elif scope and scope.purpose == "job_interview" and SUITABILITY.match(normalized):
        # Search candidate qualifications alongside the role terms already in the question.
        # Repeating the objective can crowd personal evidence out with job-description hits.
        query += " " + PROFILE_TERMS
    return query
