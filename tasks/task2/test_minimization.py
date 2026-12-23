"""Проверка границы между локальными данными и AI Studio. HTTPS всегда подменён."""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tasks.task2 import task2_context as ctx
from tasks.task2 import task2_gigachat as api
from tasks.task2 import task2_plan as plan
from tasks.task2.task2_data import client_pattern, load_data, read_json
from tasks.task2.task2_index import prepare_documents
from tasks.task2.task2_retrieval import select_products


# Ответы для имитации API. Учитываем только полученные нейтральные категории.
QUESTIONS = {
    ctx.TOPICS["IRS"]: "Как изменение процентных ставок отражается на ваших расходах по кредитам?",
    ctx.TOPICS["FX Forward"]: "Как вы выбираете курс для планирования валютных расчётов?",
    ctx.PAYMENTS: "Есть ли у вас график предстоящих платежей в иностранной валюте?",
    ctx.RECEIPTS: "В какие сроки вы ожидаете поступления в иностранной валюте?",
    ctx.TOPICS["Option Collar"]: "Важно ли для вас сохранить выгоду при благоприятном изменении курса?",
    ctx.TOPICS["XCCY"]: "Как вы согласуете валюту долга с валютой поступлений?",
    ctx.TOPICS["Commodity Hedge"]: "Как вы учитываете в бюджете возможный рост цен на сырьё?",
    ctx.PURCHASES: "Есть ли у вас ориентир по допустимому росту закупочных цен?",
    ctx.SALES: "Как изменение цен на вашу продукцию влияет на планирование выручки?",
    ctx.TOPICS["Repo"]: "На какой срок вам может потребоваться дополнительное финансирование?",
    ctx.TOPICS["Deposit"]: "Есть ли периоды, когда вы готовы разместить свободные средства?",
    ctx.TOPICS["Structured Note"]: "Определили ли вы допустимый уровень риска для вложений?",
    ctx.TOPICS["DCD"]: "Готовы ли вы к обмену валюты при возврате средств?",
    ctx.TOPICS["Prepaid Forward"]: "Нужен ли вам аванс до начала поставок?",
}
CHECK_QUESTIONS = {
    ctx.TOPICS["Option Collar"]: "Важно ли для вас ограничить влияние неблагоприятных изменений курса валюты?",
    ctx.TOPICS["Structured Note"]: "Готовы ли вы принять рыночный риск при размещении средств?",
    ctx.TOPICS["IRS"]: "Есть ли у вас обязательства с плавающей процентной ставкой?",
    ctx.TOPICS["FX Forward"]: "Предусмотрены ли у вас расчёты в иностранной валюте?",
    ctx.RECEIPTS: "Ожидаете ли вы поступления в иностранной валюте?",
    ctx.TOPICS["XCCY"]: "Есть ли у вас долговые обязательства и поступления в разных валютах?",
    ctx.TOPICS["Commodity Hedge"]: "Есть ли у вас потребность в защите от изменения цен на сырьё?",
    ctx.SALES: "Важно ли для вас ограничить влияние цен на выручку от продаж?",
    ctx.TOPICS["Repo"]: "Возникает ли потребность в финансировании под залог ценных бумаг?",
    ctx.PAYMENTS: "Планируете ли вы платежи в иностранной валюте?",
    ctx.PURCHASES: "Важно ли для вас ограничить влияние закупочных цен на расходы?",
}
HEADINGS = {
    ctx.INTEREST: "Стоимость заимствований",
    ctx.LIQUIDITY: "Управление ликвидностью",
    ctx.CURRENCY: "Планирование валютных операций",
    ctx.PRICES: "Влияние колебаний цен на бюджет",
}


def mock_answer(materials):
    topics = materials["topics"]
    answer = {"focus": HEADINGS[topics[0]["risk"]]}
    for i, t in enumerate(topics):
        pair = t["risk"], t["topic"]
        answer[f"ask_{i}"] = CHECK_QUESTIONS.get(pair, QUESTIONS[pair]) if t["intent"] == ctx.CHECK else QUESTIONS[pair]
    return answer


class MinimizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clients = read_json("clients.json")
        cls.catalog = read_json("products.json")
        cls.notes = read_json("internal_notes.json")

    def local_context(self, client):
        note = next(n for n in self.notes if client_pattern(client).search(n))
        catalog = [{"key": k, "body": v} for k, v in self.catalog.items()]
        return {"client": client, "profile": self.clients[client], "note": note,
                "products": select_products(catalog, note), "news": []}

    def check_request(self, payload, context):
        user = json.loads(payload["messages"][1]["content"])
        self.assertEqual(set(user), {"topics"})
        self.assertEqual(len(user["topics"]), len(context["products"]))
        for t in user["topics"]:
            self.assertEqual(set(t), {"risk", "topic", "intent"})
            self.assertIn((t["risk"], t["topic"]), QUESTIONS)
            self.assertIn(t["intent"], {"уточнить параметры", "проверить условие"})
        sent = json.dumps(payload, ensure_ascii=False).lower()
        forbidden = [*self.clients, *self.catalog, *self.catalog.values(), *self.clients.values(),
                     *self.notes, context["note"].split(".")[0], "секретнаяметка", "example-only"]
        forbidden += [p["evidence"] for p in context["products"]]
        for n in context["news"]:
            forbidden.extend([n["title"], n["body"], n["source"], n["event_id"]])
        for value in forbidden:
            if value:
                self.assertNotIn(str(value).lower(), sent)
        return user

    def test_all_eight_clients(self):
        original = {"РусГидро", "Аэрофлот", "Норникель", "РЖД", "Магнит", "Лукойл", "МТС", "ФосАгро"}
        self.assertTrue(original.issubset(self.clients))
        self.assertEqual(set(self.catalog), set(ctx.TOPICS))
        for name in self.clients:
            with self.subTest(client=name):
                context = self.local_context(name)
                facts, materials = plan.prepare(context)
                payload = api.build_payload(materials, api.DEFAULT_MODEL)
                self.check_request(payload, context)
                answer = plan.validate(json.dumps(mock_answer(materials)), materials)
                result = plan.assemble(facts, answer, api.DEFAULT_MODEL)
                self.assertEqual(result["client"], name)
                self.assertEqual(result["news_status"], "no_relevant_news")
                self.assertEqual([p["name"] for p in result["products"]],
                                 [p["key"] for p in context["products"]])
                for p in context["products"]:
                    self.assertEqual(self.catalog[p["key"]], p["body"])
                    self.assertNotIn(p["evidence"], json.dumps(result, ensure_ascii=False))

    def test_closed_vocabulary(self):
        context = self.local_context("РЖД")
        materials = ctx.minimize(context)
        item = materials["topics"][0]
        for bad in [context, dict(materials, note="секретнаяметка"), {"topics": []},
                    {"topics": [dict(item, source="секретнаяметка")]},
                    {"topics": [dict(item, topic="секретнаяметка")]},
                    {"topics": [dict(item, intent="секретнаяметка")]},
                    {"topics": [dict(item, risk=ctx.PRICES)]}]:
            with self.assertRaises(ValueError):
                api.build_payload(bad, api.DEFAULT_MODEL)
        context["products"][0]["key"] = "секретнаяметка"
        with self.assertRaises(ValueError):
            ctx.minimize(context)

    def test_context_changes_with_financial_task(self):
        expected = {
            "РусГидро": ctx.PAYMENTS, "Аэрофлот": ctx.PURCHASES,
            "Норникель": ctx.RECEIPTS, "РЖД": ctx.TOPICS["IRS"],
            "Магнит": ctx.PAYMENTS, "Лукойл": ctx.SALES,
            "МТС": ctx.PAYMENTS, "ФосАгро": ctx.PURCHASES,
        }
        for name, pair in expected.items():
            with self.subTest(client=name):
                topics = ctx.minimize(self.local_context(name))["topics"]
                self.assertIn(pair, [(t["risk"], t["topic"]) for t in topics])

    def test_topic_order_and_synonyms(self):
        self.assertEqual(set(QUESTIONS), ctx.ALLOWED)
        for risk, topic in ctx.ALLOWED:
            data = {"topics": [{"risk": risk, "topic": topic, "intent": ctx.PARAMETERS}]}
            answer = mock_answer(data)
            self.assertEqual(plan.validate(json.dumps(answer), data), answer)
        data = {"topics": [{"risk": risk, "topic": topic, "intent": ctx.PARAMETERS}
                           for risk, topic in (ctx.PAYMENTS, ctx.RECEIPTS)]}
        answer = mock_answer(data)
        answer["ask_0"], answer["ask_1"] = answer["ask_1"], answer["ask_0"]
        with self.assertRaisesRegex(ValueError, "ask_0"):
            plan.validate(json.dumps(answer), data)

    def test_retry_cannot_forward_free_text(self):
        context = self.local_context("РЖД")
        _, original = plan.prepare(context)
        marker = "секретнаяметка"
        context["profile"] += marker
        context["note"] += marker
        context["products"][0]["body"] += marker
        context["products"][0]["evidence"] += marker
        context["note"] += context["products"][0]["evidence"]
        good = {"finish_reason": "stop", "message": {"content": json.dumps(mock_answer(original))}}
        with patch.object(api, "setting", return_value=""), patch.object(
            api, "call", side_effect=[ValueError(marker), {"choices": [good]}]
        ) as call:
            api.generate(context, "example-only", [api.DEFAULT_MODEL])
        self.assertEqual(call.call_count, 2)
        for request in call.call_args_list:
            self.assertEqual(self.check_request(request.args[2], context), original)

    def test_semantics_and_style(self):
        materials = ctx.minimize(self.local_context("РЖД"))
        answer = mock_answer(materials)
        for bad in ["Какой у вас риск?", "Как вы вы оцениваете процентные ставки?",
                    "На какой срок вы хотите разместить свободные средства?", "Ставки?"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plan.validate(json.dumps(dict(answer, ask_0=bad)), materials)
        # Парафраз не обязан повторять точные слова категории.
        answer["ask_0"] = "Как вы оцениваете влияние плавающей ставки на платежи по кредиту?"
        self.assertEqual(plan.validate(json.dumps(answer), materials), answer)

    @unittest.skipUnless(os.getenv("RUN_OPENSEARCH_TESTS") == "1", "Нужен локальный OpenSearch")
    def test_opensearch_to_saved_plans(self):
        index, clients = api.open_index()
        documents = prepare_documents(*load_data())
        publications = {d["key"]: d for d in documents if d["kind"] == "news"}
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(api, "ROOT", Path(folder)))
        self.enterContext(patch.object(api, "open_index", return_value=(index, clients)))
        # Этот тест использует базу клиентов. Останавливаемся на границе рендера,
        # сохраняя проверку реального поиска и JSON без создания клиентских PPTX.
        render = self.enterContext(patch.object(api.pptx, "generate_pptx", side_effect=RuntimeError))
        self.enterContext(patch.dict(os.environ, {"GIGACHAT_API_KEY": "example-only"}, clear=True))
        conn = self.enterContext(patch.object(api, "HTTPSConnection")).return_value
        response = conn.getresponse.return_value
        response.status = 200

        def reply():
            method, path, body, _ = conn.request.call_args.args
            if (method, path) == ("GET", "/v1/models"):
                return json.dumps({"data": [{"id": api.DEFAULT_MODEL}]}).encode()
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            materials = json.loads(json.loads(body)["messages"][1]["content"])
            text = json.dumps(mock_answer(materials))
            choice = {"message": {"content": text}, "finish_reason": "stop"}
            return json.dumps({"choices": [choice], "usage": {"total_tokens": 15}}).encode()

        response.read.side_effect = reply
        self.assertEqual(set(clients), set(self.clients))
        for name in clients:
            with self.subTest(client=name):
                conn.request.reset_mock()
                render.reset_mock()
                with redirect_stdout(io.StringIO()), self.assertRaisesRegex(api.RunError, "PPTX"):
                    api.run("секретнаяметка " + name)
                render.assert_called_once()
                self.assertEqual(conn.request.call_count, 2)
                root = next((api.ROOT / "output" / "task2" / name).iterdir())
                context = json.loads((root / "retrieval.json").read_text())
                result = json.loads((root / "plan.json").read_text())
                info = json.loads((root / "run.json").read_text())
                self.assertEqual(info["pptx_status"], "failed")
                self.assertFalse((root / "presentation.pptx").exists())
                payload = json.loads(conn.request.call_args.args[2])
                user = self.check_request(payload, context)
                facts, expected = plan.prepare(context)
                self.assertEqual(user, expected)
                for before, after in zip(ctx.minimize(context)["topics"], user["topics"], strict=True):
                    self.assertEqual(after["topic"], before["topic"])
                    self.assertEqual(after["risk"], before["risk"])
                    if before["intent"] == ctx.CHECK:
                        self.assertEqual(after["intent"], ctx.CHECK)
                self.assertEqual(info["content_version"], plan.content.VERSION)
                self.assertEqual(info["context_version"], ctx.VERSION)
                self.assertEqual(info["total_tokens"], 15)
                self.assertEqual(result["client"], name)
                self.assertEqual(context["client"], name)
                self.assertTrue(context["profile"] == clients[name])
                own_notes = [d["body"] for d in documents if d["kind"] == "note" and d["clients"] == [name]]
                self.assertTrue(context["note"] == "\n".join(own_notes))
                visible = json.dumps(result, ensure_ascii=False)
                self.assertFalse(any(client_pattern(other).search(visible) for other in clients if other != name))
                api.pptx.validate_plan(result)
                api.content.check_private_overlap(context, result)
                confirmed = api.content.confirmed_needs(clients[name])
                self.assertEqual(len(result["products"]), len(context["products"]))
                for i, product in enumerate(result["products"]):
                    selected = context["products"][i]
                    self.assertTrue(any(selected["evidence"] in note for note in own_notes))
                    pair = ctx.category(selected, clients[name])
                    self.assertEqual(api.content.match_reason(product, confirmed), pair)
                    self.assertEqual(product["conditional"], selected["conditional"] or pair not in confirmed)
                    self.assertEqual(product["name"], context["products"][i]["key"])
                    self.assertEqual(context["products"][i]["body"], self.catalog[product["name"]])
                    self.assertEqual(product["reason"], facts["products"][i]["reason"])
                    self.assertNotIn(context["products"][i]["evidence"], product["reason"])
                    self.assertEqual(product["conditional"], user["topics"][i]["intent"] == ctx.CHECK)
                    self.assertEqual(product["question"], mock_answer(user)[f"ask_{i}"])
                self.assertEqual([(n["news_id"], n["source"]) for n in result["news"]],
                                 [(n["key"], n["source"]) for n in context["news"]])
                news = result["news"]
                self.assertEqual(result["news_status"], "available" if news else "no_relevant_news")
                self.assertEqual(len(news), len({n["event_id"] for n in news}))
                for item in news:
                    source = publications[item["news_id"]]
                    self.assertIn(name, source["clients"])
                    self.assertIn(source["company"], (name, "", "не определена"))
                    self.assertEqual((item["event_id"], item["source"]), (source["event_id"], source["source"]))
                    self.assertTrue(any(item["summary"] in " ".join(source[k].split()) for k in ("title", "body")))
