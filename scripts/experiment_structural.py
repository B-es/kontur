"""H1: структурное сравнение OCEL и проекции XES. Детерминирован."""
import hashlib, json, sys, tempfile, time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kontur.domain.work import WorkSpec
from kontur.pipeline.normalize import build_ocel
from kontur.pipeline.validate import validate_log
from kontur.pipeline.xes import export_xes
from kontur.ports.git_source import RawCommit, RawFileChange

WORKS, COMMITS, FILES, STUDENTS, REPEATS = 5, 200, 20, 5, 3
BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def commits(n, files, students):
    out = []
    for i in range(n):
        st = (BASE + timedelta(hours=i)).isoformat().replace("+00:00", "Z")
        out.append(RawCommit(
            sha=hashlib.sha1(f"commit-{i}".encode()).hexdigest(), parents=(), author_name="S",
            author_email=f"s{i % students}@example.org", author_date=st,
            committer_date=st, message=f"c{i}",
            files=(RawFileChange(path=f"src/m{i % files}.py", old_path=None,
                                 change_type="modified"),),
            insertions=1, deletions=1))
    return out


def xes_profile(path):
    root = ElementTree.parse(path).getroot()
    ns = {"x": "http://www.xes-standard.org/"}
    events = root.findall(".//x:event", ns)
    keys = Counter(c.get("key", "") for e in events for c in e)
    return {"traces": len(root.findall("x:trace", ns)), "events": len(events),
            "with_artifact": keys.get("artifact:path", 0)}


runs = []
for run in range(REPEATS):
    types = Counter()
    ev = obj = links = multi = errors = 0
    traces = xev = xart = 0
    error_samples = []
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        for w in range(WORKS):
            work = WorkSpec(key=f"work-{w}", title=f"Work {w}")
            log = build_ocel(commits(COMMITS, FILES, STUDENTS), work, salt="experiment")
            ev += len(log.events)
            obj += len(log.objects)
            types.update(o.type for o in log.objects.values())
            links += sum(len(e.links) for e in log.events.values())
            multi += sum(1 for e in log.events.values() if len(e.links) >= 2)
            errors += len(validate_log(log))
            if len(error_samples) < 3:
                error_samples += [(i.code, i.message) for i in validate_log(log)[:3]]
            target = Path(tmp) / f"{work.key}.xes"
            export_xes(log, target)
            prof = xes_profile(target)
            traces += prof["traces"]
            xev += prof["events"]
            xart += prof["with_artifact"]

    runs.append({
        "run": run + 1,
        "seconds": round(time.perf_counter() - t0, 4),
        "ocel": {"events": ev, "objects": obj, "object_types": dict(sorted(types.items())),
                 "case_notions": len(types), "links": links,
                 "links_per_event": round(links / ev, 3),
                 "multi_object_events": multi,
                 "multi_object_share": round(multi / ev, 4),
                 "validation_errors": errors,
                 "validation_samples": error_samples},
        "xes": {"traces": traces, "events": xev, "case_notions": 1, "links": xev,
                "links_per_event": 1.0, "multi_object_events": 0,
                "multi_object_share": 0.0, "events_with_artifact_path": xart},
        "lost_links": links - xev,
    })

payload = {
    "experiment": "H1-structural",
    "corpus": {"works": WORKS, "commits_per_work": COMMITS, "artifacts_per_work": FILES,
               "authors_per_work": STUDENTS, "total_commits": WORKS * COMMITS},
    "deterministic": True,
    "runs": runs,
}
out = Path(".kontur/experiment_structural.json")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(payload, ensure_ascii=False, indent=2))
