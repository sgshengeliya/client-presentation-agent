"""Проверка AI Studio на вымышленных данных без чтения data/ и OpenSearch."""

import argparse
import json
import re
import sys
from http.client import HTTPException

if __package__:
    from . import task2_gigachat as api
    from . import task2_plan as plan
else:
    import task2_gigachat as api
    import task2_plan as plan


def example():
    reason = "Deposit можно обсудить, если у мастерской остаются деньги до следующей закупки бумаги."
    return {
        "client": "Учебная мастерская Икс",
        "profile": "Вымышленная мастерская делает бумажные макеты для выставок.",
        "note": "Нужно уточнить график закупок для мастерской. " + reason,
        "products": [{
            "key": "Deposit",
            "body": "Учебный пример размещения денег между заказами мастерской.",
            "evidence": reason,
            "conditional": True,
        }],
        "news": [{
            "key": "demo-1",
            "event_id": "demo-event",
            "source": "Вымышленный учебный бюллетень",
            "title": "Учебная мастерская Икс представила бумажный макет маяка",
            "body": "Учебная мастерская Икс представила бумажный макет маяка.",
        }],
    }


def contains_credentials(text, key=""):
    markers = r"""authorization|\bbearer\s+\S|api[_-]?key["']?\s*[:=]"""
    return bool((key and key in text) or re.search(markers, text, re.I))


def show_raw_content(response, auth):
    """Показываем только текст синтетического ответа, до разбора и валидации."""
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, TypeError, IndexError):
        return
    if not isinstance(content, str):
        print(f"Тип message.content — {type(content).__name__}", file=sys.stderr)
        return
    key = auth.removeprefix("Bearer ")
    if contains_credentials(content, key):
        print("Текст скрыт из-за возможных данных авторизации.", file=sys.stderr)
        return
    # Кавычки и переносы экранируем, чтобы увидеть исходные пробелы и Markdown.
    print("choices[0].message.content =", json.dumps(content, ensure_ascii=False), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Отправить один запрос генерации в AI Studio")
    parser.add_argument("--debug", action="store_true", help="Показать исходный текст модели при --live")
    args = parser.parse_args()
    if args.debug and not args.live:
        parser.error("--debug используется вместе с --live")
    facts, materials = plan.prepare(example())
    model = api.DEFAULT_MODEL
    payload = api.build_payload(materials, model)
    if not args.live:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    auth, models = api.connect()
    if model not in models:
        sys.exit("Тестовая модель недоступна. Генерация не запускалась.")
    # Один вызов без автоматического повтора и без записи в историю клиентских запусков.
    response = api.call("/v1/chat/completions", auth, payload)
    if args.debug:
        show_raw_content(response, auth)
    text = api.parse_response(response, materials)
    print(json.dumps(plan.assemble(facts, text, model), ensure_ascii=False, indent=2))


def cli():
    try:
        main()
    except json.JSONDecodeError as exc:
        sys.exit(f"Некорректный JSON в HTTP-ответе AI Studio, строка {exc.lineno}, "
                 f"столбец {exc.colno}. Повторного запроса не было.")
    except (HTTPException, OSError, RuntimeError, ValueError, KeyError, TypeError, IndexError) as exc:
        if type(exc) in (ValueError, RuntimeError, plan.ValidationError):
            reason = str(exc)
            if contains_credentials(reason):
                reason = "Ошибка авторизации. Подробности скрыты."
        elif isinstance(exc, (HTTPException, OSError)):
            reason = f"Проверь соединение и сертификаты ({type(exc).__name__})."
        else:
            reason = f"Неожиданная структура ответа AI Studio ({type(exc).__name__})."
        sys.exit(f"Проверка не прошла. {reason} Повторного запроса не было.")


if __name__ == "__main__":
    cli()
