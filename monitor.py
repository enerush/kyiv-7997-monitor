
import os
import re
import json
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright

URL = "https://solutions.mvs.gov.ua/check-leisure-license-plates"
NUMBER = "1125"

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def telegram(message):
    api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(api, data=data)

    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.loads(response.read())

    if not result.get("ok"):
        raise RuntimeError("Telegram не прийняв повідомлення")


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
        raise RuntimeError(
            "Не знайшов місто Київ. Доступні варіанти: "
            + str(options)
        )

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

            if selects.count() < 2:
                raise RuntimeError(
                    "Не знайшов списки вибору області та ТСЦ"
                )

            # 1. Вибираємо Київ
            choose_region(selects.nth(0))
            page.wait_for_timeout(2000)

            # 2. Вибираємо всі ТСЦ
            center_select = selects.nth(1)

            center_options = center_select.locator(
                "option"
            ).all_text_contents()

            all_centers = next(
                (x.strip() for x in center_options
                 if "Усі ТСЦ" in x),
                None
            )

            if not all_centers:
                raise RuntimeError(
                    "Не знайшов вибір усіх ТСЦ: "
                    + str(center_options)
                )

            center_select.select_option(label=all_centers)
            page.wait_for_timeout(1000)

            # 3. Тип транспорту
            vehicle = page.locator(
                'input[name="vehicleType"]'
                '[value="light_car_and_truck"]'
            )

            vehicle.check(timeout=30000)

            # 4. Вводимо цифри 1125
            inputs = page.locator("input:visible")
            digit_indices = []

            for i in range(inputs.count()):
                item = inputs.nth(i)

                maxlength = item.get_attribute("maxlength")
                placeholder = item.get_attribute("placeholder")

                if maxlength == "1" or placeholder == "·":
                    digit_indices.append(i)

            if len(digit_indices) != 4:
                raise RuntimeError(
                    "Не знайшов чотири поля для цифр. "
                    "Знайдено: " + str(len(digit_indices))
                )

            for index, digit in zip(digit_indices, NUMBER):
                inputs.nth(index).fill(digit)

            # 5. Натискаємо пошук
            page.get_by_text(
                "Шукати", exact=True
            ).click(timeout=30000)

            # Чекаємо завантаження результатів
            page.wait_for_timeout(10000)

            # 6. Отримуємо текст сторінки
            body = page.locator("body").inner_text()

            # 7. ДІАГНОСТИКА
            print("\n========== ДІАГНОСТИКА МВС ==========")
            print("URL:", page.url)
            print("TITLE:", page.title())
            print("ШУКАЄМО:", NUMBER)

            print("\n========== ТЕКСТ СТОРІНКИ ==========")
            print(body[:15000])

            # 8. Шукаємо номери у форматі AA 1125 AA
            pattern = re.compile(
                r"\b[A-ZА-ЯІЇЄ]{2}\s*"
                + re.escape(NUMBER)
                + r"\s*[A-ZА-ЯІЇЄ]{2}\b",
                re.I
            )

            found = sorted(set(pattern.findall(body)))

            print("\n========== ЗНАЙДЕНІ НОМЕРИ ==========")
            print(found)
            print("КІЛЬКІСТЬ:", len(found))
            print("========== КІНЕЦЬ ДІАГНОСТИКИ ==========")

            # 9. Формуємо повідомлення
            count = len(found)

            message = (
                "🚗 ТЕСТ ПЕРЕВІРКИ НОМЕРІВ 1125\n\n"
                "📍 Місто: Київ\n"
                "🚘 Тип: легкові / вантажні\n\n"
                f"🔢 Знайдено номерів: {count}\n"
            )

            if found:
                message += "\nЗнайдені комбінації:\n"
                message += "\n".join(found)
            else:
                message += (
                    "\nУ тексті сторінки не знайдено "
                    "номерів у очікуваному форматі."
                )

            message += "\n\nСайт МВС:\n" + URL

            telegram(message)
            print(message)

        finally:
            browser.close()


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        try:
            telegram(
                "⚠️ ПОМИЛКА МОНІТОРИНГУ 1125:\n"
                + str(error)[:2500]
            )
        except Exception:
            pass

        raise
