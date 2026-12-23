"""Загрузка материалов в локальный OpenSearch и проверка поиска по клиенту."""

import argparse
import hashlib
import json
from collections import Counter
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

if __package__:
    from .task2_data import InputDataError, client_pattern, load_data, resolve_client
else:
    from task2_data import InputDataError, client_pattern, load_data, resolve_client


URL = "http://127.0.0.1:9200"
http = build_opener(ProxyHandler({}))


def prepare_documents(clients, products, notes, news):
    """Каждый профиль, продукт, заметка и публикация становятся отдельными документами."""
    patterns = {name: client_pattern(name) for name in clients}

    def mentions(text):
        return [name for name, pattern in patterns.items() if pattern.search(text)]

    docs = []
    for name, profile in clients.items():
        docs.append(dict(kind="profile", key=name, clients=[name], body=profile))
    for name, description in products.items():
        docs.append(dict(kind="product", key=name, body=description))
    for i, note in enumerate(notes):
        docs.append(dict(kind="note", key=str(i), clients=mentions(note), body=note))

    for row in news.fillna("").to_dict("records"):
        key = str(row["news_id"])
        title, body = row["title"], row["text"]
        docs.append(dict(
            kind="news", key=key, title=title, body=body, source=row["source"],
            clients=mentions(title + " " + body),
            company=row.get("company", ""),
            event_id=row.get("event_id") or "news-" + key,
            citations=int(row.get("citations") or 0),
        ))
    return docs


def request(method, path, data=None):
    """Отправляем запрос в локальный OpenSearch. Пакет документов идёт в формате NDJSON."""
    binary = isinstance(data, bytes)
    payload = data if binary or data is None else json.dumps(data).encode()
    media = "application/x-ndjson" if binary else "application/json"
    req = Request(URL + path, data=payload, headers={"Content-Type": media}, method=method)
    try:
        with http.open(req, timeout=60) as response:
            return json.loads(response.read() or b"{}")
    except HTTPError as exc:
        if method == "HEAD" and exc.code == 404:
            return None
        raise RuntimeError(f"OpenSearch HTTP {exc.code} — {exc.read().decode()[:550]}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError("Нет ответа от OpenSearch. Проверь docker compose ps и порт 9200.") from exc


def index_name(docs):
    # При изменении исходных данных создаём отдельный индекс.
    content = json.dumps(docs, ensure_ascii=False, sort_keys=True).encode()
    return "client-materials-v1-" + hashlib.sha256(content).hexdigest()[:12]


def build_index(docs):
    index = index_name(docs)
    path = "/" + index
    if request("GET", "/").get("version", {}).get("distribution") != "opensearch":
        raise RuntimeError("Порт 9200 занят другим сервисом.")
    if request("HEAD", path) is None:
        fields = {k: {"type": "keyword"} for k in
                  ["kind", "key", "clients", "company", "event_id", "source"]}
        for k in ["title", "body"]:
            fields[k] = {"type": "text", "analyzer": "russian"}
        fields["citations"] = {"type": "integer"}
        request("PUT", path, {
            "settings": {"number_of_shards": 1, "number_of_replicas": 0},
            "mappings": {"properties": fields},
        })

    # Стабильные идентификаторы позволяют повторить запуск без копий документов.
    lines = []
    for doc in docs:
        key = doc["kind"] + "-" + doc["key"]
        lines.append(json.dumps({"index": {"_id": key}}))
        lines.append(json.dumps(doc, ensure_ascii=False))
    payload = ("\n".join(lines) + "\n").encode()
    result = request("POST", path + "/_bulk?refresh=true", payload)
    if result["errors"]:
        error = next(item["index"]["error"] for item in result["items"] if "error" in item["index"])
        raise RuntimeError(str(error))
    total = request("GET", path + "/_count")["count"]
    if total != len(docs):
        raise RuntimeError(f"В индексе {total} документов, ожидалось {len(docs)}.")
    print(f"Индекс {index} готов. Всего документов — {total}")
    return index


def search_news(index, client, limit=5):
    """Среди упоминаний выше ставим основную компанию и совпадение в заголовке."""
    query = {
        "size": limit,
        "query": {"bool": {
            "filter": [{"term": {"kind": "news"}}, {"term": {"clients": client}}],
            "should": [
                {"term": {"company": {"value": client, "boost": 8}}},
                {"multi_match": {"query": client, "fields": ["title^3", "body"]}},
            ],
        }},
        "collapse": {"field": "event_id"},
        "track_total_hits": True,
    }
    result = request("POST", f"/{index}/_search", query)
    if result["timed_out"] or result["_shards"]["failed"]:
        raise RuntimeError("OpenSearch вернул неполные результаты.")
    hits = result["hits"]
    return hits["total"]["value"], [hit["_source"] for hit in hits["hits"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="*", help="Название клиента или запрос")
    parser.add_argument("--check", action="store_true", help="Проверить данные без Docker")
    args = parser.parse_args()
    try:
        data = load_data()
    except InputDataError as error:
        parser.exit(1, str(error) + "\n")
    docs = prepare_documents(*data)
    print("Документы по типам", dict(Counter(d["kind"] for d in docs)))
    if args.check:
        print("Подготовлено документов —", len(docs))
        return
    try:
        client = resolve_client(" ".join(args.query), data[0]) if args.query else None
        index = build_index(docs)
        if client:
            total, hits = search_news(index, client)
            print(f"{client} — {total} публикаций с упоминанием. Показано событий — {len(hits)}")
            for d in hits:
                print(d["event_id"], "№" + d["key"], " ".join(d["title"].split())[:105])
            if not hits:
                print("В ленте нет публикаций с упоминанием клиента.")
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
