import html
import json
import os
import re
import sys
from pathlib import Path

import requests
from bs4 import BeautifulSoup

URL = "https://funpay.com/chips/140/"  # раздел «Золото» Standoff 2
MIN_PRICE, MAX_PRICE = 0.0050, 0.0070  # € за 1 голду
MIN_AMOUNT, MAX_AMOUNT = 2000, 20000
SEEN = Path("seen.json")


def number(text):
    cleaned = re.sub(r"[^\d.,]", "", text).replace(",", ".")
    return float(cleaned) if cleaned else None


def parse(page):
    rows = BeautifulSoup(page, "html.parser").select("a.tc-item")
    if not rows:
        sys.exit("Лоты не найдены: FunPay заблокировал запрос или изменил сайт")
    found, euro, prices = [], False, []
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
        side = row.select_one(".tc-side")
        title = side.get_text(" ", strip=True) if side else ""
        if price is None or amount is None:
            continue
        if MIN_AMOUNT <= amount <= MAX_AMOUNT:
            prices.append(price)
        if MIN_PRICE <= price <= MAX_PRICE and MIN_AMOUNT <= amount <= MAX_AMOUNT:
            seller = row.select_one(".media-user-name")
            found.append({
                "url": row.get("href"),
                "title": title,
                "price": price,
                "amount": int(amount),
                "seller": seller.get_text(strip=True) if seller else "?",
            })
    if not euro:
        sys.exit("Цены пришли не в евро, проверь выбор валюты")
    print(f"Всего лотов на странице: {len(rows)}")
    print(f"Самые низкие цены при {MIN_AMOUNT}-{MAX_AMOUNT} шт: {sorted(prices)[:5]}")
    return found


def send(text):
    r = requests.post(
        f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/sendMessage",
        data={"chat_id": os.environ["TG_CHAT_ID"], "text": text, "parse_mode": "HTML"},
        timeout=30,
    )
    if not r.ok:
        sys.exit(f"Ошибка Telegram: {r.status_code} {r.text}")


def main():
    if os.environ.get("TEST") == "true":
        send("Проверка: бот работает")
    r = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru"},
        cookies={"cy": "eur"},
        timeout=30,
    )
    r.raise_for_status()
    lots = parse(r.text)
    seen = set(json.loads(SEEN.read_text())) if SEEN.exists() else set()
    current = set()
    for lot in lots:
        key = f"{lot['url']}|{lot['price']}"
        current.add(key)
        if key not in seen:
            send(
                f"💰 <b>{lot['price']} €</b> за 1 голду\n"
                f"Количество: {lot['amount']}\n"
                f"Продавец: {html.escape(lot['seller'])}\n"
                f"{html.escape(lot['title'][:200])}\n{lot['url']}"
            )
    SEEN.write_text(json.dumps(sorted(current)))
    print(f"Подходящих лотов: {len(current)}")


if __name__ == "__main__":
    main()
