"""Подбор продуктов по вымышленным заметкам, без файлов данных и внешних сервисов."""

import unittest

from tasks.task2 import task2_context as ctx
from tasks.task2 import task2_plan as plan
from tasks.task2.task2_pptx import validate_plan
from tasks.task2.task2_retrieval import select_products


CATALOG = [{"key": name, "body": "Учебное описание."} for name in ctx.TOPICS]


def selected(note):
    return [p["key"] for p in select_products(CATALOG, note)]


class ProductSelectionTests(unittest.TestCase):
    def test_audit_examples(self):
        for note in ("Deposit не стоит обсуждать.", "Deposit не подходит.",
                     "Не предлагать Deposit.", "Отказ от Deposit."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_prohibition_before_or_after_any_catalog_product(self):
        for name in ctx.TOPICS:
            for note in (f"Не предлагать клиенту «{name}»!", f"{name} — не обсуждать.",
                         f"Не рассматривать {name}.", f"{name} клиенту не нужен."):
                with self.subTest(note=note):
                    self.assertEqual(selected(note), [])

    def test_client_refusal(self):
        for note in ("Клиент отказался от FX Forward.", "От Repo клиент отказался.",
                     "Компания отказалась от использования IRS.",
                     "Клиент не заинтересован в продукте XCCY.",
                     "В Structured Note клиент не заинтересован.",
                     "Option Collar исключён из рассмотрения.", "Исключить из рассмотрения DCD."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_lack_of_interest_and_relevance(self):
        for note in ("Repo не интересует клиента.", "Клиента не интересует Repo.",
                     "Repo не актуален.", "Repo неактуален.", "Repo для клиента не подходит.",
                     "Клиенту не нужен Repo.", "Repo клиент не рассматривает.",
                     "Не нужно предлагать Repo.", "Repo предлагать не нужно."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_case_quotes_and_punctuation(self):
        self.assertEqual(selected("НЕ ПРЕДЛАГАТЬ: «fX forWARD»;dEpOsIt подходит!"), ["Deposit"])
        self.assertEqual(selected("irs — НЕ НУЖЕН\nrepo можно обсудить."), ["Repo"])
        self.assertEqual(selected("Не предлагать Deposit!FX Forward можно обсудить."), ["FX Forward"])
        self.assertEqual(selected("Deposit не подходит — FX Forward стоит обсудить."), ["FX Forward"])
        self.assertEqual(selected("Не предлагать RepoPlus. REPO подходит."), ["Repo"])

    def test_separate_statements_in_one_sentence(self):
        for note in ("Deposit не подходит, но FX Forward стоит обсудить.",
                     "Не предлагать Deposit, а FX Forward обсудить.",
                     "Не предлагать Deposit, FX Forward стоит обсудить.",
                     "Клиент отказался от Deposit в пользу FX Forward.",
                     "Клиент не заинтересован в Deposit, FX Forward может быть полезен.",
                     "FX Forward стоит обсудить и не предлагать Deposit.",
                     "FX Forward стоит обсудить, но Deposit не стоит предлагать."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), ["FX Forward"])

    def test_separate_sentences(self):
        products = select_products(CATALOG, "FX Forward не нужен. Deposit может быть интересен.")
        self.assertEqual([p["key"] for p in products], ["Deposit"])
        self.assertEqual(products[0]["evidence"], "Deposit может быть интересен.")

    def test_shared_refusal_for_list(self):
        for note in ("Не предлагать Deposit и Repo.", "Deposit и Repo не нужны.",
                     "Отказ от Deposit, Repo и IRS.", "Не обсуждать ни Deposit, ни Repo."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_condition_keeps_its_original_evidence(self):
        evidence = "Deposit может быть интересен, если появятся свободные средства"
        products = select_products(CATALOG, evidence + ", но IRS не нужен.")
        self.assertEqual([p["key"] for p in products], ["Deposit"])
        self.assertTrue(products[0]["conditional"])
        self.assertEqual(products[0]["evidence"], evidence)

    def test_unknown_need_is_neither_evidence_nor_veto(self):
        unknown = "Пока неизвестно, нужен ли клиенту Deposit."
        positive = "Deposit можно обсудить, если появятся остатки."
        self.assertEqual(selected(unknown), [])
        self.assertEqual(select_products(CATALOG, unknown + " " + positive),
                         select_products(CATALOG, positive))

    def test_possible_benefit_is_not_a_prohibition(self):
        products = select_products(CATALOG, "Не исключено, что Deposit будет полезен.")
        self.assertEqual([p["key"] for p in products], ["Deposit"])
        self.assertTrue(products[0]["conditional"])

    def test_unknown_need_for_another_product_does_not_cancel_refusal(self):
        note = "Не предлагать Deposit, но пока неизвестно, нужен ли FX Forward. Deposit интересен."
        self.assertEqual(selected(note), [])

    def test_double_negatives_do_not_cancel_a_recommendation(self):
        for note in ("Клиент не отказался от Deposit.", "Клиент не исключает Deposit.",
                     "Нельзя не рассматривать Deposit.", "Нельзя сказать, что Deposit не подходит."):
            with self.subTest(note=note):
                self.assertEqual(selected(note + " Deposit стоит обсудить."), ["Deposit"])

    def test_unrelated_negative(self):
        for note in ("Deposit подходит, но клиент не располагает свободными средствами.",
                     "Кредит не нужен, Deposit стоит обсудить.",
                     "Deposit стоит обсудить, но не стоит переносить встречу.",
                     "Клиенту не подходит график выплат, но Deposit можно обсудить.",
                     "Deposit стоит обсудить, комиссия клиенту не нужна."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), ["Deposit"])

    def test_refusal_wins_in_both_orders(self):
        positive = "Deposit подходит для размещения остатков."
        negative = "Клиент отказался от Deposit."
        for note in (positive + " " + negative, negative + " " + positive,
                     "Deposit подходит, но Deposit не предлагать."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_conflict_inside_one_statement(self):
        for note in ("Deposit стоит обсудить, но лучше не включать.",
                     "Deposit подходит, но клиент отказался.",
                     "Deposit не подходит, но неизвестно почему. Deposit стоит обсудить."):
            with self.subTest(note=note):
                self.assertEqual(selected(note), [])

    def test_absence_of_refusal_is_not_an_endorsement(self):
        self.assertEqual(selected("Клиент не отказался от Deposit."), [])

    def test_positive_order_condition_and_limit(self):
        note = "Repo только при наличии бумаг. IRS для долга. Deposit подходит. XCCY подходит."
        self.assertEqual(selected(note), ["IRS", "Deposit", "XCCY"])
        products = select_products(CATALOG, note, limit=4)
        self.assertEqual([p["conditional"] for p in products], [False, False, False, True])
        self.assertEqual(products[-1]["key"], "Repo")

    def test_rejected_product_never_reaches_plan_or_topics(self):
        note = "Deposit не подходит, но FX Forward стоит обсудить для валютных платежей."
        context = {"client": "Ателье Лунный круг", "profile": "Ателье выпускает макеты.",
                   "note": note, "products": select_products(CATALOG, note), "news": []}
        facts, materials = plan.prepare(context)
        self.assertEqual(materials, {"topics": [{"risk": ctx.PAYMENTS[0],
                                                "topic": ctx.PAYMENTS[1], "intent": ctx.CHECK}]})
        result = plan.assemble(facts, plan.local_answer(materials), "local_fallback")
        validate_plan(result)
        self.assertEqual([p["name"] for p in result["products"]], ["FX Forward"])
        self.assertNotIn("Deposit", str(result))

    def test_only_refusals_stop_before_generation(self):
        note = "Клиент отказался от Deposit. Не обсуждать IRS."
        context = {"client": "Ателье Лунный круг", "profile": "Ателье выпускает макеты.",
                   "note": note, "products": select_products(CATALOG, note), "news": []}
        with self.assertRaisesRegex(ValueError, "Нет подтверждённых продуктов"):
            plan.prepare(context)
