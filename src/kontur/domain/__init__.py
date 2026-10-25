"""Domain model: OCEL entities, identifiers, ontology, pseudonymization."""

from .ids import sha256_hex, stable_id
from .normative import (
    Condition,
    Effect,
    NormativeModel,
    NormativeModelError,
    Transition,
    Variable,
    ViolationWeights,
    load_builtin_model,
)
from .ocel import Attribute, EventObjectLink, OcelEvent, OcelLog, OcelObject
from .ontology import LinkSpec, Ontology, load_ontology
from .pseudonymize import email_digest, pseudonym_for_email, redact_text
from .work import WORK_KINDS, WorkSpec

__all__ = [
    "Attribute",
    "Condition",
    "Effect",
    "EventObjectLink",
    "LinkSpec",
    "NormativeModel",
    "NormativeModelError",
    "OcelEvent",
    "OcelLog",
    "OcelObject",
    "Ontology",
    "Transition",
    "Variable",
    "ViolationWeights",
    "WORK_KINDS",
    "WorkSpec",
    "email_digest",
    "load_builtin_model",
    "load_ontology",
    "pseudonym_for_email",
    "redact_text",
    "sha256_hex",
    "stable_id",
]
