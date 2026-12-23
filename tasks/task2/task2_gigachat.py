"""Подготовка клиентской презентации по запросу через OpenSearch и GigaChat."""

import argparse
import json
import os
import ssl
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from dotenv import dotenv_values

if __package__:
    from . import task2_content as content
    from . import task2_context as categories
    from . import task2_plan as plan
    from . import task2_pptx as pptx
    from .task2_data import ROOT, InputDataError
    from .task2_retrieval import InsufficientMaterials, open_index, retrieve
else:
    import task2_content as content
    import task2_context as categories
    import task2_plan as plan
    import task2_pptx as pptx
    from task2_data import ROOT, InputDataError
    from task2_retrieval import InsufficientMaterials, open_index, retrieve

HOST = "api.aistudio.giga.chat"
DEFAULT_MODEL = "GigaChat-4-37B-A4B"
PARAMETERS = {"stream": False, "max_completion_tokens": 900, "temperature": 0.1}
MAX_ATTEMPTS = 2
FINISH_REASONS = {"stop", "length", "tool_calls", "content_filter"}
RECOVERABLE_ERRORS = {
    "invalid_json", "markdown_wrapper", "duplicate_json_keys", "missing_fields", "unexpected_fields",
    "invalid_field_type", "empty_field", "length_violation", "invalid_characters", "invalid_focus",
    "invalid_question_format", "invalid_conditional_question", "topic_mismatch", "duplicate_questions",
}
RETRY_INSTRUCTION = (
    "Верни только JSON по схеме. Сначала соблюдай intent каждой темы. "
    "При проверке условия спроси только о наличии потребности или обстоятельства. "
    "Сохрани финансовый смысл каждой темы без дословного повторения всех её терминов. "
    "Задай разные вопросы в порядке тем. Проверь длину заголовка и вопросов."
)


class RunError(RuntimeError):
    """Безопасное сообщение для консоли без данных внешних сервисов."""


def setting(name):
    """Переменные окружения приоритетнее .env. Ключ остаётся внутри процесса."""
    if name in os.environ:
        return os.environ[name].strip()
    values = dotenv_values(ROOT / ".env", interpolate=False)
    return (values.get(name) or "").strip()


def call(path, auth, body=None):
    """Запросы только к AI Studio. Не выводим заголовки и тело ошибки."""
    tls = ssl.create_default_context()
    ca = setting("GIGACHAT_CA_FILE")
    if ca:
        tls.load_verify_locations(cafile=ROOT / ca)
    headers = {"Accept": "application/json", "Authorization": auth}
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body, ensure_ascii=False).encode()
    conn = HTTPSConnection(HOST, timeout=90, context=tls)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            hint = {
                400: "Проверь формат запроса, выбранную модель и тип доступа.",
                401: "Проверь действующий ключ AI Studio в GIGACHAT_API_KEY.",
                402: "Проверь доступный баланс токенов.",
                403: "Проверь разрешения проекта и доступ к модели.",
                429: "Превышен лимит запросов. Повтори позже.",
            }.get(response.status, "Проверь доступность API.")
            raise RunError(f"{path} — HTTP {response.status}. {hint}")
        return json.loads(response.read())
    finally:
        conn.close()


def connect(*, show_models=True):
    key = setting("GIGACHAT_API_KEY")
    if not key:
        raise RunError("Заполни GIGACHAT_API_KEY в файле .env в корне проекта.")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("Укажи ключ AI Studio одной строкой без пробелов и префикса Bearer.")
    auth = "Bearer " + key
    models = call("/v1/models", auth)
    names = [item["id"] for item in models["data"]]
    if not names:
        raise RunError("AI Studio приняла ключ, но список доступных моделей пуст.")
    if show_models:
        print("AI Studio приняла ключ. Доступные модели —", ", ".join(names))
    return auth, names


def build_payload(materials, model):
    categories.check_allowed(materials)
    schema = json.dumps(plan.schema_for(materials), ensure_ascii=False)
    return {
        "model": model, **PARAMETERS,
        "messages": [
            {"role": "system", "content": plan.SYSTEM + "\nСхема ответа\n" + schema},
            {"role": "user", "content": json.dumps(materials, ensure_ascii=False)},
        ],
    }


def parse_response(result, materials, *, attempt=None):
    choices = result.get("choices") if isinstance(result, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise plan.ValidationError("invalid_api_structure",
                                   "В ответе AI Studio отсутствует корректный объект choices[0].", rule="choices")
    choice = choices[0]
    reason = choice.get("finish_reason")
    if attempt is not None and isinstance(reason, str) and reason in FINISH_REASONS:
        attempt["finish_reason"] = reason
    if reason == "length":
        raise plan.ValidationError("invalid_finish_reason",
                                   "finish_reason=length. Ответ обрезан по лимиту max_completion_tokens.",
                                   rule="expected_stop")
    if reason == "tool_calls":
        raise plan.ValidationError("invalid_finish_reason",
                                   "finish_reason=tool_calls. Модель запросила вызов функции вместо текста.",
                                   rule="expected_stop")
    if reason != "stop":
        raise plan.ValidationError("invalid_finish_reason",
                                   "В choices[0].finish_reason отсутствует ожидаемое значение stop.",
                                   rule="expected_stop")
    message = choice.get("message")
    if not isinstance(message, dict) or "content" not in message:
        raise plan.ValidationError("invalid_api_structure", "В ответе AI Studio нет choices[0].message.content.",
                                   rule="message_content")
    return plan.validate(message["content"], materials, allow_fallback=True,
                         fallback_fields=attempt["fallback_fields"] if attempt is not None else None)


def token_usage(usage):
    """В журнал попадают только числовые счётчики токенов."""
    if not isinstance(usage, dict):
        return None
    fields = {"prompt_tokens", "completion_tokens", "total_tokens", "input_tokens",
              "output_tokens", "cached_tokens", "reasoning_tokens", "audio_tokens"}
    counts = {key: value for key, value in usage.items()
              if key in fields and type(value) is int and value >= 0}
    for key in ("prompt_tokens_details", "completion_tokens_details"):
        if isinstance(usage.get(key), dict):
            counts[key] = {k: v for k, v in usage[key].items()
                           if k in fields and type(v) is int and v >= 0}
    return counts


def generate(context, auth, models, attempts=None, *, model=None):
    return _generate_prepared(context, plan.prepare(context), auth, models, attempts, model=model)


def _can_use_local_answer(context, record, result):
    """Разрешаем замену только при известной ошибке ответа, без признаков нарушения безопасности."""
    if record["error"] != "invalid_response":
        return False
    code = record["validation"]["code"]
    if record["finish_reason"] == "length":
        if code != "invalid_finish_reason":
            return False
    elif record["finish_reason"] != "stop" or code not in RECOVERABLE_ERRORS:
        return False

    # Первая ошибка схемы может скрывать недопустимое содержание в другом поле.
    message = result["choices"][0].get("message")
    if not isinstance(message, dict) or message.get("refusal") or message.get("tool_calls"):
        return False
    raw = message.get("content")
    if not isinstance(raw, str):
        return False
    try:
        # Сохраняем повторяющиеся поля при декодировании экранированных строк.
        text = json.dumps(json.loads(raw, object_pairs_hook=list), ensure_ascii=False)
    except json.JSONDecodeError:
        text = raw
    try:
        content.check_text(text)
        content.check_private_fragments(context, [text])
    except ValueError:
        return False
    return not plan.PROHIBITED_CLAIM.search(text)


def _generate_prepared(context, prepared, auth, models, attempts, *, model, run_info=None):
    """Повторяем только невалидные ответы. Сетевые и HTTP-ошибки передаём вызывающему коду."""
    model = model or setting("GIGACHAT_MODEL") or DEFAULT_MODEL
    if model not in models:
        raise ValueError("Модель недоступна. Выбери GIGACHAT_MODEL из списка --check.")
    facts, materials = prepared
    payload = build_payload(materials, model)
    if attempts is None:
        attempts = []
    if run_info is None:
        run_info = {}
    local_allowed = True
    for number in range(1, MAX_ATTEMPTS + 1):
        started = perf_counter()
        record = {"attempt": number, "usage": None, "status": "request_error",
                  "finish_reason": None, "fallback_fields": [], "validation": None}
        attempts.append(record)
        failure = "invalid_response"
        result = None
        try:
            result = call("/v1/chat/completions", auth, payload)
            if isinstance(result, dict):
                record["usage"] = token_usage(result.get("usage"))
                record["model"] = model
            text = parse_response(result, materials, attempt=record)
            failure = "invalid_plan"
            client_plan = plan.assemble(facts, text, model)
            content.check_private_overlap(context, client_plan)
        except ValueError as exc:
            record.update(status="invalid", error=failure)
            if isinstance(exc, plan.ValidationError):
                record["validation"] = exc.diagnostic(materials)
            elif isinstance(exc, json.JSONDecodeError):
                record["validation"] = {"code": "invalid_json", "field": None, "rule": "http_json"}
            else:
                record["validation"] = {"code": "unknown_validation_error", "field": None, "rule": None}
            local_allowed = local_allowed and _can_use_local_answer(context, record, result)
            if number == MAX_ATTEMPTS:
                break
            # Не передаём наружу ни ответ, ни текст локального исключения.
            payload = build_payload(materials, model)
            payload["messages"][0]["content"] += "\n" + RETRY_INSTRUCTION
        else:
            record["status"] = "ok"
            run_info["generation_mode"] = "gigachat"
            return client_plan
        finally:
            record["seconds"] = round(perf_counter() - started, 4)

    if not local_allowed:
        run_info["fallback_status"] = "blocked"
        raise RuntimeError(f"План не прошёл проверку за {MAX_ATTEMPTS} попытки.")

    run_info.update(fallback_status="failed", fallback_reason="invalid_response")
    try:
        answer = plan.local_answer(materials)
        text = plan.validate(json.dumps(answer, ensure_ascii=False), materials)
        client_plan = plan.assemble(facts, text, "local_fallback")
        content.check_private_overlap(context, client_plan)
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"План не прошёл проверку за {MAX_ATTEMPTS} попытки и при локальной сборке.") from None
    run_info.update(generation_mode="local_fallback", fallback_used=True, fallback_status="ok")
    return client_plan


@contextmanager
def staged_file(path):
    """Файл появляется под итоговым именем целиком и только если имя свободно."""
    with TemporaryDirectory(dir=path.parent) as temp:
        draft = Path(temp) / path.name
        yield draft
        # Один том. Создание ссылки атомарно и не заменяет существующий файл.
        path.hardlink_to(draft)


def save_json(path, data):
    with staged_file(path) as draft:
        draft.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


ERRORS = {
    "save_retrieval": "Не удалось сохранить материалы поиска.",
    "no_products": "Нет подходящих продуктов. Проверь основания в заметках и названия в каталоге.",
    "materials": "Материалы не прошли локальную проверку. Проверь профиль, продукты, новости и совпадения с заметками.",
    "gigachat": "Не удалось получить ответ AI Studio. Проверь подключение через --check.",
    "invalid_response": "Ответ модели не прошёл проверку.",
    "local_fallback": "Локальный резервный план не прошёл проверку. Презентация не создана.",
    "invalid_plan": "Клиентский план не прошёл проверку содержания.",
    "save_plan": "Не удалось сохранить клиентский план.",
    "pptx": "Не удалось создать или проверить PPTX. Проверенный план сохранён.",
}


def get_context(query):
    try:
        index, clients = open_index()
        return index, retrieve(query, index, clients)
    except (InputDataError, InsufficientMaterials) as exc:
        raise RunError(str(exc)) from None
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("Выбери одного клиента"):
            raise RunError("В запросе несколько клиентов. Укажи одного.") from None
        if isinstance(exc, ValueError) and str(exc).startswith("Укажи клиента из базы"):
            raise RunError("Не удалось определить клиента. Проверь название в запросе.") from None
        raise RunError("Не удалось получить материалы. Проверь локальный OpenSearch и индекс.") from None


def create_presentation(result, path, info):
    started = perf_counter()
    info["pptx_status"] = "failed"
    try:
        with staged_file(path) as draft:
            pptx.generate_pptx(result, draft)
            count = pptx.verify_pptx(draft, result)
        info.update(pptx_status="ok", slide_count=count)
    finally:
        info["pptx_seconds"] = round(perf_counter() - started, 4)


def run(query):
    start = perf_counter()
    now = datetime.now(timezone.utc)
    index, context = get_context(query)
    client = context["client"]
    if not client or Path(client).name != client or client in (".", ".."):
        raise RunError("Некорректное имя клиента для каталога результатов.")
    folder = ROOT / "output" / "task2" / client / now.strftime("%Y%m%dT%H%M%S_%fZ")
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError:
        raise RunError("Не удалось создать новый каталог запуска. Проверь права и свободное место.") from None

    path = folder / "presentation.pptx"
    info = {
        # Произвольный текст запроса может содержать секреты. Сохраняем только выбранного клиента.
        "started_utc": now.isoformat(), "index": index, "query": client,
        "retrieval_seconds": round(perf_counter() - start, 4),
        "prompt_version": plan.PROMPT_VERSION, "context_version": categories.VERSION,
        "content_version": content.VERSION, "pptx_version": pptx.VERSION,
        "model": None, "parameters": PARAMETERS, "limits": plan.LIMITS, "max_attempts": MAX_ATTEMPTS,
        "generation_mode": None, "fallback_used": False, "fallback_status": "not_used", "fallback_reason": None,
        "attempts": [], "status": "failed", "pptx_status": "not_started",
        "pptx_seconds": None, "slide_count": 0, "product_count": 0, "news_count": 0, "warnings": [],
    }
    stage = "save_retrieval"
    try:
        save_json(folder / "retrieval.json", context)
        if not context["products"]:
            stage = "no_products"
            raise RunError(ERRORS[stage])
        stage = "materials"
        prepared = plan.prepare(context)
        stage = "gigachat"
        auth, models = connect(show_models=False)
        model = setting("GIGACHAT_MODEL") or DEFAULT_MODEL
        if model not in models:
            raise RunError(ERRORS[stage])
        info["model"] = model
        stage = "generation"
        result = _generate_prepared(context, prepared, auth, models, info["attempts"], model=model, run_info=info)
        stage = "invalid_plan"
        pptx.validate_plan(result)
        content.check_private_overlap(context, result)
        info.update(product_count=len(result["products"]), news_count=len(result["news"]))
        if not result["news"]:
            info["warnings"].append("Нет релевантных новостей.")
        if info["fallback_used"]:
            info["warnings"].append("После двух отклонённых ответов тема и вопросы сформированы локально.")
        elif len(info["attempts"]) > 1:
            info["warnings"].append("Потребовалась повторная генерация текста.")
        stage = "save_plan"
        save_json(folder / "plan.json", result)
        stage = "pptx"
        create_presentation(result, path, info)
        info["status"] = "ok"
    except Exception as exc:
        if stage == "generation":
            if info["fallback_status"] == "failed":
                stage = "local_fallback"
            elif info["attempts"]:
                stage = info["attempts"][-1].get("error", "gigachat")
            else:
                stage = "invalid_plan" if isinstance(exc, ValueError) else "gigachat"
        info.update(error_stage=stage, error=ERRORS[stage])
        raise RunError(ERRORS[stage]) from None
    finally:
        info["elapsed_seconds"] = round(perf_counter() - start, 4)
        counts = [a["usage"].get("total_tokens") if isinstance(a["usage"], dict) else None
                  for a in info["attempts"]]
        info["total_tokens"] = sum(counts) if counts and all(isinstance(n, int) for n in counts) else None
        try:
            save_json(folder / "run.json", info)
        except OSError:
            raise RunError("Не удалось сохранить run.json. Проверь права и свободное место.") from None

    print(f"Клиент — {client}")
    if info["fallback_used"]:
        print("Тема и вопросы сформированы локально по проверенным шаблонам.")
    print(f"Продуктов — {info['product_count']}, новостей — {info['news_count']}, слайдов — {info['slide_count']}")
    print("Готовая презентация —", path)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Только доступ к API и список моделей")
    mode.add_argument("--preview", metavar="ЗАПРОС", help="Локальный просмотр без отправки в GigaChat")
    mode.add_argument("--generate", metavar="ЗАПРОС", help="Создать клиентскую презентацию PPTX")
    args = parser.parse_args()
    if args.check:
        connect()
        return
    if args.preview is not None:
        _, context = get_context(args.preview)
        if not context["products"]:
            raise RunError(ERRORS["no_products"])
        facts, materials = plan.prepare(context)
        payload = build_payload(materials, setting("GIGACHAT_MODEL") or DEFAULT_MODEL)
        print(json.dumps({"local_facts": facts, "request": payload}, ensure_ascii=False, indent=2))
        return
    run(args.generate)


if __name__ == "__main__":
    try:
        main()
    except ssl.SSLCertVerificationError:
        sys.exit("Не удалось проверить сертификат AI Studio. Проверь доверенные сертификаты Python и GIGACHAT_CA_FILE.")
    except (HTTPException, OSError) as exc:
        sys.exit(f"Проверь подключение к API и файл сертификата ({type(exc).__name__}).")
    except RunError as exc:
        sys.exit(str(exc))
    except (RuntimeError, ValueError, KeyError, IndexError, TypeError):
        sys.exit("Проверь настройки AI Studio, формат ответа и исходные материалы.")
