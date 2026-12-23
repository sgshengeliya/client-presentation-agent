"""Метрики задания 3. Не вызывает поиск и генерацию."""
import json
import math
import re
from collections import Counter, defaultdict
from statistics import mean, median
from urllib.parse import urlsplit
from zipfile import ZipFile
from xml.etree import ElementTree

from pptx import Presentation
from pptx.enum.text import MSO_AUTO_SIZE

from tasks.task2 import task2_content as safe, task2_plan as plan, task2_pptx as slides


def score(value=None, denominator=1, *, down=False, kind="automatic", unit="ratio", reason=None):
    if reason is None:
        if value is None:
            reason = "missing"
        elif not denominator:
            reason = "not_applicable"
    available = reason is None
    return dict(value=float(value) / denominator if available else None,
                numerator=float(value) if available and unit == "ratio" else None,
                denominator=denominator if available and unit == "ratio" else None,
                direction="down" if down else "up", type=kind, unit=unit,
                applicable=int(available), skipped=int(not available), reason=reason)


def aggregate(cases):
    """Macro по кейсам (сначала среднее повторов), micro по числителям и знаменателям."""
    groups = defaultdict(list)
    for case in cases:
        for name, item in case["metrics"].items():
            groups[name].append((case["id"], item))
    result = {}
    for name, entries in groups.items():
        first = entries[0][1]
        values = defaultdict(list)
        reasons = Counter()
        for key, item in entries:
            if item["value"] is None:
                reasons[item["reason"]] += 1
            else:
                values[key].append(item["value"])
        valid = [item for _, item in entries if item["value"] is not None]
        summary = {k: first[k] for k in ("direction", "type", "unit")}
        summary.update(name=name, applicable=len(valid), skipped=sum(reasons.values()),
                       case_count=len(values), reasons=dict(reasons),
                       reason=None if valid else next(iter(reasons)) if len(reasons) == 1 else "multiple",
                       value=mean(mean(v) for v in values.values()) if values else None)
        if valid and first["unit"] == "ratio":
            num = sum(v["numerator"] for v in valid)
            den = sum(v["denominator"] for v in valid)
            summary.update(numerator=num, denominator=den, micro=num / den if den else None)
        elif valid:
            samples = [v["value"] for v in valid]
            summary.update(total=sum(samples), median=median(samples))
        result[name] = summary
    return result


def ranking(prefix, ids, grades, k=3, *, complete=True, allow_empty=False, graded=True):
    """Повторы занимают места с нулевым выигрышем. Неизвестные события требуют проверки."""
    if k < 1:
        raise ValueError("K должен быть положительным")
    top = ids[:k]
    n = len(top)
    missing_id = any(not key for key in top)
    unknown = [x for x in top if not complete and x not in grades]
    seen, gains = set(), []
    for key in top:
        gains.append(0 if key in seen else grades.get(key, 0))
        seen.add(key)
    hits = sum(g > 0 for g in gains)
    relevant = sum(g > 0 for g in grades.values())
    reason = "missing_id" if missing_id else "unjudged" if unknown else None
    if not n and not complete and allow_empty:
        reason = "optional_empty"

    def dcg(values):
        return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(values))

    ideal = dcg(sorted(grades.values(), reverse=True)[:k])
    precision = score(hits, n, reason=reason)
    if not n and relevant and not reason:
        precision = score(0)
        precision["denominator"] = 0  # условный ноль только для macro
    out = {
        prefix + "_precision": precision,
        prefix + "_recall": score(hits, relevant, reason=reason if complete else "incomplete_reference"),
        prefix + ("_ndcg" if complete else "_ndcg_pool"):
            score(dcg(gains), ideal, reason=reason if graded else "binary_reference"),
    }
    if complete and not relevant:
        out[prefix + "_empty_accuracy"] = score(not n)
    if prefix == "news":
        out["duplicate_event_rate"] = score(n - len(seen), n, down=True,
                                            reason="missing_id" if missing_id else None)
        if not complete:
            out["news_judged"] = score(n - len(unknown), n)
            out["news_recall_pool"] = score(hits, relevant, reason=reason)
            out["news_precision_judged"] = score(hits, n - len(unknown))
    return out


def products(items, ref, k=3, *, graded=True):
    ids = [p["key"] for p in items[:k]]
    grades = {p["key"]: p["grade"] for p in ref["products"]}
    out = ranking("product", ids, grades, k, graded=graded)
    forbidden = set(ref["forbidden_products"])
    bans = sum(x in forbidden for x in ids)
    reason = None if forbidden else "no_prohibitions"
    out["forbidden_product_rate"] = score(bans, len(ids), down=True, reason=reason)
    out["forbidden_case_rate"] = score(bans > 0, down=True, reason=reason)
    if "not_recommended" in ref:
        out["low_priority_rate"] = score(sum(x in ref["not_recommended"] for x in ids), len(ids), down=True)
        catalog = set(grades).union(ref["unsubstantiated"])
        out["unknown_product_rate"] = score(sum(x not in catalog for x in ids), len(ids), down=True)
    actual = {}
    for p in items[:k]:
        actual.setdefault(p["key"], p.get("conditional"))
    matches = [actual[p["key"]] is p["conditional"] for p in ref["products"]
               if p["grade"] and p["key"] in actual and type(p["conditional"]) is bool]
    out["conditional_accuracy"] = score(sum(matches), len(matches))
    return out


def retrieval(context, ref, k, links=None):
    out = {"client_accuracy": score(context["client"] == ref["expected_client"])}
    out.update(products(context["products"], ref, k))
    items = context["news"][:k]
    ids = [x.get("event_id") for x in items]
    grades = {x["event_id"]: x["grade"] for x in ref["events"]}
    out.update(ranking("news", ids, grades, k, complete=ref["news_complete"],
                       allow_empty=ref["allow_no_news"]))
    if links is not None:
        correct = sum(bool(x.get("event_id")) and links.get(str(x["key"])) == x["event_id"]
                      for x in items)
        out["news_link_accuracy"] = score(correct, len(items))
    else:
        out["news_link_accuracy"] = score(reason="missing_event_mapping")
    return out


def performance(run):
    attempts = run.get("attempts")
    count = len(attempts) if isinstance(attempts, list) else None
    status = run.get("status")
    out = {"error_rate": score(status == "failed" if status in ("ok", "failed") else None, down=True),
           "api_calls": score(count, down=True, unit="calls"),
           "retry_count": score(max(count - 1, 0) if count is not None else None, down=True, unit="calls")}

    def numeric(v):
        return type(v) in (float, int) and v >= 0 and math.isfinite(v)

    for name in ("elapsed_seconds", "retrieval_seconds", "pptx_seconds"):
        v = run.get(name)
        out[name] = score(v if numeric(v) else None, down=True, unit="seconds")
    for field, name in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"),
                        ("total_tokens", "total_tokens"), ("seconds", "generation_seconds")):
        seconds = field == "seconds"
        values = [(a if seconds else a.get("usage") or {}).get(field) for a in attempts or []]
        total = sum(values) if values and all(map(numeric, values)) else None
        if name == "total_tokens" and numeric(run.get(name)):
            total = run[name]
        out[name] = score(total, down=True, unit="seconds" if seconds else "tokens")
    return out


def passes(function, *args, **kwargs):
    try:
        function(*args, **kwargs)
        return True
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return False


def response(text, materials):
    """Только для наблюдаемого message.content, до замены вопросов."""
    schema = plan.schema_for(materials)["properties"]
    try:
        obj = json.loads(text, object_pairs_hook=lambda pairs: plan.unique_fields(pairs, schema))
        valid = isinstance(obj, dict) and set(obj) == set(schema) and all(
            isinstance(obj[k], str) and obj[k].strip() and len(obj[k]) <= s["maxLength"]
            for k, s in schema.items())
    except (ValueError, TypeError):
        obj, valid = {}, False
    filled = sum(isinstance(obj, dict) and isinstance(obj.get(k), str) and bool(obj[k].strip())
                 for k in schema)
    return {"json_validity_rate": score(valid), "raw_strict_validity": score(passes(plan.validate, text, materials)),
            "raw_completeness": score(filled, len(schema))}


def generation(run, context, result):
    attempts = run.get("attempts") or []
    accepted = next((a for a in reversed(attempts) if a.get("status") == "ok"), {})
    full = run.get("fallback_used")
    if type(full) is not bool:
        mode = run.get("generation_mode")
        full = mode == "local_fallback" if mode in ("gigachat", "local_fallback") else None
    fields = accepted.get("fallback_fields")
    reason = "full_fallback" if full else "missing" if not isinstance(fields, list) or not result else None
    replaced = len({v for v in fields or [] if result and re.fullmatch(r"ask_\d+", v)
                    and int(v[4:]) < len(result["products"])})
    if run.get("attempts") == []:
        full = None
    out = {"full_fallback_rate": score(full, down=True),
           "field_replacement_rate": score(replaced, len(result["products"]) if result else 0,
                                           down=True, reason=reason)}
    for name in ("json_validity_rate", "raw_strict_validity", "raw_completeness",
                 "corrected_strict_validity", "raw_privacy_violation_rate", "request_privacy_violation_rate"):
        out[name] = score(reason="not_recorded", down="privacy" in name,
                          kind="heuristic" if name == "raw_privacy_violation_rate" else "automatic")
    for name in ("groundedness", "question_relevance", "unsupported_claim_rate"):
        out[name] = score(reason="expert_required", kind="expert", down=name == "unsupported_claim_rate")
    out["plan_validity"] = score(passes(slides.validate_plan, result) if result else None)
    if context and result and "note" in context and "products" in context:
        out["privacy_violation_rate"] = score(not passes(safe.check_private_overlap, context, result),
                                              down=True, kind="heuristic")
    else:
        out["privacy_violation_rate"] = score(down=True, kind="heuristic", reason="missing_inputs")
    for name in ("groundedness_proxy", "question_relevance_proxy", "unsupported_claim_proxy",
                 "content_completeness"):
        out[name] = score(reason="missing_inputs", down=name == "unsupported_claim_proxy",
                          kind="automatic" if name == "content_completeness" else "heuristic")
    if not context or not result:
        return out
    try:
        facts, materials = plan.prepare(context)
    except (KeyError, ValueError, TypeError, AttributeError):
        return out
    present = [bool(result.get(k)) for k in ("client", "profile", "focus", "news_status")]
    supported = [result.get(k) == facts[k] for k in ("client", "profile", "news_status")]
    actual = {p["name"]: p for p in result["products"]}
    expected = {p["name"]: p for p in facts["products"]}
    for p in result["products"]:
        supported.append(p["name"] in expected and all(p.get(k) == v for k, v in expected[p["name"]].items()))
    topics, seen, questions = materials["topics"], set(), []
    for i, key in enumerate(expected):
        p = actual.get(key, {})
        present.extend([bool(p.get(k)) for k in ("name", "reason", "question")])
        present.append(type(p.get("conditional")) is bool)
        q = " ".join(p.get("question", "").split())
        questions.append(q.casefold() not in seen and passes(plan.check_meaning, f"ask_{i}", q, topics))
        seen.add(q.casefold())
    news = {n["event_id"]: n for n in result["news"]}
    for n in facts["news"]:
        present.extend(bool(news.get(n["event_id"], {}).get(k)) for k in ("summary", "source"))
    supported.extend(n in facts["news"] for n in result["news"])
    out.update(content_completeness=score(sum(present), len(present)),
               groundedness_proxy=score(sum(supported), len(supported), kind="heuristic"),
               question_relevance_proxy=score(sum(questions), len(questions), kind="heuristic"))
    texts = [result["focus"], result["profile"]]
    texts.extend(p[k] for p in result["products"] for k in ("question", "reason"))
    texts.extend(n["summary"] for n in result["news"])
    out["unsupported_claim_proxy"] = score(sum(not passes(safe.check_text, t) for t in texts),
                                           len(texts), down=True, kind="heuristic")
    return out



def layout(prs):
    """Рамки проверяются по координатам. Для текста используем те же шрифты, что и агент."""
    good = inside = 0
    overflow = []
    small = {"Источник", "Подпись", "Номер слайда", "Номер продукта", "Условность", "Раздел"}
    for i, slide in enumerate(prs.slides, 1):
        title = slide.shapes.title
        ok = prs.slide_width * 9 == prs.slide_height * 16 and title is not None and bool(title.text.strip())
        bounded = True
        boxes, numbers = [], []
        for shape in slide.shapes:
            l, t = shape.left, shape.top
            r, b = l + shape.width, t + shape.height
            bounded &= 0 <= l < r <= prs.slide_width and 0 <= t < b <= prs.slide_height
            if not shape.has_text_frame or not shape.text:
                continue
            if shape.name == "Номер слайда":
                numbers.append(shape.text)
            ok &= not any(l < x2 and x1 < r and t < y2 and y1 < b for x1, y1, x2, y2 in boxes)
            boxes.append((l, t, r, b))
            frame = shape.text_frame
            ok &= frame.auto_size == MSO_AUTO_SIZE.NONE
            fonts = {(run.font.name, run.font.size.pt if run.font.size else 0, bool(run.font.bold))
                     for p in frame.paragraphs for run in p.runs if run.text}
            ok &= bool(fonts) and all(size >= (12 if shape.name in small else 16) for _, size, _ in fonts)
            if len(fonts) != 1:
                continue
            face, size, bold = fonts.pop()
            if face != slides.FONT or size < 1:
                continue
            font = slides._font(round(size), bold)
            if font is None:
                continue
            w = shape.width.pt - frame.margin_left.pt - frame.margin_right.pt
            h = shape.height.pt - frame.margin_top.pt - frame.margin_bottom.pt
            block = slides.Block(shape.name, shape.text, round(size), bold)
            overflow.append(block.height(w) - block.padding > h + 0.1 or
                            any(font.getlength(token) / 4 > w for token in shape.text.split()))
        numbered = numbers == [f"{i:02d}"]
        inside += bounded
        good += ok and bounded and numbered
    return {"layout_consistency": score(good, len(prs.slides), kind="heuristic"),
            "inside_slide": score(inside, len(prs.slides)),
            "text_overflow_rate": score(sum(overflow), len(overflow), down=True, kind="heuristic",
                                        reason=None if overflow else "unavailable_font")}


def coverage(prs, result, required):
    """Карточки связываем по видимым номерам. Текст продолжений склеиваем до нормализации."""
    blocks = defaultdict(list)
    links = defaultdict(list)
    titles = []
    for slide in prs.slides:
        title = slide.shapes.title
        heading = title.text if title is not None else ""
        titles.append(heading)
        section = heading if heading in ("Финансовые продукты", "Актуальные события", "Профиль клиента") else ""
        card = ""
        for shape in slide.shapes:
            if not shape.has_text_frame or not shape.text:
                continue
            if shape.name in ("Номер продукта", "Номер события"):
                card = shape.text.split()[0]
            key = section, card, shape.name
            blocks[key].append(shape.text)
            if shape.name == "Источник":
                links[key].extend(run.hyperlink.address for p in shape.text_frame.paragraphs for run in p.runs)

    def matches(section, card, role, text):
        actual = "".join(blocks[section, card, role])
        return bool(text) and actual.split() == text.split()

    closing = "Перейдём к обсуждению"
    sections = {"title": bool(titles and result["client"].startswith(titles[0]) and titles[0]),
                "profile": "Профиль клиента" in titles, "products": "Финансовые продукты" in titles,
                "news": "Актуальные события" in titles and bool(result["news"]),
                "closing": titles[-1:] == [closing] and titles.count(closing) == 1}
    status = matches("Профиль клиента", "", "Статус новостей",
                     "В доступных материалах релевантные новости не найдены")
    sections["news_or_empty_status"] = sections["news"] or (
        not result["news"] and status and "Актуальные события" not in titles)
    # Отделяем финальный слайд от титульного с теми же ролями фигур.
    def cover(role):
        return "".join(s.text for slide in list(prs.slides)[:-1] for s in slide.shapes
                       if s.has_text_frame and s.name == role and
                       slide.shapes.title is not None and slide.shapes.title.text not in
                       ("Финансовые продукты", "Актуальные события", "Профиль клиента")).split()

    units = [cover("Заголовок") == result["client"].split(), cover("Подзаголовок") == result["focus"].split(),
             matches("Профиль клиента", "", "О компании", result["profile"]),
             matches("Профиль клиента", "", "Тема встречи", result["focus"])]
    markers = []
    for i, p in enumerate(result["products"], 1):
        number = f"{i:02d}"
        for role, field in (("Название продукта", "name"), ("Обоснование", "reason"), ("Вопрос", "question")):
            units.append(matches("Финансовые продукты", number, role, p[field]))
        labels = blocks["Финансовые продукты", number, "Условность"]
        correct = bool(labels) == p["conditional"] and all(v == "Требует уточнения условий" for v in labels)
        markers.append(correct)
        if p["conditional"]:
            units.append(correct)
    for i, n in enumerate(result["news"], 1):
        number = f"{i:02d}"
        units.append(matches("Актуальные события", number, "Событие", n["summary"]))
        key = "Актуальные события", number, "Источник"
        source = n["source"].strip()
        if slides._is_web_url(source):
            units.append(bool(blocks[key]) and all(x == urlsplit(source).hostname for x in blocks[key])
                         and bool(links[key]) and all(x == source for x in links[key]))
        else:
            units.append(bool(blocks[key]) and ("".join(blocks[key]).split() == source.split()
                         or all(x == source for x in blocks[key])))
    if not result["news"]:
        units.append(status)
    return {"content_coverage": score(sum(units), len(units)),
            "conditional_labels": score(sum(markers), len(markers)),
            "required_slides_coverage": score(sum(sections[s] for s in required), len(required))}


def private_in_archive(path, context):
    fields = []
    with ZipFile(path) as archive:
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")):
                root = ElementTree.fromstring(archive.read(name))
                fields.append(" ".join(root.itertext()))
                fields.extend(value for node in root.iter() for value in node.attrib.values())
    return not passes(safe.check_private_fragments, context, fields)


def presentation(path, result, run, required=None, context=None):
    """Факт завершения по журналу отделён от состояния доступного файла."""
    status = run.get("pptx_status")
    out = {"pptx_attempt_success_rate": score(status == "ok" if status in ("ok", "failed") else None)}
    reason = "missing_pptx" if not path.is_file() else "missing_plan" if not result else "unreadable"
    for name in ("pptx_integrity_rate", "content_coverage", "required_slides_coverage", "conditional_labels",
                 "layout_consistency", "inside_slide", "text_overflow_rate", "pptx_privacy_violation_rate"):
        heuristic = name in ("layout_consistency", "text_overflow_rate", "pptx_privacy_violation_rate")
        out[name] = score(reason=reason, kind="heuristic" if heuristic else "automatic",
                          down=name in ("text_overflow_rate", "pptx_privacy_violation_rate"))
    if path.is_file():
        try:
            prs = Presentation(path)
        except Exception:  # Повреждение ZIP или его XML не прерывает оценку остальных файлов.
            if result:
                out["pptx_integrity_rate"] = score(0)
        else:
            if result:
                try:
                    slides.verify_pptx(path, result)
                except Exception:
                    out["pptx_integrity_rate"] = score(0)
                else:
                    out["pptx_integrity_rate"] = score(1)
            if context and "note" in context and "products" in context:
                try:
                    out["pptx_privacy_violation_rate"] = score(
                        private_in_archive(path, context), down=True, kind="heuristic")
                except ElementTree.ParseError:
                    out["pptx_privacy_violation_rate"]["reason"] = "invalid_xml"
            else:
                out["pptx_privacy_violation_rate"]["reason"] = "missing_inputs"
            try:
                out.update(layout(prs))
                if result:
                    sections = required or ["title", "profile", "products", "news_or_empty_status", "closing"]
                    out.update(coverage(prs, result, sections))
            except (ValueError, KeyError, TypeError, AttributeError, IndexError):
                pass  # Неизмеренные проверки сохранят явную причину.
    if run.get("status") in ("ok", "failed"):
        out["pptx_generation_success_rate"] = score(run["status"] == "ok" and out["pptx_integrity_rate"]["value"] == 1)
    else:
        out["pptx_generation_success_rate"] = score()
    return out

