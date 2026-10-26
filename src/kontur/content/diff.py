"""Candidate semantic changes between two Markdown versions.

The default analyser is deterministic and local.  If an OpenAI-compatible LLM
endpoint is configured, ``LlmSemanticAnalyzer`` refines the classification and
summary, but the human still confirms every change.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Protocol

from .model import Block, ChangeDraft
from .parser import block_map, parse_markdown
from .registry import DEFAULT_REGISTRY, DocumentTypeRegistry

NUMBER_RE = re.compile(r"(?<!\w)\d+(?:[.,]\d+)?%?")
NEGATION_RE = re.compile(
    r"(?<!\w)(не|нет|никогда|ничто|без|отсутств\w*|not|no|never|without)(?!\w)",
    re.IGNORECASE,
)
SCOPE_RE = re.compile(
    r"(?<!\w)(все|весь|вся|каждый|только|при|если|для|кроме|всегда|любой|"
    r"all|every|only|when|if|for|except|always|any)(?!\w)",
    re.IGNORECASE,
)
MODAL_RE = re.compile(
    r"(?<!\w)(может|должен|следует|необходимо|возможно|may|must|should|can|could)(?!\w)",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")


class SemanticAnalyzer(Protocol):
    name: str

    def classify(self, old: Block, new: Block, doc_path: str) -> ChangeDraft: ...


@dataclass(frozen=True, slots=True)
class HeuristicSemanticAnalyzer:
    """Deterministic claim/scope/result heuristics.

    This is deliberately explainable: the summary names the marker that caused
    the classification, so a human can validate it quickly.
    """

    name: str = "heuristic"

    def classify(self, old: Block, new: Block, doc_path: str) -> ChangeDraft:
        old_text = old.text.strip()
        new_text = new.text.strip()
        old_numbers = NUMBER_RE.findall(old_text)
        new_numbers = NUMBER_RE.findall(new_text)
        old_neg = NEGATION_RE.findall(old_text)
        new_neg = NEGATION_RE.findall(new_text)
        old_scope = SCOPE_RE.findall(old_text)
        new_scope = SCOPE_RE.findall(new_text)
        old_modal = MODAL_RE.findall(old_text)
        new_modal = MODAL_RE.findall(new_text)
        similarity = _similarity(old_text, new_text)

        if old_numbers != new_numbers:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "result_changed",
                "high",
                _numbers_summary(old_numbers, new_numbers),
                0.95,
            )
        if [x.lower() for x in old_neg] != [x.lower() for x in new_neg]:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "claim_changed",
                "high",
                "Изменена отрицательная/утвердительная форма утверждения",
                0.9,
            )
        if [x.lower() for x in old_scope] != [x.lower() for x in new_scope]:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "scope_changed",
                "high",
                "Изменены условия, кванторы или область применимости",
                0.85,
            )
        if [x.lower() for x in old_modal] != [x.lower() for x in new_modal]:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "claim_changed",
                "high",
                "Изменена модальность утверждения",
                0.8,
            )
        if new.kind == "heading":
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "structural",
                "medium",
                "Изменён заголовок раздела",
                0.9,
            )
        if similarity >= 0.92:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "cosmetic",
                "low",
                "Косметическая переформулировка",
                min(0.95, 0.6 + similarity * 0.35),
            )
        if similarity >= 0.65:
            return _draft(
                doc_path,
                new,
                old_text,
                new_text,
                "clarification",
                "medium",
                "Уточнение формулировки",
                min(0.9, 0.55 + similarity * 0.35),
            )
        return _draft(
            doc_path,
            new,
            old_text,
            new_text,
            "claim_changed",
            "high",
            "Существенное изменение содержания",
            0.7,
        )


@dataclass(frozen=True, slots=True)
class LlmSemanticAnalyzer:
    """Optional refinement via an OpenAI-compatible chat-completions endpoint."""

    base_url: str
    model: str
    api_key: str = ""
    timeout: float = 30.0
    fallback: SemanticAnalyzer = HeuristicSemanticAnalyzer()
    name: str = "llm+heuristic"

    def classify(self, old: Block, new: Block, doc_path: str) -> ChangeDraft:
        draft = self.fallback.classify(old, new, doc_path)
        try:
            payload = self._ask(old.text, new.text)
        except Exception:
            return draft
        if not isinstance(payload, dict):
            return draft
        change_type = str(payload.get("change_type", draft.change_type))
        if change_type not in {
            "cosmetic",
            "clarification",
            "claim_changed",
            "result_changed",
            "scope_changed",
            "terminology_changed",
            "structural",
        }:
            return draft
        severity = str(payload.get("severity", draft.severity))
        if severity not in {"low", "medium", "high"}:
            severity = draft.severity
        summary = str(payload.get("summary", draft.summary)).strip() or draft.summary
        try:
            confidence = float(payload.get("confidence", draft.confidence))
        except (TypeError, ValueError):
            confidence = draft.confidence
        return ChangeDraft(
            doc_path=draft.doc_path,
            block_key=draft.block_key,
            heading_path=draft.heading_path,
            change_type=change_type,  # type: ignore[arg-type]
            severity=severity,  # type: ignore[arg-type]
            summary=summary[:500],
            old_text=draft.old_text,
            new_text=draft.new_text,
            confidence=max(0.0, min(1.0, confidence)),
        )

    def _ask(self, old_text: str, new_text: str) -> dict[str, Any]:
        import httpx

        endpoint = self.base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        system = (
            "Ты аналитик изменений научного текста. Сравни старый и новый фрагмент. "
            "Верни строго JSON с полями change_type, severity, summary, confidence. "
            "change_type: cosmetic, clarification, claim_changed, result_changed, "
            "scope_changed, terminology_changed, structural. severity: low, medium, high. "
            "summary — одно предложение по-русски о том, что изменилось по смыслу."
        )
        user = json.dumps(
            {"old": old_text, "new": new_text},
            ensure_ascii=False,
        )
        response = httpx.post(
            endpoint,
            headers=headers,
            json={
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        return json.loads(content)


def create_semantic_analyzer() -> SemanticAnalyzer:
    base_url = os.environ.get("KONTUR_LLM_BASE_URL", "").strip()
    model = os.environ.get("KONTUR_LLM_MODEL", "").strip()
    if base_url and model:
        return LlmSemanticAnalyzer(
            base_url=base_url,
            model=model,
            api_key=os.environ.get("KONTUR_LLM_API_KEY", "").strip(),
        )
    return HeuristicSemanticAnalyzer()


def diff_document(
    old_content: str,
    new_content: str,
    doc_path: str,
    *,
    registry: DocumentTypeRegistry = DEFAULT_REGISTRY,
    analyzer: SemanticAnalyzer | None = None,
) -> tuple[ChangeDraft, ...]:
    """Return candidate changes between two versions of one document."""

    analyser = analyzer or HeuristicSemanticAnalyzer()
    old_parsed = registry.parse(doc_path, old_content)
    new_parsed = registry.parse(doc_path, new_content)
    pairs, removed, added = _pair_blocks(old_parsed.blocks, new_parsed.blocks)
    drafts: list[tuple[int, ChangeDraft]] = []

    for previous, block in pairs:
        if _normalise(previous.text) == _normalise(block.text):
            continue
        draft = analyser.classify(previous, block, doc_path)
        drafts.append(
            (
                block.ordinal,
                replace(
                    draft,
                    block_key=block.key,
                    heading_path=block.heading_label,
                    old_source=previous.raw,
                    new_source=block.raw,
                ),
            )
        )

    for group in _group_structural_blocks(added):
        drafts.append(_structural_draft(group, doc_path, added=True))

    for group in _group_structural_blocks(removed):
        drafts.append(_structural_draft(group, doc_path, added=False))

    drafts.sort(key=lambda item: item[0])
    return tuple(draft for _, draft in drafts)


def _group_structural_blocks(blocks: list[Block]) -> list[list[Block]]:
    """Join a new heading with the contiguous body added below it.

    A new chapter is usually a heading followed by paragraphs, lists and code.
    Treating those blocks as one candidate makes the review queue match what a
    human calls "a new chapter" instead of "heading + five paragraphs".
    """

    groups: list[list[Block]] = []
    current: list[Block] = []
    for block in sorted(blocks, key=lambda item: item.ordinal):
        if block.kind == "heading":
            if current:
                groups.append(current)
            current = [block]
        elif current and current[0].kind == "heading" and current[-1].ordinal + 1 == block.ordinal:
            current.append(block)
        else:
            if current:
                groups.append(current)
                current = []
            groups.append([block])
    if current:
        groups.append(current)
    return groups


def _structural_draft(blocks: list[Block], doc_path: str, *, added: bool) -> tuple[int, ChangeDraft]:
    first = blocks[0]
    grouped = len(blocks) > 1 and first.kind == "heading"
    text = "\n\n".join(block.text for block in blocks)
    source = "\n\n".join(block.raw for block in blocks)
    if grouped:
        action = "Добавлен" if added else "Удалён"
        summary = f"{action} раздел: {first.text.strip()[:90]}"
    else:
        action = "Добавлен" if added else "Удалён"
        summary = f"{action} блок ({first.kind})"
    draft = ChangeDraft(
        doc_path=doc_path,
        block_key=first.key,
        heading_path=first.heading_label,
        change_type="structural",
        severity="medium",
        summary=summary,
        old_text="" if added else text,
        new_text=text if added else "",
        confidence=0.99,
        old_source="" if added else source,
        new_source=source if added else "",
    )
    return first.ordinal, draft


def _pair_cost(old: Block, new: Block) -> float | None:
    """Cost of treating two blocks as the same block that changed.

    Parser keys are stable for heading renames but shift when a block is
    inserted before existing ones.  Comparing keys alone would turn every
    following block into "deleted + added"; this cost aligns blocks by kind,
    section and text similarity instead.
    """

    if old.kind != new.kind:
        return None
    if old.kind == "heading" and old.key == new.key:
        # Renaming a heading keeps its key.  Pair it even though the text and
        # heading path changed, otherwise the UI shows delete+add.
        return 0.1
    if old.key == new.key and _normalise(old.text) == _normalise(new.text):
        return 0.0
    similarity = _similarity(old.text, new.text)
    same_section = old.heading_path == new.heading_path
    if not same_section and similarity < 0.25:
        return None
    cost = 0.15 + 0.7 * (1.0 - similarity)
    if not same_section:
        cost += 0.1
    return cost


def _pair_blocks(
    old_blocks: tuple[Block, ...], new_blocks: tuple[Block, ...]
) -> tuple[list[tuple[Block, Block]], list[Block], list[Block]]:
    """Align old and new blocks, allowing insertions and deletions.

    Skipping one block costs 0.5.  Pairing is cheaper than skipping both sides
    for a genuine edit, but more expensive than skipping a single inserted or
    deleted block, so a new paragraph is not matched to an unrelated neighbour.
    """

    old_len = len(old_blocks)
    new_len = len(new_blocks)

    @lru_cache(maxsize=None)
    def solve(i: int, j: int) -> tuple[float, tuple[tuple[int, int], ...]]:
        if i == old_len and j == new_len:
            return 0.0, ()
        options: list[tuple[float, tuple[tuple[int, int], ...]]] = []
        if i < old_len and j < new_len:
            pair_cost = _pair_cost(old_blocks[i], new_blocks[j])
            if pair_cost is not None:
                tail_cost, tail_pairs = solve(i + 1, j + 1)
                options.append((pair_cost + tail_cost, ((i, j),) + tail_pairs))
        if i < old_len:
            tail_cost, tail_pairs = solve(i + 1, j)
            options.append((0.5 + tail_cost, tail_pairs))
        if j < new_len:
            tail_cost, tail_pairs = solve(i, j + 1)
            options.append((0.5 + tail_cost, tail_pairs))
        # Prefer more pairs when costs tie: a replacement is more useful than
        # two structural cards.
        return min(options, key=lambda item: (item[0], -len(item[1])))

    _, indexes = solve(0, 0)
    pairs = [(old_blocks[i], new_blocks[j]) for i, j in indexes]
    matched_old = {i for i, _ in indexes}
    matched_new = {j for _, j in indexes}
    removed = [block for index, block in enumerate(old_blocks) if index not in matched_old]
    added = [block for index, block in enumerate(new_blocks) if index not in matched_new]
    return pairs, removed, added


def _draft(
    doc_path: str,
    block: Block,
    old_text: str,
    new_text: str,
    change_type: str,
    severity: str,
    summary: str,
    confidence: float,
) -> ChangeDraft:
    return ChangeDraft(
        doc_path=doc_path,
        block_key=block.key,
        heading_path=block.heading_label,
        change_type=change_type,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        summary=summary,
        old_text=old_text,
        new_text=new_text,
        confidence=max(0.0, min(1.0, confidence)),
    )


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _similarity(old: str, new: str) -> float:
    old_tokens = set(TOKEN_RE.findall(old.lower()))
    new_tokens = set(TOKEN_RE.findall(new.lower()))
    if not old_tokens and not new_tokens:
        return 1.0
    jaccard = len(old_tokens & new_tokens) / max(1, len(old_tokens | new_tokens))
    sequence = SequenceMatcher(None, old, new).ratio()
    return max(jaccard, sequence)


def _numbers_summary(old: list[str], new: list[str]) -> str:
    for before, after in zip(old, new):
        if before != after:
            return f"Изменено числовое значение: {before} -> {after}"
    if len(new) > len(old):
        return "Добавлено числовое значение"
    return "Удалено числовое значение"


def parse_for_outline(content: str, path: str, registry: DocumentTypeRegistry = DEFAULT_REGISTRY):
    """Small helper kept here to avoid the web layer importing the parser directly."""

    return parse_markdown(content, path) if registry.supports(path) else None
