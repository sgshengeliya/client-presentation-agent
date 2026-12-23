"""Запросы к агенту и полный цикл с временной базой и локальным OpenSearch."""

import csv
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from pptx import Presentation

from tasks.task2 import task2_data as data
from tasks.task2 import task2_gigachat as api
from tasks.task2 import task2_index as search
from tasks.task2 import task2_retrieval as retrieval
from tasks.task2.test_minimization import mock_answer


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.clients = data.read_json("clients.json")

    def test_requests_and_aliases(self):
        for query, name in [
            ("Подготовь презентацию о РЖД", "РЖД"),
            ("Сделай презентацию для Аэрофлота", "Аэрофлот"),
            ("Создай клиентскую презентацию по МТС", "МТС"),
            ("рЖд и Российские железные дороги", "РЖД"),
            ("Про GMKN", "Норникель"), ("Фос Агро", "ФосАгро"),
        ]:
            with self.subTest(query=query):
                self.assertEqual(data.resolve_client(query, self.clients), name)
        for name in self.clients:
            for query in (name, name.swapcase()):
                self.assertEqual(data.resolve_client(query, self.clients), name)

    def test_unresolved_queries_stop_before_search_and_auth(self):
        with patch.object(api, "open_index", return_value=("test", self.clients)), \
                patch.object(retrieval, "fetch") as fetch, patch.object(api, "connect") as auth:
            for query in ("", "   ", "Компания Тихий штрих", "МТС Банк", "Магнит-Маркет"):
                with self.subTest(query=query), self.assertRaisesRegex(api.RunError, "определить клиента"):
                    api.run(query)
            for query in ("РЖД или МТС?", "Сравни Аэрофлот, MGNT и Лукойл"):
                with self.subTest(query=query), self.assertRaisesRegex(api.RunError, "несколько клиентов"):
                    api.run(query)
            fetch.assert_not_called()
            auth.assert_not_called()

    def test_name_conflict_is_ambiguous(self):
        with self.assertRaisesRegex(ValueError, "одного клиента"):
            data.resolve_client("Бюро Сапфир", ["Сапфир", "Бюро Сапфир"])

    def test_shared_publication_needs_primary_company(self):
        doc = dict(key="a", clients=["Лента света", "Студия ветра"], company="",
                   title="Студия ветра выступила на площадке Лента света", body="Состоялась премьера.",
                   event_id="e", source="Афиша", citations=0)
        for company in ("", "не определена", "Студия ветра"):
            self.assertEqual(retrieval.select_news("Лента света", [dict(doc, company=company)]), [])
        self.assertEqual(len(retrieval.select_news("Студия ветра", [dict(doc, company="Студия ветра")])), 1)


NEW = "Артель Лазурная линза"
LONG = "Межрегиональная лаборатория экспериментального моделирования архитектурной подсветки"
OVERLAP = "Экспериментальная мастерская художественного проектирования световых панорам Полярный циферблат"
MARKER = "МеткаЧерновика"
PROFILES = {
    NEW: "Артель создаёт оптические макеты и проводит платежи в иностранной валюте.",
    LONG: "Лаборатория создаёт панорамы.",
    OVERLAP: "Мастерская выпускает модели.",
    "Студия Тонкий луч": "",
    "Бюро Тёплая линия": "Бюро проектирует декорации.",
    "Дом Жёлтый контур": "Студия проводит выставки.",
}


def write_fixture(directory, catalog):
    directory.mkdir()
    notes = [
        f"{NEW} — FX Forward для валютных платежей по проектам {MARKER}. Deposit только если есть остатки.",
        f"{LONG} — обсудить IRS.",
        f"{OVERLAP} — обсудить Deposit.",
        "Студия Тонкий луч — рассмотреть Deposit.",
        "Дом Жёлтый контур — запланировать знакомство.",
        f"{NEW} и {LONG} — обсудить Repo совместно.",
    ]
    for filename, value in [("clients.json", PROFILES), ("products.json", catalog), ("internal_notes.json", notes)]:
        (directory / filename).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    with (directory / "news.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["title", "text", "source"])
        writer.writerow([NEW + " открыла выставку", "Выставка посвящена оптике.", "https://lens.example/show"])
        writer.writerow([NEW + " выпустила каталог", "В него вошли новые работы.", "https://lens.example/book"])
        writer.writerow([NEW + " и " + LONG + " на форуме", "Открылся форум.", "Афиша"])


@unittest.skipUnless(os.getenv("RUN_OPENSEARCH_TESTS") == "1", "Нужен локальный OpenSearch")
class NewClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = data.read_json("products.json")
        cls.root = Path(cls.enterClassContext(TemporaryDirectory()))
        write_fixture(cls.root / "data", catalog)
        cls.enterClassContext(patch.object(data, "DATA", cls.root / "data"))
        cls.enterClassContext(patch.object(data, "ROOT", cls.root))
        cls.enterClassContext(patch.object(api, "ROOT", cls.root))
        # Отдельное пространство имён, включая повторное вычисление имени в open_index.
        prefix = "test-task2-" + uuid4().hex + "-"
        original_name = search.index_name

        def test_index(docs):
            return prefix + original_name(docs)

        cls.enterClassContext(patch.object(search, "index_name", test_index))
        cls.enterClassContext(patch.object(retrieval, "index_name", test_index))
        docs = search.prepare_documents(*data.load_data())
        cls.index = test_index(docs)
        path = "/" + cls.index
        if search.request("HEAD", path) is not None:
            raise RuntimeError("Тестовый индекс уже существует.")

        def cleanup():
            if search.request("HEAD", path) is not None:
                search.request("DELETE", path)
                if search.request("HEAD", path) is not None:
                    raise RuntimeError("Временный индекс не удалён.")

        cls.addClassCleanup(cleanup)
        search.build_index(docs)

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GIGACHAT_API_KEY": "mock-only"}, clear=True))
        self.call = self.enterContext(patch.object(api, "call", side_effect=self.reply))

    def reply(self, path, auth, body=None):
        if path == "/v1/models":
            return {"data": [{"id": api.DEFAULT_MODEL}]}
        self.assertEqual(path, "/v1/chat/completions")
        materials = json.loads(body["messages"][1]["content"])
        api.categories.check_allowed(materials)
        sent = json.dumps(body, ensure_ascii=False).casefold()
        for value in [*PROFILES, MARKER, "lens.example", "mock-only", "FX Forward", "Deposit"]:
            self.assertNotIn(value.casefold(), sent)
        text = json.dumps(mock_answer(materials))
        return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}

    def check_run(self, client):
        self.assertNotIn(client, data.ALIASES)
        with patch.object(api.pptx, "generate_pptx", wraps=api.pptx.generate_pptx) as strict:
            path = api.run("Подготовь презентацию для " + client.swapcase())
        strict.assert_called_once()
        info = json.loads(path.with_name("run.json").read_text())
        self.assertEqual((info["index"], info["status"], info["pptx_status"]), (self.index, "ok", "ok"))
        context = json.loads(path.with_name("retrieval.json").read_text())
        self.assertNotIn("Repo", context["note"])
        result = json.loads(path.with_name("plan.json").read_text())
        self.assertEqual(result["client"], client)
        self.assertEqual(result["profile"], PROFILES[client])
        api.pptx.validate_plan(result)
        self.assertEqual(api.pptx.verify_pptx(path, result), info["slide_count"])
        self.assertEqual(Presentation(path).slides[0].shapes.title.text, client)
        with ZipFile(path) as archive:
            for part in archive.namelist():
                self.assertNotIn(MARKER.encode(), archive.read(part))
        self.assertEqual(self.call.call_count, 2)
        sent = json.loads(self.call.call_args.args[2]["messages"][1]["content"])
        self.assertEqual(sent, api.plan.prepare(context)[1])
        return result

    def test_new_client_two_products_and_news(self):
        result = self.check_run(NEW)
        self.assertEqual([(p["name"], p["conditional"]) for p in result["products"]],
                         [("FX Forward", False), ("Deposit", True)])
        self.assertEqual(result["news_status"], "available")
        self.assertCountEqual([n["source"] for n in result["news"]],
                              ["https://lens.example/show", "https://lens.example/book"])

    def test_long_name_sparse_profile_no_news(self):
        result = self.check_run(LONG)
        self.assertEqual(result["news_status"], "no_relevant_news")
        self.assertEqual(result["news"], [])
        self.assertEqual([(p["name"], p["conditional"]) for p in result["products"]], [("IRS", True)])

    def test_long_name_matching_private_fragment_still_blocks_generation(self):
        # Даже совпадение по названию из семи и более слов не обходит защиту от цитат.
        with self.assertRaisesRegex(api.RunError, "совпадения с заметками"):
            api.run(OVERLAP)
        self.call.assert_not_called()
        folder = self.root / "output" / "task2" / OVERLAP
        self.assertFalse(list(folder.rglob("*.pptx")))
        log = json.loads(next(folder.rglob("run.json")).read_text())
        self.assertEqual(log["error_stage"], "materials")

    def test_insufficient_data_stops_before_auth(self):
        for client, message in [("Студия Тонкий луч", "профиль"), ("Бюро Тёплая линия", "заметок"),
                                ("Дом Жёлтый контур", "подходящих продуктов")]:
            with self.subTest(client=client):
                with self.assertRaisesRegex(api.RunError, message):
                    api.run(client)
                folder = self.root / "output" / "task2" / client
                self.assertFalse(list(folder.rglob("*.pptx")))
                self.assertFalse(list(folder.rglob("plan.json")))
        self.call.assert_not_called()
        log = next((self.root / "output/task2/Дом Жёлтый контур").rglob("run.json"))
        self.assertEqual(json.loads(log.read_text())["error_stage"], "no_products")
