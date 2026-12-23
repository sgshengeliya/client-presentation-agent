"""Факты берём из retrieval. Модель формулирует повестку и вопросы встречи."""

import json
import re

if __package__:
    from . import task2_context as categories
    from . import task2_content as content
    from .task2_data import client_pattern
else:
    import task2_context as categories
    import task2_content as content
    from task2_data import client_pattern


PROMPT_VERSION = "meeting-v6"
LIMITS = {"profile": 200, "focus": 80, "reason": 170, "question": 110, "summary": 190}

SYSTEM = f"""Ты финансовый менеджер. Подготовь повестку деловой встречи на русском языке.
Входной массив topics содержит риск, тему и цель обсуждения. Порядок тем важен.
Верни только JSON по схеме, без Markdown и дополнительных полей. В каждом значении одна строка.
В focus укажи конкретную финансовую тему из входных данных, максимум {LIMITS["focus"]} символов,
без точки и вопросительного знака. Например, «Стоимость заимствований», «Управление ликвидностью»,
«Планирование валютных платежей» или «Влияние закупочных цен на расходы». Выбери подходящий риск.
Задай разные вопросы в порядке тем, по одному на каждую. Для первой темы заполни ask_0,
для второй ask_1 и так далее. В каждом вопросе минимум три слова и максимум {LIMITS["question"]} символов.
Для каждого вопроса сначала прочитай intent. У цели вопроса приоритет над словами в topic.
При «проверить условие» сначала выясни, есть ли потребность или соответствующее обстоятельство.
Клиент должен иметь возможность ответить «нет». Начинай естественно, например «Есть ли у вас»,
«Возникает ли потребность», «Планируете ли вы», «Важно ли для вас» или «Бывают ли у вас».
Не спрашивай о сроках, суммах, размере ставки, комиссиях, доступе к средствам и других параметрах,
даже если они упомянуты в теме. Не добавляй второй вопрос. Частица «ли» необязательна.
Выбирай пример только для подходящей темы.
«Планируете ли вы платежи в иностранной валюте?»
«Есть ли у вас обязательства с плавающей процентной ставкой?»
«Важно ли для вас ограничить влияние закупочных цен на расходы?»
«Возникает ли потребность в финансировании под залог ценных бумаг?»
«У вас есть временно свободные средства?»
Только при «уточнить параметры» спроси об одном конкретном сроке, приоритете или критерии решения.
Начни, например, с «Как», «Когда» или «На какой срок».
Называй предмет вопроса прямо.
Различай платежи и поступления, закупки и продажи. Для валютных расчётов упомяни валюту
или курс. Задавай вопрос о задаче клиента без предположений о его ситуации.
Пиши так, как спросил бы клиентский менеджер на встрече. Обращайся на «вы»,
согласуй падежи и числа, избегай канцеляризмов и конструкций вроде «Какой у вас риск?».
Не повторяй вопросы. Не добавляй сведений о клиенте, не называй компании и продукты,
не добавляй суммы, даты, числа, прогнозы или гарантии. В значениях используй русские
буквы, пробелы, запятые, тире, дефисы и один вопросительный знак в конце каждого вопроса."""


VALIDATION_CODES = {
    "invalid_api_structure", "invalid_finish_reason", "invalid_json", "markdown_wrapper",
    "duplicate_json_keys", "missing_fields", "unexpected_fields", "invalid_field_type",
    "empty_field", "length_violation", "invalid_characters", "unsafe_content", "invalid_focus",
    "invalid_question_format", "invalid_conditional_question", "topic_mismatch",
    "duplicate_questions", "unknown_validation_error",
}
VALIDATION_RULES = {
    "choices", "message_content", "expected_stop", "http_json", "expected_object",
    "missing_and_extra", "max_length", "prohibited_claim", "focus_question", "risk_term",
    "question_mark", "premature_parameters", "unsupported_opening", "min_words",
    "repeated_word", "currency_term", "topic_term", "premature_access", "need_check",
    "original_duplicate", "normalized_duplicate",
}


class ValidationError(ValueError):
    """Сообщение для локальной проверки отделено от кодов для журнала."""

    def __init__(self, code, message, field=None, rule=None):
        super().__init__(message)
        self.code = code if code in VALIDATION_CODES else "unknown_validation_error"
        self.field = field
        self.rule = rule if rule in VALIDATION_RULES else None

    def diagnostic(self, materials):
        expected = schema_for(materials)["properties"]
        return {"code": self.code, "field": self.field if self.field in expected else None,
                "rule": self.rule}


def first_sentence(text):
    return re.split(r"(?<=[.!?])\s+", " ".join(text.split()), maxsplit=1)[0]


def news_excerpt(item, client):
    """Ищем цельную цитату. Если она не помещается, не обрезаем смысл."""
    pattern = client_pattern(client)
    title = item["title"]
    # Длинные заголовки иногда заканчиваются указанием источника.
    headline = re.split(r",?\s+[—–]\s+сообща(?:ет|ют)\b", title, flags=re.I)[0].rstrip(",")
    sentences = re.split(r"(?<=[.!?])\s+", item["body"])
    for text in [headline, *sentences]:
        if text != headline and not text.endswith((".", "!", "?")):
            continue
        if 15 <= len(text) <= LIMITS["summary"] and pattern.search(text):
            return text
    return None


def client_profile(profile):
    """Берём описание деятельности без дальнейших оценок финансового положения."""
    profile = first_sentence(profile)
    if re.search(r"нагрузк|чувствительн|зависимост|устойчив\w* .*поток|оборотн\w* капитал", profile, re.I):
        activity, sep, _ = profile.partition(" с ")
        if not sep or not activity.strip():
            raise ValueError("Нужна проверка описания деятельности клиента.")
        profile = activity + "."
    content.check_text(profile)
    if not profile or len(profile) > LIMITS["profile"] or re.search(r"\d|%", profile):
        raise ValueError("Нужна проверка клиентского профиля.")
    return profile


def profile_with_facts(activity, pairs):
    """Оставляем только те нейтральные факты, без которых нельзя перепроверить план."""
    visible = content.confirmed_needs(activity)
    extra = [text for pair, text in content.PUBLIC_FACTS.items() if pair in pairs and pair not in visible]
    profile = " ".join([activity, *extra])
    if len(profile) > LIMITS["profile"]:
        raise ValueError("Нужна проверка длины клиентского профиля.")
    return profile


def profile_facts(profile):
    """В загруженном JSON после описания допустимы только точные утверждённые фразы."""
    activity = client_profile(profile)
    pairs = content.confirmed_needs(activity)
    if not content.NEGATIVE.search(profile.casefold()):
        pairs.update(pair for pair, text in content.PUBLIC_FACTS.items() if text in profile)
    if profile != profile_with_facts(activity, pairs):
        raise ValueError("Проверь описание деятельности и факты в клиентском плане.")
    return pairs


def prepare(context):
    """Доказательства остаются в retrieval. В план включаем только клиентские поля."""
    profile = client_profile(context["profile"])
    content.check_text(context["client"])
    if not context["products"]:
        raise ValueError("Нет подтверждённых продуктов для обсуждения.")
    materials = categories.minimize(context)
    facts = {"client": context["client"], "profile": profile, "products": [], "news": []}
    confirmed = set()
    for i, product in enumerate(context["products"]):
        evidence = product["evidence"].strip()
        name = product["key"]
        content.check_refusal(context["profile"], name)
        if (not evidence or evidence not in context["note"] or not product.get("body", "").strip()
                or not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", evidence, re.I)):
            raise ValueError(f"Проверь основание для продукта {i}.")
        topic = materials["topics"][i]
        pair = topic["risk"], topic["topic"]
        # Заметка определяет тему и может требовать уточнения, но не подтверждает потребность.
        reason, conditional = content.client_reason(pair, context["profile"], product["conditional"])
        if len(reason) > LIMITS["reason"] or any(p["name"] == name for p in facts["products"]):
            raise ValueError(f"Проверь клиентское обоснование для продукта {i}.")
        if conditional:
            topic["intent"] = categories.CHECK
        else:
            confirmed.add(pair)
        facts["products"].append({"name": name, "reason": reason, "conditional": conditional})

    facts["profile"] = profile_with_facts(profile, confirmed)
    seen = set()
    pattern = client_pattern(context["client"])
    for news in context["news"]:
        if news.get("company") not in (None, "", "не определена", context["client"]):
            continue
        if not (pattern.search(news["title"]) or pattern.search(news["body"])):
            continue
        quote = news_excerpt(news, context["client"])
        if not quote:
            raise ValueError("Нет короткой цитаты с упоминанием клиента. Проверь новости вручную.")
        item = {"news_id": news["key"], "event_id": news["event_id"],
                "source": news["source"], "summary": quote}
        keys = news_keys(item)
        if keys & seen:
            continue
        seen.update(keys)
        content.check_source(item["source"])
        content.check_text(quote)
        facts["news"].append(item)
    facts["news_status"] = "available" if facts["news"] else "no_relevant_news"
    content.check_private_overlap(context, facts)
    categories.check_allowed(materials)
    return facts, materials


def news_keys(item):
    if not all(isinstance(item[k], str) and item[k].strip() for k in ("news_id", "event_id")):
        raise ValueError("Нужны идентификаторы публикации и события.")
    summary = " ".join(re.findall(r"\w+", item["summary"].casefold()))
    return {("news", item["news_id"]), ("event", item["event_id"]), ("summary", summary)}


def schema_for(materials):
    fields = {"focus": {"type": "string", "minLength": 1, "maxLength": LIMITS["focus"]}}
    for i in range(len(materials["topics"])):
        fields[f"ask_{i}"] = {"type": "string", "minLength": 1, "maxLength": LIMITS["question"]}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def unique_fields(pairs, expected=()):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("duplicate_json_keys", "В JSON повторяется ключ.",
                                  key if key in expected else None)
        result[key] = value
    return result


# Смысловые группы включают синонимы и разные формы слов.
# Для вопроса важна конкретная тема, для заголовка достаточно основного риска.
RISK_TERMS = {
    categories.INTEREST: r"процентн|ставк|ставок|заимствован|фондирован|долг|кредит",
    categories.CURRENCY: r"валют|курс",
    categories.PRICES: r"цен(?!н|тр)|сырь|закупочн",
    categories.LIQUIDITY: r"ликвидност|финансирован|средств|денежн|размещен|вложен|остатк|аванс",
}

QUESTION_TERMS = {
    categories.TOPICS["IRS"]: r"ставк|ставок|процентн|стоимост\w* (?:долга|заимствований|кредитов)",
    categories.TOPICS["FX Forward"]: r"валют|курс",
    categories.TOPICS["Option Collar"]: r"курс|диапазон|коридор|колебани\w* валют",
    categories.TOPICS["XCCY"]: r"долг|обязательств|заимствован|кредит|погашени",
    categories.TOPICS["Commodity Hedge"]: r"цен|сырь",
    categories.TOPICS["Repo"]: r"финансирован|залог|обеспечени|ценн\w* бумаг|привлеч",
    categories.TOPICS["Deposit"]: r"размест|размещ|свободн\w* (?:денежн\w* )?(?:средств|остат)|ликвидност|доступ\w* к (?:деньг|средств)",
    categories.TOPICS["Structured Note"]: r"вложен|инвестиц|риск|потер",
    categories.TOPICS["DCD"]: r"конверт|обмен|валют",
    categories.TOPICS["Prepaid Forward"]: r"аванс|предоплат|постав",
    categories.PAYMENTS: r"плат[её]ж|расч[её]т|рассчитыва|оплат|перевод",
    categories.RECEIPTS: r"поступлен|выручк|получ|доход",
    categories.PURCHASES: r"закуп|покуп|затрат|расход|издерж|себестоимост",
    categories.SALES: r"выручк|реализаци|продаж|отпускн|доход",
}


# Начала вопросов о наличии, намерении или потребности. «Ли» может идти после них.
CONDITION_WORDS = set("""
    есть бывает бывают возникает возникают появляется появляются остается остаются
    имеется имеются ожидаете ожидается ожидаются планируете рассматриваете
    предусмотрен предусмотрена предусмотрены предусмотрено определили
    нужен нужна нужно нужны требуется требуются заинтересованы готовы хотите
    актуален актуальна актуально актуальны важно интересно
""".split())


def condition_error(question):
    """Возвращаем код первого нарушения формы условного вопроса."""
    text = question.lower().replace("ё", "е")
    # «Есть ли периоды, когда ...» проверяет наличие. «... и когда» добавляет вопрос о дате.
    if re.search(r"\b(?:как(?:ой|ая|ие|ую|их|ом)|(?:и|а) когда|сколько|срок\w*|сумм\w*|объем\w*|"
                 r"на (?:день|неделю|месяц|квартал|год))\b", text):
        return "premature_parameters"
    text = text.removeprefix("подскажите, ")
    text = re.sub(r"^(?:у вас|у вашей компании|в вашей компании|вы|вам|для вас) ", "", text)
    if text.partition(" ")[0] not in CONDITION_WORDS:
        return "unsupported_opening"
    return None


def checks_condition(question, *, opening_only=False):
    if condition_error(question):
        return False
    return opening_only or any(asks_about_need(question, pair) for pair in NEED_QUESTIONS)


def check_meaning(key, value, topics, *, allow_fallback=False):
    if key == "focus":
        if value.endswith("?"):
            raise ValidationError("invalid_focus", "Поле focus не должно заканчиваться вопросительным знаком.",
                                  key, "focus_question")
        patterns = [RISK_TERMS[t["risk"]] for t in topics]
        if not any(re.search(r"\b(?:" + pattern + ")", value, re.I) for pattern in patterns):
            raise ValidationError("invalid_focus", "Тема focus не связана с заданными финансовыми рисками.",
                                  key, "risk_term")
        return value

    topic = topics[int(key.split("_")[1])]
    if not value.endswith("?"):
        raise ValidationError("invalid_question_format", f"В конце {key} отсутствует вопросительный знак.",
                              key, "question_mark")
    if topic["intent"] == categories.CHECK:
        rule = condition_error(value)
        if rule:
            raise ValidationError("invalid_conditional_question",
                                  f"В {key} сначала проверь условие — есть ли потребность или возможность. "
                                  "Параметры пока не уточняй.", key, rule)
    elif not re.match(r"^(?:(?:(?:на|по|при|в|от|к|за|с|для) )?(?:как\w*|чем|чего|что|сколько)|"
                      r"когда|где|насколько|каков\w*|почему|\w+ ли)\b", value, re.I):
        raise ValidationError("invalid_question_format",
                              f"В {key} ожидается вопросительное слово или оборот с «ли».", key, "unsupported_opening")
    too_short = len(value.split()) < 3
    if too_short or re.search(r"\b(\w+)\s+\1\b", value, re.I):
        raise ValidationError("invalid_question_format", f"В {key} нужен полный вопрос без повторов слов.",
                              key, "min_words" if too_short else "repeated_word")
    pair = topic["risk"], topic["topic"]
    if pair in (categories.PAYMENTS, categories.RECEIPTS, categories.TOPICS["XCCY"]):
        if not re.search(r"\b(?:валют|курс)", value, re.I):
            raise ValidationError("topic_mismatch", f"В {key} не указана связь с валютой расчётов.",
                                  key, "currency_term")
    pattern = QUESTION_TERMS[pair]
    if not re.search(r"\b(?:" + pattern + ")", value, re.I):
        raise ValidationError("topic_mismatch", f"Вопрос {key} не соответствует теме обсуждения.", key, "topic_term")
    if topic["intent"] == categories.CHECK and pair == categories.TOPICS["Deposit"]:
        if re.search(r"\bдоступ\w* к", value, re.I):
            raise ValidationError("invalid_conditional_question",
                                  f"В {key} сначала проверь условие наличия свободных средств, затем обсуждай доступ.",
                                  key, "premature_access")
    if topic["intent"] == categories.CHECK and not asks_about_need(value, pair):
        if not allow_fallback:
            raise ValidationError("invalid_conditional_question",
                                  f"В {key} нужно сначала уточнить наличие потребности.", key, "need_check")
        # Только для ответа модели. При чтении плана ничего не заменяем.
        return NEED_QUESTIONS[pair]
    return value


# Для условного предложения проверяем предмет вопроса целиком. Одного «есть ли»
# недостаточно: наличие задержек не равнозначно наличию валютных платежей.
NEED_QUESTIONS = {
    categories.TOPICS["IRS"]: "Есть ли у вас обязательства с плавающей процентной ставкой?",
    categories.TOPICS["FX Forward"]: "Предусмотрены ли у вас расчёты в иностранной валюте?",
    categories.PAYMENTS: "Планируете ли вы платежи в иностранной валюте?",
    categories.RECEIPTS: "Ожидаете ли вы поступления в иностранной валюте?",
    categories.TOPICS["Option Collar"]: "Важно ли для вас ограничить влияние неблагоприятных изменений курса валюты?",
    categories.TOPICS["XCCY"]: "Есть ли у вас долговые обязательства и поступления в разных валютах?",
    categories.TOPICS["Commodity Hedge"]: "Есть ли у вас потребность в защите от изменения цен на сырьё?",
    categories.PURCHASES: "Важно ли для вас ограничить влияние закупочных цен на расходы?",
    categories.SALES: "Важно ли для вас ограничить влияние цен на выручку от продаж?",
    categories.TOPICS["Repo"]: "Возникает ли потребность в финансировании под залог ценных бумаг?",
    categories.TOPICS["Deposit"]: "Бывают ли у вас временно свободные средства?",
    categories.TOPICS["Structured Note"]: "Готовы ли вы принять рыночный риск при размещении средств?",
    categories.TOPICS["DCD"]: "Готовы ли вы к обмену валюты при возврате средств?",
    categories.TOPICS["Prepaid Forward"]: "Нужен ли вам аванс до начала поставок?",
}


# Только эти пять тем могут получить подтверждение из профиля в client_reason().
PARAMETER_QUESTIONS = {
    categories.TOPICS["IRS"]: "Как вы оцениваете влияние изменения ставки на расходы по долгу?",
    categories.PAYMENTS: "На какие даты вы планируете платежи в иностранной валюте?",
    categories.RECEIPTS: "В какие сроки вы ожидаете поступления в иностранной валюте?",
    categories.PURCHASES: "Какой уровень закупочных цен вы закладываете в бюджет?",
    categories.SALES: "Как вы учитываете изменение отпускных цен при планировании выручки?",
}

FOCUS_PARTS = {
    categories.INTEREST: "процентные ставки",
    categories.CURRENCY: "валютные риски",
    categories.PRICES: "ценовые риски",
    categories.LIQUIDITY: "управление ликвидностью",
}


def local_answer(materials):
    """Готовим только поля ответа модели. Факты и порядок продуктов остаются в prepare()."""
    categories.check_allowed(materials)
    topics = materials["topics"]
    risks = dict.fromkeys(t["risk"] for t in topics)
    parts = [FOCUS_PARTS[risk] for risk in risks]
    focus = " и ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 1 else parts[0]
    answer = {"focus": focus.capitalize()}
    for i, topic in enumerate(topics):
        pair = topic["risk"], topic["topic"]
        questions = NEED_QUESTIONS if topic["intent"] == categories.CHECK else PARAMETER_QUESTIONS
        if pair not in questions:
            raise ValueError("Для темы и цели вопроса нет проверенного шаблона.")
        answer[f"ask_{i}"] = questions[pair]
    return answer


def asks_about_need(question, pair):
    """Допускаем проверенные варианты, в том числе вопросы без частицы «ли»."""
    text = question.casefold().replace("ё", "е")
    if text == NEED_QUESTIONS[pair].casefold().replace("ё", "е"):
        return True
    text = text.removeprefix("подскажите, ").removesuffix("?")
    text = re.sub(r"^(?:у вас|в вашей компании|вы) ", "", text)
    text = re.sub(r"^(\w+)(?: ли)?(?: у вас| вы)? ", r"\1 ", text)
    if pair == categories.PAYMENTS:
        return bool(re.fullmatch(
            r"(?:есть|бывают|планируете|предусмотрены|ожидаются) (?:предстоящие )?"
            r"(?:валютные платежи|платежи в иностранной валюте)", text))
    if pair == categories.TOPICS["Deposit"]:
        return bool(re.fullmatch(
            r"(?:(?:есть|бывают|остаются|появляются) (?:временно )?свободные (?:денежные )?средства|"
            r"есть периоды, когда вы готовы разместить свободные средства|"
            r"рассматриваете возможность разместить свободные средства|"
            r"возникает потребность в размещении свободных средств)", text))
    return False


PROHIBITED_CLAIM = re.compile(
    r"гарант|безриск|облигаци|биткоин|миллион|миллиард|триллион|процент(?:ов|а)?\b|удвоил|вырос|снизил", re.I
)


def validate(content, materials, *, allow_fallback=False, fallback_fields=None):
    if not isinstance(content, str):
        raise ValidationError("invalid_field_type", "Поле choices[0].message.content должно быть строкой с JSON.",
                              rule="message_content")
    if not content.strip():
        raise ValidationError("empty_field", "Пустое поле choices[0].message.content.", rule="message_content")
    if content.lstrip().startswith("```"):
        raise ValidationError("markdown_wrapper", "Ответ обёрнут в Markdown. Верни только JSON-объект.")
    fields = schema_for(materials)["properties"]
    try:
        text = json.loads(content, object_pairs_hook=lambda pairs: unique_fields(pairs, fields))
    except json.JSONDecodeError as exc:
        raise ValidationError("invalid_json", f"Некорректный JSON в message.content, строка {exc.lineno}, "
                              f"столбец {exc.colno}.", rule="message_content") from None
    if not isinstance(text, dict):
        raise ValidationError("invalid_json", "В message.content нужен JSON-объект с полями плана.",
                              rule="expected_object")
    if set(text) != set(fields):
        missing = [key for key in fields if key not in text]
        extra = len(text.keys() - fields.keys())
        message = f"Нарушена схема. Пропущенные поля — {', '.join(missing) or 'нет'}. Лишних полей — {extra}."
        if missing:
            raise ValidationError("missing_fields", message, missing[0], "missing_and_extra" if extra else None)
        raise ValidationError("unexpected_fields", message)

    seen = set()
    original = set()
    for key, spec in fields.items():
        value = text[key]
        if not isinstance(value, str) or not value.strip():
            code = "empty_field" if isinstance(value, str) else "invalid_field_type"
            raise ValidationError(code, f"В поле {key} нужна непустая строка.", key)
        if len(value) > spec["maxLength"]:
            raise ValidationError("length_violation",
                                  f"В поле {key} {len(value)} знаков, допустимо до {spec['maxLength']}.",
                                  key, "max_length")
        value = value.strip()
        if not re.fullmatch(r"[А-Яа-яЁё ,—–-]+\??", value):
            raise ValidationError("invalid_characters",
                                  f"В поле {key} недопустимые символы или вопросительный знак не в конце.", key)
        if PROHIBITED_CLAIM.search(value):
            raise ValidationError("unsafe_content", f"В поле {key} обнаружено утверждение, обещание или сумма.",
                                  key, "prohibited_claim")
        raw = " ".join(value.split())
        normalized = check_meaning(key, raw, materials["topics"], allow_fallback=allow_fallback)
        # Пробелы уже нормализованы. Только локальная замена меняет значение в check_meaning.
        if fallback_fields is not None and normalized != raw:
            fallback_fields.append(key)
        if raw.lower() in original or normalized.lower() in seen:
            rule = "original_duplicate" if raw.lower() in original else "normalized_duplicate"
            raise ValidationError("duplicate_questions", f"Поле {key} повторяет предыдущее значение.", key, rule)
        original.add(raw.lower())
        seen.add(normalized.lower())
        text[key] = normalized
    return text


def assemble(facts, text, model):
    result = {**facts, "model": model, "focus": text["focus"],
              "products": [{**p, "question": text[f"ask_{i}"]} for i, p in enumerate(facts["products"])]}
    check_client_plan(result)
    return result


def check_client_plan(plan, *, require_catalog=True):
    """Повторная проверка при чтении JSON. Внутренние документы для неё не нужны."""
    if set(plan) != {"client", "profile", "focus", "products", "news", "news_status", "model"}:
        raise ValueError("В плане есть лишние или отсутствующие поля.")
    for key in ("client", "profile", "focus"):
        content.check_text(plan[key])
    topics = []
    confirmed = profile_facts(plan["profile"]) if require_catalog else set()
    answer = {"focus": plan["focus"]}
    names = set()
    for i, product in enumerate(plan["products"]):
        if set(product) != {"name", "reason", "question", "conditional"}:
            raise ValueError("Неожиданные поля продукта в клиентском плане.")
        name = product["name"]
        if name.casefold() in names:
            raise ValueError("В плане повторяется финансовый продукт.")
        names.add(name.casefold())
        for key in ("name", "reason", "question"):
            content.check_text(product[key])
        if name not in categories.TOPICS:
            if require_catalog or any(name.strip().casefold() == key.casefold() for key in categories.TOPICS):
                raise ValueError("Продукт отсутствует в проверенном каталоге.")
            continue  # Автономные макеты с вымышленными инструментами.
        if not require_catalog:
            raise ValueError("Для продуктов из каталога используй строгий клиентский режим.")
        content.check_refusal(plan["profile"], name)
        pair = content.match_reason(product, confirmed)
        intent = categories.CHECK if product["conditional"] else categories.PARAMETERS
        topics.append({"risk": pair[0], "topic": pair[1], "intent": intent})
        answer[f"ask_{i}"] = product["question"]
    if topics:
        if len(topics) != len(plan["products"]):
            raise ValueError("Проверь каталог и профиль в клиентском плане.")
        validate(json.dumps(answer), {"topics": topics})
    seen = set()
    for item in plan["news"]:
        if set(item) != {"news_id", "event_id", "summary", "source"}:
            raise ValueError("Неожиданные поля новости в клиентском плане.")
        content.check_text(item["summary"])
        content.check_source(item["source"], from_retrieval=require_catalog or bool(topics))
        if topics and not client_pattern(plan["client"]).search(item["summary"]):
            raise ValueError("В новости нет упоминания клиента.")
        keys = news_keys(item)
        if keys & seen:
            raise ValueError("В плане повторяется новость.")
        seen.update(keys)
