"""Локальные формулировки для встречи. Исходные заметки не служат текстом слайдов."""

import re
from urllib.parse import unquote, urlsplit

if __package__:
    from . import task2_context as ctx
else:
    import task2_context as ctx


VERSION = "client-v2"

# Свойства инструментов сверены с products.json. Ключ — разрешённая тема,
# а не компания. Без подтверждения обсуждаем только возможный сценарий.
IF_NEEDED = {
    ctx.TOPICS["IRS"]: "Если расходы по долгу зависят от ставок, можно обсудить обмен платежами по плавающей и фиксированной ставкам.",
    ctx.TOPICS["FX Forward"]: "Если предстоят валютные расчёты, форвард позволяет заранее согласовать курс покупки или продажи валюты.",
    ctx.PAYMENTS: "Если предстоят платежи в иностранной валюте, курс её покупки можно зафиксировать заранее для планирования расходов.",
    ctx.RECEIPTS: "Если ожидаются валютные поступления, курс продажи валюты можно согласовать заранее для планирования выручки.",
    ctx.TOPICS["Option Collar"]: "Если важно ограничить влияние неблагоприятного изменения курса, можно обсудить валютный коридор с частичным участием в выгодном движении курса.",
    ctx.TOPICS["XCCY"]: "Если валюта долга и поступлений различается, можно обсудить обмен процентными платежами и основными суммами в разных валютах.",
    ctx.TOPICS["Commodity Hedge"]: "Если бюджет зависит от цен на сырьё, можно обсудить хеджирование ценового риска.",
    ctx.PURCHASES: "Если рост закупочных цен влияет на расходы, можно обсудить хеджирование стоимости закупок сырья.",
    ctx.SALES: "Если выручка зависит от цен на сырьё, можно обсудить защиту от снижения цены продажи.",
    ctx.TOPICS["Repo"]: "Если нужны средства на короткий период и есть ценные бумаги, можно рассмотреть финансирование под их залог.",
    ctx.TOPICS["Deposit"]: "Если до следующих платежей остаются свободные средства, можно обсудить их размещение на депозите с учётом даты, когда понадобятся деньги.",
    ctx.TOPICS["Structured Note"]: "Если вы готовы принять рыночный риск, можно обсудить вложение, результат которого зависит от базового актива или заданных условий.",
    ctx.TOPICS["DCD"]: "Если при возврате средств допустима конвертация в другую валюту, можно рассмотреть бивалютный депозит и оценить валютный риск.",
    ctx.TOPICS["Prepaid Forward"]: "Если до поставки нужен аванс, можно обсудить финансирование под будущую поставку или ожидаемый денежный поток.",
}

# Допустимые текущие операции и факторы. Упоминания долга, отрасли или
# валюты сами по себе не подтверждают задачу. Заметки сюда не передаются.
NEED_PATTERNS = {
    ctx.TOPICS["IRS"]: r"платежи по долгу зависят от (?:процентной|плавающей) ставки|"
                       r"обслуживает (?:кредит|долг) (?:с плавающей ставкой|по плавающей ставке)",
    ctx.PAYMENTS: r"(?:проводит|осуществляет|совершает) (?:регулярные )?"
                  r"(?:платежи в иностранной валюте|валютные платежи)|"
                  r"с регулярными (?:платежами в иностранной валюте|валютными платежами)",
    ctx.RECEIPTS: r"получает (?:регулярные )?(?:валютную выручку|валютные поступления|"
                  r"(?:выручку|поступления) в иностранной валюте)",
    ctx.PURCHASES: r"расходы зависят от (?:стоимости топлива|цен на закупаемое сырье)|"
                   r"чувствительностью к (?:валютному курсу, )?стоимости топлива",
    ctx.SALES: r"выручк(?:а зависит от цен|ой, чувствительной к ценам) на "
               r"(?:сырье|никель|металлы|нефть|газ|медь|зерно)",
}

# Если сокращение удалило признак, в плане оставляем только его нейтральное
# описание. Так автономная проверка не обязана верить одному флагу conditional.
PUBLIC_FACTS = {
    ctx.TOPICS["IRS"]: "Платежи по долгу зависят от процентной ставки.",
    ctx.PAYMENTS: "Компания проводит платежи в иностранной валюте.",
    ctx.RECEIPTS: "Компания получает поступления в иностранной валюте.",
    ctx.PURCHASES: "Закупочные цены влияют на расходы.",
    ctx.SALES: "Цены на сырьевые товары влияют на выручку.",
}

CONFIRMED = {
    ctx.TOPICS["IRS"]: "При управлении долгом полезно сравнить расходы по фиксированной и плавающей ставкам. Процентный своп позволяет перейти от одной ставки к другой.",
    ctx.PAYMENTS: "Для планирования валютных платежей можно заранее согласовать курс покупки валюты на дату расчёта.",
    ctx.RECEIPTS: "При планировании валютных поступлений можно заранее согласовать курс продажи валюты и оценить выручку в валюте бюджета.",
    ctx.PURCHASES: "Для планирования расходов на закупки можно обсудить защиту бюджета от роста цен на топливо или сырьё.",
    ctx.SALES: "При зависимости выручки от цен на сырьё можно обсудить хеджирование риска снижения отпускных цен.",
}

NEGATIVE = re.compile(
    r"\b(?:не|нет|ни|без|отсутств\w*|прекра\w*|приостанов\w*|останов\w*|отмен\w*|отказ\w*|"
    r"заверш\w*|переста\w*|исключ\w*|закрыл\w*|утрат\w*|сомнени\w*|опроверг\w*)\b"
)
UNCERTAIN = re.compile(
    r"\b(?:раньше|ранее|прежде|бывш\w*|до недавнего|когда-то|прошл\w*|"
    r"историч\w*|тогда|был\w*|быть|временн\w*|впоследствии|бы|пока|прогноз\w*|"
    r"если|при условии|возможн\w*|вероятно|предполож\w*|может|мог\w*|планиру\w*|"
    r"намерен\w*|рассматрива\w*|ожида\w*|гипотетич\w*|якобы|либо|или|ли|пример\w*|"
    r"предполага\w*|допуска\w*|обсужда\w*|партнер\w*|контрагент\w*|дочерн\w*)\b|[?%\d]"
)


def check_refusal(profile, name):
    """Явный отказ от самого инструмента требует пересмотра подбора."""
    refusal = (r"\b(?:не рассматривает|исключает|отказал\w* от|не нуждается в)\s+"
               r"(?:(?:использовани[еиья]|применени[еиья])\s+)?" + re.escape(name) + r"(?!\w)")
    if re.search(refusal, profile, re.I):
        raise ValueError("Профиль содержит прямой отказ от продукта. Проверь подбор перед генерацией.")


def confirmed_needs(profile):
    """Только первое предложение даёт подтверждение. Последующие могут его отменить."""
    text = " ".join(profile.casefold().replace("ё", "е").split())
    opening = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if NEGATIVE.search(text) or UNCERTAIN.search(opening):
        return set()
    try:
        check_text(opening)
    except ValueError:
        return set()
    return {pair for pair, pattern in NEED_PATTERNS.items()
            if re.search(r"\b(?:" + pattern + r")\b", opening)}


def client_reason(pair, profile, conditional):
    """При сомнении или условии из retrieval сначала проверяем потребность."""
    if pair not in IF_NEEDED or not isinstance(conditional, bool):
        raise ValueError("Нет проверенного обоснования для этой темы.")
    if not conditional and pair in confirmed_needs(profile):
        return CONFIRMED[pair], False
    return IF_NEEDED[pair], True


def match_reason(product, confirmed):
    """Восстанавливаем тему из проверенного текста без добавления полей в JSON."""
    name = product["name"]
    variants = {"FX Forward": (ctx.PAYMENTS, ctx.RECEIPTS),
                "Commodity Hedge": (ctx.PURCHASES, ctx.SALES)}
    for pair in (ctx.TOPICS[name], *variants.get(name, ())):
        if product["conditional"] and product["reason"] == IF_NEEDED[pair]:
            return pair
        if not product["conditional"] and pair in confirmed and product["reason"] == CONFIRMED[pair]:
            return pair
    raise ValueError("Нет проверенного клиентского обоснования. Сформируй план заново.")


def check_text(text):
    """Дополнительный барьер для явно служебного текста и обещаний в готовом JSON."""
    if re.search(
        r"конфиденциал|секретн\w* (?:данн|сведени|код)|не разглаш|не для (?:клиент|передач)|для (?:внутреннего|служебного)|"
        r"внутренн\w* (?:замет|комментар|документ|рейтинг|лимит)|коммерческ\w* тайн|"
        r"гарантируем|гарантирован\w* (?:одобр|выгод|доход|прибыл)|без риска|безрисков|"
        r"кредит одобрен|одобрение гарантировано|вы (?:точно |обязательно )?получите|"
        r"(?:api[_-]?key|authorization|bearer)\b|[\w.+-]+@[\w.-]+\.\w+", text, re.I
    ):
        raise ValueError("Текст требует проверки перед показом клиенту.")


def check_source(source, *, from_retrieval=True):
    """Проверяем и невидимую часть адреса гиперссылки, не открывая её."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("У новости отсутствует источник.")
    decoded = unquote(source)
    check_text(decoded)
    if re.search(r"[?&#](?:token|access_token|key|password|signature|secret)=", decoded, re.I):
        raise ValueError("Ссылка содержит закрытые параметры.")
    try:
        url = urlsplit(source)
        if from_retrieval and (url.scheme or url.netloc or source.startswith(("/", "\\"))):
            if (url.scheme not in ("https", "http") or not url.hostname or url.port == 0
                    or re.search(r"\s", source) or url.hostname in ("localhost", "127.0.0.1", "::1")):
                raise ValueError
    except ValueError:
        if from_retrieval:
            raise ValueError("Нужна проверка адреса источника новости.") from None
        return  # В автономном макете некорректный адрес выводится обычным текстом.
    if url.username is not None or url.password is not None:
        raise ValueError("Ссылка содержит данные авторизации.")


def check_private_overlap(context, result):
    """Проверяем также цитаты в профиле, новостях, вопросах и URL до записи плана."""
    fields = [result["client"], result["profile"], result.get("focus", "")]
    for item in result["products"]:
        fields.extend([item["reason"], item.get("question", "")])
    for item in result["news"]:
        fields.extend([item["summary"], item["source"]])
    check_private_fragments(context, fields)


def check_private_fragments(context, fields):
    """Одна проверка цитат для клиентского плана и отклонённого текста модели."""
    def normalize(text):
        return " ".join(re.findall(r"\w+", unquote(text).casefold()))

    private = [p["evidence"] for p in context["products"]]
    private.extend(re.split(r"(?<=[.!?;])\s+", context["note"]))
    visible = [normalize(value) for value in fields]
    for fragment in private:
        words = normalize(fragment).split()
        # Отдельные названия инструментов и короткие термины неизбежно совпадают.
        if len(words) < 2:
            continue
        length = min(len(words), 7)
        for start in range(len(words) - length + 1):
            quote = " ".join(words[start:start + length])
            if any(f" {quote} " in f" {text} " for text in visible):
                raise ValueError("В клиентском тексте обнаружена цитата из внутреннего материала.")
