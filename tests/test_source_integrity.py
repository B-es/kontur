"""Tests for branches/tags, journal, quarantine and deduplication."""

from __future__ import annotations

from kontur.adapters.git_cli import GitCliSource
from kontur.domain.ocel import Attribute, EventObjectLink, OcelEvent
from kontur.pipeline.dedup import dedupe_events
from kontur.pipeline.dictionaries import build_dictionaries
from kontur.pipeline.journal import ExtractionJournal
from kontur.pipeline.privacy import delete_participant
from kontur.pipeline.quarantine import quarantine_unknown_events

from .helpers import commit_file, init_repo, valid_log


def test_git_branches_and_tags_are_extracted(tmp_path):
    repo = init_repo(tmp_path / "repo")
    commit_file(repo, "chapter.md", "# Глава\n", "first")
    source = GitCliSource(repo)
    commit = source.commits()[0]
    assert commit.branches
    assert commit.tags == ()
    # Add a tag and branch pointing at the same commit.
    from .helpers import git

    git(repo, "tag", "v1")
    git(repo, "branch", "feature")
    commit = GitCliSource(repo).commits()[0]
    assert "v1" in commit.tags
    assert "feature" in commit.branches


def test_extraction_journal_roundtrip(tmp_path):
    journal = ExtractionJournal(tmp_path / "errors.jsonl")
    journal.append(work="w1", source="repo", stage="extract", error="boom")
    entries = journal.read()
    assert len(entries) == 1
    assert entries[0].work == "w1"
    assert entries[0].error == "boom"


def test_quarantine_removes_unknown_events_and_keeps_jsonl(tmp_path):
    log = valid_log()
    work_id = next(obj.id for obj in log.objects.values() if obj.type == "work")
    event = OcelEvent(
        id="event_unknown",
        type="mystery_event",
        time="2026-01-15T10:00:00Z",
        attributes=(Attribute(name="payload", value="x"),),
        links=(EventObjectLink(object_id=work_id, qualifier="relates_to_work"),),
    )
    log.add_event(event)
    result = quarantine_unknown_events(log, path=tmp_path / "quarantine.jsonl")
    assert len(result.removed) == 1
    assert "event_unknown" not in result.log.events
    assert (tmp_path / "quarantine.jsonl").read_text(encoding="utf-8")


def test_dedupe_removes_identical_events():
    log = valid_log()
    original = next(iter(log.events.values()))
    duplicate = OcelEvent(
        id="event_duplicate",
        type=original.type,
        time=original.time,
        attributes=original.attributes,
        links=original.links,
    )
    log.add_event(duplicate)
    result = dedupe_events(log)
    assert len(result.removed) == 1
    assert "event_duplicate" not in result.log.events


def test_dictionaries_and_participant_deletion():
    log = valid_log()
    data = build_dictionaries(log)
    assert data["works"] and data["students"]
    student_id = data["students"][0]["id"]
    result = delete_participant(log, student_id)
    assert student_id not in result.log.objects
    assert result.aggregate["event_count"] >= 1
    assert all(student_id not in [link.object_id for link in event.links] for event in result.log.events.values())
