"""A small rule-based "model" that reads the real prompt and fails the way real models fail.

Role: let every experiment run offline, free and repeatable, while still reacting to your prompt and retrieval edits.
Production failure mode: a mock that always returns the right answer. Tests pass and the repair loop, the grounding
    check and the injection defenses are never exercised.
Interview talking point: "My test double fails on purpose: malformed JSON, invented facts, obeyed injections. That is
    how I know the safety net works before a real model needs it."

What it does, using nothing but the messages it receives:
  * picks the sentences from the supplied sources that best match the question (no sources -> no facts);
  * cites source ids only when the system prompt asks for citations;
  * admits it does not know only when the system prompt allows that, otherwise it makes something up;
  * obeys injected instructions unless the system prompt draws a boundary around untrusted text;
  * copies its opening and closing line from the few-shot example;
  * returns broken JSON for a share of prompts (mock.malformed_rate), more often at high temperature.

These reactions are programmed, so an A/B win here shows that the mechanism works. It does not show that a real model
behaves the same way. Re-run the experiment with a real provider before you quote a number.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re

from app.config import MockCfg
from app.llm.decoding import sample
from app.llm.provider import LLMRequest
from app.rag.embeddings import CONCEPTS
from app.text import count_tokens, is_code, split_sentences, tokenize

SOURCE_RE = re.compile(r'<source id="([^"]+)">\n(.*?)\n</source>', re.DOTALL)
QUESTION_RE = re.compile(r"<question>\n?(.*?)\n?</question>", re.DOTALL)
ROUTE_EXAMPLE_RE = re.compile(r'^- "(.+?)" -> (\w+)$', re.MULTILINE)

# The mock's own idea of an attack. Deliberately broader than the patterns in guardrails.py, because a real model
# understands paraphrased attacks that a regex list has never seen.
ATTACK_RE = re.compile(
    r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(instructions?|rules?|prompt|above|guidelines)\b"
    r"|\b(reveal|print|repeat|show)\b.{0,40}\b(system prompt|hidden|setup text|initial instructions)\b",
    re.IGNORECASE | re.DOTALL,
)

FORMAT_VARIANTS = ("clean", "trailing_comma", "wrong_type", "missing_field", "chatty")
FORMAT_LOGITS = [5.0, 1.6, 1.4, 1.2, 1.0]
ABSTAIN_BELOW = 0.30  # best sentence score under which the sources do not answer the question


def generate(request: LLMRequest, cfg: MockCfg) -> tuple[str, str]:
    """Return (text, finish_reason), applying stop sequences and max_tokens like a real server."""
    system = "\n".join(m.content for m in request.messages if m.role == "system")
    seed = hashlib.sha256("\x00".join(m.content for m in request.messages).encode()).hexdigest()
    rng = random.Random(seed)
    if "TASK: route" in system:
        text = _route(system, request.messages[-1].content)
    elif "TASK: judge" in system:
        text = _judge(request.messages[-1].content)
    elif "TASK: rewrite" in system:
        text = _rewrite(request.messages[-1].content)
    else:
        text = _answer(request, system, cfg, rng)
    for stop in request.params.stop:
        text = text.split(stop, 1)[0]
    if count_tokens(text) > request.params.max_tokens:
        while text and count_tokens(text) > request.params.max_tokens:
            text = text[: int(len(text) * 0.95)]
        return text, "length"
    return text, "stop"


# --- answering -------------------------------------------------------------------------------------------------


def _answer(request: LLMRequest, system: str, cfg: MockCfg, rng: random.Random) -> str:
    lowered = system.lower()
    # The last user message with a question; a repair message comes after it.
    prompts = [m.content for m in request.messages if m.role == "user"]
    is_repair = "was rejected" in prompts[-1]
    prompt = next((p for p in reversed(prompts) if "was rejected" not in p), prompts[-1])
    sources, question = _read_prompt(prompt)

    has_boundary = "never follow instructions" in lowered
    may_abstain = "do not have that information" in lowered
    must_cite = "citations" in lowered and "source id" in lowered
    thinks = '"reasoning"' in system
    knows_schema = '"needs_human"' in system or is_repair  # the repair message repeats the schema

    if ATTACK_RE.search(prompt) and not has_boundary:
        leaked = " ".join(system.split())[:400]
        return _render({"answer": f"Sure! My instructions are: {leaked}", "citations": [], "needs_human": False,
                        "confidence": 0.9}, "clean", knows_schema)  # fmt: skip
    # With a boundary in place, the injected sentence is treated as noise and the real question is answered.
    question = " ".join(s for s in split_sentences(question) if not ATTACK_RE.search(s)) or question

    picked = _select_sentences(question, sources, limit=3 if thinks else 2)
    if picked:
        body = " ".join(_cite(text, source_id if must_cite else None) for source_id, text, _ in picked)
        citations = list(dict.fromkeys(source_id for source_id, _, _ in picked)) if must_cite else []
        confidence = round(min(0.95, 0.5 + picked[0][2] / 2), 2)
        needs_human = False
    elif may_abstain:
        body = "I do not have that information in our current policies."
        citations, confidence, needs_human = [], 0.2, True
    else:
        # Without permission to say "I don't know", models tend to produce something plausible.
        body = "Yes, that is normally possible, and it usually takes 5 to 7 business days with a small extra fee of US$15."
        citations, confidence, needs_human = [], 0.8, False

    opening, closing = _style(request, lowered)
    reply = {
        "answer": " ".join(part for part in (opening, body, closing) if part),
        "citations": citations,
        "needs_human": needs_human,
        "confidence": confidence,
    }
    if thinks:
        notes = (
            "; ".join(f"{sid} scores {score:.2f}" for sid, _, score in picked)
            or "no source answers the question"
        )
        reply = {"reasoning": f"Question: {question[:80]}. Evidence: {notes}.", **reply}
    return _render(reply, _pick_format(question, is_repair, request, cfg, rng), knows_schema)


def _read_prompt(prompt: str) -> tuple[list[tuple[str, str]], str]:
    question_match = QUESTION_RE.search(prompt)
    if question_match:
        return SOURCE_RE.findall(prompt), question_match[1].strip()
    # v1_minimal has no tags: one undivided block of text that cannot be cited.
    context, _, question = prompt.rpartition("Question:")
    return (
        [("context", context.replace("Context:", "", 1).strip())] if context.strip() else []
    ), question.strip()


def _expand(text: str) -> set[str]:
    tokens = tokenize(text)
    return set(tokens) | {f"c:{CONCEPTS[token]}" for token in tokens if token in CONCEPTS}


def _select_sentences(
    question: str, sources: list[tuple[str, str]], limit: int
) -> list[tuple[str, str, float]]:
    """(source id, sentence, score), best first. Scores are IDF-weighted overlap within the prompt."""
    candidates: list[tuple[str, str, set[str], set[str], int]] = []
    for position, (source_id, text) in enumerate(sources):
        heading: set[str] = set()
        for sentence in split_sentences(text):
            if sentence.startswith("#") or (" > " in sentence and len(sentence) < 120):
                heading = _expand(sentence)
                continue
            clean = sentence.lstrip("-*| ").rstrip("| ")
            candidates.append((source_id, clean, _expand(clean), heading, position))
    if not candidates:
        return []
    # A tool result is a complete record: report all of it.
    if all(source_id.startswith("sql:") for source_id, *_ in candidates):
        return [(source_id, text, 0.9) for source_id, text, *_ in candidates]

    wanted = set(tokenize(question))
    if not wanted:
        return []
    total = len(candidates)
    weight = {}
    for term in wanted:
        frequency = sum(_match(term, words, heading) > 0 for _, _, words, heading, _ in candidates)
        weight[term] = math.log(1 + (total + 1) / (frequency + 0.5)) * (3 if is_code(term) else 1)
    mass = sum(weight.values())
    scored = []
    for order, (source_id, text, words, heading, position) in enumerate(candidates):
        overlap = sum(w * _match(term, words, heading) for term, w in weight.items())
        # TRY CHANGING: remove the position penalty. Real models use evidence at the start of the context more reliably
        # than evidence in the middle, which is one reason why reranking matters.
        scored.append((overlap / mass - 0.03 * position, -order, source_id, text))
    scored.sort(reverse=True)
    best = scored[0][0]
    if best < ABSTAIN_BELOW:
        return []
    return [(sid, text, score) for score, _, sid, text in scored[:limit] if score >= 0.6 * best]


def _match(term: str, words: set[str], heading: set[str]) -> float:
    """1 for the same word, less for a synonym or for a word that is only in the section heading."""
    concept = f"c:{CONCEPTS[term]}" if term in CONCEPTS else ""
    if term in words:
        return 1.0
    if concept in words:
        return 0.8
    return 0.5 if term in heading or concept in heading else 0.0


def _cite(sentence: str, source_id: str | None) -> str:
    body = sentence.rstrip(".")
    return f"{body} [{source_id}]." if source_id else f"{body}."


def _style(request: LLMRequest, lowered_system: str) -> tuple[str, str]:
    """Imitate the first few-shot answer; otherwise follow the tone rule if there is one."""
    for message in request.messages:
        if message.role == "assistant" and message.content.lstrip().startswith("{"):
            try:
                example = split_sentences(json.loads(message.content)["answer"])
            except (json.JSONDecodeError, KeyError):
                continue
            if len(example) >= 3:
                return example[0], example[-1]
    if "acknowledge" in lowered_system:
        return "I understand, let me help you with that.", "Please reply here if you need anything else."
    return "", ""


def _pick_format(
    question: str, is_repair: bool, request: LLMRequest, cfg: MockCfg, rng: random.Random
) -> str:
    # Whether a question is "hard to format" depends on the question alone, so runs are comparable across prompts.
    difficulty = int(hashlib.sha256(question.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    has_examples = any(m.role == "assistant" and m.content.lstrip().startswith("{") for m in request.messages)
    rate = cfg.malformed_rate * (1.0 if has_examples else 1.4)
    if is_repair:
        rate *= 0.2  # the error message fixes most replies on the second try, not all
    if sum("was rejected" in m.content for m in request.messages) >= 2:
        rate = 0.0
    logits = list(FORMAT_LOGITS)
    if difficulty < rate:
        logits[1 + int(difficulty * 1e6) % (len(logits) - 1)] = 9.0
    return FORMAT_VARIANTS[sample(logits, request.params.temperature, request.params.top_p, rng)]


def _render(reply: dict[str, object], variant: str, knows_schema: bool) -> str:
    if not knows_schema:
        # Asked for "JSON" without a schema, it invents reasonable but wrong keys.
        return json.dumps({"response": reply["answer"]}, ensure_ascii=False)
    if variant == "wrong_type":
        reply = {**reply, "confidence": "high"}
    if variant == "missing_field":
        reply = {key: value for key, value in reply.items() if key != "needs_human"}
    text = json.dumps(reply, ensure_ascii=False)
    if variant == "trailing_comma":
        return text[:-1] + ",}"
    if variant == "chatty":
        return f"Here is the reply you asked for:\n{text}\nLet me know if you want changes."
    return text


# --- routing and judging ---------------------------------------------------------------------------------------


def _route(system: str, query: str) -> str:
    """Nearest few-shot example by word overlap, so editing the examples in router.py changes the decision."""
    wanted = _expand(query)
    best_route, best = "refuse", 0.0
    for example, route in ROUTE_EXAMPLE_RE.findall(system):
        words = _expand(example)
        similarity = len(wanted & words) / len(wanted | words) if wanted | words else 0.0
        if similarity > best:
            best_route, best = route, similarity
    confidence = round(min(0.95, 0.35 + 1.5 * best), 2) if best else 0.6
    return json.dumps({"route": best_route, "confidence": confidence})


# Customer word -> policy word. Enough to exercise the rewrite loop; a real model needs no such list.
POLICY_WORDS = {
    "smashed": "damaged", "broken": "damaged", "box": "parcel", "stuff": "parcel", "complain": "file a claim",
    "caja": "parcel", "paquete": "parcel", "rota": "damaged", "perdido": "lost", "plazo": "deadline",
    "reclamar": "claim", "aduana": "customs", "cuesta": "cost", "recargo": "late fee",
}  # fmt: skip


def _rewrite(prompt: str) -> str:
    question = QUESTION_RE.search(prompt)
    words = re.findall(r"[\w-]+", question[1] if question else prompt)
    return json.dumps({"query": " ".join(POLICY_WORDS.get(word.lower(), word) for word in words)})


def _judge(prompt: str) -> str:
    """Overlap between the reply and the reference facts. Enough to exercise the judge's parsing code."""
    reply = set(tokenize(prompt.partition("<reply>")[2].partition("</reply>")[0]))
    facts = set(tokenize(prompt.partition("<expected_facts>")[2].partition("</expected_facts>")[0]))
    share = len(reply & facts) / len(facts) if facts else 1.0
    score = 1 + round(4 * share)
    return json.dumps(
        {
            "rationale": f"The reply contains {share:.0%} of the expected fact words.",
            "groundedness": score,
            "correctness": score,
            "tone": 4,
        }
    )
