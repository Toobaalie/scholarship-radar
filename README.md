# Scholarship Radar

Scholarship Radar checks scholarship and opportunity sources on a schedule, filters new links by keywords, and sends WhatsApp notifications through the Meta WhatsApp Cloud API. It runs on GitHub Actions, so there is no server to maintain.

## Features

- Reads up to the latest 15 entries from each configured RSS feed.
- Scrapes links from configured webpages using a browser-style User-Agent.
- Logs and skips individual sources that fail, continuing with the remaining feeds and pages.
- Matches titles against case-insensitive keywords.
- Excludes titles matching any configured `exclude_keywords`, case-insensitively.
- Tracks notices by normalized title and issue date when a table date is available, otherwise by title and URL.
- Avoids repeat notifications by tracking fingerprints in `seen_links.json`.
- Sends an alert for every new matching fingerprint; title and notice issue date identify dated notices.
- Supports multiple WhatsApp recipients supplied as a comma-separated secret.

## Project layout

```text
.
├── .github/
│   └── workflows/
│       └── radar.yml
├── config.json
├── index.html
├── manifest.json
├── main.py
├── requirements.txt
├── seen_links.json
└── service-worker.js
```

`config.json` defines keywords and the RSS/web sources. `main.py` retrieves and filters opportunities, calls the WhatsApp template API, and updates `seen_links.json`. The GitHub Actions workflow runs every 30 minutes and can also be started manually; it commits changes to the seen-link list.

## Setup

### 1. Fork and configure the repository

Fork this repository on GitHub. Edit `config.json` to add or remove keywords, RSS feeds, and webpages. Each feed needs a `name` and `url`. Each webpage needs a `name` and `url`; `base_url` is optional and is used to resolve relative links.

For webpages, the scraper uses the visible text of each `<a>` link as its title. A page may need a different parser if its opportunities are loaded dynamically with JavaScript.

### 2. Configure Meta WhatsApp Cloud API

In the Meta developer dashboard, create or configure a WhatsApp Business app and obtain:

- The **Phone Number ID** for the sending WhatsApp business number.
- A valid **access token** with permission to send WhatsApp messages.
- An approved WhatsApp message template named `jaspers_market_order_confirmation_v1`, in English (`en_US`), with exactly three body placeholders in this order:
  1. Source name
  2. Opportunity title
  3. Opportunity URL

The recipient numbers must be eligible to receive messages from your WhatsApp business account. Meta's setup and messaging policies apply.

### 3. Add repository secrets

Open the fork's **Settings → Secrets and variables → Actions** and add these repository secrets:

| Secret | Value |
| --- | --- |
| `META_PHONE_ID` | Meta WhatsApp Phone Number ID |
| `META_ACCESS_TOKEN` | Meta access token |
| `WHATSAPP_RECIPIENTS` | One or more recipient numbers, comma-separated (for example `15551234567,15557654321`) |

Store phone numbers in the format expected by Meta, generally digits with the country code and no `+`, spaces, or punctuation. Never put access tokens or recipient numbers in `config.json` or commit them to the repository.

### 4. Enable the admin dashboard (optional)

The responsive admin dashboard in `index.html` manages sources, keywords, the workflow schedule, manual runs, and seen-link history through the GitHub REST API. To host it with GitHub Pages, open **Settings → Pages**, choose the `main` branch and `/ (root)` folder, then save. Visit the Pages URL over HTTPS and use **Add to Home screen** on Android to install the PWA.

Connect using a fine-grained personal access token limited to this repository. Grant **Contents: read and write** and **Actions: read and write**. The dashboard stores the token in this browser's `localStorage` as requested; anyone with access to this browser profile can access it, so avoid shared devices and remove it with **Forget token** when finished. Do not commit the token or put it in `config.json`.

The dashboard commits configuration and schedule updates directly to `main`. Manual runs are dispatched from the dashboard's schedule card.

### 5. Enable and run the workflow

Ensure GitHub Actions is enabled for the repository. The workflow runs according to its configured cron schedule. To run it immediately, open **Actions → WhatsApp Scholarship Radar → Run workflow** or use **Run Radar Now** in the admin dashboard.

The workflow needs the repository's `GITHUB_TOKEN` to have write access to contents. The workflow declares `contents: write` and commits `seen_links.json` as `github-actions[bot]` when the file changes.

### 6. Optional local run

Python 3.11 or newer is recommended. Install and run:

```bash
python -m pip install -r requirements.txt
```

Set `META_PHONE_ID`, `META_ACCESS_TOKEN`, and `WHATSAPP_RECIPIENTS` in your shell environment, then run:

```bash
python main.py
```

## Operational notes

- Only titles containing a configured keyword are considered.
- On the first run with an empty `seen_links.json`, current keyword-matching fingerprints are saved as a baseline without sending alerts. Later, every new matching fingerprint is alerted, with `[Issue Date] Title` shown for dated notices; it is recorded only after the alert succeeds for every configured recipient.
- `exclude_keywords` suppresses a title if it contains any configured exclusion, regardless of letter case.
- HTTP requests use a 15-second timeout and keep TLS certificate verification enabled. Retrieval errors are logged and cause the run to fail. WhatsApp API errors are logged; failed links are not marked seen and can be retried.
- Scheduled workflows use UTC (the dashboard presents its schedule choices in PKT) and can start later than scheduled during periods of high GitHub Actions load.
- Make sure you are permitted to scrape each source, and check its terms of service and rate limits before adding it.
