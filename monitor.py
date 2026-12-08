
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


URL = "https://solutions.mvs.gov.ua/check-leisure-license-plates"

NUMBER = os.getenv("PLATE_DIGITS", "7997").strip()
VEHICLE_VALUE = "light_car_and_truck"

CHECKS = 3

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


class MonitorError(RuntimeError):
    pass


def telegram(message):
    endpoint = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message[:4000],
        "disable_web_page_preview": "true",
    }).encode("utf-8")

    request = urllib.request.Request(endpoint, data=data)

    with urllib.request.urlopen(request, timeout=25) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise MonitorError("Telegram не підтвердив відправлення")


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

    raise MonitorError(f"Не знайдено {description}")


def selected_label(select):
    selected = select.locator("option:checked")

    if selected.count() != 1:
        raise MonitorError("Не вдалося прочитати вибраний фільтр")

    return selected.first.inner_text().strip()


def configure_filters(page):
    selects = page.locator("select:visible")

    if selects.count() < 2:
        raise MonitorError("Не знайдено два фільтри сайту")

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
        lambda value: bool(re.search(r"усі\s+тсц", value, re.I)),
        "Усі ТСЦ",
    )

    vehicle = page.locator(
        f'input[name="vehicleType"][value="{VEHICLE_VALUE}"]'
    )

    if vehicle.count() != 1:
        raise MonitorError("Не знайдено фільтр типу транспорту")

    vehicle.check(timeout=15000)

    if not vehicle.is_checked():
        raise MonitorError("Не вдалося встановити тип транспорту")

    if norm(selected_label(region_select)) != norm(region):
        raise MonitorError("Не підтверджено вибір Києва")

    if norm(selected_label(center_select)) != norm(center):
        raise MonitorError("Не підтверджено вибір усіх ТСЦ")

    print("FILTER_REGION:", region)
    print("FILTER_CENTER:", center)
    print("FILTER_VEHICLE:", VEHICLE_VALUE)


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
            "checkbox", "radio", "hidden", "submit", "button"
        ):
            fields.append(item)

    if len(fields) != 4:
        raise MonitorError(
            f"Очікував 4 поля цифр, знайдено {len(fields)}"
        )

    for field, digit in zip(fields, NUMBER):
        field.fill(digit)

    actual = "".join(
        field.input_value().strip()
        for field in fields
    )

    if actual != NUMBER:
        raise MonitorError(
            f"Введено {actual}, очікувалося {NUMBER}"
        )


def run_one_check(playwright, attempt):
    browser = playwright.chromium.launch(headless=True)

    context = browser.new_context(
        locale="uk-UA",
        timezone_id="Europe/Kyiv",
    )

    page = context.new_page()
    page.set_default_timeout(15000)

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

        # Спочатку налаштовуємо та перевіряємо фільтри.
        configure_filters(page)
        fill_digits(page)

        search_button = page.get_by_role(
            "button",
            name=re.compile(r"^\s*Шукати\s*$", re.I),
        )

        if search_button.count() != 1:
            raise MonitorError("Не знайдено кнопку «Шукати»")

        # Очікуємо саме відповідь API пошуку.
        with page.expect_response(
            lambda response: (
                urllib.parse.urlparse(response.url).path
                == "/api/plates/search"
                and response.request.method == "POST"
            ),
            timeout=30000,
        ) as response_info:
            search_button.click(timeout=20000)

        response = response_info.value

        status = response.status
        content_type = response.headers.get("content-type", "")

        try:
            response_body = response.text()
        except Exception as error:
            raise MonitorError(
                f"Не вдалося прочитати відповідь сайту: {error}"
            )

        post_data = response.request.post_data

        if not post_data:
            raise MonitorError("Сайт не отримав параметри пошуку")

        try:
            payload = json.loads(post_data)
        except json.JSONDecodeError:
            raise MonitorError("Не вдалося перевірити параметри запиту")

        # Переконуємося, що сайт шукав саме те, що потрібно.
        if payload.get("regionId") != 26:
            raise MonitorError("Запит відправлено не для Києва")

        if payload.get("tscId") is not None:
            raise MonitorError("Запит відправлено не для всіх ТСЦ")

        if payload.get("vehicleType") != VEHICLE_VALUE:
            raise MonitorError("Неправильний тип транспорту в запиті")

        if payload.get("desiredCombo") != NUMBER:
            raise MonitorError("Сайт отримав неправильні цифри")

        if status >= 400:
            raise MonitorError(
                f"Сайт повернув помилку HTTP {status}: "
                f"{response_body[:1000]}"
            )

        if status == 204 and response_body.strip():
            raise MonitorError(
                "Неочікувана відповідь: HTTP 204 із тілом"
            )

        print(f"CHECK_{attempt}_STATUS:", status)
        print(f"CHECK_{attempt}_CONTENT_TYPE:", content_type)
        print(f"CHECK_{attempt}_BODY:", response_body[:5000])

        return {
            "status": status,
            "content_type": content_type,
            "body": response_body,
        }

    except PlaywrightTimeoutError as error:
        raise MonitorError(
            f"Таймаут перевірки №{attempt}: {error}"
        ) from error

    finally:
        context.close()
        browser.close()


def verified_search():
    results = []

    with sync_playwright() as playwright:
        for attempt in range(1, CHECKS + 1):
            result = run_one_check(playwright, attempt)
            results.append(result)

    # Усі три відповіді мають збігатися.
    first = results[0]

    for result in results[1:]:
        if (
            result["status"] != first["status"]
            or result["body"] != first["body"]
        ):
            raise MonitorError(
                "Сайт повернув різні відповіді під час трьох перевірок. "
                "Не надсилаю неперевірений результат."
            )

    return first


def main():
    if not re.fullmatch(r"\d{4}", NUMBER):
        raise MonitorError("Потрібно вказати рівно 4 цифри")

    result = verified_search()

    status = result["status"]
    body = result["body"]

    if body.strip():
        # Передаємо тіло відповіді сайту без власного розбору.
        message = "газоловок\n" + body.strip()
    else:
        # Не вигадуємо результат, якщо сайт не повернув текст.
        message = (
            "газоловок\n"
            f"HTTP {status} — сайт не повернув тіла відповіді."
        )

    telegram(message)

    print("TELEGRAM_SENT:", message[:1000])


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        message = (
            f"⚠️ ПОМИЛКА ПЕРЕВІРКИ {NUMBER}\n"
            f"{type(error).__name__}: {str(error)[:2500]}"
        )

        print(message, file=sys.stderr)

        try:
            telegram(message)
        except Exception as telegram_error:
            print(
                "Помилка Telegram:",
                telegram_error,
                file=sys.stderr,
            )

        raise
