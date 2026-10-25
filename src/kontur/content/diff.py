"""Candidate semantic changes between two Markdown versions.

The default analyser is deterministic and local.  If an OpenAI-compatible LLM
endpoint is configured, ``LlmSemanticAnalyzer`` refines the classification and
summary, but the human still confirms every change.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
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
    old_blocks = block_map(old_parsed)
    new_blocks = block_map(new_parsed)
    drafts: list[tuple[int, ChangeDraft]] = []

    for block in new_parsed.blocks:
        previous = old_blocks.get(block.key)
        if previous is None:
            drafts.append(
                (
                    block.ordinal,
                    ChangeDraft(
                        doc_path=doc_path,
                        block_key=block.key,
                        heading_path=block.heading_label,
                        change_type="structural",
                        severity="medium",
                        summary=f"Добавлен блок ({block.kind})",
                        old_text="",
                        new_text=block.text,
                        confidence=0.99,
                    ),
                )
            )
            continue
        if _normalise(previous.text) == _normalise(block.text):
            continue
        drafts.append((block.ordinal, analyser.classify(previous, block, doc_path)))

    for block in old_parsed.blocks:
        if block.key in new_blocks:
            continue
        drafts.append(
            (
                block.ordinal,
                ChangeDraft(
                    doc_path=doc_path,
                    block_key=block.key,
                    heading_path=block.heading_label,
                    change_type="structural",
                    severity="medium",
                    summary=f"Удалён блок ({block.kind})",
                    old_text=block.text,
                    new_text="",
                    confidence=0.99,
                ),
            )
        )

    drafts.sort(key=lambda item: item[0])
    return tuple(draft for _, draft in drafts)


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
