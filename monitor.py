
import os
import re
import json
import urllib.request
import urllib.parse

from playwright.sync_api import sync_playwright

URL = "https://solutions.mvs.gov.ua/check-leisure-license-plates"
NUMBER = "7997"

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
            "Не знайшов пункт міста Київ. "
            "Доступні області: " + str(options)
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
                    "Не знайшов два списки вибору області та ТСЦ"
                )

            # 1. Вибираємо місто Київ
            choose_region(selects.nth(0))
            page.wait_for_timeout(2000)

            # 2. Вибираємо всі ТСЦ міста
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
                    "Не знайшов варіант усіх ТСЦ: "
                    + str(center_options)
                )

            center_select.select_option(label=all_centers)

            # 3. Вибираємо тип транспорту
            vehicle = page.locator(
                'input[name="vehicleType"]'
                '[value="light_car_and_truck"]'
            )

            vehicle.check(timeout=30000)

            # 4. Заповнюємо чотири цифри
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
                    "Не знайшов чотири поля цифр. "
                    "Потрібно перевірити структуру сайту."
                )

            for index, digit in zip(digit_indices, NUMBER):
                inputs.nth(index).fill(digit)

            # 5. Запускаємо пошук
            search_button = page.get_by_text(
                "Шукати", exact=True
            )

            search_button.click()
            page.wait_for_timeout(6000)

            # 6. Аналізуємо результат
            body = page.locator("body").inner_text()

            pattern = re.compile(
                r"\b[A-ZА-ЯІЇЄ]{2}\s*7997\s*"
                r"[A-ZА-ЯІЇЄ]{2}\b",
                re.I
            )

            found = sorted(set(pattern.findall(body)))

            if found:
                message = (
                    "🚗 ЗНАЙДЕНО НОМЕР 7997!\n\n"
                    "Місто: Київ\n"
                    "Тип: легкові / вантажні\n"
                    "Знайдені комбінації:\n"
                    + "\n".join(found)
                    + "\n\nПеревір наявність і бронюй на сайті МВС:\n"
                    + URL
                )

                telegram(message)
                print(message)

            else:
                print("Комбінацію 7997 не знайдено.")
                print("Текст результату:")
                print(body[-3000:])

        finally:
            browser.close()


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        try:
            telegram(
                "⚠️ Помилка моніторингу номера 7997:\n"
                + str(error)[:2500]
            )
        except Exception:
            pass

        raise
