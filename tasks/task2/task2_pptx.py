"""Локальная сборка редактируемой презентации из готового plan.json."""

import argparse
import json
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from io import BytesIO
from math import ceil
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from PIL import ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

if __package__:
    from .task2_plan import check_client_plan
else:
    from task2_plan import check_client_plan


VERSION = "pptx-v2"
NAVY = "172B4D"
TEAL = "087F83"
MINT = "7DE1CF"
GRAY = "52647A"
LIGHT = "F0F6F7"
WHITE = "FFFFFF"
DIVIDER = "CEE0E4"
FONT = "Arial"
SLIDE_WIDTH = Inches(40 / 3)
SLIDE_HEIGHT = Inches(7.5)
MARGIN = 48
TOP = 105
WIDTH = SLIDE_WIDTH.pt - 2 * MARGIN
HEIGHT = SLIDE_HEIGHT.pt - TOP - 40
GAP = 16
PAD = 20
PRODUCT_HEIGHT = HEIGHT - 52 - PAD


def _require_text(item, keys, location):
    if not isinstance(item, dict):
        raise ValueError(f"{location} должен быть объектом JSON.")
    for key in keys:
        if not isinstance(item.get(key), str) or not item[key].strip():
            raise ValueError(f"В поле {location}.{key} нужна непустая строка.")


def validate_plan(plan: dict, *, synthetic=False) -> None:
    """Проверяем структуру итогового плана, включая согласованность статуса новостей."""
    _require_text(plan, ("client", "profile", "focus", "model", "news_status"), "plan")
    if not isinstance(plan.get("products"), list):
        raise ValueError("В products нужен список финансовых продуктов.")
    if not plan["products"]:
        raise ValueError("В products нужен хотя бы один финансовый продукт.")
    for i, product in enumerate(plan["products"]):
        _require_text(product, ("name", "reason", "question"), f"products[{i}]")
        if not isinstance(product.get("conditional"), bool):
            raise ValueError(f"В products[{i}].conditional нужно логическое значение.")
    if not isinstance(plan.get("news"), list):
        raise ValueError("В news нужен список новостей.")
    expected = "available" if plan["news"] else "no_relevant_news"
    if plan["news_status"] != expected:
        raise ValueError("Статус news_status не соответствует содержимому news.")
    for i, item in enumerate(plan["news"]):
        _require_text(item, ("news_id", "event_id", "summary", "source"), f"news[{i}]")
    check_client_plan(plan, require_catalog=synthetic is not True)


def _box(slide, x, y, width, height, color):
    """Все размеры и координаты макета задаются в пунктах."""
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(x), Pt(y), Pt(width), Pt(height))
    _paint(shape, color)


def _paint(shape, color):
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(color)
    shape.line.fill.background()
    shape.shadow.inherit = False


@lru_cache(maxsize=32)
def _font(size, bold):
    """Метрики Arial на macOS и Windows и совместимая замена на Linux."""
    names = ("Arial Bold.ttf", "arialbd.ttf", "LiberationSans-Bold.ttf") if bold else (
        "Arial.ttf", "arial.ttf", "LiberationSans-Regular.ttf"
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size * 4)
        except OSError:
            continue
    return None


def _lines(text, width, size, bold):
    """Строки для оценки высоты. Сохраняем пробелы, разрывы и длинные слова."""
    font = _font(size, bold)
    limit = width * 0.94  # небольшой запас на отличия движков PowerPoint и LibreOffice

    def measure(token):
        if font is None:
            return len(token) * size  # консервативный резерв без системных шрифтов
        return font.getlength(token) / 4

    for paragraph in text.splitlines(keepends=True):
        line, used = "", 0
        for word in re.findall(r"\S+|\s+", paragraph):
            token = word.expandtabs(4).rstrip("\r\n\v")
            length = measure(token) if token else 0
            if not word.isspace() and line and used + length > limit:
                yield line
                line, used = "", 0
            if length > limit and not word.isspace():
                for char in word:
                    advance = measure(char)
                    if used + advance > limit:
                        yield line
                        line, used = "", 0
                    line += char
                    used += advance
            else:
                line += word
                used += length
        if line:
            yield line


@dataclass(frozen=True)
class Block:
    role: str
    text: str
    size: int
    bold: bool = False
    color: str = NAVY
    link: str = ""

    @property
    def spacing(self):
        return ceil(self.size * 1.24)

    @property
    def padding(self):
        # Оставляем место под подпись вопроса на каждой странице.
        return 30 if self.role == "Вопрос" else 0

    def height(self, width):
        return len(list(_lines(self.text, width, self.size, self.bold))) * self.spacing + self.padding + 3


def _pages(blocks, width, height, gap):
    """По возможности переносим блок целиком, не оставляя название продукта отдельно."""
    pages, page, used = [], [], 0
    for block in blocks:
        lines = list(_lines(block.text, width, block.size, block.bold))
        overhead = block.padding + 3
        full = int((height - overhead) // block.spacing)
        if full < 1:
            raise ValueError("Недостаточная высота блока для одной строки.")
        while lines:
            start = used + gap if page else 0
            capacity = int((height - start - overhead) // block.spacing)
            if len(lines) <= capacity:
                page.append(replace(block, text="".join(lines)))
                used = start + len(lines) * block.spacing + overhead
                break
            keep_name = block.role == "Обоснование" and capacity >= 2
            if not page or keep_name:
                # Для последней пары страниц ищем границу предложения ближе к середине.
                balance = len(lines) <= capacity + full
                part = "".join(lines[:capacity])
                midpoint = sum(map(len, lines)) / 2 if balance else len(part)
                ends = [m.end() for m in re.finditer(r"[.!?]\s+", part) if m.end() >= len(part) / 2]
                fallback = len("".join(lines[:min(capacity, ceil(len(lines) / 2))])) if balance else len(part)
                cut = min(ends, key=lambda i: abs(i - midpoint), default=fallback)
                page.append(replace(block, text=part[:cut]))
                # После разрыва внутри строки остаток переносится заново.
                rest = part[cut:] + "".join(lines[capacity:])
                lines = list(_lines(rest, width, block.size, block.bold))
            pages.append(page)
            page, used = [], 0
    if page:
        pages.append(page)
    return pages


def _text(slide, block, x, y, width, *, title=False, right=False):
    height = block.height(width) - block.padding
    if title:
        shape = slide.shapes.title
        shape.left, shape.top = Pt(x), Pt(y)
        shape.width, shape.height = Pt(width), Pt(height)
    else:
        shape = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(width), Pt(height))
    shape.name = block.role
    frame = shape.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.TOP
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    for i, line in enumerate(block.text.split("\n")):
        paragraph = frame.add_paragraph() if i else frame.paragraphs[0]
        paragraph.alignment = PP_ALIGN.RIGHT if right else PP_ALIGN.LEFT
        paragraph.space_before = paragraph.space_after = Pt(0)
        paragraph.line_spacing = Pt(block.spacing)
        run = paragraph.add_run()
        run.text = line
        run.font.name = FONT
        run.font.size = Pt(block.size)
        run.font.bold = block.bold
        run.font.color.rgb = RGBColor.from_string(block.color)
        if block.link:
            run.hyperlink.address = block.link


def _new_slide(prs, title=None):
    # В стандартном шаблоне python-pptx макет 5 содержит только заголовок.
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor.from_string(WHITE if title else NAVY)
    number = Block("Номер слайда", f"{len(prs.slides):02d}", 14, True, TEAL if title else MINT)
    if title:
        _text(slide, Block("Заголовок", title, 31, True), MARGIN, 26, WIDTH - 90, title=True)
        _text(slide, number, 832, 39, 80, right=True)
        _box(slide, MARGIN, 83, WIDTH, 1, DIVIDER)
        _box(slide, MARGIN, 82, 54, 3, TEAL)
    else:
        _text(slide, number, MARGIN, 482, 80)
    return slide


def _bookend(prs, heading, subtitle, synthetic=False):
    """Титул и финал с одинаковой геометрией из редактируемых фигур."""
    width = 620
    blocks = [Block("Заголовок", heading, 46, True, WHITE),
              Block("Подзаголовок", subtitle, 24, False, MINT)]
    if blocks[0].height(width) > 180:
        blocks[0] = replace(blocks[0], size=36)
    for page in _pages(blocks, width, 352, 20):
        slide = _new_slide(prs)
        for start, color in [(676, "284E71"), (753, TEAL), (830, MINT)]:
            shape = slide.shapes.add_shape(MSO_SHAPE.CHEVRON, Pt(start), 0, Pt(130), SLIDE_HEIGHT)
            _paint(shape, color)
        _box(slide, MARGIN, 49, 38, 4, MINT)
        section = "ТЕСТОВЫЙ МАКЕТ · ВЫМЫШЛЕННЫЕ ДАННЫЕ" if synthetic else "ФИНАНСОВЫЕ РЕШЕНИЯ"
        _text(slide, Block("Раздел", section, 13, True, MINT), 100, 42, 460)
        total = sum(b.height(width) for b in page) + (len(page) - 1) * 20
        y = 270 - total / 2
        for i, block in enumerate(page):
            # Уравновешиваем строки, если можно сузить поле без увеличения высоты.
            balanced = next(w for w in (460, 485, 520, 580, width) if block.height(w) == block.height(width))
            _text(slide, block, MARGIN, y, balanced, title=i == 0)
            y += block.height(width) + 20


def add_title_slide(prs, plan, synthetic=False):
    _bookend(prs, plan["client"], plan["focus"], synthetic)


def add_closing_slide(prs, synthetic=False):
    _bookend(prs, "Перейдём к обсуждению", "Спасибо за внимание!", synthetic)


def add_profile_slide(prs, plan):
    blocks = [Block("О компании", plan["profile"], 22),
              Block("Тема встречи", plan["focus"], 22, True)]
    width = WIDTH - 56
    available = HEIGHT if plan["news"] else HEIGHT - 46
    # В каждом блоке оставляем место под подпись и внутренние отступы.
    for page in _pages(blocks, width, available - 56, 56 + GAP):
        slide = _new_slide(prs, "Профиль клиента")
        space = (available - sum(b.height(width) for b in page) - GAP * (len(page) - 1)) / len(page)
        y = TOP
        for block in page:
            height = block.height(width) + space
            _box(slide, MARGIN, y, WIDTH, height, LIGHT)
            _box(slide, MARGIN, y, 4, height, TEAL)
            label_y = y + (space - 32) / 2
            _text(slide, Block("Подпись", block.role, 14, True, TEAL), MARGIN + 28, label_y, width)
            _text(slide, block, MARGIN + 28, label_y + 32, width)
            y += height + GAP
    if not plan["news"]:
        message = Block("Статус новостей", "В доступных материалах релевантные новости не найдены", 16, False, GRAY)
        _text(slide, message, MARGIN, TOP + HEIGHT - 26, WIDTH)


def _product_blocks(product, compact):
    return [Block("Название продукта", product["name"], 23 if compact else 26, True),
            Block("Обоснование", product["reason"], 18 if compact else 20),
            Block("Вопрос", product["question"], 18 if compact else 20, True)]


def _fits_pair(first, second):
    # Высота каждой строки сетки определяется более высокой из двух карточек.
    width = (WIDTH - GAP) / 2 - 2 * PAD
    rows = zip(_product_blocks(first, True), _product_blocks(second, True))
    return sum(max(a.height(width), b.height(width)) for a, b in rows) + 2 * GAP <= PRODUCT_HEIGHT


def add_product_slide(prs, products, start):
    paired = len(products) == 2
    card_width = (WIDTH - GAP) / 2 if paired else WIDTH
    width = card_width - 2 * PAD
    columns = []
    for product in products:
        blocks = _product_blocks(product, paired)
        if not paired and sum(b.height(width) for b in blocks) + 2 * GAP > PRODUCT_HEIGHT:
            compact = _product_blocks(product, True)
            if sum(b.height(width) for b in compact) + 2 * GAP <= PRODUCT_HEIGHT:
                blocks = compact
        columns.append(_pages(blocks, width, PRODUCT_HEIGHT, GAP))
    for part in range(len(columns[0])):
        slide = _new_slide(prs, "Финансовые продукты")
        cards = [column[part] for column in columns]
        heights = [max(b.height(width) for b in row) for row in zip(*cards)]
        extra = PRODUCT_HEIGHT - sum(heights) - (len(heights) - 1) * GAP
        spacing = extra / (len(heights) + 1)
        for i, (product, card) in enumerate(zip(products, cards)):
            x = MARGIN + i * (card_width + GAP)
            _box(slide, x, TOP, card_width, HEIGHT, LIGHT)
            x += PAD
            number = f"{start + i + 1:02d}"
            if part:
                number += "  /  Продолжение"
            _text(slide, Block("Номер продукта", number, 14, True, TEAL), x, TOP + 16, width - 260)
            if product["conditional"]:
                label = Block("Условность", "Требует уточнения условий", 14, True, TEAL)
                _text(slide, label, x + width - 255, TOP + 16, 255, right=True)
            y = TOP + 52 + spacing
            for block, height in zip(card, heights):
                if block.role == "Вопрос":
                    _box(slide, x, y - 6, width, 1, DIVIDER)
                    label = Block("Подпись", "Вопрос для обсуждения", 14, True, TEAL)
                    _text(slide, label, x, y, width)
                _text(slide, block, x, y + block.padding, width)
                y += height + GAP + spacing


def add_product_slides(prs, products):
    i = 0
    while i < len(products):
        pair = i + 1 < len(products) and _fits_pair(products[i], products[i + 1])
        count = 2 if pair else 1
        add_product_slide(prs, products[i:i + count], i)
        i += count


def _is_web_url(source):
    """Проверяем формат локально. Некорректный адрес остаётся обычным текстом."""
    if re.search(r'[\s\x00-\x1f<>"\\]|%(?![\da-fA-F]{2})', source):
        return False
    try:
        url = urlsplit(source)
        if url.scheme not in ("http", "https") or not url.hostname:
            return False
        if ":" not in url.hostname:  # IPv6 в квадратных скобках проверяет urlsplit.
            host = url.hostname.encode("idna").decode("ascii").rstrip(".")
            if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?", part)
                       for part in host.split(".")):
                return False
        # При чтении port urlsplit проверяет формат и диапазон порта.
        return url.port is None or url.port > 0
    except ValueError:
        return False


def _news_cards(news, width):
    """Событие переносится целиком, пока его можно разместить на пустой странице."""
    for i, item in enumerate(news, 1):
        source = item["source"].strip()
        url = source if _is_web_url(source) else ""
        label = urlsplit(url).hostname if url else source
        summary = Block("Событие", item["summary"], 19)
        credit = Block("Источник", label, 14, False, TEAL if url else GRAY, url)
        # На длинных новостях повторяем ссылку, чтобы она оставалась рядом с текстом.
        budget = HEIGHT - 28 - 6 - credit.height(width)
        if budget >= summary.spacing + 3:
            parts = [page + [credit] for page in _pages([summary], width, budget, 0)]
        else:
            parts = _pages([summary, credit], width, HEIGHT - 28, 6)
        for blocks in parts:
            height = sum(b.height(width) for b in blocks) + 6 * (len(blocks) - 1) + 28
            yield i, blocks, height


def add_news_slides(prs, news):
    width = WIDTH - 116
    y = TOP + HEIGHT
    for number, blocks, height in _news_cards(news, width):
        if y + height > TOP + HEIGHT:
            slide = _new_slide(prs, "Актуальные события")
            y = TOP
        _box(slide, MARGIN, y, WIDTH, height, LIGHT)
        _text(slide, Block("Номер события", f"{number:02d}", 21, True, TEAL),
              MARGIN + 12, y + 14, 58, right=True)
        _box(slide, MARGIN + 82, y + 16, 1, height - 32, DIVIDER)
        top = y + 14
        for block in blocks:
            _text(slide, block, MARGIN + 96, top, width)
            top += block.height(width) + 6
        y += height + 12


def generate_pptx(plan: dict, output_path: Path) -> Path:
    """Клиентский режим всегда требует проверенный каталог и обоснования."""
    return _generate_pptx(plan, output_path, synthetic=False)


def verify_pptx(path: Path, plan: dict) -> int:
    """Проверяем архив и повторно открываем записанный файл до публикации."""
    with ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("Повреждён архив PPTX.")
    slides = Presentation(path).slides
    if len(slides) < 4 or any(slide.shapes.title is None or not slide.shapes.title.text for slide in slides):
        raise ValueError("Неполная структура презентации.")
    if (not plan["client"].startswith(slides[0].shapes.title.text)
            or slides[-1].shapes.title.text != "Перейдём к обсуждению"):
        raise ValueError("Проверь титульный и заключительный слайды.")
    return len(slides)


def generate_synthetic_pptx(plan: dict, output_path: Path) -> Path:
    """Только для проверки дизайна на вымышленных данных."""
    return _generate_pptx(plan, output_path, synthetic=True)


def _generate_pptx(plan, output_path, *, synthetic):
    validate_plan(plan, synthetic=synthetic)
    output_path = Path(output_path)
    if output_path.suffix.lower() != ".pptx":
        raise ValueError("Укажи выходной файл с расширением .pptx.")

    prs = Presentation()
    prs.slide_width = SLIDE_WIDTH
    prs.slide_height = SLIDE_HEIGHT
    add_title_slide(prs, plan, synthetic)
    add_profile_slide(prs, plan)
    add_product_slides(prs, plan["products"])
    add_news_slides(prs, plan["news"])
    add_closing_slide(prs, synthetic)

    # Сначала собираем весь PPTX в памяти. Режим xb исключает перезапись файла.
    buffer = BytesIO()
    prs.save(buffer)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("xb") as file:
        file.write(buffer.getbuffer())
    return output_path


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", type=Path, required=True, help="Путь к plan.json")
    parser.add_argument("--output", type=Path, required=True, help="Путь к файлу .pptx")
    parser.add_argument("--synthetic", action="store_true", help="Только тестовый макет с вымышленными продуктами")
    args = parser.parse_args()
    try:
        plan = json.loads(args.input.read_text(encoding="utf-8-sig"))
        generate = generate_synthetic_pptx if args.synthetic else generate_pptx
        path = generate(plan, args.output)
    except FileExistsError:
        parser.exit(1, "Файл уже существует. Выбери другое имя в --output.\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Не удалось создать презентацию. {error}\n")
    print("Тестовый макет сохранён в" if args.synthetic else "Презентация сохранена в", path)


if __name__ == "__main__":
    main()
