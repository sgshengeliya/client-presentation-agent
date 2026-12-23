"""Резервный текст после двух ответов модели. Реальные клиенты проверяются только в памяти."""

import json
import os
import unittest
from unittest.mock import patch

from tasks.task2 import task2_context as ctx
from tasks.task2 import task2_gigachat as api
from tasks.task2 import task2_plan as plan
from tasks.task2.task2_data import ALIASES
from tasks.task2.task2_retrieval import select_products


def response(text, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": text}}]}


def example(profile="Студия создаёт объёмные макеты.", note="Repo. Deposit. Structured Note."):
    catalog = [{"key": name, "body": "Учебное описание."} for name in ctx.TOPICS]
    return {"client": "Студия Янтарный компас", "profile": profile, "note": note, "news": [],
            "products": select_products(catalog, note)}


class FallbackTests(unittest.TestCase):
    def generate(self, context, replies, attempts=None):
        with patch.object(api, "call", side_effect=replies) as call:
            try:
                return api.generate(context, "mock", [api.DEFAULT_MODEL], attempts, model=api.DEFAULT_MODEL)
            finally:
                self.assertEqual(call.call_count, len(replies))

    def local_result(self, context):
        attempts = []
        result = self.generate(context, [response("не JSON"), response("не JSON")], attempts)
        self.assertEqual([a["error"] for a in attempts], ["invalid_response"] * 2)
        self.assertEqual(result["model"], "local_fallback")
        api.pptx.validate_plan(result)
        api.content.check_private_overlap(context, result)
        return result

    def test_all_supported_topics_and_intents(self):
        self.assertEqual(set(plan.NEED_QUESTIONS), ctx.ALLOWED)
        self.assertEqual(set(plan.PARAMETER_QUESTIONS), set(api.content.CONFIRMED))
        for intent, templates in [(ctx.CHECK, plan.NEED_QUESTIONS), (ctx.PARAMETERS, plan.PARAMETER_QUESTIONS)]:
            materials = {"topics": [{"risk": r, "topic": t, "intent": intent} for r, t in templates]}
            answer = plan.local_answer(materials)
            self.assertEqual(answer, plan.local_answer(materials))
            self.assertLessEqual(len(answer["focus"]), plan.LIMITS["focus"])
            self.assertEqual(plan.validate(json.dumps(answer), materials), answer)
            for i, pair in enumerate(templates):
                self.assertEqual(answer[f"ask_{i}"], templates[pair])
        unsupported = dict(risk=ctx.LIQUIDITY, topic=ctx.TOPICS["Deposit"][1], intent=ctx.PARAMETERS)
        with self.assertRaises(ValueError):
            plan.local_answer({"topics": [unsupported]})

    def test_new_client_all_conditional_same_risk_no_news(self):
        context = example()
        self.assertNotIn(context["client"], ALIASES)
        result = self.local_result(context)
        self.assertEqual(result["focus"], "Управление ликвидностью")
        self.assertEqual(result["news_status"], "no_relevant_news")
        self.assertEqual(result["news"], [])
        self.assertEqual(len(result["products"]), 3)
        for product in result["products"]:
            self.assertTrue(product["conditional"])
            self.assertEqual(product["question"], plan.NEED_QUESTIONS[ctx.TOPICS[product["name"]]])

    def test_all_confirmed(self):
        context = example(
            "Студия проводит платежи в иностранной валюте и обслуживает кредит с плавающей ставкой, "
            "а расходы зависят от стоимости топлива.",
            "FX Forward для валютных платежей. IRS для долга. Commodity Hedge для закупок.",
        )
        result = self.local_result(context)
        self.assertEqual([p["conditional"] for p in result["products"]], [False] * 3)
        for p, pair in zip(result["products"], [ctx.PAYMENTS, ctx.TOPICS["IRS"], ctx.PURCHASES], strict=True):
            self.assertEqual(p["question"], plan.PARAMETER_QUESTIONS[pair])
            self.assertIn(plan.FOCUS_PARTS[pair[0]], result["focus"].lower())

    def test_model_success_on_either_attempt(self):
        context = example()
        answer = {"focus": "Планирование ликвидности", "ask_0": plan.NEED_QUESTIONS[ctx.TOPICS["Repo"]],
                  "ask_1": "У вас есть свободные средства?",
                  "ask_2": plan.NEED_QUESTIONS[ctx.TOPICS["Structured Note"]]}
        good = response(json.dumps(answer))
        with patch.object(plan, "local_answer") as local:
            for replies in [[good], [response("{"), good]]:
                result = self.generate(context, replies)
                self.assertEqual(result["focus"], answer["focus"])
                self.assertEqual(result["model"], api.DEFAULT_MODEL)
            local.assert_not_called()

    def test_two_rejected_conditional_questions_use_checked_template(self):
        context = example(note="Deposit.")
        rejected = ["На какой срок вы хотите разместить средства?", "Нужен ли вам доступ к средствам?"]
        replies = [response(json.dumps({"focus": "Размещение средств", "ask_0": q})) for q in rejected]
        attempts = []
        result = self.generate(context, replies, attempts)
        self.assertEqual([a["validation"]["rule"] for a in attempts], ["premature_parameters", "premature_access"])
        self.assertEqual(result["model"], "local_fallback")
        self.assertEqual(result["products"][0]["question"], plan.NEED_QUESTIONS[ctx.TOPICS["Deposit"]])
        for q in rejected:
            self.assertNotIn(q, json.dumps([attempts, result], ensure_ascii=False))

    def test_invalid_plan_then_invalid_response_does_not_trigger_fallback(self):
        context = example(note="Deposit. Обсуждение свободных средств.")
        # Формат допустим, но заголовок совпадает с фрагментом внутренней заметки.
        bad = {"focus": "Обсуждение свободных средств", "ask_0": "Бывают ли у вас временно свободные средства?"}
        attempts = []
        with patch.object(plan, "local_answer") as local, self.assertRaises(RuntimeError):
            self.generate(context, [response(json.dumps(bad)), response("{}")], attempts)
        self.assertEqual([a["error"] for a in attempts], ["invalid_plan", "invalid_response"])
        local.assert_not_called()

    def test_unsafe_response_in_either_position_blocks_local_text(self):
        context = example(note="Deposit. Контрольная метка только для группы проверки.")
        unsafe = response(json.dumps({"focus": "Гарантированный доход", "ask_0": "Есть ли свободные средства?"}))
        private = response(json.dumps({"unexpected": "Контрольная метка только для группы проверки."}))
        with patch.object(plan, "local_answer") as local:
            for bad in (unsafe, private, response("{}", "content_filter"), response("{}", "tool_calls"),
                        response("{}", "unknown"), response("конфиденциальные данные"), {"choices": []}):
                for replies in ([bad, response("{}")], [response("{}"), bad]):
                    with self.assertRaises(RuntimeError):
                        self.generate(context, replies)
            local.assert_not_called()

    def test_local_plan_cannot_copy_a_private_fragment(self):
        context = example(note="Deposit. Управление ликвидностью.")
        with self.assertRaisesRegex(RuntimeError, "локальной сборке"):
            self.generate(context, [response("{}"), response("{}")])

    def test_local_question_cannot_be_repaired_by_another_fallback(self):
        bad = {"focus": "Управление ликвидностью",
               "ask_0": "Есть ли комиссия за размещение ваших свободных средств?"}
        with patch.object(plan, "local_answer", return_value=bad):
            with self.assertRaisesRegex(RuntimeError, "локальной сборке"):
                self.generate(example(note="Deposit."), [response("{}"), response("{}")])

    def test_missing_inputs_stop_before_model_and_fallback(self):
        with patch.object(plan, "local_answer") as local, patch.object(api, "call") as call:
            for context in (example(profile=""), example(note="Нет подходящих инструментов."),
                            dict(example(), note="")):
                with self.assertRaises(ValueError):
                    api.generate(context, "mock", [api.DEFAULT_MODEL], model=api.DEFAULT_MODEL)
            call.assert_not_called()
            local.assert_not_called()

    @unittest.skipUnless(os.getenv("RUN_OPENSEARCH_TESTS") == "1", "Нужен локальный OpenSearch")
    def test_working_index_to_local_plans_without_rendering(self):
        index, clients = api.open_index()
        for name in clients:
            with self.subTest(client=name):
                context = api.retrieve(name, index, clients)
                facts, materials = plan.prepare(context)
                result = self.local_result(context)
                for key in ("client", "profile", "news", "news_status"):
                    self.assertTrue(result[key] == facts[key])
                for before, after, topic in zip(facts["products"], result["products"], materials["topics"], strict=True):
                    self.assertTrue(all(after[k] == v for k, v in before.items()))
                    templates = plan.NEED_QUESTIONS if topic["intent"] == ctx.CHECK else plan.PARAMETER_QUESTIONS
                    self.assertEqual(after["question"], templates[topic["risk"], topic["topic"]])
