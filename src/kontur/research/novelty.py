"""Static descriptions of the thesis novelty and comparison axes.

The values here are claims and their *implemented* evidence.  Empirical
results are produced by :mod:`kontur.research.benchmark`; the division is
deliberate so that the web pages cannot silently present a demonstration as a
pilot result.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NoveltyCard:
    code: str
    title: str
    claim: str
    implementation: str
    evidence: str
    limitation: str


NOVELTY = (
    NoveltyCard(
        code="N1",
        title="Объектно-центричная модель истории разработки",
        claim=(
            "Событие разработки связывается сразу с работой, участником, "
            "артефактом, итерацией и ревью; это сохраняет связи, которые "
            "теряются при проекции «один кейс = одна работа»."
        ),
        implementation="OCEL 2.0, онтология 10 объектов / 22 событий, V1–V9, object-object links",
        evidence="H1: сравнение структуры OCEL и XES на одном наборе; доля многообъектных событий и потерянные связи",
        limitation="Эмпирическое сравнение fitness/precision на корпусе — в пилоте, не в демо-стенде",
    ),
    NoveltyCard(
        code="N2",
        title="Взвешенная проверка соответствия",
        claim=(
            "Стоимость отклонения зависит от класса, главной ветви и того, "
            "исправлено ли нарушение позже; это отличает нормальную "
            "итеративность от опасного пропуска."
        ),
        implementation="OCPN, A*, четыре класса κ1–κ4, C0, S=1−C/C0, BPMN/PNML",
        evidence="H2: weighted vs unweighted fitness на размеченных эпизодах; ROC-AUC",
        limitation="Веса априорны до Delphi-калибровки; экспертная разметка — в пилоте",
    ),
    NoveltyCard(
        code="N3",
        title="Траектория как смена процессных ролей",
        claim=(
            "Развитие участника измеряется переходами между ролями "
            "исполнителя, самостоятельного разработчика, ревьюера и "
            "ответственного, а не числом коммитов."
        ),
        implementation="r1–r4, акты с окном 30 минут, I, H, R, временные ряды, dilation test",
        evidence="H3: показатель траектории против активности; корреляция с экспертной оценкой в пилоте",
        limitation="Нужна экспертная оценка 10–15 работ; в демо показаны только рассчитанные метрики",
    ),
    NoveltyCard(
        code="N4",
        title="Агентный контур по результату проверки",
        claim=(
            "Интервенция выбирается по степени соответствия и траектории с "
            "учётом недельного лимита, а не по отдельному событию или "
            "расписанию."
        ),
        implementation="7 агентов, ILP-подобный координатор, i0–i4, эскалация, шаблоны и аудит",
        evidence="H4: offline-реплей правил; активная доставка и реакция — этап B",
        limitation="Эффект интервенций проверяется только при наличии группы",
    ),
)


@dataclass(frozen=True, slots=True)
class HypothesisCard:
    code: str
    statement: str
    metric: str
    baseline: str
    stage: str
    shown: str
    missing: str
    next_step: str
    status: str = ""


STAGE_LABELS = {
    "demo": "Демо-стенд",
    "metrics": "Метрики готовы",
    "replay": "Offline-реплей",
    "pilot": "Пилот",
    "stage_b": "Этап B",
}


HYPOTHESES = (
    HypothesisCard(
        code="H1",
        statement="Объектно-центричная модель точнее и проще плоского XES",
        metric="fitness / precision / сложность модели + доля многообъектных событий",
        baseline="XES, кейс = работа",
        stage="demo",
        shown="структурное сравнение OCEL и XES, доля многообъектных событий, потерянные связи",
        missing="fitness/precision на реальном корпусе работ",
        next_step="пилот: 3–5 потоков, сравнение на одном наборе",
        status="структурное сравнение на демо-стенде; fitness/precision — пилот",
    ),
    HypothesisCard(
        code="H2",
        statement="Взвешенная стоимость согласуется с экспертом лучше невзвешенной",
        metric="ROC-AUC, DeLong, bootstrap разности AUC",
        baseline="невзвешенное выравнивание",
        stage="demo",
        shown="взвешенная и невзвешенная стоимость на синтетических эпизодах",
        missing="экспертная разметка «проблемный / нормальный»",
        next_step="пилот: 200–400 PR, 2–3 эксперта",
        status="демо-стенд с синтетической разметкой; экспертная разметка — пилот",
    ),
    HypothesisCard(
        code="H3",
        statement="Показатель траектории коррелирует с оценкой и предсказывает срыв",
        metric="частная ранговая корреляция Спирмена, AUC",
        baseline="число коммитов / объём изменений",
        stage="metrics",
        shown="I, H, R, акты, временные ряды, dilation test",
        missing="экспертная оценка развития и срывов",
        next_step="пилот: 10–15 работ, частная корреляция",
        status="метрики рассчитаны; корреляция — после разметки пилота",
    ),
    HypothesisCard(
        code="H4",
        statement="Интервенции снижают долю отклонений и время ожидания ревью",
        metric="доля отклонений, время ожидания ревью, DiD",
        baseline="наблюдение без доставки",
        stage="replay",
        shown="offline-реплей решений координатора и эскалации",
        missing="активная доставка и реакция участников",
        next_step="этап B: группа, кластерная рандомизация",
        status="offline-реплей решений; эффект — этап B",
    ),
)


@dataclass(frozen=True, slots=True)
class Advantage:
    criterion: str
    kontur: str
    git_insights: str
    lms: str
    classical_pm: str
    llm_assistant: str


ADVANTAGES = (
    Advantage(
        "Единица анализа",
        "работа + участник + артефакт + ревью одновременно",
        "коммиты и файлы",
        "оценки и задания",
        "один кейс",
        "текст диалога",
    ),
    Advantage(
        "Нормативная модель",
        "OCPN с ролями, сроками и типами нарушений",
        "нет",
        "чек-лист",
        "есть, но без весов",
        "нет",
    ),
    Advantage(
        "Различение итеративности и нарушения",
        "веса κ1–κ4 и контекст",
        "нет",
        "вручную",
        "обычно нет",
        "нет",
    ),
    Advantage(
        "Траектория развития",
        "смена ролей, I/H/R",
        "активность",
        "оценка",
        "частота действий",
        "нет",
    ),
    Advantage(
        "Замкнутый контур",
        "решение → интервенция → реакция → пересчёт",
        "нет",
        "уведомления",
        "нет",
        "чат без процесса",
    ),
    Advantage(
        "Воспроизводимость",
        "OCEL + manifest + checksums + протокол",
        "частично",
        "нет",
        "зависит от инструмента",
        "низкая",
    ),
)


TESTS_EVIDENCE = {
    "suite": "py -3.12 -m pytest -q -p no:tmpdir",
    "tests": 172,
    "coverage": "84 %",
    "benchmark_10k": "нормализация 0.54 с, валидация 0.17 с, ошибок 0",
    "benchmark_100_works": "0.049 с",
}
