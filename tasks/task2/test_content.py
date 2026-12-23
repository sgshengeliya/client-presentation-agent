"""Проверки клиентского текста на вымышленных материалах, без сети и реальных данных."""

import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from pptx import Presentation

from tasks.task2 import task2_content as content
from tasks.task2 import task2_context as ctx
from tasks.task2 import task2_gigachat as api
from tasks.task2 import task2_plan as plan
from tasks.task2.task2_pptx import generate_pptx, validate_plan
from tasks.task2.task2_retrieval import select_products
from tasks.task2.test_minimization import mock_answer


MARKER = "СиреневыйШифр"
SOURCE = "https://paper.example/news/studio"


def example():
    name = "Студия Лунолёт"
    note = f"FX Forward для валютных платежей. Внутренний лимит {MARKER}."
    catalog = [{"key": "FX Forward", "body": "Валютный форвард для будущих расчётов."},
               {"key": "Deposit", "body": "Размещение временно свободных средств."}]
    return {
        "client": name, "profile": "Студия делает бумажные модели. Служебная оценка " + MARKER,
        "note": note, "products": select_products(catalog, note),
        "news": [{"key": "news-hidden", "event_id": "event-hidden", "source": SOURCE,
                  "title": name + " представила бумажный планетарий", "body": "Открылась выставка."}],
    }


def assemble(context):
    facts, materials = plan.prepare(context)
    answer = plan.validate(json.dumps(mock_answer(materials)), materials)
    return plan.assemble(facts, answer, "mock-model")


class ClientContentTests(unittest.TestCase):
    def setUp(self):
        self.context = example()
        self.path = Path(self.enterContext(TemporaryDirectory())) / "result.pptx"

    def test_internal_evidence_stays_local_even_inside_product_clause(self):
        context = self.context
        evidence = f"FX Forward для валютных платежей, внутренний лимит {MARKER}."
        context["note"] = context["products"][0]["evidence"] = evidence
        original = deepcopy(context)
        facts, materials = plan.prepare(context)
        product = facts["products"][0]
        self.assertEqual(context, original)
        self.assertEqual(product["reason"], content.IF_NEEDED[ctx.PAYMENTS])
        self.assertNotIn(evidence, json.dumps(facts, ensure_ascii=False))
        self.assertEqual(set(product), {"name", "reason", "conditional"})
        payload = api.build_payload(materials, api.DEFAULT_MODEL)
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"topics": [
            {"risk": ctx.PAYMENTS[0], "topic": ctx.PAYMENTS[1], "intent": ctx.CHECK}]})
        sent = json.dumps(payload, ensure_ascii=False)
        for value in (MARKER, evidence, context["client"], "FX Forward", "news-hidden", SOURCE,
                      context["products"][0]["body"], context["news"][0]["title"]):
            self.assertNotIn(value, sent)

    def test_no_private_content_in_any_pptx_part(self):
        context = self.context
        original = context["products"][0]["evidence"]
        context["note"] = context["products"][0]["evidence"] = original + " " + MARKER
        result = assemble(context)
        self.assertNotIn(MARKER, json.dumps(result, ensure_ascii=False))
        generate_pptx(result, self.path)
        with ZipFile(self.path) as archive:
            for name in archive.namelist():
                data = archive.read(name)
                for value in (MARKER, original, "news-hidden", "event-hidden", "mock-model",
                              "внутренний лимит", "evidence", "internal_notes"):
                    self.assertNotIn(value.encode(), data, name)
                    self.assertNotIn(value.encode("utf-16-le"), data, name)
                self.assertFalse(name.startswith("ppt/notesSlides/"))
        shown = [s.text for slide in Presentation(self.path).slides for s in slide.shapes if s.has_text_frame]
        self.assertIn("Требует уточнения условий", shown)
        self.assertIn(result["products"][0]["reason"], shown)

    def test_unconfirmed_need_changes_intent_without_altering_retrieval(self):
        facts, materials = plan.prepare(self.context)
        self.assertFalse(self.context["products"][0]["conditional"])
        self.assertTrue(facts["products"][0]["conditional"])
        self.assertEqual(materials["topics"][0]["intent"], ctx.CHECK)
        self.assertTrue(facts["products"][0]["reason"].startswith("Если"))
        with self.assertRaisesRegex(ValueError, "условие"):
            plan.validate(json.dumps({"focus": "Валютные расчёты",
                                      "ask_0": "На какие даты запланированы платежи в валюте?"}), materials)

    def test_explicit_activity_and_internal_condition(self):
        self.context["profile"] = "Студия проводит платежи в иностранной валюте."
        facts, materials = plan.prepare(self.context)
        self.assertEqual(materials["topics"][0]["intent"], ctx.PARAMETERS)
        self.assertFalse(facts["products"][0]["conditional"])
        self.assertIn("курс покупки", facts["products"][0]["reason"])
        self.context["products"][0]["conditional"] = True
        self.assertTrue(assemble(self.context)["products"][0]["conditional"])
        self.context["products"][0]["conditional"] = False
        self.context["profile"] = "Студия не проводит платежи в иностранной валюте."
        self.assertTrue(assemble(self.context)["products"][0]["conditional"])

    def test_different_needs_and_all_catalog_topics(self):
        self.assertEqual(set(content.IF_NEEDED), ctx.ALLOWED)
        self.assertEqual(len(set(content.IF_NEEDED.values())), len(ctx.ALLOWED))
        for pair in ctx.ALLOWED:
            reason, conditional = content.client_reason(pair, "Студия делает макеты.", False)
            self.assertTrue(conditional)
            self.assertLessEqual(len(reason), plan.LIMITS["reason"])
            self.assertNotRegex(reason, r"\d|%|гарант|одобрен")
            materials = {"topics": [{"risk": pair[0], "topic": pair[1], "intent": ctx.CHECK}]}
            plan.validate(json.dumps(mock_answer(materials)), materials)
        first = assemble(self.context)["products"][0]
        self.context["note"] = self.context["products"][0]["evidence"] = "FX Forward для валютных поступлений."
        second = assemble(self.context)["products"][0]
        self.assertIn("покупки", first["reason"])
        self.assertIn("продажи", second["reason"])
        self.assertNotEqual(first["question"], second["question"])

    def test_unknown_or_unsupported_product_fails_before_generation(self):
        with patch.object(api, "call") as call, patch.object(api, "setting", return_value=""):
            for name in ("Новый продукт", "Deposit"):
                self.context["products"][0]["key"] = name
                with self.assertRaises(ValueError):
                    api.generate(self.context, "fake", [api.DEFAULT_MODEL])
            self.context["products"] = []
            with self.assertRaises(ValueError):
                api.generate(self.context, "fake", [api.DEFAULT_MODEL])
            call.assert_not_called()

    def test_every_supported_product_has_a_distinct_client_reason(self):
        reasons = set()
        for name in ctx.TOPICS:
            with self.subTest(product=name):
                note = f"{name} — служебный пример {MARKER}."
                catalog = [{"key": name, "body": "Вымышленное описание для проверки выбора."}]
                context = dict(self.context, note=note, products=select_products(catalog, note))
                result = assemble(context)
                product = result["products"][0]
                self.assertEqual(product["name"], name)
                self.assertTrue(product["conditional"])
                self.assertNotIn(MARKER, json.dumps(result, ensure_ascii=False))
                reasons.add(product["reason"])
        self.assertEqual(len(reasons), len(ctx.TOPICS))

    def test_private_or_invalid_retrieved_sources_are_not_replaced(self):
        for source in ("", "file:///private/report", "http://localhost/internal",
                       SOURCE + "?access_token=hidden", "https://[broken"):
            self.context["news"][0]["source"] = source
            with self.subTest(source=source), self.assertRaises(ValueError):
                plan.prepare(self.context)

    def test_other_client_and_empty_news(self):
        other = dict(self.context["news"][0], title="Другая студия открыла выставку")
        for news in ([], [other], [dict(self.context["news"][0], company="Другая студия")]):
            result = assemble(dict(self.context, news=news))
            self.assertEqual(result["news"], [])
            self.assertEqual(result["news_status"], "no_relevant_news")

    def test_duplicate_events_and_source_provenance(self):
        item = self.context["news"][0]
        self.context["news"].extend([dict(item, key="another", title="Студия Лунолёт открыла выставку"),
                                     dict(item, key="another", event_id="other-event")])
        result = assemble(self.context)
        self.assertEqual(result["news"], [{"news_id": item["key"], "event_id": item["event_id"],
                                          "summary": item["title"], "source": SOURCE}])
        self.assertEqual(result["news_status"], "available")

    def test_new_client_and_no_invented_profile_facts(self):
        self.context.update(client="Макетная артель", profile="Артель выпускает макеты. " + MARKER, news=[])
        result = assemble(self.context)
        self.assertEqual(result["client"], "Макетная артель")
        self.assertEqual(result["profile"], "Артель выпускает макеты.")
        self.assertNotIn(MARKER, json.dumps(result, ensure_ascii=False))
        self.context["profile"] = "Студия с внутренним рейтингом и оборотом 500 миллионов."
        with self.assertRaises(ValueError):
            plan.prepare(self.context)

    def test_old_or_tampered_plans_rejected_before_output(self):
        original = assemble(self.context)
        for key, value in [("reason", self.context["products"][0]["evidence"]),
                           ("reason", "Компания получит одобрение и прибыль."),
                           ("reason", content.IF_NEEDED[ctx.TOPICS["Deposit"]]),
                           ("conditional", False), ("evidence", MARKER),
                           ("question", "Когда вы проведёте валютный платёж?")]:
            result = deepcopy(original)
            result["products"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                generate_pptx(result, self.path)
        news = original["news"][0]
        for update in ({"note": MARKER}, {"news": [news, news]},
                       {"news": [dict(news, summary="Чужая организация открыла выставку")]},
                       {"news": [dict(news, source=SOURCE + "?access_token=hidden")]},
                       {"news": [dict(news, source="https://login:password@paper.example/")]},
                       {"focus": "Гарантированная прибыль от валютных операций"}):
            with self.assertRaises(ValueError):
                generate_pptx(dict(original, **update), self.path)
        self.assertFalse(self.path.exists())

    def test_evidence_disguised_as_public_news_fails_closed(self):
        item = self.context["news"][0]
        item["title"] = self.context["client"] + " " + self.context["products"][0]["evidence"]
        with self.assertRaisesRegex(ValueError, "цитата"):
            plan.prepare(self.context)

    def test_allowed_fact_survives_shortening_and_json_roundtrip(self):
        self.context["profile"] = (
            "Студия с высокой долговой нагрузкой проводит платежи в иностранной валюте."
        )
        facts, materials = plan.prepare(self.context)
        self.assertNotIn("нагрузк", facts["profile"])
        self.assertFalse(facts["products"][0]["conditional"])
        self.assertEqual(materials["topics"][0]["intent"], ctx.PARAMETERS)
        result = json.loads(json.dumps(assemble(self.context)))
        generate_pptx(result, self.path)
        self.assertTrue(Presentation(self.path).slides)
        result["profile"] = "Студия."
        with self.assertRaises(ValueError):
            validate_plan(result)

    def test_only_approved_current_activity_can_confirm_need(self):
        for profile in (
            "Студия прекратила платежи в иностранной валюте.",
            "Студия не проводит платежи в иностранной валюте.",
            "У студии нет потребности в валютных платежах.",
            "Студия ранее проводила платежи в иностранной валюте.",
            "Студия, возможно, проводит платежи в иностранной валюте.",
            "Если студия проводит платежи в иностранной валюте, её расходы меняются.",
            "Партнёр студии проводит платежи в иностранной валюте.",
            "Студия проводит платежи в иностранной валюте. Сейчас они прекращены.",
            "Студия шьёт костюмы. Компания проводит платежи в иностранной валюте.",
            "Студия с внутренним рейтингом и высокой чувствительностью проводит валютные платежи.",
        ):
            with self.subTest(profile=profile):
                facts, materials = plan.prepare(dict(self.context, profile=profile))
                self.assertTrue(facts["products"][0]["conditional"])
                self.assertEqual(materials["topics"][0]["intent"], ctx.CHECK)
                self.assertEqual(facts["products"][0]["reason"], content.IF_NEEDED[ctx.PAYMENTS])

    def test_direct_refusal_stops_before_api_call(self):
        self.context["profile"] = "Студия отказалась от использования FX Forward."
        with patch.object(api, "call") as call, patch.object(api, "setting", return_value=""):
            with self.assertRaisesRegex(ValueError, "отказ"):
                api.generate(self.context, "fake", [api.DEFAULT_MODEL])
            call.assert_not_called()

    def test_note_and_debt_portfolio_do_not_establish_exposure(self):
        self.context["note"] = "Студия проводит платежи в иностранной валюте. " + self.context["note"]
        self.assertTrue(assemble(self.context)["products"][0]["conditional"])
        self.assertTrue(content.client_reason(ctx.TOPICS["IRS"], "Компания с долговым портфелем.", False)[1])
        self.assertFalse(content.client_reason(ctx.TOPICS["IRS"],
                                               "Компания обслуживает кредит по плавающей ставке.", False)[1])

    def test_evidence_in_unknown_product_cannot_reach_pptx(self):
        result = assemble(self.context)
        result["products"][0].update(name="Учебный инструмент", reason=self.context["products"][0]["evidence"])
        for changes in ({}, {"client": "Тестовый клиент"}, {"model": "synthetic"},
                        {"synthetic": True}, {"client": "Синтетика", "model": "mock-model"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                generate_pptx(dict(result, **changes), self.path)
            self.assertFalse(self.path.exists())

    def test_untrusted_conditional_question_rejected_before_render(self):
        result = assemble(self.context)
        result["products"][0]["question"] = "Есть ли задержки по вашим валютным платежам?"
        self.assertFalse(plan.checks_condition(result["products"][0]["question"]))
        self.assertTrue(plan.checks_condition("Планируете ли вы платежи в иностранной валюте?"))
        with self.assertRaisesRegex(ValueError, "наличие потребности"):
            generate_pptx(result, self.path)
        self.assertFalse(self.path.exists())

    def test_strict_cli_accepts_checked_plan_without_test_flag(self):
        source = self.path.with_suffix(".json")
        source.write_text(json.dumps(assemble(self.context), ensure_ascii=False), encoding="utf-8")
        script = Path(__file__).resolve().with_name("task2_pptx.py")
        result = subprocess.run(
            [sys.executable, "-B", str(script), "--input", str(source), "--output", str(self.path)],
            cwd=self.path.parent, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        title = Presentation(self.path).slides[0]
        self.assertEqual(title.shapes.title.text, self.context["client"])
        self.assertNotIn("ТЕСТОВЫЙ МАКЕТ", " ".join(s.text for s in title.shapes if s.has_text_frame))

    def test_local_replacement_cannot_mask_duplicate_questions(self):
        question = "Есть ли задержки по вашим валютным платежам?"
        answer = {"focus": "Валютные расчёты", "ask_0": question, "ask_1": question}
        materials = {"topics": [{"risk": risk, "topic": topic, "intent": ctx.CHECK}
                                for risk, topic in (ctx.PAYMENTS, ctx.TOPICS["FX Forward"])]}
        with self.assertRaisesRegex(ValueError, "повторяет"):
            plan.validate(json.dumps(answer), materials, allow_fallback=True)

    def test_condition_questions_for_all_categories(self):
        wrong = {
            ctx.TOPICS["IRS"]: "Есть ли задержки по процентным платежам?",
            ctx.TOPICS["FX Forward"]: "Есть ли комиссии по вашим валютным расчётам?",
            ctx.PAYMENTS: "Есть ли задержки по вашим валютным платежам?",
            ctx.RECEIPTS: "Есть ли задержки ваших валютных поступлений?",
            ctx.TOPICS["Option Collar"]: "Есть ли ограничения по вашему валютному коридору?",
            ctx.TOPICS["XCCY"]: "Есть ли просрочки по вашему валютному долгу?",
            ctx.TOPICS["Commodity Hedge"]: "Есть ли скидки на закупаемое сырьё?",
            ctx.PURCHASES: "Есть ли перерасход по вашим закупкам?",
            ctx.SALES: "Есть ли задержки выручки от продаж?",
            ctx.TOPICS["Repo"]: "Есть ли задержки по вашему финансированию?",
            ctx.TOPICS["Deposit"]: "Есть ли комиссия за размещение ваших свободных средств?",
            ctx.TOPICS["Structured Note"]: "Есть ли убытки по вашим вложениям?",
            ctx.TOPICS["DCD"]: "Есть ли комиссия за обмен валюты при возврате ваших средств?",
            ctx.TOPICS["Prepaid Forward"]: "Есть ли задержки по вашему авансу?",
        }
        self.assertEqual(set(wrong), ctx.ALLOWED)
        self.assertEqual(set(plan.NEED_QUESTIONS), ctx.ALLOWED)
        for pair, question in wrong.items():
            with self.subTest(pair=pair):
                materials = {"topics": [{"risk": pair[0], "topic": pair[1], "intent": ctx.CHECK}]}
                answer = mock_answer(materials)
                answer["ask_0"] = question
                with self.assertRaises(ValueError):
                    plan.validate(json.dumps(answer), materials)
                answer["ask_0"] = plan.NEED_QUESTIONS[pair]
                self.assertEqual(plan.validate(json.dumps(answer), materials), answer)

    def test_safe_local_question_without_extra_request_or_disclosure(self):
        answer = {"focus": "Валютные расчёты", "ask_0": "Есть ли задержки по вашим валютным платежам?"}
        response = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        with patch.object(api, "setting", return_value=""), patch.object(api, "call", return_value=response) as call:
            result = api.generate(self.context, "fake", [api.DEFAULT_MODEL])
        call.assert_called_once()
        self.assertEqual(result["products"][0]["question"], "Планируете ли вы платежи в иностранной валюте?")
        payload = call.call_args.args[2]
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"topics": [
            {"risk": ctx.PAYMENTS[0], "topic": ctx.PAYMENTS[1], "intent": ctx.CHECK}]})
        for value in (self.context["client"], self.context["profile"], MARKER, "FX Forward", SOURCE):
            self.assertNotIn(value, json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
