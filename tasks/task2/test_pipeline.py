"""Полный запуск --generate с вымышленными документами и подменой обоих сервисов."""

import io
import json
import os
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from pptx import Presentation

from tasks.task2 import task2_gigachat as api
from tasks.task2 import task2_retrieval as retrieval
from tasks.task2.task2_data import read_json


CLIENT = "Бюро «Световой парус»"
QUERY = "Подготовь презентацию о клиенте " + CLIENT
PRIVATE = "УчебнаяМетка"
KEY = "mock-key-only"
MODEL = "mock-gigachat"


@contextmanager
def synthetic_services(news=True):
    """Реальные resolve_client, retrieve и select_products работают с локальными ответами."""
    clients = {
        CLIENT: "Бюро проектирует световые инсталляции и проводит платежи в иностранной валюте.",
        "Мастерская Бумажная орбита": "Мастерская создаёт бумажные модели.",
    }
    note = f"FX Forward для валютных платежей по проектам {PRIVATE}. Deposit только если есть свободные средства."
    catalog = read_json("products.json")
    docs = {
        "profile": [{"body": clients[CLIENT]}],
        "note": [{"body": note}],
        "product": [{"key": k, "body": catalog[k]} for k in ("Deposit", "FX Forward", "Repo")],
    }
    events = [{
        "key": "demo-news", "event_id": "demo-event", "company": CLIENT, "citations": 0,
        "title": CLIENT + " представило световую инсталляцию «Морской ветер»",
        "body": "Вымышленная выставка посвящена свету и движению.",
        "source": "https://parus.example/events/wind",
    }] if news else []

    def respond(method, path, body, headers):
        if (method, path) == ("GET", "/v1/models"):
            response.read.return_value = json.dumps({"data": [{"id": MODEL}]}).encode()
            return
        if (method, path) != ("POST", "/v1/chat/completions"):
            raise AssertionError("Неожиданный вызов API.")
        answer = {"focus": "Планирование валютных платежей и размещение свободных средств",
                  "ask_0": "На какие даты запланированы платежи в иностранной валюте?",
                  "ask_1": "Бывают ли у вас временно свободные средства?"}
        response.read.return_value = json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 45, "total_tokens": 145, "debug": KEY},
        }).encode()

    env = {"GIGACHAT_API_KEY": KEY, "GIGACHAT_MODEL": MODEL, "GIGACHAT_CA_FILE": ""}
    with patch.dict(os.environ, env), patch.object(api, "HTTPSConnection") as https, \
            patch.object(api, "open_index", return_value=("synthetic-search", clients)), \
            patch.object(retrieval, "fetch", side_effect=lambda index, kind, *a, **kw: docs[kind]), \
            patch.object(retrieval, "search_news", return_value=(len(events), events)):
        conn = https.return_value
        response = conn.getresponse.return_value
        response.status = 200
        conn.request.side_effect = respond
        yield conn


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(api, "ROOT", self.root))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.folder = self.root / "output" / "task2" / CLIENT

    def cli(self, query=QUERY):
        with patch("sys.argv", ["task2_gigachat.py", "--generate", query]):
            api.main()

    def files(self):
        folders = list(self.folder.iterdir())
        self.assertEqual(len(folders), 1)
        folder = folders[0]
        info = json.loads((folder / "run.json").read_text())
        self.assertNotIn(KEY, json.dumps(info, ensure_ascii=False))
        self.assertNotIn(PRIVATE, json.dumps(info, ensure_ascii=False))
        self.assertNotIn(PRIVATE, self.output.getvalue())
        self.assertNotIn(KEY, self.output.getvalue())
        return folder, info

    def test_strict_cli_produces_complete_run(self):
        with synthetic_services() as conn, patch.object(api.pptx, "generate_synthetic_pptx") as synthetic, \
                patch.object(api.pptx, "generate_pptx", wraps=api.pptx.generate_pptx) as strict:
            self.cli(QUERY + " " + KEY)
        synthetic.assert_not_called()
        strict.assert_called_once()
        folder, info = self.files()
        self.assertEqual({p.name for p in folder.iterdir()},
                         {"retrieval.json", "plan.json", "run.json", "presentation.pptx"})
        self.assertEqual((info["status"], info["pptx_status"]), ("ok", "ok"))
        self.assertEqual(info["generation_mode"], "gigachat")
        self.assertFalse(info["fallback_used"])
        self.assertEqual(info["fallback_status"], "not_used")
        self.assertIsNone(info["fallback_reason"])
        self.assertEqual((info["product_count"], info["news_count"]), (2, 1))
        self.assertEqual(info["total_tokens"], 145)
        self.assertGreaterEqual(info["pptx_seconds"], 0)
        self.assertEqual(info["pptx_version"], api.pptx.VERSION)
        self.assertEqual((info["prompt_version"], info["context_version"], info["content_version"]),
                         ("meeting-v6", "categories-v1", "client-v2"))
        self.assertEqual(info["warnings"], [])
        self.assertIn(PRIVATE, (folder / "retrieval.json").read_text())
        self.assertNotIn(PRIVATE, (folder / "plan.json").read_text())
        plan = json.loads((folder / "plan.json").read_text())
        self.assertEqual([p["name"] for p in plan["products"]], ["FX Forward", "Deposit"])
        self.assertEqual([p["conditional"] for p in plan["products"]], [False, True])
        path = folder / "presentation.pptx"
        slides = Presentation(path).slides
        self.assertEqual(info["slide_count"], len(slides))
        self.assertEqual(slides[0].shapes.title.text, CLIENT)
        self.assertEqual(slides[-1].shapes.title.text, "Перейдём к обсуждению")
        text = [shape.text for slide in slides for shape in slide.shapes if shape.has_text_frame]
        for field in ("client", "focus", "profile"):
            self.assertIn(plan[field], text)
        for product in plan["products"]:
            for key in ("name", "reason", "question"):
                self.assertIn(product[key], text)
        self.assertIn(plan["news"][0]["summary"], text)
        self.assertEqual(text.count("Требует уточнения условий"), 1)
        with ZipFile(path) as archive:
            parts = b"".join(archive.read(name) for name in archive.namelist())
            self.assertIn(plan["news"][0]["source"].encode(), parts)
            for marker in (KEY, PRIVATE, "ТЕСТОВЫЙ МАКЕТ", "demo-event", "demo-news", "retrieval.json"):
                self.assertNotIn(marker.encode(), parts)
        for value in (CLIENT, "Продуктов — 2", "новостей — 1", f"слайдов — {len(slides)}", str(path)):
            self.assertIn(value, self.output.getvalue())
        self.assertEqual(conn.request.call_count, 2)
        payload = json.loads(conn.request.call_args.args[2])
        materials = json.loads(payload["messages"][1]["content"])
        api.categories.check_allowed(materials)
        self.assertEqual([t["intent"] for t in materials["topics"]],
                         [api.categories.PARAMETERS, api.categories.CHECK])
        for marker in (CLIENT, PRIVATE, KEY, "FX Forward", "Deposit", "parus.example", plan["profile"]):
            self.assertNotIn(marker, json.dumps(payload, ensure_ascii=False))

    def test_no_news(self):
        with synthetic_services(news=False):
            self.cli()
        folder, info = self.files()
        self.assertEqual(info["news_count"], 0)
        self.assertTrue(info["warnings"])
        slides = Presentation(folder / "presentation.pptx").slides
        self.assertNotIn("Актуальные события", [s.shapes.title.text for s in slides])
        self.assertIn("В доступных материалах релевантные новости не найдены",
                      [s.text for s in slides[1].shapes if s.has_text_frame])

    def test_unknown_and_ambiguous_clients(self):
        with synthetic_services() as conn:
            for query, message in [("О неизвестной студии", "определить клиента"),
                                   (QUERY + " и Мастерская Бумажная орбита", "несколько клиентов")]:
                with self.subTest(query=query), self.assertRaisesRegex(api.RunError, message):
                    self.cli(query)
            conn.request.assert_not_called()
        self.assertFalse((self.root / "output").exists())

    def test_search_unavailable(self):
        with patch.object(api, "open_index", side_effect=RuntimeError(PRIVATE)), patch.object(api, "connect") as call, \
                patch.object(api.plan, "local_answer") as local:
            with self.assertRaisesRegex(api.RunError, "OpenSearch") as caught:
                self.cli()
            self.assertNotIn(PRIVATE, str(caught.exception))
            call.assert_not_called()
            local.assert_not_called()

    def test_auth_failure_does_not_use_local_answer(self):
        with synthetic_services(), patch.object(api, "connect", side_effect=api.RunError("HTTP 401")), \
                patch.object(api.plan, "local_answer") as local:
            with self.assertRaises(api.RunError):
                self.cli()
            local.assert_not_called()
        folder, info = self.files()
        self.assertEqual((info["error_stage"], info["attempts"]), ("gigachat", []))
        self.assertEqual(info["fallback_status"], "not_used")
        self.assertFalse((folder / "presentation.pptx").exists())

    def test_gigachat_failure(self):
        with synthetic_services(), patch.object(api, "call", side_effect=OSError(PRIVATE + KEY)):
            with self.assertRaises(api.RunError) as caught:
                self.cli()
        self.assertNotIn(KEY, str(caught.exception))
        folder, info = self.files()
        self.assertEqual((info["status"], info["error_stage"], info["pptx_status"]),
                         ("failed", "gigachat", "not_started"))
        self.assertFalse((folder / "plan.json").exists())
        self.assertFalse((folder / "presentation.pptx").exists())

    def test_invalid_response(self):
        with synthetic_services(), patch.object(api, "parse_response", side_effect=ValueError(PRIVATE + KEY)):
            with self.assertRaises(api.RunError):
                self.cli()
        folder, info = self.files()
        self.assertEqual(info["error_stage"], "invalid_response")
        self.assertEqual(info["fallback_status"], "blocked")
        self.assertEqual(len(info["attempts"]), api.MAX_ATTEMPTS)
        for attempt in info["attempts"]:
            self.assertEqual(attempt["validation"], {"code": "unknown_validation_error", "field": None, "rule": None})
        self.assertFalse((folder / "plan.json").exists())

    def test_only_safe_response_diagnostics_reach_run_json(self):
        unknown = "ИмяПоляИзОтвета"
        question = "Какие сведения доступны только внутри проекта?"
        raw = json.dumps({"focus": PRIVATE, "ask_0": question, "ask_1": KEY, unknown: KEY}, ensure_ascii=False)
        replies = [{"data": [{"id": MODEL}]}] + [
            {"choices": [{"finish_reason": reason, "message": {"content": raw}}]}
            for reason in (PRIVATE, "stop")
        ]
        with synthetic_services(), patch.object(api, "call", side_effect=replies) as call:
            with self.assertRaises(api.RunError):
                self.cli()
        folder, info = self.files()
        first, second = info["attempts"]
        self.assertIsNone(first["finish_reason"])
        self.assertEqual(first["validation"]["code"], "invalid_finish_reason")
        self.assertEqual(second["finish_reason"], "stop")
        self.assertEqual(second["validation"], {"code": "unexpected_fields", "field": None, "rule": None})
        log = (folder / "run.json").read_text()
        retry = json.dumps(call.call_args.args[2], ensure_ascii=False)
        for marker in (unknown, question, PRIVATE, KEY, "message.content", "demo-news"):
            self.assertNotIn(marker, log)
            self.assertNotIn(marker, retry)
        for marker in ("invalid_finish_reason", "expected_stop", "validation", "finish_reason"):
            self.assertNotIn(marker, retry)

    def test_invalid_http_json_and_truncated_completion(self):
        replies = [{"data": [{"id": MODEL}]}, json.JSONDecodeError(PRIVATE, KEY, 0),
                   {"choices": [{"finish_reason": "length", "message": {"content": PRIVATE}}]}]
        with synthetic_services(), patch.object(api, "call", side_effect=replies):
            with self.assertRaises(api.RunError):
                self.cli()
        _, info = self.files()
        first, second = info["attempts"]
        self.assertIsNone(first["finish_reason"])
        self.assertEqual(first["validation"], {"code": "invalid_json", "field": None, "rule": "http_json"})
        self.assertEqual(second["finish_reason"], "length")
        self.assertEqual(second["validation"]["code"], "invalid_finish_reason")

    def test_rejected_plan_never_saved_or_rendered(self):
        with synthetic_services(), patch.object(api.plan, "assemble", side_effect=ValueError(PRIVATE)), \
                patch.object(api.pptx, "generate_pptx") as render:
            with self.assertRaises(api.RunError):
                self.cli()
            render.assert_not_called()
        folder, info = self.files()
        self.assertEqual(info["error_stage"], "invalid_plan")
        self.assertEqual(info["fallback_status"], "blocked")
        self.assertFalse((folder / "plan.json").exists())

    def assert_render_failure(self, generator):
        with synthetic_services(), patch.object(api.pptx, "generate_pptx", side_effect=generator):
            with self.assertRaisesRegex(api.RunError, "PPTX") as caught:
                self.cli()
        self.assertNotIn(PRIVATE, str(caught.exception))
        folder, info = self.files()
        self.assertEqual({p.name for p in folder.iterdir()}, {"plan.json", "run.json", "retrieval.json"})
        api.pptx.validate_plan(json.loads((folder / "plan.json").read_text()))
        self.assertEqual((info["status"], info["pptx_status"], info["slide_count"]), ("failed", "failed", 0))
        self.assertGreaterEqual(info["pptx_seconds"], 0)
        self.assertNotIn("Готовая презентация", self.output.getvalue())

    def test_interrupted_write_preserves_plan(self):
        def interrupted(plan, path):
            path.write_bytes(b"partial")
            raise OSError(PRIVATE)
        self.assert_render_failure(interrupted)

    def test_corrupt_pptx_not_published(self):
        self.assert_render_failure(lambda plan, path: path.write_bytes(b"not a pptx"))

    def test_missing_pptx_not_published(self):
        self.assert_render_failure(lambda plan, path: path)

    def test_plan_write_error(self):
        save = api.save_json

        def fail_plan(path, data):
            if path.name == "plan.json":
                raise OSError(PRIVATE)
            save(path, data)

        with synthetic_services(), patch.object(api, "save_json", side_effect=fail_plan):
            with self.assertRaises(api.RunError):
                self.cli()
        folder, info = self.files()
        self.assertEqual(info["error_stage"], "save_plan")
        self.assertFalse((folder / "presentation.pptx").exists())

    def test_log_write_error_does_not_report_success(self):
        save = api.save_json

        def fail_log(path, data):
            if path.name == "run.json":
                raise OSError(PRIVATE)
            save(path, data)

        with synthetic_services(), patch.object(api, "save_json", side_effect=fail_log):
            with self.assertRaisesRegex(api.RunError, "run.json") as error:
                self.cli()
        self.assertNotIn(PRIVATE, str(error.exception))
        self.assertNotIn("Готовая презентация", self.output.getvalue())

    def test_local_fallback_during_generation(self):
        answer = {"focus": "Планирование валютных платежей",
                  "ask_0": "На какие даты запланированы платежи в иностранной валюте?",
                  "ask_1": "Есть ли комиссия за размещение ваших свободных средств?"}
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        with synthetic_services(), patch.object(api, "call", side_effect=[{"data": [{"id": MODEL}]}, reply]) as call:
            self.cli()
        self.assertEqual(call.call_count, 2)
        folder, info = self.files()
        self.assertEqual(len(info["attempts"]), 1)
        self.assertEqual(info["generation_mode"], "gigachat")
        self.assertFalse(info["fallback_used"])
        attempt = info["attempts"][0]
        self.assertEqual(attempt["finish_reason"], "stop")
        self.assertEqual(attempt["fallback_fields"], ["ask_1"])
        self.assertIsNone(attempt["validation"])
        for value in answer.values():
            self.assertNotIn(value, json.dumps(info, ensure_ascii=False))
        plan = json.loads((folder / "plan.json").read_text())
        question = plan["products"][1]["question"]
        self.assertEqual(question, "Бывают ли у вас временно свободные средства?")
        slides = Presentation(folder / "presentation.pptx").slides
        texts = [s.text for slide in slides for s in slide.shapes if s.has_text_frame]
        self.assertIn(question, texts)
        self.assertNotIn(answer["ask_1"], texts)

    def invalid_replies(self):
        return [{"data": [{"id": MODEL}]}] + [
            {"choices": [{"finish_reason": "stop", "message": {"content": text}}],
             "usage": {"total_tokens": tokens}} for text, tokens in [("{}", 12), ("[]", 21)]
        ]

    def test_two_invalid_answers_produce_strict_pptx_and_history(self):
        with synthetic_services(), patch.object(api, "call", side_effect=self.invalid_replies()) as call, \
                patch.object(api.pptx, "generate_synthetic_pptx") as synthetic:
            self.cli()
            synthetic.assert_not_called()
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         ["/v1/models", "/v1/chat/completions", "/v1/chat/completions"])
        folder, info = self.files()
        self.assertEqual((info["status"], info["pptx_status"]), ("ok", "ok"))
        self.assertEqual(info["generation_mode"], "local_fallback")
        self.assertTrue(info["fallback_used"])
        self.assertEqual((info["fallback_status"], info["fallback_reason"]), ("ok", "invalid_response"))
        self.assertEqual([a["error"] for a in info["attempts"]], ["invalid_response"] * 2)
        self.assertEqual([a["validation"]["code"] for a in info["attempts"]], ["missing_fields", "invalid_json"])
        self.assertEqual(info["total_tokens"], 33)
        result = json.loads((folder / "plan.json").read_text())
        self.assertEqual(result["model"], "local_fallback")
        self.assertEqual([p["conditional"] for p in result["products"]], [False, True])
        self.assertEqual([p["name"] for p in result["products"]], ["FX Forward", "Deposit"])
        self.assertEqual(result["news"][0]["source"], "https://parus.example/events/wind")
        self.assertIn("локально", self.output.getvalue())
        path = folder / "presentation.pptx"
        self.assertEqual(api.pptx.verify_pptx(path, result), info["slide_count"])
        texts = [s.text for slide in Presentation(path).slides for s in slide.shapes if s.has_text_frame]
        self.assertIn(result["focus"], texts)
        for product in result["products"]:
            self.assertIn(product["question"], texts)
        with ZipFile(path) as archive:
            parts = b"".join(archive.read(name) for name in archive.namelist())
            for marker in (KEY, PRIVATE, "local_fallback", "ТЕСТОВЫЙ МАКЕТ"):
                self.assertNotIn(marker.encode(), parts)

    def test_render_failure_after_local_generation_is_reported(self):
        with synthetic_services(), patch.object(api, "call", side_effect=self.invalid_replies()) as call, \
                patch.object(api.pptx, "generate_pptx", side_effect=OSError(PRIVATE)):
            with self.assertRaisesRegex(api.RunError, "PPTX"):
                self.cli()
        self.assertEqual(call.call_count, 3)
        folder, info = self.files()
        self.assertEqual((info["status"], info["error_stage"], info["pptx_status"]), ("failed", "pptx", "failed"))
        self.assertEqual(info["generation_mode"], "local_fallback")
        self.assertTrue((folder / "plan.json").is_file())
        self.assertFalse((folder / "presentation.pptx").exists())

    def test_history_is_not_overwritten(self):
        with synthetic_services():
            first = api.run(QUERY)
            saved = {p.name: p.read_bytes() for p in first.parent.iterdir()}
            second = api.run(QUERY)
        self.assertNotEqual(first.parent, second.parent)
        self.assertTrue(second.is_file())
        self.assertEqual(saved, {p.name: p.read_bytes() for p in first.parent.iterdir()})


if __name__ == "__main__":
    unittest.main()
