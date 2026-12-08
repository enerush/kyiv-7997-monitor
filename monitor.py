
import os
import re
import json
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright


URL = "https://solutions.mvs.gov.ua/check-leisure-license-plates"
NUMBER = os.getenv("PLATE_DIGITS", "7997")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(url, data=data)

    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read())

    if not result.get("ok"):
        raise RuntimeError("Помилка відправки Telegram")


def choose_region(select):
    options = select.locator("option").all_text_contents()

    city = next(
        (x.strip() for x in options
         if re.search(r"м\.\s*Київ", x, re.I)),
        None
    )

    if not city:
        city = next(
            (x.strip() for x in options
             if x.strip().lower() == "київ"),
            None
        )

    if not city:
        raise RuntimeError("Не знайдено Київ")

    select.select_option(label=city)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="uk-UA")

        try:
            page.goto(
                URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            page.wait_for_timeout(3000)

            selects = page.locator("select")

            # Київ
            choose_region(selects.nth(0))
            page.wait_for_timeout(2000)

            # Усі ТСЦ
            center = selects.nth(1)
            options = center.locator("option").all_text_contents()

            all_centers = next(
                (x.strip() for x in options if "Усі ТСЦ" in x),
                None
            )

            if not all_centers:
                raise RuntimeError("Не знайдено Усі ТСЦ")

            center.select_option(label=all_centers)
            page.wait_for_timeout(1500)

            # Тип транспорту
            page.locator(
                'input[name="vehicleType"]'
                '[value="light_car_and_truck"]'
            ).check()

            page.wait_for_timeout(1000)

            # Вводимо цифри
            inputs = page.locator("input:visible")
            fields = []

            for i in range(inputs.count()):
                item = inputs.nth(i)

                if (
                    item.get_attribute("maxlength") == "1"
                    or item.get_attribute("placeholder") == "·"
                ):
                    fields.append(item)

            if len(fields) != 4:
                raise RuntimeError("Не знайдено 4 поля для цифр")

            for field, digit in zip(fields, NUMBER):
                field.fill(digit)

            page.wait_for_timeout(1500)

            # Пошук
            page.get_by_text(
                "Шукати", exact=True
            ).click(timeout=30000)

            page.wait_for_timeout(10000)

            # Читаємо результат
            body = page.locator("body").inner_text()

            pattern = re.compile(
                r"\b[A-ZА-ЯІЇЄ]{2}\s*"
                + re.escape(NUMBER)
                + r"\s*[A-ZА-ЯІЇЄ]{2}\b",
                re.I
            )

            found = sorted(set(
                re.sub(r"\s+", " ", x).strip()
                for x in pattern.findall(body)
            ))

            if found:
                message = (
                    "🚘 ПЕРЕВІРКА НОМЕРІВ\n\n"
                    f"✅ Знайдено {len(found)} номерів:\n\n"
                    + "\n".join(found)
                )
            else:
                message = (
                    "🚘 ПЕРЕВІРКА НОМЕРІВ\n\n"
                    "ℹ️ Номерів немає"
                )

            print("Результат:", message)
            telegram(message)

        finally:
            browser.close()


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        print("ПОМИЛКА:", error)

        try:
            telegram(
                f"⚠️ ПОМИЛКА ПЕРЕВІРКИ {NUMBER}\n"
                f"{str(error)[:2500]}"
            )
        except Exception:
            pass

        raise
