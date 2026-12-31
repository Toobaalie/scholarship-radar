import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import feedparser
import requests
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
SEEN_LINKS_PATH = ROOT / "seen_links.json"
WHATSAPP_API_URL = "https://graph.facebook.com/v21.0/{phone_id}/messages"
REQUEST_TIMEOUT = 15
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
DATE_PATTERN = re.compile(
    r"\b(?:"
    r"\d{1,2}[-/ ](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[-/ ]\d{2,4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
    r"|(?:19|20)\d{2}-\d{2}-\d{2}"
    r")\b",
    re.IGNORECASE,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("scholarship_radar")


def load_json(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read valid JSON from {path.name}: {exc}") from exc


def load_config() -> dict[str, Any]:
    config = load_json(CONFIG_PATH)
    if not isinstance(config, dict):
        raise ValueError("config.json must contain a JSON object")

    keywords = config.get("keywords")
    exclude_keywords = config.get("exclude_keywords", [])
    rss_feeds = config.get("rss_feeds")
    web_pages = config.get("web_pages")
    if not isinstance(keywords, list) or not all(
        isinstance(keyword, str) and keyword.strip() for keyword in keywords
    ):
        raise ValueError("config.json keywords must be a list of non-empty strings")
    if not isinstance(exclude_keywords, list) or not all(
        isinstance(keyword, str) and keyword.strip() for keyword in exclude_keywords
    ):
        raise ValueError(
            "config.json exclude_keywords must be a list of non-empty strings"
        )
    for key, sources in (("rss_feeds", rss_feeds), ("web_pages", web_pages)):
        if not isinstance(sources, list):
            raise ValueError(f"config.json {key} must be a list")
        for source in sources:
            if not isinstance(source, dict) or not source.get("name") or not source.get("url"):
                raise ValueError(f"Each entry in {key} must have a name and URL")
    return config


def load_seen_links() -> set[str]:
    links = load_json(SEEN_LINKS_PATH)
    if not isinstance(links, list) or not all(isinstance(link, str) for link in links):
        raise ValueError("seen_links.json must contain a JSON array of URLs")
    return set(links)


def save_seen_links(links: set[str]) -> None:
    temporary_path = SEEN_LINKS_PATH.with_suffix(".json.tmp")
    try:
        with temporary_path.open("w", encoding="utf-8") as file:
            json.dump(sorted(links), file, indent=2, ensure_ascii=False)
            file.write("\n")
        temporary_path.replace(SEEN_LINKS_PATH)
    except OSError as exc:
        raise RuntimeError(f"Unable to save seen links: {exc}") from exc


def read_rss_feed(feed: dict[str, str]) -> list[dict[str, str]]:
    name = str(feed["name"])
    url = str(feed["url"])
    logger.info("Reading RSS feed: %s", name)
    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    parsed_feed = feedparser.parse(response.text)
    if parsed_feed.bozo:
        logger.warning("Feed %s was parsed with a warning: %s", name, parsed_feed.bozo_exception)

    items = []
    for entry in parsed_feed.entries[:15]:
        title = str(entry.get("title", "")).strip()
        link = str(entry.get("link", "")).strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "link": link,
                    "source": name,
                    "issue_date": "",
                }
            )
    logger.info("Found %d recent entries in %s", len(items), name)
    return items


def extract_issue_date(anchor: Any, row: Any) -> str:
    cells = row.find_all("td", recursive=False)
    if not cells:
        return ""

    table = row.find_parent("table")
    if table is not None:
        for row_index, header_row in enumerate(table.find_all("tr")):
            has_header_cells = bool(header_row.find_all("th", recursive=False))
            if (
                not has_header_cells
                and header_row.find_parent("thead") is None
                and row_index != 0
            ):
                continue
            headers = header_row.find_all(["th", "td"], recursive=False)
            for index, header in enumerate(headers):
                header_text = " ".join(header.get_text(" ", strip=True).casefold().split())
                if (
                    "issue date" in header_text
                    or "date of issue" in header_text
                    or header_text in {"date", "date issued"}
                ):
                    if index < len(cells):
                        issue_date = cells[index].get_text(" ", strip=True)
                        if issue_date:
                            return issue_date

    anchor_cell = anchor.find_parent("td")
    if anchor_cell not in cells:
        return ""
    anchor_index = cells.index(anchor_cell)
    adjacent_cells = []
    if anchor_index + 1 < len(cells):
        adjacent_cells.append(cells[anchor_index + 1])
    if anchor_index > 0:
        adjacent_cells.append(cells[anchor_index - 1])

    for cell in adjacent_cells:
        value = cell.get_text(" ", strip=True)
        if DATE_PATTERN.search(value):
            return value
    return ""


def make_fingerprint(item: dict[str, str]) -> str:
    title = item["title"].strip().lower()
    issue_date = item.get("issue_date", "").strip()
    if issue_date:
        return f"{title} | {issue_date.lower()}"
    return f"{title} | {item['link']}"


def scrape_web_page(page: dict[str, str]) -> list[dict[str, str]]:
    name = str(page["name"])
    url = str(page["url"])
    base_url = str(page.get("base_url", url))
    logger.info("Scraping webpage: %s", name)
    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    items = []
    for anchor in soup.find_all("a", href=True):
        title = anchor.get_text(" ", strip=True)
        link = urljoin(base_url, str(anchor["href"]).strip())
        if title and link:
            row = anchor.find_parent("tr")
            issue_date = extract_issue_date(anchor, row) if row is not None else ""
            items.append(
                {
                    "title": title,
                    "link": link,
                    "source": name,
                    "issue_date": issue_date,
                }
            )
    logger.info("Found %d links on %s", len(items), name)
    return items


def find_new_matches(
    config: dict[str, Any], seen_links: set[str]
) -> list[dict[str, str]]:
    items = []
    for feed in config["rss_feeds"]:
        try:
            items.extend(read_rss_feed(feed))
        except Exception as exc:
            logger.warning(
                "Skipping RSS feed %s after an error: %s",
                feed.get("name", "<unnamed>"),
                exc,
                exc_info=True,
            )
    for page in config["web_pages"]:
        try:
            items.extend(scrape_web_page(page))
        except Exception as exc:
            logger.warning(
                "Skipping webpage %s after an error: %s",
                page.get("name", "<unnamed>"),
                exc,
                exc_info=True,
            )

    keywords = [keyword.casefold() for keyword in config["keywords"]]
    exclude_keywords = [
        keyword.casefold() for keyword in config.get("exclude_keywords", [])
    ]
    matches = []
    discovered_fingerprints = set()
    for item in items:
        link = item["link"]
        title = item["title"].strip().casefold()
        fingerprint = make_fingerprint(item)
        item["fingerprint"] = fingerprint

        if fingerprint in seen_links or fingerprint in discovered_fingerprints:
            continue
        if link in seen_links:
            seen_links.add(fingerprint)
            logger.info("Migrated previously seen URL to fingerprint: %s", fingerprint)
            continue
        if (
            any(keyword in title for keyword in keywords)
            and not any(keyword in title for keyword in exclude_keywords)
        ):
            matches.append(item)
            discovered_fingerprints.add(fingerprint)
    return matches


def send_whatsapp_alert(
    phone_id: str, access_token: str, recipient: str, alert: dict[str, str]
) -> bool:
    payload = {
        "messaging_product": "whatsapp",
        "to": recipient,
        "type": "template",
        "template": {
            "name": "jaspers_market_order_confirmation_v1",
            "language": {"code": "en_US"},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": alert["source"][:50]},
                        {
                            "type": "text",
                            "text": alert.get("display_title", alert["title"])[:100],
                        },
                        {"type": "text", "text": alert["link"]},
                    ],
                }
            ],
        },
    }
    try:
        response = requests.post(
            WHATSAPP_API_URL.format(phone_id=phone_id),
            headers={"Authorization": f"Bearer {access_token}"},
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException:
        logger.exception("WhatsApp API request failed for alert %s", alert["link"])
        return False

    if response.status_code != 200:
        logger.error(
            "WhatsApp API rejected alert %s: HTTP %s; response body: %s",
            alert["link"],
            response.status_code,
            response.text,
        )
        return False
    return True


def send_alerts(alerts: list[dict[str, str]]) -> set[str]:
    phone_id = os.getenv("META_PHONE_ID", "").strip()
    access_token = os.getenv("META_ACCESS_TOKEN", "").strip()
    recipients = [
        recipient.strip()
        for recipient in os.getenv("WHATSAPP_RECIPIENTS", "").split(",")
        if recipient.strip()
    ]
    if not phone_id or not access_token or not recipients:
        raise ValueError(
            "Set META_PHONE_ID, META_ACCESS_TOKEN, and at least one "
            "WHATSAPP_RECIPIENTS number to send alerts"
        )

    successful_links = set()
    for alert in alerts:
        sent_to_all_recipients = True
        for recipient in recipients:
            if not send_whatsapp_alert(phone_id, access_token, recipient, alert):
                sent_to_all_recipients = False
        if sent_to_all_recipients:
            successful_links.add(alert["fingerprint"])
            logger.info("Sent alert to all configured recipients: %s", alert["display_title"])
    return successful_links


def main() -> int:
    try:
        config = load_config()
        seen_links = load_seen_links()
        original_seen_links = seen_links.copy()
        matches = find_new_matches(config, seen_links)
        logger.info("Found %d new keyword-matching fingerprints", len(matches))

        if not original_seen_links and matches:
            seen_links.update(item["fingerprint"] for item in matches)
            save_seen_links(seen_links)
            logger.info(
                "Initialized the baseline with %d existing fingerprints; no alerts sent",
                len(matches),
            )
            return 0

        if seen_links != original_seen_links:
            save_seen_links(seen_links)

        if matches:
            for alert in matches:
                issue_date = alert.get("issue_date", "").strip()
                alert["display_title"] = (
                    f"[{issue_date}] {alert['title']}" if issue_date else alert["title"]
                )
            successful_links = send_alerts(matches)
            seen_links.update(successful_links)
            if successful_links:
                save_seen_links(seen_links)
        else:
            logger.info("No new matching links to alert")

        logger.info("Saved %d seen links", len(seen_links))
        return 0
    except (OSError, ValueError, RuntimeError, requests.RequestException) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
