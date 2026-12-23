"""Локальные тесты без ключа, клиентских данных и сетевых запросов."""

import io
import json
import os
import ssl
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tasks.task2 import synthetic_example as demo
from tasks.task2 import task2_gigachat as api


REPORTED_ANSWER = {
    "focus": "Управление ликвидностью и размещение свободных средств",
    "ask_0": "На какой срок вы готовы разместить свободные средства, сохраняя возможность доступа к ним при необходимости?",
}


class StudioTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(api, "ROOT", Path(folder)))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.https = self.enterContext(patch.object(api, "HTTPSConnection"))
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        (api.ROOT / ".env").write_text("GIGACHAT_API_KEY=example-only\n", encoding="utf-8")

    def test_check_only_lists_models(self):
        self.response.read.return_value = b'{"data":[{"id":"test-model"}]}'
        output = io.StringIO()
        with patch("sys.argv", ["task2_gigachat.py", "--check"]), redirect_stdout(output), \
                patch.object(api, "open_index") as index:
            api.main()
        index.assert_not_called()
        self.https.assert_called_once()
        self.assertEqual(self.https.call_args.args, ("api.aistudio.giga.chat",))
        tls = self.https.call_args.kwargs["context"]
        self.assertTrue(tls.check_hostname)
        self.assertEqual(tls.verify_mode, ssl.CERT_REQUIRED)
        self.conn.request.assert_called_once_with(
            "GET", "/v1/models", None,
            {"Accept": "application/json", "Authorization": "Bearer example-only"},
        )
        self.assertIn("test-model", output.getvalue())
        self.assertNotIn("example-only", output.getvalue())

    def test_empty_or_invalid_key_stops_before_network(self):
        for value in ("", "Bearer example-only", "bad\nvalue"):
            os.environ["GIGACHAT_API_KEY"] = value
            with self.assertRaises((RuntimeError, ValueError)):
                api.connect()
        self.https.assert_not_called()

    def test_rejected_key_is_not_printed(self):
        self.response.status = 401
        with self.assertRaisesRegex(RuntimeError, "401") as error:
            api.connect()
        self.assertNotIn("example-only", str(error.exception))
        self.response.read.assert_not_called()
        self.conn.close.assert_called_once()

    def test_missing_custom_ca_stops_before_network(self):
        os.environ["GIGACHAT_CA_FILE"] = "missing.pem"
        with self.assertRaises(FileNotFoundError):
            api.connect()
        self.https.assert_not_called()

    def example(self):
        basis = "FX Forward уместен только при наличии валютных платежей."
        return {
            "client": "Пример", "profile": "Компания с валютными расходами.",
            "note": "Приоритет — валютные риски. " + basis + " Локальная пометка.",
            "products": [{"key": "FX Forward", "conditional": True,
                          "body": "Валютный форвард для платежей.", "evidence": basis}],
            "news": [{"title": "Компания Пример открыла склад", "body": "Текст публикации.",
                      "source": "Источник", "event_id": "event", "key": "42"}],
        }

    def answer(self):
        return {"focus": "Валютные риски", "ask_0": "Есть ли валютные платежи?"}

    def response_body(self, content, tokens=None):
        choice = {"finish_reason": "stop", "message": {"content": content}}
        result = {"choices": [choice]}
        if tokens is not None:
            result["usage"] = {"total_tokens": tokens}
        return json.dumps(result).encode()

    def run_demo(self, body, debug=True):
        # Подменяем оба HTTP-ответа, включая список моделей.
        models = {"data": [{"id": api.DEFAULT_MODEL}]}
        self.response.read.side_effect = [json.dumps(models).encode(), body]
        args = ["synthetic_example.py", "--live"]
        if debug:
            args.append("--debug")
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.argv", args), redirect_stdout(out), redirect_stderr(err):
            try:
                demo.cli()
            except SystemExit as exc:
                print(exc.code, file=err)
        calls = [c.args[:2] for c in self.conn.request.call_args_list]
        self.assertEqual(calls, [("GET", "/v1/models"), ("POST", "/v1/chat/completions")])
        for secret in ("example-only", "Authorization", "Bearer"):
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_synthetic_valid_response(self):
        text = {"focus": "Управление ликвидностью", "ask_0": "Есть ли у вас временно свободные средства?"}
        out, err = self.run_demo(self.response_body(json.dumps(text, ensure_ascii=False)))
        self.assertIn("Управление ликвидностью", out)
        self.assertIn("Учебная мастерская Икс", out)
        sent = self.conn.request.call_args.args[2].decode()
        for marker in ("мастерск", "макет", "Deposit", "demo-event", "demo-1"):
            self.assertNotIn(marker, sent)
        self.assertIn("choices[0].message.content", err)
        self.assertNotIn("не прошла", err)

    def test_reported_answer_is_a_parameter_question(self):
        _, materials = api.plan.prepare(demo.example())
        content = json.dumps(REPORTED_ANSWER)
        with self.assertRaisesRegex(ValueError, "ask_0.*условие"):
            api.plan.validate(content, materials)
        materials["topics"][0]["intent"] = api.categories.PARAMETERS
        self.assertEqual(api.plan.validate(content, materials), REPORTED_ANSWER)

    def test_equivalent_need_checks(self):
        _, materials = api.plan.prepare(demo.example())
        for question in (
            "Бывают ли у вас временно свободные средства?",
            "У вас бывают временно свободные средства?",
            "У вас есть временно свободные средства?",
            "У вас остаются временно свободные денежные средства?",
            "Есть ли периоды, когда вы готовы разместить свободные средства?",
            "Вы рассматриваете возможность разместить свободные средства?",
            "Возникает потребность в размещении свободных средств?",
        ):
            with self.subTest(question=question):
                answer = dict(REPORTED_ANSWER, ask_0=question)
                self.assertEqual(api.plan.validate(json.dumps(answer), materials), answer)

    def test_particle_does_not_confirm_need(self):
        _, materials = api.plan.prepare(demo.example())
        for question in (
            "На какой срок вы разместите свободные средства и нужен ли доступ к ним?",
            "Есть ли у вас предпочтительный срок размещения свободных средств?",
            "Планируете ли вы разместить свободные средства на год?",
            "Нужен ли вам постоянный доступ к размещённым средствам?",
            "Как вы решаете, нужно ли разместить свободные средства?",
            "У вас есть свободные средства и на какой срок вы готовы их разместить?",
            "У вас есть свободные средства и когда вы готовы их разместить?",
        ):
            with self.subTest(question=question), self.assertRaisesRegex(ValueError, "ask_0.*условие"):
                api.plan.validate(json.dumps(dict(REPORTED_ANSWER, ask_0=question)), materials)

    def test_need_check_without_particle_still_requires_right_topic(self):
        _, materials = api.plan.prepare(self.example())
        answer = dict(self.answer(), ask_0="Вы планируете платежи в иностранной валюте?")
        self.assertEqual(api.plan.validate(json.dumps(answer), materials), answer)
        answer["ask_0"] = "Вы планируете разместить свободные средства?"
        with self.assertRaisesRegex(ValueError, "валют"):
            api.plan.validate(json.dumps(answer), materials)

    def test_demo_does_not_retry_reported_answer(self):
        _, err = self.run_demo(self.response_body(json.dumps(REPORTED_ANSWER)))
        self.assertIn("проверь условие", err)
        self.assertIn("Повторного запроса не было", err)

    def test_main_retries_reported_answer_with_fixed_instruction(self):
        fixed = dict(REPORTED_ANSWER, ask_0="У вас есть временно свободные средства?")
        self.response.read.side_effect = [
            self.response_body(json.dumps(REPORTED_ANSWER)), self.response_body(json.dumps(fixed))
        ]
        attempts = []
        result = api.generate(demo.example(), "fake", [api.DEFAULT_MODEL], attempts)
        self.assertEqual(result["products"][0]["question"], fixed["ask_0"])
        self.assertEqual([a["status"] for a in attempts], ["invalid", "ok"])
        first, retry = [json.loads(c.args[2])["messages"] for c in self.conn.request.call_args_list]
        self.assertEqual(retry[1], first[1])
        self.assertEqual(retry[0]["content"], first[0]["content"] +
                         "\nВерни только JSON по схеме. Сначала соблюдай intent каждой темы. "
                         "При проверке условия спроси только о наличии потребности или обстоятельства. "
                         "Сохрани финансовый смысл каждой темы без дословного повторения всех её терминов. "
                         "Задай разные вопросы в порядке тем. Проверь длину заголовка и вопросов.")
        self.assertNotIn(REPORTED_ANSWER["ask_0"], retry[0]["content"])

    def test_synthetic_debug_before_validation(self):
        text = {"focus": "Планирование сроков оплаты заказов", "ask_0": "Меняются ли сроки оплаты заказов?"}
        _, err = self.run_demo(self.response_body(json.dumps(text, ensure_ascii=False)))
        self.assertIn("Планирование сроков", err)
        self.assertIn("не связана", err)
        self.assertIn("Повторного запроса не было", err)

    def test_synthetic_hidden_without_debug(self):
        out, err = self.run_demo(self.response_body("скрытый текст"), debug=False)
        self.assertNotIn("скрытый текст", out + err)
        self.assertIn("JSON в message.content", err)
        self.assertIn("столбец 1", err)

    def test_synthetic_debug_hide_credentials(self):
        for content in ("example-only", "Authorization: Bearer other", "GIGACHAT_API_KEY=other"):
            with self.subTest(content=content):
                self.conn.request.reset_mock()
                _, err = self.run_demo(self.response_body(content))
                self.assertIn("Текст скрыт", err)
                self.assertNotIn("other", err)

    def test_bad_http_json_is_distinct_from_model_json(self):
        _, err = self.run_demo(b'{"choices":')
        self.assertIn("JSON в HTTP-ответе", err)
        self.assertNotIn("message.content", err)

    def test_synthetic_error_does_not_log_headers(self):
        error = ValueError("Invalid header Authorization: Bearer example-only")
        with patch.object(demo, "main", side_effect=error), self.assertRaises(SystemExit) as caught:
            demo.cli()
        self.assertIn("Подробности скрыты", str(caught.exception))
        self.assertNotIn("example-only", str(caught.exception))
        self.assertNotIn("Authorization", str(caught.exception))

    def test_finish_reason_and_structure(self):
        _, materials = api.plan.prepare(demo.example())
        for response, error in [
            ({"choices": []}, "choices"),
            ({"choices": [{"finish_reason": "length"}]}, "max_completion_tokens"),
            ({"choices": [{"finish_reason": "tool_calls"}]}, "tool_calls"),
            ({"choices": [{}]}, "finish_reason"),
            ({"choices": [{"finish_reason": "stop"}]}, "message.content"),
            (json.loads(self.response_body(None)), "строкой"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                api.parse_response(response, materials)

    def test_synthetic_schema_and_grounding_errors(self):
        _, materials = api.plan.prepare(demo.example())
        good = {"focus": "Управление ликвидностью", "ask_0": "Есть ли у вас свободные средства?"}
        for content, error in [
            ("", "Пустое"),
            ("```json\n{}\n```", "Markdown"),
            ('{"focus":"Тема"}', "ask_0"),
            (json.dumps(dict(good, extra="")), "Лишних полей — 1"),
            (json.dumps(dict(good, ask_0="Планируете ли вы закупку бумаги?")), "ask_0.*теме"),
            (json.dumps(dict(good, ask_0="Когда вы разместите свободные средства?")), "ask_0.*условие"),
            (json.dumps(dict(good, ask_0="Какие сроки оплаты")), "вопросительный знак"),
            (json.dumps(dict(good, focus="я" * 81)), "81.*80"),
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                api.plan.validate(content, materials)

    def test_plan_from_synthetic_response(self):
        context = self.example()
        self.response.read.return_value = self.response_body(json.dumps(self.answer()))
        result = api.generate(context, "Bearer example-only", ["GigaChat-4-708B-A41B", api.DEFAULT_MODEL])
        self.assertEqual(result["profile"], context["profile"])
        self.assertNotIn(context["products"][0]["evidence"], json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["products"][0]["reason"], api.plan.content.IF_NEEDED[api.categories.PAYMENTS])
        self.assertTrue(result["products"][0]["conditional"])
        self.assertEqual(result["news"][0]["news_id"], "42")
        self.assertEqual(result["news"][0]["summary"], context["news"][0]["title"])
        method, path, body, _ = self.conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertEqual(json.loads(body)["model"], "GigaChat-4-37B-A4B")
        self.assertNotIn("Локальная пометка", body.decode())
        self.assertNotIn("Текст публикации", body.decode())

    def test_model_override_and_no_news(self):
        os.environ["GIGACHAT_MODEL"] = "other"
        context = dict(self.example(), news=[])
        self.response.read.return_value = self.response_body(json.dumps(self.answer()))
        result = api.generate(context, "fake", ["other", api.DEFAULT_MODEL])
        self.assertEqual(result["model"], "other")
        self.assertEqual(result["news"], [])
        self.assertEqual(result["news_status"], "no_relevant_news")

    def test_preview_never_connects(self):
        output = io.StringIO()
        with patch("sys.argv", ["run", "--preview", "Пример"]), \
                patch.object(api, "open_index", return_value=("index", {})), \
                patch.object(api, "retrieve", return_value=self.example()), redirect_stdout(output):
            api.main()
        self.https.assert_not_called()
        preview = json.loads(output.getvalue())
        self.assertIn("local_facts", preview)
        self.assertNotIn("example-only", output.getvalue())
        self.assertEqual(preview["request"]["model"], api.DEFAULT_MODEL)

    def test_unavailable_model_or_wrong_evidence(self):
        context = self.example()
        with self.assertRaises(ValueError):
            api.generate(context, "fake", ["other"])
        context["products"][0]["key"] = "Deposit"
        with self.assertRaises(ValueError):
            api.generate(context, "fake", [api.DEFAULT_MODEL])
        self.https.assert_not_called()

    def test_invalid_fields(self):
        _, materials = api.plan.prepare(self.example())
        answer = self.answer()
        for bad in [
            {}, [], dict(answer, extra="Текст"), dict(answer, news=["Событие"]),
            dict(answer, products=["Кредит"]), dict(answer, focus=42),
            dict(answer, focus="Валютные " + "а" * 72),
            dict(answer, ask_0="Какие платежи " + "а" * 96 + "?"),
            dict(answer, focus="Валютные платежи на 500 млн"),
            dict(answer, focus="Валютные облигации"),
            dict(answer, ask_0="Как купить акции?"), dict(answer, ask_0="Гарантия платежей"),
            dict(answer, ask_0="Какие валютные платежи выросли на 30 процентов?"),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                api.plan.validate(json.dumps(bad), materials)
        with self.assertRaises(ValueError):
            api.plan.validate('{"focus":"а","focus":"б"}', materials)

    def test_excerpt_and_limits(self):
        news = self.example()["news"][0]
        headline = "Компания Пример " + "а" * 165
        news["title"] = headline + ", — сообщает пресс-служба."
        self.assertEqual(api.plan.news_excerpt(news, "Пример"), headline)
        news["title"] = "Пример " + "я" * 191
        self.assertIsNone(api.plan.news_excerpt(news, "Пример"))
        context = self.example()
        context["profile"] = "а" * 201
        with self.assertRaises(ValueError):
            api.plan.prepare(context)
        context = self.example()
        context["note"] = context["products"][0]["evidence"] = "а" * 171
        with self.assertRaises(ValueError):
            api.plan.prepare(context)

    def test_retry_exhausted(self):
        self.response.read.return_value = self.response_body("не JSON")
        # После двух неудач API исчерпываем и локальную возможность. Третий запрос запрещён.
        with patch.dict(api.plan.NEED_QUESTIONS, {api.categories.PAYMENTS: "Недопустимый вопрос"}), \
                self.assertRaisesRegex(RuntimeError, "2 попытки"):
            api.generate(self.example(), "fake", [api.DEFAULT_MODEL])
        self.assertEqual(self.conn.request.call_count, 2)

    def test_http_failure_not_retried(self):
        self.response.status = 429
        with self.assertRaisesRegex(RuntimeError, "429"):
            api.generate(self.example(), "fake", [api.DEFAULT_MODEL])
        self.conn.request.assert_called_once()

    def test_history_includes_retries_and_failures(self):
        self.response.read.side_effect = [
            self.response_body("{", 12), self.response_body(json.dumps(self.answer()), 21),
            self.response_body("{}"), self.response_body("[]"),
        ]
        with patch.object(api, "open_index", return_value=("index", {})), \
                patch.object(api, "retrieve", return_value=self.example()), \
                patch.object(api, "connect", return_value=("fake-secret", [api.DEFAULT_MODEL])), \
                redirect_stdout(io.StringIO()):
            api.run("Пример")
            with patch.object(api.plan, "local_answer", return_value={}), self.assertRaises(RuntimeError):
                api.run("Пример")
        self.assertEqual(self.conn.request.call_count, 4)
        folders = list((api.ROOT / "output/task2/Пример").iterdir())
        self.assertEqual(len(folders), 2)
        for folder in folders:
            info = json.loads((folder / "run.json").read_text())
            self.assertEqual(info["prompt_version"], api.plan.PROMPT_VERSION)
            self.assertEqual(info["context_version"], api.categories.VERSION)
            self.assertEqual(info["parameters"], api.PARAMETERS)
            self.assertGreaterEqual(info["elapsed_seconds"], 0)
            self.assertEqual(len(info["attempts"]), 2)
            self.assertEqual(json.loads((folder / "retrieval.json").read_text()), self.example())
            self.assertNotIn(b"fake-secret", b"".join(p.read_bytes() for p in folder.iterdir()))
            if info["status"] == "ok":
                self.assertEqual(info["generation_mode"], "gigachat")
                self.assertFalse(info["fallback_used"])
                self.assertEqual(info["fallback_status"], "not_used")
                self.assertEqual(info["total_tokens"], 33)
                self.assertTrue((folder / "plan.json").is_file())
            else:
                self.assertEqual(info["error_stage"], "local_fallback")
                self.assertEqual(info["fallback_status"], "failed")
                self.assertEqual([a["error"] for a in info["attempts"]], ["invalid_response"] * 2)
                self.assertIsNone(info["total_tokens"])
                self.assertFalse((folder / "plan.json").exists())


class ValidationDiagnosticsTests(unittest.TestCase):
    """Три условные рекомендации. Все материалы и ответы вымышлены."""

    def setUp(self):
        products = [{"key": name, "body": "Учебное описание.", "conditional": True,
                     "evidence": f"{name} только если подтвердится потребность."}
                    for name in ("IRS", "Repo", "Deposit")]
        self.context = {
            "client": "Артель Бумажный ветер", "profile": "Артель делает воздушных змеев.",
            "products": products, "news": [], "note": " ".join(p["evidence"] for p in products),
        }
        _, self.materials = api.plan.prepare(self.context)
        self.answer = {
            "focus": "Стоимость заимствований и управление ликвидностью",
            "ask_0": "Есть ли у вас обязательства с плавающей процентной ставкой?",
            "ask_1": "Возникает ли потребность в финансировании под залог ценных бумаг?",
            "ask_2": "У вас есть временно свободные средства?",
        }

    def assert_rejected(self, value, code, field=None, rule=None):
        text = json.dumps(value) if isinstance(value, dict) else value
        with self.assertRaises(api.plan.ValidationError) as error:
            api.plan.validate(text, self.materials, allow_fallback=True)
        self.assertEqual(error.exception.diagnostic(self.materials),
                         {"code": code, "field": field, "rule": rule})

    def test_json_and_schema_errors(self):
        self.assert_rejected("{", "invalid_json", rule="message_content")
        self.assert_rejected("[]", "invalid_json", rule="expected_object")
        self.assert_rejected("```json\n{}\n```", "markdown_wrapper")
        self.assert_rejected('{"ask_1":"а","ask_1":"б"}', "duplicate_json_keys", "ask_1")
        self.assert_rejected('{"скрыто":0,"скрыто":1}', "duplicate_json_keys")
        self.assert_rejected(dict(self.answer, private=1), "unexpected_fields")
        missing = self.answer.copy()
        del missing["ask_1"]
        self.assert_rejected(missing, "missing_fields", "ask_1")
        self.assert_rejected(dict(missing, ask_99="скрыто"), "missing_fields", "ask_1", "missing_and_extra")

    def test_field_and_focus_errors(self):
        for key, value, code, rule in [
            ("focus", 42, "invalid_field_type", None),
            ("ask_0", "   ", "empty_field", None),
            ("focus", "я" * 81, "length_violation", "max_length"),
            ("ask_2", "я" * 110 + "?", "length_violation", "max_length"),
            ("focus", "Ставки 2026", "invalid_characters", None),
            ("focus", "Гарантированный доход", "unsafe_content", "prohibited_claim"),
            ("focus", "Финансовая встреча", "invalid_focus", "risk_term"),
            ("focus", "Стоимость заимствований?", "invalid_focus", "focus_question"),
        ]:
            with self.subTest(key=key, code=code):
                self.assert_rejected({**self.answer, key: value}, code, key, rule)

    def test_errors_before_fallback(self):
        for key, question, code, rule in [
            ("ask_0", "Зависят ли платежи от ставки?", "invalid_conditional_question", "unsupported_opening"),
            ("ask_1", "Нужно финансирование?", "invalid_question_format", "min_words"),
            ("ask_1", "Есть ли у вас валютные платежи?", "topic_mismatch", "topic_term"),
            ("ask_2", "На какой срок разместить средства?", "invalid_conditional_question", "premature_parameters"),
            ("ask_2", "Нужен ли доступ к средствам?", "invalid_conditional_question", "premature_access"),
            ("ask_2", "Есть ли свободные средства", "invalid_question_format", "question_mark"),
        ]:
            with self.subTest(rule=rule):
                self.assert_rejected({**self.answer, key: question}, code, key, rule)

    def test_original_duplicate_survives_two_different_replacements(self):
        same = "Есть ли потребность в финансировании для размещения свободных средств?"
        self.assert_rejected(dict(self.answer, ask_1=same, ask_2=same),
                             "duplicate_questions", "ask_2", "original_duplicate")

    def test_three_conditional_topics_and_fixed_retry(self):
        prompt = api.plan.SYSTEM
        for phrase in ("минимум три слова", "80 символов", "110 символов", "без Markdown",
                       "проверить условие", "уточнить параметры", "в порядке тем"):
            self.assertIn(phrase, prompt)
        for key in ("ask_0", "ask_1", "ask_2"):
            self.assertIn(self.answer[key], prompt)
        self.assertEqual(api.plan.validate(json.dumps(self.answer), self.materials), self.answer)
        bad = dict(self.answer, ask_0="Есть ли у вас кредиты с плавающей ставкой?",
                   ask_1="Нуждаетесь ли вы в финансировании под залог ценных бумаг?")
        replies = [{"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
                   for answer in (bad, self.answer)]
        attempts = []
        with patch.object(api, "call", side_effect=replies) as call:
            result = api.generate(self.context, "mock-only", [api.DEFAULT_MODEL], attempts, model=api.DEFAULT_MODEL)
        self.assertEqual(len(result["products"]), 3)
        self.assertTrue(all(p["conditional"] for p in result["products"]))
        api.pptx.validate_plan(result)
        first, retry = attempts
        self.assertEqual(first["validation"], {"code": "invalid_conditional_question",
                                              "field": "ask_1", "rule": "unsupported_opening"})
        self.assertEqual(first["fallback_fields"], ["ask_0"])
        self.assertEqual(retry["fallback_fields"], [])
        self.assertIsNone(retry["validation"])
        expected = api.build_payload(self.materials, api.DEFAULT_MODEL)
        self.assertEqual(call.call_args_list[0].args[2], expected)
        expected["messages"][0]["content"] += "\n" + api.RETRY_INSTRUCTION
        self.assertEqual(call.call_args_list[1].args[2], expected)
        for marker in (bad["ask_1"], self.context["client"], "unsupported_opening", "fallback_fields"):
            self.assertNotIn(marker, json.dumps(expected, ensure_ascii=False))

    def test_untrusted_diagnostic_labels_are_discarded(self):
        error = api.plan.ValidationError("чужой код", "закрыто", "ask_99", "чужое правило")
        self.assertEqual(error.diagnostic(self.materials),
                         {"code": "unknown_validation_error", "field": None, "rule": None})
