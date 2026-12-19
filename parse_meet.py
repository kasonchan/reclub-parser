#!/usr/bin/env python3
# Copyright 2026 kasonchan
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Parse a Reclub meet page into one CSV per game session.

Each confirmed player is written on their own row. A plain amount on the
page is the session total, split across confirmed players. A "Per Player"
amount is copied into Shared fee, and Total amount is that fee times the
confirmed count.

Usage:
    python3 parse_meet.py https://reclub.co/m/5REP8G
    python3 parse_meet.py URL [URL ...] --output-dir output
    python3 parse_meet.py --from-csv games.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.request
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

# Players with this participant status are on the confirmed list.
CONFIRMED_STATUS = 1

# MeetParticipantType.PlusOne: the guest name is on the row, and referenceId
# is the Reclub account that brought them.
PARTICIPANT_PLUS_ONE = 3

# Reclub MeetFeeType. Per Player shows "Per Player" plus the amount.
# TotalAutoSplit shows only the session total, such as €150.00.
FEE_PER_PLAYER = 2

DAY_NAMES = {
    0: "Mon",
    1: "Tues",
    2: "Wed",
    3: "Thurs",
    4: "Fri",
    5: "Sat",
    6: "Sun",
}

CSV_HEADER = [
    "Day",
    "Date",
    "Time",
    "Location",
    "Type",
    "Total amount",
    "Confirmed players",
    "Shared fee",
    "Player",
    "Player URL",
    "Game URL",
]

NUXT_DATA_RE = re.compile(
    r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
MEET_URL_RE = re.compile(
    r"https?://(?:www\.)?reclub\.co/m/([A-Za-z0-9]+)",
    re.IGNORECASE,
)
TYPE_RE = re.compile(r"\b(Fun Sesh|Training|Friendly match)\b", re.IGNORECASE)
# Require a meridiem, or an explicit HH:MM range, so a date like 2026-12-17 is not a time.
TIME_RE = re.compile(
    r"(?<!\d)(\d{1,2}(?::\d{2})?\s*(?:[ap]m)?\s*[-–—]\s*\d{1,2}(?::\d{2})?\s*[ap]m)"
    r"|(?<!\d)(\d{1,2}:\d{2}\s*[-–—]\s*\d{1,2}:\d{2})",
    re.IGNORECASE,
)
TITLE_LOCATION_RE = re.compile(r"@\s*(.+)$")

NUXT_WRAPPERS = {"Reactive", "ShallowReactive", "Ref"}
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def fetch_html(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def load_html(source: str) -> tuple[str, str]:
    """Return (html, page_url) for a meet URL or a saved HTML file."""
    if source.startswith("http://") or source.startswith("https://"):
        return fetch_html(source), source
    path = Path(source)
    return path.read_text(encoding="utf-8"), ""


def extract_nuxt_payload(html: str) -> list:
    match = NUXT_DATA_RE.search(html)
    if not match:
        raise ValueError("Page has no Reclub session data (__NUXT_DATA__).")
    return json.loads(match.group(1))


def hydrate_nuxt(values: list):
    """Resolve a Nuxt devalue payload into plain Python objects."""
    memo: dict[int, object] = {}

    def hydrate(index: int):
        if index in memo:
            return memo[index]
        # Nuxt uses negative indexes for empty error slots and other sentinels.
        if index < 0:
            return None
        if index >= len(values):
            raise ValueError(f"Invalid Nuxt payload index {index}")

        value = values[index]
        if value is None or isinstance(value, (str, float, bool)):
            memo[index] = value
            return value
        if isinstance(value, int):
            memo[index] = value
            return value

        if isinstance(value, list):
            if value and isinstance(value[0], str):
                tag = value[0]
                if tag in NUXT_WRAPPERS and len(value) >= 2 and isinstance(value[1], int):
                    resolved = hydrate(value[1])
                    memo[index] = resolved
                    return resolved
                if tag in {"EmptyRef", "EmptyShallowRef"}:
                    memo[index] = None
                    return None
                if tag == "Set":
                    memo[index] = []
                    return []
            items: list = []
            memo[index] = items
            for item in value:
                if isinstance(item, int) and not isinstance(item, bool):
                    items.append(hydrate(item))
                else:
                    items.append(item)
            return items

        if isinstance(value, dict):
            obj: dict = {}
            memo[index] = obj
            for key, item in value.items():
                if isinstance(item, int) and not isinstance(item, bool):
                    obj[key] = hydrate(item)
                else:
                    obj[key] = item
            return obj

        memo[index] = value
        return value

    return hydrate(0)


def find_meet_bundle(payload: dict) -> dict:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ValueError("Reclub payload did not include session data.")
    for value in data.values():
        if isinstance(value, dict) and isinstance(value.get("meet"), dict):
            return value
    raise ValueError("Reclub payload did not include a game session.")


def canonical_type(title: str) -> str:
    match = TYPE_RE.search(title or "")
    if not match:
        return "Fun Sesh"
    found = match.group(1).lower()
    if found == "training":
        return "Training"
    if found == "friendly match":
        return "Friendly match"
    return "Fun Sesh"


def parse_time(title: str, start: datetime, end: datetime) -> str:
    match = TIME_RE.search(title or "")
    if match:
        token = match.group(1) or match.group(2)
        return re.sub(r"\s+", "", token.lower())
    return format_time_range(start, end)


def format_time_range(start: datetime, end: datetime) -> str:
    def clock(moment: datetime) -> tuple[str, str]:
        suffix = "am" if moment.hour < 12 else "pm"
        hour = moment.hour % 12 or 12
        if moment.minute:
            return f"{hour}:{moment.minute:02d}", suffix
        return str(hour), suffix

    start_clock, start_suffix = clock(start)
    end_clock, end_suffix = clock(end)
    if start_suffix == end_suffix:
        return f"{start_clock}-{end_clock}{end_suffix}"
    return f"{start_clock}{start_suffix}-{end_clock}{end_suffix}"


def parse_location(meet: dict, title: str) -> str:
    venue = meet.get("venue")
    if isinstance(venue, dict):
        name = venue.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    match = TITLE_LOCATION_RE.search(title or "")
    if match:
        return match.group(1).strip()
    return ""


def session_timezone(meet: dict) -> ZoneInfo:
    venue = meet.get("venue") if isinstance(meet.get("venue"), dict) else {}
    location = venue.get("location") if isinstance(venue.get("location"), dict) else {}
    name = location.get("timezone") or "UTC"
    try:
        return ZoneInfo(str(name))
    except Exception:
        return ZoneInfo("UTC")


def player_profile_url(user: dict) -> str:
    username = str(user.get("username") or "").strip()
    if not username:
        return ""
    return f"https://reclub.co/players/@{username}"


def lookup_user(users: dict, user_id: object) -> dict:
    if user_id is None:
        return {}
    user = users.get(str(user_id)) or users.get(user_id) or {}
    return user if isinstance(user, dict) else {}


def confirmed_players(bundle: dict) -> list[dict]:
    meet = bundle["meet"]
    users = bundle.get("usersMap") if isinstance(bundle.get("usersMap"), dict) else {}
    players: list[dict] = []
    participants = meet.get("participants") or []
    for participant in participants:
        if not isinstance(participant, dict):
            continue
        if participant.get("status") != CONFIRMED_STATUS:
            continue
        user = lookup_user(users, participant.get("referenceId"))
        external = participant.get("externalReference")
        if not isinstance(external, dict):
            external = {}
        if participant.get("referenceType") == PARTICIPANT_PLUS_ONE:
            guest = str(external.get("name") or "").strip()
            host = str(user.get("name") or user.get("username") or "").strip()
            if guest and host:
                name = f"{guest} ({host} +1)"
            else:
                name = guest or host
            players.append({"name": name, "url": player_profile_url(user)})
            continue
        # Guests have a display name and no Reclub username, so they have no profile URL.
        url = player_profile_url(user)
        if url:
            name = (user.get("name") or user.get("username") or "").strip()
        else:
            name = str(external.get("name") or user.get("name") or user.get("username") or "").strip()
        players.append({"name": name, "url": url})
    players.sort(key=lambda player: player["name"].casefold())
    return players


def format_amount(total: object) -> str:
    if total is None:
        return ""
    amount = Decimal(str(total)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{amount:.2f}"


def shared_fee(total: object, player_count: int) -> str:
    if player_count <= 0 or total is None:
        return ""
    amount = Decimal(str(total))
    share = (amount / Decimal(player_count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{share:.2f}"


def fee_columns(fee_amount: object, fee_type: object, confirmed_count: int) -> tuple[str, str]:
    """Return (total amount, shared fee) for how the page displays the fee."""
    if fee_type == FEE_PER_PLAYER:
        shared = format_amount(fee_amount)
        if fee_amount is None:
            return "", shared
        total = Decimal(str(fee_amount)) * Decimal(confirmed_count)
        return format_amount(total), shared

    return format_amount(fee_amount), shared_fee(fee_amount, confirmed_count)


def session_rows(bundle: dict, page_url: str) -> tuple[dict, list[dict]]:
    meet = bundle["meet"]
    title = str(meet.get("name") or "")
    tz = session_timezone(meet)
    start = datetime.fromtimestamp(int(meet["startDatetime"]), tz)
    end_raw = meet.get("endDatetime")
    if end_raw:
        end = datetime.fromtimestamp(int(end_raw), tz)
    else:
        end = start

    code = str(meet.get("referenceCode") or "")
    url_match = MEET_URL_RE.search(page_url or "")
    if not code and url_match:
        code = url_match.group(1)
    # Keep the input URL, including a private-meet ?at= token.
    if page_url.startswith("http://") or page_url.startswith("https://"):
        url = page_url
    elif code:
        url = f"https://reclub.co/m/{code}"
    else:
        url = page_url

    players = confirmed_players(bundle)
    confirmed_count = len(players)
    total_amount, shared = fee_columns(meet.get("feeAmount"), meet.get("feeType"), confirmed_count)
    session = {
        "code": code or "session",
        "day": DAY_NAMES[start.weekday()],
        "date": start.strftime("%Y-%m-%d"),
        "time": parse_time(title, start, end),
        "location": parse_location(meet, title),
        "type": canonical_type(title),
        "total_amount": total_amount,
        "confirmed_players": confirmed_count,
        "shared_fee": shared,
        "url": url,
        "players": players,
        "total": meet.get("feeAmount"),
        "currency": meet.get("feeCurrency") or "",
    }
    rows = [
        {
            "Day": session["day"],
            "Date": session["date"],
            "Time": session["time"],
            "Location": session["location"],
            "Type": session["type"],
            "Total amount": session["total_amount"],
            "Confirmed players": session["confirmed_players"],
            "Shared fee": session["shared_fee"],
            "Player": player["name"],
            "Player URL": player["url"],
            "Game URL": session["url"],
        }
        for player in players
    ]
    return session, rows


def output_path(output_dir: Path, session: dict) -> Path:
    kind = (session["type"] or "session").lower().replace(" ", "-")
    filename = f"{session['date']}_{kind}_{session['code']}.csv"
    return output_dir / filename


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_HEADER)
        writer.writeheader()
        writer.writerows(rows)


def parse_source(source: str) -> tuple[dict, list[dict]]:
    html, page_url = load_html(source)
    payload = hydrate_nuxt(extract_nuxt_payload(html))
    bundle = find_meet_bundle(payload)
    return session_rows(bundle, page_url or source)


def read_game_urls(csv_path: Path) -> list[str]:
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "Game URL" not in reader.fieldnames:
            raise ValueError(f"{csv_path} has no Game URL column.")
        urls: list[str] = []
        seen: set[str] = set()
        for row in reader:
            url = (row.get("Game URL") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            urls.append(url)
    if not urls:
        raise ValueError(f"{csv_path} has no Game URL values.")
    return urls


def unique_sources(sources: list[str]) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if source in seen:
            continue
        seen.add(source)
        unique.append(source)
    return unique


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse Reclub game sessions into CSV files.")
    parser.add_argument(
        "sources",
        nargs="*",
        help="Meet page URL(s), or a path to saved HTML. Defaults to https://reclub.co/m/5REP8G.",
    )
    parser.add_argument(
        "--from-csv",
        metavar="CSV",
        help="Read Game URL values from a CSV file and parse each meet.",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        default="output",
        help="Directory for the CSV files (default: output).",
    )
    args = parser.parse_args(argv)
    output_dir = Path(args.output_dir)

    sources = list(args.sources)
    if args.from_csv:
        try:
            sources.extend(read_game_urls(Path(args.from_csv)))
        except Exception as exc:
            print(f"Failed to read {args.from_csv}: {exc}", file=sys.stderr)
            return 1
    elif not sources:
        sources = ["https://reclub.co/m/5REP8G"]
    sources = unique_sources(sources)

    exit_code = 0
    for source in sources:
        try:
            session, rows = parse_source(source)
        except Exception as exc:
            print(f"Failed to parse {source}: {exc}", file=sys.stderr)
            exit_code = 1
            continue
        path = output_path(output_dir, session)
        write_csv(path, rows)
        currency = session["currency"]
        print(
            f"{path}: {session['date']} {session['time']} {session['type']} "
            f"at {session['location']} — {len(rows)} players, "
            f"{session['total_amount']} {currency} total, "
            f"{session['shared_fee']} shared"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
