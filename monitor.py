import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

URL = "https://funpay.com/chips/140/"  # раздел «Золото» Standoff 2
MIN_PRICE, MAX_PRICE = 0.0050, 0.0070  # € за 1 голду
MIN_AMOUNT, MAX_AMOUNT = 2000, 20000
SEEN = Path("seen.json")


def number(text):
    cleaned = re.sub(r"[^\d.,]", "", text).replace(",", ".")
    return float(cleaned) if cleaned else None


def load_seen():
    if not SEEN.exists():
        return set()
    try:
        data = json.loads(SEEN.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return set(map(str, data))
    except (OSError, json.JSONDecodeError):
        print("WARNING: seen.json не удалось прочитать; начинаю с пустой истории")
    return set()


def save_seen(seen):
    SEEN.write_text(
        json.dumps(sorted(seen), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def parse(page):
    rows = BeautifulSoup(page, "html.parser").select("a.tc-item")
    if not rows:
        sys.exit("Лоты не найдены: FunPay заблокировал запрос или изменил сайт")

    found = []
    euro = False
    prices = []

    for row in rows:
        price_box = row.select_one(".tc-price")
        amount_box = row.select_one(".tc-amount")
        if not price_box or not amount_box:
            continue

        price_text = price_box.get_text(" ", strip=True)
        if "€" not in price_text:
            continue
        euro = True

        price = number(price_text)
        digits = re.sub(r"\D", "", amount_box.get_text())
        amount = int(digits) if digits else None
        if price is None or amount is None:
            continue

        if MIN_AMOUNT <= amount <= MAX_AMOUNT:
            prices.append(price)

        if MIN_PRICE <= price <= MAX_PRICE and MIN_AMOUNT <= amount <= MAX_AMOUNT:
            seller = row.select_one(".media-user-name")
            side = row.select_one(".tc-side")
            found.append({
                "url": urljoin(URL, row.get("href") or ""),
                "title": side.get_text(" ", strip=True) if side else "",
                "price": price,
                "amount": amount,
                "seller": seller.get_text(strip=True) if seller else "?",
            })

    if not euro:
        sys.exit("Цены пришли не в евро, проверь выбор валюты")

    print(f"Всего лотов на странице: {len(rows)}")
    print(
        f"Минимальные цены при {MIN_AMOUNT}-{MAX_AMOUNT} шт: "
        f"{sorted(prices)[:10]}"
    )
    print(f"Подходящих лотов по фильтрам: {len(found)}")
    return found


def send(message):
    response = requests.post(
        f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/sendMessage",
        data={
            "chat_id": os.environ["TG_CHAT_ID"],
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    if not response.ok:
        sys.exit(f"Ошибка Telegram: {response.status_code} {response.text}")


def main():
    if os.environ.get("TEST") == "true":
        send("Проверка: бот работает")

    response = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru"},
        cookies={"cy": "eur"},
        timeout=30,
    )
    response.raise_for_status()

    lots = parse(response.text)
    seen = load_seen()

    # Контрольное сообщение отправляется не чаще одного раза в сутки.
    today_utc = datetime.now(timezone.utc).date().isoformat()
    heartbeat_key = f"__daily_heartbeat__|{today_utc}"
    if heartbeat_key not in seen:
        send("✅ Мониторинг FunPay работает. Проверка страницы выполнена.")
        seen.add(heartbeat_key)
        save_seen(seen)
        print("Контрольное сообщение за сутки отправлено")
    else:
        print("Контрольное сообщение за сегодня уже отправлялось")

    new_count = 0

    for lot in lots:
        key = f"{lot['url']}|{lot['price']}"
        if key in seen:
            print(
                f"УЖЕ ОТПРАВЛЯЛСЯ: {lot['amount']} шт, "
                f"{lot['price']} €, {lot['url']}"
            )
            continue

        print(
            f"НОВЫЙ ЛОТ: {lot['amount']} шт, "
            f"{lot['price']} €, {lot['url']}"
        )
        send(
            f"💰 <b>{lot['price']:.4f} €</b> за 1 голду\n"
            f"Количество: {lot['amount']}\n"
            f"Продавец: {html.escape(lot['seller'])}\n"
            f"{html.escape(lot['title'][:200])}\n{html.escape(lot['url'])}"
        )

        # Сохраняем только после успешной отправки в Telegram.
        seen.add(key)
        save_seen(seen)
        new_count += 1

    print(f"Новых уведомлений отправлено: {new_count}")
    print(f"Всего ключей в истории seen.json: {len(seen)}")


if __name__ == "__main__":
    main()
