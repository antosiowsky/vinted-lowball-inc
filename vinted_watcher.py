#!/usr/bin/env python3
"""Monitor Vinted listings and send Telegram alerts for good deals.

This script relies on Vinted's web API endpoints. They are undocumented and may
change over time.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import requests
from dotenv import load_dotenv

VINTED_API_URL = "https://www.vinted.pl/api/v2/catalog/items"
DEFAULT_CONFIG_PATH = Path("config/searches.json")
DEFAULT_STATE_PATH = Path(".state/seen_items.json")
DEFAULT_INTERVAL_SECONDS = 300
DEFAULT_JITTER_SECONDS = 45


class StopRequested(Exception):
    """Raised when graceful shutdown is requested."""


def setup_logging(debug: bool) -> None:
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor Vinted and send Telegram notifications for cheap listings."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to JSON config file with searches.",
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=DEFAULT_STATE_PATH,
        help="Path to state file where seen item IDs are stored.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one check only and exit.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not send Telegram notifications.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logs.",
    )
    return parser.parse_args()


def load_json_file(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Missing file: {path}")
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_state(path: Path) -> Dict[str, List[str]]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        logging.warning("Invalid state format, resetting state.")
        return {}
    cleaned: Dict[str, List[str]] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, list):
            cleaned[key] = [str(item_id) for item_id in value]
    return cleaned


def save_state(path: Path, state: Dict[str, Set[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serializable = {key: sorted(list(values)) for key, values in state.items()}
    with path.open("w", encoding="utf-8") as handle:
        json.dump(serializable, handle, ensure_ascii=False, indent=2)


def ensure_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_session(vinted_cookie: Optional[str] = None) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
            "Referer": "https://www.vinted.pl/",
        }
    )
    if vinted_cookie:
        # Optional session cookie if anonymous requests get blocked.
        session.headers["Cookie"] = vinted_cookie
    return session


def search_key(search: Dict[str, Any]) -> str:
    name = str(search.get("name", "")).strip()
    query = str(search.get("query", "")).strip()
    max_price = search.get("max_price_pln")
    return f"{name}|{query}|{max_price}"


def parse_price_value(item: Dict[str, Any]) -> Optional[float]:
    # Try the common numeric field first.
    numeric = item.get("price_numeric")
    if isinstance(numeric, (int, float)):
        return float(numeric)

    price = item.get("price")
    if isinstance(price, dict):
        amount = price.get("amount") or price.get("value")
        if isinstance(amount, (int, float)):
            return float(amount)
        if isinstance(amount, str):
            normalized = amount.replace(",", ".").strip()
            try:
                return float(normalized)
            except ValueError:
                return None
    if isinstance(price, str):
        digits = "".join(ch for ch in price if ch.isdigit() or ch in ",.")
        digits = digits.replace(",", ".")
        try:
            return float(digits)
        except ValueError:
            return None
    return None


def parse_currency(item: Dict[str, Any]) -> str:
    currency = item.get("currency")
    if isinstance(currency, str) and currency:
        return currency

    price = item.get("price")
    if isinstance(price, dict):
        currency_code = price.get("currency_code") or price.get("currency")
        if isinstance(currency_code, str) and currency_code:
            return currency_code

    return "PLN"


def extract_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    for key in ("items", "catalog_items"):
        items = payload.get(key)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    return []


def build_listing_url(item: Dict[str, Any]) -> str:
    for key in ("url", "path"):
        value = item.get(key)
        if isinstance(value, str) and value:
            if value.startswith("http"):
                return value
            return f"https://www.vinted.pl{value}"
    item_id = item.get("id")
    if item_id is not None:
        return f"https://www.vinted.pl/items/{item_id}"
    return "https://www.vinted.pl/catalog"


def build_query_params(search: Dict[str, Any], default_currency: str, sort: str) -> Dict[str, Any]:
    query = str(search.get("query", "")).strip()
    if not query:
        raise ValueError("Every search must define a non-empty 'query'.")

    max_price = search.get("max_price_pln")
    if not isinstance(max_price, (int, float)):
        raise ValueError("Every search must define numeric 'max_price_pln'.")

    params: Dict[str, Any] = {
        "search_text": query,
        "order": sort,
        "price_to": max_price,
        "currency": default_currency,
        "page": 1,
        "per_page": 24,
    }

    # Optional filters.
    if isinstance(search.get("catalog_ids"), list) and search["catalog_ids"]:
        params["catalog[]"] = search["catalog_ids"]
    if isinstance(search.get("size_ids"), list) and search["size_ids"]:
        params["size_ids[]"] = search["size_ids"]
    if isinstance(search.get("brand_ids"), list) and search["brand_ids"]:
        params["brand_ids[]"] = search["brand_ids"]
    if isinstance(search.get("status_ids"), list) and search["status_ids"]:
        params["status_ids[]"] = search["status_ids"]

    return params


def fetch_search_results(
    session: requests.Session,
    search: Dict[str, Any],
    default_currency: str,
    sort: str,
    timeout_seconds: int,
) -> List[Dict[str, Any]]:
    params = build_query_params(search, default_currency=default_currency, sort=sort)
    response = session.get(VINTED_API_URL, params=params, timeout=timeout_seconds)
    response.raise_for_status()
    payload = response.json()
    return extract_items(payload)


def format_telegram_message(search_name: str, item: Dict[str, Any], max_price: float) -> str:
    title = str(item.get("title") or item.get("name") or "(brak tytulu)")
    brand = str(item.get("brand_title") or item.get("brand") or "brak")
    size = str(item.get("size_title") or item.get("size") or "brak")
    price = parse_price_value(item)
    currency = parse_currency(item)
    price_text = f"{price:.2f} {currency}" if price is not None else f"? {currency}"
    link = build_listing_url(item)

    return (
        f"[Vinted alert] {search_name}\n"
        f"{title}\n"
        f"Cena: {price_text} (limit {max_price:.2f} PLN)\n"
        f"Marka: {brand} | Rozmiar: {size}\n"
        f"{link}"
    )


def send_telegram_message(token: str, chat_id: str, message: str, timeout_seconds: int) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": False,
    }
    response = requests.post(url, json=payload, timeout=timeout_seconds)
    response.raise_for_status()


def normalize_state(raw_state: Dict[str, List[str]]) -> Dict[str, Set[str]]:
    normalized: Dict[str, Set[str]] = {}
    for key, ids in raw_state.items():
        normalized[key] = {str(item_id) for item_id in ids}
    return normalized


def evaluate_new_items(
    search: Dict[str, Any],
    items: Iterable[Dict[str, Any]],
    seen_ids: Set[str],
    max_price: float,
) -> Tuple[List[Dict[str, Any]], Set[str], int]:
    new_alert_items: List[Dict[str, Any]] = []
    current_ids: Set[str] = set()
    total_fetched = 0

    for item in items:
        item_id = item.get("id")
        if item_id is None:
            continue
        item_id_str = str(item_id)
        current_ids.add(item_id_str)
        total_fetched += 1

        price = parse_price_value(item)
        if price is None or price > max_price:
            continue

        if item_id_str not in seen_ids:
            new_alert_items.append(item)

    return new_alert_items, current_ids, total_fetched


def run_single_cycle(
    session: requests.Session,
    config: Dict[str, Any],
    state: Dict[str, Set[str]],
    telegram_token: str,
    telegram_chat_id: str,
    dry_run: bool,
) -> int:
    searches = config.get("searches")
    if not isinstance(searches, list) or not searches:
        raise ValueError("Config must include a non-empty 'searches' list.")

    default_currency = str(config.get("currency", "PLN"))
    sort = str(config.get("sort", "newest_first"))
    timeout_seconds = int(config.get("http_timeout_seconds", 25))
    bootstrap_without_alerts = bool(config.get("bootstrap_without_alerts", True))

    sent_count = 0

    for raw_search in searches:
        if not isinstance(raw_search, dict):
            continue

        search = raw_search
        name = str(search.get("name") or search.get("query") or "Unnamed search")
        max_price = float(search["max_price_pln"])
        key = search_key(search)
        seen_ids = state.setdefault(key, set())

        try:
            items = fetch_search_results(
                session,
                search,
                default_currency=default_currency,
                sort=sort,
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logging.exception("Search failed for '%s': %s", name, exc)
            continue

        new_items, current_ids, total_fetched = evaluate_new_items(
            search,
            items,
            seen_ids=seen_ids,
            max_price=max_price,
        )

        if not seen_ids and bootstrap_without_alerts:
            # First run can be noisy. Prime state and skip alerts.
            seen_ids.update(current_ids)
            logging.info(
                "Bootstrap for '%s': remembered %s existing offers, no alerts sent.",
                name,
                len(current_ids),
            )
            continue

        logging.info(
            "Search '%s': fetched=%s under_limit=%s new=%s",
            name,
            total_fetched,
            len([i for i in items if (parse_price_value(i) or 1e12) <= max_price]),
            len(new_items),
        )

        for item in new_items:
            item_id = str(item.get("id"))
            seen_ids.add(item_id)
            message = format_telegram_message(name, item, max_price=max_price)
            if dry_run:
                logging.info("[DRY RUN] Would send:\n%s", message)
                continue
            try:
                send_telegram_message(telegram_token, telegram_chat_id, message, timeout_seconds)
                sent_count += 1
                # Keep notifications polite for Telegram API and avoid burst spam.
                time.sleep(0.35)
            except Exception as exc:  # pylint: disable=broad-except
                logging.exception("Failed to send Telegram notification: %s", exc)

        # Keep a rolling memory of IDs to avoid state file growing forever.
        if len(seen_ids) > 1500:
            state[key] = set(sorted(seen_ids)[-1200:])

    return sent_count


def install_signal_handlers() -> Dict[str, bool]:
    status = {"stop": False}

    def _handle_signal(signum: int, _frame: Any) -> None:
        logging.info("Received signal %s, stopping gracefully...", signum)
        status["stop"] = True

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)
    return status


def main() -> int:
    load_dotenv()
    args = parse_args()
    setup_logging(debug=args.debug)

    try:
        config = load_json_file(args.config)
    except Exception as exc:  # pylint: disable=broad-except
        logging.error(
            "Could not load config file '%s': %s\nCopy config/searches.example.json to config/searches.json and edit it.",
            args.config,
            exc,
        )
        return 2

    try:
        telegram_token = ensure_env("TELEGRAM_BOT_TOKEN")
        telegram_chat_id = ensure_env("TELEGRAM_CHAT_ID")
    except RuntimeError as exc:
        logging.error("%s\nCopy .env.example to .env and fill values.", exc)
        return 2

    vinted_cookie = os.getenv("VINTED_COOKIE", "").strip() or None
    session = build_session(vinted_cookie=vinted_cookie)

    raw_state = load_state(args.state)
    state = normalize_state(raw_state)

    interval_seconds = int(config.get("interval_seconds", DEFAULT_INTERVAL_SECONDS))
    jitter_seconds = int(config.get("jitter_seconds", DEFAULT_JITTER_SECONDS))
    stop_status = install_signal_handlers()

    cycle = 1
    while True:
        try:
            sent = run_single_cycle(
                session=session,
                config=config,
                state=state,
                telegram_token=telegram_token,
                telegram_chat_id=telegram_chat_id,
                dry_run=args.dry_run,
            )
            save_state(args.state, state)
            logging.info("Cycle %s finished, notifications sent: %s", cycle, sent)
        except KeyboardInterrupt as exc:
            raise StopRequested() from exc
        except Exception as exc:  # pylint: disable=broad-except
            logging.exception("Unexpected error in cycle %s: %s", cycle, exc)

        if args.once:
            break
        if stop_status["stop"]:
            break

        sleep_for = interval_seconds + random.randint(0, max(0, jitter_seconds))
        logging.info("Sleeping for %s seconds...", sleep_for)
        time.sleep(sleep_for)
        cycle += 1

    logging.info("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
