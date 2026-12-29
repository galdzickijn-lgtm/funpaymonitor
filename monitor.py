import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ---------------- НАСТРОЙКИ ----------------
URL = "https://funpay.com/chips/140/"  # Standoff 2 Gold
MIN_PRICE, MAX_PRICE = 0.0050, 0.0070  # € за 1 голду
MIN_AMOUNT, MAX_AMOUNT = 2000, 20000

SEEN = Path("seen.json")
MAX_PAGES = 10                 # максимум страниц, если FunPay показывает пагинацию
REQUEST_TIMEOUT = 30
TELEGRAM_ATTEMPTS = 4
# -------------------------------------------


def make_session():
    """Повторяет временно неудачные HTTP-запросы."""
    session = requests.Session()
    retry = Retry(
        total=4,
        connect=4,
        read=4,
        status=4,
        backoff_factor=1.2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "POST"]),
        respect_retry_after_header=True,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=5, pool_maxsize=5)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    })
    session.cookies.set("cy", "eur")
    return session


def number(value):
    cleaned = re.sub(r"[^\d.,]", "", str(value)).replace(",", ".")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def load_seen():
    """Читает старую и новую историю. При повреждении файла останавливается,
    чтобы случайно не разослать повторно все старые лоты."""
    if not SEEN.exists():
        print("История seen.json пока отсутствует — начнём новую.")
        return {}

    try:
        data = json.loads(SEEN.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Не удалось прочитать {SEEN}: {exc}. "
            "Файл оставлен без изменений, чтобы не потерять историю."
        )

    if isinstance(data, dict):
        return data

    # Поддержка старого формата: ["URL|price", ...]
    result = {}
    if isinstance(data, list):
        for item in data:
            if isinstance(item, str) and "|" in item:
                old_url, old_price = item.rsplit("|", 1)
                result[old_url] = {"price": number(old_price), "amount": None}
        print(f"Перенесена старая история: {len(result)} записей.")
        return result

    raise RuntimeError("Неизвестный формат seen.json. История не изменена.")


def save_seen(seen):
    """Атомарная запись: при прерывании запуска не оставляем полупустой JSON."""
    temp = SEEN.with_suffix(".json.tmp")
    temp.write_text(
        json.dumps(seen, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temp.replace(SEEN)


def parse_page(page, page_url):
    soup = BeautifulSoup(page, "html.parser")
    rows = soup.select("a.tc-item")
    if not rows:
        # Не считаем пустую/неожиданную страницу нормальным результатом.
        raise RuntimeError(
            f"На странице {page_url} не найдены карточки лотов. "
            "Возможно, FunPay изменил разметку или ограничил запрос."
        )

    found = []
    euro_prices = 0
    parsed_rows = 0

    for row in rows:
        price_box = row.select_one(".tc-price")
        amount_box = row.select_one(".tc-amount")
        if not price_box or not amount_box:
            continue

        price_text = price_box.get_text(" ", strip=True)
        if "€" not in price_text:
            continue

        euro_prices += 1
        price = number(price_text)
        amount_digits = re.sub(r"\D", "", amount_box.get_text(" ", strip=True))
        amount = int(amount_digits) if amount_digits else None
        if price is None or amount is None:
            continue

        parsed_rows += 1
        if MIN_PRICE <= price <= MAX_PRICE and MIN_AMOUNT <= amount <= MAX_AMOUNT:
            seller = row.select_one(".media-user-name")
            side = row.select_one(".tc-side")
            href = row.get("href")
            if not href:
                continue
            lot_url = urljoin(page_url, href)
            found.append({
                "url": lot_url,
                "title": side.get_text(" ", strip=True) if side else "",
                "price": round(price, 8),
                "amount": amount,
                "seller": seller.get_text(" ", strip=True) if seller else "?",
            })

    if euro_prices == 0:
        raise RuntimeError(
            f"На странице {page_url} не обнаружены цены в евро. "
            "Проверь валюту FunPay и разметку сайта."
        )

    print(
        f"Страница: {page_url} | карточек: {len(rows)} | "
        f"прочитано: {parsed_rows} | подходящих: {len(found)}"
    )
    return found, soup


def pagination_urls(soup, current_url):
    """Берёт только ссылки пагинации, реально присутствующие в HTML."""
    urls = []
    selectors = (
        ".pagination a[href]",
        "ul.pagination a[href]",
        "a.page-link[href]",
    )
    for selector in selectors:
        for link in soup.select(selector):
            href = link.get("href")
            if href:
                candidate = urljoin(current_url, href)
                if candidate.startswith("https://funpay.com/") and candidate not in urls:
                    urls.append(candidate)
    return urls


def fetch_lots(session):
    all_lots = {}
    visited = set()
    queue = [URL]
    page_count = 0

    while queue and page_count < MAX_PAGES:
        page_url = queue.pop(0)
        if page_url in visited:
            continue
        visited.add(page_url)

        response = session.get(page_url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()

        # Не продолжаем, если вместо страницы лотов вернулась страница входа/защиты.
        if "tc-item" not in response.text:
            raise RuntimeError(
                f"Ответ FunPay не похож на страницу лотов: {page_url}"
            )

        lots, soup = parse_page(response.text, page_url)
        for lot in lots:
            all_lots[lot["url"]] = lot

        for next_url in pagination_urls(soup, page_url):
            if next_url not in visited and next_url not in queue:
                queue.append(next_url)

        page_count += 1

    print(f"Проверено страниц: {page_count}")
    print(f"Всего подходящих уникальных лотов: {len(all_lots)}")
    if queue:
        print(
            f"Внимание: остались дополнительные страницы; "
            f"лимит MAX_PAGES={MAX_PAGES} достигнут."
        )
    return all_lots


def send(session, message):
    token = os.environ.get("TG_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Не заданы секреты TG_TOKEN и/или TG_CHAT_ID.")

    endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
    last_error = None

    for attempt in range(1, TELEGRAM_ATTEMPTS + 1):
        try:
            response = session.post(
                endpoint,
                data={
                    "chat_id": chat_id,
                    "text": message,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                raise RuntimeError(f"Telegram API: {payload}")
            return
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_error = exc
            print(f"Telegram: попытка {attempt}/{TELEGRAM_ATTEMPTS} не удалась: {exc}")
            if attempt < TELEGRAM_ATTEMPTS:
                time.sleep(2 ** attempt)

    raise RuntimeError(f"Не удалось отправить сообщение в Telegram: {last_error}")


def main():
    session = make_session()

    if os.environ.get("TEST", "").lower() == "true":
        send(session, "✅ Проверка: монитор FunPay и Telegram работают.")
        print("Тестовое сообщение отправлено.")

    lots = fetch_lots(session)
    seen = load_seen()

    sent_count = 0
    changed_count = 0
    new_count = 0

    for lot_url, lot in lots.items():
        previous = seen.get(lot_url)
        is_new = previous is None
        changed = (
            not is_new
            and (
                previous.get("amount") != lot["amount"]
                or previous.get("price") != lot["price"]
            )
        )

        if not is_new and not changed:
            continue

        if is_new:
            heading = "🆕 <b>НОВЫЙ ЛОТ</b>"
            new_count += 1
            old_info = ""
        else:
            heading = "🔄 <b>ИЗМЕНЕНИЕ ЛОТА</b>"
            changed_count += 1
            old_info = (
                f"Раньше: {previous.get('amount', '?')} голды, "
                f"{previous.get('price', '?')} €\n"
            )

        message = (
            f"{heading}\n"
            f"Цена за 1 голду: <b>{lot['price']:.4f} €</b>\n"
            f"{old_info}"
            f"Количество: <b>{lot['amount']}</b>\n"
            f"Продавец: {html.escape(lot['seller'])}\n"
            f"{html.escape(lot['title'][:200])}\n"
            f"{html.escape(lot_url)}"
        )

        # История обновляется только после подтверждённой отправки.
        send(session, message)
        seen[lot_url] = {
            "price": lot["price"],
            "amount": lot["amount"],
        }
        save_seen(seen)
        sent_count += 1
        print(
            f"Уведомление отправлено: {lot['amount']} голды, "
            f"{lot['price']:.4f} €, {lot_url}"
        )

    print("---------- ИТОГ ----------")
    print(f"Новых лотов: {new_count}")
    print(f"Изменённых лотов: {changed_count}")
    print(f"Отправлено уведомлений: {sent_count}")
    print(f"Лотов в истории: {len(seen)}")
    print("Проверка завершена успешно.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ОШИБКА МОНИТОРА: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
