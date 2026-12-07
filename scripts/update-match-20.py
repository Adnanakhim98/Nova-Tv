#!/usr/bin/env python3
"""Universal JSON/M3U match-stream updater for SPORTYNOVA.

Reads the target match name from data/matches/match-20.json -> match.name.
Supports JSON objects/arrays with common match title and stream field names,
plus M3U/M3U8 playlist text. Only updates stream metadata when an unambiguous
team-pair match is found. Does not copy DRM keys/license credentials.
"""
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
JSON_PATH = Path(os.environ.get("MATCH_JSON_PATH", ROOT / "data" / "matches" / "match-20.json"))
SOURCE_URL = os.environ.get(
    "SPORTS_SOURCE_URL",
    "https://raw.githubusercontent.com/sportlive18/NNN/refs/heads/main/sports.json",
)


def fetch_text(url):
    req = Request(url, headers={"User-Agent": "SPORTYNOVA-Universal-Match-Updater/1.0"})
    with urlopen(req, timeout=45) as response:
        return response.read().decode("utf-8-sig", errors="replace")


def norm(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def team_pair(name):
    # The separator is intentionally flexible: vs, v, - and vs.
    parts = re.split(r"\s+(?:vs?\.?|[-–—])\s+", str(name or ""), maxsplit=1, flags=re.I)
    if len(parts) == 2:
        return norm(parts[0]), norm(parts[1])
    return (), ()


def title_matches(wanted, candidate):
    a, b = team_pair(wanted)
    c, d = team_pair(candidate)
    if a and b and c and d:
        return (a == c and b == d) or (a == d and b == c)
    # Fallback for titles with unusual separators: require both team tokens.
    wanted_tokens = [norm(x) for x in re.split(r"\s+(?:vs?\.?|[-–—])\s+", wanted, flags=re.I)]
    candidate_norm = norm(candidate)
    return len(wanted_tokens) == 2 and all(t and t in candidate_norm for t in wanted_tokens)


def stream_from_object(item):
    if not isinstance(item, dict):
        return None
    url = item.get("url") or item.get("src") or item.get("link") or item.get("stream_url")
    if not isinstance(url, str) or not url.strip():
        return None
    name = item.get("name") or item.get("title") or item.get("label") or "Stream"
    stream_type = item.get("type") or item.get("format") or ""
    result = {"name": str(name).strip(), "url": url.strip(), "show": "yes"}
    if stream_type:
        result["type"] = str(stream_type).upper()
    # Keep a supplied player-ready URL if present; never copy DRM key material.
    formatted = item.get("formatted_url") or item.get("playback_url")
    if isinstance(formatted, str) and formatted.strip() and "drmlicense=" not in formatted.lower():
        result["formatted_url"] = formatted.strip()
    if item.get("key") or item.get("drm") or item.get("license"):
        result["drmRequired"] = True
    return result


def collect_json_matches(data, wanted, found):
    if isinstance(data, dict):
        title = (data.get("title") or data.get("match") or data.get("name")
                 or data.get("event") or data.get("fixture"))
        # Some feeds put a match object under "match".
        if isinstance(title, dict):
            title = title.get("title") or title.get("name")
        if isinstance(title, str) and title_matches(wanted, title):
            streams = data.get("streams") or data.get("sources") or data.get("links") or []
            if isinstance(streams, dict):
                streams = list(streams.values())
            if isinstance(streams, list):
                for item in streams:
                    entry = stream_from_object(item)
                    if entry:
                        found.append(entry)
            # Also support a single direct stream on the match object.
            direct = stream_from_object(data)
            if direct:
                found.append(direct)
        for value in data.values():
            if isinstance(value, (dict, list)):
                collect_json_matches(value, wanted, found)
    elif isinstance(data, list):
        for value in data:
            collect_json_matches(value, wanted, found)


def parse_m3u(text, wanted):
    entries, current = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            current = line.rsplit(",", 1)[-1].strip()
        elif line.startswith("#"):
            # Ignore DRM/license tags: this updater only collects stream URLs.
            continue
        elif current:
            if title_matches(wanted, current):
                entries.append({"name": current, "url": line, "show": "yes"})
            current = None
    return entries


def unique_streams(streams):
    unique, seen = [], set()
    for stream in streams:
        url = stream.get("url", "").strip()
        if url and url not in seen:
            seen.add(url)
            unique.append(stream)
    return unique


def main():
    if not JSON_PATH.exists():
        raise SystemExit(f"Missing match JSON: {JSON_PATH}")
    original = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    match = original.get("match")
    if not isinstance(match, dict) or not match.get("name"):
        raise SystemExit('Target JSON must contain {"match": {"name": "Team A vs Team B"}}')

    wanted = str(match["name"]).strip()
    source_text = fetch_text(SOURCE_URL)
    streams = []
    try:
        source_data = json.loads(source_text)
        collect_json_matches(source_data, wanted, streams)
        source_format = "JSON"
    except json.JSONDecodeError:
        streams = parse_m3u(source_text, wanted)
        source_format = "M3U/M3U8"

    streams = unique_streams(streams)
    if not streams:
        print(f"NOT FOUND: no stream entries matched {wanted!r} in {source_format}; JSON unchanged.")
        return 2

    match["streams"] = streams
    match["url"] = streams[0]["url"]
    match.pop("drm", None)  # Do not propagate source license keys.
    match["autoLinkStatus"] = "UPDATED"
    match["autoLinkSourceFormat"] = source_format
    match["autoLinkCount"] = len(streams)
    JSON_PATH.write_text(json.dumps(original, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"UPDATED: {len(streams)} stream URL(s) for {wanted!r} from {source_format}.")
    if any(s.get("drmRequired") for s in streams):
        print("NOTE: Some source entries are DRM-protected; license keys were not copied.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
