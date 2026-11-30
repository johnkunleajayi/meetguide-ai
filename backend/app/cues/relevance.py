"""Conservative question focus, not a paraphrase/semantic-equivalence validator.

Retrieval owns the bounded evidence set. Relevance supplies advisory request
structure and only high-confidence drift checks; it never rewrites source evidence.
No vendor, employer, product or user-specific filtering lists are used.
"""

import re
from dataclasses import dataclass, field

from app.context.retrieval import tokens
from app.cues.domain import CueInput, Evidence

REQUEST_WORDS = set(
    "can could would will you me us walk take through tell describe explain give about "
    "project example implementation incident worked work have has had what which how why "
    "challenge challenges faced face handled handle did done them this that it please "
    "specific time approach solution experience your encountered overcome resolved deal".split()
)
NEGATIVE_EXPERIENCE = re.compile(
    r"\b(?:i|we)\s+(?:haven['’]t|have not|never|don['’]t have|have no)|"
    r"\b(?:no|without)\s+(?:direct\s+|hands.on\s+)?experience|"
    r"\b(?:can['’]t|cannot) point to a confirmed example",
    re.I,
)
COMPARISON = re.compile(
    r"\b(?:compare|contrast|versus)\b|"
    r"\b(?:multiple|several|two|three)\s+(?:\w+\s+){0,2}(?:projects|examples|experiences)\b",
    re.I,
)


def single_example(question: str) -> bool:
    return bool(
        re.search(r"\b(project|example|implementation|incident)\b", question, re.I)
        and re.search(
            r"\b(worked|experience|faced|handled|built|delivered|example|walk|describe)\b",
            question,
            re.I,
        )
        and not COMPARISON.search(question)
    )


def names(text: str) -> set[str]:
    """Dynamic named anchors; ignore ordinary capitalized sentence-initial verbs."""
    result = set()
    for match in re.finditer(r"\b[A-Z][A-Za-z0-9]+\b", text):
        word = match.group()
        prefix = text[: match.start()].rstrip()
        internal_case = bool(re.search(r"[a-z][A-Z]", word)) or word.isupper()
        heading = bool(re.match(r"\s*[—–|:]", text[match.end() :]))
        if (prefix and prefix[-1] not in ".!?\n") or internal_case or heading:
            if word.casefold() not in {"i", "we", "my", "our", "the", "and", "for", "at", "but"}:
                result.add(word.casefold())
    return result


def numbers(text: str) -> set[str]:
    return {m.replace(",", "").rstrip("+%") for m in re.findall(r"\b\d[\d,]{2,}[+%]?", text)}


def quantity_objects(text: str) -> set[str]:
    """Conservative quantified factual objects; ignore acronym status codes."""
    result = set()
    for match in re.finditer(r"\b\d[\d,]{2,}[+%]?\s+([a-z][a-z-]+)\b", text):
        prefix = text[: match.start()].rstrip().split()
        if prefix and prefix[-1].isupper():
            continue
        result.add(match.group(1).casefold().rstrip("s"))
    return result


def components(question):
    result = ["project / relevant experience"]
    if re.search(r"\b(challenges?|difficulties|obstacles?|problems?)\b", question, re.I):
        result.append("challenges actually documented for that project")
    if re.search(r"\b(handled|solved|resolved|addressed|overcame|did you do)\b", question, re.I):
        result.append("how the challenges were handled; conditional approach if undocumented")
    if re.search(r"\b(results?|outcomes?|impact)\b", question, re.I):
        result.append("documented outcome / impact, without invented metrics")
    return result


@dataclass
class Focus:
    evidence: list[Evidence]
    metadata: dict
    excluded_numbers: set[str]
    requested_terms: set[str]
    question: str
    discarded_passages: list[str] = field(default_factory=list)
    grounding_evidence: list[Evidence] = field(default_factory=list)

    def issue(self, answer: str) -> str | None:
        rejection = self.rejection(answer)
        return rejection[0] if rejection else None

    def rejection(self, answer: str) -> tuple[str, str] | None:
        # A capitalized source word is not proof of a distinct employer/project.
        # Reject explicit excluded relationships, not ordinary technical vocabulary.
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer):
            conditional = bool(re.search(r"\b(?:would|could|might)\b|\bI['’]d\b", sentence, re.I))
            if conditional:
                continue
            if self.metadata and re.search(
                r"\b(?:another|separate|unrelated) project\b", sentence, re.I
            ):
                return "Off-topic evidence", "explicit_separate_project"
            for passage in self.discarded_passages:
                # A number alone can be a protocol status/version, not an achievement.
                # Require the excluded quantity AND its factual object to match.
                shared_numbers = self.excluded_numbers & numbers(passage) & numbers(sentence)
                separate_fact = bool(
                    re.search(r"\b(?:also|another|separate|unrelated|elsewhere)\b", passage, re.I)
                )
                if (
                    shared_numbers
                    and separate_fact
                    and quantity_objects(passage) & quantity_objects(sentence)
                ):
                    return "Off-topic evidence", "unrelated_quantified_fact"
        # Missing personal experience is relevant only to an actually requested topic.
        if not re.search(r"\b(gaps|limitations|missing|lack|haven.t|not)\b", self.question, re.I):
            for sentence in re.split(r"(?<=[.!?])\s+", answer):
                if NEGATIVE_EXPERIENCE.search(sentence):
                    if names(sentence) - self.requested_terms:
                        return "Unsolicited experience disclaimer", "unsolicited_missing_experience"
        return None


def focus_for(payload: CueInput, evidence: list[Evidence]) -> Focus:
    requested = set(re.findall(r"[^\W_]+", payload.question.casefold()))
    if re.search(r"\b(this|that|it)\b", payload.question, re.I):
        requested |= names(" ".join(turn.text for turn in payload.context[-2:]))
    focus = Focus(evidence, {}, set(), requested, payload.question)
    if payload.cue_kind == "code" or not single_example(payload.question) or not evidence:
        return focus
    topic = set(tokens(payload.question)) - REQUEST_WORDS
    if not topic:
        return focus
    # Do not pick a sentence using aliased lexical scores: automation/Flows can
    # outrank a synchronization fact split over PDF lines. Preserve all original
    # retrieved chunks (already limited to three, selected/owned documents only).
    focus.grounding_evidence = evidence
    passages = [
        part.strip()
        for item in evidence
        for part in re.split(r"\n+|;\s+|(?<=[.!?])\s+(?=[A-Z])", item.text)
        if part.strip()
    ]
    # Only explicitly separate quantified facts with no request-topic overlap
    # qualify for this conservative guard. Ambiguous supporting facts remain.
    focus.discarded_passages = [
        part
        for part in passages
        if re.search(r"\b(?:also|another|separate|unrelated|elsewhere)\b", part, re.I)
        and numbers(part)
        and not (topic & set(tokens(part)))
    ]
    focus.excluded_numbers = numbers(" ".join(focus.discarded_passages)) - numbers(payload.question)
    focus.metadata = {
        "scope": "one grounded project / example",
        "requested_components": components(payload.question),
        "selected_evidence_ids": [item.id for item in evidence],
        "personal_evidence_ids": [
            item.id for item in evidence if item.context_role != "job_description"
        ],
        "instruction": (
            "Choose the supported example from the supplied evidence. Do not combine separate "
            "projects. Missing challenge or outcome detail does not mean the project is absent; "
            "use a brief conditional approach for undocumented details, never a past fact."
        ),
    }
    return focus
