"""Загрузка данных и поиск материалов по запросу о клиенте."""

import argparse
import json
import re
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


class InputDataError(ValueError):
    """Ошибка подготовки данных, которую можно показать в CLI без содержимого документов."""


def read_json(filename):
    with (DATA / filename).open(encoding="utf-8-sig") as file:
        return json.load(file)


def load_data():
    required = ("clients.json", "products.json", "internal_notes.json", "news.csv")
    missing = [name for name in required if not (DATA / name).is_file()]
    if missing:
        raise InputDataError("Добавь в каталог data/ в корне проекта файлы " + ", ".join(missing) + ".")
    clients = read_json("clients.json")          # название -> профиль
    products = read_json("products.json")        # название -> описание
    notes = read_json("internal_notes.json")     # список заметок
    news = pd.read_csv(DATA / "news.csv")
    news.insert(0, "news_id", news.index)

    # используем результаты первого задания, только если они относятся к той же ленте.
    path = ROOT / "output" / "news_enriched.csv"
    if path.exists():
        enriched = pd.read_csv(path, encoding="utf-8-sig")
        original = ["news_id", "title", "text", "source"]
        if not news[original].equals(enriched[original]):
            raise InputDataError("Исходная лента изменилась. Повтори запуск tasks/task1/task1.ipynb.")
        news = news.join(enriched[["company", "event_id", "citations"]])

    return clients, products, notes, news


# названия клиентов берём из clients.json.
ALIASES = {
    "Аэрофлот": r"аэрофлот(?:а|у|ом|е)?|aeroflot|aflt",
    "РЖД": r"российск\w* железн\w* дорог\w*|rzhd",
    "РусГидро": r"rushydro|hydr",
    "Норникель": r"норникел(?:я|ю|ем|е)|норильск\w* никел\w*|nornickel|gmkn",
    "Магнит": r"магнит(?:а|у|ом|е)|mgnt",
    "Лукойл": r"лукойл(?:а|у|ом|е)|lukoil|lkoh",
    "МТС": r"mts|mtss",
    "ФосАгро": r"фос\s+агро|phosagro|phor",
}


def client_pattern(name):
    variants = re.escape(name)
    if name in ALIASES:
        variants += "|" + ALIASES[name]
    # отдельные бренды и дочерние компании не приравниваем к клиенту.
    exclude = {"МТС": r"(?![\s-]+банк\w*)", "Магнит": r"(?![\s-]+маркет\w*)"}
    return re.compile(rf"(?<!\w)(?:{variants})(?!\w)" + exclude.get(name, ""), re.I)


def resolve_client(query, clients):
    matches = [name for name in clients if client_pattern(name).search(query)]
    if not matches:
        raise ValueError("Укажи клиента из базы — " + ", ".join(clients))
    if len(matches) > 1:
        raise ValueError("Выбери одного клиента из найденных — " + ", ".join(matches))
    return matches[0]


def client_materials(query, clients, notes, news):
    name = resolve_client(query, clients)
    pattern = client_pattern(name)
    client_notes = [note for note in notes if pattern.search(note)]
    text = news["title"].fillna("") + " " + news["text"].fillna("")
    mentions = news.loc[text.str.contains(pattern)].copy()
    return name, clients[name], client_notes, mentions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="*", help="Название клиента или запрос")
    parser.add_argument("--all", action="store_true", help="Сводка по всем клиентам")
    args = parser.parse_args()
    try:
        clients, products, notes, news = load_data()
    except InputDataError as error:
        parser.exit(1, str(error) + "\n")
    print(f"Клиенты — {len(clients)}, продукты — {len(products)}, "
          f"заметки — {len(notes)}, новости — {len(news)}")

    if args.all:
        rows = []
        for name in clients:
            _, _, relevant_notes, mentions = client_materials(name, clients, notes, news)
            rows.append([name, len(relevant_notes), len(mentions)])
        print(pd.DataFrame(rows, columns=["Клиент", "Заметки", "Новости с упоминанием"])
              .to_string(index=False))
        return

    print("Клиенты в базе —", ", ".join(clients))
    query = " ".join(args.query) or input("Введи название клиента или запрос → ")
    try:
        name, profile, relevant_notes, mentions = client_materials(query, clients, notes, news)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")

    print(f"\nПрофиль клиента «{name}»")
    print(profile)
    print("\nВнутренние заметки")
    print("\n".join(relevant_notes) or "Заметок по клиенту нет.")
    print(f"\nПубликации с упоминанием клиента — {len(mentions)}")
    if mentions.empty:
        print("В этой ленте упоминаний не найдено.")
        return

    # кандидаты для дальнейшего поиска. 
    columns = ["news_id", "title"]
    if "company" in mentions:
        columns.insert(1, "company")
        primary = mentions.loc[mentions["company"] == name, "news_id"]
        print("Номера новостей, где клиент основной —", primary.tolist() or "таких нет")
    mentions["title"] = mentions["title"].str.split().str.join(" ").str[:72]
    print(mentions[columns].to_string(index=False))


if __name__ == "__main__":
    main()
