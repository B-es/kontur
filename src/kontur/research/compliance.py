"""TЗ compliance matrix used by the research page.

The matrix is deliberately explicit: a requirement is ``ready`` only when the
repository contains the implementation and an automated check; ``pilot`` means
the mechanism exists but the empirical claim is intentionally outside the
prototype's local evidence.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Requirement:
    code: str
    title: str
    evidence: str
    status: str = "ready"


SECTIONS: tuple[tuple[str, tuple[Requirement, ...]], ...] = (
    (
        "S1. Извлечение",
        (
            Requirement("FR-1.1", "Git + GitHub/GitLab/Gitea", "GitCliSource, HttpPlatformSource, PlatformSource"),
            Requirement("FR-1.2", "коммиты, родители, автор, дата, статистика, переименования, ветви, теги", "RawCommit + _refs + ontology"),
            Requirement("FR-1.3", "PR, ревью, комментарии, задачи, сборки, rate limit", "platform_http adapters, pagination, retry"),
            Requirement("FR-1.4", "инкрементальный курсор, отсутствие дубликатов", "ExtractionCursor + stable ids"),
            Requirement("FR-1.5", "журнал ошибок и повтор по расписанию", "ExtractionJournal + scripts/scheduled_extract.py"),
            Requirement("FR-1.6", "режим «только Git»", "extract без API"),
        ),
    ),
    (
        "S2. Нормализация и приватность",
        (
            Requirement("FR-2.1", "типы онтологии, карантин", "V1–V9 + quarantine_unknown_events + --quarantine"),
            Requirement("FR-2.2", "дедупликация по источнику, id и времени", "dedupe_events + source attribute"),
            Requirement("FR-2.3", "UTC с сохранением исходного", "author_date/committer_date"),
            Requirement("FR-2.4", "псевдонимы, шифрованная таблица", "AliasVault + KONTUR_ALIAS_KEY"),
            Requirement("FR-2.5", "исключение ботов", "is_bot + platform filter"),
            Requirement("FR-2.6", "проверка целостности онтологии", "validate_log V1–V9"),
        ),
    ),
    (
        "S3. Хранение",
        (
            Requirement("FR-3.1", "OCEL_EVENT/OBJECT/EVENT_OBJECT/OBJECT_OBJECT", "SQLite schema + object links"),
            Requirement("FR-3.2", "OCEL 2.0 JSON и XES", "ocel.to_json + export_xes"),
            Requirement("FR-3.3", "версионирование датасетов", "dataset manifest"),
            Requirement("FR-3.4", "checksums, число событий, диапазон дат", "verify_dataset + date_min/date_max"),
            Requirement("FR-3.5", "выборка по работе/участнику/типу/периоду", "query_events/query_objects/events_for_object"),
        ),
    ),
    (
        "S4. Соответствие",
        (
            Requirement("FR-4.1", "BPMN 2.0 XML и PNML, веса из файла", "import_bpmn/import_pnml + model weights"),
            Requirement("FR-4.2", "связи, предел глубины и стоимости", "max_states + max_cost"),
            Requirement("FR-4.3", "четыре класса, нормированная степень", "w_log/w_model/C0/fitness"),
            Requirement("FR-4.4", "отклонения с событием, объектом и весом", "AlignmentStep.object_ids + CSV"),
            Requirement("FR-4.5", "пакетный расчёт", "conform_batch + report"),
            Requirement("FR-4.6", "CSV отклонений", "write_conformance_csv"),
        ),
    ),
    (
        "S5. Траектория",
        (
            Requirement("FR-5.1", "роль по квалификаторам связей", "role_for_event r1–r4"),
            Requirement("FR-5.2", "I, H, R", "trajectory_for_work"),
            Requirement("FR-5.3", "участник/работа/поток, временные ряды", "trajectory_for_participant/stream + daily"),
            Requirement("FR-5.4", "тест дробления коммитов", "dilation_test"),
        ),
    ),
    (
        "S6. Агенты",
        (
            Requirement("FR-6.1", "семь агентов", "fixer, normalizer, analyst, trajectory, adviser, coordinator, notifier"),
            Requirement("FR-6.2", "полезности, лимит сообщений", "coordinator_decision + weekly_counts"),
            Requirement("FR-6.3", "эскалация при повторном отклонении", "repeated_rejections >= 2"),
            Requirement("FR-6.4", "шаблон, запрещённые формулировки, fallback", "render_message"),
            Requirement("FR-6.5", "решение, обоснование, реакция", "record_interventions + record_reaction"),
            Requirement("FR-6.6", "аудит данных и правила", "rule/data + intervention history"),
        ),
    ),
    (
        "S7. Отчёты",
        (
            Requirement("FR-7.1", "карточка работы с историей интервенций", "WorkCard + intervention history"),
            Requirement("FR-7.2", "сводка по потоку и доля риска", "build_stream_summary"),
            Requirement("FR-7.3", "CSV/JSON/XLSX", "work_cards.*, deviations.csv"),
            Requirement("FR-7.4", "протокол эксперимента", "write_experiment_protocol"),
        ),
    ),
    (
        "S8. Администрирование",
        (
            Requirement("FR-8.1", "роли admin/mentor/author/reviewer", "AuthStore + /admin/users"),
            Requirement("FR-8.2", "справочники", "build_dictionaries + dictionaries CLI"),
            Requirement("FR-8.3", "удаление участника с агрегатами", "delete_participant"),
            Requirement("FR-8.4", "резервное копирование и журнал конфигурации", "backup + config history"),
        ),
    ),
    (
        "NFR",
        (
            Requirement("NFR-1", "производительность", "benchmark 10k / 100 works"),
            Requirement("NFR-2", "идемпотентность", "canonical JSON + tests"),
            Requirement("NFR-3", "надёжность корпуса", "conform_batch isolation"),
            Requirement("NFR-4", "безопасность", "roles, alias vault, sessions"),
            Requirement("NFR-5", "ПДн", "retention policy + forget"),
            Requirement("NFR-6", "переносимость", "Windows/Linux + Docker"),
            Requirement("NFR-7", "наблюдаемость", "JSON logs + X-Request-ID + run_id"),
            Requirement("NFR-8", "сопровождаемость", "tests + coverage + API docs"),
        ),
    ),
)


def build_compliance() -> dict[str, object]:
    items = [requirement for _title, group in SECTIONS for requirement in group]
    ready = sum(1 for item in items if item.status == "ready")
    return {
        "sections": [
            {
                "title": title,
                "requirements": [
                    {"code": item.code, "title": item.title, "evidence": item.evidence, "status": item.status}
                    for item in group
                ],
            }
            for title, group in SECTIONS
        ],
        "ready": ready,
        "total": len(items),
        "percent": round(100.0 * ready / len(items), 1) if items else 0.0,
        "note": "Функциональная готовность; эмпирические H1–H4 проверяются в пилоте.",
    }
