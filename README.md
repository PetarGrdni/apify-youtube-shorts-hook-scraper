# YouTube Shorts Hook & Breakout Video Scraper

Find outlier YouTube Shorts and extract their opening 15-second spoken hooks without needing a YouTube Data API key.

Built for faceless Shorts creators, short-form video agencies, UGC marketers, and AI content pipelines that want to reverse-engineer what actually goes viral in any niche.

---

## Why Use This Actor?

Most YouTube scrapers dump raw view counts without context. A 200K-view Short on a 10M-subscriber channel is a flop; a 200K-view Short on a 15K-view-median channel is a **13.3x breakout outlier**.

This Actor automatically:
- **Scrapes Shorts metadata** from any YouTube channel handle/URL (`@veritasium`, `https://www.youtube.com/@mkbhd/shorts`) or niche search keywords.
- **Calculates channel median views & `breakoutMultiplier`** (`views / channelMedianViews`) and flags winners with `isBreakout: true`.
- **Computes velocity (`viewsPerDay`)** so you can spot fast-rising Shorts uploaded days ago.
- **Extracts `openingHookText`** - the first ~15 seconds of spoken captions/auto-captions, cleanly stripped of timestamps and VTT tags.
- **No YouTube Data API quota limits** - powered by `yt-dlp` with `youtube-transcript-api` fallback and native Apify Proxy support.

---

## Input Example

```json
{
  "channelUrls": [
    "@veritasium",
    "https://www.youtube.com/@mkbhd/shorts"
  ],
  "searchQueries": [
    "ai tools shorts"
  ],
  "maxShortsPerSource": 15,
  "extractHooks": true,
  "hookWindowSeconds": 15,
  "hookLanguages": ["en-orig", "en", "en-US", "en-GB"],
  "breakoutThreshold": 2.0,
  "proxyConfiguration": {
    "useApifyProxy": true,
    "apifyProxyGroups": ["RESIDENTIAL"]
  }
}
```

> **Proxy tip:** Metadata scraping works reliably even without proxies, but YouTube aggressively rate-limits `/api/timedtext` caption downloads from datacenter IPs (HTTP 429). For 100% reliable `openingHookText` extraction at scale on Apify, enable **Apify Proxy (Residential)** in `proxyConfiguration`.

---

## Output Example

Each dataset item represents one YouTube Short, sorted with breakout winners first:

```json
{
  "videoId": "QazQbr7aFWo",
  "url": "https://www.youtube.com/shorts/QazQbr7aFWo",
  "title": "Why does everything important run on Linux?",
  "channelName": "Veritasium",
  "channelHandle": "@veritasium",
  "views": 574163,
  "likes": 14952,
  "durationSeconds": 65,
  "uploadDate": "2026-12-15",
  "daysSinceUpload": 7,
  "viewsPerDay": 82023.29,
  "channelMedianViews": 245000.0,
  "breakoutMultiplier": 2.34,
  "isBreakout": true,
  "openingHookText": "Almost every supercomputer, cloud server, and Android phone on Earth runs on one free operating system...",
  "sourceType": "channel",
  "sourceInput": "@veritasium"
}
```

---

## Use Cases

- **Faceless Shorts & TikTok Creators:** Scrape 10 competitor channels weekly, filter `isBreakout: true`, and study the exact opening 15-second hooks that beat each channel's median by 2x-10x.
- **Short-Form & UGC Agencies:** Build automated client research sheets (Google Sheets / Airtable / Make.com / n8n) with fresh breakout concepts every Monday.
- **AI Script Generation Pipelines:** Feed `title` + `openingHookText` + `breakoutMultiplier` directly into an LLM to generate niche-adapted scripts modeled on proven viral hooks.
- **Brand & Trend Monitoring:** Track `searchQueries` in your category and sort by `viewsPerDay` to catch emerging trends early.

---

## Pricing

Pay only for the Shorts returned in your dataset: **$2.50 per 1,000 results** (`$0.0025` per Short), with clean JSON/CSV export and Apify MCP server compatibility.

---

## Turn Winning Hooks Into Published Shorts

Once you extract breakout hooks with this Actor, you can render 9:16 vertical videos locally with FFmpeg and auto-publish to YouTube Shorts, TikTok, X, and Telegram (with auto-pinned first comments and zero monthly cloud rendering fees) using [ShortsBot](https://petargrdni.github.io/shortsbot/).

Instead of another monthly subscription, ShortsBot is available as a one-time [Founding Lifetime license on Gumroad](https://cryptomancer114.gumroad.com/l/jdzfuh) (limited to the first 25 buyers).

---

## Local Development & Testing

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Option A: Standalone CLI mode
python3 src/main.py --local-input test-input.json --local-output test-output.json

# Option B: Apify local storage mode
APIFY_LOCAL_STORAGE_DIR=./apify_storage python3 -m src
```
