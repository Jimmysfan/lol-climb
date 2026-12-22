from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
import json
import math
import os
import re
import sys
import time as time_module
from typing import Any, Callable
import urllib.error
import urllib.request

from tracker import (
    APEX_TIERS,
    TIER_BASE,
    _rank_boards,
    _window_rank_delta,
    games_json_path,
    get_timezone,
    load_json_file,
    normalize_ddragon_champion,
    parse_config_datetime,
    write_json_if_changed,
)

SITE_URL = "https://jimmysfan.github.io/lol-climb/"
WEBHOOK_USERNAME = "LoL Climb Race"
USER_AGENT = "LoLClimbRace/1.0"
DDRAGON_FALLBACK_VERSION = "16.24.1"
DDRAGON_VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"

COLORS = {
    "gold": 0xD4A84F,
    "green": 0x34C77B,
    "red": 0xE55353,
    "blue": 0x5B9CF5,
    "purple": 0xB07CF0,
    "silver": 0x94A3B3,
    "orange": 0xE0913A,
}

POST_ORDER = [
    "final_results",
    "last_call",
    "new_leader",
    "placements",
    "rank_change",
    "standout_games",
    "streaks",
    "daily_recap",
]

OLD_GAME_SECONDS = 3 * 3600
CARRY_LEAD_COOLDOWN_SECONDS = 3 * 3600
RANK_BOUNCE_COOLDOWN_SECONDS = 12 * 3600
MAX_EMBEDS_PER_MESSAGE = 10
MAX_CHARS_PER_MESSAGE = 5500

DEFAULT_DISCORD_CONFIG: dict[str, Any] = {
    "enabled": True,
    "recap_time": "23:30",
    "last_call_hours": 24,
    "streak_steps": [3, 5, 7, 10],
    "great_game": 9.5,
    "rough_game": 1.0,
    "new_leader": True,
    "rank_change": True,
    "daily_recap": True,
    "final_results": True,
    "streaks": True,
    "standout_games": True,
    "placements": True,
    "last_call": True,
}


def resolve_discord_config(config: dict[str, Any]) -> dict[str, Any]:
    """Merge user discord settings over defaults."""
    raw = config.get("discord") if isinstance(config.get("discord"), dict) else {}
    merged = dict(DEFAULT_DISCORD_CONFIG)
    for key, default_val in DEFAULT_DISCORD_CONFIG.items():
        if key in raw and raw[key] is not None:
            merged[key] = raw[key]
    return merged


CHAMPION_NAMES = {
    "AurelionSol": "Aurelion Sol", "Belveth": "Bel'Veth", "Chogath": "Cho'Gath", "DrMundo": "Dr. Mundo",
    "FiddleSticks": "Fiddlesticks", "JarvanIV": "Jarvan IV", "KSante": "K'Sante", "Kaisa": "Kai'Sa",
    "KaiSa": "Kai'Sa", "Khazix": "Kha'Zix", "KogMaw": "Kog'Maw", "Leblanc": "LeBlanc",
    "MonkeyKing": "Wukong", "Nunu": "Nunu & Willump", "RekSai": "Rek'Sai", "Renata": "Renata Glasc",
    "Velkoz": "Vel'Koz",
}


def champion_display_name(champion: str | None) -> str:
    """Turn Riot's internal champion ID (LeeSin, Kaisa) into the name players know."""
    raw = str(champion or "Unknown")
    if raw in CHAMPION_NAMES:
        return CHAMPION_NAMES[raw]
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw)


def player_short_name(player: dict[str, Any]) -> str:
    """Return the Riot ID game name without the #tag."""
    riot_id = player.get("riot_id") or player.get("key") or "Unknown"
    return str(riot_id).split("#", 1)[0].strip()


def escape_discord_text(text: str) -> str:
    """Escape Discord markdown characters and neutralize @ mentions."""
    if not text:
        return ""
    out = str(text)
    for ch in ("\\", "*", "_", "`", "~", "|", ">"):
        out = out.replace(ch, "\\" + ch)
    out = out.replace("@", "@\u200b")
    return out


def escape_codeblock_text(text: str) -> str:
    """Keep text safe inside a fenced code block without breaking alignment."""
    if not text:
        return ""
    out = str(text).replace("```", "`\u200b`\u200b`")
    return out.replace("@", "@\u200b")


def format_signed_lp(lp: int | float) -> str:
    """Format LP with an explicit + or - sign."""
    val = int(round(lp))
    if val >= 0:
        return f"+{val} LP"
    return f"{val} LP"


def format_tier_div(rank: dict[str, Any] | None) -> str:
    """Format a rank as 'Tier Div' (or 'Tier' for Apex tiers)."""
    if not rank or not rank.get("tier"):
        return ""
    tier = str(rank["tier"]).upper()
    tier_title = tier.title()
    div = rank.get("division") or ""
    if tier in APEX_TIERS or not div:
        return tier_title
    return f"{tier_title} {div}"


def format_rank_with_lp(rank: dict[str, Any] | None) -> str:
    """Format a rank including its LP if known."""
    base = format_tier_div(rank)
    if not base or not rank:
        return ""
    lp = rank.get("lp")
    if lp is None:
        return base
    return f"{base} {int(lp)} LP"


def fetch_ddragon_version(timeout: int = 5) -> str | None:
    """Fetch the latest Data Dragon version, returning None on failure."""
    req = urllib.request.Request(
        DDRAGON_VERSIONS_URL,
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list) and data and isinstance(data[0], str):
            return data[0]
    except Exception:
        return None
    return None


def champion_thumbnail_url(version: str | None, champion: str | None) -> str | None:
    """Return the Data Dragon champion square icon URL, or None if unavailable."""
    if not version or not champion:
        return None
    slug = normalize_ddragon_champion(champion)
    if not slug:
        return None
    return f"https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{slug}.png"


def profile_thumbnail_url(version: str | None, icon_id: int | None) -> str | None:
    """Return the Data Dragon profile icon URL, or None if unavailable."""
    if not version or icon_id is None:
        return None
    return f"https://ddragon.leagueoflegends.com/cdn/{version}/img/profileicon/{int(icon_id)}.png"


def build_embed(
    title: str,
    color: int,
    description: str = "",
    fields: list[tuple[str, str]] | None = None,
    thumbnail_url: str | None = None,
    footer_text: str | None = None,
) -> dict[str, Any]:
    """Build a Discord embed dictionary following the race layout."""
    embed: dict[str, Any] = {
        "title": title,
        "url": SITE_URL,
        "color": color,
    }
    if description:
        embed["description"] = description
    if fields:
        embed["fields"] = [
            {"name": name, "value": value, "inline": True}
            for name, value in fields[:3]
            if name and value
        ]
    if thumbnail_url:
        embed["thumbnail"] = {"url": thumbnail_url}
    if footer_text:
        embed["footer"] = {"text": footer_text}
    return embed


def embed_char_count(embed: dict[str, Any]) -> int:
    """Count characters Discord counts toward the 6,000-char message limit."""
    total = len(embed.get("title", "")) + len(embed.get("description", ""))
    for field in embed.get("fields", []):
        total += len(field.get("name", "")) + len(field.get("value", ""))
    footer = embed.get("footer")
    if isinstance(footer, dict):
        total += len(footer.get("text", ""))
    return total


def pack_batches(events: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Sort events in canonical order and split into <=10 embed, <=5500 char batches."""
    order_index = {name: idx for idx, name in enumerate(POST_ORDER)}
    ordered = sorted(
        events,
        key=lambda ev: (order_index.get(ev["type"], 999), ev.get("sort_key", 0)),
    )
    batches: list[list[dict[str, Any]]] = []
    current_batch: list[dict[str, Any]] = []
    current_chars = 0

    for ev in ordered:
        chars = embed_char_count(ev["embed"])
        if current_batch and (
            len(current_batch) >= MAX_EMBEDS_PER_MESSAGE
            or current_chars + chars > MAX_CHARS_PER_MESSAGE
        ):
            batches.append(current_batch)
            current_batch = []
            current_chars = 0
        current_batch.append(ev)
        current_chars += chars

    if current_batch:
        batches.append(current_batch)
    return batches


def build_webhook_payload(
    embeds: list[dict[str, Any]],
    footer_text: str | None = None,
) -> dict[str, Any]:
    """Wrap embeds into a safe Discord webhook JSON payload."""
    final_embeds = []
    for index, embed in enumerate(embeds):
        copy_embed = dict(embed)
        # Discord merges cards that share a link into one and drops the rest,
        # so each card in a message gets its own address
        if index > 0 and copy_embed.get("url"):
            copy_embed["url"] = f"{copy_embed['url']}#card-{index + 1}"
        if footer_text:
            copy_embed["footer"] = {"text": footer_text}
        final_embeds.append(copy_embed)
    return {
        "username": WEBHOOK_USERNAME,
        "allowed_mentions": {"parse": []},
        "embeds": final_embeds,
    }


def _append_wait_true(url: str) -> str:
    if "wait=true" in url:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}wait=true"


def send_webhook_payload(
    webhook_url: str,
    payload: dict[str, Any],
    sleep_fn: Callable[[float], None] = time_module.sleep,
) -> bool:
    """POST a payload to Discord with ?wait=true, 429 retries, and zero URL leakage."""
    if not re.match(r"^https://[a-z.]*discord(app)?\.com/api/(v\d+/)?webhooks/\S+$", webhook_url):
        print("::warning::DISCORD_WEBHOOK_URL is not a Discord webhook address.")
        return False
    target_url = _append_wait_true(webhook_url)
    body = json.dumps(payload).encode("utf-8")

    for attempt in range(3):
        req = urllib.request.Request(
            target_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    return True
                print(f"Discord webhook returned unexpected status {resp.status}.")
                return False
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw_body = ""
            try:
                raw_body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            if status in (401, 404):
                print(f"::warning::Discord webhook returned HTTP {status} and no longer works.")
                return False
            if status == 429 and attempt < 2:
                delay = 1.0
                try:
                    parsed = json.loads(raw_body)
                    if isinstance(parsed, dict) and parsed.get("retry_after") is not None:
                        delay = float(parsed["retry_after"])
                except Exception:
                    header_val = exc.headers.get("Retry-After") if exc.headers else None
                    if header_val:
                        try:
                            delay = float(header_val)
                        except ValueError:
                            pass
                delay = min(max(delay, 0.1), 10.0)
                sleep_fn(delay)
                continue
            print(f"Discord webhook request failed with HTTP {status}.")
            return False
        except (urllib.error.URLError, TimeoutError, OSError):
            print("Discord webhook request failed due to a network or timeout error.")
            return False
        except Exception:
            # Never print the original error, since it can contain the webhook address
            print("Discord webhook request failed unexpectedly.")
            return False

    return False


def _streak_milestone(count: int, steps: list[int]) -> int | None:
    """Return the highest reached streak milestone <= count."""
    if count <= 0 or not steps:
        return None
    sorted_steps = sorted(int(s) for s in steps if int(s) > 0)
    if not sorted_steps or count < sorted_steps[0]:
        return None
    best = None
    for s in sorted_steps:
        if count >= s:
            best = s
    max_step = sorted_steps[-1]
    if count > max_step:
        step = max_step + 5
        while step <= count:
            best = step
            step += 5
    return best


def _streak_start_id(recent_games: list[Any], count: int) -> str | None:
    """Match ID of the first game in the current streak (recent_games is newest first)."""
    if count <= 0 or len(recent_games) < count:
        return None
    first = recent_games[count - 1]
    return first.get("match_id") if isinstance(first, dict) else None


def _player_top_champ_thumb(
    player: dict[str, Any],
    dd_version: str | None,
) -> str | None:
    top_champs = player.get("top_champions") or []
    if top_champs and isinstance(top_champs[0], dict):
        champ = top_champs[0].get("ddragon_champion") or top_champs[0].get("champion")
        url = champion_thumbnail_url(dd_version, champ)
        if url:
            return url
    return profile_thumbnail_url(dd_version, player.get("profile_icon_id"))


def _initial_player_snapshot(player: dict[str, Any], streak_steps: list[int]) -> dict[str, Any]:
    curr = player.get("current_rank")
    stats = player.get("stats") or {}
    cs = int(stats.get("current_streak") or 0)
    streak_type = "win" if cs > 0 else ("loss" if cs < 0 else None)
    milestone = _streak_milestone(abs(cs), streak_steps) if cs != 0 else None
    seen_games = [
        g["match_id"]
        for g in (player.get("recent_games") or [])
        if isinstance(g, dict) and g.get("match_id")
    ]
    return {
        "ever_ranked": curr is not None,
        "last_tier": curr.get("tier") if isinstance(curr, dict) else None,
        "last_rank_display": format_tier_div(curr),
        "last_streak_type": streak_type,
        "last_streak_milestone": milestone,
        "last_streak_id": _streak_start_id(player.get("recent_games") or [], abs(cs)) if cs else None,
        "seen_games": seen_games,
        "tier_cooldowns": {},
    }


def build_initial_discord_state(
    site_data: dict[str, Any],
    cfg: dict[str, Any],
    now_epoch: float,
) -> dict[str, Any]:
    """Create a silent baseline discord state from the current tournament snapshot."""
    players_list = site_data.get("players") or []
    lp_board, carry_board, _ = _rank_boards(players_list)

    lp_leaders = [
        row for row in lp_board
        if row.get("eligible") and row.get("place") == 1 and (row.get("net_lp") or 0) > 0
    ]
    carry_leaders = [
        row for row in carry_board
        if row.get("eligible") and row.get("place") == 1 and row.get("carry_score") is not None
    ]

    players_state = {
        p["key"]: _initial_player_snapshot(p, cfg["streak_steps"])
        for p in players_list
        if p.get("key")
    }

    frozen = bool(site_data.get("frozen"))
    return {
        "version": 1,
        "initialized": True,
        "posted_ids": [],
        "players": players_state,
        "leaders": {
            "lp_leader_key": lp_leaders[0]["key"] if len(lp_leaders) == 1 else None,
            "carry_leader_key": carry_leaders[0]["key"] if len(carry_leaders) == 1 else None,
            "last_carry_post_epoch": now_epoch if len(carry_leaders) == 1 else 0.0,
        },
        "last_recap_at": now_epoch,
        "last_recap_date": None,
        "last_call_posted": frozen,
        "final_results_posted": frozen,
    }


def _parse_recap_time(value: str) -> time:
    try:
        parts = str(value).strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except Exception:
        return time(23, 30)


def _format_standings_block(
    site_data: dict[str, Any],
    lp_board: list[dict[str, Any]],
) -> str:
    players_by_key = {p["key"]: p for p in (site_data.get("players") or []) if p.get("key")}
    qualified_rows: list[tuple[str, str, str, str]] = []
    unqualified_rows: list[tuple[str, str, str]] = []

    for row in lp_board:
        key = row["key"]
        p = players_by_key.get(key, {})
        raw_name = player_short_name(p or row)
        safe_name = escape_codeblock_text(raw_name)
        if row.get("eligible"):
            place_str = str(row["place"]) if row.get("place") is not None else "-"
            lp_str = format_signed_lp(row["net_lp"]) if row.get("net_lp") is not None else "Unranked"
            cs = p.get("carry_score")
            cs_str = f"{cs:.1f}" if cs is not None else "-"
            qualified_rows.append((place_str, safe_name, lp_str, cs_str))
        else:
            if p.get("current_rank") is None:
                status_str = "Unranked"
            else:
                status_str = p.get("eligibility_progress") or "Not qualified"
            unqualified_rows.append(("-", safe_name, status_str))

    all_names = [r[1] for r in qualified_rows] + [r[1] for r in unqualified_rows]
    name_w = max([len(n) for n in all_names] + [6])
    lp_w = max([len(r[2]) for r in qualified_rows] + [6])

    lines = []
    for place_s, name_s, lp_s, cs_s in qualified_rows:
        lines.append(f"{place_s:<3} {name_s:<{name_w}}  {lp_s:>{lp_w}}  {cs_s:>4}")
    for place_s, name_s, status_s in unqualified_rows:
        lines.append(f"{place_s:<3} {name_s:<{name_w}}  {status_s}")
    if not lines:
        return ""
    return "```\n" + "\n".join(lines) + "\n```"


def _collect_new_leader_events(
    site_data: dict[str, Any],
    discord_state: dict[str, Any],
    cfg: dict[str, Any],
    dd_version: str | None,
    now_epoch: float,
) -> list[dict[str, Any]]:
    if not cfg.get("new_leader", True) or site_data.get("frozen") or site_data.get("phase") == "warmup":
        return []

    events: list[dict[str, Any]] = []
    players_list = site_data.get("players") or []
    players_by_key = {p["key"]: p for p in players_list if p.get("key")}
    lp_board, carry_board, _ = _rank_boards(players_list)
    leaders_state = discord_state.setdefault("leaders", {})

    # 1a. LP leader
    eligible_lp = [r for r in lp_board if r.get("eligible") and r.get("net_lp") is not None]
    lp_first = [r for r in eligible_lp if r.get("place") == 1 and r["net_lp"] > 0]
    if len(lp_first) == 1:
        leader_row = lp_first[0]
        leader_key = leader_row["key"]
        prev_key = leaders_state.get("lp_leader_key")
        if leader_key != prev_key:
            p = players_by_key[leader_key]
            name = escape_discord_text(player_short_name(p))
            stats = p.get("stats") or {}
            record_str = f"{stats.get('wins', 0)}W {stats.get('losses', 0)}L"
            if prev_key is None:
                line = "First to lead the LP race."
            else:
                prev_player = players_by_key.get(prev_key, {"key": prev_key})
                prev_name = escape_discord_text(player_short_name(prev_player))
                line = f"Passed {prev_name} for 1st in LP climbed."
            fields: list[tuple[str, str]] = [
                ("LP climbed", format_signed_lp(leader_row["net_lp"])),
                ("Record", record_str),
            ]
            others = [r for r in eligible_lp if r["key"] != leader_key]
            if others:
                lead_lp = int(round(leader_row["net_lp"] - others[0]["net_lp"]))
                fields.append(("Ahead by", f"{lead_lp} LP"))

            event_id = f"new_leader:lp:{leader_key}:{int(now_epoch)}"
            embed = build_embed(
                title=f"{name} takes the lead",
                color=COLORS["gold"],
                description=line,
                fields=fields,
                thumbnail_url=_player_top_champ_thumb(p, dd_version),
            )

            def apply_lp(st: dict[str, Any], k: str = leader_key) -> None:
                st.setdefault("leaders", {})["lp_leader_key"] = k

            events.append({"type": "new_leader", "id": event_id, "embed": embed, "apply_state": apply_lp, "sort_key": 0})

    # 1b. Carry Score leader
    eligible_carry = [r for r in carry_board if r.get("eligible") and r.get("carry_score") is not None]
    carry_first = [r for r in eligible_carry if r.get("place") == 1]
    if len(carry_first) == 1:
        leader_row = carry_first[0]
        leader_key = leader_row["key"]
        prev_key = leaders_state.get("carry_leader_key")
        last_carry_ts = float(leaders_state.get("last_carry_post_epoch") or 0.0)
        others = [r for r in eligible_carry if r["key"] != leader_key]
        lead_margin = None
        if others:
            lead_margin = round(float(leader_row["carry_score"]), 1) - round(float(others[0]["carry_score"]), 1)
        enough_margin = (lead_margin is None) or (round(lead_margin, 1) >= 0.1)

        if (
            leader_key != prev_key
            and enough_margin
            and (now_epoch - last_carry_ts >= CARRY_LEAD_COOLDOWN_SECONDS)
        ):
            p = players_by_key[leader_key]
            name = escape_discord_text(player_short_name(p))
            stats = p.get("stats") or {}
            record_str = f"{stats.get('wins', 0)}W {stats.get('losses', 0)}L"
            if prev_key is None:
                line = "First to lead Carry Score."
            else:
                prev_player = players_by_key.get(prev_key, {"key": prev_key})
                prev_name = escape_discord_text(player_short_name(prev_player))
                line = f"Passed {prev_name} for 1st in Carry Score."
            fields = [
                ("Carry Score", f"{float(leader_row['carry_score']):.1f}"),
                ("Record", record_str),
            ]
            if lead_margin is not None:
                fields.append(("Ahead by", f"{lead_margin:.1f}"))

            event_id = f"new_leader:carry:{leader_key}:{int(now_epoch)}"
            embed = build_embed(
                title=f"{name} takes the Carry Score lead",
                color=COLORS["gold"],
                description=line,
                fields=fields,
                thumbnail_url=_player_top_champ_thumb(p, dd_version),
            )

            def apply_carry(st: dict[str, Any], k: str = leader_key, ts: float = now_epoch) -> None:
                ld = st.setdefault("leaders", {})
                ld["carry_leader_key"] = k
                ld["last_carry_post_epoch"] = ts

            events.append({"type": "new_leader", "id": event_id, "embed": embed, "apply_state": apply_carry, "sort_key": 1})

    return events


def _collect_player_events(
    site_data: dict[str, Any],
    discord_state: dict[str, Any],
    cfg: dict[str, Any],
    dd_version: str | None,
    now_epoch: float,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    players_state = discord_state.setdefault("players", {})
    posted_ids = set(discord_state.get("posted_ids") or [])

    for player in site_data.get("players") or []:
        key = player.get("key")
        if not key:
            continue

        # New player added after initial run starts silently
        if key not in players_state:
            players_state[key] = _initial_player_snapshot(player, cfg["streak_steps"])
            continue

        p_state = players_state[key]
        name = escape_discord_text(player_short_name(player))
        curr_rank = player.get("current_rank")
        start_rank = player.get("start_rank")
        stats = player.get("stats") or {}
        profile_thumb = profile_thumbnail_url(dd_version, player.get("profile_icon_id"))
        placed_this_run = False

        # Placements done
        if not p_state.get("ever_ranked") and isinstance(curr_rank, dict) and curr_rank.get("tier"):
            placed_this_run = True
            if cfg.get("placements", True):
                tier_div = format_tier_div(curr_rank)
                full_disp = format_rank_with_lp(curr_rank)
                wins = int(stats.get("wins") or 0)
                losses = int(stats.get("losses") or 0)
                if wins + losses == 5:
                    line = f"Won {wins} of 5 placements. Their climb starts now from {full_disp}."
                else:
                    line = f"Their climb starts now from {full_disp}."
                event_id = f"placements:{key}:{curr_rank.get('tier')}"
                if event_id not in posted_ids:
                    embed = build_embed(
                        title=f"{name} placed {tier_div}",
                        color=COLORS["silver"],
                        description=line,
                        thumbnail_url=profile_thumb,
                    )

                    def apply_place(
                        st: dict[str, Any],
                        pk: str = key,
                        t: str = curr_rank["tier"],
                        disp: str = tier_div,
                    ) -> None:
                        ps = st["players"][pk]
                        ps["ever_ranked"] = True
                        ps["last_tier"] = t
                        ps["last_rank_display"] = disp

                    events.append({"type": "placements", "id": event_id, "embed": embed, "apply_state": apply_place, "sort_key": 0})
            else:
                p_state["ever_ranked"] = True
                p_state["last_tier"] = curr_rank["tier"]
                p_state["last_rank_display"] = format_tier_div(curr_rank)

        # Rank-up / demotion (tier change only)
        if not placed_this_run and p_state.get("ever_ranked") and isinstance(curr_rank, dict) and curr_rank.get("tier"):
            prev_tier = p_state.get("last_tier")
            curr_tier = curr_rank["tier"]
            curr_tier_div = format_tier_div(curr_rank)
            if prev_tier and curr_tier != prev_tier:
                direction_key = f"{prev_tier}->{curr_tier}"
                cooldowns = p_state.get("tier_cooldowns") or {}
                last_dir_epoch = float(cooldowns.get(direction_key) or 0.0)
                if cfg.get("rank_change", True) and (now_epoch - last_dir_epoch >= RANK_BOUNCE_COOLDOWN_SECONDS):
                    is_up = TIER_BASE.get(curr_tier, 0) > TIER_BASE.get(prev_tier, 0)
                    title = (
                        f"{name} hit {curr_tier.title()}"
                        if is_up
                        else f"{name} dropped to {curr_tier.title()}"
                    )
                    prev_disp = p_state.get("last_rank_display") or prev_tier.title()
                    line = f"{prev_disp} to {curr_tier_div}."
                    start_disp = format_tier_div(start_rank)
                    if start_disp:
                        line += f" Started at {start_disp}."
                    color = COLORS["green"] if is_up else COLORS["red"]
                    event_id = f"rank_change:{key}:{direction_key}:{int(now_epoch)}"
                    embed = build_embed(
                        title=title,
                        color=color,
                        description=line,
                        thumbnail_url=profile_thumb,
                    )

                    def apply_rank(
                        st: dict[str, Any],
                        pk: str = key,
                        t: str = curr_tier,
                        disp: str = curr_tier_div,
                        dkey: str = direction_key,
                        ts: float = now_epoch,
                    ) -> None:
                        ps = st["players"][pk]
                        ps["last_tier"] = t
                        ps["last_rank_display"] = disp
                        ps.setdefault("tier_cooldowns", {})[dkey] = ts

                    events.append({"type": "rank_change", "id": event_id, "embed": embed, "apply_state": apply_rank, "sort_key": 0})
                else:
                    # Keep tracked tier current even when suppressed by bounce cooldown or toggle
                    p_state["last_tier"] = curr_tier
                    p_state["last_rank_display"] = curr_tier_div
            else:
                p_state["last_rank_display"] = curr_tier_div

        # Standout games
        seen_games = set(p_state.get("seen_games") or [])
        recent_games = player.get("recent_games") or []
        if cfg.get("standout_games", True):
            for game in recent_games:
                if not isinstance(game, dict):
                    continue
                match_id = game.get("match_id")
                if not match_id or match_id in seen_games:
                    continue
                game_end_ms = game.get("game_end_ms")
                if not game_end_ms:
                    continue
                game_end_epoch = float(game_end_ms) / 1000.0
                if now_epoch - game_end_epoch > OLD_GAME_SECONDS:
                    continue

                pentakills = int(game.get("pentakills") or 0)
                cs = game.get("carry_score")
                title = None
                color = COLORS["purple"]
                if pentakills > 0:
                    title = f"{name} got a pentakill"
                elif cs is not None and float(cs) >= float(cfg["great_game"]):
                    title = f"{name} popped off"
                elif cs is not None and float(cs) <= float(cfg["rough_game"]):
                    title = f"{name} had a rough one"
                    color = COLORS["red"]

                if title:
                    event_id = f"standout:{key}:{match_id}"
                    if event_id not in posted_ids:
                        k = int(game.get("kills") or 0)
                        d = int(game.get("deaths") or 0)
                        a = int(game.get("assists") or 0)
                        champ = escape_discord_text(champion_display_name(game.get("champion")))
                        minutes = max(1, round(float(game.get("game_duration") or 0) / 60.0))
                        outcome = "win" if game.get("win") else "loss"
                        line = f"{k} / {d} / {a} on {champ}, a {minutes} minute {outcome}."

                        fields: list[tuple[str, str]] = []
                        if cs is not None:
                            cs_val = f"{float(cs):.1f}"
                            if game.get("is_mvp"):
                                cs_val += ", MVP"
                            elif game.get("is_ace"):
                                cs_val += ", ACE"
                            fields.append(("Carry Score", cs_val))
                        perf = game.get("performance")
                        if isinstance(perf, dict) and perf.get("display"):
                            fields.append(("Played like", str(perf["display"])))
                        lp_chg = game.get("lp_change")
                        if lp_chg is not None:
                            fields.append(("LP", format_signed_lp(lp_chg)))

                        dd_champ = game.get("ddragon_champion") or game.get("champion")
                        embed = build_embed(
                            title=title,
                            color=color,
                            description=line,
                            fields=fields,
                            thumbnail_url=champion_thumbnail_url(dd_version, dd_champ),
                        )

                        def apply_game(st: dict[str, Any], pk: str = key, mid: str = match_id) -> None:
                            sg = st["players"][pk].setdefault("seen_games", [])
                            if mid not in sg:
                                sg.append(mid)

                        events.append({"type": "standout_games", "id": event_id, "embed": embed, "apply_state": apply_game, "sort_key": game_end_epoch})

        # Streaks
        if cfg.get("streaks", True) and recent_games:
            latest_end_ms = recent_games[0].get("game_end_ms") if isinstance(recent_games[0], dict) else None
            latest_fresh = bool(latest_end_ms and (now_epoch - float(latest_end_ms) / 1000.0) <= OLD_GAME_SECONDS)
            curr_streak = int(stats.get("current_streak") or 0)
            if latest_fresh and curr_streak != 0:
                streak_type = "win" if curr_streak > 0 else "loss"
                abs_count = abs(curr_streak)
                milestone = _streak_milestone(abs_count, cfg["streak_steps"])
                prev_type = p_state.get("last_streak_type")
                prev_milestone = p_state.get("last_streak_milestone") or 0
                # A streak is identified by its first game, so a new one always counts again
                streak_id = _streak_start_id(recent_games, abs_count)
                if streak_id != p_state.get("last_streak_id"):
                    prev_milestone = 0
                if milestone is not None and (streak_type != prev_type or milestone > int(prev_milestone)):
                    event_id = f"streak:{key}:{streak_type}:{milestone}:{recent_games[0].get('match_id', '')}"
                    if event_id not in posted_ids:
                        title = (
                            f"{name} is on a {abs_count} win streak"
                            if streak_type == "win"
                            else f"{name} has lost {abs_count} in a row"
                        )
                        color = COLORS["green"] if streak_type == "win" else COLORS["red"]
                        line = ""
                        if len(recent_games) >= abs_count:
                            streak_games = recent_games[:abs_count]
                            if all(isinstance(g, dict) and g.get("lp_change") is not None for g in streak_games):
                                total_lp = sum(int(g["lp_change"]) for g in streak_games)
                                line = f"{format_signed_lp(total_lp)} since it started."

                        embed = build_embed(
                            title=title,
                            color=color,
                            description=line,
                            thumbnail_url=profile_thumb,
                        )

                        def apply_streak(
                            st: dict[str, Any],
                            pk: str = key,
                            stype: str = streak_type,
                            ms: int = milestone,
                            sid: str | None = streak_id,
                        ) -> None:
                            ps = st["players"][pk]
                            ps["last_streak_type"] = stype
                            ps["last_streak_milestone"] = ms
                            ps["last_streak_id"] = sid

                        events.append({"type": "streaks", "id": event_id, "embed": embed, "apply_state": apply_streak, "sort_key": 0})

    return events


def _collect_daily_recap_event(
    site_data: dict[str, Any],
    state_data: dict[str, Any] | None,
    discord_state: dict[str, Any],
    cfg: dict[str, Any],
    dd_version: str | None,
    now_epoch: float,
    start_dt: datetime,
    end_dt: datetime,
    tz: Any,
) -> list[dict[str, Any]]:
    if not cfg.get("daily_recap", True) or site_data.get("frozen") or site_data.get("phase") == "warmup":
        return []

    now_dt = datetime.fromtimestamp(now_epoch, tz=tz)
    recap_t = _parse_recap_time(cfg["recap_time"])

    if now_dt.time() >= recap_t:
        recap_date = now_dt.date()
    elif now_dt.time() <= time(3, 0):
        recap_date = now_dt.date() - timedelta(days=1)
    else:
        return []

    if recap_date >= end_dt.date():
        return []
    if discord_state.get("last_recap_date") == recap_date.isoformat():
        return []

    window_start = float(discord_state.get("last_recap_at") or start_dt.timestamp())
    unique_games: dict[str, dict[str, Any]] = {}
    best_game: tuple[float, str, str] | None = None

    players_list = site_data.get("players") or []
    state_players = (state_data or {}).get("players") or {}
    climbs: list[tuple[int, str]] = []
    drops: list[tuple[int, str]] = []

    for p in players_list:
        key = p.get("key")
        if not key:
            continue
        name = player_short_name(p)
        p_window_games = []
        for g in p.get("recent_games") or []:
            if not isinstance(g, dict) or not g.get("match_id") or not g.get("game_end_ms"):
                continue
            end_ep = float(g["game_end_ms"]) / 1000.0
            if window_start < end_ep <= now_epoch:
                unique_games[g["match_id"]] = g
                p_window_games.append(g)
                cs = g.get("carry_score")
                if cs is not None:
                    cs_f = float(cs)
                    if best_game is None or cs_f > best_game[0]:
                        best_game = (cs_f, name, champion_display_name(g.get("champion")))

        # Also check state_data games if >50 games were played in window
        sp = state_players.get(key) or {}
        for mid, sg in (sp.get("games") or {}).items():
            if not isinstance(sg, dict) or not sg.get("game_end_ms"):
                continue
            end_ep = float(sg["game_end_ms"]) / 1000.0
            if window_start < end_ep <= now_epoch and mid not in unique_games:
                unique_games[mid] = sg

        # Compute window LP delta using snapshots if available, else sum of known lp_change
        delta: int | None = None
        snapshots = sp.get("snapshots")
        if isinstance(snapshots, list) and snapshots:
            delta = _window_rank_delta(
                snapshots,
                window_start,
                now_epoch,
                start_dt.timestamp(),
                end_dt.timestamp(),
                p.get("start_rank"),
            )
        elif p_window_games:
            known_deltas = [int(g["lp_change"]) for g in p_window_games if g.get("lp_change") is not None]
            if known_deltas:
                delta = sum(known_deltas)

        if delta is not None:
            if delta > 0:
                climbs.append((delta, name))
            elif delta < 0:
                drops.append((delta, name))

    if not unique_games:
        return []

    lp_board, _, _ = _rank_boards(players_list)
    standings_block = _format_standings_block(site_data, lp_board)
    days_left = max(0, (end_dt.date() - recap_date).days)
    game_word = "game" if len(unique_games) == 1 else "games"
    day_word = "day" if days_left == 1 else "days"
    summary_line = f"{len(unique_games)} {game_word} played. {days_left} {day_word} left."
    description = f"{summary_line}\n{standings_block}" if standings_block else summary_line

    fields: list[tuple[str, str]] = []
    if climbs:
        top_climb, cname = max(climbs, key=lambda x: x[0])
        fields.append(("Biggest climb", f"{escape_discord_text(cname)}, {format_signed_lp(top_climb)}"))
    if drops:
        top_drop, dname = min(drops, key=lambda x: x[0])
        fields.append(("Biggest drop", f"{escape_discord_text(dname)}, {format_signed_lp(top_drop)}"))
    if best_game is not None:
        b_cs, b_name, b_champ = best_game
        fields.append(("Best game", f"{escape_discord_text(b_name)}, {b_cs:.1f} on {escape_discord_text(b_champ)}"))

    event_id = f"daily_recap:{recap_date.isoformat()}"
    if event_id in set(discord_state.get("posted_ids") or []):
        return []

    title = f"Daily recap, {recap_date.strftime('%b')} {recap_date.day}"
    embed = build_embed(
        title=title,
        color=COLORS["blue"],
        description=description,
        fields=fields,
    )

    def apply_recap(st: dict[str, Any], ts: float = now_epoch, d_iso: str = recap_date.isoformat()) -> None:
        st["last_recap_at"] = ts
        st["last_recap_date"] = d_iso

    return [{"type": "daily_recap", "id": event_id, "embed": embed, "apply_state": apply_recap, "sort_key": 0}]


def _collect_last_call_event(
    site_data: dict[str, Any],
    discord_state: dict[str, Any],
    cfg: dict[str, Any],
    now_epoch: float,
    end_dt: datetime,
) -> list[dict[str, Any]]:
    if (
        not cfg.get("last_call", True)
        or site_data.get("frozen")
        or site_data.get("phase") != "active"
        or discord_state.get("last_call_posted")
    ):
        return []

    remaining_hours = (end_dt.timestamp() - now_epoch) / 3600.0
    threshold = float(cfg["last_call_hours"])
    if not (0 < remaining_hours <= threshold):
        return []

    players_list = site_data.get("players") or []
    lp_board, carry_board, _ = _rank_boards(players_list)
    eligible_lp = [r for r in lp_board if r.get("eligible") and r.get("net_lp") is not None]
    eligible_carry = [r for r in carry_board if r.get("eligible") and r.get("carry_score") is not None]

    parts = []
    if eligible_lp:
        top_lp = eligible_lp[0]
        lp_name = escape_discord_text(player_short_name(top_lp))
        lp_first = [r for r in eligible_lp if r.get("place") == 1]
        if len(lp_first) > 1:
            parts.append(f"{lp_name} and {escape_discord_text(player_short_name(lp_first[1]))} are tied for the LP lead")
        elif len(eligible_lp) > 1:
            margin = int(round(top_lp["net_lp"] - eligible_lp[1]["net_lp"]))
            parts.append(f"{lp_name} leads LP by {margin} LP")
        else:
            parts.append(f"{lp_name} leads LP at {format_signed_lp(top_lp['net_lp'])}")

    if eligible_carry:
        top_c = eligible_carry[0]
        c_name = escape_discord_text(player_short_name(top_c))
        c_first = [r for r in eligible_carry if r.get("place") == 1]
        if len(c_first) > 1:
            parts.append(f"{c_name} and {escape_discord_text(player_short_name(c_first[1]))} are tied for Carry Score.")
        elif len(eligible_carry) > 1:
            margin = float(top_c["carry_score"]) - float(eligible_carry[1]["carry_score"])
            parts.append(f"{c_name} leads Carry Score by {margin:.1f}.")
        else:
            parts.append(f"{c_name} leads Carry Score at {float(top_c['carry_score']):.1f}.")

    line = ", ".join(parts) if parts else "Final stretch of the race."
    if line and not line.endswith("."):
        line += "."

    min_games = int((site_data.get("tournament") or {}).get("min_games") or 0)
    need_list = []
    for p in players_list:
        if not p.get("eligible") and min_games > 0:
            games_played = int((p.get("stats") or {}).get("games") or 0)
            rem = max(1, min_games - games_played)
            need_list.append(f"{escape_discord_text(player_short_name(p))} needs {rem} more")

    fields: list[tuple[str, str]] = []
    if need_list:
        fields.append(("Still need games to qualify", ", ".join(need_list)))

    hours_label = math.ceil(remaining_hours)
    embed = build_embed(
        title=f"{hours_label} {'hour' if hours_label == 1 else 'hours'} left",
        color=COLORS["orange"],
        description=line,
        fields=fields,
    )

    def apply_last_call(st: dict[str, Any]) -> None:
        st["last_call_posted"] = True

    return [{"type": "last_call", "id": "last_call", "embed": embed, "apply_state": apply_last_call, "sort_key": 0}]


def _collect_final_results_event(
    site_data: dict[str, Any],
    state_data: dict[str, Any] | None,
    discord_state: dict[str, Any],
    cfg: dict[str, Any],
    dd_version: str | None,
    start_dt: datetime,
    end_dt: datetime,
) -> list[dict[str, Any]]:
    if not cfg.get("final_results", True) or not site_data.get("frozen") or discord_state.get("final_results_posted"):
        return []

    players_list = site_data.get("players") or []
    players_by_key = {p["key"]: p for p in players_list if p.get("key")}
    lp_board, carry_board, _ = _rank_boards(players_list)

    lp_winners = [r for r in lp_board if r.get("eligible") and r.get("place") == 1 and r.get("net_lp") is not None]
    carry_winners = [r for r in carry_board if r.get("eligible") and r.get("place") == 1 and r.get("carry_score") is not None]

    unique_winner_keys = {r["key"] for r in lp_winners} | {r["key"] for r in carry_winners}
    winner_count = len(unique_winner_keys)
    winner_word = "winner" if winner_count == 1 else "winners"

    first_day = start_dt.date()
    shown_start = (site_data.get("tournament") or {}).get("display_start")
    if shown_start:
        try:
            first_day = datetime.fromisoformat(str(shown_start)).date()
        except ValueError:
            pass
    days = max(1, (end_dt.date() - first_day).days + 1)
    unique_mids: set[str] = set()
    state_players = (state_data or {}).get("players") or {}
    for p in players_list:
        for g in p.get("recent_games") or []:
            if isinstance(g, dict) and g.get("match_id"):
                unique_mids.add(g["match_id"])
    for sp in state_players.values():
        if isinstance(sp, dict):
            for mid in (sp.get("games") or {}).keys():
                unique_mids.add(mid)
    total_games = len(unique_mids)
    game_word = "game" if total_games == 1 else "games"

    standings_block = _format_standings_block(site_data, lp_board)
    summary_line = f"{days} days, {total_games} {game_word}, {winner_count} {winner_word}."
    description = f"{summary_line}\n{standings_block}" if standings_block else summary_line

    fields: list[tuple[str, str]] = []
    if lp_winners:
        lp_parts = []
        for r in lp_winners:
            p = players_by_key.get(r["key"], {})
            wname = escape_discord_text(player_short_name(p or r))
            s_disp = format_tier_div(p.get("start_rank"))
            e_disp = format_tier_div(p.get("current_rank"))
            rank_span = f" ({s_disp} to {e_disp})" if s_disp and e_disp else ""
            lp_parts.append(f"{wname}, {format_signed_lp(r['net_lp'])}{rank_span}")
        fields.append(("Most LP climbed", "\n".join(lp_parts)))
    else:
        fields.append(("Most LP climbed", "Nobody qualified"))

    if carry_winners:
        c_parts = []
        for r in carry_winners:
            p = players_by_key.get(r["key"], {})
            wname = escape_discord_text(player_short_name(p or r))
            stats = p.get("stats") or {}
            g_cnt = int(stats.get("games") or 0)
            mvp_cnt = int(stats.get("mvp_count") or 0)
            c_parts.append(f"{wname}, {float(r['carry_score']):.1f} ({g_cnt} games, {mvp_cnt} MVPs)")
        fields.append(("Highest Carry Score", "\n".join(c_parts)))
    else:
        fields.append(("Highest Carry Score", "Nobody qualified"))

    thumb = None
    if lp_winners:
        thumb = _player_top_champ_thumb(players_by_key.get(lp_winners[0]["key"], {}), dd_version)

    embed = build_embed(
        title="The race is over",
        color=COLORS["gold"],
        description=description,
        fields=fields,
        thumbnail_url=thumb,
    )

    def apply_final(st: dict[str, Any]) -> None:
        st["final_results_posted"] = True

    return [{"type": "final_results", "id": "final_results", "embed": embed, "apply_state": apply_final, "sort_key": 0}]


def collect_events(
    config: dict[str, Any],
    site_data: dict[str, Any],
    state_data: dict[str, Any] | None,
    discord_state: dict[str, Any],
    dd_version: str | None,
    now_epoch: float,
) -> list[dict[str, Any]]:
    """Collect all new unsent Discord events for the current run."""
    cfg = resolve_discord_config(config)
    if not cfg.get("enabled", True):
        return []

    t_cfg = config.get("tournament") or site_data.get("tournament") or {}
    tz = get_timezone(t_cfg.get("timezone", "America/Chicago"))
    start_dt = parse_config_datetime(t_cfg.get("start", "2026-12-19 23:05"), tz, is_end=False)
    end_dt = parse_config_datetime(t_cfg.get("end", "2027-01-05 23:59"), tz, is_end=True)

    events: list[dict[str, Any]] = []
    events.extend(_collect_final_results_event(site_data, state_data, discord_state, cfg, dd_version, start_dt, end_dt))
    events.extend(_collect_last_call_event(site_data, discord_state, cfg, now_epoch, end_dt))
    events.extend(_collect_new_leader_events(site_data, discord_state, cfg, dd_version, now_epoch))
    events.extend(_collect_player_events(site_data, discord_state, cfg, dd_version, now_epoch))
    events.extend(_collect_daily_recap_event(site_data, state_data, discord_state, cfg, dd_version, now_epoch, start_dt, end_dt, tz))

    posted_ids = set(discord_state.get("posted_ids") or [])
    return [ev for ev in events if ev["id"] not in posted_ids]


def _restore_full_history(site_data: dict[str, Any], games_data: Any) -> None:
    """Put every race game back into recent_games. data.json only carries the newest 10."""
    all_games = games_data.get("players") if isinstance(games_data, dict) else None
    if not isinstance(all_games, dict):
        return
    for player in site_data.get("players") or []:
        recent = player.get("recent_games") or []
        older = all_games.get(player.get("key"))
        if not recent or not isinstance(older, list) or int(player.get("recent_games_total") or 0) <= len(recent):
            continue
        # Join at the oldest game data.json has, so files from different runs never repeat or skip a game
        last_id = recent[-1].get("match_id") if isinstance(recent[-1], dict) else None
        for idx, game in enumerate(older):
            if isinstance(game, dict) and last_id and game.get("match_id") == last_id:
                player["recent_games"] = recent + older[idx + 1:]
                break


def _load_games_file(site_data_path: str) -> Any:
    """games.json is optional: without it, posts use the games in data.json."""
    try:
        return load_json_file(games_json_path(site_data_path))
    except (OSError, ValueError):
        print("site/games.json could not be read; using the games in data.json.")
        return None


def _apply_resend_requests(config: dict[str, Any], discord_state: dict[str, Any]) -> None:
    """Let a card that was recorded as sent go out once more, by listing its id in config discord.resend."""
    discord_cfg = config.get("discord") if isinstance(config.get("discord"), dict) else {}
    requested = discord_cfg.get("resend") or []
    done = discord_state.setdefault("resent_ids", [])
    for rid in requested:
        if not isinstance(rid, str) or rid in done:
            continue
        posted = discord_state.get("posted_ids") or []
        if rid in posted:
            posted.remove(rid)
        if rid.startswith("standout:"):
            parts = rid.split(":")
            if len(parts) == 3:
                seen = ((discord_state.get("players") or {}).get(parts[1]) or {}).get("seen_games") or []
                if parts[2] in seen:
                    seen.remove(parts[2])
        done.append(rid)


def run_discord_posts(
    config_path: str = "config.json",
    state_path: str = "data/state.json",
    site_data_path: str = "site/data.json",
    discord_state_path: str = "data/discord.json",
    webhook_url: str | None = None,
    now_epoch: float | None = None,
    sender: Callable[[str, dict[str, Any]], bool] | None = None,
    version_fetcher: Callable[[], str | None] | None = None,
) -> int:
    """Main entry point: evaluate events, post batches, and save data/discord.json."""
    if webhook_url is None:
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("DISCORD_WEBHOOK_URL is not set; skipping Discord posts.")
        return 0

    config = load_json_file(config_path)
    if not isinstance(config, dict):
        print("config.json not found or invalid; skipping Discord posts.")
        return 0

    cfg = resolve_discord_config(config)
    if not cfg.get("enabled", True):
        print("Discord posts are disabled in config.json.")
        return 0

    site_data = load_json_file(site_data_path)
    if not isinstance(site_data, dict):
        print("site/data.json not found or invalid; skipping Discord posts.")
        return 0
    _restore_full_history(site_data, _load_games_file(site_data_path))

    state_data = load_json_file(state_path)
    if state_data is not None and not isinstance(state_data, dict):
        state_data = None

    current_epoch = float(now_epoch if now_epoch is not None else time_module.time())
    discord_state = load_json_file(discord_state_path)

    # First run is always silent
    if not isinstance(discord_state, dict) or not discord_state.get("initialized"):
        baseline = build_initial_discord_state(site_data, cfg, current_epoch)
        write_json_if_changed(discord_state_path, baseline)
        print("Initialized Discord baseline state silently; posted 0 embeds.")
        return 0

    _apply_resend_requests(config, discord_state)

    dd_version = (version_fetcher or fetch_ddragon_version)()
    events = collect_events(config, site_data, state_data, discord_state, dd_version, current_epoch)

    if not events:
        # Still persist any new silent player baselines or tier cooldown updates
        write_json_if_changed(discord_state_path, discord_state)
        print("No new Discord events to post.")
        return 0

    send_fn = sender or send_webhook_payload
    batches = pack_batches(events)
    posted_count = 0

    for batch in batches:
        payload = build_webhook_payload([ev["embed"] for ev in batch])
        ok = send_fn(webhook_url, payload)
        if not ok:
            write_json_if_changed(discord_state_path, discord_state)
            print(f"Stopped after {posted_count} posted embeds; failed batch will retry next run.")
            return 0
        for ev in batch:
            if ev["id"] not in discord_state.setdefault("posted_ids", []):
                discord_state["posted_ids"].append(ev["id"])
            ev["apply_state"](discord_state)
            posted_count += 1
        write_json_if_changed(discord_state_path, discord_state)

    print(f"Posted {posted_count} Discord embed(s) in {len(batches)} message(s).")
    return 0


def build_example_events(sample_data: dict[str, Any], dd_version: str | None) -> list[dict[str, Any]]:
    """Build one realistic example of each of the 8 post types from sample-data.json."""
    active = sample_data.get("active") or {}
    finished = sample_data.get("finished") or active
    players = active.get("players") or []
    adk = next((p for p in players if str(p.get("riot_id", "")).startswith("CN ADKING")), None)
    if adk is not None:
        players = [players[0], adk] + [p for p in players[1:] if p is not adk]
    p0 = players[0] if len(players) > 0 else {"key": "p0", "riot_id": "Firebird#bravo", "profile_icon_id": 1, "stats": {"wins": 6, "losses": 1, "games": 7}}
    p1 = players[1] if len(players) > 1 else {"key": "p1", "riot_id": "CN ADKING#ruki", "profile_icon_id": 2, "stats": {"wins": 5, "losses": 2, "games": 7}}
    p2 = players[2] if len(players) > 2 else {"key": "p2", "riot_id": "IBG Emperor#7600", "profile_icon_id": 3, "stats": {"wins": 4, "losses": 3, "games": 7}}

    n0 = escape_discord_text(player_short_name(p0))
    n1 = escape_discord_text(player_short_name(p1))
    n2 = escape_discord_text(player_short_name(p2))

    # 1. Final results
    sample_tz = get_timezone("America/Chicago")
    fin_embed = _collect_final_results_event(
        {**finished, "frozen": True},
        None,
        {},
        dict(DEFAULT_DISCORD_CONFIG),
        dd_version,
        datetime(2026, 12, 20, tzinfo=sample_tz),
        datetime(2027, 1, 5, 23, 59, tzinfo=sample_tz),
    )[0]["embed"]

    # 2. Last call
    last_call_embed = build_embed(
        title="24 hours left",
        color=COLORS["orange"],
        description=f"{n0} leads LP by 80 LP, {n1} leads Carry Score by 0.4.",
        fields=[("Still need games to qualify", f"{n2} needs 1 more")],
    )

    # 3. New leader
    leader_embed = build_embed(
        title=f"{n0} takes the lead",
        color=COLORS["gold"],
        description=f"Passed {n1} for 1st in LP climbed.",
        fields=[
            ("LP climbed", "+175 LP"),
            ("Record", "6W 1L"),
            ("Ahead by", "80 LP"),
        ],
        thumbnail_url=_player_top_champ_thumb(p0, dd_version),
    )

    # 4. Placements
    place_embed = build_embed(
        title=f"{n2} placed Silver II",
        color=COLORS["silver"],
        description="Won 3 of 5 placements. Their climb starts now from Silver II 40 LP.",
        thumbnail_url=profile_thumbnail_url(dd_version, p2.get("profile_icon_id")),
    )

    # 5. Rank change
    rank_embed = build_embed(
        title=f"{n2} hit Gold",
        color=COLORS["green"],
        description="Silver I to Gold IV. Started at Bronze II.",
        thumbnail_url=profile_thumbnail_url(dd_version, p2.get("profile_icon_id")),
    )

    # 6. Standout game
    sample_game = None
    for g in (p1.get("recent_games") or []):
        if isinstance(g, dict):
            sample_game = g
            break
    champ_name = (sample_game or {}).get("champion") or "Jinx"
    dd_champ = (sample_game or {}).get("ddragon_champion") or champ_name
    standout_embed = build_embed(
        title=f"{n1} popped off",
        color=COLORS["purple"],
        description=f"18 / 3 / 9 on {escape_discord_text(champion_display_name(champ_name))}, a 34 minute win.",
        fields=[
            ("Carry Score", "9.7, MVP"),
            ("Played like", "Challenger"),
            ("LP", "+26 LP"),
        ],
        thumbnail_url=champion_thumbnail_url(dd_version, dd_champ),
    )

    # 7. Streaks
    streak_embed = build_embed(
        title=f"{n0} is on a 5 win streak",
        color=COLORS["green"],
        description="+118 LP since it started.",
        thumbnail_url=profile_thumbnail_url(dd_version, p0.get("profile_icon_id")),
    )

    # 8. Daily recap
    act_lp_board, _, _ = _rank_boards(players)
    act_standings = _format_standings_block(active, act_lp_board)
    recap_embed = build_embed(
        title="Daily recap, Dec 24",
        color=COLORS["blue"],
        description=f"23 games played. 12 days left.\n{act_standings}",
        fields=[
            ("Biggest climb", f"{n0}, +115 LP"),
            ("Biggest drop", f"{n2}, -42 LP"),
            ("Best game", f"{n1}, 9.7 on {escape_discord_text(champion_display_name(champ_name))}"),
        ],
    )

    return [
        {"type": "final_results", "embed": fin_embed, "sort_key": 0},
        {"type": "last_call", "embed": last_call_embed, "sort_key": 0},
        {"type": "new_leader", "embed": leader_embed, "sort_key": 0},
        {"type": "placements", "embed": place_embed, "sort_key": 0},
        {"type": "rank_change", "embed": rank_embed, "sort_key": 0},
        {"type": "standout_games", "embed": standout_embed, "sort_key": 0},
        {"type": "streaks", "embed": streak_embed, "sort_key": 0},
        {"type": "daily_recap", "embed": recap_embed, "sort_key": 0},
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post LoL Climb Race updates to Discord.")
    parser.add_argument("--preview", action="store_true", help="Print JSON for all 8 example posts using site/sample-data.json.")
    parser.add_argument("--test", action="store_true", help="Send one example of each post to DISCORD_WEBHOOK_URL without saving state.")
    args = parser.parse_args(argv)

    if args.preview or args.test:
        sample_data = load_json_file("site/sample-data.json")
        if not isinstance(sample_data, dict):
            print("site/sample-data.json not found or invalid.")
            return 1
        dd_version = fetch_ddragon_version() or DDRAGON_FALLBACK_VERSION
        examples = build_example_events(sample_data, dd_version)
        footer = "Test post" if args.test else None
        batches = pack_batches(examples)

        if args.preview:
            payloads = [build_webhook_payload([ev["embed"] for ev in batch]) for batch in batches]
            print(json.dumps(payloads, indent=2))
            return 0

        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        if not webhook_url:
            print("DISCORD_WEBHOOK_URL is not set; cannot send test posts.")
            return 0
        for batch in batches:
            payload = build_webhook_payload([ev["embed"] for ev in batch], footer_text=footer)
            if not send_webhook_payload(webhook_url, payload):
                return 1
        print(f"Sent {len(examples)} test Discord embed(s) in {len(batches)} message(s).")
        return 0

    return run_discord_posts()


if __name__ == "__main__":
    sys.exit(main())
