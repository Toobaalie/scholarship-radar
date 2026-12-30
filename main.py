import json
import logging
import os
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
REQUEST_TIMEOUT = 20
MAX_ALERTS_PER_RUN = 5
USER_AGENT = (
    "Mozilla/5.0 (compatible; ScholarshipRadar/1.0; "
    "+https://github.com/)"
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
    parsed_feed = feedparser.parse(response.content)
    if parsed_feed.bozo:
        logger.warning("Feed %s was parsed with a warning: %s", name, parsed_feed.bozo_exception)

    items = []
    for entry in parsed_feed.entries[:15]:
        title = str(entry.get("title", "")).strip()
        link = str(entry.get("link", "")).strip()
        if title and link:
            items.append({"title": title, "link": link, "source": name})
    logger.info("Found %d recent entries in %s", len(items), name)
    return items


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
            items.append({"title": title, "link": link, "source": name})
    logger.info("Found %d links on %s", len(items), name)
    return items


def find_new_matches(
    config: dict[str, Any], seen_links: set[str]
) -> list[dict[str, str]]:
    items = []
    for feed in config["rss_feeds"]:
        items.extend(read_rss_feed(feed))
    for page in config["web_pages"]:
        items.extend(scrape_web_page(page))

    keywords = [keyword.casefold() for keyword in config["keywords"]]
    exclude_keywords = [
        keyword.casefold() for keyword in config.get("exclude_keywords", [])
    ]
    matches = []
    discovered_links = set()
    for item in items:
        link = item["link"]
        title = item["title"].casefold()
        if (
            link not in seen_links
            and link not in discovered_links
            and any(keyword in title for keyword in keywords)
            and not any(keyword in title for keyword in exclude_keywords)
        ):
            matches.append(item)
            discovered_links.add(link)
    return matches


def send_whatsapp_template(
    phone_id: str, access_token: str, recipient: str, alert: dict[str, str]
) -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": recipient,
        "type": "template",
        "template": {
            "name": "scholarship_alert",
            "language": {"code": "en"},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": alert["title"][:100]},
                        {"type": "text", "text": alert["source"][:50]},
                        {"type": "text", "text": alert["link"]},
                    ],
                }
            ],
        },
    }
    response = requests.post(
        WHATSAPP_API_URL.format(phone_id=phone_id),
        headers={"Authorization": f"Bearer {access_token}"},
        json=payload,
        timeout=REQUEST_TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(
            f"WhatsApp API returned HTTP {response.status_code}: {response.text[:500]}"
        )


def send_alerts(alerts: list[dict[str, str]]) -> None:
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

    failures = []
    for alert in alerts:
        for recipient in recipients:
            try:
                send_whatsapp_template(phone_id, access_token, recipient, alert)
                logger.info("Sent alert to a configured recipient: %s", alert["title"])
            except requests.RequestException as exc:
                failures.append(f"{alert['link']}: {exc}")
                logger.error("Failed to send alert for %s: %s", alert["link"], exc)
            except RuntimeError as exc:
                failures.append(f"{alert['link']}: {exc}")
                logger.error("Failed to send alert for %s: %s", alert["link"], exc)
    if failures:
        raise RuntimeError(f"{len(failures)} WhatsApp message(s) failed")


def main() -> int:
    try:
        config = load_config()
        seen_links = load_seen_links()
        matches = find_new_matches(config, seen_links)
        logger.info("Found %d new keyword-matching links", len(matches))

        # All matching links are recorded, even when only a few can be alerted.
        seen_links.update(item["link"] for item in matches)
        save_seen_links(seen_links)
        alerts = matches[:MAX_ALERTS_PER_RUN]
        if len(matches) > len(alerts):
            logger.info(
                "Capping this run at %d alerts; remaining matches will be marked seen",
                MAX_ALERTS_PER_RUN,
            )

        if alerts:
            send_alerts(alerts)
        else:
            logger.info("No new matching links to alert")

        logger.info("Saved %d seen links", len(seen_links))
        return 0
    except (OSError, ValueError, RuntimeError, requests.RequestException) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
