"""Отбор материалов из OpenSearch для последующей генерации слайдов."""

import argparse
import re

if __package__:
    from .task2_data import client_pattern, load_data, resolve_client
    from .task2_index import index_name, prepare_documents, request, search_news
else:
    from task2_data import client_pattern, load_data, resolve_client
    from task2_index import index_name, prepare_documents, request, search_news


class InsufficientMaterials(RuntimeError):
    """Безопасная для вывода причина остановки при нехватке данных клиента."""


def open_index():
    """Вычисляем то же имя, что при загрузке, без повторной индексации."""
    data = load_data()
    docs = prepare_documents(*data)
    index = index_name(docs)
    if request("HEAD", f"/{index}") is None:
        raise RuntimeError("Индекс не найден. Запусти python tasks/task2/task2_index.py")
    if request("GET", f"/{index}/_count")["count"] != len(docs):
        raise RuntimeError("Индекс заполнен не полностью. Повтори загрузку через task2_index.py.")
    return index, data[0]


def fetch(index, kind, client=None, query=""):
    """Фильтр по типу и клиенту, ранжирование по тексту профиля и заметок."""
    filters = [{"term": {"kind": kind}}]
    if client:
        filters.append({"term": {"clients": client}})
    criteria = {"filter": filters}
    if query:
        criteria["should"] = [{"match": {"body": query}}]
    payload = {"size": 100, "query": {"bool": criteria}, "track_total_hits": True}
    result = request("POST", f"/{index}/_search", payload)
    hits = result["hits"]
    if result["timed_out"] or result["_shards"]["failed"] or hits["total"]["value"] > len(hits["hits"]):
        raise RuntimeError(f"OpenSearch вернул неполный набор документов типа {kind}.")
    return [hit["_source"] for hit in hits["hits"]]


# Правила для коротких внутренних заметок. Сохраняем исходную фразу с условиями.
LOW_PRIORITY = re.compile(
    r"не (?:стоит|является|выглядит|включать|ставить)|менее приоритет|"
    r"вторичн|лучше не|осторожно", re.I
)
CONDITIONAL = re.compile(
    r"\bесли\b|\bтолько\b|при наличии|после определения|дополнительн", re.I
)


def select_products(catalog, notes, limit=3):
    """Ищем подтверждение в заметках. Сначала берём идеи без дополнительных условий."""
    clauses = re.split(r"(?<=[.!?])\s+|;\s+|,\s+(?:а\s+)?(?=[A-Z])", notes)
    candidates = []
    for doc in catalog:
        name = doc["key"]
        pattern = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I)
        evidence = [s for s in clauses if pattern.search(s)]
        if not evidence or any(LOW_PRIORITY.search(s) for s in evidence):
            continue
        reason = evidence[0]
        candidates.append((clauses.index(reason), {
            "key": name, "body": doc["body"], "evidence": reason,
            "conditional": bool(CONDITIONAL.search(reason)),
        }))
    # Учитываем приоритет в заметке. Внутри одной фразы сохраняем порядок OpenSearch.
    candidates.sort(key=lambda pair: (pair[1]["conditional"], pair[0]))
    return [product for _, product in candidates[:limit]]


def select_news(client, pool, limit=3):
    """Убираем списки названий, вторичные упоминания и повторные события."""
    pattern = client_pattern(client)
    selected = []
    seen = set()
    for doc in pool:
        title = " ".join(doc["title"].split())
        text = " ".join(doc["body"].split())
        if not text or (text.endswith(":") and text.count(":") >= 2):
            continue
        if doc["company"] not in ("", "не определена", client):
            continue
        # Без разметки основной компании упоминание в общей новости неоднозначно.
        if doc["company"] != client and len(doc.get("clients", [])) > 1:
            continue
        # Для этой короткой ленты проверяем заголовок и начало публикации.
        if not (pattern.search(title) or pattern.search(text[:200])):
            continue
        if re.search(r"входит в группу|авиакомпания группы", text[:200], re.I):
            continue
        if doc["event_id"] in seen:
            continue
        seen.add(doc["event_id"])
        selected.append({
            "key": doc["key"], "event_id": doc["event_id"], "title": title,
            "body": text[:900], "source": doc["source"], "citations": doc["citations"],
        })
        if len(selected) == limit:
            break
    return selected


def retrieve(query, index, clients):
    """Получаем контекст для одного клиента. GigaChat здесь ещё не вызываем."""
    client = resolve_client(query, clients)
    profiles = fetch(index, "profile", client)
    profile = profiles[0].get("body") if len(profiles) == 1 else None
    if not isinstance(profile, str) or not profile.strip():
        raise InsufficientMaterials("Нужен непустой профиль клиента с описанием деятельности.")
    # По общей заметке нельзя надёжно определить, кому предназначен каждый продукт.
    notes = [doc for doc in fetch(index, "note", client) if len(doc.get("clients", [])) <= 1]
    if not notes:
        raise InsufficientMaterials("Нет отдельных заметок для выбранного клиента. Проверь исходные данные.")
    note = "\n".join(d["body"] for d in notes)
    catalog = fetch(index, "product", query=profile + " " + note)
    total, pool = search_news(index, client, limit=50)
    return {
        "client": client, "profile": profile, "note": note,
        "products": select_products(catalog, note),
        "mentions": total, "news": select_news(client, pool),
    }


def show(context):
    print(f"\n{context['client']} — продукты для обсуждения")
    for item in context["products"]:
        status = " (есть условие)" if item["conditional"] else ""
        print(f"  {item['key']}{status} — {item['evidence']}")
    if not context["products"]:
        print("  В заметках нет подходящих оснований для выбора продукта.")
    print(f"Публикаций с упоминанием — {context['mentions']}. Отобрано событий — {len(context['news'])}")
    for item in context["news"]:
        headline = item["title"] if len(item["title"]) >= 20 else item["body"]
        print(f"  {item['event_id']}  №{item['key']}  {headline[:120]}")
    if not context["news"]:
        print("  В ленте не найдено отдельных новостей о клиенте.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="*", help="Запрос или название одного клиента")
    parser.add_argument("--all", action="store_true", help="Краткая сводка для всех клиентов")
    args = parser.parse_args()
    try:
        index, clients = open_index()
        if args.all:
            for name in clients:
                context = retrieve(name, index, clients)
                names = ", ".join(p["key"] for p in context["products"])
                print(f"{name} — {names or 'нет продуктов'} · событий {len(context['news'])}")
        else:
            query = " ".join(args.query) or input("Введи запрос → ")
            show(retrieve(query, index, clients))
    except (ValueError, RuntimeError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
