"""The normative object-centric process model (OCPN).

The model is deliberately small and declarative.  It supports places,
transitions, typed variables, guards, and effects; the alignment engine lives
in :mod:`kontur.pipeline.conformance`.  The JSON form is intentionally close to
the notation used in chapter 2, so a model can be reviewed without reading
Python.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Iterable, Mapping

from .ids import stable_id
from .ocel import AttributeValue, OcelEvent, OcelLog, OcelObject

Marking = tuple[tuple[str, int], ...]
Overlay = tuple[tuple[str, str, AttributeValue], ...]

_ALLOWED_OPS = frozenset(
    {"eq", "ne", "in", "not_in", "lt", "le", "gt", "ge", "exists", "not_exists"}
)
_ALLOWED_CLASSES = frozenset({"order", "missing", "deadline", "iteration"})


class NormativeModelError(ValueError):
    """Raised when a normative model is malformed or cannot be aligned."""


def normalize_marking(values: Mapping[str, int] | Iterable[tuple[str, int]]) -> Marking:
    """Return a canonical, hashable marking with zero entries removed."""
    items = values.items() if isinstance(values, Mapping) else values
    counts: dict[str, int] = {}
    for place, count in items:
        if not place:
            raise NormativeModelError("place name must not be empty")
        if not isinstance(count, int) or isinstance(count, bool):
            raise NormativeModelError(f"token count for {place!r} must be an integer")
        if count < 0:
            raise NormativeModelError(f"token count for {place!r} must be non-negative")
        if count:
            counts[place] = count
    return tuple(sorted(counts.items()))


def _marking_dict(marking: Marking) -> dict[str, int]:
    return dict(marking)


def _require_non_empty(value: str, what: str) -> None:
    if not value:
        raise NormativeModelError(f"{what} must not be empty")


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    object_type: str
    qualifier: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.name, "variable name")
        _require_non_empty(self.object_type, "variable object type")
        if self.qualifier is not None:
            _require_non_empty(self.qualifier, "variable qualifier")


@dataclass(frozen=True, slots=True)
class Condition:
    """A guard atom evaluated against a bound object or the event itself."""

    var: str
    attribute: str
    op: str = "eq"
    value: Any = None

    def __post_init__(self) -> None:
        _require_non_empty(self.var, "guard variable")
        _require_non_empty(self.attribute, "guard attribute")
        if self.op not in _ALLOWED_OPS:
            raise NormativeModelError(f"unsupported guard operator: {self.op!r}")
        if isinstance(self.value, float):
            raise NormativeModelError("float guard values are not supported")
        if self.op in {"in", "not_in"}:
            if not isinstance(self.value, (tuple, list)):
                raise NormativeModelError(f"guard {self.op!r} requires a list value")
            for item in self.value:
                if isinstance(item, float):
                    raise NormativeModelError("float guard values are not supported")

    def evaluate(
        self,
        binding: Mapping[str, OcelObject],
        event: OcelEvent,
        overlay: Overlay,
    ) -> bool:
        if self.var == "$event":
            actual: Any = _event_attribute(event, self.attribute)
        else:
            obj = binding.get(self.var)
            if obj is None:
                return False
            actual = _effective_attribute(obj, self.attribute, overlay)

        if self.op == "exists":
            return actual is not None
        if self.op == "not_exists":
            return actual is None
        if actual is None:
            return self.op == "eq" and self.value is None
        if self.op == "eq":
            return actual == self.value
        if self.op == "ne":
            return actual != self.value
        if self.op == "in":
            return actual in tuple(self.value)
        if self.op == "not_in":
            return actual not in tuple(self.value)
        try:
            if self.op == "lt":
                return actual < self.value
            if self.op == "le":
                return actual <= self.value
            if self.op == "gt":
                return actual > self.value
            if self.op == "ge":
                return actual >= self.value
        except TypeError:
            return False
        return False


@dataclass(frozen=True, slots=True)
class Effect:
    var: str
    attribute: str
    value: AttributeValue

    def __post_init__(self) -> None:
        _require_non_empty(self.var, "effect variable")
        _require_non_empty(self.attribute, "effect attribute")
        if isinstance(self.value, float):
            raise NormativeModelError("float effect values are not supported")
        if not isinstance(self.value, (str, int, bool)):
            raise NormativeModelError(f"unsupported effect value: {type(self.value)!r}")


@dataclass(frozen=True, slots=True)
class Transition:
    id: str
    label: str | None
    consumes: Marking
    produces: Marking
    variables: tuple[Variable, ...] = ()
    guard: tuple[Condition, ...] = ()
    effects: tuple[Effect, ...] = ()
    mandatory: bool = True
    violation_class: str = "order"

    def __post_init__(self) -> None:
        _require_non_empty(self.id, "transition id")
        if self.label is not None:
            _require_non_empty(self.label, "transition label")
        if self.violation_class not in _ALLOWED_CLASSES:
            raise NormativeModelError(
                f"unknown violation class {self.violation_class!r} on {self.id!r}"
            )
        names = [variable.name for variable in self.variables]
        if len(names) != len(set(names)):
            raise NormativeModelError(f"duplicate variable names on transition {self.id!r}")
        for condition in self.guard:
            if condition.var != "$event" and condition.var not in names:
                raise NormativeModelError(
                    f"guard on {self.id!r} references unknown variable {condition.var!r}"
                )
        for effect in self.effects:
            if effect.var not in names:
                raise NormativeModelError(
                    f"effect on {self.id!r} references unknown variable {effect.var!r}"
                )

    def enabled(self, marking: Marking) -> bool:
        current = _marking_dict(marking)
        return all(current.get(place, 0) >= count for place, count in self.consumes)

    def fire(self, marking: Marking) -> Marking:
        if not self.enabled(marking):
            raise NormativeModelError(f"transition {self.id!r} is not enabled")
        current = _marking_dict(marking)
        for place, count in self.consumes:
            current[place] = current.get(place, 0) - count
        for place, count in self.produces:
            current[place] = current.get(place, 0) + count
        return normalize_marking(current)


@dataclass(frozen=True, slots=True)
class ViolationWeights:
    order: float = 0.8
    missing: float = 1.0
    deadline: float = 0.6
    iteration: float = 0.2
    beta: float = 0.25
    delta: float = 0.2

    def __post_init__(self) -> None:
        for name in ("order", "missing", "deadline", "iteration"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise NormativeModelError(f"weight {name!r} must be numeric")
            if value < 0:
                raise NormativeModelError(f"weight {name!r} must be non-negative")
        for name in ("beta", "delta"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise NormativeModelError(f"{name!r} must be numeric")
            if value < 0:
                raise NormativeModelError(f"{name!r} must be non-negative")

    def base(self, violation_class: str) -> float:
        if violation_class not in _ALLOWED_CLASSES:
            raise NormativeModelError(f"unknown violation class: {violation_class!r}")
        return float(getattr(self, violation_class))

    def log_move(
        self,
        violation_class: str,
        *,
        main_branch: bool = False,
        fixed_later: bool = False,
    ) -> float:
        factor = (1.0 + self.beta * int(main_branch)) * (
            1.0 - self.delta * int(fixed_later)
        )
        return min(1.0, self.base(violation_class) * factor)

    def model_move(self, violation_class: str, *, mandatory: bool = True) -> float:
        factor = 1.0 + self.beta * int(mandatory)
        return min(1.0, self.base(violation_class) * factor)


@dataclass(frozen=True, slots=True)
class NormativeModel:
    id: str
    version: str
    places: tuple[str, ...]
    transitions: tuple[Transition, ...]
    initial_marking: Marking
    final_marking: Marking
    weights: ViolationWeights = field(default_factory=ViolationWeights)
    source: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.id, "model id")
        _require_non_empty(self.version, "model version")
        if not self.places:
            raise NormativeModelError("model must declare at least one place")
        if len(self.places) != len(set(self.places)):
            raise NormativeModelError("duplicate place names in model")
        known = set(self.places)
        for marking_name, marking in (
            ("initial", self.initial_marking),
            ("final", self.final_marking),
        ):
            for place, _ in marking:
                if place not in known:
                    raise NormativeModelError(
                        f"{marking_name} marking references unknown place {place!r}"
                    )
        ids: set[str] = set()
        for transition in self.transitions:
            if transition.id in ids:
                raise NormativeModelError(f"duplicate transition id: {transition.id!r}")
            ids.add(transition.id)
            for place, _ in (*transition.consumes, *transition.produces):
                if place not in known:
                    raise NormativeModelError(
                        f"transition {transition.id!r} references unknown place {place!r}"
                    )
        if not self.transitions:
            raise NormativeModelError("model must declare at least one transition")

    def transition(self, transition_id: str) -> Transition:
        for transition in self.transitions:
            if transition.id == transition_id:
                return transition
        raise KeyError(transition_id)

    def transitions_by_label(self, label: str) -> tuple[Transition, ...]:
        return tuple(t for t in self.transitions if t.label == label)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "places": list(self.places),
            "initial_marking": dict(self.initial_marking),
            "final_marking": dict(self.final_marking),
            "weights": {
                "order": self.weights.order,
                "missing": self.weights.missing,
                "deadline": self.weights.deadline,
                "iteration": self.weights.iteration,
                "beta": self.weights.beta,
                "delta": self.weights.delta,
            },
            "transitions": [
                {
                    "id": transition.id,
                    "label": transition.label,
                    "consumes": dict(transition.consumes),
                    "produces": dict(transition.produces),
                    "variables": [
                        {
                            "name": variable.name,
                            "object_type": variable.object_type,
                            **(
                                {"qualifier": variable.qualifier}
                                if variable.qualifier is not None
                                else {}
                            ),
                        }
                        for variable in transition.variables
                    ],
                    "guard": [
                        {
                            "var": condition.var,
                            "attribute": condition.attribute,
                            "op": condition.op,
                            "value": condition.value,
                        }
                        for condition in transition.guard
                    ],
                    "effects": [
                        {
                            "var": effect.var,
                            "attribute": effect.attribute,
                            "value": effect.value,
                        }
                        for effect in transition.effects
                    ],
                    "mandatory": transition.mandatory,
                    "violation_class": transition.violation_class,
                }
                for transition in self.transitions
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NormativeModel":
        if not isinstance(data, Mapping):
            raise NormativeModelError("model must be an object")
        try:
            model_id = str(data["id"])
            version = str(data["version"])
            places = tuple(str(place) for place in data["places"])
            transitions = tuple(
                _transition_from_dict(item) for item in data["transitions"]
            )
            initial = normalize_marking(data["initial_marking"])
            final = normalize_marking(data["final_marking"])
        except KeyError as exc:
            raise NormativeModelError(f"missing model field: {exc.args[0]}") from exc

        weights_data = data.get("weights", {})
        if not isinstance(weights_data, Mapping):
            raise NormativeModelError("weights must be an object")
        try:
            weights = ViolationWeights(**dict(weights_data))
        except TypeError as exc:
            raise NormativeModelError(f"invalid weights: {exc}") from exc

        return cls(
            id=model_id,
            version=version,
            places=places,
            transitions=transitions,
            initial_marking=initial,
            final_marking=final,
            weights=weights,
            source=data.get("source"),
        )

    @classmethod
    def from_json(cls, text: str) -> "NormativeModel":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise NormativeModelError(f"invalid model JSON: {exc}") from exc
        if not isinstance(data, Mapping):
            raise NormativeModelError("model JSON must be an object")
        return cls.from_dict(data)

    @classmethod
    def read(cls, path: str | Path) -> "NormativeModel":
        with Path(path).open("r", encoding="utf-8") as handle:
            return cls.from_json(handle.read())


def _transition_from_dict(data: Mapping[str, Any]) -> Transition:
    try:
        transition_id = str(data["id"])
        label_value = data.get("label")
        label = None if label_value in (None, "", "tau") else str(label_value)
        consumes = normalize_marking(data["consumes"])
        produces = normalize_marking(data["produces"])
    except KeyError as exc:
        raise NormativeModelError(
            f"missing transition field {exc.args[0]!r} on {data.get('id')!r}"
        ) from exc

    variables = tuple(
        Variable(
            name=str(item["name"]),
            object_type=str(item["object_type"]),
            qualifier=item.get("qualifier"),
        )
        for item in data.get("variables", [])
    )
    guard = tuple(
        Condition(
            var=str(item["var"]),
            attribute=str(item["attribute"]),
            op=str(item.get("op", "eq")),
            value=_guard_value(item.get("value")),
        )
        for item in data.get("guard", [])
    )
    effects = tuple(
        Effect(
            var=str(item["var"]),
            attribute=str(item["attribute"]),
            value=item["value"],
        )
        for item in data.get("effects", [])
    )
    return Transition(
        id=transition_id,
        label=label,
        consumes=consumes,
        produces=produces,
        variables=variables,
        guard=guard,
        effects=effects,
        mandatory=bool(data.get("mandatory", True)),
        violation_class=str(data.get("violation_class", "order")),
    )


def _guard_value(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(value)
    return value


def load_builtin_model(name: str = "normative_development.json") -> NormativeModel:
    """Load a model shipped with the package (default: development v1)."""
    resource = resources.files("kontur.data").joinpath(name)
    return NormativeModel.from_json(resource.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Helpers shared by the alignment engine
# ---------------------------------------------------------------------------


def event_attribute(event: OcelEvent, name: str) -> AttributeValue | None:
    return _event_attribute(event, name)


def effective_attribute(
    obj: OcelObject, name: str, overlay: Overlay
) -> AttributeValue | None:
    return _effective_attribute(obj, name, overlay)


def apply_effects(
    transition: Transition,
    binding: Mapping[str, OcelObject],
    overlay: Overlay,
) -> Overlay:
    if not transition.effects:
        return overlay
    updated = list(overlay)
    for effect in transition.effects:
        obj = binding[effect.var]
        updated = [
            item
            for item in updated
            if not (item[0] == obj.id and item[1] == effect.attribute)
        ]
        updated.append((obj.id, effect.attribute, effect.value))
    return tuple(sorted(updated, key=lambda item: (item[0], item[1])))


def project_work(log: OcelLog, work_id: str) -> tuple[OcelEvent, ...]:
    """Events directly linked to a work, ordered by time and id."""
    work = log.objects.get(work_id)
    if work is None or work.type != "work":
        raise NormativeModelError(f"work object not found: {work_id!r}")
    events = [
        event
        for event in log.events.values()
        if any(
            link.object_id == work_id and link.qualifier in {"relates_to_work", "work"}
            for link in event.links
        )
    ]
    return tuple(sorted(events, key=lambda event: (event.time, event.id)))


def resolve_work_id(log: OcelLog, value: str) -> str:
    """Accept a work object id or a stable work key."""
    if value in log.objects:
        if log.objects[value].type != "work":
            raise NormativeModelError(f"object {value!r} is not a work")
        return value
    candidate = stable_id("work", value)
    if candidate in log.objects:
        return candidate
    raise NormativeModelError(f"work not found by id or key: {value!r}")


def _event_attribute(event: OcelEvent, name: str) -> AttributeValue | None:
    for attribute in event.attributes:
        if attribute.name == name:
            return attribute.value
    return None


def _effective_attribute(
    obj: OcelObject, name: str, overlay: Overlay
) -> AttributeValue | None:
    for object_id, attribute_name, value in overlay:
        if object_id == obj.id and attribute_name == name:
            return value
    for attribute in obj.attributes:
        if attribute.name == name:
            return attribute.value
    return None
