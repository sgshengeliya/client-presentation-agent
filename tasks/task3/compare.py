"""Парное сравнение двух evaluation.json. Изменяемый компонент задаётся явно."""
import argparse
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tasks.task3.evaluate import digest, display, read, save_report

COMPONENTS = {
    "retrieval": {"retrieval", "retrieval_sha256"},
    "search": {"index_code", "search"},
    "chunking": {"index_code", "index", "search"},
    "prompt": {"plan", "prompt", "prompt_version"},
    "generation": {"plan", "gigachat", "model", "parameters", "max_attempts"},
    "pptx": {"pptx", "pptx_version"},
    "context": {"context", "context_version"},
    "content": {"content", "content_version"},
}


def keyed(doc):
    rows = {(r["id"], r["repeat"]): r for r in doc["cases"]}
    if not rows or len(rows) != len(doc["cases"]):
        raise ValueError("Пустой набор или повтор пары case_id и repeat.")
    return rows


def changes(a, b):
    return {key for key in a.keys() | b.keys() if a.get(key) != b.get(key)}


def compatibility(a, b, left, right, component):
    if left.keys() != right.keys():
        raise ValueError("Различается состав кейсов или повторов.")
    allowed = COMPONENTS[component]
    required = {"dataset", "dataset_sha256", "mode", "k", "metrics_sha256", "evaluator_sha256", "versions"}
    if not required <= a.keys() & b.keys():
        raise ValueError("Неполный манифест.")
    differences = (changes(a, b) - {"versions", "agent_id"}) | changes(a["versions"], b["versions"])
    warnings = []
    for key in left:
        x, y = left[key], right[key]
        if x.get("expected") != y.get("expected"):
            raise ValueError("Различаются ожидаемые результаты.")
        if a["mode"] == "retrieval" and component not in ("search", "chunking"):
            if not x.get("input_sha256") or x["input_sha256"] != y.get("input_sha256"):
                raise ValueError("Не подтверждено совпадение входов селекторов. Используйте --replay.")
        if a["mode"] in ("saved", "live"):
            old, new = x.get("conditions", {}), y.get("conditions", {})
            for name in changes(old, new):
                if old.get(name) is None or new.get(name) is None:
                    warnings.append(f"Для {key[0]} неизвестно условие {name}.")
                else:
                    differences.add(name)
            if component in ("prompt", "generation", "pptx", "content", "context"):
                field = "plan_sha256" if component == "pptx" else "retrieval_sha256"
                if x.get(field) and y.get(field) and x[field] != y[field]:
                    raise ValueError(f"Различаются входные материалы для {component}.")
                if not x.get(field) or not y.get(field):
                    warnings.append(f"У {key[0]} нет общей пары входных материалов для {component}.")
            if a["mode"] == "saved" and x.get("run_id") != y.get("run_id"):
                if not old.get("retrieval_sha256") or not new.get("retrieval_sha256"):
                    warnings.append("Неизвестны версии retrieval или входы исторических запусков. "
                                    "Сравнение описательное, причинный вывод недоступен.")
    unexpected = differences - allowed
    if unexpected:
        raise ValueError("Несопоставимые условия эксперимента — " + ", ".join(sorted(unexpected)))
    return sorted(differences), sorted(set(warnings))


def trend(delta, direction):
    if delta == 0:
        return "unchanged"
    return "improved" if (delta > 0) == (direction == "up") else "degraded"


def group_cases(paired):
    groups = {s: [] for s in ("improved", "degraded", "unchanged", "unavailable")}
    for key, outcomes in paired.items():
        labels = (set(outcomes) - {"unchanged"}) or ({"unchanged"} if outcomes else {"unavailable"})
        for label in labels:
            groups[label].append(dict(id=key[0], repeat=key[1], metrics=outcomes[label]))
    return groups


def compare(baseline, candidate, component="retrieval"):
    left, right = keyed(baseline), keyed(candidate)
    a, b = baseline["manifest"], candidate["manifest"]
    differences, warnings = compatibility(a, b, left, right, component)
    names = sorted({name for row in [*left.values(), *right.values()] for name in row["metrics"]})
    metrics, paired = {}, {key: defaultdict(list) for key in left}
    timing = {key: defaultdict(list) for key in left} if a["mode"] == "retrieval" else {}
    for name in names:
        values = defaultdict(list)
        lost, gained = [], []
        definition = None
        for key in left:
            x = left[key]["metrics"].get(name, {})
            y = right[key]["metrics"].get(name, {})
            for obj in (x, y):
                if not obj:
                    continue
                spec = obj["unit"], obj["direction"], obj["type"]
                if definition and spec != definition:
                    raise ValueError(f"Изменилось определение {name}.")
                definition = spec
            v, w = x.get("value"), y.get("value")
            if v is None or w is None:
                if v is not None or w is not None:
                    (lost if w is None else gained).append(f"{key[0]}/{key[1]}")
                continue
            values[key[0]].append((v, w))
            # Единичный замер скорости не меняет вывод о качестве подбора.
            target = timing if timing and x["unit"] == "seconds" else paired
            target[key][trend(w - v, x["direction"])].append(name)
        unit, direction, kind = definition
        entry = dict(baseline=None, candidate=None, delta=None, delta_pp=None,
                     direction=direction, type=kind, unit=unit,
                     status="unavailable", paired_cases=len(values),
                     pairs=sum(map(len, values.values())), lost=lost, gained=gained)
        if values:
            before, after = [mean(mean(pair[i] for pair in reps) for reps in values.values()) for i in (0, 1)]
            delta = after - before
            entry.update(baseline=before, candidate=after, delta=delta,
                         delta_pp=100 * delta if unit == "ratio" else None,
                         status=trend(delta, direction))
        else:
            entry["reason"] = "no_common_observations"
        metrics[name] = entry
    groups = group_cases(paired)
    unavailable = [n for n, x in metrics.items() if x["status"] == "unavailable"]
    summary = (f"Кейсов с улучшениями — {len(groups['improved'])}, с ухудшениями — {len(groups['degraded'])}, "
               f"без изменений — {len(groups['unchanged'])}. Недоступно метрик — {len(unavailable)}.")
    if any(x["lost"] for x in metrics.values()):
        warnings.append("У части показателей потеряны наблюдения. Дельты рассчитаны только на общих парах.")
    if groups["degraded"]:
        summary += " Есть регрессии. Изучите ухудшившиеся показатели отдельно."
    if timing:
        summary = "Качество подбора. " + summary
        warnings.append("Замеры времени приведены отдельно в таблице и timing_cases. "
                        "Одного повтора недостаточно для вывода о скорости.")
    return dict(component=component, differences=differences, warnings=warnings,
                baseline_manifest=a, candidate_manifest=b, baseline_sha256=digest(baseline),
                candidate_sha256=digest(candidate), metrics=metrics, cases=groups,
                timing_cases=group_cases(timing) if timing else {}, unavailable=unavailable, summary=summary)


def report(doc):
    lines = ["# Сравнение версий", "", doc["summary"], "",
             "Компонент — " + doc["component"] + ". Различия — " + (", ".join(doc["differences"]) or "нет") + ".",
             *doc["warnings"], "", "| Метрика | Baseline | Candidate | Δ | Статус | Кейсы |",
             "|---|---:|---:|---:|---|---:|"]
    for name, row in doc["metrics"].items():
        old, new = [display(row[k], row["unit"]) for k in ("baseline", "candidate")]
        arrow = "↑" if row["direction"] == "up" else "↓"
        delta = "—"
        if row["delta"] is not None:
            delta = f"{row['delta_pp']:+.2f} п.п." if row["unit"] == "ratio" else f"{row['delta']:+.6g}"
        lines.append(f"| {name} {arrow} | {old} | {new} | {delta} | {row['status']} | {row['paired_cases']} |")
    for group, rows in doc["cases"].items():
        lines.extend(["", f"## {group}", ""])
        for row in rows:
            text = ", ".join(row["metrics"]) if group in ("improved", "degraded") else ""
            lines.append(f"- {row['id']} / {row['repeat']} {text}")
    lines.extend(["", "Кейс с разнонаправленными изменениями входит в обе группы.",
                  "Потерянные и появившиеся наблюдения указаны в JSON в lost и gained."])
    return lines


def main(argv=None):
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("baseline", type=Path)
    cmd.add_argument("candidate", type=Path)
    cmd.add_argument("--component", choices=COMPONENTS, default="retrieval")
    args = cmd.parse_args(argv)
    try:
        doc = compare(read(args.baseline), read(args.candidate), args.component)
        folder = save_report("comparison", doc, report(doc))
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        cmd.error(str(exc) if type(exc) is ValueError else "Проверьте оба файла evaluation.json.")
    print(folder / "comparison.json")
    return folder


if __name__ == "__main__":
    main()
