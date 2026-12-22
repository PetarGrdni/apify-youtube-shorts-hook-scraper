"""YouTube Shorts Hook & Breakout Video Scraper.

Extracts Shorts metadata, channel median benchmarks, breakout multipliers,
and opening ~15-second spoken hooks without requiring a YouTube Data API key.
Supports both Apify Platform runs (Actor SDK) and local standalone CLI runs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yt_dlp
from apify import Actor

try:
    from youtube_transcript_api import YouTubeTranscriptApi
except ImportError:  # pragma: no cover
    YouTubeTranscriptApi = None  # type: ignore[assignment]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("shorts-hook-scraper")

DEFAULT_HOOK_LANGUAGES = ["en-orig", "en", "en-US", "en-GB"]
MAX_SHORT_DURATION_SECONDS = 185  # YouTube Shorts allow up to 3 minutes


def normalize_channel_shorts_url(raw: str) -> str:
    """Normalize a channel handle or URL into a canonical YouTube /shorts tab URL."""
    value = raw.strip()
    if not value:
        return value
    if value.startswith("@"):
        return f"https://www.youtube.com/{value}/shorts"
    if not value.startswith(("http://", "https://")):
        cleaned = value.lstrip("/")
        if cleaned.startswith("youtube.com") or cleaned.startswith("www.youtube.com"):
            value = f"https://{cleaned}"
        else:
            return f"https://www.youtube.com/@{cleaned}/shorts"

    parsed = urlparse(value)
    path = parsed.path.rstrip("/")
    if not path.endswith("/shorts"):
        # Strip other tab suffixes if present
        for tab in ("/videos", "/featured", "/streams", "/playlists", "/community", "/about"):
            if path.endswith(tab):
                path = path[: -len(tab)]
                break
        path = f"{path}/shorts"
    return f"https://www.youtube.com{path}"


def format_upload_date(raw_date: str | None) -> tuple[str | None, int | None]:
    """Convert YYYYMMDD string into (YYYY-MM-DD, days_since_upload)."""
    if not raw_date or len(raw_date) != 8 or not raw_date.isdigit():
        return None, None
    try:
        dt = datetime.strptime(raw_date, "%Y%m%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, None
    now = datetime.now(timezone.utc)
    days = max(1, (now.date() - dt.date()).days)
    return dt.strftime("%Y-%m-%d"), days


def clean_caption_text(text: str) -> str:
    """Remove VTT/HTML tags, bracketed noise, and collapse whitespace."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&quot;", '"', text)
    text = re.sub(r"&#39;", "'", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_json3_hook(raw_json: str, hook_window_seconds: int) -> str | None:
    """Parse YouTube json3 subtitle payload and return text within hook_window_seconds."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return None

    limit_ms = hook_window_seconds * 1000
    parts: list[str] = []
    for event in data.get("events", []):
        start_ms = event.get("tStartMs", 0)
        if start_ms > limit_ms:
            continue
        for seg in event.get("segs") or []:
            utf8 = seg.get("utf8", "")
            if utf8 and utf8.strip() and utf8.strip() != "\n":
                parts.append(utf8.replace("\n", " ").strip())

    cleaned = clean_caption_text(" ".join(parts))
    return cleaned or None


def _parse_vtt_timestamp_seconds(ts: str) -> float:
    """Convert HH:MM:SS.mmm or MM:SS.mmm to seconds."""
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
    except ValueError:
        return 0.0
    return 0.0


def parse_vtt_hook(raw_vtt: str, hook_window_seconds: int) -> str | None:
    """Parse WebVTT subtitle text and return deduplicated opening lines within hook window."""
    lines = raw_vtt.splitlines()
    collected: list[str] = []
    seen_lines: set[str] = set()
    in_window = False
    ts_pattern = re.compile(r"^(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})")

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        m = ts_pattern.match(stripped)
        if m:
            start_sec = _parse_vtt_timestamp_seconds(m.group(1))
            in_window = start_sec <= hook_window_seconds
            continue
        if in_window:
            cleaned = clean_caption_text(stripped)
            if cleaned and cleaned not in seen_lines:
                seen_lines.add(cleaned)
                collected.append(cleaned)

    result = clean_caption_text(" ".join(collected))
    return result or None


def extract_hook_from_video_info(
    ydl: yt_dlp.YoutubeDL,
    video_id: str,
    info: dict[str, Any],
    hook_window_seconds: int,
    hook_languages: list[str],
    proxy_url: str | None = None,
) -> str | None:
    """Extract the opening spoken hook using yt-dlp subtitle tracks with youtube-transcript-api fallback."""
    subtitles = info.get("subtitles") or {}
    auto_captions = info.get("automatic_captions") or {}

    # Prefer manual subtitles, then automatic captions
    candidate_tracks: list[dict[str, Any]] = []
    for source_dict in (subtitles, auto_captions):
        for lang in hook_languages:
            if lang in source_dict:
                candidate_tracks.extend(source_dict[lang])
        # Fallback to any English track if preferred keys weren't matched
        for lang, tracks in source_dict.items():
            if lang.startswith("en") and lang not in hook_languages:
                candidate_tracks.extend(tracks)

    # Prefer json3, then vtt
    preferred_order = ("json3", "vtt")
    for ext in preferred_order:
        track = next((t for t in candidate_tracks if t.get("ext") == ext and t.get("url")), None)
        if not track:
            continue
        try:
            raw = ydl.urlopen(track["url"]).read().decode("utf-8", errors="ignore")
            hook = (
                parse_json3_hook(raw, hook_window_seconds)
                if ext == "json3"
                else parse_vtt_hook(raw, hook_window_seconds)
            )
            if hook:
                return hook
        except Exception as exc:
            logger.warning("Caption download (%s) failed for %s: %s", ext, video_id, exc)
            break  # Avoid hammering YouTube if rate-limited (e.g. HTTP 429)

    # Fallback: youtube-transcript-api
    if YouTubeTranscriptApi is not None:
        try:
            if proxy_url:
                from youtube_transcript_api.proxies import GenericProxyConfig

                api = YouTubeTranscriptApi(
                    proxy_config=GenericProxyConfig(http_url=proxy_url, https_url=proxy_url)
                )
            else:
                api = YouTubeTranscriptApi()
            langs = [l.split("-")[0] for l in hook_languages] or ["en"]
            # Deduplicate while preserving order
            unique_langs = list(dict.fromkeys(langs))
            transcript = api.fetch(video_id, languages=unique_langs)
            segs = [
                seg.text.replace("\n", " ").strip()
                for seg in transcript
                if getattr(seg, "start", 0.0) <= hook_window_seconds
            ]
            cleaned = clean_caption_text(" ".join(segs))
            if cleaned:
                return cleaned
        except Exception as exc:
            first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            logger.warning("youtube-transcript-api fallback failed for %s: %s (%s)", video_id, type(exc).__name__, first_line)

    return None


def _base_ydl_opts(proxy_url: str | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "socket_timeout": 20,
        "retries": 2,
    }
    if proxy_url:
        opts["proxy"] = proxy_url
    return opts


def fetch_flat_short_ids(
    source_type: str,
    source_input: str,
    max_items: int,
    proxy_url: str | None = None,
) -> list[str]:
    """Fetch a flat list of Short video IDs from a channel /shorts tab or search query."""
    opts = _base_ydl_opts(proxy_url)
    opts["extract_flat"] = "in_playlist"

    if source_type == "channel":
        target = normalize_channel_shorts_url(source_input)
        opts["playlistend"] = max_items
    else:
        # Over-fetch slightly on search so filtering by Short duration still hits max_items
        fetch_count = min(max_items * 2, 100)
        query = source_input.strip()
        if "#shorts" not in query.lower() and "shorts" not in query.lower():
            query = f"{query} #shorts"
        target = f"ytsearch{fetch_count}:{query}"

    logger.info("Fetching %s listing: %s (max %d)", source_type, target, max_items)
    video_ids: list[str] = []
    seen: set[str] = set()

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
        if not info:
            logger.warning("No listing data returned for %s", target)
            return []
        entries = info.get("entries") or []
        for entry in entries:
            if not entry:
                continue
            vid = entry.get("id")
            if not vid or vid in seen:
                continue
            # For search results, skip obvious long-form videos when duration is present
            dur = entry.get("duration")
            if source_type == "search" and isinstance(dur, (int, float)) and dur > MAX_SHORT_DURATION_SECONDS:
                continue
            seen.add(vid)
            video_ids.append(vid)
            if len(video_ids) >= max_items:
                break

    logger.info("Found %d candidate Shorts for %s", len(video_ids), source_input)
    return video_ids


def scrape_source(
    source_type: str,
    source_input: str,
    max_shorts: int,
    extract_hooks: bool,
    hook_window_seconds: int,
    hook_languages: list[str],
    breakout_threshold: float,
    proxy_url: str | None = None,
) -> list[dict[str, Any]]:
    """Scrape all Shorts for a single channel or search query and compute breakout metrics."""
    video_ids = fetch_flat_short_ids(source_type, source_input, max_shorts, proxy_url=proxy_url)
    if not video_ids:
        return []

    full_opts = _base_ydl_opts(proxy_url)
    full_opts["skip_download"] = True

    records: list[dict[str, Any]] = []
    with yt_dlp.YoutubeDL(full_opts) as ydl:
        for idx, vid in enumerate(video_ids, start=1):
            short_url = f"https://www.youtube.com/shorts/{vid}"
            logger.info("[%s %d/%d] Extracting metadata for %s", source_input, idx, len(video_ids), vid)
            try:
                info = ydl.extract_info(short_url, download=False)
            except Exception as exc:
                logger.warning("Failed to extract %s: %s", vid, exc)
                continue

            if not info:
                logger.warning("Empty metadata for %s, skipping.", vid)
                continue

            duration = info.get("duration")
            if source_type == "search" and isinstance(duration, (int, float)) and duration > MAX_SHORT_DURATION_SECONDS:
                logger.info("Skipping non-Short video %s (duration=%ss)", vid, duration)
                continue

            views = info.get("view_count")
            likes = info.get("like_count")
            upload_date, days_since = format_upload_date(info.get("upload_date"))
            views_per_day = (
                round(views / days_since, 2)
                if isinstance(views, (int, float)) and days_since
                else None
            )

            channel_name = info.get("channel") or info.get("uploader") or ""
            channel_handle = info.get("uploader_id") or ""
            if channel_handle and not channel_handle.startswith("@"):
                channel_handle = f"@{channel_handle}"

            hook_text: str | None = None
            if extract_hooks:
                hook_text = extract_hook_from_video_info(
                    ydl=ydl,
                    video_id=vid,
                    info=info,
                    hook_window_seconds=hook_window_seconds,
                    hook_languages=hook_languages,
                    proxy_url=proxy_url,
                )

            records.append(
                {
                    "videoId": vid,
                    "url": short_url,
                    "title": info.get("title") or "",
                    "channelName": channel_name,
                    "channelHandle": channel_handle,
                    "views": int(views) if isinstance(views, (int, float)) else None,
                    "likes": int(likes) if isinstance(likes, (int, float)) else None,
                    "durationSeconds": int(duration) if isinstance(duration, (int, float)) else None,
                    "uploadDate": upload_date,
                    "daysSinceUpload": days_since,
                    "viewsPerDay": views_per_day,
                    "channelMedianViews": None,
                    "breakoutMultiplier": None,
                    "isBreakout": False,
                    "openingHookText": hook_text,
                    "sourceType": source_type,
                    "sourceInput": source_input,
                }
            )
            # Polite delay between requests to reduce rate-limiting
            if idx < len(video_ids):
                time.sleep(0.5)

    # Compute channel/source median views and breakout multiplier
    valid_views = [r["views"] for r in records if isinstance(r["views"], int) and r["views"] >= 0]
    median_views = float(statistics.median(valid_views)) if valid_views else None

    for rec in records:
        rec["channelMedianViews"] = round(median_views, 2) if median_views is not None else None
        if median_views and median_views > 0 and isinstance(rec["views"], int):
            mult = round(rec["views"] / median_views, 2)
            rec["breakoutMultiplier"] = mult
            rec["isBreakout"] = mult >= breakout_threshold
        else:
            rec["breakoutMultiplier"] = None
            rec["isBreakout"] = False

    return records


def run_scraper(actor_input: dict[str, Any], proxy_url: str | None = None) -> list[dict[str, Any]]:
    """Run the scraper synchronously over all configured channels and search queries."""
    channel_urls: list[str] = [c.strip() for c in (actor_input.get("channelUrls") or []) if str(c).strip()]
    search_queries: list[str] = [q.strip() for q in (actor_input.get("searchQueries") or []) if str(q).strip()]
    max_shorts = max(1, min(int(actor_input.get("maxShortsPerSource", 15)), 100))
    extract_hooks = bool(actor_input.get("extractHooks", True))
    hook_window_seconds = max(5, min(int(actor_input.get("hookWindowSeconds", 15)), 60))
    hook_languages = actor_input.get("hookLanguages") or DEFAULT_HOOK_LANGUAGES
    breakout_threshold = float(actor_input.get("breakoutThreshold", 2.0))

    if not channel_urls and not search_queries:
        logger.warning("No channelUrls or searchQueries provided; nothing to scrape.")
        return []

    all_records: list[dict[str, Any]] = []
    seen_video_ids: set[str] = set()

    sources: list[tuple[str, str]] = [("channel", ch) for ch in channel_urls] + [
        ("search", q) for q in search_queries
    ]

    for source_type, source_input in sources:
        recs = scrape_source(
            source_type=source_type,
            source_input=source_input,
            max_shorts=max_shorts,
            extract_hooks=extract_hooks,
            hook_window_seconds=hook_window_seconds,
            hook_languages=hook_languages,
            breakout_threshold=breakout_threshold,
            proxy_url=proxy_url,
        )
        for rec in recs:
            if rec["videoId"] not in seen_video_ids:
                seen_video_ids.add(rec["videoId"])
                all_records.append(rec)

    # Sort breakouts first, then by views descending
    all_records.sort(
        key=lambda r: (
            1 if r.get("isBreakout") else 0,
            r.get("breakoutMultiplier") or 0.0,
            r.get("views") or 0,
        ),
        reverse=True,
    )
    return all_records


async def run_apify_actor() -> None:
    """Entrypoint when running via Apify SDK (Platform or APIFY_LOCAL_STORAGE_DIR)."""
    async with Actor:
        actor_input = await Actor.get_input() or {}
        Actor.log.info("Starting YouTube Shorts Hook & Breakout Video Scraper...")

        proxy_url: str | None = None
        proxy_input = actor_input.get("proxyConfiguration")
        if proxy_input and proxy_input.get("useApifyProxy"):
            try:
                proxy_config = await Actor.create_proxy_configuration(actor_proxy_input=proxy_input)
                if proxy_config:
                    proxy_url = await proxy_config.new_url()
                    Actor.log.info("Apify Proxy enabled for scraping.")
            except Exception as exc:
                Actor.log.warning(f"Could not initialize Apify Proxy, proceeding direct: {exc}")

        records = await asyncio.to_thread(run_scraper, actor_input, proxy_url)

        if records:
            await Actor.push_data(records)
            # Support Pay-Per-Event (PPE) monetization cleanly if enabled on Apify Store
            try:
                await Actor.charge(event_name="short-scraped", count=len(records))
            except Exception as exc:
                Actor.log.debug(f"PPE charge skipped (not configured or local run): {exc}")

        breakout_count = sum(1 for r in records if r.get("isBreakout"))
        hooks_count = sum(1 for r in records if r.get("openingHookText"))
        Actor.log.info(
            f"Finished! Scraped {len(records)} Shorts "
            f"({breakout_count} breakouts, {hooks_count} hooks extracted)."
        )


async def main() -> None:
    parser = argparse.ArgumentParser(description="YouTube Shorts Hook & Breakout Video Scraper")
    parser.add_argument(
        "--local-input",
        type=str,
        default=None,
        help="Path to a local JSON input file for standalone CLI runs (bypasses Apify runtime).",
    )
    parser.add_argument(
        "--local-output",
        type=str,
        default="output.json",
        help="Path to save JSON output when using --local-input.",
    )
    args, _ = parser.parse_known_args()

    if args.local_input:
        input_path = Path(args.local_input)
        actor_input = json.loads(input_path.read_text(encoding="utf-8"))
        proxy_url = os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
        records = run_scraper(actor_input, proxy_url=proxy_url)
        output_path = Path(args.local_output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info("Saved %d Shorts records to %s", len(records), output_path)
    else:
        await run_apify_actor()


if __name__ == "__main__":
    asyncio.run(main())
