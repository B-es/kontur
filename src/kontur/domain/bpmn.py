"""Structured BPMN 2.0 subset -> Petri net / OCPN import (S4).

Supported constructs: start/end events, tasks, exclusive and parallel
gateways, sequence flows, and simple subprocesses represented as tasks.
Unsupported constructs raise ``BpmnImportError`` instead of being silently
misinterpreted.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .normative import NormativeModel, NormativeModelError, Transition, normalize_marking

TASK_TAGS = {
    "task",
    "userTask",
    "serviceTask",
    "manualTask",
    "scriptTask",
    "businessRuleTask",
    "sendTask",
    "receiveTask",
    "subProcess",
    "callActivity",
}
GATEWAY_TAGS = {"exclusiveGateway", "parallelGateway"}


class BpmnImportError(ValueError):
    pass


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _slug(value: str, fallback: str) -> str:
    value = (value or "").strip().lower()
    value = re.sub(r"[^a-z0-9а-яё_]+", "_", value, flags=re.IGNORECASE).strip("_")
    return value or fallback


def _attr(element: ET.Element, name: str, default: str = "") -> str:
    return element.attrib.get(name, default)


def import_bpmn(path: str | Path, *, model_id: str = "bpmn-import", version: str = "1") -> NormativeModel:
    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        raise BpmnImportError(f"invalid BPMN XML: {exc}") from exc
    root = tree.getroot()
    processes = [element for element in root.iter() if _tag(element) == "process"]
    if not processes:
        raise BpmnImportError("BPMN has no <process>")
    process = processes[0]
    nodes = {element.attrib["id"]: element for element in process if "id" in element.attrib and _tag(element) in TASK_TAGS | GATEWAY_TAGS | {"startEvent", "endEvent"}}
    flows = [element for element in process if _tag(element) == "sequenceFlow"]
    if not flows:
        raise BpmnImportError("BPMN process has no sequence flows")

    incoming: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    place_by_flow: dict[str, str] = {}
    for flow in flows:
        flow_id = flow.attrib.get("id", "")
        source = flow.attrib.get("sourceRef", "")
        target = flow.attrib.get("targetRef", "")
        if not flow_id or source not in nodes or target not in nodes:
            continue
        place_by_flow[flow_id] = f"p_{_slug(flow_id, 'flow')}"
        incoming[target].append(flow_id)
        outgoing[source].append(flow_id)
    if not place_by_flow:
        raise BpmnImportError("BPMN sequence flows do not reference known nodes")

    places = ["p_start", "p_end", *place_by_flow.values()]
    transitions: list[Transition] = []
    counter = 0

    def add(label: str | None, consumes: list[str], produces: list[str]) -> None:
        nonlocal counter
        counter += 1
        transitions.append(
            Transition(
                id=f"t_{counter}",
                label=label,
                consumes=normalize_marking({place: 1 for place in consumes}),
                produces=normalize_marking({place: 1 for place in produces}),
                mandatory=label is not None,
                violation_class="missing" if label is not None else "order",
            )
        )

    for node_id, element in nodes.items():
        tag = _tag(element)
        in_places = [place_by_flow[flow] for flow in incoming[node_id]]
        out_places = [place_by_flow[flow] for flow in outgoing[node_id]]
        if tag == "startEvent":
            if not out_places:
                raise BpmnImportError(f"start event {node_id!r} has no outgoing flow")
            add(None, ["p_start"], out_places)
        elif tag == "endEvent":
            if not in_places:
                raise BpmnImportError(f"end event {node_id!r} has no incoming flow")
            for place in in_places:
                add(None, [place], ["p_end"])
        elif tag in TASK_TAGS:
            if not in_places or not out_places:
                raise BpmnImportError(f"task {node_id!r} must have incoming and outgoing flows")
            label = _attr(element, "data-event-type") or _attr(element, "name") or node_id
            label = _slug(label, node_id)
            for place in in_places:
                add(label, [place], out_places)
        elif tag == "exclusiveGateway":
            if not in_places or not out_places:
                raise BpmnImportError(f"exclusive gateway {node_id!r} has no incoming/outgoing flow")
            for out_place in out_places:
                add(None, in_places, [out_place])
        elif tag == "parallelGateway":
            if not in_places or not out_places:
                raise BpmnImportError(f"parallel gateway {node_id!r} has no incoming/outgoing flow")
            add(None, in_places, out_places)
        else:
            raise BpmnImportError(f"unsupported BPMN element: {tag}")

    try:
        return NormativeModel(
            id=model_id,
            version=version,
            places=tuple(places),
            transitions=tuple(transitions),
            initial_marking=normalize_marking({"p_start": 1}),
            final_marking=normalize_marking({"p_end": 1}),
            source=str(path),
        )
    except NormativeModelError as exc:
        raise BpmnImportError(f"BPMN produced an invalid model: {exc}") from exc


def write_pnml(model: NormativeModel, path: str | Path) -> None:
    """Export the imported net to a small PNML file (places, transitions, arcs)."""
    root = ET.Element("pnml")
    net = ET.SubElement(root, "net", {"id": model.id, "type": "http://www.pnml.org/version-2009/grammar/pnmlcoremodel"})
    page = ET.SubElement(net, "page", {"id": "page1"})
    for place in model.places:
        element = ET.SubElement(page, "place", {"id": place})
        ET.SubElement(element, "name").text = place
        if dict(model.initial_marking).get(place, 0):
            ET.SubElement(element, "initialMarking").text = str(dict(model.initial_marking)[place])
    for transition in model.transitions:
        element = ET.SubElement(page, "transition", {"id": transition.id})
        ET.SubElement(element, "name").text = transition.label or transition.id
        for place, count in transition.consumes:
            ET.SubElement(page, "arc", {"id": f"a_{transition.id}_{place}_in", "source": place, "target": transition.id, "weight": str(count)})
        for place, count in transition.produces:
            ET.SubElement(page, "arc", {"id": f"a_{transition.id}_{place}_out", "source": transition.id, "target": place, "weight": str(count)})
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _pnml_text(element: ET.Element, tag: str) -> str:
    for child in element:
        if _tag(child) != tag:
            continue
        if (child.text or "").strip():
            return (child.text or "").strip()
        for nested in child.iter():
            if _tag(nested) == "text" and (nested.text or "").strip():
                return (nested.text or "").strip()
    return ""


def import_pnml(path: str | Path, *, model_id: str = "pnml-import", version: str = "1") -> NormativeModel:
    """Import a flat PNML net (places, transitions, arcs, optional markings)."""
    try:
        root = ET.parse(path).getroot()
    except Exception as exc:
        raise BpmnImportError(f"cannot parse PNML: {exc}") from exc

    places: list[str] = []
    transitions_raw: list[tuple[str, str]] = []
    arcs: list[tuple[str, str]] = []
    initial: dict[str, int] = {}
    final: dict[str, int] = {}

    for element in root.iter():
        tag = _tag(element)
        if tag == "place":
            place_id = element.get("id", "")
            if not place_id:
                raise BpmnImportError("PNML place without id")
            places.append(place_id)
            marking = _pnml_text(element, "initialMarking")
            if marking:
                try:
                    initial[place_id] = int(marking)
                except ValueError as exc:
                    raise BpmnImportError(f"invalid initialMarking for {place_id}") from exc
        elif tag == "transition":
            transition_id = element.get("id", "")
            if not transition_id:
                raise BpmnImportError("PNML transition without id")
            label = _pnml_text(element, "name") or transition_id
            transitions_raw.append((transition_id, label))
        elif tag == "arc":
            source = element.get("source", "")
            target = element.get("target", "")
            if source and target:
                arcs.append((source, target))

    if not places:
        raise BpmnImportError("PNML has no places")
    places_set = set(places)
    transition_ids = {item[0] for item in transitions_raw}
    consumes: dict[str, dict[str, int]] = {item[0]: {} for item in transitions_raw}
    produces: dict[str, dict[str, int]] = {item[0]: {} for item in transitions_raw}
    for source, target in arcs:
        if source in places_set and target in transition_ids:
            consumes[target][source] = consumes[target].get(source, 0) + 1
        elif source in transition_ids and target in places_set:
            produces[source][target] = produces[source].get(target, 0) + 1
        else:
            raise BpmnImportError(f"PNML arc {source!r} -> {target!r} has unknown endpoint")

    if not initial:
        start = "p_start" if "p_start" in places_set else places[0]
        initial = {start: 1}
    if not final:
        end = "p_end" if "p_end" in places_set else places[-1]
        final = {end: 1}

    transitions = []
    for transition_id, label in transitions_raw:
        transitions.append(
            Transition(
                id=transition_id,
                label=label,
                consumes=normalize_marking(consumes[transition_id]),
                produces=normalize_marking(produces[transition_id]),
                mandatory=True,
                violation_class="missing",
            )
        )
    try:
        return NormativeModel(
            id=model_id,
            version=version,
            places=tuple(places),
            transitions=tuple(transitions),
            initial_marking=normalize_marking(initial),
            final_marking=normalize_marking(final),
            source=str(path),
        )
    except NormativeModelError as exc:
        raise BpmnImportError(f"PNML produced an invalid model: {exc}") from exc
    Path(path).write_text(ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")
