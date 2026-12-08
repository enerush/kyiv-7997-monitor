
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


URL = "https://solutions.mvs.gov.ua/check-leisure-license-plates"

NUMBER = os.getenv("PLATE_DIGITS", "7997").strip()
VEHICLE_VALUE = "light_car_and_truck"

CHECKS = 3
MAJORITY = 2
MAX_PAGES = 30

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

PLATE_RE = re.compile(
    r"(?<![A-ZА-ЯІЇЄ0-9])"
    r"([A-ZА-ЯІЇЄ]{2})[\s\u00a0-]*"
    + re.escape(NUMBER)
    + r"[\s\u00a0-]*([A-ZА-ЯІЇЄ]{2})"
    r"(?![A-ZА-ЯІЇЄ0-9])",
    re.I,
)

EMPTY_PATTERNS = (
    r"за вашим запитом\s+(?:нічого не знайдено|результатів не знайдено)",
    r"за результатами пошуку\s+нічого не знайдено",
    r"номерн\w*\s+знак\w*\s+не знайдено",
    r"не знайдено\s+номерн\w*\s+знак\w*",
    r"немає\s+(?:доступних|вільних|наявних)\s+номерн\w*\s+знак\w*",
    r"відсутні\s+номерн\w*\s+знак\w*",
    r"результатів\s*:\s*0\b",
    r"знайдено\s*:\s*0\b",
)


class MonitorError(RuntimeError):
    pass


def telegram(message):
    endpoint = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": "true",
    }).encode("utf-8")

    request = urllib.request.Request(endpoint, data=data)

    with urllib.request.urlopen(request, timeout=25) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise MonitorError("Telegram не підтвердив відправлення повідомлення")


def norm(value):
    return re.sub(
        r"\s+",
        " ",
        value.replace("\xa0", " ")
    ).strip().casefold()


def choose_option(select, matcher, description):
    options = select.locator("option").all()

    for option in options:
        label = option.inner_text().strip()
        value = option.get_attribute("value")

        if matcher(label):
            if value:
                select.select_option(value=value)
            else:
                select.select_option(label=label)

            return label

    available = [
        option.inner_text().strip()
        for option in options
    ]

    raise MonitorError(
        f"Не знайдено {description}. Варіанти: {available}"
    )


def selected_label(select):
    selected = select.locator("option:checked")

    if selected.count() != 1:
        raise MonitorError(
            "Не вдалося однозначно прочитати вибраний пункт списку"
        )

    return selected.first.inner_text().strip()


def configure_filters(page):
    selects = page.locator("select:visible")

    if selects.count() < 2:
        raise MonitorError(
            f"Очікував два списки фільтрів, знайдено {selects.count()}"
        )

    region_select = selects.nth(0)

    region = choose_option(
        region_select,
        lambda value: bool(
            re.search(r"(?:м\.\s*)?київ(?:\s|$|\()", value, re.I)
        ),
        "місто Київ",
    )

    center_select = selects.nth(1)

    deadline = time.monotonic() + 20

    while (
        center_select.locator("option").count() <= 1
        and time.monotonic() < deadline
    ):
        page.wait_for_timeout(300)

    center = choose_option(
        center_select,
        lambda value: bool(
            re.search(r"усі\s+тсц", value, re.I)
        ),
        "пункт «Усі ТСЦ»",
    )

    vehicle = page.locator(
        f'input[name="vehicleType"][value="{VEHICLE_VALUE}"]'
    )

    if vehicle.count() != 1:
        raise MonitorError(
            "Не знайдено однозначний перемикач "
            "«Легкові й вантажні»"
        )

    vehicle.check(timeout=15000)

    if not vehicle.is_checked():
        raise MonitorError(
            "Перемикач «Легкові й вантажні» не активний"
        )

    if norm(selected_label(region_select)) != norm(region):
        raise MonitorError("Вибір міста Київ не зберігся")

    if norm(selected_label(center_select)) != norm(center):
        raise MonitorError("Вибір «Усі ТСЦ» не зберігся")

    return region, center


def fill_digits(page):
    inputs = page.locator("input:visible")
    fields = []

    for index in range(inputs.count()):
        item = inputs.nth(index)

        maxlength = item.get_attribute("maxlength")
        placeholder = (
            item.get_attribute("placeholder") or ""
        ).strip()

        input_type = (
            item.get_attribute("type") or ""
        ).lower()

        if (
            maxlength == "1"
            or placeholder in ("·", ".", "_")
        ) and input_type not in (
            "checkbox",
            "radio",
            "hidden",
            "submit",
            "button",
        ):
            fields.append(item)

    if len(fields) != 4:
        raise MonitorError(
            f"Очікував чотири поля цифр, знайдено {len(fields)}"
        )

    for field, digit in zip(fields, NUMBER):
        field.fill(digit)

    actual = "".join(
        field.input_value().strip()
        for field in fields
    )

    if actual != NUMBER:
        raise MonitorError(
            f"У полях введено {actual!r}, очікувалося {NUMBER!r}"
        )


def validate_filter_summary(body):
    text = norm(body)

    required_labels = (
        "область:",
        "сервісний центр мвс:",
        "тип транспорту:",
    )

    if not all(label in text for label in required_labels):
        raise MonitorError(
            "Сайт не показав повний підсумок застосованих фільтрів"
        )

    region = re.search(
        r"область:\s*(.*?)(?=сервісний центр мвс:)",
        text,
    )

    center = re.search(
        r"сервісний центр мвс:\s*(.*?)(?=тип транспорту:)",
        text,
    )

    vehicle = re.search(
        r"тип транспорту:\s*(.*?)(?=(?:пошук|результат|доступні|номерн|$))",
        text,
    )

    if (
        not region
        or "київ" not in region.group(1)
        or "немає даних" in region.group(1)
    ):
        raise MonitorError(
            "У підсумку сайту не підтверджено область Київ"
        )

    if not center or "усі тсц" not in center.group(1):
        raise MonitorError(
            "У підсумку сайту не підтверджено «Усі ТСЦ»"
        )

    if not vehicle:
        raise MonitorError(
            "Не вдалося прочитати тип транспорту в підсумку сайту"
        )

    vehicle_text = vehicle.group(1)

    if not (
        "легков" in vehicle_text
        and "вантаж" in vehicle_text
    ):
        raise MonitorError(
            "Сайт не підтвердив тип «Легкові й вантажні». "
            f"Показано: {vehicle_text[:200]!r}"
        )

    if "усі типи" in vehicle_text:
        raise MonitorError(
            "Сайт застосував «Усі типи» замість потрібного фільтра"
        )


def extract_plates(text):
    return sorted({
        f"{match.group(1).upper()} "
        f"{NUMBER} "
        f"{match.group(2).upper()}"
        for match in PLATE_RE.finditer(text.upper())
    })


def explicit_empty(body):
    text = norm(body)

    for pattern in EMPTY_PATTERNS:
        match = re.search(pattern, text, re.I)

        if match:
            return match.group(0)

    return None


def find_next_control(page):
    selectors = (
        'button[aria-label*="наступ" i]',
        'button[title*="наступ" i]',
        'a[aria-label*="наступ" i]',
        'button[aria-label*="next" i]',
        'a[aria-label*="next" i]',
        'button:has-text("Показати ще")',
        'button:has-text("Завантажити ще")',
        'a:has-text("Наступна")',
        'button:has-text("Наступна")',
        'a:has-text("»")',
        'button:has-text("»")',
        'a:has-text("›")',
        'button:has-text("›")',
    )

    for selector in selectors:
        candidates = page.locator(selector)

        for index in range(candidates.count()):
            item = candidates.nth(index)

            if item.is_visible():
                return item, item.is_enabled()

    return None, False


def collect_results(page, initial_body):
    plates = set()
    seen_pages = set()
    body = initial_body
    empty_proof = None

    for page_number in range(1, MAX_PAGES + 1):
        signature = norm(body)[:10000]

        if signature in seen_pages:
            raise MonitorError(
                "Пагінація повернула вже переглянуту сторінку"
            )

        seen_pages.add(signature)

        plates.update(extract_plates(body))

        if not empty_proof:
            empty_proof = explicit_empty(body)

        control, enabled = find_next_control(page)

        if control is None or not enabled:
            break

        old_body = body

        control.click(timeout=12000)

        try:
            page.wait_for_function(
                "(oldText) => document.body.innerText !== oldText",
                arg=old_body,
                timeout=15000,
            )
        except PlaywrightTimeoutError as error:
            raise MonitorError(
                "Не завантажилася наступна сторінка результатів"
            ) from error

        body = page.locator("body").inner_text(timeout=15000)

        if not body.strip():
            raise MonitorError(
                "Після переходу сторінка результатів порожня"
            )

    else:
        raise MonitorError(
            f"Перевищено ліміт сторінок ({MAX_PAGES})"
        )

    if plates:
        return tuple(sorted(plates))

    if empty_proof:
        return tuple()

    raise MonitorError(
        "Не знайдено номерів, але сайт не показав чіткого "
        "повідомлення про відсутність результатів. Нуль не зараховано."
    )


def run_one_check(playwright, attempt):
    browser = playwright.chromium.launch(headless=True)

    context = browser.new_context(
        locale="uk-UA",
        timezone_id="Europe/Kyiv",
    )

    page = context.new_page()
    page.set_default_timeout(15000)

    network_errors = []

    def inspect_response(response):
        try:
            request = response.request

            if request.resource_type in ("xhr", "fetch"):
                same_origin = (
                    urllib.parse.urlparse(response.url).netloc
                    == urllib.parse.urlparse(URL).netloc
                )

                info = {
                    "status": response.status,
                    "method": request.method,
                    "url": response.url[:300],
                    "type": response.headers.get("content-type", ""),
                }

                print(
                    "XHR_FETCH",
                    json.dumps(info, ensure_ascii=False),
                )

                if same_origin and response.status >= 400:
                    network_errors.append(info)

        except Exception as error:
            print("XHR_INSPECTION_ERROR:", str(error))

    page.on("response", inspect_response)

    try:
        page.goto(
            URL,
            wait_until="domcontentloaded",
            timeout=60000,
        )

        page.locator("select:visible").first.wait_for(
            state="visible",
            timeout=30000,
        )

        page.wait_for_timeout(1200)

        configure_filters(page)
        fill_digits(page)

        before_search = page.locator("body").inner_text(
            timeout=15000
        )

        search_button = page.get_by_role(
            "button",
            name=re.compile(r"^\s*Шукати\s*$", re.I),
        )

        if search_button.count() == 0:
            search_button = page.get_by_text(
                "Шукати",
                exact=True,
            )

        if search_button.count() != 1:
            raise MonitorError(
                "Не знайдено однозначну кнопку «Шукати»"
            )

        search_button.click(timeout=20000)

        page.wait_for_timeout(4500)

        try:
            page.wait_for_load_state(
                "networkidle",
                timeout=8000,
            )
        except PlaywrightTimeoutError:
            pass

        body = page.locator("body").inner_text(
            timeout=15000
        )

        if not body.strip():
            raise MonitorError(
                "Сайт повернув порожню сторінку після пошуку"
            )

        validate_filter_summary(body)

        if network_errors:
            raise MonitorError(
                "Помилка мережевого запиту сайту МВС: "
                + json.dumps(
                    network_errors[:3],
                    ensure_ascii=False,
                )
            )

        result = collect_results(page, body)

        print(
            f"CHECK_{attempt}: {list(result)}; "
            f"URL={page.url}; "
            f"before_search_chars={len(before_search)}"
        )

        return result

    except PlaywrightTimeoutError as error:
        raise MonitorError(
            f"Таймаут перевірки №{attempt}: {error}"
        ) from error

    finally:
        context.close()
        browser.close()


def verified_search():
    results = []
    errors = []

    with sync_playwright() as playwright:
        for attempt in range(1, CHECKS + 1):
            try:
                result = run_one_check(playwright, attempt)
                results.append(result)

            except Exception as error:
                detail = (
                    f"№{attempt}: {type(error).__name__}: "
                    f"{str(error)[:700]}"
                )

                errors.append(detail)
                print("CHECK_ERROR:", detail)

    counts = Counter(results)

    if not results:
        raise MonitorError(
            "Усі три перевірки завершилися помилкою. "
            + " | ".join(errors)
        )

    result, votes = counts.most_common(1)[0]

    # Нуль дозволяємо тільки за трьох успішних підтверджень.
    if result == tuple():
        if len(results) != CHECKS or votes != CHECKS:
            raise MonitorError(
                "Відсутність номерів не підтверджена "
                "трьома успішними перевірками. "
                "Нуль не надсилаю. "
                + " | ".join(errors)
            )

        return []

    # Позитивний результат — тільки за збігу щонайменше 2 із 3.
    if votes < MAJORITY:
        raise MonitorError(
            "Незалежні перевірки не дали узгодженого результату. "
            f"Результати: {[list(item) for item in results]}. "
            + " | ".join(errors)
        )

    print(
        f"VERIFIED_POSITIVE: {votes}/{CHECKS}: {list(result)}"
    )

    return list(result)


def main():
    if not re.fullmatch(r"\d{4}", NUMBER):
        raise MonitorError(
            "Параметр пошуку має містити рівно чотири цифри"
        )

    plates = verified_search()

    if plates:
        message = "газоловок\n" + "\n".join(plates)
    else:
        message = "газоловок\nНомерів немає"

    telegram(message)

    print("TELEGRAM_SENT:", message.replace("\n", " | "))


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        message = (
            "⚠️ ПОМИЛКА ПЕРЕВІРКИ 7997\n"
            "Результат не підтверджено. Нуль не надсилався.\n"
            f"{type(error).__name__}: {str(error)[:2500]}"
        )

        print(message, file=sys.stderr)

        try:
            telegram(message)
        except Exception as telegram_error:
            print(
                "Не вдалося надіслати повідомлення про помилку:",
                telegram_error,
                file=sys.stderr,
            )

        raise
