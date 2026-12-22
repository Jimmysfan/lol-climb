#!/usr/bin/env python3
"""League of Legends climbing tournament tracker (Phase 1: core engine)."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta, timezone, tzinfo
import http.client
import json
import math
import os
import re
import statistics
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


TIER_BASE: dict[str, int] = {
    "IRON": 0,
    "BRONZE": 400,
    "SILVER": 800,
    "GOLD": 1200,
    "PLATINUM": 1600,
    "EMERALD": 2000,
    "DIAMOND": 2400,
}

DIVISION_OFFSET: dict[str, int] = {
    "IV": 0,
    "III": 100,
    "II": 200,
    "I": 300,
}

APEX_TIERS: set[str] = {"MASTER", "GRANDMASTER", "CHALLENGER"}
APEX_BASE: int = 2800

DEFAULT_USER_AGENT = "lol-climb-tracker/1.0"
FINALIZE_DEADLINE_HOURS = 12

DEFAULT_CARRY_WEIGHTS: dict[str, dict[str, int]] = {
    "TOP": {"kda": 32, "kp": 28, "dmg": 18, "gold": 12, "cs": 4, "vis": 2, "obj": 4, "util": 0},
    "JUNGLE": {"kda": 32, "kp": 28, "dmg": 12, "gold": 12, "cs": 2, "vis": 3, "obj": 11, "util": 0},
    "MIDDLE": {"kda": 32, "kp": 28, "dmg": 20, "gold": 12, "cs": 3, "vis": 2, "obj": 3, "util": 0},
    "BOTTOM": {"kda": 32, "kp": 28, "dmg": 19, "gold": 13, "cs": 3, "vis": 1, "obj": 4, "util": 0},
    "UTILITY": {"kda": 34, "kp": 34, "dmg": 6, "gold": 6, "cs": 0, "vis": 12, "obj": 0, "util": 8},
}
DEFAULT_CARRY_ROLE_SHARES: dict[str, dict[str, float]] = {
    "dmg": {"TOP": 0.22, "JUNGLE": 0.19, "MIDDLE": 0.24, "BOTTOM": 0.25, "UTILITY": 0.10},
    "gold": {"TOP": 0.21, "JUNGLE": 0.21, "MIDDLE": 0.21, "BOTTOM": 0.23, "UTILITY": 0.14},
    "cs": {"TOP": 0.25, "JUNGLE": 0.23, "MIDDLE": 0.24, "BOTTOM": 0.25, "UTILITY": 0.03},
    "vis": {"TOP": 0.14, "JUNGLE": 0.16, "MIDDLE": 0.14, "BOTTOM": 0.13, "UTILITY": 0.43},
    "obj": {"TOP": 0.22, "JUNGLE": 0.38, "MIDDLE": 0.14, "BOTTOM": 0.20, "UTILITY": 0.06},
    "util": {"TOP": 0.20, "JUNGLE": 0.20, "MIDDLE": 0.12, "BOTTOM": 0.10, "UTILITY": 0.38},
}
DEFAULT_CARRY_ROLE_VPM: dict[str, float] = {
    "TOP": 0.75,
    "JUNGLE": 0.80,
    "MIDDLE": 0.70,
    "BOTTOM": 0.65,
    "UTILITY": 2.00,
}
DEFAULT_CARRY_SCALES: dict[str, float] = {
    "dmg": 0.55,
    "gold": 0.28,
    "cs": 0.30,
    "vis": 0.55,
    "obj": 0.85,
    "util": 0.65,
}
DEFAULT_CARRY_SPREAD = 1.55
DEFAULT_CARRY_CENTER_STRENGTH = 0.90
DEFAULT_GAME_DURATION_SEC = 1800.0
DEFAULT_UTILITY_CC_WEIGHT = 200.0
DEFAULT_UTILITY_MIT_WEIGHT = 0.25
DEFAULT_CARRY_ROLE = "MIDDLE"
DEFAULT_PERFORMANCE_LP_PER_POINT = 120.0
DEFAULT_PERFORMANCE_GM_LP = 500
DEFAULT_PERFORMANCE_CHALL_LP = 800
DEFAULT_PERFORMANCE_MIN_RANKED = 4
MAX_LOBBY_LOOKUPS_PER_RUN = 8
SITE_RECENT_GAMES = 10  # Games per player in site/data.json; site/games.json has the rest
# Saved in state.json for scoring, but neither the site nor discord_posts.py reads them per game
STATE_ONLY_GAME_KEYS = frozenset(
    {"cs", "gold_earned", "damage_to_champions", "vision_score", "primary_style", "champ_level"}
)
MAX_LOBBY_RETRY_ATTEMPTS = 3
CARRY_STAT_META: tuple[tuple[str, str], ...] = (
    ("kda", "KDA"),
    ("kp", "Kill participation"),
    ("dmg", "Damage"),
    ("gold", "Gold"),
    ("cs", "CS"),
    ("vis", "Vision"),
    ("obj", "Objectives"),
    ("util", "Utility"),
)


class RiotAuthError(Exception):
    """Raised when the Riot API key is missing, invalid, or expired (401/403)."""


class RiotAPIError(Exception):
    """Raised on non-auth Riot API errors (e.g. 404, 5xx, network failure)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RiotTransientNetworkError(RiotAPIError):
    """Raised on transient dropped connections, timeouts, or socket resets."""


class _USCentralOrSimilarTZ(tzinfo):
    """Stdlib-only US timezone fallback when system/pip tzdata is unavailable."""

    def __init__(self, name: str, std_hours: int, std_abbr: str, dst_abbr: str) -> None:
        self._name = name
        self._std_offset = timedelta(hours=std_hours)
        self._dst_offset = timedelta(hours=std_hours + 1)
        self._std_abbr = std_abbr
        self._dst_abbr = dst_abbr

    @staticmethod
    def _nth_sunday(year: int, month: int, n: int) -> date:
        first = date(year, month, 1)
        days_until_sunday = (6 - first.weekday()) % 7
        return first + timedelta(days=days_until_sunday + 7 * (n - 1))

    def _dst_bounds(self, year: int) -> tuple[datetime, datetime]:
        # US DST since 2007: 2nd Sunday in March 02:00 -> 1st Sunday in November 02:00
        start_date = self._nth_sunday(year, 3, 2)
        end_date = self._nth_sunday(year, 11, 1)
        return (
            datetime.combine(start_date, dt_time(2, 0)),
            datetime.combine(end_date, dt_time(2, 0)),
        )

    def _is_dst(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        naive = dt.replace(tzinfo=None)
        start_dt, end_dt = self._dst_bounds(naive.year)
        return start_dt <= naive < end_dt

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return self._dst_offset if self._is_dst(dt) else self._std_offset

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1) if self._is_dst(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return self._dst_abbr if self._is_dst(dt) else self._std_abbr

    def __repr__(self) -> str:
        return f"_USCentralOrSimilarTZ({self._name!r})"


_US_TZ_FALLBACKS: dict[str, tuple[int, str, str]] = {
    "America/Chicago": (-6, "CST", "CDT"),
    "America/New_York": (-5, "EST", "EDT"),
    "America/Denver": (-7, "MST", "MDT"),
    "America/Los_Angeles": (-8, "PST", "PDT"),
}


def get_timezone(tz_name: str) -> tzinfo:
    """Return ZoneInfo(tz_name) or a stdlib fallback if tzdata is missing."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name == "UTC":
            return timezone.utc
        if tz_name in _US_TZ_FALLBACKS:
            std_hours, std_abbr, dst_abbr = _US_TZ_FALLBACKS[tz_name]
            return _USCentralOrSimilarTZ(tz_name, std_hours, std_abbr, dst_abbr)
        raise


def parse_config_datetime(value: str, tz: tzinfo, is_end: bool = False) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' (or ISO) into an aware datetime in tz."""
    text = value.strip()
    has_seconds = bool(re.search(r":\d{2}:\d{2}", text))
    dt = datetime.fromisoformat(text)
    if is_end and not has_seconds:
        dt = dt.replace(second=59)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def parse_riot_id(riot_id: str) -> tuple[str, str]:
    """Split 'GameName#Tag' into (game_name, tag_line)."""
    if "#" not in riot_id:
        raise ValueError(f"Invalid Riot ID (missing '#'): {riot_id!r}")
    name, tag = riot_id.split("#", 1)
    name = name.strip()
    tag = tag.strip()
    if not name or not tag:
        raise ValueError(f"Invalid Riot ID (empty name or tag): {riot_id!r}")
    return name, tag


def canonical_player_key(riot_id: str) -> str:
    """Canonical lowercase key for a Riot ID."""
    name, tag = parse_riot_id(riot_id)
    return f"{name.lower()}#{tag.lower()}"


def safe_player_key(riot_id: Any) -> str:
    """Return canonical key, or a safe fallback key if riot_id is malformed."""
    if isinstance(riot_id, str):
        try:
            return canonical_player_key(riot_id)
        except ValueError:
            pass
    return f"invalid:{str(riot_id).strip().lower()}"


def rank_to_score(tier: str | None, division: str | None, lp: int) -> int | None:
    """Convert tier/division/LP into a single comparable integer score."""
    if not tier:
        return None
    tier_upper = tier.upper()
    if tier_upper in APEX_TIERS:
        return APEX_BASE + int(lp)
    if tier_upper not in TIER_BASE:
        raise ValueError(f"Unknown rank tier: {tier!r}")
    div_upper = (division or "IV").upper()
    if div_upper not in DIVISION_OFFSET:
        raise ValueError(f"Unknown rank division: {division!r}")
    return TIER_BASE[tier_upper] + DIVISION_OFFSET[div_upper] + int(lp)


def format_rank(tier: str | None, division: str | None, lp: int | None) -> str:
    """Format rank for display, e.g. 'Gold II 45 LP' or 'Master 120 LP'."""
    if not tier:
        return "Unranked"
    tier_upper = tier.upper()
    lp_val = 0 if lp is None else int(lp)
    if tier_upper in APEX_TIERS:
        return f"{tier_upper.title()} {lp_val} LP"
    div_upper = (division or "").upper()
    if div_upper:
        return f"{tier_upper.title()} {div_upper} {lp_val} LP"
    return f"{tier_upper.title()} {lp_val} LP"


def parse_manual_start_rank(raw: Any) -> dict[str, Any] | None:
    """Parse manual start_rank from config (dict or string) into normalized dict."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        tier = str(raw["tier"]).upper()
        division = None if tier in APEX_TIERS else str(raw.get("division", "IV")).upper()
        lp = int(raw.get("lp", 0))
    elif isinstance(raw, str):
        tokens = raw.strip().split()
        if not tokens:
            return None
        if tokens[-1].upper() == "LP":
            tokens = tokens[:-1]
        tier = tokens[0].upper()
        if tier in APEX_TIERS:
            division = None
            lp = int(tokens[1]) if len(tokens) > 1 else 0
        else:
            if len(tokens) < 2:
                raise ValueError(f"Invalid manual start_rank string: {raw!r}")
            division = tokens[1].upper()
            lp = int(tokens[2]) if len(tokens) > 2 else 0
    else:
        raise ValueError(f"Unsupported start_rank type: {type(raw).__name__}")

    score = rank_to_score(tier, division, lp)
    return {
        "tier": tier,
        "division": division,
        "lp": lp,
        "score": score,
        "display": format_rank(tier, division, lp),
    }


def normalize_ddragon_champion(champion_name: str) -> str:
    """Normalize match championName for Data Dragon URLs."""
    if champion_name == "FiddleSticks":
        return "Fiddlesticks"
    return champion_name


class RateLimiter:
    """Sliding-window rate limiter kept below Riot's 20/s and 100/2m limits."""

    def __init__(
        self,
        short_limit: int = 18,
        short_window: float = 1.0,
        long_limit: int = 95,
        long_window: float = 120.0,
        monotonic_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.short_limit = short_limit
        self.short_window = short_window
        self.long_limit = long_limit
        self.long_window = long_window
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self._short_calls: deque[float] = deque()
        self._long_calls: deque[float] = deque()

    def wait_if_needed(self) -> None:
        while True:
            now = self._monotonic()
            while self._short_calls and now - self._short_calls[0] >= self.short_window:
                self._short_calls.popleft()
            while self._long_calls and now - self._long_calls[0] >= self.long_window:
                self._long_calls.popleft()

            wait_for = 0.0
            if len(self._short_calls) >= self.short_limit:
                wait_for = max(wait_for, self.short_window - (now - self._short_calls[0]) + 0.01)
            if len(self._long_calls) >= self.long_limit:
                wait_for = max(wait_for, self.long_window - (now - self._long_calls[0]) + 0.01)

            if wait_for > 0:
                self._sleep(wait_for)
                continue

            now = self._monotonic()
            self._short_calls.append(now)
            self._long_calls.append(now)
            return


HttpGetFn = Callable[[str, dict[str, str]], tuple[int, dict[str, str], bytes]]


def default_http_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    """Perform an HTTP GET using urllib.request and return (status, headers, body)."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, resp.read()
    except urllib.error.HTTPError as exc:
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        body = exc.read() if exc.fp else b""
        return int(exc.code), resp_headers, body
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        ConnectionError,
        OSError,
    ) as exc:
        raise RiotTransientNetworkError(f"Connection error contacting Riot API: {exc}") from exc


class RiotAPIClient:
    """Thin Riot API client with rate limiting, Retry-After handling, and auth checks."""

    def __init__(
        self,
        api_key: str,
        platform: str,
        regional_route: str,
        http_get: HttpGetFn | None = None,
        rate_limiter: RateLimiter | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise RiotAuthError("RIOT_API_KEY is not set. Set RIOT_API_KEY and re-run.")
        self._api_key = api_key
        self.platform = platform
        self.regional_route = regional_route
        self._http_get = http_get or default_http_get
        self._rate_limiter = rate_limiter or RateLimiter(sleep_fn=sleep_fn)
        self._sleep = sleep_fn

    def _get_json(self, url: str, allow_retries: bool = True) -> Any:
        headers = {
            "X-Riot-Token": self._api_key,
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json",
        }
        max_429_retries = 5 if allow_retries else 0
        max_5xx_retries = 2 if allow_retries else 0
        max_network_retries = 2 if allow_retries else 0
        retries_429 = 0
        retries_5xx = 0
        retries_network = 0

        while True:
            self._rate_limiter.wait_if_needed()
            try:
                status, resp_headers, body = self._http_get(url, headers)
            except (
                RiotTransientNetworkError,
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                ConnectionError,
                OSError,
            ) as exc:
                retries_network += 1
                if retries_network <= max_network_retries:
                    self._sleep(1.0)
                    continue
                raise RiotAPIError(f"Connection error contacting Riot API: {exc}") from exc

            if status in (401, 403):
                raise RiotAuthError(
                    f"Riot API key is invalid or expired (HTTP {status}). "
                    "Replace RIOT_API_KEY and re-run."
                )

            if status == 429:
                retries_429 += 1
                if retries_429 > max_429_retries:
                    raise RiotAPIError("Exceeded max retries after HTTP 429 rate limit", status_code=429)
                lowered = {k.lower(): v for k, v in resp_headers.items()}
                raw_retry = lowered.get("retry-after", "2")
                try:
                    delay = max(0.0, float(raw_retry))
                except ValueError:
                    delay = 2.0
                self._sleep(delay)
                continue

            if status in (500, 502, 503, 504):
                retries_5xx += 1
                if retries_5xx > max_5xx_retries:
                    raise RiotAPIError(f"Riot API server error (HTTP {status})", status_code=status)
                self._sleep(1.0)
                continue

            if status >= 400:
                raise RiotAPIError(f"Riot API request failed (HTTP {status})", status_code=status)

            try:
                return json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RiotAPIError("Invalid JSON response from Riot API") from exc

    def get_account_by_riot_id(self, game_name: str, tag_line: str) -> dict[str, Any]:
        encoded_name = urllib.parse.quote(game_name, safe="")
        encoded_tag = urllib.parse.quote(tag_line, safe="")
        url = (
            f"https://{self.regional_route}.api.riotgames.com"
            f"/riot/account/v1/accounts/by-riot-id/{encoded_name}/{encoded_tag}"
        )
        return self._get_json(url)

    def get_solo_rank_by_puuid(self, puuid: str, queue_type: str) -> dict[str, Any] | None:
        encoded_puuid = urllib.parse.quote(puuid, safe="")
        url = (
            f"https://{self.platform}.api.riotgames.com"
            f"/lol/league/v4/entries/by-puuid/{encoded_puuid}"
        )
        entries = self._get_json(url)
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if isinstance(entry, dict) and entry.get("queueType") == queue_type:
                return entry
        return None

    def get_summoner_by_puuid(self, puuid: str) -> dict[str, Any]:
        encoded_puuid = urllib.parse.quote(puuid, safe="")
        url = (
            f"https://{self.platform}.api.riotgames.com"
            f"/lol/summoner/v4/summoners/by-puuid/{encoded_puuid}"
        )
        return self._get_json(url)

    def get_match_ids(
        self,
        puuid: str,
        queue_id: int,
        start_time: int,
        end_time: int,
    ) -> list[str]:
        encoded_puuid = urllib.parse.quote(puuid, safe="")
        all_ids: list[str] = []
        offset = 0
        count = 100
        while True:
            url = (
                f"https://{self.regional_route}.api.riotgames.com"
                f"/lol/match/v5/matches/by-puuid/{encoded_puuid}/ids"
                f"?queue={queue_id}&startTime={start_time}&endTime={end_time}"
                f"&start={offset}&count={count}"
            )
            batch = self._get_json(url)
            if not isinstance(batch, list):
                break
            all_ids.extend(batch)
            if len(batch) < count:
                break
            offset += count
        return all_ids

    def get_match(self, match_id: str) -> dict[str, Any]:
        encoded_match = urllib.parse.quote(match_id, safe="")
        url = (
            f"https://{self.regional_route}.api.riotgames.com"
            f"/lol/match/v5/matches/{encoded_match}"
        )
        return self._get_json(url)

    def get_active_game_by_puuid(self, puuid: str) -> dict[str, Any] | None:
        encoded_puuid = urllib.parse.quote(puuid, safe="")
        url = (
            f"https://{self.platform}.api.riotgames.com"
            f"/lol/spectator/v5/active-games/by-summoner/{encoded_puuid}"
        )
        try:
            data = self._get_json(url, allow_retries=False)
        except RiotAPIError as exc:
            if exc.status_code == 404:
                return None
            raise
        return data if isinstance(data, dict) else None


def fetch_ddragon_champion_map(timeout: int = 5) -> dict[int, tuple[str, str]] | None:
    """Fetch Data Dragon champion ID -> (display_name, ddragon_id) mapping once per run."""
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"}
    try:
        ver_req = urllib.request.Request(
            "https://ddragon.leagueoflegends.com/api/versions.json",
            headers=headers,
        )
        with urllib.request.urlopen(ver_req, timeout=timeout) as resp:
            versions = json.loads(resp.read().decode("utf-8"))
        if not isinstance(versions, list) or not versions or not isinstance(versions[0], str):
            return None
        version = versions[0].strip()
        if not version:
            return None

        champ_req = urllib.request.Request(
            f"https://ddragon.leagueoflegends.com/cdn/{urllib.parse.quote(version, safe='')}/data/en_US/champion.json",
            headers=headers,
        )
        with urllib.request.urlopen(champ_req, timeout=timeout) as resp:
            champ_json = json.loads(resp.read().decode("utf-8"))
        data = champ_json.get("data") if isinstance(champ_json, dict) else None
        if not isinstance(data, dict):
            return None

        out: dict[int, tuple[str, str]] = {}
        for entry in data.values():
            if not isinstance(entry, dict):
                continue
            raw_key = entry.get("key")
            raw_name = entry.get("name")
            raw_id = entry.get("id") or raw_name
            try:
                champ_id = int(raw_key)
            except (TypeError, ValueError):
                continue
            if raw_name and raw_id:
                out[champ_id] = (str(raw_name), normalize_ddragon_champion(str(raw_id)))
        return out or None
    except Exception:
        return None


def _extract_in_game(
    active_game: dict[str, Any] | None,
    puuid: str,
    platform: str,
    queue_id: int,
    known_games: dict[str, Any],
    checked_ms: int,
    resolve_champion: Callable[[int], tuple[str | None, str | None]],
) -> dict[str, Any] | None:
    """Extract only this player's live game status; never store other players' data."""
    if not isinstance(active_game, dict):
        return None
    if int(active_game.get("gameQueueConfigId") or 0) != queue_id:
        return None
    game_id = active_game.get("gameId")
    if game_id is None or isinstance(game_id, bool):
        return None
    try:
        game_id_int = int(game_id)
    except (TypeError, ValueError):
        return None
    if game_id_int <= 0:
        return None

    match_id = f"{platform.upper()}_{game_id_int}"
    if match_id in known_games:
        return None

    participants = active_game.get("participants")
    if not isinstance(participants, list):
        return None
    me = next(
        (p for p in participants if isinstance(p, dict) and p.get("puuid") == puuid),
        None,
    )
    # Riot can hide player IDs in live games (streamer mode). The lookup was made for this
    # player, so they are still in a game, just without a known champion.
    champ_id: int | None = None
    if me is not None:
        try:
            champ_id = int(me.get("championId"))
        except (TypeError, ValueError):
            champ_id = None

    raw_start = int(active_game.get("gameStartTime") or 0)
    started_ms = raw_start if raw_start > 0 else checked_ms
    champ_name, dd_champ = resolve_champion(champ_id) if champ_id is not None else (None, None)

    return {
        "champion_id": champ_id,
        "champion": champ_name,
        "ddragon_champion": dd_champ,
        "started_ms": started_ms,
        "checked_ms": checked_ms,
        "match_id": match_id,
    }


def _normalize_in_game(
    raw: Any,
    known_games: dict[str, Any],
    phase: str,
) -> dict[str, Any] | None:
    if phase != "active" or not isinstance(raw, dict):
        return None
    match_id = raw.get("match_id")
    if not isinstance(match_id, str) or not match_id or match_id in known_games:
        return None
    return {
        "champion_id": raw.get("champion_id"),
        "champion": raw.get("champion"),
        "ddragon_champion": raw.get("ddragon_champion"),
        "started_ms": raw.get("started_ms"),
        "checked_ms": raw.get("checked_ms"),
        "match_id": match_id,
    }


def load_json_file(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json_if_changed(path: str, data: Any, compact: bool = False) -> bool:
    """Atomically write JSON only if serialized contents differ from existing file."""
    layout: dict[str, Any] = {"separators": (",", ":")} if compact else {"indent": 2}
    serialized = json.dumps(data, ensure_ascii=False, **layout) + "\n"
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                existing = f.read()
            if existing == serialized:
                return False
        except OSError:
            pass

    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(serialized)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return True


def games_json_path(output_path: str) -> str:
    """games.json always sits next to the site's data.json."""
    return os.path.join(os.path.dirname(output_path), "games.json")


def _site_game(game: dict[str, Any]) -> dict[str, Any]:
    """Copy of a game without the numbers that only state.json needs."""
    slim = {k: v for k, v in game.items() if k not in STATE_ONLY_GAME_KEYS}
    if isinstance(slim.get("opponent"), dict):
        slim["opponent"] = {k: v for k, v in slim["opponent"].items() if k not in STATE_ONLY_GAME_KEYS}
    return slim


def split_site_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split the full payload into data.json (newest games only) and games.json (every game)."""
    players_out: list[dict[str, Any]] = []
    all_games: dict[str, list[dict[str, Any]]] = {}
    for player in payload["players"]:
        games = [_site_game(g) for g in player["recent_games"]]
        all_games[player["key"]] = games
        slim: dict[str, Any] = {}
        for k, v in player.items():
            if k == "recent_games":
                slim["recent_games"] = games[:SITE_RECENT_GAMES]
                slim["recent_games_total"] = len(games)
            else:
                slim[k] = v
        players_out.append(slim)
    return (
        {**payload, "players": players_out},
        {"last_updated": payload["last_updated"], "players": all_games},
    )


def write_site_files(output_path: str, payload: dict[str, Any]) -> bool:
    """Write games.json and data.json. Returns True if either file changed."""
    site_data, games_data = split_site_payload(payload)
    # games.json goes first: if the second write fails, the older data.json still finds
    # every game it counts in the newer games.json. The other way round, games would be missing.
    games_changed = write_json_if_changed(games_json_path(output_path), games_data, compact=True)
    data_changed = write_json_if_changed(output_path, site_data, compact=True)
    return games_changed or data_changed


def _empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "frozen": False,
        "frozen_at": None,
        "players": {},
    }


def _snapshot_from_rank_entry(
    entry: dict[str, Any] | None,
    now_dt: datetime,
    is_final: bool = False,
) -> dict[str, Any]:
    epoch = int(now_dt.timestamp())
    if entry is None:
        return {
            "timestamp": now_dt.isoformat(),
            "epoch": epoch,
            "tier": None,
            "division": None,
            "lp": None,
            "score": None,
            "wins": 0,
            "losses": 0,
            "is_final": is_final,
        }
    if not isinstance(entry, dict):
        raise ValueError(f"Unexpected rank entry type: {type(entry).__name__}")
    raw_tier = entry.get("tier")
    if not isinstance(raw_tier, str) or not raw_tier.strip():
        raise ValueError(f"Invalid rank tier in Riot entry: {raw_tier!r}")
    tier = raw_tier.strip().upper()
    division = None if tier in APEX_TIERS else str(entry.get("rank", "IV")).upper()
    lp = int(entry.get("leaguePoints", 0))
    return {
        "timestamp": now_dt.isoformat(),
        "epoch": epoch,
        "tier": tier,
        "division": division,
        "lp": lp,
        "score": rank_to_score(tier, division, lp),
        "wins": int(entry.get("wins", 0)),
        "losses": int(entry.get("losses", 0)),
        "is_final": is_final,
    }


def _snapshot_signature(snap: dict[str, Any]) -> tuple[Any, ...]:
    return (
        snap.get("tier"),
        snap.get("division"),
        snap.get("lp"),
        snap.get("wins"),
        snap.get("losses"),
    )


def _is_remake(info: dict[str, Any], participants: list[dict[str, Any]]) -> bool:
    duration = int(info.get("gameDuration", 0) or 0)
    if duration < 300:
        return True
    if info.get("gameEndedInEarlySurrender") is True:
        return True
    return any(p.get("gameEndedInEarlySurrender") is True for p in participants)


_DETAIL_KEYS = (
    "game_end_ms",
    "items",
    "summoner_spells",
    "keystone_rune",
    "primary_style",
    "secondary_style",
    "champ_level",
    "opponent",
    "match_players",
    "role_bound_item",
)

ALLOWED_LINK_HOSTS: dict[str, set[str]] = {
    "twitch": {"twitch.tv", "www.twitch.tv", "m.twitch.tv"},
    "youtube": {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"},
    "x": {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"},
}


def sanitize_player_links(player_cfg: dict[str, Any]) -> dict[str, str]:
    """Return validated https social links for twitch, youtube, and x only."""
    links_obj = player_cfg.get("links") if isinstance(player_cfg.get("links"), dict) else {}
    out: dict[str, str] = {}
    for platform, allowed_hosts in ALLOWED_LINK_HOSTS.items():
        raw = player_cfg.get(platform)
        if raw is None:
            raw = links_obj.get(platform)
        if not isinstance(raw, str):
            continue
        url = raw.strip()
        if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
            continue
        try:
            parsed = urllib.parse.urlparse(url)
        except ValueError:
            continue
        if parsed.scheme.lower() != "https":
            continue
        if parsed.username is not None or parsed.password is not None:
            continue
        host = (parsed.hostname or "").lower()
        if host in allowed_hosts:
            out[platform] = url
    return out


def _extract_participant_loadout(participant: dict[str, Any]) -> dict[str, Any]:
    """Extract items 0..6, summoner spells, keystone/styles, and champion level."""
    items = [int(participant.get(f"item{i}", 0) or 0) for i in range(7)]
    summoner_spells = [
        int(participant.get("summoner1Id", 0) or 0),
        int(participant.get("summoner2Id", 0) or 0),
    ]
    primary_style = 0
    keystone_rune = 0
    secondary_style = 0
    perks = participant.get("perks")
    if isinstance(perks, dict):
        styles = perks.get("styles")
        if isinstance(styles, list):
            if len(styles) >= 1 and isinstance(styles[0], dict):
                primary_style = int(styles[0].get("style", 0) or 0)
                selections = styles[0].get("selections")
                if isinstance(selections, list) and len(selections) >= 1 and isinstance(selections[0], dict):
                    keystone_rune = int(selections[0].get("perk", 0) or 0)
            if len(styles) >= 2 and isinstance(styles[1], dict):
                secondary_style = int(styles[1].get("style", 0) or 0)
    return {
        "items": items,
        "role_bound_item": int(participant.get("roleBoundItem", 0) or 0),
        "summoner_spells": summoner_spells,
        "keystone_rune": keystone_rune,
        "primary_style": primary_style,
        "secondary_style": secondary_style,
        "champ_level": int(participant.get("champLevel", 0) or 0),
    }


def _game_needs_details_backfill(game_record: dict[str, Any]) -> bool:
    """Return True if an older saved game is missing any rich match detail fields."""
    if any(k not in game_record for k in _DETAIL_KEYS):
        return True
    opp = game_record.get("opponent")
    if isinstance(opp, dict) and ("items" not in opp or "role_bound_item" not in opp):
        return True
    return False


def _game_needs_lobby_lookup(game_record: dict[str, Any]) -> bool:
    """Return True if a game still needs a lobby average rank lookup (or retry)."""
    if "lobby_ranked" not in game_record:
        return True
    attempts = int(game_record.get("lobby_attempts", 0) or 0)
    return 0 < attempts < MAX_LOBBY_RETRY_ATTEMPTS


def performance_score_to_rank(score: float, perf_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Convert a numeric performance score (>= 0) into a display rank without LP."""
    cfg = perf_cfg if isinstance(perf_cfg, dict) else {}
    gm_lp = float(cfg.get("grandmaster_lp", DEFAULT_PERFORMANCE_GM_LP))
    chall_lp = float(cfg.get("challenger_lp", DEFAULT_PERFORMANCE_CHALL_LP))
    s = max(0.0, float(score))
    if s >= APEX_BASE:
        apex_lp = s - APEX_BASE
        if apex_lp >= chall_lp:
            tier = "CHALLENGER"
            display = "Challenger"
        elif apex_lp >= gm_lp:
            tier = "GRANDMASTER"
            display = "Grandmaster"
        else:
            tier = "MASTER"
            display = "Master"
        return {"tier": tier, "division": None, "display": display, "score": round(s)}

    tiers = ("IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND")
    divs = ("IV", "III", "II", "I")
    tier_idx = min(len(tiers) - 1, int(s // 400))
    div_idx = min(3, int((s % 400) // 100))
    tier = tiers[tier_idx]
    div = divs[div_idx]
    return {"tier": tier, "division": div, "display": f"{tier.capitalize()} {div}", "score": round(s)}


def compute_performance_score(
    lobby_avg: float,
    carry_score: float,
    perf_cfg: dict[str, Any] | None = None,
) -> float:
    """Compute numeric Performance score clamped at >= 0."""
    cfg = perf_cfg if isinstance(perf_cfg, dict) else {}
    lp_per_pt = float(cfg.get("lp_per_point", DEFAULT_PERFORMANCE_LP_PER_POINT))
    return max(0.0, float(lobby_avg) + (float(carry_score) - 5.0) * lp_per_pt)


def _lookup_match_lobby_ranks(
    client: RiotAPIClient,
    participants: list[dict[str, Any]],
    queue_type: str,
    run_rank_cache: dict[str, int | None],
    min_ranked: int,
) -> tuple[float | None, int, bool]:
    """Look up solo rank for each participant through the rate limiter; never raises non-auth errors."""
    scores: list[int] = []
    errors = 0
    for p in participants:
        p_puuid = p.get("puuid")
        if not isinstance(p_puuid, str) or not p_puuid:
            continue
        if p_puuid in run_rank_cache:
            cached = run_rank_cache[p_puuid]
            if cached is not None:
                scores.append(cached)
            continue
        try:
            entry = client.get_solo_rank_by_puuid(p_puuid, queue_type)
            if entry is not None:
                sc = rank_to_score(entry["tier"], entry["rank"], entry["leaguePoints"])
                run_rank_cache[p_puuid] = sc
                scores.append(sc)
            else:
                run_rank_cache[p_puuid] = None
        except RiotAuthError:
            raise
        except Exception:
            errors += 1
            continue

    lobby_ranked = len(scores)
    if lobby_ranked >= min_ranked:
        return round(sum(scores) / lobby_ranked, 1), lobby_ranked, False
    if errors == 0:
        return None, lobby_ranked, False
    return None, lobby_ranked, True


def _apply_lobby_result_to_game(
    game_rec: dict[str, Any],
    lobby_avg: float | None,
    lobby_ranked: int,
    incomplete: bool,
) -> None:
    game_rec["lobby_avg"] = lobby_avg
    game_rec["lobby_ranked"] = lobby_ranked
    if incomplete:
        game_rec["lobby_attempts"] = int(game_rec.get("lobby_attempts", 0) or 0) + 1
    else:
        game_rec.pop("lobby_attempts", None)


def _player_rank_score_at_game(
    game_rec: dict[str, Any],
    snapshots: list[dict[str, Any]],
    current_rank: dict[str, Any] | None,
    start_rank: dict[str, Any] | None,
) -> float | None:
    rank_after = game_rec.get("rank_after")
    if isinstance(rank_after, dict) and rank_after.get("score") is not None:
        return float(rank_after["score"])
    ranked_snaps = [s for s in snapshots if s.get("score") is not None]
    if ranked_snaps:
        end_ms = game_rec.get("game_end_ms")
        if end_ms is not None:
            end_ep = float(end_ms) / 1000.0
        else:
            end_ep = (float(game_rec.get("game_start_ms", 0)) / 1000.0) + float(game_rec.get("game_duration", 0))
        before = [s for s in ranked_snaps if float(s.get("epoch", 0)) <= end_ep]
        if before:
            return float(before[-1]["score"])
        return float(ranked_snaps[0]["score"])
    if current_rank is not None and current_rank.get("score") is not None:
        return float(current_rank["score"])
    if start_rank is not None and start_rank.get("score") is not None:
        return float(start_rank["score"])
    return None


def _extract_player_game(
    match_id: str,
    match_data: dict[str, Any],
    puuid: str,
) -> dict[str, Any] | None:
    info = match_data.get("info", {})
    participants = info.get("participants", [])
    target = None
    for p in participants:
        if p.get("puuid") == puuid:
            target = p
            break
    if target is None:
        return None

    team_id = target.get("teamId")
    team_kills = sum(int(p.get("kills", 0) or 0) for p in participants if p.get("teamId") == team_id)
    game_start_ms = int(info.get("gameStartTimestamp") or info.get("gameCreation") or 0)
    duration = int(info.get("gameDuration", 0) or 0)
    game_end_ms = int(info.get("gameEndTimestamp") or (game_start_ms + duration * 1000))
    raw_champ = str(target.get("championName") or "Unknown")
    team_pos = str(target.get("teamPosition") or target.get("individualPosition") or "").upper()
    if team_pos == "INVALID":
        team_pos = ""

    loadout = _extract_participant_loadout(target)

    opponent: dict[str, Any] | None = None
    if team_pos:
        for p in participants:
            if p.get("teamId") == team_id:
                continue
            opp_pos = str(p.get("teamPosition") or p.get("individualPosition") or "").upper()
            if opp_pos == team_pos:
                opp_champ = str(p.get("championName") or "Unknown")
                opp_loadout = _extract_participant_loadout(p)
                opponent = {
                    "champion": opp_champ,
                    "ddragon_champion": normalize_ddragon_champion(opp_champ),
                    "items": opp_loadout["items"],
                    "role_bound_item": opp_loadout["role_bound_item"],
                    "summoner_spells": opp_loadout["summoner_spells"],
                    "keystone_rune": opp_loadout["keystone_rune"],
                    "primary_style": opp_loadout["primary_style"],
                    "secondary_style": opp_loadout["secondary_style"],
                    "champ_level": opp_loadout["champ_level"],
                }
                break

    match_players: list[dict[str, Any]] = []
    for p in participants:
        p_team_raw = p.get("teamId")
        p_team = 0 if p_team_raw == 100 else (1 if p_team_raw == 200 else int(p_team_raw or 0))
        p_role = str(p.get("teamPosition") or p.get("individualPosition") or "").upper()
        if p_role == "INVALID":
            p_role = ""
        rec: dict[str, Any] = {
            "t": p_team,
            "w": 1 if bool(p.get("win", False)) else 0,
            "r": p_role,
            "k": int(p.get("kills", 0) or 0),
            "d": int(p.get("deaths", 0) or 0),
            "a": int(p.get("assists", 0) or 0),
            "dmg": int(p.get("totalDamageDealtToChampions", 0) or 0),
            "gold": int(p.get("goldEarned", 0) or 0),
            "cs": int(p.get("totalMinionsKilled", 0) or 0) + int(p.get("neutralMinionsKilled", 0) or 0),
            "vis": int(p.get("visionScore", 0) or 0),
            "obj": int(p.get("damageDealtToObjectives", 0) or 0),
            "heal": int(p.get("totalHealsOnTeammates", 0) or 0),
            "shld": int(p.get("totalDamageShieldedOnTeammates", 0) or 0),
            "cc": int(p.get("timeCCingOthers", 0) or 0),
            "mit": int(p.get("damageSelfMitigated", 0) or 0),
        }
        if p is target:
            rec["me"] = 1
        match_players.append(rec)

    return {
        "match_id": match_id,
        "game_start_ms": game_start_ms,
        "game_end_ms": game_end_ms,
        "game_duration": duration,
        "win": bool(target.get("win", False)),
        "kills": int(target.get("kills", 0) or 0),
        "deaths": int(target.get("deaths", 0) or 0),
        "assists": int(target.get("assists", 0) or 0),
        "team_kills": team_kills,
        "cs": int(target.get("totalMinionsKilled", 0) or 0) + int(target.get("neutralMinionsKilled", 0) or 0),
        "gold_earned": int(target.get("goldEarned", 0) or 0),
        "damage_to_champions": int(target.get("totalDamageDealtToChampions", 0) or 0),
        "vision_score": int(target.get("visionScore", 0) or 0),
        "team_position": team_pos,
        "champion": raw_champ,
        "ddragon_champion": normalize_ddragon_champion(raw_champ),
        "pentakills": int(target.get("pentaKills", 0) or 0),
        "items": loadout["items"],
        "role_bound_item": loadout["role_bound_item"],
        "summoner_spells": loadout["summoner_spells"],
        "keystone_rune": loadout["keystone_rune"],
        "primary_style": loadout["primary_style"],
        "secondary_style": loadout["secondary_style"],
        "champ_level": loadout["champ_level"],
        "opponent": opponent,
        "match_players": match_players,
    }


def _snap_to_rank_obj(snap: dict[str, Any] | None) -> dict[str, Any] | None:
    if snap is None or snap.get("score") is None:
        return None
    return {
        "tier": snap["tier"],
        "division": snap["division"],
        "lp": snap["lp"],
        "score": snap["score"],
        "display": format_rank(snap["tier"], snap["division"], snap["lp"]),
    }


def _compute_streaks(games_chrono: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Return (current_streak_signed, longest_win_streak, longest_loss_streak)."""
    if not games_chrono:
        return 0, 0, 0
    longest_win = 0
    longest_loss = 0
    cur_win = 0
    cur_loss = 0
    for g in games_chrono:
        if g["win"]:
            cur_win += 1
            cur_loss = 0
            if cur_win > longest_win:
                longest_win = cur_win
        else:
            cur_loss += 1
            cur_win = 0
            if cur_loss > longest_loss:
                longest_loss = cur_loss
    current = cur_win if games_chrono[-1]["win"] else -cur_loss
    return current, longest_win, longest_loss


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _smooth01(z: float) -> float:
    if z >= 20.0:
        return 1.0
    if z <= -20.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


def _resolve_carry_config(
    scoring_cfg: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, int]], float, float, str, float, float]:
    cfg = scoring_cfg if isinstance(scoring_cfg, dict) else {}
    weights = cfg.get("weights") if isinstance(cfg.get("weights"), dict) else DEFAULT_CARRY_WEIGHTS
    util_cfg = cfg.get("utility") if isinstance(cfg.get("utility"), dict) else {}
    cc_w = float(util_cfg.get("cc_weight", DEFAULT_UTILITY_CC_WEIGHT))
    mit_w = float(util_cfg.get("mitigated_weight", DEFAULT_UTILITY_MIT_WEIGHT))
    default_role = str(cfg.get("default_role") or DEFAULT_CARRY_ROLE).upper()
    if default_role not in weights:
        default_role = DEFAULT_CARRY_ROLE
    spread = float(cfg.get("spread", DEFAULT_CARRY_SPREAD))
    center_strength = float(cfg.get("center_strength", DEFAULT_CARRY_CENTER_STRENGTH))
    return weights, cc_w, mit_w, default_role, spread, center_strength


def score_game_participants(
    match_players: list[dict[str, Any]],
    scoring_cfg: dict[str, Any] | None = None,
    game_duration: int | float | None = None,
) -> list[dict[str, Any]]:
    """Score all participants in a game (0 to 10) and mark MVP/ACE."""
    if not match_players:
        return []

    weights, cc_w, mit_w, default_role, spread, center_strength = _resolve_carry_config(scoring_cfg)
    dur_sec = float(game_duration) if (game_duration is not None and float(game_duration) > 0) else DEFAULT_GAME_DURATION_SEC
    dur_min = max(5.0, dur_sec / 60.0)

    prepared: list[dict[str, Any]] = []
    team_totals: dict[int, dict[str, Any]] = {}
    for raw_p in match_players:
        team = int(raw_p.get("t", 0) or 0)
        kills = int(raw_p.get("k", 0) or 0)
        deaths = int(raw_p.get("d", 0) or 0)
        assists = int(raw_p.get("a", 0) or 0)
        if "util" in raw_p:
            util_val = float(raw_p.get("util", 0) or 0)
        else:
            util_val = (
                float(raw_p.get("heal", 0) or 0)
                + float(raw_p.get("shld", 0) or 0)
                + cc_w * float(raw_p.get("cc", 0) or 0)
                + mit_w * float(raw_p.get("mit", 0) or 0)
            )
        role = str(raw_p.get("r") or "").upper()
        eff_role = role if role in weights else default_role
        share_role = eff_role if eff_role in DEFAULT_CARRY_ROLE_SHARES["dmg"] else DEFAULT_CARRY_ROLE
        dmg_v = max(0.0, float(raw_p.get("dmg", 0) or 0))
        gold_v = max(0.0, float(raw_p.get("gold", 0) or 0))
        cs_v = max(0.0, float(raw_p.get("cs", 0) or 0))
        vis_v = max(0.0, float(raw_p.get("vis", 0) or 0))
        obj_v = max(0.0, float(raw_p.get("obj", 0) or 0))
        util_v = max(0.0, util_val)

        tt = team_totals.setdefault(
            team,
            {"k": 0, "d": 0, "dmg": 0.0, "gold": 0.0, "cs": 0.0, "vis": 0.0, "obj": 0.0, "util": 0.0, "roles": [], "n": 0},
        )
        tt["k"] += kills
        tt["d"] += deaths
        tt["dmg"] += dmg_v
        tt["gold"] += gold_v
        tt["cs"] += cs_v
        tt["vis"] += vis_v
        tt["obj"] += obj_v
        tt["util"] += util_v
        tt["roles"].append(share_role)
        tt["n"] += 1

        prepared.append({
            "raw": raw_p,
            "t": team,
            "w": int(raw_p.get("w", 0) or 0),
            "r": role,
            "eff_role": eff_role,
            "share_role": share_role,
            "k": kills,
            "d": deaths,
            "a": assists,
            "dmg": dmg_v,
            "gold": gold_v,
            "cs": cs_v,
            "vis": vis_v,
            "obj": obj_v,
            "util": util_v,
        })

    game_totals = {
        k: sum(tt[k] for tt in team_totals.values())
        for k in ("k", "d", "dmg", "gold", "cs", "vis", "obj", "util")
    }
    avg_game_d = game_totals["d"] / max(1, len(prepared))
    avg_team_k = game_totals["k"] / max(1, len(team_totals))

    bases: list[float] = []
    comps_all: list[dict[str, float]] = []
    for p in prepared:
        tt = team_totals[p["t"]]
        sr = p["share_role"]
        k, d, a = p["k"], p["d"], p["a"]

        eff_d = float(d) if d > 0 else 0.65
        raw_kda = (k + a) / eff_d
        dpm_d = d / dur_min
        rel_d = (d - avg_game_d) / max(3.0, avg_game_d)
        kda_z = (math.log(1.0 + raw_kda) - 1.30) / 0.95 - 1.4 * (dpm_d - 0.20) - 0.25 * rel_d
        kda_c = _smooth01(kda_z * 1.35)

        kp_team = (k + a) / max(1, tt["k"]) if tt["k"] > 0 else 0.5
        kp_game = (k + a) / max(1.0, avg_team_k) if avg_team_k > 0 else 0.5
        kp_val = 0.55 * kp_team + 0.45 * kp_game
        kp_c = _smooth01((kp_val - 0.48) / 0.20)

        components: dict[str, float] = {"kda": kda_c, "kp": kp_c}
        for stat_key in ("dmg", "gold", "cs", "vis", "obj", "util"):
            role_map = DEFAULT_CARRY_ROLE_SHARES[stat_key]
            if stat_key in ("cs", "vis", "util"):
                r_wt_fn = lambda rr, rm=role_map: rm[rr]
            else:
                r_wt_fn = lambda rr, rm=role_map: 0.30 * rm[rr] + 0.70 * 0.20

            team_rsum = sum(r_wt_fn(rr) for rr in tt["roles"])
            exp_t = r_wt_fn(sr) / team_rsum if team_rsum > 0 else 1.0 / max(1, tt["n"])
            game_rsum = sum(r_wt_fn(rr) for tt2 in team_totals.values() for rr in tt2["roles"])
            exp_g = r_wt_fn(sr) / game_rsum if game_rsum > 0 else 1.0 / max(1, len(prepared))

            v = p[stat_key]
            exp_tv = tt[stat_key] * exp_t
            exp_gv = game_totals[stat_key] * exp_g
            eps = max(1.0, 0.10 * exp_gv) if exp_gv > 0 else 1.0
            log_t = math.log((v + eps) / (exp_tv + eps)) if exp_tv > 0 else 0.0
            log_g = math.log((v + eps) / (exp_gv + eps)) if exp_gv > 0 else 0.0
            z = 0.30 * log_t + 0.70 * log_g
            if stat_key == "vis":
                vpm = v / dur_min
                z_vpm = math.log((vpm + 0.15) / (DEFAULT_CARRY_ROLE_VPM[sr] + 0.15))
                z = 0.5 * z + 0.5 * z_vpm
            components[stat_key] = _smooth01(z / DEFAULT_CARRY_SCALES[stat_key])

        role_w = weights[p["eff_role"]]
        w_sum = sum(float(role_w.get(m, 0)) for m in ("kda", "kp", "dmg", "gold", "cs", "vis", "obj", "util"))
        base = (
            sum(float(role_w.get(m, 0)) * components[m] for m in ("kda", "kp", "dmg", "gold", "cs", "vis", "obj", "util"))
            / w_sum
            * 10.0
            if w_sum > 0
            else 5.0
        )
        bases.append(base)
        comps_all.append(components)

    by_team: dict[int, list[float]] = {}
    for p, b in zip(prepared, bases):
        by_team.setdefault(p["t"], []).append(b)
    if len(by_team) >= 2:
        game_mean = sum(sum(vs) / len(vs) for vs in by_team.values()) / len(by_team)
    else:
        game_mean = 5.0

    results: list[dict[str, Any]] = []
    for p, b, components in zip(prepared, bases, comps_all):
        centered = b - center_strength * (game_mean - 5.0)
        raw_score = 5.0 + spread * (centered - 5.0)
        score = round(max(0.0, min(10.0, raw_score)), 1)
        results.append({
            "team": p["t"],
            "win": p["w"] == 1,
            "role": p["r"],
            "me": p["raw"].get("me") == 1,
            "score": score,
            "_raw_total": raw_score,
            "is_mvp": False,
            "is_ace": False,
            "components": components,
        })

    win_indices = [i for i, r in enumerate(results) if r["win"]]
    if win_indices:
        mvp_idx = max(win_indices, key=lambda i: (results[i]["score"], results[i]["_raw_total"]))
        results[mvp_idx]["is_mvp"] = True

    loss_indices = [i for i, r in enumerate(results) if not r["win"]]
    if loss_indices:
        ace_idx = max(loss_indices, key=lambda i: (results[i]["score"], results[i]["_raw_total"]))
        results[ace_idx]["is_ace"] = True

    for r in results:
        r.pop("_raw_total", None)
    return results


def score_game_for_player(
    match_players: list[dict[str, Any]] | None,
    scoring_cfg: dict[str, Any] | None = None,
    game_duration: int | float | None = None,
) -> dict[str, Any] | None:
    """Return the tracked player's Carry Score result for one game, or None if unavailable."""
    if not match_players:
        return None
    scored = score_game_participants(match_players, scoring_cfg, game_duration=game_duration)
    for entry in scored:
        if entry["me"]:
            return {
                "score": entry["score"],
                "is_mvp": entry["is_mvp"],
                "is_ace": entry["is_ace"],
                "components": entry["components"],
            }
    return None


def _determine_start_and_peak(
    player_cfg: dict[str, Any],
    snapshots: list[dict[str, Any]],
    start_epoch: int,
    phase: str,
) -> tuple[dict[str, Any] | None, str | None, bool, dict[str, Any] | None, dict[str, Any] | None]:
    """Return (start_rank, start_source, late_start, current_rank, peak_rank)."""
    ranked_snaps = [s for s in snapshots if s.get("score") is not None]
    current_rank = _snap_to_rank_obj(ranked_snaps[-1]) if ranked_snaps else None

    manual_raw = player_cfg.get("start_rank")
    start_rank: dict[str, Any] | None = None
    start_source: str | None = None
    late_start = False

    if manual_raw is not None:
        try:
            start_rank = parse_manual_start_rank(manual_raw)
            start_source = "manual"
        except (ValueError, KeyError, TypeError):
            start_rank = None
    elif phase == "warmup":
        start_rank = current_rank
        start_source = "warmup" if current_rank is not None else None
    else:
        pre_ranked = [s for s in ranked_snaps if s["epoch"] <= start_epoch]
        if pre_ranked:
            start_rank = _snap_to_rank_obj(pre_ranked[-1])
            start_source = "pre_start"
        else:
            post_ranked = [s for s in ranked_snaps if s["epoch"] > start_epoch]
            if post_ranked:
                start_rank = _snap_to_rank_obj(post_ranked[0])
                had_pre_unranked = any(
                    s.get("score") is None and s["epoch"] <= start_epoch for s in snapshots
                )
                if had_pre_unranked:
                    start_source = "post_placements"
                else:
                    start_source = "late_start"
                    late_start = True

    if phase == "warmup":
        peak_rank = current_rank
    else:
        candidates: list[dict[str, Any]] = []
        if start_rank is not None:
            candidates.append(start_rank)
        for s in ranked_snaps:
            if s["epoch"] >= start_epoch:
                obj = _snap_to_rank_obj(s)
                if obj is not None:
                    candidates.append(obj)
        peak_rank = max(candidates, key=lambda r: r["score"]) if candidates else None

    return start_rank, start_source, late_start, current_rank, peak_rank


def _attach_lp_and_valor(
    snapshots: list[dict[str, Any]],
    games_chrono: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float | None, float | None, int]:
    """Compute per-game LP deltas from consecutive snapshots, Valor wins, and averages."""
    enriched = [dict(g) for g in games_chrono]
    for g in enriched:
        g["lp_change"] = None
        g["rank_after"] = None
        g["is_valor"] = False

    if not enriched or len(snapshots) < 2:
        return enriched, None, None, 0

    snaps_chrono = sorted(snapshots, key=lambda s: int(s.get("epoch", 0)))
    claimed_ids: set[str] = set()

    for prev_s, curr_s in zip(snaps_chrono, snaps_chrono[1:]):
        if prev_s.get("score") is None or curr_s.get("score") is None:
            continue
        dw = int(curr_s.get("wins", 0)) - int(prev_s.get("wins", 0))
        dl = int(curr_s.get("losses", 0)) - int(prev_s.get("losses", 0))
        if dw < 0 or dl < 0 or (dw + dl) != 1:
            continue

        expected_win = dw == 1
        lp_delta = int(curr_s["score"]) - int(prev_s["score"])
        prev_ep = int(prev_s["epoch"])
        curr_ep = int(curr_s["epoch"])

        matched: dict[str, Any] | None = None
        for g in reversed(enriched):
            mid = str(g["match_id"])
            if mid in claimed_ids:
                continue
            if bool(g["win"]) != expected_win:
                continue
            end_ms = g.get("game_end_ms")
            if end_ms is not None:
                game_end_ep = float(end_ms) / 1000.0
            else:
                game_end_ep = (float(g["game_start_ms"]) / 1000.0) + float(g.get("game_duration", 0))
            if (prev_ep - 300) <= game_end_ep <= curr_ep:
                matched = g
                break

        if matched is not None:
            claimed_ids.add(str(matched["match_id"]))
            matched["lp_change"] = lp_delta
            matched["rank_after"] = _snap_to_rank_obj(curr_s)

    measured_wins = [g for g in enriched if g["win"] and g["lp_change"] is not None]
    measured_losses = [g for g in enriched if (not g["win"]) and g["lp_change"] is not None]
    for g in measured_wins:
        comparison = [int(o["lp_change"]) for o in measured_wins if o["match_id"] != g["match_id"]]
        if len(comparison) < 2:
            comparison.extend(abs(int(loss_g["lp_change"])) for loss_g in measured_losses)
        if len(comparison) >= 2:
            med = statistics.median(comparison)
            if med > 0 and int(g["lp_change"]) >= 1.7 * med:
                g["is_valor"] = True

    non_valor_wins = [
        int(g["lp_change"]) for g in enriched
        if g["win"] and g["lp_change"] is not None and not g["is_valor"]
    ]
    losses = [
        int(g["lp_change"]) for g in enriched
        if (not g["win"]) and g["lp_change"] is not None
    ]
    avg_win_lp = round(sum(non_valor_wins) / len(non_valor_wins), 1) if non_valor_wins else None
    avg_loss_lp = round(sum(losses) / len(losses), 1) if losses else None
    valor_count = sum(1 for g in enriched if g["is_valor"])

    return enriched, avg_win_lp, avg_loss_lp, valor_count


def _compute_player_summary(
    player_key: str,
    player_cfg: dict[str, Any],
    player_state: dict[str, Any],
    config: dict[str, Any],
    start_epoch: int,
    phase: str,
) -> dict[str, Any]:
    snapshots: list[dict[str, Any]] = player_state.get("snapshots", [])
    start_rank, start_source, late_start, current_rank, peak_rank = _determine_start_and_peak(
        player_cfg, snapshots, start_epoch, phase
    )

    games_map: dict[str, dict[str, Any]] = player_state.get("games", {})
    games_chrono = sorted(
        games_map.values(),
        key=lambda g: (int(g["game_start_ms"]), str(g["match_id"])),
    )

    if phase == "warmup":
        games_chrono = []

    enriched_games, avg_win_lp, avg_loss_lp, valor_count = _attach_lp_and_valor(
        snapshots, games_chrono
    )

    num_games = len(games_chrono)
    wins = sum(1 for g in games_chrono if g["win"])
    losses = num_games - wins
    win_rate = (wins / num_games) if num_games > 0 else 0.0

    net_lp: int | None = None
    lp_per_game: float | None = None
    if start_rank is not None and current_rank is not None:
        net_lp = int(current_rank["score"]) - int(start_rank["score"])
        if num_games > 0:
            lp_per_game = round(net_lp / num_games, 2)

    sum_kills = sum(int(g["kills"]) for g in games_chrono)
    sum_deaths = sum(int(g["deaths"]) for g in games_chrono)
    sum_assists = sum(int(g["assists"]) for g in games_chrono)
    sum_team_kills = sum(int(g["team_kills"]) for g in games_chrono)
    sum_cs = sum(int(g["cs"]) for g in games_chrono)
    sum_gold = sum(int(g["gold_earned"]) for g in games_chrono)
    sum_damage = sum(int(g["damage_to_champions"]) for g in games_chrono)
    sum_vision = sum(int(g["vision_score"]) for g in games_chrono)
    sum_duration = sum(int(g["game_duration"]) for g in games_chrono)
    total_minutes = sum_duration / 60.0

    kda = (sum_kills + sum_assists) / max(1, sum_deaths) if num_games > 0 else 0.0
    gpm = (sum_gold / total_minutes) if total_minutes > 0 else 0.0
    csm = (sum_cs / total_minutes) if total_minutes > 0 else 0.0
    dpm = (sum_damage / total_minutes) if total_minutes > 0 else 0.0
    vpm = (sum_vision / total_minutes) if total_minutes > 0 else 0.0
    kp = ((sum_kills + sum_assists) / sum_team_kills) if sum_team_kills > 0 else 0.0

    current_streak, longest_win_streak, longest_loss_streak = _compute_streaks(games_chrono)

    # Main role: most common team_position; tie-break by most recently played
    role_counts: Counter[str] = Counter()
    last_role_index: dict[str, int] = {}
    for idx, g in enumerate(games_chrono):
        pos = str(g.get("team_position") or "").upper()
        if pos:
            role_counts[pos] += 1
            last_role_index[pos] = idx
    main_role = (
        max(role_counts.keys(), key=lambda r: (role_counts[r], last_role_index[r]))
        if role_counts
        else None
    )
    is_support = main_role == "UTILITY"

    # Top 3 champions
    champ_stats: dict[str, dict[str, Any]] = {}
    for g in games_chrono:
        cname = g["champion"]
        entry = champ_stats.setdefault(
            cname,
            {
                "champion": cname,
                "ddragon_champion": g.get("ddragon_champion") or normalize_ddragon_champion(cname),
                "games": 0,
                "wins": 0,
                "kills": 0,
                "deaths": 0,
                "assists": 0,
            },
        )
        entry["games"] += 1
        entry["wins"] += 1 if g["win"] else 0
        entry["kills"] += int(g["kills"])
        entry["deaths"] += int(g["deaths"])
        entry["assists"] += int(g["assists"])

    top_champions = sorted(
        (
            {
                "champion": c["champion"],
                "ddragon_champion": c["ddragon_champion"],
                "games": c["games"],
                "wins": c["wins"],
                "win_rate": round(c["wins"] / c["games"], 4),
                "kda": round((c["kills"] + c["assists"]) / max(1, c["deaths"]), 2),
            }
            for c in champ_stats.values()
        ),
        key=lambda c: (-c["games"], -c["wins"], -c["kda"], c["champion"]),
    )[:3]

    # Carry Score & Performance (0 to 10 per game, plus lobby-adjusted Performance rank)
    scoring_cfg = config.get("scoring")
    perf_cfg = config.get("performance") if isinstance(config.get("performance"), dict) else {}
    min_ranked = int(perf_cfg.get("min_ranked_players", DEFAULT_PERFORMANCE_MIN_RANKED))
    weights, _, _, default_role, _, _ = _resolve_carry_config(scoring_cfg)

    game_scores: list[float] = []
    perf_scores: list[float] = []
    scored_components: list[dict[str, float]] = []
    mvp_count = 0
    ace_count = 0

    for g in enriched_games:
        res = score_game_for_player(g.get("match_players"), scoring_cfg, g.get("game_duration"))
        g.pop("match_players", None)  # Never copy raw 10-player stats into site/data.json
        g.pop("lobby_attempts", None)
        if res is not None:
            g["carry_score"] = res["score"]
            g["is_mvp"] = res["is_mvp"]
            g["is_ace"] = res["is_ace"]
            game_scores.append(res["score"])
            scored_components.append(res["components"])
            if res["is_mvp"]:
                mvp_count += 1
            if res["is_ace"]:
                ace_count += 1

            lobby_ranked = int(g.get("lobby_ranked") or 0)
            lobby_avg = g.get("lobby_avg")
            if lobby_ranked >= min_ranked and lobby_avg is not None:
                base_score: float | None = float(lobby_avg)
            else:
                base_score = _player_rank_score_at_game(g, snapshots, current_rank, start_rank)

            if base_score is not None:
                perf_val = compute_performance_score(base_score, res["score"], perf_cfg)
                g["performance"] = performance_score_to_rank(perf_val, perf_cfg)
                perf_scores.append(perf_val)
            else:
                g["performance"] = None
        else:
            g["carry_score"] = None
            g["is_mvp"] = False
            g["is_ace"] = False
            g["performance"] = None

    carry_score: float | None = (
        round(sum(game_scores) / len(game_scores), 1) if game_scores else None
    )
    avg_performance: dict[str, Any] | None = (
        performance_score_to_rank(sum(perf_scores) / len(perf_scores), perf_cfg)
        if perf_scores
        else None
    )

    effective_role = main_role if (main_role and main_role in weights) else default_role
    role_weights = weights[effective_role]
    carry_breakdown: list[dict[str, Any]] = []
    for stat_key, stat_label in CARRY_STAT_META:
        wt = int(role_weights.get(stat_key, 0))
        if wt <= 0:
            continue
        avg_stat_score: float | None = None
        if scored_components:
            avg_stat_score = round(
                sum(comp[stat_key] * 10.0 for comp in scored_components) / len(scored_components),
                1,
            )
        carry_breakdown.append({
            "key": stat_key,
            "label": stat_label,
            "weight": wt,
            "score": avg_stat_score,
        })

    min_games = int(config["tournament"]["min_games"])
    eligible = num_games >= min_games

    recent_games = list(reversed(enriched_games))  # every race game; split_site_payload trims data.json

    in_game = _normalize_in_game(player_state.get("in_game"), games_map, phase)

    return {
        "key": player_key,
        "riot_id": player_state.get("riot_id") or player_cfg["riot_id"],
        "profile_icon_id": player_state.get("profile_icon_id"),
        "links": sanitize_player_links(player_cfg),
        "update_error": player_state.get("update_error"),
        "in_game": in_game,
        "eligible": eligible,
        "eligibility_progress": f"{num_games} of {min_games} games",
        "start_rank": start_rank,
        "start_source": start_source,
        "late_start": late_start,
        "current_rank": current_rank,
        "peak_rank": peak_rank,
        "net_lp": net_lp,
        "lp_per_game": lp_per_game,
        "carry_score": carry_score,
        "performance": avg_performance,
        "carry_breakdown": carry_breakdown,
        "stats": {
            "games": num_games,
            "wins": wins,
            "losses": losses,
            "win_rate": round(win_rate, 4),
            "kda": round(kda, 2),
            "gpm": round(gpm, 1),
            "csm": round(csm, 2),
            "dpm": round(dpm, 1),
            "vision_per_min": round(vpm, 2),
            "kill_participation": round(kp, 4),
            "current_streak": current_streak,
            "longest_win_streak": longest_win_streak,
            "longest_loss_streak": longest_loss_streak,
            "main_role": main_role,
            "is_support": is_support,
            "avg_win_lp": avg_win_lp,
            "avg_loss_lp": avg_loss_lp,
            "valor_count": valor_count,
            "mvp_count": mvp_count,
            "ace_count": ace_count,
        },
        "top_champions": top_champions,
        "recent_games": recent_games,
        "snapshots": [
            {
                "timestamp": s["timestamp"],
                "epoch": s["epoch"],
                "score": s["score"],
                "display": format_rank(s["tier"], s["division"], s["lp"]),
            }
            for s in snapshots
        ],
    }


def _window_rank_delta(
    snapshots: list[dict[str, Any]],
    window_start_epoch: int,
    window_end_epoch: int,
    tournament_start_epoch: int,
    tournament_end_epoch: int,
    start_rank: dict[str, Any] | None,
) -> int:
    ranked = [s for s in snapshots if s.get("score") is not None]
    if not ranked:
        return 0

    in_window = [
        s
        for s in ranked
        if window_start_epoch <= s["epoch"] <= window_end_epoch
        or (window_end_epoch >= tournament_end_epoch and s.get("is_final"))
    ]
    if not in_window:
        return 0

    pre = [s for s in ranked if s["epoch"] <= window_start_epoch]
    if window_start_epoch <= tournament_start_epoch and start_rank is not None:
        baseline_score = int(start_rank["score"])
    elif pre:
        baseline_score = int(pre[-1]["score"])
    else:
        baseline_score = int(in_window[0]["score"])

    end_score = int(in_window[-1]["score"])
    return end_score - baseline_score


def _compute_window_awards(
    players_data: list[dict[str, Any]],
    raw_players_state: dict[str, dict[str, Any]],
    window_start_dt: datetime,
    window_end_dt: datetime,
    tournament_start_epoch: int,
    tournament_end_epoch: int,
    is_weekly: bool,
) -> dict[str, Any]:
    w_start_epoch = int(window_start_dt.timestamp())
    w_end_epoch = int(window_end_dt.timestamp())
    w_start_ms = w_start_epoch * 1000
    w_end_ms = w_end_epoch * 1000

    climb_candidates: list[tuple[int, str, str]] = []
    drop_candidates: list[tuple[int, str, str]] = []
    game_count_candidates: list[tuple[int, str, str]] = []
    best_kda_game_candidates: list[tuple[float, int, str, str, str]] = []
    most_deaths_candidates: list[tuple[int, str, str, str]] = []
    weekly_kda_candidates: list[tuple[float, int, str, str]] = []
    win_streak_candidates: list[tuple[int, str, str]] = []
    loss_streak_candidates: list[tuple[int, str, str]] = []
    highest_dmg_candidates: list[tuple[int, str, str, str]] = []

    for p in players_data:
        key = p["key"]
        riot_id = p["riot_id"]
        p_state = raw_players_state.get(key, {})
        snaps = p_state.get("snapshots", [])
        delta = _window_rank_delta(
            snaps,
            w_start_epoch,
            w_end_epoch,
            tournament_start_epoch,
            tournament_end_epoch,
            p["start_rank"],
        )
        if delta > 0:
            climb_candidates.append((delta, key, riot_id))
        elif delta < 0:
            drop_candidates.append((delta, key, riot_id))

        games = sorted(
            (
                g
                for g in p_state.get("games", {}).values()
                if w_start_ms <= int(g["game_start_ms"]) <= w_end_ms
            ),
            key=lambda g: (int(g["game_start_ms"]), str(g["match_id"])),
        )
        if not games:
            continue

        game_count_candidates.append((len(games), key, riot_id))

        if not is_weekly:
            for g in games:
                kda_val = (int(g["kills"]) + int(g["assists"])) / max(1, int(g["deaths"]))
                champ = str(g.get("ddragon_champion") or g.get("champion") or "")
                kda_detail = f"{champ} · {g['kills']}/{g['deaths']}/{g['assists']}"
                if kda_val > 0:
                    best_kda_game_candidates.append((kda_val, int(g["kills"]), key, riot_id, kda_detail))
                deaths = int(g["deaths"])
                if deaths > 0:
                    most_deaths_candidates.append((deaths, key, riot_id, kda_detail))
        else:
            if len(games) >= 3:
                sk = sum(int(g["kills"]) for g in games)
                sa = sum(int(g["assists"]) for g in games)
                sd = sum(int(g["deaths"]) for g in games)
                wk_kda = (sk + sa) / max(1, sd)
                if wk_kda > 0:
                    weekly_kda_candidates.append((wk_kda, len(games), key, riot_id))

            _, lw, ll = _compute_streaks(games)
            if lw >= 1:
                win_streak_candidates.append((lw, key, riot_id))
            if ll >= 1:
                loss_streak_candidates.append((ll, key, riot_id))

            for g in games:
                dmg = int(g["damage_to_champions"])
                if dmg > 0:
                    champ = str(g.get("ddragon_champion") or g.get("champion") or "")
                    highest_dmg_candidates.append((dmg, key, riot_id, f"{champ} · {dmg:,} dmg"))

    awards: dict[str, Any] = {}
    if climb_candidates:
        val, key, rid = max(climb_candidates, key=lambda x: (x[0], x[2]))
        awards["biggest_climb"] = {"key": key, "riot_id": rid, "value": val}
    if not is_weekly and drop_candidates:
        val, key, rid = min(drop_candidates, key=lambda x: (x[0], x[2]))
        awards["biggest_drop"] = {"key": key, "riot_id": rid, "value": val}
    if not is_weekly and best_kda_game_candidates:
        val, _, key, rid, detail = max(best_kda_game_candidates, key=lambda x: (x[0], x[1], x[3]))
        awards["best_kda_game"] = {"key": key, "riot_id": rid, "value": round(val, 2), "detail": detail}
    if not is_weekly and most_deaths_candidates:
        val, key, rid, detail = max(most_deaths_candidates, key=lambda x: (x[0], x[2]))
        awards["most_deaths_game"] = {"key": key, "riot_id": rid, "value": val, "detail": detail}
    if is_weekly and weekly_kda_candidates:
        val, _, key, rid = max(weekly_kda_candidates, key=lambda x: (x[0], x[1], x[3]))
        awards["best_kda"] = {"key": key, "riot_id": rid, "value": round(val, 2)}
    if is_weekly and win_streak_candidates:
        val, key, rid = max(win_streak_candidates, key=lambda x: (x[0], x[2]))
        awards["longest_win_streak"] = {"key": key, "riot_id": rid, "value": val}
    if is_weekly and loss_streak_candidates:
        val, key, rid = max(loss_streak_candidates, key=lambda x: (x[0], x[2]))
        awards["worst_loss_streak"] = {"key": key, "riot_id": rid, "value": val}
    if game_count_candidates:
        val, key, rid = max(game_count_candidates, key=lambda x: (x[0], x[2]))
        awards["most_games"] = {"key": key, "riot_id": rid, "value": val}
    if is_weekly and highest_dmg_candidates:
        val, key, rid, detail = max(highest_dmg_candidates, key=lambda x: (x[0], x[2]))
        awards["highest_damage_game"] = {"key": key, "riot_id": rid, "value": val, "detail": detail}

    return awards


def _compute_award_schedule(
    start_dt: datetime,
    end_dt: datetime,
) -> tuple[date, list[dict[str, Any]]]:
    """Derive effective first daily-award date and weekly/final periods from config dates."""
    tz = start_dt.tzinfo or timezone.utc
    start_date = start_dt.date()
    end_date = end_dt.date()

    # If the tournament starts at 23:xx (e.g. 23:59), fold that <1h evening into the next day
    if start_date < end_date and start_dt.hour >= 23:
        effective_first_day = start_date + timedelta(days=1)
    else:
        effective_first_day = start_date

    periods: list[dict[str, Any]] = []

    w1_end_date = min(effective_first_day + timedelta(days=6), end_date)
    w1_end_dt = min(datetime.combine(w1_end_date, dt_time(23, 59, 59), tzinfo=tz), end_dt)
    periods.append({
        "key": "week_1",
        "label": "Week 1",
        "start_date": effective_first_day,
        "end_date": w1_end_date,
        "window_start": start_dt,
        "window_end": w1_end_dt,
    })

    w2_start_date = w1_end_date + timedelta(days=1)
    if w2_start_date <= end_date:
        w2_end_date = min(w2_start_date + timedelta(days=6), end_date)
        w2_start_dt = datetime.combine(w2_start_date, dt_time(0, 0, 0), tzinfo=tz)
        w2_end_dt = min(datetime.combine(w2_end_date, dt_time(23, 59, 59), tzinfo=tz), end_dt)
        periods.append({
            "key": "week_2",
            "label": "Week 2",
            "start_date": w2_start_date,
            "end_date": w2_end_date,
            "window_start": w2_start_dt,
            "window_end": w2_end_dt,
        })

        final_start_date = w2_end_date + timedelta(days=1)
        if final_start_date <= end_date:
            final_start_dt = datetime.combine(final_start_date, dt_time(0, 0, 0), tzinfo=tz)
            periods.append({
                "key": "final_days",
                "label": "Final Days",
                "start_date": final_start_date,
                "end_date": end_date,
                "window_start": final_start_dt,
                "window_end": end_dt,
            })

    return effective_first_day, periods


def _compute_all_awards(
    players_data: list[dict[str, Any]],
    raw_players_state: dict[str, dict[str, Any]],
    start_dt: datetime,
    end_dt: datetime,
    now_dt: datetime,
    tz: tzinfo,
    phase: str,
) -> dict[str, Any]:
    effective_first_day, periods = _compute_award_schedule(start_dt, end_dt)
    weekly_periods_meta = [
        {
            "key": p["key"],
            "label": p["label"],
            "start_date": p["start_date"].isoformat(),
            "end_date": p["end_date"].isoformat(),
        }
        for p in periods
    ]

    if phase == "warmup":
        return {
            "today_date": None,
            "yesterday_date": None,
            "daily": {},
            "weekly": {},
            "weekly_periods": weekly_periods_meta,
        }

    start_epoch = int(start_dt.timestamp())
    end_epoch = int(end_dt.timestamp())
    last_day = max(effective_first_day, min(now_dt.date(), end_dt.date()))

    daily: dict[str, Any] = {}
    cur_day = effective_first_day
    while cur_day <= last_day:
        if cur_day == effective_first_day:
            w_start = start_dt
        else:
            w_start = datetime.combine(cur_day, dt_time(0, 0, 0), tzinfo=tz)
        d_end = datetime.combine(cur_day, dt_time(23, 59, 59), tzinfo=tz)
        w_end = min(d_end, end_dt)
        day_awards = _compute_window_awards(
            players_data,
            raw_players_state,
            w_start,
            w_end,
            start_epoch,
            end_epoch,
            is_weekly=False,
        )
        if day_awards:
            daily[cur_day.isoformat()] = day_awards
        cur_day += timedelta(days=1)

    weekly: dict[str, Any] = {}
    for p in periods:
        if p["start_date"] <= last_day:
            p_awards = _compute_window_awards(
                players_data,
                raw_players_state,
                p["window_start"],
                p["window_end"],
                start_epoch,
                end_epoch,
                is_weekly=True,
            )
            if p_awards:
                weekly[p["key"]] = p_awards

    yday = last_day - timedelta(days=1)
    return {
        "today_date": last_day.isoformat(),
        "yesterday_date": yday.isoformat() if yday >= effective_first_day else None,
        "daily": daily,
        "weekly": weekly,
        "weekly_periods": weekly_periods_meta,
    }


def _rank_boards(players_data: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    def lp_sort_key(p: dict[str, Any]) -> tuple[Any, ...]:
        net_lp = p["net_lp"]
        return (
            0 if p["eligible"] else 1,
            0 if net_lp is not None else 1,
            -(net_lp if net_lp is not None else -10**9),
            -p["stats"]["win_rate"],
            -p["stats"]["games"],
            p["riot_id"].lower(),
        )

    def aa_sort_key(p: dict[str, Any]) -> tuple[Any, ...]:
        cs = p.get("carry_score")
        return (
            0 if p["eligible"] else 1,
            0 if cs is not None else 1,
            -(float(cs) if cs is not None else -1.0),
            -int(p["stats"].get("mvp_count", 0)),
            -int(p["stats"].get("games", 0)),
            p["riot_id"].lower(),
        )

    lp_sorted = sorted(players_data, key=lp_sort_key)
    aa_sorted = sorted(players_data, key=aa_sort_key)

    lp_board = []
    prev_lp_sig: Any = None
    prev_lp_place: int | None = None
    for idx, p in enumerate(lp_sorted, start=1):
        place: int | None = None
        if p["eligible"]:
            sig = (p["net_lp"], p["stats"]["win_rate"], p["stats"]["games"])
            if sig == prev_lp_sig and prev_lp_place is not None:
                place = prev_lp_place
            else:
                place = idx
                prev_lp_sig = sig
                prev_lp_place = place
        lp_board.append({
            "key": p["key"],
            "riot_id": p["riot_id"],
            "place": place,
            "eligible": p["eligible"],
            "net_lp": p["net_lp"],
        })

    aa_board = []
    prev_aa_sig: Any = None
    prev_aa_place: int | None = None
    for idx, p in enumerate(aa_sorted, start=1):
        cs = p.get("carry_score")
        place = None
        if p["eligible"] and cs is not None:
            sig = (cs, int(p["stats"].get("mvp_count", 0)), int(p["stats"].get("games", 0)))
            if sig == prev_aa_sig and prev_aa_place is not None:
                place = prev_aa_place
            else:
                place = idx
                prev_aa_sig = sig
                prev_aa_place = place
        aa_board.append({
            "key": p["key"],
            "riot_id": p["riot_id"],
            "place": place,
            "eligible": p["eligible"],
            "carry_score": cs,
        })

    lp_leader = next(
        ({"key": p["key"], "riot_id": p["riot_id"], "net_lp": p["net_lp"]}
         for p in lp_sorted if p["eligible"] and p["net_lp"] is not None),
        None,
    )
    aa_leader = next(
        ({"key": p["key"], "riot_id": p["riot_id"], "carry_score": p["carry_score"]}
         for p in aa_sorted if p["eligible"] and p.get("carry_score") is not None),
        None,
    )

    return lp_board, aa_board, {"lp_race": lp_leader, "all_around": aa_leader}


def build_site_payload(
    config: dict[str, Any],
    state: dict[str, Any],
    now_dt: datetime,
    start_dt: datetime,
    end_dt: datetime,
    phase: str,
) -> dict[str, Any]:
    start_epoch = int(start_dt.timestamp())
    tz = start_dt.tzinfo or timezone.utc
    players_out: list[dict[str, Any]] = []
    raw_players = state.get("players", {})

    for raw_cfg in config["players"]:
        p_cfg = {"riot_id": raw_cfg} if isinstance(raw_cfg, str) else dict(raw_cfg)
        riot_id = str(p_cfg.get("riot_id") or "")
        key = safe_player_key(riot_id)
        p_state = raw_players.get(key, {"riot_id": riot_id, "snapshots": [], "games": {}})
        players_out.append(
            _compute_player_summary(key, p_cfg, p_state, config, start_epoch, phase)
        )

    lp_board, aa_board, leaders = _rank_boards(players_out)
    awards = _compute_all_awards(players_out, raw_players, start_dt, end_dt, now_dt, tz, phase)

    return {
        "is_sample": False,
        "tournament": dict(config["tournament"]),
        "start_iso": start_dt.isoformat(),
        "end_iso": end_dt.isoformat(),
        "phase": phase,
        "frozen": bool(state.get("frozen", False)),
        "frozen_at": state.get("frozen_at"),
        "last_updated": now_dt.isoformat(),
        "leaders": leaders,
        "leaderboards": {
            "lp_race": lp_board,
            "all_around": aa_board,
        },
        "players": players_out,
        "awards": awards,
    }


def run_tracker(
    config_path: str,
    state_path: str,
    output_path: str,
    api_key: str | None,
    client_factory: Callable[[str, str, str], RiotAPIClient] | None = None,
    now_fn: Callable[[tzinfo], datetime] | None = None,
    champion_map_fetcher: Callable[[], dict[int, tuple[str, str]] | None] | None = None,
) -> dict[str, Any]:
    """Run one tracker cycle and return the full site payload (every game, before the file split)."""
    config = load_json_file(config_path)
    if not config:
        raise FileNotFoundError(f"Config file not found or empty: {config_path}")

    t_cfg = config["tournament"]
    tz = get_timezone(t_cfg["timezone"])
    start_dt = parse_config_datetime(t_cfg["start"], tz, is_end=False)
    end_dt = parse_config_datetime(t_cfg["end"], tz, is_end=True)
    now_dt = now_fn(tz) if now_fn else datetime.now(tz)

    state = load_json_file(state_path, default=_empty_state())
    if "players" not in state:
        state["players"] = {}

    if now_dt < start_dt:
        phase = "warmup"
    elif now_dt <= end_dt:
        phase = "active"
    else:
        phase = "finished"

    # Once frozen after tournament end, make zero Riot API calls and preserve state.json
    if state.get("frozen"):
        payload = build_site_payload(config, state, now_dt, start_dt, end_dt, "finished")
        if not os.path.exists(output_path) or not os.path.exists(games_json_path(output_path)):
            write_site_files(output_path, payload)
        return payload

    is_final_run = phase == "finished"
    freeze_deadline = end_dt + timedelta(hours=FINALIZE_DEADLINE_HOURS)
    if is_final_run and now_dt >= freeze_deadline:
        state["frozen"] = True
        state["frozen_at"] = now_dt.isoformat()
        payload = build_site_payload(config, state, now_dt, start_dt, end_dt, phase)
        write_json_if_changed(state_path, state)
        write_site_files(output_path, payload)
        return payload

    if not api_key:
        raise RiotAuthError("RIOT_API_KEY is not set. Set RIOT_API_KEY and re-run.")

    client = (
        client_factory(api_key, t_cfg["platform"], t_cfg["regional_route"])
        if client_factory
        else RiotAPIClient(api_key, t_cfg["platform"], t_cfg["regional_route"])
    )

    start_epoch = int(start_dt.timestamp())
    end_epoch = int(end_dt.timestamp())
    start_ms = start_epoch * 1000
    end_ms = end_epoch * 1000
    queue_id = int(t_cfg["queue_id"])
    queue_type = str(t_cfg["queue_type"])

    run_match_cache: dict[str, dict[str, Any]] = {}
    run_rank_cache: dict[str, int | None] = {}
    run_lobby_cache: dict[str, tuple[float | None, int, bool]] = {}
    lobby_lookups_this_run: set[str] = set()
    perf_cfg = config.get("performance") if isinstance(config.get("performance"), dict) else {}
    min_ranked = int(perf_cfg.get("min_ranked_players", DEFAULT_PERFORMANCE_MIN_RANKED))
    configured_keys: list[str] = []
    checked_ms = int(now_dt.timestamp() * 1000)
    live_lookups_disabled = False
    champion_map_fetched = False
    champion_id_map: dict[int, tuple[str, str]] | None = None

    def resolve_champion(champ_id: int) -> tuple[str | None, str | None]:
        nonlocal champion_map_fetched, champion_id_map
        if not champion_map_fetched:
            champion_map_fetched = True
            fetcher = champion_map_fetcher or fetch_ddragon_champion_map
            try:
                champion_id_map = fetcher()
            except Exception:
                champion_id_map = None
        if champion_id_map and champ_id in champion_id_map:
            return champion_id_map[champ_id]
        return (None, None)

    for raw_cfg in config["players"]:
        p_cfg = {"riot_id": raw_cfg} if isinstance(raw_cfg, str) else dict(raw_cfg)
        riot_id = str(p_cfg.get("riot_id") or "")
        key = safe_player_key(riot_id)
        configured_keys.append(key)

        # A player who joins late only counts games from their "joined" time
        p_start_epoch = start_epoch
        if p_cfg.get("joined"):
            try:
                joined_dt = parse_config_datetime(str(p_cfg["joined"]), tz)
                p_start_epoch = max(start_epoch, int(joined_dt.timestamp()))
            except (ValueError, TypeError):
                pass
        p_start_ms = p_start_epoch * 1000

        p_state = state["players"].setdefault(
            key,
            {
                "riot_id": riot_id,
                "profile_icon_id": None,
                "snapshots": [],
                "games": {},
                "skipped_match_ids": [],
                "update_error": None,
                "in_game": None,
                "finalized": False,
                "finalized_at": None,
            },
        )
        p_state["riot_id"] = riot_id
        p_state.setdefault("profile_icon_id", None)
        p_state.setdefault("in_game", None)
        p_state.setdefault("finalized", False)
        p_state.setdefault("finalized_at", None)

        if is_final_run and p_state.get("finalized"):
            continue

        try:
            game_name, tag_line = parse_riot_id(riot_id)
            account = client.get_account_by_riot_id(game_name, tag_line)
            if not isinstance(account, dict):
                raise RiotAPIError("Unexpected account response from Riot API")
            puuid = account.get("puuid")
            if not isinstance(puuid, str) or not puuid:
                raise RiotAPIError("Unexpected account response: missing puuid")

            try:
                summoner = client.get_summoner_by_puuid(puuid)
                if isinstance(summoner, dict):
                    icon_id = summoner.get("profileIconId")
                    if isinstance(icon_id, int) and not isinstance(icon_id, bool):
                        p_state["profile_icon_id"] = icon_id
            except Exception:
                pass  # Keep cached profile_icon_id; never cause a player error or affect ranks/games/scoring

            rank_entry = client.get_solo_rank_by_puuid(puuid, queue_type)
            new_snap = _snapshot_from_rank_entry(rank_entry, now_dt, is_final=is_final_run)
            run_rank_cache[puuid] = new_snap["score"]

            snapshots: list[dict[str, Any]] = p_state.setdefault("snapshots", [])
            if not snapshots or _snapshot_signature(snapshots[-1]) != _snapshot_signature(new_snap):
                snapshots.append(new_snap)

            failed_matches: list[str] = []
            if phase in ("active", "finished"):
                match_ids = client.get_match_ids(puuid, queue_id, p_start_epoch, end_epoch)
                known_games: dict[str, Any] = p_state.setdefault("games", {})
                skipped_list: list[str] = p_state.setdefault("skipped_match_ids", [])
                skipped_set = set(skipped_list)

                candidate_ids: list[str] = list(match_ids)
                seen_candidates = set(candidate_ids)
                for saved_id, saved_rec in known_games.items():
                    if saved_id not in seen_candidates and _game_needs_details_backfill(saved_rec):
                        candidate_ids.append(saved_id)
                        seen_candidates.add(saved_id)
                lobby_backfill_ids = [
                    saved_id
                    for saved_id, saved_rec in sorted(
                        known_games.items(),
                        key=lambda kv: -int(kv[1].get("game_start_ms", 0)),
                    )
                    if saved_id not in seen_candidates and _game_needs_lobby_lookup(saved_rec)
                ]
                for saved_id in lobby_backfill_ids:
                    candidate_ids.append(saved_id)
                    seen_candidates.add(saved_id)

                for match_id in candidate_ids:
                    if match_id in skipped_set:
                        continue
                    is_known = match_id in known_games
                    needs_details = (not is_known) or _game_needs_details_backfill(known_games[match_id])
                    needs_lobby = (not is_known) or _game_needs_lobby_lookup(known_games[match_id])
                    if is_known and not needs_details and not needs_lobby:
                        continue

                    if is_known and not needs_details and needs_lobby:
                        # Lobby-only backfill: respect 8-game cap and never mark player with error
                        if match_id in run_lobby_cache:
                            l_avg, l_cnt, l_inc = run_lobby_cache[match_id]
                            _apply_lobby_result_to_game(known_games[match_id], l_avg, l_cnt, l_inc)
                            continue
                        if len(lobby_lookups_this_run) >= MAX_LOBBY_LOOKUPS_PER_RUN:
                            continue
                        try:
                            if match_id not in run_match_cache:
                                fetched = client.get_match(match_id)
                                if (
                                    not isinstance(fetched, dict)
                                    or not isinstance(fetched.get("info"), dict)
                                    or not isinstance(fetched["info"].get("participants"), list)
                                ):
                                    raise RiotAPIError("Unexpected match payload from Riot API")
                                run_match_cache[match_id] = fetched
                            participants = run_match_cache[match_id]["info"]["participants"]
                            lobby_lookups_this_run.add(match_id)
                            l_avg, l_cnt, l_inc = _lookup_match_lobby_ranks(
                                client, participants, queue_type, run_rank_cache, min_ranked
                            )
                            run_lobby_cache[match_id] = (l_avg, l_cnt, l_inc)
                            _apply_lobby_result_to_game(known_games[match_id], l_avg, l_cnt, l_inc)
                        except RiotAuthError:
                            raise
                        except Exception:
                            existing_rec = known_games[match_id]
                            _apply_lobby_result_to_game(
                                existing_rec,
                                existing_rec.get("lobby_avg"),
                                int(existing_rec.get("lobby_ranked", 0) or 0),
                                True,
                            )
                        continue

                    try:
                        if match_id not in run_match_cache:
                            fetched = client.get_match(match_id)
                            if (
                                not isinstance(fetched, dict)
                                or not isinstance(fetched.get("info"), dict)
                                or not isinstance(fetched["info"].get("participants"), list)
                            ):
                                raise RiotAPIError("Unexpected match payload from Riot API")
                            run_match_cache[match_id] = fetched

                        match_data = run_match_cache[match_id]
                        info = match_data["info"]
                        participants = info["participants"]

                        if is_known:
                            record = _extract_player_game(match_id, match_data, puuid)
                            if record is not None:
                                existing_rec = known_games[match_id]
                                for dk in _DETAIL_KEYS:
                                    if dk not in existing_rec:
                                        existing_rec[dk] = record[dk]
                                if isinstance(existing_rec.get("opponent"), dict) and isinstance(record.get("opponent"), dict):
                                    for opp_k in ("items", "role_bound_item"):
                                        if opp_k not in existing_rec["opponent"]:
                                            existing_rec["opponent"][opp_k] = record["opponent"][opp_k]
                            if _game_needs_lobby_lookup(known_games[match_id]):
                                if match_id in run_lobby_cache:
                                    l_avg, l_cnt, l_inc = run_lobby_cache[match_id]
                                    _apply_lobby_result_to_game(known_games[match_id], l_avg, l_cnt, l_inc)
                                elif len(lobby_lookups_this_run) < MAX_LOBBY_LOOKUPS_PER_RUN:
                                    lobby_lookups_this_run.add(match_id)
                                    l_avg, l_cnt, l_inc = _lookup_match_lobby_ranks(
                                        client, participants, queue_type, run_rank_cache, min_ranked
                                    )
                                    run_lobby_cache[match_id] = (l_avg, l_cnt, l_inc)
                                    _apply_lobby_result_to_game(known_games[match_id], l_avg, l_cnt, l_inc)
                            continue

                        if _is_remake(info, participants):
                            skipped_list.append(match_id)
                            skipped_set.add(match_id)
                            continue

                        game_start_ms = int(info.get("gameStartTimestamp") or info.get("gameCreation") or 0)
                        match_queue = int(info.get("queueId", 0) or 0)
                        if match_queue != queue_id or not (p_start_ms <= game_start_ms <= end_ms):
                            skipped_list.append(match_id)
                            skipped_set.add(match_id)
                            continue

                        record = _extract_player_game(match_id, match_data, puuid)
                        if record is not None:
                            known_games[match_id] = record
                            if match_id in run_lobby_cache:
                                l_avg, l_cnt, l_inc = run_lobby_cache[match_id]
                                _apply_lobby_result_to_game(record, l_avg, l_cnt, l_inc)
                            elif len(lobby_lookups_this_run) < MAX_LOBBY_LOOKUPS_PER_RUN:
                                lobby_lookups_this_run.add(match_id)
                                l_avg, l_cnt, l_inc = _lookup_match_lobby_ranks(
                                    client, participants, queue_type, run_rank_cache, min_ranked
                                )
                                run_lobby_cache[match_id] = (l_avg, l_cnt, l_inc)
                                _apply_lobby_result_to_game(record, l_avg, l_cnt, l_inc)
                    except RiotAuthError:
                        raise
                    except Exception:
                        failed_matches.append(match_id)
                        continue

            if failed_matches:
                p_state["update_error"] = (
                    f"Couldn't update ({len(failed_matches)} match(es) failed; will retry)"
                )
            else:
                p_state["update_error"] = None
                if is_final_run:
                    p_state["finalized"] = True
                    p_state["finalized_at"] = now_dt.isoformat()

            if phase == "active":
                if live_lookups_disabled:
                    p_state["in_game"] = None
                else:
                    try:
                        active_game = client.get_active_game_by_puuid(puuid)
                        p_state["in_game"] = _extract_in_game(
                            active_game=active_game,
                            puuid=puuid,
                            platform=t_cfg["platform"],
                            queue_id=queue_id,
                            known_games=p_state.get("games", {}),
                            checked_ms=checked_ms,
                            resolve_champion=resolve_champion,
                        )
                    except RiotAuthError:
                        live_lookups_disabled = True
                        p_state["in_game"] = None
                        print("Live game lookup unauthorized (401/403); skipping live lookups for this run.")
                    except Exception:
                        p_state["in_game"] = None
            else:
                p_state["in_game"] = None

        except RiotAuthError:
            # Stop immediately without modifying saved files on disk
            raise
        except Exception as exc:
            p_state["update_error"] = f"Couldn't update ({exc})"

    if is_final_run and all(
        state["players"].get(k, {}).get("finalized") is True for k in configured_keys
    ):
        state["frozen"] = True
        state["frozen_at"] = now_dt.isoformat()

    payload = build_site_payload(config, state, now_dt, start_dt, end_dt, phase)
    write_json_if_changed(state_path, state)
    write_site_files(output_path, payload)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LoL Climb Race tracker")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--state", default=os.path.join("data", "state.json"), help="Path to state.json")
    parser.add_argument("--output", default=os.path.join("site", "data.json"), help="Path to site data.json (games.json is written next to it)")
    args = parser.parse_args(argv)

    api_key = os.environ.get("RIOT_API_KEY", "").strip()
    try:
        run_tracker(args.config, args.state, args.output, api_key)
    except RiotAuthError as exc:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(
                "::error::Riot API key is invalid or expired. "
                "Replace RIOT_API_KEY in GitHub repository secrets and re-run.",
                file=sys.stderr,
            )
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
