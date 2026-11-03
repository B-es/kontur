"""Optional PM4Py bridge (ТЗ §4.6 reference stack).

The native importer is the default.  This bridge lets the prototype use
PM4Py's BPMN reader / Petri-net conversion when the 'reference' extra is
installed, while keeping the same :class:`NormativeModel` interface.
"""

from __future__ import annotations

from pathlib import Path

from ..domain.normative import Marking, NormativeModel, NormativeModelError, Transition

try:  # PM4Py is an optional reference dependency
    import pm4py
except Exception:  # pragma: no cover - exercised only without PM4Py
    pm4py = None  # type: ignore[assignment]


def available() -> bool:
    return pm4py is not None


def import_bpmn_pm4py(
    path: str | Path,
    *,
    model_id: str = "bpmn-pm4py",
    version: str = "1",
) -> NormativeModel:
    if pm4py is None:
        raise NormativeModelError(
            "PM4Py is not installed; install the 'reference' extra or use the native importer"
        )
    source = Path(path)
    if not source.exists():
        raise NormativeModelError(f"BPMN file not found: {source}")
    try:
        bpmn = pm4py.read_bpmn(str(source))
        net, initial, final = pm4py.convert_to_petri_net(bpmn)
    except Exception as exc:  # noqa: BLE001
        raise NormativeModelError(f"PM4Py could not convert BPMN: {exc}") from exc

    places = tuple(sorted(place.name for place in net.places))
    place_names = set(places)

    def marking(values) -> Marking:
        counts: dict[str, int] = {}
        for place, count in (values or {}).items():
            name = getattr(place, "name", str(place))
            if name in place_names and int(count):
                counts[name] = int(count)
        return tuple(sorted(counts.items()))

    transitions: list[Transition] = []
    for transition in sorted(net.transitions, key=lambda item: str(item.name)):
        consumes: dict[str, int] = {}
        produces: dict[str, int] = {}
        for arc in net.arcs:
            source_place = getattr(arc.source, "name", None)
            target_place = getattr(arc.target, "name", None)
            if target_place == transition.name and source_place in place_names:
                consumes[source_place] = consumes.get(source_place, 0) + 1
            elif source_place == transition.name and target_place in place_names:
                produces[target_place] = produces.get(target_place, 0) + 1
        label = getattr(transition, "label", None)
        if not label:
            label = None
        transitions.append(
            Transition(
                id=str(transition.name),
                label=label,
                consumes=tuple(sorted(consumes.items())),
                produces=tuple(sorted(produces.items())),
                mandatory=True,
                violation_class="missing",
            )
        )

    if not places or not transitions:
        raise NormativeModelError("PM4Py produced an empty Petri net")
    return NormativeModel(
        id=model_id,
        version=version,
        places=places,
        transitions=tuple(transitions),
        initial_marking=marking(initial),
        final_marking=marking(final),
        source=f"pm4py:{source.name}",
    )
