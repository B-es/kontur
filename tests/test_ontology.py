from kontur.domain.ontology import load_ontology

EXPECTED_OBJECTS = {
    "student",
    "team",
    "work",
    "iteration",
    "artifact",
    "review",
    "task",
    "checkpoint",
    "role",
    "collection",
}

EXPECTED_EVENTS = {
    "commit",
    "artifact_edit",
    "artifact_comment",
    "branch_create",
    "branch_merge",
    "branch_delete",
    "pr_open",
    "pr_update",
    "pr_close",
    "pr_merge",
    "review_submit",
    "review_approve",
    "review_request_changes",
    "comment",
    "issue_open",
    "issue_close",
    "ci_run",
    "checkpoint_passed",
    "checkpoint_missed",
    "manuscript_version",
    "revision_response",
    "resubmission",
}


def test_ontology_has_ten_objects_and_twenty_two_events() -> None:
    ontology = load_ontology()
    assert set(ontology.object_types) == EXPECTED_OBJECTS
    assert set(ontology.event_types) == EXPECTED_EVENTS
    assert len(ontology.object_types) == 10
    assert len(ontology.event_types) == 22


def test_commit_links_are_declared() -> None:
    ontology = load_ontology()
    specs = {spec.qualifier: spec for spec in ontology.link_specs("commit")}
    assert specs["author"].object_types == frozenset({"student", "team"})
    assert specs["author"].min == 1 and specs["author"].max == 1
    assert specs["changes"].object_types == frozenset({"artifact"})
    assert specs["changes"].max is None
    assert specs["relates_to_work"].min == 1


def test_link_lookup_and_validation() -> None:
    ontology = load_ontology()
    assert ontology.link_spec("commit", "author") is not None
    assert ontology.link_spec("commit", "unknown") is None
    assert ontology.validate_object_type("work")
    assert not ontology.validate_object_type("unknown")
    assert ontology.validate_event_type("commit")
    assert not ontology.validate_event_type("unknown")
    assert ontology.validate_attribute("work", "kind", is_event=False)
    assert not ontology.validate_attribute("work", "unknown", is_event=False)
