import html
import json
import os
import re
import sys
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
    """Поддерживает и старый формат списка, и новый формат словаря."""
    if not SEEN.exists():
        return {}

    try:
        data = json.loads(SEEN.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print("WARNING: seen.json не удалось прочитать; история начнётся заново")
        return {}

    if isinstance(data, dict):
        return data

    # Старый формат: ["URL|price", ...]. Переносим URL в новую историю.
    result = {}
    if isinstance(data, list):
        for item in data:
            if isinstance(item, str) and "|" in item:
                old_url, old_price = item.rsplit("|", 1)
                result[old_url] = {"price": number(old_price), "amount": None}
    return result


def save_seen(seen):
    SEEN.write_text(
        json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True),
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
            lot_url = urljoin(URL, row.get("href") or "")
            found.append({
                "url": lot_url,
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
    sent_count = 0
    updated_count = 0

    # Если FunPay вернул один URL несколько раз, обрабатываем его один раз.
    unique_lots = {}
    for lot in lots:
        unique_lots[lot["url"]] = lot

    for lot_url, lot in unique_lots.items():
        previous = seen.get(lot_url)
        changed = (
            previous is not None
            and (
                previous.get("amount") != lot["amount"]
                or previous.get("price") != lot["price"]
            )
        )

        if previous is None:
            heading = "🆕 <b>НОВЫЙ ЛОТ</b>"
            print(
                f"НОВЫЙ ЛОТ: {lot['amount']} шт, "
                f"{lot['price']:.4f} €, {lot_url}"
            )
        elif changed:
            heading = "🔄 <b>ИЗМЕНЕНИЕ ЛОТА</b>"
            print(
                f"ИЗМЕНЁН ЛОТ: было {previous.get('amount')} шт / "
                f"{previous.get('price')} €, стало {lot['amount']} шт / "
                f"{lot['price']:.4f} €, {lot_url}"
            )
        else:
            print(
                f"БЕЗ ИЗМЕНЕНИЙ: {lot['amount']} шт, "
                f"{lot['price']:.4f} €, {lot_url}"
            )
            continue

        old_info = ""
        if changed:
            old_info = (
                f"Раньше: {previous.get('amount', '?')} голды, "
                f"{previous.get('price', '?')} €\n"
            )

        send(
            f"{heading}\n"
            f"Цена за 1 голду: <b>{lot['price']:.4f} €</b>\n"
            f"{old_info}"
            f"Количество: <b>{lot['amount']}</b>\n"
            f"Продавец: {html.escape(lot['seller'])}\n"
            f"{html.escape(lot['title'][:200])}\n"
            f"{html.escape(lot_url)}"
        )

        # Записываем новое состояние только после успешной отправки.
        seen[lot_url] = {
            "price": lot["price"],
            "amount": lot["amount"],
        }
        save_seen(seen)
        sent_count += 1
        if changed:
            updated_count += 1

    print(f"Новых/изменённых уведомлений отправлено: {sent_count}")
    print(f"Из них изменений существующих лотов: {updated_count}")
    print(f"Лотов в истории seen.json: {len(seen)}")


if __name__ == "__main__":
    main()
