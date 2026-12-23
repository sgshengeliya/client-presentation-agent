"""Во внешний запрос попадают только значения из этого словаря."""

import re

VERSION = "categories-v1"
PARAMETERS = "уточнить параметры"
CHECK = "проверить условие"

INTEREST = "Изменение стоимости заимствований"
CURRENCY = "Колебания валютных курсов"
PRICES = "Изменение рыночных цен"
LIQUIDITY = "Нехватка или избыток денежных средств"

# Названия продуктов используются только для локального поиска темы.
TOPICS = {
    "IRS": (INTEREST, "Чувствительность расходов по долгу к изменению ставок"),
    "FX Forward": (CURRENCY, "Планирование расчётов в иностранной валюте"),
    "Option Collar": (CURRENCY, "Допустимые колебания курса и сохранение выгоды при его изменении"),
    "XCCY": (CURRENCY, "Согласование валюты долга и поступлений"),
    "Commodity Hedge": (PRICES, "Зависимость бюджета от цен на сырьё"),
    "Repo": (LIQUIDITY, "Потребность в краткосрочном финансировании под залог ценных бумаг"),
    "Deposit": (LIQUIDITY, "Срок размещения свободных средств и доступ к ним"),
    "Structured Note": (LIQUIDITY, "Горизонт вложений и допустимый уровень риска"),
    "DCD": (CURRENCY, "Готовность к обмену валюты при возврате средств"),
    "Prepaid Forward": (LIQUIDITY, "Потребность в авансе под будущие поставки"),
}
PAYMENTS = (CURRENCY, "Сроки платежей в иностранной валюте")
RECEIPTS = (CURRENCY, "Планирование поступлений в иностранной валюте")
PURCHASES = (PRICES, "Влияние закупочных цен на расходы")
SALES = (PRICES, "Влияние отпускных цен на выручку")
ALLOWED = set(TOPICS.values()) | {PAYMENTS, RECEIPTS, PURCHASES, SALES}


def category(product, profile):
    """Исходный текст влияет только на выбор готовой категории."""
    name = product["key"]
    if name not in TOPICS:
        raise ValueError("Для выбранного продукта нет разрешённой категории.")
    evidence = product["evidence"]
    if name == "FX Forward":
        if re.search(r"выручк|поступлен", evidence, re.I):
            return RECEIPTS
        if re.search(r"платеж|платёж|импорт|закуп", evidence, re.I):
            return PAYMENTS
    if name == "Commodity Hedge":
        if re.search(r"топлив|затрат|закуп|логистик", evidence, re.I):
            return PURCHASES
        if re.search(r"экспортн\w* выручк|выручк[^.]*к цен", profile, re.I):
            return SALES
    return TOPICS[name]


def minimize(context):
    topics = []
    for product in context["products"]:
        risk, topic = category(product, context["profile"])
        intent = CHECK if product["conditional"] else PARAMETERS
        topics.append({"risk": risk, "topic": topic, "intent": intent})
    return {"topics": topics}


def check_allowed(materials):
    """Перед сериализацией проверяем точный набор полей и допустимые сочетания."""
    if not isinstance(materials, dict) or set(materials) != {"topics"} or not isinstance(materials["topics"], list):
        raise ValueError("Ожидается только список нейтральных тем.")
    if not materials["topics"]:
        raise ValueError("Нет разрешённых тем для встречи.")
    for item in materials["topics"]:
        if (not isinstance(item, dict) or set(item) != {"risk", "topic", "intent"}
                or not all(isinstance(value, str) for value in item.values())
                or (item["risk"], item["topic"]) not in ALLOWED
                or item["intent"] not in (CHECK, PARAMETERS)):
            raise ValueError("В запросе обнаружено поле или значение вне разрешённого словаря.")
