"""Локальные проверки генератора PPTX на полностью вымышленных планах."""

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
from pptx.enum.text import MSO_AUTO_SIZE

from tasks.task2.task2_pptx import generate_pptx, generate_synthetic_pptx, validate_plan


def example(products=2, news=2):
    return {
        "client": "Ателье «Облачный парус»",
        "profile": "Ателье шьёт паруса для музейных макетов.",
        "focus": "Финансирование закупок ткани",
        "model": "hidden-demo-model",
        "products": [
            {
                "name": f"Программа «Парус {i}»",
                "reason": f"Закупка ткани для заказа {i}.",
                "question": f"Планируете ли вы закупку для заказа {i}?",
                "conditional": i % 2 == 0,
            }
            for i in range(products)
        ],
        "news": [
            {
                "news_id": f"hidden-news-{i}",
                "event_id": f"hidden-event-{i}",
                "summary": f"Ателье представило макет парусника «Облако {i}».",
                "source": f"https://parus.example/news/{i}",
            }
            for i in range(news)
        ],
        "news_status": "available" if news else "no_relevant_news",
    }


def texts(slide):
    return [shape.text for shape in slide.shapes if shape.has_text_frame and shape.text]


def fields(slide, role):
    return [shape.text for shape in slide.shapes if shape.name == role]


def links(prs):
    return [
        run.hyperlink.address
        for slide in prs.slides
        for shape in slide.shapes if shape.has_text_frame
        for paragraph in shape.text_frame.paragraphs
        for run in paragraph.runs if run.hyperlink.address
    ]


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.folder / "result" / "slides.pptx"
        self.plan = example()

    def render(self):
        path = generate_synthetic_pptx(self.plan, self.output)
        self.assertEqual(path, self.output)
        return Presentation(path)

    def test_round_trip_and_widescreen(self):
        original = deepcopy(self.plan)
        prs = self.render()
        self.assertEqual(self.plan, original)
        with ZipFile(self.output) as archive:
            self.assertIsNone(archive.testzip())
        self.assertEqual(prs.slide_width * 9, prs.slide_height * 16)
        self.assert_geometry(prs)

    def test_title_and_profile(self):
        prs = self.render()
        self.assertEqual(prs.slides[0].shapes.title.text, self.plan["client"])
        self.assertIn(self.plan["focus"], texts(prs.slides[0]))
        self.assertIn(self.plan["profile"], texts(prs.slides[1]))
        self.assertIn(self.plan["focus"], texts(prs.slides[1]))

    def test_short_pairs_and_single_product_keep_order(self):
        self.plan = example(products=7)
        prs = self.render()
        slides = [s for s in prs.slides if fields(s, "Название продукта")]
        self.assertEqual([len(fields(s, "Название продукта")) for s in slides], [2, 2, 2, 1])
        for role, key in [("Название продукта", "name"), ("Обоснование", "reason"), ("Вопрос", "question")]:
            actual = [text for slide in prs.slides for text in fields(slide, role)]
            self.assertEqual(actual, [item[key] for item in self.plan["products"]])
        all_text = [text for slide in prs.slides for text in texts(slide)]
        for product in self.plan["products"]:
            self.assertEqual(all_text.count(product["question"]), 1)

    def test_conditional_label_only_for_conditional_products(self):
        self.plan = example(products=3)
        self.plan["products"][2]["conditional"] = False
        prs = self.render()
        self.assertEqual(fields(prs.slides[2], "Условность"), ["Требует уточнения условий"])
        self.assertNotIn("Требует уточнения условий", texts(prs.slides[3]))

    def test_long_reason_uses_full_width_before_splitting(self):
        self.plan = example(products=3)
        reason = "Предложение можно обсудить при закупке материалов. " * 7 + "Конец текста."
        self.plan["products"][0]["reason"] = reason
        prs = self.render()
        self.assertEqual(fields(prs.slides[2], "Обоснование"), [reason])
        self.assertEqual(len(fields(prs.slides[2], "Название продукта")), 1)
        self.assertEqual(len(fields(prs.slides[3], "Название продукта")), 2)

    def test_long_client_and_product_names(self):
        self.plan["client"] = "Проектная мастерская реставрации и художественной отделки «Полярная палитра»"
        product = self.plan["products"][0]
        product["name"] = "Соглашение о финансировании закупок и восстановлении " * 3 + "витражей"
        prs = self.render()
        self.assertEqual(prs.slides[0].shapes.title.text, self.plan["client"])
        self.assertEqual(fields(prs.slides[2], "Название продукта"), [product["name"]])
        self.assertEqual(fields(prs.slides[3], "Название продукта"), [self.plan["products"][1]["name"]])

    def test_unfamiliar_client_and_product(self):
        self.plan = example(products=1)
        self.plan["client"] = "Лаборатория «Цвет снега»"
        self.plan["products"][0]["name"] = "Аванс «Полярная палитра»"
        prs = self.render()
        self.assertIn(self.plan["client"], texts(prs.slides[0]))
        self.assertIn(self.plan["products"][0]["name"], texts(prs.slides[2]))

    def test_news_order_sources_and_hidden_metadata(self):
        self.plan = example(news=8)
        prs = self.render()
        news = self.plan["news"]
        self.assertEqual([t for s in prs.slides for t in fields(s, "Событие")],
                         [item["summary"] for item in news])
        self.assertEqual([t for s in prs.slides for t in fields(s, "Номер события")],
                         [f"{i:02d}" for i in range(1, len(news) + 1)])
        for slide in prs.slides:
            self.assertNotIn("hidden-", " ".join(texts(slide)))
        self.assertEqual(links(prs), [item["source"] for item in news])
        self.assertEqual([t for s in prs.slides for t in fields(s, "Источник")],
                         ["parus.example"] * len(news))

    def test_news_density_depends_on_summary_length(self):
        self.plan = example(news=6)
        for item in self.plan["news"][4:]:
            item["summary"] += " Мастерская согласовала план сборки выставочного макета." * 9
        prs = self.render()
        groups = [fields(slide, "Событие") for slide in prs.slides if fields(slide, "Событие")]
        self.assertGreater(len(groups[0]), len(groups[-1]))
        self.assertEqual([text for group in groups for text in group],
                         [item["summary"] for item in self.plan["news"]])

    def test_only_http_and_https_addresses_are_clickable(self):
        sources = [
            "http://example.org/a", "https://example.org/b?c=1&d=2",
            "Вестник ателье", "file:///tmp/test", "ftp://example.org",
            "http://", "https://bad host/", "https://[bad", "https://example.org:99999",
            "https://-bad.example", "https://example.org/%zz",
        ]
        self.plan = example(news=len(sources))
        for item, source in zip(self.plan["news"], sources):
            item["source"] = source
        prs = self.render()
        self.assertEqual(links(prs), sources[:2])
        content = [text for slide in prs.slides for text in fields(slide, "Источник")]
        self.assertEqual(content, ["example.org", "example.org", *sources[2:]])

    def test_no_news(self):
        self.plan = example(products=1, news=0)
        prs = self.render()
        self.assertNotIn("Актуальные события", [s.shapes.title.text for s in prs.slides])
        self.assertIn("В доступных материалах релевантные новости не найдены", texts(prs.slides[1]))
        self.assertFalse(any(fields(s, "Событие") for s in prs.slides))

    def test_closing_slide_is_last_with_or_without_news(self):
        for count, news in [(1, 0), (2, 1), (5, 9)]:
            with self.subTest(count=count, news=news):
                self.plan = example(count, news)
                self.output = self.folder / f"closing-{count}.pptx"
                prs = self.render()
                titles = [s.shapes.title.text for s in prs.slides]
                self.assertEqual(titles.count("Перейдём к обсуждению"), 1)
                self.assertEqual(titles[-1], "Перейдём к обсуждению")
                last = prs.slides[-1]
                self.assertIn("Спасибо за внимание!", texts(last))
                self.assertEqual(last.background.fill.fore_color.rgb, prs.slides[0].background.fill.fore_color.rgb)

    def test_long_content_preserved_across_pages(self):
        self.plan = example(products=1, news=1)
        product = self.plan["products"][0]
        product["reason"] = "Закупку материалов нужно согласовать до начала проекта. " * 26 + "Итог."
        product["question"] = "Как вы учитываете " + "сроки согласования поставок и " * 40 + "монтаж?"
        item = self.plan["news"][0]
        item["summary"] = "Макет " + "ДлинноеСлово" * 100 + " готов."
        self.plan["profile"] = "Первая строка.\n" + "Вторая строка. " * 95 + "Последняя строка."
        prs = self.render()
        for role, original in [("Обоснование", product["reason"]), ("Вопрос", product["question"]),
                               ("Событие", item["summary"]), ("О компании", self.plan["profile"])]:
            chunks = [text for slide in prs.slides for text in fields(slide, role)]
            self.assertGreater(len(chunks), 1)
            self.assertEqual("".join(chunks), original)
        self.assert_geometry(prs)

    def test_continuations_keep_sentences_and_source(self):
        self.plan = example(products=1, news=1)
        sentence = "Ателье собрала команда мастеров из разных городов."
        story = " ".join([sentence] * 30)
        self.plan["products"][0]["reason"] = story
        self.plan["news"][0]["summary"] = story
        prs = self.render()
        self.assertIn(self.plan["products"][0]["name"], texts(prs.slides[2]))
        self.assertTrue(fields(prs.slides[2], "Обоснование"))
        for role in ("Обоснование", "Событие"):
            chunks = [text for s in prs.slides for text in fields(s, role)]
            self.assertGreater(len(chunks), 1)
            self.assertEqual("".join(chunks), story)
            self.assertTrue(all(chunk.rstrip().endswith(".") for chunk in chunks))
        self.assertEqual(links(prs), [self.plan["news"][0]["source"]] * len(chunks))

    def assert_geometry(self, prs):
        for i, slide in enumerate(prs.slides, 1):
            self.assertEqual(fields(slide, "Номер слайда"), [f"{i:02d}"])
            self.assertTrue(slide.shapes.title.text.strip())
            self.assertGreater(len(texts(slide)), 2)
            boxes = []
            for shape in slide.shapes:
                self.assertGreaterEqual(shape.left, 0)
                self.assertGreaterEqual(shape.top, 0)
                self.assertLessEqual(shape.left + shape.width, prs.slide_width)
                self.assertLessEqual(shape.top + shape.height, prs.slide_height)
                if not shape.has_text_frame or not shape.text:
                    continue
                for other in boxes:
                    overlaps = (shape.left < other.left + other.width and other.left < shape.left + shape.width
                                and shape.top < other.top + other.height and other.top < shape.top + shape.height)
                    self.assertFalse(overlaps, (i, shape.name, other.name))
                boxes.append(shape)
                self.assertEqual(shape.text_frame.auto_size, MSO_AUTO_SIZE.NONE)
                minimum = 12 if shape.name in ("Источник", "Подпись", "Номер слайда", "Номер продукта",
                                               "Условность", "Раздел") else 16
                for paragraph in shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        self.assertGreaterEqual(run.font.size.pt, minimum)

    def test_geometry_font_sizes_and_numbering(self):
        self.plan = example(products=7, news=11)
        self.plan["products"][2]["reason"] = "Отдельный материал.\n" * 8 + "Итог."
        self.assert_geometry(self.render())

    def test_missing_and_invalid_fields_before_writing(self):
        for key in self.plan:
            with self.subTest(missing=key):
                plan = self.plan.copy()
                del plan[key]
                with self.assertRaises(ValueError):
                    generate_pptx(plan, self.output)
        for key, value in [
            ("client", "  "), ("profile", None), ("model", 42), ("focus", []),
            ("products", {}), ("products", [None]), ("news", {}), ("news", [1]),
            ("news_status", "unknown"), ("news_status", "no_relevant_news"), ("news", []),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                generate_pptx({**self.plan, key: value}, self.output)
        self.assertFalse(self.output.exists())

    def test_invalid_product_and_news_fields(self):
        for group in ("products", "news"):
            for key in self.plan[group][0]:
                with self.subTest(group=group, key=key):
                    plan = deepcopy(self.plan)
                    plan[group][0][key] = 1 if key == "conditional" else " "
                    with self.assertRaisesRegex(ValueError, key):
                        validate_plan(plan)
                    del plan[group][0][key]
                    with self.assertRaisesRegex(ValueError, key):
                        validate_plan(plan)

    def test_empty_products(self):
        with self.assertRaisesRegex(ValueError, "хотя бы один финансовый продукт"):
            generate_pptx(example(products=0), self.output)
        self.assertFalse(self.output.exists())

    def test_no_network(self):
        with patch("socket.getaddrinfo") as resolve, patch("socket.socket.connect") as connect:
            self.render()
        resolve.assert_not_called()
        connect.assert_not_called()

    def test_no_overwrite(self):
        self.render()
        original = self.output.read_bytes()
        with self.assertRaises(FileExistsError):
            generate_synthetic_pptx(example(news=0), self.output)
        self.assertEqual(self.output.read_bytes(), original)

    def test_standalone_cli(self):
        source = self.folder / "plan.json"
        source.write_text(json.dumps(self.plan, ensure_ascii=False), encoding="utf-8")
        script = Path(__file__).resolve().with_name("task2_pptx.py")
        command = [sys.executable, "-B", str(script), "--input", str(source), "--output", str(self.output)]
        strict = subprocess.run(command, cwd=self.folder, capture_output=True, text=True)
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn("каталоге", strict.stderr)
        self.assertFalse(self.output.exists())
        result = subprocess.run(
            [*command, "--synthetic"],
            cwd=self.folder, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Presentation(self.output).slides[0].shapes.title.text, self.plan["client"])
        self.assertIn("Тестовый макет", result.stdout)

    def test_synthetic_mode_is_explicit_and_visible(self):
        with self.assertRaisesRegex(ValueError, "каталоге"):
            generate_pptx(self.plan, self.output)
        self.assertFalse(self.output.exists())
        prs = self.render()
        for slide in (prs.slides[0], prs.slides[-1]):
            self.assertIn("ТЕСТОВЫЙ МАКЕТ", " ".join(texts(slide)))

    def test_synthetic_mode_does_not_accept_tampered_catalog_products(self):
        self.plan = example(products=1)
        self.plan["products"][0]["name"] = "Deposit"
        with self.assertRaises(ValueError):
            generate_synthetic_pptx(self.plan, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
