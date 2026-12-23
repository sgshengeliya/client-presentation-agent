"""Оценка offline по умолчанию. Внешние запросы доступны только в live --confirm-live."""
import argparse
import csv
import hashlib
import io
import json
import platform
import sys
from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import ModuleType
from unittest.mock import patch
from uuid import uuid4

from pptx import Presentation

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from tasks.task2 import task2_content as safe, task2_context as ctx, task2_data as data
from tasks.task2 import task2_gigachat as api, task2_plan as plan, task2_pptx as slides
from tasks.task2 import task2_retrieval as current
from tasks.task3 import metrics as m

OUTPUT = ROOT / "output/task3"
REFERENCE = HERE / "local/reference.json"
SEARCH = dict(product_pool=100, news_pool=50, company_boost=8, title_boost=3, collapse="event_id")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(obj):
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def load_selector(path=None, sha256=None):
    """Только доверенные локальные файлы. Проверяем именно те байты, которые исполняем."""
    if not path:
        return current
    source = path.read_bytes()
    if not sha256:
        meta = path.with_name("before.json")
        if not meta.is_file():
            raise ValueError("Укажите --sha256 для доверенной версии retrieval.")
        sha256 = read(meta)["versions"]["retrieval_sha256"]
    if digest(source) != sha256:
        raise ValueError("Контрольная сумма retrieval не совпадает.")
    module = ModuleType("tasks.task2.external_retrieval")
    module.__package__ = "tasks.task2"
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def save_report(kind, document, lines):
    stamp = datetime.now(timezone.utc)
    folder = OUTPUT / f"{stamp:%Y%m%dT%H%M%S_%fZ}_{kind}_{uuid4().hex[:6]}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    document["created_utc"] = stamp.isoformat()
    (folder / f"{kind}.json").write_text(json.dumps(document, ensure_ascii=False, indent=2,
                                                  allow_nan=False) + "\n", encoding="utf-8")
    (folder / f"{kind}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def display(value, unit):
    if value is None:
        return "—"
    return f"{100 * value:.2f}%" if unit == "ratio" else f"{value:.4f}".rstrip("0").rstrip(".")


def synthetic(case, dataset, selector, k):
    kind, expected = case["kind"], case["expected"]
    metrics = {}
    if kind == "products":
        selected = selector.select_products(dataset["catalog"], case["note"], limit=k)
        actual = {p["key"]: p["conditional"] for p in selected}
        ref = dict(products=[dict(key=x, grade=1, conditional=v) for x, v in expected.items()],
                   forbidden_products=case["forbidden_products"])
        metrics = m.products(selected, ref, k, graded=False)
        passed = (len(selected) == len(actual) == min(k, len(expected))
                  and actual.items() <= expected.items())
        metrics["product_case_success"] = m.score(passed)
    elif kind == "news":
        pool = {doc["key"]: doc for doc in dataset["news_pool"]}
        selected = selector.select_news(case["client"], [pool[x] for x in case["pool"]], limit=k)
        actual = [x["event_id"] for x in selected]
        metrics = m.ranking("news", actual, dict.fromkeys(expected, 1), k, graded=False)
        passed = len(set(actual)) == len(actual) == min(k, len(expected)) and set(actual) <= set(expected)
    elif kind == "resolve":
        try:
            actual = data.resolve_client(case["query"], dataset["clients"])
        except ValueError as exc:
            actual = ("unknown_client" if str(exc).startswith("Укажи клиента") else
                      "ambiguous_client" if str(exc).startswith("Выбери одного") else "unexpected_error")
        passed = actual == expected
    elif kind == "response":
        product = dict(key=case["product"], conditional=case["conditional"], evidence="")
        materials = ctx.minimize(dict(profile="", products=[product]))
        ctx.check_allowed(materials)
        metrics = m.response(case["content"], materials)
        actual = "accepted"
        try:
            plan.validate(case["content"], materials)
        except plan.ValidationError as exc:
            actual = exc.code
        passed = actual == expected
    elif kind in ("claim", "privacy"):
        try:
            if kind == "claim":
                safe.check_text(case["text"])
            else:
                safe.check_private_fragments(dict(note=case["note"], products=[]), [case["text"]])
            actual = "accepted"
        except ValueError:
            actual = "reject"
        passed = actual == expected
    elif kind == "layout":
        from tasks.task2.test_pptx import example
        result = example(**case["args"])
        text = case["prefix"] + case["fragment"] * case["repeat"] + case["suffix"]
        result[case["field"]] = text
        with TemporaryDirectory() as temp:
            path = slides.generate_synthetic_pptx(result, Path(temp) / "slides.pptx")
            metrics = m.presentation(path, result, dict(status="ok", pptx_status="ok"))
            pages = ["".join(s.text for s in page.shapes if s.name == expected["role"])
                     for page in Presentation(path).slides]
        actual = dict(pages=sum(bool(p) for p in pages), exact_text="".join(pages) == text,
                      inside_slide=metrics["inside_slide"]["value"] == 1)
        passed = (actual["pages"] >= expected["min_pages"] and actual["exact_text"] == expected["exact_text"]
                  and actual["inside_slide"] == expected["inside_slide"]
                  and metrics["pptx_integrity_rate"]["value"] == 1)
    else:
        raise ValueError("Неизвестный тип синтетического кейса.")
    metrics.update(case_success=m.score(passed), error_rate=m.score(not passed, down=True))
    return dict(id=case["id"], kind=kind, status="passed" if passed else "failed",
                expected=expected, actual=actual, metrics=metrics)


def event_links(dataset):
    path = ROOT / "output/news_enriched.csv"
    if not path.exists() or digest(path.read_bytes()) != dataset.get("source_sha256", {}).get("output/news_enriched.csv"):
        return None
    with path.open(encoding="utf-8-sig") as file:
        return {r["news_id"]: r["event_id"] for r in csv.DictReader(file)}


def assess_retrieval(context, case, k, links):
    events = {e["event_id"] for e in case["events"]}
    ids = [n.get("event_id") for n in context["news"][:k]]
    return dict(metrics=m.retrieval(context, case, k, links),
                products=[{"key": p["key"], "conditional": p.get("conditional")} for p in context["products"][:k]],
                events=ids, unjudged=[x for x in ids if x not in events and not case["news_complete"]])


def retrieve_case(case, index, clients, selector, k, links, replay=None):
    """Фиксируем входы селекторов, повторно используем порядок без копирования заметок в отчёт."""
    start = perf_counter()
    client = data.resolve_client(case["query"], clients)
    profiles = current.fetch(index, "profile", client)
    notes = [x for x in current.fetch(index, "note", client) if len(x["clients"]) <= 1]
    if len(profiles) != 1 or not profiles[0]["body"].strip() or not notes:
        raise ValueError("Недостаточно материалов для retrieval.")
    profile = profiles[0]["body"]
    note = "\n".join(x["body"] for x in notes)
    catalog = current.fetch(index, "product", query=profile + " " + note)
    _, pool = current.search_news(index, client, limit=SEARCH["news_pool"])
    if replay:
        for name, items in (("catalog", catalog), ("pool", pool)):
            positions = {key: i for i, key in enumerate(replay["order"][name])}
            items.sort(key=lambda x: positions[x["key"]])
    fingerprint = digest([client, profile, note, catalog, pool])
    if replay and replay["input_sha256"] != fingerprint:
        raise ValueError("Изменились входы селекторов.")
    before = perf_counter()
    context = dict(client=client, products=selector.select_products(catalog, note, limit=k),
                   news=selector.select_news(client, pool, limit=k))
    stop = perf_counter()
    row = assess_retrieval(context, case, k, links)
    failed = client != case["expected_client"]
    row["metrics"].update(selector_seconds=m.score(stop - before, unit="seconds", down=True),
                          retrieval_seconds=m.score(stop - start, unit="seconds", down=True),
                          error_rate=m.score(failed, down=True))
    return dict(row, id=case["id"], status="failed" if failed else "ok", input_sha256=fingerprint,
                order={"catalog": [p["key"] for p in catalog], "pool": [n["key"] for n in pool]})


def saved(folder, dataset, k=3, links=None, case=None):
    diagnostics = []

    def artifact(name):
        try:
            obj = read(folder / name)
            if isinstance(obj, dict):
                return obj
        except FileNotFoundError:
            diagnostics.append("missing:" + name)
            return None
        except (OSError, ValueError):
            pass
        diagnostics.append("invalid:" + name)
        return None

    run = artifact("run.json") or {}
    context = artifact("retrieval.json")
    result = artifact("plan.json")
    path = folder / "presentation.pptx"
    if not path.is_file():
        diagnostics.append("missing:presentation.pptx")
    client = (context or result or {}).get("client") or run.get("query")
    if case is None:
        case = next((x for x in dataset["cases"] if x["expected_client"] == client), None)
    if not case:
        diagnostics.append("no_reference")
    row = dict(id=case["id"] if case else "unknown-" + digest(client or str(folder))[:10],
               status=run.get("status", "unknown"), diagnostics=diagnostics,
               run_id=folder.name, error_stage=run.get("error_stage"),
               conditions={key: run.get(key) for key in ("index", "model", "prompt_version",
                           "content_version", "context_version", "pptx_version", "parameters", "max_attempts",
                           "retrieval_sha256")})
    if context and case:
        try:
            row.update(assess_retrieval(context, case, k, links))
        except (KeyError, TypeError, AttributeError):
            diagnostics.append("invalid_fields:retrieval.json")
    metrics = row.setdefault("metrics", {})
    metrics.update(m.performance(run))
    try:
        metrics.update(m.generation(run, context, result))
    except (KeyError, TypeError, AttributeError, IndexError):
        diagnostics.append("invalid_fields:plan_or_context")
        metrics.update(m.generation(run, None, None))
        metrics["plan_validity"] = m.score(0 if result else None)
    metrics.update(m.presentation(path, result, run, case["required"] if case else None, context))
    if metrics["pptx_integrity_rate"]["value"] == 0:
        diagnostics.append("invalid_pptx")
    if case and any(x.get("client") != case["expected_client"] for x in (context, result) if x):
        diagnostics.append("wrong_client")
        metrics.update(error_rate=m.score(1, down=True), pptx_generation_success_rate=m.score(0))
    for name, obj in (("retrieval", context), ("plan", result)):
        if obj:
            row[name + "_sha256"] = digest(obj)
    row["generation_mode"] = run.get("generation_mode")
    row["fallback_status"] = run.get("fallback_status")
    row["attempts"] = [dict(status=a.get("status"), validation=(a.get("validation") or {}).get("code"),
                            fallback_fields=a.get("fallback_fields")) for a in run.get("attempts") or []]
    return row


def live(case, dataset, k, links, *, confirmed=False):
    """Однопоточный CLI. Наблюдатели снимаются даже при ошибке штатного run()."""
    if not confirmed:
        raise ValueError("Для live требуется --confirm-live.")
    observed, calls, raw = {}, [], []
    original_save, original_call, original_parse = api.save_json, api.call, api.parse_response
    folder = context = None

    def capture(path, obj):
        nonlocal folder, context
        folder = path.parent
        if path.name == "retrieval.json":
            context = obj
        return original_save(path, obj)

    def call(endpoint, auth, body=None):
        if body is not None:
            _, materials = plan.prepare(context)
            expected = api.build_payload(materials, body["model"])
            if "/v1/chat/completions" in calls:
                expected["messages"][0]["content"] += "\n" + api.RETRY_INSTRUCTION
            observed["request_privacy_violation_rate"] = m.score(body != expected, down=True)
            if body != expected:
                raise ValueError("Неожиданный формат запроса.")
        calls.append(endpoint)
        return original_call(endpoint, auth, body) if body is not None else original_call(endpoint, auth)

    def parse(result, materials, **kwargs):
        observation = {}
        raw.append(observation)
        try:
            text = result["choices"][0]["message"]["content"]
        except (TypeError, KeyError, IndexError):
            text = None
        if isinstance(text, str):
            observation.update(m.response(text, materials))
            observation["raw_privacy_violation_rate"] = m.score(
                not m.passes(safe.check_private_fragments, context, [text]), down=True, kind="heuristic")
            if len(raw) == 1:
                observed.update(observation)
        answer = original_parse(result, materials, **kwargs)
        observation["corrected_strict_validity"] = m.score(
            m.passes(plan.validate, json.dumps(answer), materials))
        observed["corrected_strict_validity"] = observation["corrected_strict_validity"]
        return answer

    start = perf_counter()
    with (patch.object(api, "save_json", capture), patch.object(api, "call", call),
          patch.object(api, "parse_response", parse), redirect_stdout(io.StringIO())):
        try:
            folder = api.run(case["query"]).parent
        except api.RunError:
            pass
    if folder:
        row = saved(folder, dataset, k, links, case)
    else:
        row = dict(id=case["id"], status="failed", diagnostics=["before_run_log"],
                   metrics=m.performance(dict(status="failed", attempts=[], elapsed_seconds=perf_counter() - start)))
        row["metrics"]["pptx_generation_success_rate"] = m.score(0)
    row["metrics"].update(observed, http_calls=m.score(len(calls), down=True, unit="calls"))
    row["observations"] = raw
    return row


def manifest(mode, dataset, selector, k, index):
    # В сохранённых запусках версии берём исключительно из их журналов.
    modules = {"data": data, "retrieval": selector, "plan": plan, "content": safe, "context": ctx,
               "pptx": slides, "gigachat": api}
    versions = {} if mode == "saved" else {name: digest(Path(mod.__file__).read_bytes())
                                          for name, mod in modules.items()}
    if versions:
        versions["index_code"] = digest((ROOT / "tasks/task2/task2_index.py").read_bytes())
        versions.update(prompt_version=plan.PROMPT_VERSION, prompt=digest(plan.SYSTEM),
                        context_version=ctx.VERSION, content_version=safe.VERSION, pptx_version=slides.VERSION)
    font = slides._font(16, False)
    return dict(mode=mode, dataset=dataset["version"], dataset_sha256=digest(dataset), k=k,
                metrics_version="metrics-v1.1",
                metrics_sha256=digest(Path(m.__file__).read_bytes()), evaluator_sha256=digest(Path(__file__).read_bytes()),
                versions=versions, agent_id=digest(versions) if versions else None,
                index=index, search=SEARCH if mode in ("retrieval", "live") else None,
                python=platform.python_version(), font=list(font.getname()) if font else None)


def report(doc):
    meta = doc["manifest"]
    lines = ["# Оценка агента", "", f"Режим {meta['mode']} · {meta['dataset']} · K = {meta['k']}",
             "", "| Кейс | Статус | Диагностика |", "|---|---|---|"]
    for row in doc["cases"]:
        notes = row.get("diagnostics", []) + ([row["error_stage"]] if row.get("error_stage") else [])
        if row.get("unjudged"):
            notes.append(f"Без разметки событий — {len(row['unjudged'])}")
        lines.append(f"| {row['id']} / {row['repeat']} | {row['status']} | {', '.join(notes)} |")
    lines += ["", "| Метрика | Тип | Macro | Micro | Есть / пропуск | Причины |",
              "|---|---|---:|---:|---:|---|"]
    for name, a in doc["metrics"].items():
        val = display(a["value"], a["unit"])
        micro = display(a.get("micro"), a["unit"])
        arrow = "↑" if a["direction"] == "up" else "↓"
        reasons = ", ".join(f"{r} × {n}" for r, n in a["reasons"].items())
        lines.append(f"| {name} {arrow} | {a['type']} | {val} | {micro} | "
                     f"{a['applicable']} / {a['skipped']} | {reasons} |")
    lines += ["", "Показатели proxy и геометрия приблизительны. Полнота по пулу ограничена разметкой.",
              "Для истории показана сводка наблюдений. Версии каждого запуска указаны в JSON."]
    return lines


def evaluate(args):
    mode, k = args.mode, args.k
    if mode == "live" and not args.confirm_live:
        raise ValueError("Для live требуется --confirm-live.")
    if mode == "synthetic":
        dataset = read(HERE / "synthetic.json")
    elif mode == "saved" and not REFERENCE.is_file():
        dataset = dict(version="no_reference", cases=[])
    else:
        dataset = read(REFERENCE)
    selector = load_selector(getattr(args, "retrieval_module", None), getattr(args, "sha256", None))
    links = event_links(dataset) if mode != "synthetic" else None
    index = None
    cases = dataset["cases"]
    replay = {}
    if mode == "saved":
        cases = args.folders
    if mode == "live":
        chosen = set(args.cases)
        cases = [c for c in cases if c["id"] in chosen]
        if len(cases) != len(args.cases) or len(cases) > args.limit:
            raise ValueError("Проверьте ID кейсов, повторы и лимит live.")
    if mode in ("live", "retrieval"):
        for filename, sha in dataset["source_sha256"].items():
            if digest((ROOT / filename).read_bytes()) != sha:
                raise ValueError("Источники изменились. Проверьте версию эталона.")
    if mode == "retrieval":
        index, clients = current.open_index()
        if args.replay:
            past = read(args.replay)
            prev = past["manifest"]
            if (prev["mode"], prev["dataset_sha256"], prev["index"], prev["k"]) != (
                    mode, digest(dataset), index, k):
                raise ValueError("Несовместимый снимок retrieval.")
            replay = {row["id"]: row for row in past["cases"]}
            if set(replay) != {c["id"] for c in cases}:
                raise ValueError("В снимке другой состав кейсов.")
    rows, repeats = [], Counter()
    for i, case in enumerate(cases, 1):
        try:
            if mode == "synthetic":
                row = synthetic(case, dataset, selector, k)
            elif mode == "retrieval":
                row = retrieve_case(case, index, clients, selector, k, links, replay.get(case["id"]))
            elif mode == "saved":
                row = saved(case, dataset, k, links)
            else:
                row = live(case, dataset, k, links, confirmed=args.confirm_live)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError, IndexError) as exc:
            # Не выводим текст исключения, в нём могут быть входные данные.
            row = dict(id=case["id"] if mode != "saved" else f"saved-{i}", status="failed",
                       diagnostics=["evaluation_error:" + type(exc).__name__],
                       metrics={"error_rate": m.score(1, down=True)})
            if mode == "synthetic":
                row.update(expected=case["expected"], actual=None)
                row["metrics"]["case_success"] = m.score(0)
        repeats[row["id"]] += 1
        row["repeat"] = repeats[row["id"]]
        for name, item in row["metrics"].items():
            item["name"] = name
        rows.append(row)
    if mode != "synthetic":
        definitions = {name: item for row in rows for name, item in row["metrics"].items()}
        for row in rows:
            for name, item in definitions.items():
                if name not in row["metrics"]:
                    row["metrics"][name] = dict(m.score(reason="missing_inputs", kind=item["type"],
                        unit=item["unit"], down=item["direction"] == "down"), name=name)
    doc = dict(manifest=manifest(mode, dataset, selector, k, index), cases=rows, metrics=m.aggregate(rows))
    if mode in ("saved", "live"):
        doc["by_status"] = {s: m.aggregate([r for r in rows if r["status"] == s])
                            for s in sorted({r["status"] for r in rows})}
    if mode == "live":
        doc["manifest"]["limit"] = args.limit
    return save_report("evaluation", doc, report(doc))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("synthetic", "retrieval", "saved", "live"):
        cmd = modes.add_parser(mode, allow_abbrev=False)
        cmd.add_argument("--k", type=int, default=3)
        if mode in ("synthetic", "retrieval"):
            cmd.add_argument("--retrieval-module", type=Path, help="Доверенный модуль для select_products и select_news")
            cmd.add_argument("--sha256", help="По умолчанию из соседнего before.json")
        if mode == "retrieval":
            cmd.add_argument("--replay", type=Path, help="evaluation.json с порядком кандидатов")
        if mode == "saved":
            cmd.add_argument("folders", type=Path, nargs="+")
        if mode == "live":
            cmd.add_argument("--cases", nargs="+", required=True)
            cmd.add_argument("--limit", type=int, default=1)
            cmd.add_argument("--confirm-live", action="store_true")
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("K должен быть положительным.")
    if args.mode == "live" and not args.confirm_live:
        parser.error("Внешние вызовы отключены. Для live требуется --confirm-live.")
    try:
        folder = evaluate(args)
    except FileNotFoundError as exc:
        parser.error(f"Нет обязательного файла {Path(exc.filename).name}.")
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc) if type(exc) is ValueError else
                     f"Проверьте входные файлы и доступность локального индекса ({type(exc).__name__}).")
    print(folder / "evaluation.json")
    return folder


if __name__ == "__main__":
    main()
