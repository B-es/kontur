"""Normalize platform API objects (PR, review, issue, CI) into OCEL (S1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..domain.ids import stable_id
from ..domain.ocel import Attribute, EventObjectLink, ObjectObjectLink, OcelEvent, OcelLog, OcelObject
from ..domain.pseudonymize import pseudonym_for_email, redact_text
from ..domain.security import is_bot
from ..domain.work import WorkSpec
from ..ports.platform import PlatformSource


@dataclass(frozen=True, slots=True)
class PlatformMergeResult:
    events_added: int
    events_skipped_bots: int
    pull_requests: int
    reviews: int
    comments: int
    issues: int
    runs: int


def _ensure_student(log: OcelLog, login: str, salt: str) -> str:
    if not login:
        login = "unknown"
    student_id = stable_id("student", "platform", login)
    if student_id not in log.objects:
        log.add_object(
            OcelObject(
                id=student_id,
                type="student",
                attributes=(
                    Attribute(name="pseudonym", value=pseudonym_for_email(f"{login}@platform.invalid", salt=salt)),
                    Attribute(name="source", value="platform"),
                ),
            )
        )
    return student_id


def _ensure_artifact(log: OcelLog, work: WorkSpec, key: str, title: str, media_type: str) -> str:
    artifact_id = stable_id("artifact", work.id, key)
    if artifact_id not in log.objects:
        log.add_object(
            OcelObject(
                id=artifact_id,
                type="artifact",
                attributes=(
                    Attribute(name="path", value=key),
                    Attribute(name="title", value=title[:500]),
                    Attribute(name="media_type", value=media_type),
                ),
            )
        )
    return artifact_id


def _ensure_task(log: OcelLog, work: WorkSpec, number: int, title: str, state: str) -> str:
    task_id = stable_id("task", work.id, str(number))
    if task_id not in log.objects:
        log.add_object(
            OcelObject(
                id=task_id,
                type="task",
                attributes=(
                    Attribute(name="number", value=str(number)),
                    Attribute(name="title", value=title[:500]),
                    Attribute(name="status", value=state),
                ),
            )
        )
    return task_id


def _ensure_review(log: OcelLog, work: WorkSpec, pr_number: int, review_id: str, verdict: str) -> str:
    rid = stable_id("review", work.id, str(pr_number), review_id)
    if rid not in log.objects:
        log.add_object(
            OcelObject(
                id=rid,
                type="review",
                attributes=(
                    Attribute(name="verdict", value=verdict),
                    Attribute(name="pr_number", value=str(pr_number)),
                ),
            )
        )
    return rid


def _event(
    log: OcelLog,
    event_id: str,
    event_type: str,
    time: str,
    attributes: Iterable[Attribute] = (),
    links: Iterable[EventObjectLink] = (),
) -> bool:
    if not time:
        return False
    if event_id in log.events:
        return False
    event_attributes = tuple(attributes)
    if not any(attribute.name == "source" for attribute in event_attributes):
        event_attributes = (Attribute(name="source", value="platform"),) + event_attributes
    log.add_event(
        OcelEvent(
            id=event_id,
            type=event_type,
            time=time,
            attributes=event_attributes,
            links=tuple(links),
        )
    )
    return True


def augment_with_platform(
    log: OcelLog,
    work: WorkSpec,
    source: PlatformSource,
    *,
    salt: str = "",
    since: str | None = None,
) -> PlatformMergeResult:
    """Add PR/review/comment/issue/CI events to an existing Git OCEL log."""
    added = 0
    skipped_bots = 0
    pr_count = review_count = comment_count = issue_count = run_count = 0

    for pr in source.pull_requests(since=since):
        if is_bot(pr.author):
            skipped_bots += 1
            continue
        pr_count += 1
        author = _ensure_student(log, pr.author, salt)
        artifact = _ensure_artifact(log, work, f"pull_request/{pr.number}", pr.title, "application/vnd.kontur.pull-request")
        log.add_object_link(ObjectObjectLink(source_id=artifact, target_id=work.id, qualifier="belongs_to"))
        base_links = [
            EventObjectLink(object_id=author, qualifier="author"),
            EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
            EventObjectLink(object_id=artifact, qualifier="changes"),
        ]
        added += _event(
            log,
            stable_id("event", "pr_open", work.id, str(pr.number)),
            "pr_open",
            pr.created_at,
            [
                Attribute(name="number", value=str(pr.number)),
                Attribute(name="title", value=redact_text(pr.title)),
                Attribute(name="state", value=pr.state),
                Attribute(name="url", value=pr.url),
            ],
            base_links,
        )
        if pr.updated_at and pr.updated_at != pr.created_at:
            added += _event(
                log,
                stable_id("event", "pr_update", work.id, str(pr.number)),
                "pr_update",
                pr.updated_at,
                [Attribute(name="number", value=str(pr.number)), Attribute(name="state", value=pr.state)],
                base_links,
            )
        if pr.merged_at:
            added += _event(
                log,
                stable_id("event", "pr_merge", work.id, str(pr.number)),
                "pr_merge",
                pr.merged_at,
                [Attribute(name="number", value=str(pr.number)), Attribute(name="head_sha", value=pr.head_sha)],
                base_links,
            )
        elif pr.closed_at:
            added += _event(
                log,
                stable_id("event", "pr_close", work.id, str(pr.number)),
                "pr_close",
                pr.closed_at,
                [Attribute(name="number", value=str(pr.number))],
                base_links,
            )

        for review in source.reviews(pr.number):
            if is_bot(review.author):
                skipped_bots += 1
                continue
            if not review.submitted_at:
                continue
            review_count += 1
            reviewer = _ensure_student(log, review.author, salt)
            verdict = review.state or "commented"
            review_id = _ensure_review(log, work, pr.number, review.id, verdict)
            type_name = {
                "approved": "review_approve",
                "changes_requested": "review_request_changes",
            }.get(verdict, "review_submit")
            links = [
                EventObjectLink(object_id=reviewer, qualifier="reviewer"),
                EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
                EventObjectLink(object_id=review_id, qualifier="review"),
                EventObjectLink(object_id=artifact, qualifier="changes"),
            ]
            added += _event(
                log,
                stable_id("event", type_name, work.id, str(pr.number), review.id),
                type_name,
                review.submitted_at,
                [
                    Attribute(name="number", value=str(pr.number)),
                    Attribute(name="verdict", value=verdict),
                    Attribute(name="body", value=redact_text(review.body)),
                ],
                links,
            )

        for comment in source.comments(pr.number):
            if is_bot(comment.author):
                skipped_bots += 1
                continue
            comment_count += 1
            commenter = _ensure_student(log, comment.author, salt)
            links = [
                EventObjectLink(object_id=commenter, qualifier="author"),
                EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
                EventObjectLink(object_id=artifact, qualifier="changes"),
            ]
            added += _event(
                log,
                stable_id("event", "comment", work.id, str(pr.number), comment.id),
                "comment",
                comment.created_at,
                [
                    Attribute(name="number", value=str(pr.number)),
                    Attribute(name="body", value=redact_text(comment.body)),
                ],
                links,
            )

        for run in source.workflow_runs(pr.number):
            run_count += 1
            links = [
                EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
                EventObjectLink(object_id=artifact, qualifier="artifact"),
            ]
            added += _event(
                log,
                stable_id("event", "ci_run", work.id, str(pr.number), run.id),
                "ci_run",
                run.created_at,
                [
                    Attribute(name="name", value=run.name),
                    Attribute(name="status", value=run.status),
                    Attribute(name="conclusion", value=run.conclusion or ""),
                ],
                links,
            )

    for issue in source.issues(since=since):
        if is_bot(issue.author):
            skipped_bots += 1
            continue
        issue_count += 1
        author = _ensure_student(log, issue.author, salt)
        task = _ensure_task(log, work, issue.number, issue.title, issue.state)
        links = [
            EventObjectLink(object_id=author, qualifier="author"),
            EventObjectLink(object_id=work.id, qualifier="relates_to_work"),
            EventObjectLink(object_id=task, qualifier="task"),
        ]
        added += _event(
            log,
            stable_id("event", "issue_open", work.id, str(issue.number)),
            "issue_open",
            issue.created_at,
            [Attribute(name="number", value=str(issue.number)), Attribute(name="title", value=redact_text(issue.title))],
            links,
        )
        if issue.closed_at:
            added += _event(
                log,
                stable_id("event", "issue_close", work.id, str(issue.number)),
                "issue_close",
                issue.closed_at,
                [Attribute(name="number", value=str(issue.number))],
                links,
            )

    return PlatformMergeResult(
        events_added=added,
        events_skipped_bots=skipped_bots,
        pull_requests=pr_count,
        reviews=review_count,
        comments=comment_count,
        issues=issue_count,
        runs=run_count,
    )
