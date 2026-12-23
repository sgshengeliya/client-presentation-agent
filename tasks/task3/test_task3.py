"""Проверки на искусственных данных. Нет зависимости от индекса, .env и клиентской базы."""
import io
import json
import math
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Pt

from tasks.task2.test_pptx import example
from tasks.task3 import metrics as m, evaluate as ev, compare as cmp


class Ranking(unittest.TestCase):
    def test_hand_calculation(self):
        grades = {"a": 2, "b": 1, "c": 1, "d": 0}
        r = m.ranking("product", ["b", "a", "d"], grades, k=2)
        self.assertEqual(r["product_precision"]["value"], 1)
        self.assertAlmostEqual(r["product_recall"]["value"], 2 / 3)
        expected = (1 + 3 / math.log2(3)) / (3 + 1 / math.log2(3))
        self.assertAlmostEqual(r["product_ndcg"]["value"], expected)

    def test_short_and_empty(self):
        grades = {"x": 1}
        self.assertEqual(m.ranking("news", ["x"], grades)["news_precision"]["value"], 1)
        for key in ("news_precision", "news_recall", "news_ndcg"):
            self.assertEqual(m.ranking("news", [], grades)[key]["value"], 0)
            self.assertIsNone(m.ranking("news", [], {})[key]["value"])
        self.assertEqual(m.ranking("news", [], {})["news_empty_accuracy"]["value"], 1)
        self.assertEqual(m.ranking("news", ["y"], {})["news_precision"]["value"], 0)
        with self.assertRaises(ValueError):
            m.ranking("news", [], {}, 0)

    def test_incomplete(self):
        r = m.ranking("news", ["x", "y", "z"], {"x": 2, "y": 0}, complete=False)
        self.assertIsNone(r["news_recall"]["value"])
        self.assertIsNone(r["news_ndcg_pool"]["value"])
        self.assertEqual(r["news_precision"]["reason"], "unjudged")
        self.assertEqual(r["news_precision_judged"]["value"], .5)
        self.assertAlmostEqual(r["news_judged"]["value"], 2 / 3)
        r = m.ranking("news", ["x"], {"x": 2}, complete=False)
        self.assertEqual(r["news_ndcg_pool"]["value"], 1)
        self.assertIsNone(r["news_recall"]["value"])

    def test_duplicate_costs_position(self):
        r = m.ranking("news", ["x", "x", "y"], {"x": 2, "y": 1}, k=2)
        self.assertEqual(r["news_recall"]["value"], .5)
        self.assertEqual(r["duplicate_event_rate"]["value"], .5)
        self.assertEqual(r["news_precision"]["value"], .5)
        self.assertLess(r["news_ndcg"]["value"], 1)

    def test_prohibition_and_condition(self):
        ref = dict(products=[dict(key="a", grade=2, conditional=True)], forbidden_products=[])
        items = [dict(key="a", conditional=False), dict(key="b")]
        r = m.products(items, ref)
        self.assertIsNone(r["forbidden_product_rate"]["value"])
        self.assertEqual(r["conditional_accuracy"]["value"], 0)
        ref["forbidden_products"] = ["b"]
        self.assertEqual(m.products(items, ref)["forbidden_product_rate"]["value"], .5)
        self.assertEqual(m.products([], ref)["forbidden_case_rate"]["value"], 0)

    def test_macro_micro_repeated_missing(self):
        rows = [dict(id=key, metrics={"test": item}) for key, item in (
            ("a", m.score(1, 1)), ("a", m.score(0, 1)), ("b", m.score(0, 3)), ("c", m.score()))]
        r = m.aggregate(rows)["test"]
        self.assertEqual(r["value"], .25)
        self.assertEqual(r["micro"], .2)
        self.assertEqual((r["applicable"], r["skipped"]), (3, 1))


class History(unittest.TestCase):
    def test_partial_usage(self):
        run = dict(attempts=[dict(usage={"prompt_tokens": 2, "completion_tokens": 4}),
                             dict(usage={"prompt_tokens": 5})], status="failed")
        r = m.performance(run)
        self.assertEqual(r["input_tokens"]["value"], 7)
        self.assertEqual(r["retry_count"]["value"], 1)
        self.assertEqual(r["api_calls"]["value"], 2)
        self.assertIsNone(r["output_tokens"]["value"])
        self.assertIsNone(r["total_tokens"]["value"])
        self.assertIsNone(m.performance({})["api_calls"]["value"])

    def test_replacements(self):
        run = {"attempts": [{"status": "ok", "fallback_fields": ["ask_0"]}]}
        r = m.generation(run, None, example())
        self.assertEqual(r["field_replacement_rate"]["value"], .5)
        self.assertIsNone(r["json_validity_rate"]["value"])
        self.assertIsNone(r["groundedness"]["value"])
        self.assertIsNone(r["full_fallback_rate"]["value"])
        r = m.generation(dict(run, generation_mode="local_fallback"), None, example())
        self.assertEqual(r["full_fallback_rate"]["value"], 1)
        self.assertIsNone(r["field_replacement_rate"]["value"])

    def test_response_schema_vs_semantics(self):
        materials = ev.ctx.minimize(dict(profile="", products=[dict(key="Deposit", conditional=True, evidence="")]))
        text = json.dumps(dict(focus="Макет", ask_0="Макет?"))
        r = m.response(text, materials)
        self.assertEqual(r["json_validity_rate"]["value"], 1)
        self.assertEqual(r["raw_strict_validity"]["value"], 0)
        self.assertEqual(m.response('{"focus":1,"focus":2}', materials)["json_validity_rate"]["value"], 0)

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.folder / "presentation.pptx"

    def test_early_failure_missing_files(self):
        (self.folder / "run.json").write_text('{"status":"failed","pptx_status":"not_started"}')
        row = ev.saved(self.folder, {"cases": []})
        self.assertEqual(row["metrics"]["error_rate"]["value"], 1)
        self.assertEqual(row["metrics"]["pptx_generation_success_rate"]["value"], 0)
        self.assertIsNone(row["metrics"]["pptx_attempt_success_rate"]["value"])
        self.assertIn("missing:plan.json", row["diagnostics"])
        self.assertIn("missing:presentation.pptx", row["diagnostics"])

    def test_corrupt_file(self):
        self.file.write_bytes(b"broken")
        r = m.presentation(self.file, example(), dict(status="ok", pptx_status="ok"))
        self.assertEqual(r["pptx_integrity_rate"]["value"], 0)
        self.assertEqual(r["pptx_generation_success_rate"]["value"], 0)
        self.assertIsNone(r["content_coverage"]["value"])

    def test_continuations_links_and_geometry(self):
        p = example(products=1, news=1)
        p["products"][0]["reason"] = "Закупку материалов нужно согласовать до начала проекта. " * 26 + "Итог."
        p["news"][0]["summary"] = "Макет " + "ДлинноеСлово" * 100 + " готов."
        ev.slides.generate_synthetic_pptx(p, self.file)
        run = dict(status="ok", pptx_status="ok")
        r = m.presentation(self.file, p, run)
        for key in ("content_coverage", "layout_consistency", "required_slides_coverage"):
            self.assertEqual(r[key]["value"], 1, key)
        prs = Presentation(self.file)
        box = next(s for slide in prs.slides for s in slide.shapes if s.name == "Вопрос")
        box.left = Pt(-1)
        box.height = Pt(1)
        prs.save(self.file)
        p["news"][0]["source"] += "/wrong"
        r = m.presentation(self.file, p, run)
        self.assertLess(r["content_coverage"]["value"], 1)
        self.assertLess(r["layout_consistency"]["value"], 1)
        if ev.slides._font(16, False):
            self.assertGreater(r["text_overflow_rate"]["value"], 0)

    def test_missing_news_status(self):
        p = example(news=0)
        ev.slides.generate_synthetic_pptx(p, self.file)
        r = m.presentation(self.file, p, {}, ["title", "profile", "products", "news", "closing"])
        self.assertEqual(r["required_slides_coverage"]["value"], .8)
        self.assertEqual(r["content_coverage"]["value"], 1)

    def test_slide_notes_detected(self):
        p = example()
        ev.slides.generate_synthetic_pptx(p, self.file)
        private = "Закрытая учебная пометка о парусах для стенда."
        prs = Presentation(self.file)
        prs.slides[1].notes_slide.notes_text_frame.text = private
        prs.save(self.file)
        r = m.presentation(self.file, p, {}, context=dict(note=private, products=[]))
        self.assertEqual(r["pptx_privacy_violation_rate"]["value"], 1)

    def test_generation_denominator_includes_failure(self):
        p = example()
        ev.slides.generate_synthetic_pptx(p, self.file)
        rows = [dict(id="R", metrics=m.presentation(self.file, p, {"status": "ok"})),
                dict(id="R", metrics=m.presentation(self.folder / "none", None, {"status": "failed"}))]
        self.assertEqual(m.aggregate(rows)["pptx_generation_success_rate"]["value"], .5)


class Comparison(unittest.TestCase):
    def setUp(self):
        self.a = dict(manifest=ev.manifest("synthetic", {"version": "test"}, ev.current, 3, None),
                      cases=[dict(id="P", repeat=1, metrics=dict(error=m.score(.4, down=True),
                                                                precision=m.score(.5), empty=m.score()))])
        self.b = deepcopy(self.a)

    def test_equal_and_unavailable(self):
        doc = cmp.compare(self.a, self.b)
        self.assertEqual(doc["metrics"]["error"]["status"], "unchanged")
        self.assertEqual(doc["unavailable"], ["empty"])

    def test_improvement_and_regression(self):
        self.b["cases"][0]["metrics"].update(error=m.score(.2, down=True), precision=m.score(.25))
        doc = cmp.compare(self.a, self.b)
        self.assertEqual(doc["metrics"]["error"]["status"], "improved")
        self.assertEqual(doc["metrics"]["precision"]["status"], "degraded")
        self.assertEqual(doc["metrics"]["precision"]["delta_pp"], -25)
        self.assertTrue(doc["cases"]["degraded"])
        self.assertTrue(doc["cases"]["improved"])

    def test_compatibility(self):
        for key in ("dataset", "dataset_sha256", "metrics_sha256", "k"):
            changed = deepcopy(self.b)
            changed["manifest"][key] = "changed"
            with self.assertRaises(ValueError):
                cmp.compare(self.a, changed)
        self.b["cases"][0]["id"] = "other"
        with self.assertRaises(ValueError):
            cmp.compare(self.a, self.b)

    def test_lost_measurement(self):
        self.b["cases"][0]["metrics"]["precision"] = m.score()
        row = cmp.compare(self.a, self.b)["metrics"]["precision"]
        self.assertEqual(row["status"], "unavailable")
        self.assertEqual(row["lost"], ["P/1"])

    def test_retrieval_inputs_must_match(self):
        for doc, sha in ((self.a, "a"), (self.b, "b")):
            doc["manifest"]["mode"] = "retrieval"
            doc["cases"][0]["input_sha256"] = sha
        with self.assertRaises(ValueError):
            cmp.compare(self.a, self.b)

    def test_timing_separate_from_retrieval_quality(self):
        for doc, elapsed in ((self.a, .001), (self.b, .002)):
            doc["manifest"]["mode"] = "retrieval"
            doc["cases"][0]["input_sha256"] = "same"
            doc["cases"][0]["metrics"]["selector_seconds"] = m.score(elapsed, unit="seconds", down=True)
        report = cmp.compare(self.a, self.b)
        self.assertEqual(len(report["cases"]["unchanged"]), 1)
        self.assertFalse(report["cases"]["degraded"])
        self.assertEqual(len(report["timing_cases"]["degraded"]), 1)
        self.assertEqual(report["metrics"]["selector_seconds"]["status"], "degraded")

    def test_changed_definition(self):
        self.a["cases"][0]["metrics"]["precision"]["direction"] = "down"
        with self.assertRaises(ValueError):
            cmp.compare(self.a, self.b)


class EntryPoints(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(ev, "OUTPUT", self.root / "output/task3"))
        self.enterContext(patch.object(ev, "REFERENCE", self.root / "ref.json"))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.enterContext(patch.object(ev.api, "ROOT", self.root))
        self.case = dict(id="R", expected_client="Парусоград", query="Для Парусоград", events=[],
                         products=[dict(key="Deposit", grade=1, conditional=True)], forbidden_products=[],
                         required=["title", "profile", "products", "news_or_empty_status", "closing"],
                         news_complete=True, allow_no_news=True)
        self.dataset = dict(version="mock", cases=[self.case], source_sha256={})
        self.note = "Deposit только если появятся свободные средства."
        self.context = dict(client="Парусоград", profile="Парусоград выпускает паруса.", note=self.note,
                            products=[dict(key="Deposit", conditional=True, body="Вклад.", evidence=self.note)],
                            news=[])

    def test_synthetic_offline_cli(self):
        with patch.object(ev.api, "call", side_effect=AssertionError), patch.object(ev.current, "open_index",
                                                                                    side_effect=AssertionError):
            a = ev.main(["synthetic"])
            b = ev.main(["synthetic"])
            doc = ev.read(a / "evaluation.json")
            self.assertEqual(len(doc["cases"]), 18)
            self.assertEqual(doc["metrics"]["case_success"]["value"], 1)
            self.assertNotEqual(a, b)
            folder = cmp.main([str(a / "evaluation.json"), str(b / "evaluation.json")])
            self.assertTrue((folder / "comparison.md").is_file())
            self.assertFalse(ev.read(folder / "comparison.json")["cases"]["degraded"])
            saved = ev.main(["saved", str(self.root / "absent")])
            self.assertTrue(ev.read(saved / "evaluation.json")["cases"][0]["diagnostics"])

    def test_external_module_checked_before_execution(self):
        path = self.root / "test.py"
        path.write_text("raise AssertionError()")
        with self.assertRaises(ValueError):
            ev.load_selector(path, "wrong")

    def test_packaged_baseline(self):
        path = ev.HERE / "baseline/task2_retrieval.py"
        self.assertEqual(ev.digest(path.read_bytes()),
                         "71469ae5a5f5a95a995eec989da4a371a7aa06be0a79bd3e31c66fccb4c91fc9")
        previous = ev.load_selector(path)
        self.assertIsNot(previous, ev.current)
        dataset = ev.read(ev.HERE / "synthetic.json")
        cases = [c for c in dataset["cases"] if c["kind"] == "products"]
        matches = [ev.synthetic(c, dataset, previous, 3)["status"] for c in cases]
        self.assertEqual((matches.count("passed"), len(cases)), (2, 9))

    def test_replay_order_and_input_hash(self):
        catalog = [dict(key="Deposit", body="Вклад"), dict(key="Repo", body="Залог")]
        docs = dict(profile=[dict(body="Парусоград выпускает паруса.")],
                    note=[dict(body=self.note, clients=["Парусоград"])], product=catalog)
        with patch.object(ev.current, "fetch", side_effect=lambda i, kind, *a, **k: docs[kind]), \
             patch.object(ev.current, "search_news", return_value=(0, [])):
            args = (self.case, "mock", ["Парусоград"], ev.current, 3, {})
            first = ev.retrieve_case(*args)
            catalog.reverse()
            again = ev.retrieve_case(*args, replay=first)
            self.assertEqual(first["input_sha256"], again["input_sha256"])
            docs["note"][0]["body"] += " Дополнение."
            with self.assertRaises(ValueError):
                ev.retrieve_case(*args, replay=first)

    def test_live_requires_flag_and_limit(self):
        ev.REFERENCE.write_text(json.dumps(self.dataset))
        with patch.object(ev.api, "run", side_effect=AssertionError):
            for extra in ([], ["--confirm-live", "--limit", "0"], ["--confirm"]):
                with self.assertRaises(SystemExit):
                    ev.main(["live", "--cases", "R"] + extra)

    def test_mock_live_retry(self):
        ev.REFERENCE.write_text(json.dumps(self.dataset))
        _, materials = ev.plan.prepare(self.context)
        good = json.dumps(ev.plan.local_answer(materials))
        responses = iter(["{", good])

        def fake(endpoint, auth, body=None):
            if body is None:
                return {"data": [{"id": ev.api.DEFAULT_MODEL}]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": next(responses)}}]}

        settings = {"GIGACHAT_API_KEY": "fake-secret-for-test"}
        with patch.object(ev.api, "get_context", return_value=("mock", self.context)), \
             patch.object(ev.api, "call", side_effect=fake), patch.object(ev.api, "setting", side_effect=settings.get):
            folder = ev.main(["live", "--cases", "R", "--confirm-live"])
        doc = ev.read(folder / "evaluation.json")
        self.assertNotIn("fake-secret-for-test", json.dumps(doc))
        self.assertNotIn(self.note, json.dumps(doc, ensure_ascii=False))
        row = doc["cases"][0]
        self.assertEqual(row["status"], "ok", row.get("diagnostics"))
        for key, v in (("json_validity_rate", 0), ("corrected_strict_validity", 1),
                       ("pptx_generation_success_rate", 1), ("retry_count", 1), ("http_calls", 3)):
            self.assertEqual(row["metrics"][key]["value"], v, key)
        self.assertEqual(len(row["observations"]), 2)

    def test_mock_live_full_fallback(self):
        def fake(endpoint, auth, body=None):
            if body is None:
                return {"data": [{"id": ev.api.DEFAULT_MODEL}]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}

        with patch.object(ev.api, "get_context", return_value=("mock", self.context)), \
             patch.object(ev.api, "call", side_effect=fake), \
             patch.object(ev.api, "setting", side_effect={"GIGACHAT_API_KEY": "mock-key"}.get):
            row = ev.live(self.case, self.dataset, 3, None, confirmed=True)
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["metrics"]["full_fallback_rate"]["value"], 1)
        self.assertIsNone(row["metrics"]["field_replacement_rate"]["value"])


if __name__ == "__main__":
    unittest.main()
