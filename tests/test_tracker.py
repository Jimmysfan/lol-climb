import contextlib
import http.client
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import urllib.parse

import tracker


class FakeRiotAPI:
    """In-memory Fake Riot API matching RiotAPIClient's http_get contract."""

    def __init__(self, valid_keys: set[str] | None = None, auth_fail_status: int = 401) -> None:
        self.valid_keys = valid_keys if valid_keys is not None else {"RGAPI-test-valid"}
        self.auth_fail_status = auth_fail_status
        # Map (key, game_name_lower, tag_lower) -> puuid (or fallback key "*")
        self.accounts: dict[tuple[str, str, str], str] = {}
        self.ranks: dict[str, list[dict]] = {}
        self.match_ids_by_puuid: dict[str, list[str]] = {}
        self.matches: dict[str, dict] = {}
        self.one_shot_429_retry_after: str | None = None
        self.calls: list[str] = []
        self.match_detail_calls: dict[str, int] = {}
        self.fail_account_status: dict[str, int] = {}
        self.raw_account_bodies: dict[str, bytes] = {}
        self.raw_rank_bodies: dict[str, bytes] = {}
        self.fail_match_ids: dict[str, int] = {}
        self.url_exceptions: list[tuple[str, Exception]] = []
        self.summoners: dict[str, dict] = {}
        self.fail_summoner_status: dict[str, int] = {}
        self.active_games: dict[str, dict] = {}
        self.fail_spectator_status: dict[str, int] = {}
        self.spectator_calls: list[str] = []

    def register_player(
        self,
        riot_id: str,
        puuid: str,
        rank_entry: dict | None = None,
        match_ids: list[str] | None = None,
        api_key: str = "*",
        extra_entries: list[dict] | None = None,
    ) -> None:
        name, tag = tracker.parse_riot_id(riot_id)
        self.accounts[(api_key, name.lower(), tag.lower())] = puuid
        entries: list[dict] = []
        if extra_entries:
            entries.extend(extra_entries)
        if rank_entry is not None:
            entries.append(rank_entry)
        self.ranks[puuid] = entries
        self.match_ids_by_puuid[puuid] = list(match_ids or [])

    def set_rank(self, puuid: str, rank_entry: dict | None) -> None:
        self.ranks[puuid] = [rank_entry] if rank_entry is not None else []

    def add_match(self, match_id: str, match_payload: dict, *puuids: str) -> None:
        self.matches[match_id] = match_payload
        for p in puuids:
            lst = self.match_ids_by_puuid.setdefault(p, [])
            if match_id not in lst:
                lst.append(match_id)

    def http_get(self, url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        self.calls.append(url)
        for idx, (substr, exc) in enumerate(self.url_exceptions):
            if substr in url:
                self.url_exceptions.pop(idx)
                raise exc
        token = headers.get("X-Riot-Token", "")
        if token not in self.valid_keys:
            return (
                self.auth_fail_status,
                {},
                json.dumps({"status": {"status_code": self.auth_fail_status}}).encode("utf-8"),
            )

        if self.one_shot_429_retry_after is not None:
            retry_val = self.one_shot_429_retry_after
            self.one_shot_429_retry_after = None
            return (429, {"Retry-After": retry_val}, b'{"status": {"status_code": 429}}')

        parsed = urllib.parse.urlparse(url)
        path = parsed.path

        # 1. Account by Riot ID
        prefix_acct = "/riot/account/v1/accounts/by-riot-id/"
        if path.startswith(prefix_acct):
            rest = path[len(prefix_acct):]
            parts = rest.split("/")
            if len(parts) != 2:
                return (404, {}, b'{"status": {"status_code": 404}}')
            raw_name, raw_tag = parts
            # Ensure '+' wasn't accidentally used or spaces left unencoded
            if " " in raw_name or " " in raw_tag:
                return (400, {}, b'{"status": {"status_code": 400}}')
            name = urllib.parse.unquote(raw_name).lower()
            tag = urllib.parse.unquote(raw_tag).lower()
            acct_key = f"{name}#{tag}"
            if acct_key in self.fail_account_status:
                code = self.fail_account_status[acct_key]
                return (code, {}, json.dumps({"status": {"status_code": code}}).encode("utf-8"))
            if acct_key in self.raw_account_bodies:
                return (200, {}, self.raw_account_bodies[acct_key])
            puuid = self.accounts.get((token, name, tag)) or self.accounts.get(("*", name, tag))
            if not puuid:
                return (404, {}, b'{"status": {"status_code": 404}}')
            body = json.dumps({"puuid": puuid, "gameName": urllib.parse.unquote(raw_name), "tagLine": urllib.parse.unquote(raw_tag)})
            return (200, {}, body.encode("utf-8"))

        # 2. Rank by PUUID
        prefix_rank = "/lol/league/v4/entries/by-puuid/"
        if path.startswith(prefix_rank):
            puuid = urllib.parse.unquote(path[len(prefix_rank):])
            if puuid in self.raw_rank_bodies:
                return (200, {}, self.raw_rank_bodies[puuid])
            entries = self.ranks.get(puuid, [])
            return (200, {}, json.dumps(entries).encode("utf-8"))

        # 2b. Summoner by PUUID
        prefix_summ = "/lol/summoner/v4/summoners/by-puuid/"
        if path.startswith(prefix_summ):
            puuid = urllib.parse.unquote(path[len(prefix_summ):])
            if puuid in self.fail_summoner_status:
                code = self.fail_summoner_status[puuid]
                return (code, {}, json.dumps({"status": {"status_code": code}}).encode("utf-8"))
            summ = self.summoners.get(puuid, {"profileIconId": 588})
            return (200, {}, json.dumps(summ).encode("utf-8"))

        # 3. Match IDs by PUUID
        prefix_ids = "/lol/match/v5/matches/by-puuid/"
        if path.startswith(prefix_ids) and path.endswith("/ids"):
            puuid_enc = path[len(prefix_ids):-len("/ids")]
            puuid = urllib.parse.unquote(puuid_enc)
            qs = urllib.parse.parse_qs(parsed.query)
            start = int(qs.get("start", ["0"])[0])
            count = int(qs.get("count", ["100"])[0])
            all_ids = self.match_ids_by_puuid.get(puuid, [])
            page = all_ids[start:start + count]
            return (200, {}, json.dumps(page).encode("utf-8"))

        # 4. Match details
        prefix_match = "/lol/match/v5/matches/"
        if path.startswith(prefix_match):
            match_id = urllib.parse.unquote(path[len(prefix_match):])
            self.match_detail_calls[match_id] = self.match_detail_calls.get(match_id, 0) + 1
            if match_id in self.fail_match_ids:
                code = self.fail_match_ids[match_id]
                return (code, {}, json.dumps({"status": {"status_code": code}}).encode("utf-8"))
            match_obj = self.matches.get(match_id)
            if match_obj is None:
                return (404, {}, b'{"status": {"status_code": 404}}')
            return (200, {}, json.dumps(match_obj).encode("utf-8"))

        # 5. Spectator active games
        prefix_spec = "/lol/spectator/v5/active-games/by-summoner/"
        if path.startswith(prefix_spec):
            puuid = urllib.parse.unquote(path[len(prefix_spec):])
            self.spectator_calls.append(puuid)
            if "*" in self.fail_spectator_status:
                code = self.fail_spectator_status["*"]
                return (code, {}, json.dumps({"status": {"status_code": code}}).encode("utf-8"))
            if puuid in self.fail_spectator_status:
                code = self.fail_spectator_status[puuid]
                return (code, {}, json.dumps({"status": {"status_code": code}}).encode("utf-8"))
            game = self.active_games.get(puuid)
            if game is None:
                return (404, {}, b'{"status": {"status_code": 404}}')
            return (200, {}, json.dumps(game).encode("utf-8"))

        return (404, {}, b'{"status": {"status_code": 404}}')


def make_rank_entry(tier: str, division: str, lp: int, wins: int, losses: int, queue_type: str = "RANKED_SOLO_5x5") -> dict:
    return {
        "queueType": queue_type,
        "tier": tier,
        "rank": division,
        "leaguePoints": lp,
        "wins": wins,
        "losses": losses,
    }


def make_match(
    match_id: str,
    start_ms: int,
    duration_sec: int,
    participants: list[dict],
    queue_id: int = 420,
    early_surrender: bool = False,
) -> dict:
    return {
        "metadata": {"matchId": match_id},
        "info": {
            "queueId": queue_id,
            "gameStartTimestamp": start_ms,
            "gameDuration": duration_sec,
            "gameEndedInEarlySurrender": early_surrender,
            "participants": participants,
        },
    }


def make_participant(
    puuid: str,
    team_id: int = 100,
    win: bool = True,
    kills: int = 5,
    deaths: int = 2,
    assists: int = 5,
    lane_cs: int = 150,
    jungle_cs: int = 30,
    gold: int = 12000,
    damage: int = 20000,
    vision: int = 30,
    position: str = "MIDDLE",
    champion: str = "Ahri",
    penta_kills: int = 0,
    early_surrender: bool = False,
    items: list[int] | None = None,
    spells: tuple[int, int] = (4, 14),
    keystone: int = 8112,
    primary_style: int = 8100,
    secondary_style: int = 8200,
    champ_level: int = 15,
    obj_dmg: int = 8000,
    heals: int = 0,
    shields: int = 0,
    cc_time: int = 20,
    self_mitigated: int = 12000,
    role_bound_item: int | None = 0,
) -> dict:
    item_list = list(items) if items is not None else [6655, 3020, 4645, 3089, 3157, 0, 3363]
    while len(item_list) < 7:
        item_list.append(0)
    part = {
        "puuid": puuid,
        "teamId": team_id,
        "win": win,
        "kills": kills,
        "deaths": deaths,
        "assists": assists,
        "totalMinionsKilled": lane_cs,
        "neutralMinionsKilled": jungle_cs,
        "goldEarned": gold,
        "totalDamageDealtToChampions": damage,
        "visionScore": vision,
        "damageDealtToObjectives": obj_dmg,
        "totalHealsOnTeammates": heals,
        "totalDamageShieldedOnTeammates": shields,
        "timeCCingOthers": cc_time,
        "damageSelfMitigated": self_mitigated,
        "teamPosition": position,
        "championName": champion,
        "pentaKills": penta_kills,
        "gameEndedInEarlySurrender": early_surrender,
        "item0": item_list[0],
        "item1": item_list[1],
        "item2": item_list[2],
        "item3": item_list[3],
        "item4": item_list[4],
        "item5": item_list[5],
        "item6": item_list[6],
        "summoner1Id": spells[0],
        "summoner2Id": spells[1],
        "champLevel": champ_level,
        "perks": {
            "styles": [
                {"style": primary_style, "selections": [{"perk": keystone}]},
                {"style": secondary_style, "selections": []},
            ]
        },
    }
    if role_bound_item is not None:
        part["roleBoundItem"] = role_bound_item
    return part


def base_config(players: list[dict], start: str = "2026-12-21 00:00", end: str = "2027-01-03 23:59") -> dict:
    return {
        "tournament": {
            "name": "LoL Climb Race",
            "timezone": "America/Chicago",
            "start": start,
            "end": end,
            "platform": "na1",
            "regional_route": "americas",
            "queue_id": 420,
            "queue_type": "RANKED_SOLO_5x5",
            "min_games": 3,
            "site_url": "",
        },
        "players": players,
        "scoring": {
            "spread": 1.55,
            "center_strength": 0.9,
            "utility": {
                "cc_weight": 200,
                "mitigated_weight": 0.25,
            },
            "default_role": "MIDDLE",
            "weights": {
                "TOP": {"kda": 32, "kp": 28, "dmg": 18, "gold": 12, "cs": 4, "vis": 2, "obj": 4, "util": 0},
                "JUNGLE": {"kda": 32, "kp": 28, "dmg": 12, "gold": 12, "cs": 2, "vis": 3, "obj": 11, "util": 0},
                "MIDDLE": {"kda": 32, "kp": 28, "dmg": 20, "gold": 12, "cs": 3, "vis": 2, "obj": 3, "util": 0},
                "BOTTOM": {"kda": 32, "kp": 28, "dmg": 19, "gold": 13, "cs": 3, "vis": 1, "obj": 4, "util": 0},
                "UTILITY": {"kda": 34, "kp": 34, "dmg": 6, "gold": 6, "cs": 0, "vis": 12, "obj": 0, "util": 8},
            },
        },
        "performance": {
            "lp_per_point": 120,
            "grandmaster_lp": 500,
            "challenger_lp": 800,
            "min_ranked_players": 4,
        },
    }


class TrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "config.json")
        self.state_path = os.path.join(self.tmpdir.name, "state.json")
        self.out_path = os.path.join(self.tmpdir.name, "site_data.json")
        self.tz = tracker.get_timezone("America/Chicago")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _write_cfg(self, cfg: dict) -> None:
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)

    def _make_client_factory(self, fake_api: FakeRiotAPI, sleep_calls: list[float] | None = None):
        sleeps = sleep_calls if sleep_calls is not None else []
        limiter = tracker.RateLimiter(short_limit=1000, long_limit=1000, sleep_fn=sleeps.append)

        def factory(api_key: str, platform: str, regional_route: str) -> tracker.RiotAPIClient:
            return tracker.RiotAPIClient(
                api_key,
                platform,
                regional_route,
                http_get=fake_api.http_get,
                rate_limiter=limiter,
                sleep_fn=sleeps.append,
            )

        return factory

    def test_config_json_matches_spec(self) -> None:
        repo_cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")
        with open(repo_cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)

        t = cfg["tournament"]
        self.assertEqual(t["name"], "LoL Climb Race")
        self.assertEqual(t["timezone"], "America/Chicago")
        self.assertEqual(t["start"], "2026-12-19 23:05")
        self.assertEqual(t["end"], "2027-01-05 23:59")
        self.assertEqual(t["platform"], "na1")
        self.assertEqual(t["regional_route"], "americas")
        self.assertEqual(t["queue_id"], 420)
        self.assertEqual(t["min_games"], 3)

        expected_players = [
            "Firebird#bravo",
            "AgentED15#1501",
            "IBG Emperor#7600",
            "Wyattcool#2013",
            "TheSeatbelt#Five2",
            "Danielzbozz#LoL",
            "CN ADKING#ruki", "deck#fraud", "GoatTeddy#8969", "chimpee#chimp", "Wafture#fraud"
        ]
        self.assertEqual([p["riot_id"] for p in cfg["players"]], expected_players)
        sc = cfg["scoring"]
        self.assertEqual(sc["spread"], 1.55)
        self.assertEqual(sc["center_strength"], 0.9)
        self.assertEqual(sc["default_role"], "MIDDLE")
        self.assertEqual(sc["utility"]["cc_weight"], 200)
        self.assertEqual(sc["utility"]["mitigated_weight"], 0.25)
        for role, w in sc["weights"].items():
            self.assertEqual(sum(w.values()), 100, role)
        perf = cfg["performance"]
        self.assertEqual(perf["lp_per_point"], 120)
        self.assertEqual(perf["grandmaster_lp"], 500)
        self.assertEqual(perf["challenger_lp"], 800)
        self.assertEqual(perf["min_ranked_players"], 4)

    def test_hand_calculated_lp_and_all_around_points(self) -> None:
        """
        Hand calculation for Firebird#bravo (non-support):
        Start rank: Gold II 50 LP = 1200 + 200 + 50 = 1450
        Current rank: Platinum IV 0 LP = 1600 + 0 + 0 = 1600
        Net LP = 1600 - 1450 = +150

        3 games (30 min = 1800s each -> 90.0 total minutes):
        - G1 (win):  6/2/6, CS 180+30=210, Gold 12000, Dmg 18000, Vis 24, team_kills=15
        - G2 (win):  4/2/8, CS 170+10=180, Gold 11000, Dmg 15000, Vis 21, team_kills=15
        - G3 (loss): 2/4/6, CS 200+40=240, Gold 13000, Dmg 21000, Vis 27, team_kills=10

        Totals:
        - Games = 3, Wins = 2, Losses = 1, Win rate = 2/3 = 0.6667 (clamped to 0.65 ceiling)
        - Kills = 12, Deaths = 8, Assists = 20 -> KDA = (12+20)/8 = 4.0
        - Total Gold = 36000 / 90.0 min = 400.0 GPM
        - Total CS = 630 / 90.0 min = 7.0 CSM
        - Total Damage = 54000 / 90.0 min = 600.0 DPM
        - Total Vision = 72 / 90.0 min = 0.8 VPM
        - LP/game = 150 / 3 = 50.0

        Points breakdown:
        - Net LP (floor -100, ceil 400, wt 2): (150 - (-100))/500 * 10 * 2 = 0.5 * 20 = 10.0
        - KDA (floor 1.0, ceil 5.0, wt 1): (4.0 - 1.0)/4.0 * 10 * 1 = 7.5
        - Win rate (floor 0.40, ceil 0.65, wt 1): clamped to 1.0 * 10 * 1 = 10.0
        - GPM (floor 300, ceil 500, wt 1): (400 - 300)/200 * 10 * 1 = 5.0
        - CSM (floor 5.0, ceil 9.0, wt 1): (7.0 - 5.0)/4.0 * 10 * 1 = 5.0
        Total = 10.0 + 7.5 + 10.0 + 5.0 + 5.0 = 37.5 / 60.0
        """
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI()
        puuid = "puuid-firebird"
        api.register_player("Firebird#bravo", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        factory = self._make_client_factory(api)

        # Warmup snapshot before start
        t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        # Active phase with 3 games
        api.set_rank(puuid, make_rank_entry("PLATINUM", "IV", 0, 12, 11))
        t1 = tracker.datetime(2026, 12, 21, 18, 0, tzinfo=self.tz)
        start_ms = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)

        api.add_match(
            "NA1_1",
            make_match("NA1_1", start_ms, 1800, [
                make_participant(puuid, 100, True, 6, 2, 6, 180, 30, 12000, 18000, 24, "MIDDLE", "Ahri"),
                make_participant("ally-1", 100, True, 9, 3, 2, 100, 0, 9000, 10000, 10, "TOP", "Garen"),
            ]),
            puuid,
        )
        api.add_match(
            "NA1_2",
            make_match("NA1_2", start_ms + 3600_000, 1800, [
                make_participant(puuid, 100, True, 4, 2, 8, 170, 10, 11000, 15000, 21, "MIDDLE", "Ahri"),
                make_participant("ally-2", 100, True, 11, 4, 1, 120, 0, 9500, 12000, 12, "BOTTOM", "Jinx"),
            ]),
            puuid,
        )
        api.add_match(
            "NA1_3",
            make_match("NA1_3", start_ms + 7200_000, 1800, [
                make_participant(puuid, 100, False, 2, 4, 6, 200, 40, 13000, 21000, 27, "MIDDLE", "Syndra"),
                make_participant("ally-3", 100, False, 8, 5, 2, 110, 0, 9500, 11000, 14, "TOP", "Darius"),
            ]),
            puuid,
        )

        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        p = payload["players"][0]

        self.assertEqual(p["start_rank"]["score"], 1450)
        self.assertEqual(p["current_rank"]["score"], 1600)
        self.assertEqual(p["net_lp"], 150)
        self.assertEqual(p["lp_per_game"], 50.0)
        self.assertEqual(p["stats"]["games"], 3)
        self.assertEqual(p["stats"]["kda"], 4.0)
        self.assertEqual(p["stats"]["gpm"], 400.0)
        self.assertEqual(p["stats"]["csm"], 7.0)
        self.assertEqual(p["stats"]["dpm"], 600.0)
        self.assertEqual(p["stats"]["vision_per_min"], 0.8)
        self.assertIsNotNone(p["carry_score"])
        self.assertTrue(0.0 <= p["carry_score"] <= 10.0)
        self.assertEqual([b["key"] for b in p["carry_breakdown"]], ["kda", "kp", "dmg", "gold", "cs", "vis", "obj"])

    def test_promotion_demotion_master_support_unranked_remake_duo_misspelled(self) -> None:
        players = [
            {"riot_id": "Firebird#bravo"},      # Promotion Gold I 80 -> Plat IV 20 (+40)
            {"riot_id": "AgentED15#1501"},      # Demotion Emerald IV 10 -> Plat I 75 (-35)
            {"riot_id": "IBG Emperor#7600"},    # Master 120 -> GM 520 (+400), has spaces
            {"riot_id": "Wyattcool#2013"},      # Unranked -> placements -> Gold IV 30
            {"riot_id": "TheSeatbelt#Five2"},   # Support (UTILITY), FiddleSticks
            {"riot_id": "BadName#typo"},        # Misspelled -> 404, isolated error
        ]
        self._write_cfg(base_config(players))
        api = FakeRiotAPI()

        api.register_player("Firebird#bravo", "p-promo", make_rank_entry("GOLD", "I", 80, 10, 10))
        api.register_player("AgentED15#1501", "p-demo", make_rank_entry("EMERALD", "IV", 10, 20, 20))
        api.register_player("IBG Emperor#7600", "p-master", make_rank_entry("MASTER", "I", 120, 50, 40))
        api.register_player("Wyattcool#2013", "p-unranked", None)
        api.register_player("TheSeatbelt#Five2", "p-sup", make_rank_entry("SILVER", "II", 50, 5, 5))
        # Do NOT register BadName#typo -> 404

        factory = self._make_client_factory(api)
        t_pre = tracker.datetime(2026, 12, 20, 22, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_pre)

        # Verify space-encoded URL was sent for IBG Emperor#7600
        self.assertTrue(any("IBG%20Emperor/7600" in u for u in api.calls))

        # Update ranks & add games during active window
        api.set_rank("p-promo", make_rank_entry("PLATINUM", "IV", 20, 11, 10))
        api.set_rank("p-demo", make_rank_entry("PLATINUM", "I", 75, 20, 21))
        api.set_rank("p-master", make_rank_entry("GRANDMASTER", "I", 520, 55, 40))
        api.set_rank("p-unranked", make_rank_entry("GOLD", "IV", 30, 3, 2))
        api.set_rank("p-sup", make_rank_entry("SILVER", "I", 10, 6, 5))

        t_act = tracker.datetime(2026, 12, 21, 15, 0, tzinfo=self.tz)
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        # Duo game shared by Firebird & TheSeatbelt -> must be fetched ONCE
        api.add_match(
            "NA1_DUO",
            make_match("NA1_DUO", ms, 1800, [
                make_participant("p-promo", 100, True, 8, 2, 4, 200, 10, 13000, 22000, 20, "BOTTOM", "Jinx"),
                make_participant("p-sup", 100, True, 1, 2, 14, 30, 0, 8000, 9000, 75, "UTILITY", "FiddleSticks"),
            ]),
            "p-promo",
            "p-sup",
        )
        # Remake 1: early surrender flag on opposing participant
        api.add_match(
            "NA1_REMAKE_FLAG",
            make_match("NA1_REMAKE_FLAG", ms + 1000, 320, [
                make_participant("p-promo", 100, True, 0, 0, 0),
                make_participant("enemy-afk", 200, False, 0, 0, 0, early_surrender=True),
            ]),
            "p-promo",
        )
        # Remake 2: duration < 300s
        api.add_match(
            "NA1_REMAKE_SHORT",
            make_match("NA1_REMAKE_SHORT", ms + 2000, 210, [
                make_participant("p-demo", 100, False, 0, 0, 0),
            ]),
            "p-demo",
        )
        # Unranked player placement game
        api.add_match(
            "NA1_PLACE",
            make_match("NA1_PLACE", ms + 3000, 1500, [
                make_participant("p-unranked", 100, True, 7, 1, 5, 160, 20, 11000, 19000, 20, "JUNGLE", "LeeSin"),
            ]),
            "p-unranked",
        )
        # Flex queue game (440) should be ignored even if returned
        api.add_match(
            "NA1_FLEX",
            make_match("NA1_FLEX", ms + 4000, 1800, [
                make_participant("p-master", 100, True, 10, 0, 5),
            ], queue_id=440),
            "p-master",
        )

        api.match_detail_calls.clear()
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_act)

        by_key = {p["key"]: p for p in payload["players"]}

        # Promotion & Duo fetched once
        self.assertEqual(by_key["firebird#bravo"]["net_lp"], 40)
        self.assertEqual(by_key["firebird#bravo"]["stats"]["games"], 1)  # Remake skipped
        self.assertEqual(api.match_detail_calls["NA1_DUO"], 1)

        # Demotion & peak preserved
        self.assertEqual(by_key["agented15#1501"]["net_lp"], -35)
        self.assertEqual(by_key["agented15#1501"]["peak_rank"]["score"], 2010)
        self.assertEqual(by_key["agented15#1501"]["stats"]["games"], 0)  # Short remake skipped

        # Master/GM ignores division "I"
        self.assertEqual(by_key["ibg emperor#7600"]["start_rank"]["score"], 2920)
        self.assertEqual(by_key["ibg emperor#7600"]["current_rank"]["score"], 3320)
        self.assertEqual(by_key["ibg emperor#7600"]["net_lp"], 400)
        self.assertEqual(by_key["ibg emperor#7600"]["stats"]["games"], 0)  # Flex ignored

        # Unranked player: start rank is first post-placement rank, placement game counted in stats
        self.assertEqual(by_key["wyattcool#2013"]["start_source"], "post_placements")
        self.assertFalse(by_key["wyattcool#2013"]["late_start"])
        self.assertEqual(by_key["wyattcool#2013"]["net_lp"], 0)
        self.assertEqual(by_key["wyattcool#2013"]["stats"]["games"], 1)

        # Support player: UTILITY track & FiddleSticks -> Fiddlesticks
        sup = by_key["theseatbelt#five2"]
        self.assertTrue(sup["stats"]["is_support"])
        self.assertEqual([b["key"] for b in sup["carry_breakdown"]], ["kda", "kp", "dmg", "gold", "vis", "util"])
        self.assertEqual(sup["top_champions"][0]["ddragon_champion"], "Fiddlesticks")

        # Misspelled Riot ID has update_error, others have None
        self.assertIsNotNone(by_key["badname#typo"]["update_error"])
        self.assertIn("Couldn't update", by_key["badname#typo"]["update_error"])
        self.assertIsNone(by_key["firebird#bravo"]["update_error"])

    def test_rate_limit_429_obeys_retry_after(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI()
        api.register_player("Firebird#bravo", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.one_shot_429_retry_after = "3"
        sleeps: list[float] = []
        factory = self._make_client_factory(api, sleeps)

        t0 = tracker.datetime(2026, 12, 20, 12, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)
        self.assertIn(3.0, sleeps)
        self.assertEqual(payload["players"][0]["current_rank"]["score"], 1450)

    def test_expired_key_401_and_403_preserves_saved_data(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI()
        api.register_player("Firebird#bravo", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        factory = self._make_client_factory(api)

        t0 = tracker.datetime(2026, 12, 20, 12, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        with open(self.state_path, "rb") as f:
            saved_state_bytes = f.read()
        with open(self.out_path, "rb") as f:
            saved_out_bytes = f.read()

        for fail_code in (401, 403):
            api.auth_fail_status = fail_code
            with self.assertRaises(tracker.RiotAuthError) as ctx:
                tracker.run_tracker(
                    self.cfg_path,
                    self.state_path,
                    self.out_path,
                    "RGAPI-secret-expired-key",
                    factory,
                    lambda _: t0,
                )
            self.assertIn("Replace RIOT_API_KEY", str(ctx.exception))
            self.assertNotIn("RGAPI-secret-expired-key", str(ctx.exception))

            with open(self.state_path, "rb") as f:
                self.assertEqual(f.read(), saved_state_bytes)
            with open(self.out_path, "rb") as f:
                self.assertEqual(f.read(), saved_out_bytes)

        # CLI check: exits non-zero and never leaks key
        err_buf = io.StringIO()
        old_key = os.environ.get("RIOT_API_KEY")
        os.environ["RIOT_API_KEY"] = ""
        try:
            with contextlib.redirect_stderr(err_buf):
                rc = tracker.main(["--config", self.cfg_path, "--state", self.state_path, "--output", self.out_path])
            self.assertEqual(rc, 1)
            self.assertIn("RIOT_API_KEY", err_buf.getvalue())
        finally:
            if old_key is None:
                os.environ.pop("RIOT_API_KEY", None)
            else:
                os.environ["RIOT_API_KEY"] = old_key

    def test_idempotency_running_twice_changes_nothing(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI()
        puuid = "p-1"
        api.register_player("Firebird#bravo", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        ms = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)
        api.add_match("NA1_1", make_match("NA1_1", ms, 1800, [make_participant(puuid)]), puuid)
        factory = self._make_client_factory(api)

        t1 = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        with open(self.state_path, "rb") as f:
            state_first = f.read()

        api.match_detail_calls.clear()
        t2 = tracker.datetime(2026, 12, 21, 12, 30, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t2)
        with open(self.state_path, "rb") as f:
            state_second = f.read()

        self.assertEqual(state_first, state_second)
        self.assertEqual(api.match_detail_calls, {})  # Known match not re-fetched

    def test_warmup_and_post_end_freeze(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI()
        puuid = "p-1"
        api.register_player("Firebird#bravo", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        ms = int(tracker.datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp() * 1000)
        api.add_match("NA1_1", make_match("NA1_1", ms, 1800, [make_participant(puuid)]), puuid)
        factory = self._make_client_factory(api)

        # Warmup: snapshots taken, Match-v5 NOT called, 0 games
        t_warm = tracker.datetime(2026, 12, 20, 18, 0, tzinfo=self.tz)
        p_warm = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_warm)
        self.assertEqual(p_warm["phase"], "warmup")
        self.assertEqual(p_warm["players"][0]["stats"]["games"], 0)
        self.assertFalse(any("/lol/match/v5/" in u for u in api.calls))

        # First run after end -> takes final snapshot and freezes
        api.set_rank(puuid, make_rank_entry("PLATINUM", "IV", 40, 15, 10))
        t_end = tracker.datetime(2027, 1, 4, 0, 5, tzinfo=self.tz)
        p_end = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end)
        self.assertEqual(p_end["phase"], "finished")
        self.assertTrue(p_end["frozen"])
        self.assertEqual(p_end["players"][0]["net_lp"], 190)

        # Subsequent run after season rank reset (Iron IV 0 LP) -> ZERO API calls, ranks preserved
        api.calls.clear()
        api.set_rank(puuid, make_rank_entry("IRON", "IV", 0, 0, 0))
        t_after = tracker.datetime(2027, 1, 7, 12, 0, tzinfo=self.tz)
        p_after = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_after)
        self.assertEqual(api.calls, [])
        self.assertEqual(p_after["players"][0]["current_rank"]["score"], 1640)
        self.assertEqual(p_after["players"][0]["net_lp"], 190)

    def test_manual_start_rank_and_late_start(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "Firebird#bravo", "start_rank": "Gold I 25 LP"},
            {"riot_id": "AgentED15#1501"},
        ]))
        api = FakeRiotAPI()
        api.register_player("Firebird#bravo", "p-1", make_rank_entry("PLATINUM", "IV", 10, 5, 2))
        api.register_player("AgentED15#1501", "p-2", make_rank_entry("SILVER", "I", 50, 3, 1))
        factory = self._make_client_factory(api)

        t_act = tracker.datetime(2026, 12, 22, 12, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_act)
        by_key = {p["key"]: p for p in payload["players"]}

        self.assertEqual(by_key["firebird#bravo"]["start_source"], "manual")
        self.assertEqual(by_key["firebird#bravo"]["start_rank"]["score"], 1525)
        self.assertEqual(by_key["firebird#bravo"]["net_lp"], 85)
        self.assertFalse(by_key["firebird#bravo"]["late_start"])

        self.assertEqual(by_key["agented15#1501"]["start_source"], "late_start")
        self.assertTrue(by_key["agented15#1501"]["late_start"])

    def test_pagination_over_100_games_and_puuid_key_rotation(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Firebird#bravo"}]))
        api = FakeRiotAPI(valid_keys={"KEY-1", "KEY-2"})
        puuid_k1 = "puuid-key1"
        puuid_k2 = "puuid-key2"

        api.register_player("Firebird#bravo", puuid_k1, make_rank_entry("GOLD", "IV", 0, 105, 0), api_key="KEY-1")
        ms = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)
        for i in range(105):
            mid = f"NA1_PG_{i}"
            api.add_match(mid, make_match(mid, ms + i * 1000, 1800, [make_participant(puuid_k1)]), puuid_k1)

        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 22, 12, 0, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "KEY-1", factory, lambda _: t1)
        self.assertEqual(p1["players"][0]["stats"]["games"], 105)

        # Rotate API key -> new encrypted PUUID, same 105 games + 1 new game
        api.register_player("Firebird#bravo", puuid_k2, make_rank_entry("GOLD", "IV", 20, 106, 0), api_key="KEY-2")
        for i in range(105):
            mid = f"NA1_PG_{i}"
            api.match_ids_by_puuid.setdefault(puuid_k2, []).append(mid)
        api.add_match("NA1_PG_105", make_match("NA1_PG_105", ms + 105_000, 1800, [make_participant(puuid_k2)]), puuid_k2)

        t2 = tracker.datetime(2026, 12, 22, 13, 0, tzinfo=self.tz)
        p2 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "KEY-2", factory, lambda _: t2)
        self.assertEqual(p2["players"][0]["stats"]["games"], 106)

    def test_eligibility_tiebreakers_and_awards(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "PlayerA#1"},  # 3 games, 2W 1L (66.7%), +50 LP
            {"riot_id": "PlayerB#2"},  # 4 games, 3W 1L (75.0%), +50 LP -> beats A on win_rate tiebreak
            {"riot_id": "PlayerC#3"},  # 2 games (ineligible), +200 LP -> below A & B
        ]))
        api = FakeRiotAPI()
        api.register_player("PlayerA#1", "p-a", make_rank_entry("GOLD", "IV", 0, 0, 0))
        api.register_player("PlayerB#2", "p-b", make_rank_entry("GOLD", "IV", 0, 0, 0))
        api.register_player("PlayerC#3", "p-c", make_rank_entry("GOLD", "IV", 0, 0, 0))
        factory = self._make_client_factory(api)

        t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        api.set_rank("p-a", make_rank_entry("GOLD", "IV", 50, 2, 1))
        api.set_rank("p-b", make_rank_entry("GOLD", "IV", 50, 3, 1))
        api.set_rank("p-c", make_rank_entry("GOLD", "II", 0, 2, 0))

        day1_ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)
        for i, win in enumerate((True, True, False)):
            api.add_match(f"NA1_A_{i}", make_match(f"NA1_A_{i}", day1_ms + i * 1000, 1800, [
                make_participant("p-a", 100, win, 10 if win else 1, 8 if not win else 1, 5, damage=35000 if i == 0 else 15000)
            ]), "p-a")
        for i, win in enumerate((True, True, True, False)):
            api.add_match(f"NA1_B_{i}", make_match(f"NA1_B_{i}", day1_ms + i * 1000, 1800, [
                make_participant("p-b", 100, win, 6, 2, 6, damage=18000)
            ]), "p-b")
        for i in range(2):
            api.add_match(f"NA1_C_{i}", make_match(f"NA1_C_{i}", day1_ms + i * 1000, 1800, [
                make_participant("p-c", 100, True, 20, 0, 10, damage=20000)
            ]), "p-c")

        t1 = tracker.datetime(2026, 12, 21, 20, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        lp_board = payload["leaderboards"]["lp_race"]
        self.assertEqual([e["riot_id"] for e in lp_board], ["PlayerB#2", "PlayerA#1", "PlayerC#3"])
        self.assertEqual(lp_board[0]["place"], 1)
        self.assertEqual(lp_board[1]["place"], 2)
        self.assertIsNone(lp_board[2]["place"])
        by_key = {p["key"]: p for p in payload["players"]}
        self.assertEqual(by_key["playerc#3"]["eligibility_progress"], "2 of 3 games")

        # Daily awards: no biggest_drop (nobody dropped) -> omitted
        day1_awards = payload["awards"]["daily"]["2026-12-21"]
        self.assertNotIn("biggest_drop", day1_awards)
        self.assertEqual(day1_awards["biggest_climb"]["riot_id"], "PlayerC#3")
        self.assertEqual(day1_awards["best_kda_game"]["riot_id"], "PlayerC#3")
        self.assertEqual(day1_awards["most_deaths_game"]["riot_id"], "PlayerA#1")
        self.assertEqual(day1_awards["most_games"]["riot_id"], "PlayerB#2")

        # Weekly best_kda requires 3+ games -> PlayerC#3 (2 games) is excluded
        w1 = payload["awards"]["weekly"]["week_1"]
        self.assertNotEqual(w1["best_kda"]["riot_id"], "PlayerC#3")
        self.assertEqual(w1["highest_damage_game"]["riot_id"], "PlayerA#1")

    def test_bug1_per_player_finalization_and_12h_deadline(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "PlayerA#1"},
            {"riot_id": "PlayerB#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("PlayerA#1", "p-a", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("PlayerB#2", "p-b", make_rank_entry("SILVER", "I", 40, 8, 8))
        factory = self._make_client_factory(api)

        # Pre-start snapshot
        t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        # Post-end run 1 (end + 10m): PlayerB fails with 500 -> PlayerA finalized, state NOT frozen
        api.set_rank("p-a", make_rank_entry("PLATINUM", "IV", 10, 15, 10))
        api.fail_account_status["playerb#2"] = 500
        t_end_1 = tracker.datetime(2027, 1, 4, 0, 10, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end_1)
        self.assertFalse(p1["frozen"])
        state1 = tracker.load_json_file(self.state_path)
        self.assertTrue(state1["players"]["playera#1"]["finalized"])
        self.assertFalse(state1["players"]["playerb#2"]["finalized"])

        # Post-end run 2 (end + 40m): PlayerA is locked (0 Riot calls for PlayerA); PlayerB recovers -> frozen=True
        api.calls.clear()
        api.fail_account_status.pop("playerb#2", None)
        api.set_rank("p-b", make_rank_entry("GOLD", "IV", 25, 12, 8))
        t_end_2 = tracker.datetime(2027, 1, 4, 0, 40, tzinfo=self.tz)
        p2 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end_2)
        self.assertTrue(p2["frozen"])
        self.assertFalse(any("PlayerA" in u or "p-a" in u for u in api.calls))
        self.assertTrue(any("PlayerB" in u for u in api.calls))

        # Separate sub-case: persistent failure freezes cleanly after 12h deadline with 0 Riot calls
        state_path2 = os.path.join(self.tmpdir.name, "state2.json")
        out_path2 = os.path.join(self.tmpdir.name, "out2.json")
        api.fail_account_status["playerb#2"] = 500
        p3 = tracker.run_tracker(self.cfg_path, state_path2, out_path2, "RGAPI-test-valid", factory, lambda _: t_end_1)
        self.assertFalse(p3["frozen"])

        api.calls.clear()
        t_deadline = tracker.datetime(2027, 1, 4, 12, 1, tzinfo=self.tz)
        p4 = tracker.run_tracker(self.cfg_path, state_path2, out_path2, "RGAPI-test-valid", factory, lambda _: t_deadline)
        self.assertTrue(p4["frozen"])
        self.assertEqual(api.calls, [])

    def test_bug2_dropped_connections_retry_twice_then_per_player_error(self) -> None:
        # 1. Verify default_http_get converts RemoteDisconnected, TimeoutError, ConnectionResetError
        for exc in (
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            TimeoutError("timed out"),
            ConnectionResetError("connection reset"),
        ):
            with mock.patch("urllib.request.urlopen", side_effect=exc):
                with self.assertRaises(tracker.RiotTransientNetworkError):
                    tracker.default_http_get("https://example.com", {})

        # 2. Verify run_tracker retries twice then succeeds for PlayerA, and isolates persistent drop on PlayerB
        self._write_cfg(base_config([
            {"riot_id": "PlayerA#1"},
            {"riot_id": "PlayerB#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("PlayerA#1", "p-a", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("PlayerB#2", "p-b", make_rank_entry("SILVER", "I", 40, 8, 8))

        # PlayerA drops twice, succeeds on 3rd attempt
        api.url_exceptions.append(("PlayerA", http.client.RemoteDisconnected("dropped 1")))
        api.url_exceptions.append(("PlayerA", TimeoutError("timeout 2")))
        # PlayerB drops 3 times (exceeds 2 retries -> per-player error)
        api.url_exceptions.append(("PlayerB", ConnectionResetError("reset 1")))
        api.url_exceptions.append(("PlayerB", ConnectionResetError("reset 2")))
        api.url_exceptions.append(("PlayerB", ConnectionResetError("reset 3")))

        sleeps: list[float] = []
        factory = self._make_client_factory(api, sleeps)
        t0 = tracker.datetime(2026, 12, 20, 20, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        by_key = {p["key"]: p for p in payload["players"]}
        self.assertIsNone(by_key["playera#1"]["update_error"])
        self.assertEqual(by_key["playera#1"]["current_rank"]["score"], 1450)
        self.assertIsNotNone(by_key["playerb#2"]["update_error"])
        self.assertIn("Couldn't update", by_key["playerb#2"]["update_error"])
        self.assertEqual(len(sleeps), 4)  # 2 retries for A + 2 retries for B

    def test_bug3_bad_riot_id_and_unexpected_riot_data_isolated(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "PlayerA#1"},
            {"riot_id": "MissingTagNoHash"},
            {"riot_id": "BadAccount#2"},
            {"riot_id": "BadRank#3"},
        ]))
        api = FakeRiotAPI()
        api.register_player("PlayerA#1", "p-a", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("BadAccount#2", "p-bad-acct", None)
        api.raw_account_bodies["badaccount#2"] = b'{"unexpected": true}'
        api.register_player("BadRank#3", "p-bad-rank", None)
        api.raw_rank_bodies["p-bad-rank"] = json.dumps([
            {"queueType": "RANKED_SOLO_5x5", "tier": "BANANA", "rank": "I", "leaguePoints": 10}
        ]).encode("utf-8")

        factory = self._make_client_factory(api)
        t0 = tracker.datetime(2026, 12, 20, 20, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        by_key = {p["key"]: p for p in payload["players"]}
        self.assertIsNone(by_key["playera#1"]["update_error"])
        self.assertEqual(by_key["playera#1"]["current_rank"]["score"], 1450)
        self.assertIn("Couldn't update", by_key["invalid:missingtagnohash"]["update_error"])
        self.assertIn("Couldn't update", by_key["badaccount#2"]["update_error"])
        self.assertIn("Couldn't update", by_key["badrank#3"]["update_error"])

        # Invalid API key must still abort the whole run
        with self.assertRaises(tracker.RiotAuthError):
            tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "BAD-KEY", factory, lambda _: t0)

    def test_bug4_single_match_download_failure_continues_and_retries(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 12, 10))
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)
        api.add_match("NA1_M1", make_match("NA1_M1", ms, 1800, [make_participant(puuid)]), puuid)
        api.add_match("NA1_M2", make_match("NA1_M2", ms + 1000, 1800, [make_participant(puuid)]), puuid)
        api.add_match("NA1_M3", make_match("NA1_M3", ms + 2000, 1800, [make_participant(puuid)]), puuid)
        api.fail_match_ids["NA1_M2"] = 500

        factory = self._make_client_factory(api)
        t_end = tracker.datetime(2027, 1, 4, 0, 5, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end)

        # M1 and M3 succeeded, M2 failed -> 2 games saved, error shown, NOT finalized/frozen
        self.assertEqual(p1["players"][0]["stats"]["games"], 2)
        self.assertIn("Couldn't update", p1["players"][0]["update_error"])
        self.assertFalse(p1["frozen"])
        state1 = tracker.load_json_file(self.state_path)
        self.assertNotIn("NA1_M2", state1["players"]["playera#1"]["skipped_match_ids"])
        self.assertFalse(state1["players"]["playera#1"]["finalized"])

        # Next run: M2 recovers -> retried and saved, error cleared, player finalized & frozen
        api.fail_match_ids.pop("NA1_M2", None)
        t_end_2 = tracker.datetime(2027, 1, 4, 0, 35, tzinfo=self.tz)
        p2 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end_2)
        self.assertEqual(p2["players"][0]["stats"]["games"], 3)
        self.assertIsNone(p2["players"][0]["update_error"])
        self.assertTrue(p2["frozen"])

    def test_folded_first_day_and_weekly_periods_from_config(self) -> None:
        self._write_cfg(base_config(
            [{"riot_id": "PlayerA#1"}],
            start="2026-12-19 23:59",
            end="2027-01-05 23:59",
        ))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "IV", 0, 0, 0))
        factory = self._make_client_factory(api)

        # Warmup before 23:59
        t_pre = tracker.datetime(2026, 12, 19, 23, 30, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_pre)

        # Add games across: Dec 19 23:59:30, Dec 22 (Week 1), Dec 29 (Week 2), Jan 4 (Final Days)
        def add_game(mid: str, dt: tracker.datetime, dmg: int) -> None:
            ms = int(dt.timestamp() * 1000)
            api.add_match(mid, make_match(mid, ms, 1800, [
                make_participant(puuid, 100, True, 8, 2, 6, damage=dmg)
            ]), puuid)

        add_game("NA1_DEC19", tracker.datetime(2026, 12, 19, 23, 59, 30, tzinfo=self.tz), 19000)
        add_game("NA1_W1", tracker.datetime(2026, 12, 22, 15, 0, tzinfo=self.tz), 25000)
        add_game("NA1_W2", tracker.datetime(2026, 12, 29, 15, 0, tzinfo=self.tz), 31000)
        add_game("NA1_FIN", tracker.datetime(2027, 1, 4, 15, 0, tzinfo=self.tz), 28000)

        api.set_rank(puuid, make_rank_entry("GOLD", "III", 20, 4, 0))
        t_end = tracker.datetime(2027, 1, 6, 0, 5, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t_end)

        awards = payload["awards"]
        self.assertNotIn("2026-12-19", awards["daily"])
        self.assertEqual(awards["daily"]["2026-12-20"]["most_games"]["value"], 1)  # Dec 19 23:59 folded into Dec 20
        self.assertEqual(awards["daily"]["2026-12-22"]["most_games"]["value"], 1)

        periods = {p["key"]: p for p in awards["weekly_periods"]}
        self.assertEqual(periods["week_1"]["start_date"], "2026-12-20")
        self.assertEqual(periods["week_1"]["end_date"], "2026-12-26")
        self.assertEqual(periods["week_2"]["start_date"], "2026-12-27")
        self.assertEqual(periods["week_2"]["end_date"], "2027-01-02")
        self.assertEqual(periods["final_days"]["start_date"], "2027-01-03")
        self.assertEqual(periods["final_days"]["end_date"], "2027-01-05")

        self.assertEqual(awards["weekly"]["week_1"]["most_games"]["value"], 2)  # Dec 19 + Dec 22
        self.assertEqual(awards["weekly"]["week_1"]["highest_damage_game"]["value"], 25000)
        self.assertEqual(awards["weekly"]["week_2"]["highest_damage_game"]["value"], 31000)
        self.assertEqual(awards["weekly"]["final_days"]["highest_damage_game"]["value"], 28000)

    def test_profile_icon_id_cached_and_failure_isolated(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        api.summoners[puuid] = {"profileIconId": 4567}
        factory = self._make_client_factory(api)

        # Run 1: fetches and caches profile_icon_id
        t1 = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        self.assertEqual(p1["players"][0]["profile_icon_id"], 4567)

        # Run 2: summoner-v4 fails with 500 -> keeps old icon, no update_error, rank/games still update
        api.fail_summoner_status[puuid] = 500
        api.set_rank(puuid, make_rank_entry("GOLD", "II", 72, 11, 10))
        ms = int(tracker.datetime(2026, 12, 21, 13, 0, tzinfo=self.tz).timestamp() * 1000)
        api.add_match("NA1_ICON_1", make_match("NA1_ICON_1", ms, 1800, [make_participant(puuid)]), puuid)
        t2 = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        p2 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t2)
        self.assertIsNone(p2["players"][0]["update_error"])
        self.assertEqual(p2["players"][0]["profile_icon_id"], 4567)
        self.assertEqual(p2["players"][0]["current_rank"]["score"], 1472)
        self.assertEqual(p2["players"][0]["stats"]["games"], 1)

        # Run 3: summoner-v4 recovers with new icon -> updates
        api.fail_summoner_status.pop(puuid, None)
        api.summoners[puuid] = {"profileIconId": 5890}
        t3 = tracker.datetime(2026, 12, 21, 15, 0, tzinfo=self.tz)
        p3 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t3)
        self.assertEqual(p3["players"][0]["profile_icon_id"], 5890)

    def test_lp_per_game_single_multi_promotion_master_decay_and_late_match(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "PromoPlayer#1"},
            {"riot_id": "MasterPlayer#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("PromoPlayer#1", "p-1", make_rank_entry("GOLD", "I", 85, 10, 10))
        api.register_player("MasterPlayer#2", "p-2", make_rank_entry("MASTER", "I", 200, 40, 35))
        factory = self._make_client_factory(api)

        # Warmup snapshot
        t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        # 1. Single game + promotion for PromoPlayer (Gold I 85 -> Plat IV 15 = +30 LP)
        #    MasterPlayer plays 1 win (+28 LP)
        g1_dt = tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz)
        api.add_match("NA1_P1", make_match("NA1_P1", int(g1_dt.timestamp() * 1000), 1800, [make_participant("p-1", win=True)]), "p-1")
        api.add_match("NA1_M1", make_match("NA1_M1", int(g1_dt.timestamp() * 1000), 1800, [make_participant("p-2", win=True)]), "p-2")
        api.set_rank("p-1", make_rank_entry("PLATINUM", "IV", 15, 11, 10))
        api.set_rank("p-2", make_rank_entry("MASTER", "I", 228, 41, 35))
        t1 = tracker.datetime(2026, 12, 21, 10, 40, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        # 2. Two games between snapshots for PromoPlayer -> both unmeasured; MasterPlayer decays (-50 LP, 0 games)
        g2_dt = tracker.datetime(2026, 12, 21, 11, 0, tzinfo=self.tz)
        g3_dt = tracker.datetime(2026, 12, 21, 11, 40, tzinfo=self.tz)
        api.add_match("NA1_P2", make_match("NA1_P2", int(g2_dt.timestamp() * 1000), 1800, [make_participant("p-1", win=True)]), "p-1")
        api.add_match("NA1_P3", make_match("NA1_P3", int(g3_dt.timestamp() * 1000), 1800, [make_participant("p-1", win=False)]), "p-1")
        api.set_rank("p-1", make_rank_entry("PLATINUM", "IV", 20, 12, 11))
        api.set_rank("p-2", make_rank_entry("MASTER", "I", 178, 41, 35))  # Decay: wins+losses unchanged!
        t2 = tracker.datetime(2026, 12, 21, 12, 20, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t2)

        # 3. Late match: MasterPlayer plays a loss (-23 LP), snapshot updates first, match ID arrives next run
        api.set_rank("p-2", make_rank_entry("MASTER", "I", 155, 41, 36))
        t3 = tracker.datetime(2026, 12, 21, 13, 20, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t3)

        g_late_dt = tracker.datetime(2026, 12, 21, 12, 40, tzinfo=self.tz)
        api.add_match("NA1_M_LATE", make_match("NA1_M_LATE", int(g_late_dt.timestamp() * 1000), 1800, [make_participant("p-2", win=False)]), "p-2")
        t4 = tracker.datetime(2026, 12, 21, 13, 30, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t4)

        by_key = {p["key"]: p for p in payload["players"]}
        promo_games = {g["match_id"]: g for g in by_key["promoplayer#1"]["recent_games"]}
        self.assertEqual(promo_games["NA1_P1"]["lp_change"], 30)
        self.assertIsNone(promo_games["NA1_P2"]["lp_change"])
        self.assertIsNone(promo_games["NA1_P3"]["lp_change"])
        self.assertEqual(by_key["promoplayer#1"]["stats"]["avg_win_lp"], 30.0)
        self.assertIsNone(by_key["promoplayer#1"]["stats"]["avg_loss_lp"])

        master_games = {g["match_id"]: g for g in by_key["masterplayer#2"]["recent_games"]}
        self.assertEqual(master_games["NA1_M1"]["lp_change"], 28)
        self.assertEqual(master_games["NA1_M_LATE"]["lp_change"], -23)
        self.assertEqual(by_key["masterplayer#2"]["stats"]["avg_win_lp"], 28.0)
        self.assertEqual(by_key["masterplayer#2"]["stats"]["avg_loss_lp"], -23.0)

    def test_valor_detection_and_minimum_wins_threshold(self) -> None:
        self._write_cfg(base_config([{"riot_id": "ValorPlayer#1"}]))
        api = FakeRiotAPI()
        puuid = "p-v"
        api.register_player("ValorPlayer#1", puuid, make_rank_entry("GOLD", "IV", 0, 0, 0))
        factory = self._make_client_factory(api)

        t = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t)

        # Play 2 wins: 22, 50 (only 1 other win and 0 losses -> Valor MUST NOT trigger yet)
        lp = 0
        wins = 0
        losses = 0
        for i, delta in enumerate((22, 50), start=1):
            g_dt = tracker.datetime(2026, 12, 21, i, 0, tzinfo=self.tz)
            api.add_match(f"NA1_V_{i}", make_match(f"NA1_V_{i}", int(g_dt.timestamp() * 1000), 1800, [make_participant(puuid, win=True)]), puuid)
            lp += delta
            wins += 1
            api.set_rank(puuid, make_rank_entry("GOLD", "IV", lp, wins, losses))
            p = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: g_dt + tracker.timedelta(minutes=35))

        self.assertEqual(p["players"][0]["stats"]["valor_count"], 0)

        # Play 3rd win (+24) -> now 2 other wins (22, 24) exist, median 23, 50 >= 1.7*23 -> Valor triggers on NA1_V_2
        g3_dt = tracker.datetime(2026, 12, 21, 3, 0, tzinfo=self.tz)
        api.add_match("NA1_V_3", make_match("NA1_V_3", int(g3_dt.timestamp() * 1000), 1800, [make_participant(puuid, win=True)]), puuid)
        lp += 24
        wins += 1
        api.set_rank(puuid, make_rank_entry("GOLD", "IV", lp, wins, losses))
        p3 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: g3_dt + tracker.timedelta(minutes=35))
        self.assertEqual(p3["players"][0]["stats"]["valor_count"], 1)
        self.assertEqual(p3["players"][0]["stats"]["avg_win_lp"], 23.0)

        # Add a 4th win (+25) AND a huge loss (-60) -> Valor remains NA1_V_2 only, never loss
        g4_dt = tracker.datetime(2026, 12, 21, 4, 0, tzinfo=self.tz)
        api.add_match("NA1_V_4", make_match("NA1_V_4", int(g4_dt.timestamp() * 1000), 1800, [make_participant(puuid, win=True)]), puuid)
        lp += 25
        wins += 1
        api.set_rank(puuid, make_rank_entry("GOLD", "III", lp - 100, wins, losses))
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: g4_dt + tracker.timedelta(minutes=35))

        g5_dt = tracker.datetime(2026, 12, 21, 5, 0, tzinfo=self.tz)
        api.add_match("NA1_L_1", make_match("NA1_L_1", int(g5_dt.timestamp() * 1000), 1800, [make_participant(puuid, win=False)]), puuid)
        losses += 1
        api.set_rank(puuid, make_rank_entry("GOLD", "IV", lp - 60, wins, losses))
        p_final = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: g5_dt + tracker.timedelta(minutes=35))

        stats = p_final["players"][0]["stats"]
        self.assertEqual(stats["valor_count"], 1)
        # Non-valor wins: (22 + 24 + 25) / 3 = 23.7 (50 is excluded)
        self.assertEqual(stats["avg_win_lp"], 23.7)
        self.assertEqual(stats["avg_loss_lp"], -60.0)
        games_by_id = {g["match_id"]: g for g in p_final["players"][0]["recent_games"]}
        self.assertTrue(games_by_id["NA1_V_2"]["is_valor"])
        self.assertFalse(games_by_id["NA1_L_1"]["is_valor"])

    def test_valor_new_rule_table_and_avg_win_lp_exclusion(self) -> None:
        cases = [
            # (name, deltas, expected_valor_deltas, expected_avg_win, expected_avg_loss, expected_net_lp)
            ("two_29_and_60", [29, 29, 60], [60], 29.0, None, 118),
            ("three_normal_wins", [20, 20, 21], [], 20.3, None, 61),
            ("one_60_win_two_losses", [60, -20, -21], [60], None, -20.5, 19),
            ("one_60_win_one_loss", [60, -20], [], 60.0, -20.0, 40),
            ("one_60_win_only", [60], [], 60.0, None, 60),
            ("two_big_wins_cancel", [29, 60, 62], [], 50.3, None, 151),
            ("three_25_and_two_valor", [25, 25, 25, 44, 45], [44, 45], 25.0, None, 164),
        ]

        for idx, (label, deltas, exp_valor_deltas, exp_avg_win, exp_avg_loss, exp_net_lp) in enumerate(cases):
            with self.subTest(case=label):
                self._write_cfg(base_config([{"riot_id": f"Master{idx}#NA1"}]))
                api = FakeRiotAPI()
                puuid = f"p-m-{idx}"
                lp = 200
                wins = 0
                losses = 0
                api.register_player(f"Master{idx}#NA1", puuid, make_rank_entry("MASTER", "", lp, wins, losses))
                factory = self._make_client_factory(api)
                st_path = os.path.join(self.tmpdir.name, f"state_v_{idx}.json")
                out_path = os.path.join(self.tmpdir.name, f"out_v_{idx}.json")

                t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
                tracker.run_tracker(self.cfg_path, st_path, out_path, "RGAPI-test-valid", factory, lambda _: t0)

                payload = None
                for g_i, delta in enumerate(deltas, start=1):
                    is_win = delta > 0
                    g_dt = tracker.datetime(2026, 12, 21, g_i, 0, tzinfo=self.tz)
                    mid = f"NA1_T{idx}_{g_i}"
                    api.add_match(mid, make_match(mid, int(g_dt.timestamp() * 1000), 1800, [make_participant(puuid, win=is_win)]), puuid)
                    lp += delta
                    if is_win:
                        wins += 1
                    else:
                        losses += 1
                    api.set_rank(puuid, make_rank_entry("MASTER", "", lp, wins, losses))
                    payload = tracker.run_tracker(
                        self.cfg_path, st_path, out_path, "RGAPI-test-valid",
                        factory, lambda _tz, d=g_dt: d + tracker.timedelta(minutes=35),
                    )

                player = payload["players"][0]
                stats = player["stats"]
                valor_deltas = sorted(
                    g["lp_change"] for g in player["recent_games"] if g["is_valor"]
                )
                self.assertEqual(valor_deltas, sorted(exp_valor_deltas))
                self.assertEqual(stats["valor_count"], len(exp_valor_deltas))
                self.assertEqual(stats["avg_win_lp"], exp_avg_win)
                self.assertEqual(stats["avg_loss_lp"], exp_avg_loss)
                self.assertEqual(player["net_lp"], exp_net_lp)

    def test_match_details_missing_opponent_and_backfill_older_games(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 12, 10))
        ms1 = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)
        ms2 = int(tracker.datetime(2026, 12, 21, 11, 0, tzinfo=self.tz).timestamp() * 1000)

        # Match 1 has an enemy MID lane opponent; Match 2 has no matching enemy position
        api.add_match(
            "NA1_OLD",
            make_match("NA1_OLD", ms1, 1800, [
                make_participant(puuid, 100, True, 9, 1, 7, position="MIDDLE", champion="Ahri", items=[6655, 3020, 0, 0, 0, 0, 3363]),
                make_participant("enemy-mid", 200, False, 2, 7, 3, position="MIDDLE", champion="Syndra", spells=(4, 12), keystone=8229),
            ]),
            puuid,
        )
        api.add_match(
            "NA1_NO_OPP",
            make_match("NA1_NO_OPP", ms2, 1800, [
                make_participant(puuid, 100, True, 5, 2, 4, position="TOP", champion="Garen"),
                make_participant("enemy-bot", 200, False, 1, 5, 2, position="BOTTOM", champion="Jinx"),
            ]),
            puuid,
        )

        # Seed state.json with NA1_OLD missing rich detail fields (simulating pre-update saved game)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({
                "version": 1,
                "frozen": False,
                "frozen_at": None,
                "players": {
                    "playera#1": {
                        "riot_id": "PlayerA#1",
                        "profile_icon_id": None,
                        "snapshots": [],
                        "games": {
                            "NA1_OLD": {
                                "match_id": "NA1_OLD",
                                "game_start_ms": ms1,
                                "game_duration": 1800,
                                "win": True,
                                "kills": 999,  # Sentinel to prove existing numbers are NOT overwritten!
                                "deaths": 1,
                                "assists": 7,
                                "team_kills": 16,
                                "cs": 180,
                                "gold_earned": 12000,
                                "damage_to_champions": 20000,
                                "vision_score": 30,
                                "team_position": "MIDDLE",
                                "champion": "Ahri",
                                "ddragon_champion": "Ahri",
                                "pentakills": 0,
                            }
                        },
                        "skipped_match_ids": [],
                        "update_error": None,
                        "finalized": False,
                        "finalized_at": None,
                    }
                },
            }, f)

        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        games = {g["match_id"]: g for g in p1["players"][0]["recent_games"]}
        self.assertEqual(games["NA1_OLD"]["kills"], 999)  # Preserved!
        self.assertEqual(games["NA1_OLD"]["items"], [6655, 3020, 0, 0, 0, 0, 3363])
        self.assertEqual(games["NA1_OLD"]["opponent"]["champion"], "Syndra")
        self.assertIsNone(games["NA1_NO_OPP"]["opponent"])

        # Second run must NOT re-download NA1_OLD or NA1_NO_OPP
        api.match_detail_calls.clear()
        t2 = tracker.datetime(2026, 12, 21, 12, 30, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t2)
        self.assertEqual(api.match_detail_calls, {})

    def test_carry_score_reference_even_game(self) -> None:
        roles = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
        ps = []
        for t in (0, 1):
            for r in roles:
                ps.append({
                    "t": t, "w": 1 - t, "r": r,
                    "k": 5, "d": 5, "a": 7,
                    "dmg": 20000, "gold": 12000, "cs": 200,
                    "vis": 20, "obj": 8000, "util": 15000,
                })
        scored = tracker.score_game_participants(ps, game_duration=1800)
        self.assertEqual([s["score"] for s in scored], [5.1, 5.1, 5.1, 5.0, 4.5, 5.1, 5.1, 5.1, 5.0, 4.5])
        self.assertEqual([s["score"] for s in scored[:5]], [s["score"] for s in scored[5:]])
        avg_score = sum(s["score"] for s in scored) / len(scored)
        self.assertTrue(4.9 <= avg_score <= 5.1)

    def test_carry_score_reference_uneven_game_mvp_ace(self) -> None:
        roles = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
        win_rows = [
            (4, 3, 8, 21000, 13000, 215, 18, 9000, 20000),
            (6, 3, 14, 16000, 12800, 180, 35, 28000, 14000),
            (9, 3, 9, 29000, 14200, 225, 22, 6000, 8000),
            (13, 2, 8, 34000, 16000, 250, 18, 12000, 6000),
            (1, 5, 22, 8000, 8500, 30, 70, 1500, 24000),
        ]
        lose_rows = [
            (5, 6, 4, 22000, 12100, 205, 15, 4000, 18000),
            (4, 8, 7, 13000, 10200, 160, 28, 12000, 15000),
            (6, 6, 5, 25000, 12000, 210, 20, 3000, 9000),
            (5, 7, 5, 21000, 11800, 215, 15, 3000, 5000),
            (0, 9, 14, 7000, 7000, 25, 60, 500, 16000),
        ]

        # 1. Direct participant scoring with whole-game / role-expected formula
        ps = []
        for t, w, rows in ((0, 1, win_rows), (1, 0, lose_rows)):
            for r, (k, d, a, dmg, gold, cs, vis, obj, util) in zip(roles, rows):
                ps.append({
                    "t": t, "w": w, "r": r, "k": k, "d": d, "a": a,
                    "dmg": dmg, "gold": gold, "cs": cs, "vis": vis, "obj": obj, "util": util,
                })
        scored = tracker.score_game_participants(ps, game_duration=1800)
        self.assertEqual([s["score"] for s in scored[:5]], [4.9, 7.1, 7.0, 8.4, 6.5])
        self.assertEqual([s["score"] for s in scored[5:]], [3.3, 3.0, 4.1, 3.1, 3.3])
        mvps = [s["role"] for s in scored if s["is_mvp"]]
        aces = [s["role"] for s in scored if s["is_ace"]]
        self.assertEqual(mvps, ["BOTTOM"])
        self.assertEqual(aces, ["MIDDLE"])

        # 2. Full end-to-end run_tracker using Riot API fields (heals + shields + 200*cc + 0.25*mit = util)
        self._write_cfg(base_config([
            {"riot_id": "WinBot#1"},
            {"riot_id": "LoseMid#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("WinBot#1", "p-winbot", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("LoseMid#2", "p-losemid", make_rank_entry("GOLD", "II", 50, 10, 10))
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        def to_riot_part(puuid: str, team_id: int, win: bool, role: str, row: tuple) -> dict:
            k, d, a, dmg, gold, cs, vis, obj, util = row
            # Encode util = heals + shields + 200*cc + 0.25*mit cleanly:
            cc = 10
            mit = 8000  # 200*10 + 0.25*8000 = 4000
            heals = util - 4000
            return make_participant(
                puuid, team_id, win, k, d, a,
                lane_cs=cs, jungle_cs=0, gold=gold, damage=dmg, vision=vis,
                position=role, obj_dmg=obj, heals=heals, shields=0, cc_time=cc, self_mitigated=mit,
            )

        participants = []
        for idx, (r, row) in enumerate(zip(roles, win_rows)):
            pid = "p-winbot" if r == "BOTTOM" else f"w-{idx}"
            participants.append(to_riot_part(pid, 100, True, r, row))
        for idx, (r, row) in enumerate(zip(roles, lose_rows)):
            pid = "p-losemid" if r == "MIDDLE" else f"l-{idx}"
            participants.append(to_riot_part(pid, 200, False, r, row))

        api.add_match("NA1_REF", make_match("NA1_REF", ms, 1800, participants), "p-winbot", "p-losemid")
        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        by_key = {p["key"]: p for p in payload["players"]}

        win_bot = by_key["winbot#1"]
        self.assertEqual(win_bot["carry_score"], 8.4)
        self.assertEqual(win_bot["stats"]["mvp_count"], 1)
        self.assertEqual(win_bot["stats"]["ace_count"], 0)
        self.assertTrue(win_bot["recent_games"][0]["is_mvp"])
        self.assertFalse(win_bot["recent_games"][0]["is_ace"])

        lose_mid = by_key["losemid#2"]
        self.assertEqual(lose_mid["carry_score"], 4.1)
        self.assertEqual(lose_mid["stats"]["mvp_count"], 0)
        self.assertEqual(lose_mid["stats"]["ace_count"], 1)
        self.assertTrue(lose_mid["recent_games"][0]["is_ace"])
        self.assertFalse(lose_mid["recent_games"][0]["is_mvp"])

    def test_carry_score_zero_games_no_score_no_crown(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "IdleOne#1"},
            {"riot_id": "IdleTwo#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("IdleOne#1", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("IdleTwo#2", "p-2", None)
        factory = self._make_client_factory(api)

        t1 = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        for p in payload["players"]:
            self.assertIsNone(p["carry_score"])
            self.assertEqual(p["stats"]["mvp_count"], 0)
            self.assertEqual(p["stats"]["ace_count"], 0)
        self.assertIsNone(payload["leaders"]["lp_race"])
        self.assertIsNone(payload["leaders"]["all_around"])
        for entry in payload["leaderboards"]["all_around"]:
            self.assertIsNone(entry["place"])
            self.assertIsNone(entry["carry_score"])

    def test_carry_score_missing_lane_opponent_and_missing_role(self) -> None:
        # 1. Missing lane opponent -> still judges whole-game & team share instead of clamping to 0.5
        ps_no_opp = [
            {"t": 0, "w": 1, "r": "TOP", "me": 1, "k": 5, "d": 5, "a": 5, "dmg": 99999, "gold": 99999, "cs": 500, "vis": 100, "obj": 50000, "util": 99999},
            {"t": 1, "w": 0, "r": "BOTTOM", "k": 5, "d": 5, "a": 5, "dmg": 100, "gold": 100, "cs": 10, "vis": 1, "obj": 0, "util": 0},
        ]
        res = tracker.score_game_for_player(ps_no_opp, game_duration=1800)
        self.assertIsNotNone(res)
        for stat in ("dmg", "gold", "cs", "vis", "obj", "util"):
            self.assertGreater(res["components"][stat], 0.55)
        self.assertGreater(res["score"], 6.0)

        # 2. Missing role falls back to MIDDLE weights & expectations
        ps_no_role = [
            {"t": 0, "w": 1, "r": "", "me": 1, "k": 5, "d": 5, "a": 7, "dmg": 25000, "gold": 13000, "cs": 200, "vis": 20, "obj": 8000, "util": 15000},
            {"t": 1, "w": 0, "r": "MIDDLE", "k": 5, "d": 5, "a": 7, "dmg": 20000, "gold": 12000, "cs": 200, "vis": 20, "obj": 8000, "util": 15000},
        ]
        ps_mid_role = [dict(ps_no_role[0], r="MIDDLE"), ps_no_role[1]]
        r_no = tracker.score_game_for_player(ps_no_role, game_duration=1800)
        r_mid = tracker.score_game_for_player(ps_mid_role, game_duration=1800)
        self.assertIsNotNone(r_no)
        self.assertIsNotNone(r_mid)
        self.assertEqual(r_no["score"], r_mid["score"])
        self.assertEqual(r_no["components"], r_mid["components"])

    def test_carry_score_support_weights_and_breakdown(self) -> None:
        self._write_cfg(base_config([{"riot_id": "SupPlayer#1"}]))
        api = FakeRiotAPI()
        puuid = "p-sup"
        api.register_player("SupPlayer#1", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        parts = [
            make_participant(puuid, 100, True, 1, 2, 18, lane_cs=30, jungle_cs=0, gold=9000, damage=9000, vision=75, position="UTILITY", obj_dmg=1000, heals=8000, shields=6000, cc_time=40, self_mitigated=12000),
            make_participant("ally-1", 100, True, 10, 2, 5, position="BOTTOM"),
            make_participant("opp-sup", 200, False, 1, 6, 8, lane_cs=30, jungle_cs=0, gold=7000, damage=7000, vision=40, position="UTILITY", obj_dmg=500, heals=2000, shields=2000, cc_time=15, self_mitigated=8000),
        ]
        api.add_match("NA1_SUP", make_match("NA1_SUP", ms, 1800, parts), puuid)
        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 13, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        sup = payload["players"][0]
        self.assertTrue(sup["stats"]["is_support"])
        keys = [b["key"] for b in sup["carry_breakdown"]]
        self.assertEqual(keys, ["kda", "kp", "dmg", "gold", "vis", "util"])
        self.assertNotIn("cs", keys)
        self.assertNotIn("obj", keys)
        self.assertGreaterEqual(sup["carry_score"], 6.5)

    def test_carry_score_eligibility_and_sorting_both_ways(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "LpChamp#1"},     # 3 games, +150 LP, lower Carry Score
            {"riot_id": "CarryKing#2"},   # 3 games, +20 LP, higher Carry Score + MVP
            {"riot_id": "UnderThree#3"},  # 2 games (ineligible), +300 LP and 9.5 Carry Score
        ]))
        api = FakeRiotAPI()
        api.register_player("LpChamp#1", "p-lp", make_rank_entry("GOLD", "IV", 0, 0, 0))
        api.register_player("CarryKing#2", "p-cs", make_rank_entry("GOLD", "IV", 0, 0, 0))
        api.register_player("UnderThree#3", "p-u3", make_rank_entry("GOLD", "IV", 0, 0, 0))
        factory = self._make_client_factory(api)

        t0 = tracker.datetime(2026, 12, 20, 23, 0, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0)

        api.set_rank("p-lp", make_rank_entry("GOLD", "III", 50, 3, 0))   # +150 LP
        api.set_rank("p-cs", make_rank_entry("GOLD", "IV", 20, 2, 1))    # +20 LP
        api.set_rank("p-u3", make_rank_entry("GOLD", "I", 0, 2, 0))      # +300 LP

        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)
        for i in range(3):
            api.add_match(f"NA1_LP_{i}", make_match(f"NA1_LP_{i}", ms + i * 1000, 1800, [
                make_participant("p-lp", 100, True, 2, 6, 3, lane_cs=140, gold=9500, damage=12000, vision=12, position="MIDDLE"),
                make_participant("opp-lp", 200, False, 8, 2, 6, lane_cs=220, gold=14000, damage=26000, vision=25, position="MIDDLE"),
            ]), "p-lp")
            api.add_match(f"NA1_CS_{i}", make_match(f"NA1_CS_{i}", ms + 10000 + i * 1000, 1800, [
                make_participant("p-cs", 100, i < 2, 12, 1, 9, lane_cs=240, gold=15500, damage=34000, vision=32, position="MIDDLE", obj_dmg=15000),
                make_participant("opp-cs", 200, i >= 2, 2, 8, 2, lane_cs=150, gold=9500, damage=12000, vision=14, position="MIDDLE", obj_dmg=2000),
            ]), "p-cs")
        for i in range(2):
            api.add_match(f"NA1_U3_{i}", make_match(f"NA1_U3_{i}", ms + 20000 + i * 1000, 1800, [
                make_participant("p-u3", 100, True, 18, 0, 10, lane_cs=260, gold=17000, damage=40000, vision=35, position="MIDDLE", obj_dmg=18000),
                make_participant("opp-u3", 200, False, 0, 9, 1, lane_cs=120, gold=8000, damage=8000, vision=10, position="MIDDLE", obj_dmg=1000),
            ]), "p-u3")

        t1 = tracker.datetime(2026, 12, 21, 16, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        lp_board = payload["leaderboards"]["lp_race"]
        cs_board = payload["leaderboards"]["all_around"]
        self.assertEqual([e["riot_id"] for e in lp_board], ["LpChamp#1", "CarryKing#2", "UnderThree#3"])
        self.assertEqual([e["riot_id"] for e in cs_board], ["CarryKing#2", "LpChamp#1", "UnderThree#3"])
        self.assertEqual(payload["leaders"]["lp_race"]["riot_id"], "LpChamp#1")
        self.assertEqual(payload["leaders"]["all_around"]["riot_id"], "CarryKing#2")
        self.assertIsNone(lp_board[2]["place"])
        self.assertIsNone(cs_board[2]["place"])

    def test_carry_score_older_saved_games_backfill_and_privacy(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 12, 10))
        ms1 = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)

        api.add_match(
            "NA1_LEGACY",
            make_match("NA1_LEGACY", ms1, 1800, [
                make_participant(puuid, 100, True, 9, 1, 7, position="MIDDLE", champion="Ahri"),
                make_participant("secret-other-puuid", 200, False, 2, 7, 3, position="MIDDLE", champion="Syndra"),
            ]),
            puuid,
        )

        # Seed legacy state without match_players -> build_site_payload loads with 0 errors
        legacy_state = {
            "version": 1,
            "frozen": False,
            "frozen_at": None,
            "players": {
                "playera#1": {
                    "riot_id": "PlayerA#1",
                    "profile_icon_id": None,
                    "snapshots": [],
                    "games": {
                        "NA1_LEGACY": {
                            "match_id": "NA1_LEGACY",
                            "game_start_ms": ms1,
                            "game_end_ms": ms1 + 1800_000,
                            "game_duration": 1800,
                            "win": True,
                            "kills": 777,
                            "deaths": 1,
                            "assists": 7,
                            "team_kills": 16,
                            "cs": 180,
                            "gold_earned": 12000,
                            "damage_to_champions": 20000,
                            "vision_score": 30,
                            "team_position": "MIDDLE",
                            "champion": "Ahri",
                            "ddragon_champion": "Ahri",
                            "pentakills": 0,
                            "items": [6655, 3020, 0, 0, 0, 0, 3363],
                            "summoner_spells": [4, 14],
                            "keystone_rune": 8112,
                            "primary_style": 8100,
                            "secondary_style": 8200,
                            "champ_level": 15,
                            "opponent": None,
                        }
                    },
                    "skipped_match_ids": [],
                    "update_error": None,
                    "finalized": False,
                    "finalized_at": None,
                }
            },
        }
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(legacy_state, f)

        # Direct build_site_payload on legacy state -> zero errors, carry_score is None
        cfg = tracker.load_json_file(self.cfg_path)
        tz = tracker.get_timezone(cfg["tournament"]["timezone"])
        start_dt = tracker.parse_config_datetime(cfg["tournament"]["start"], tz)
        end_dt = tracker.parse_config_datetime(cfg["tournament"]["end"], tz, is_end=True)
        now_dt = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=tz)
        legacy_payload = tracker.build_site_payload(cfg, legacy_state, now_dt, start_dt, end_dt, "active")
        self.assertIsNone(legacy_payload["players"][0]["carry_score"])

        # run_tracker backfills match_players once without overwriting existing kills=777
        factory = self._make_client_factory(api)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: now_dt)
        self.assertEqual(payload["players"][0]["recent_games"][0]["kills"], 777)
        self.assertIsNotNone(payload["players"][0]["carry_score"])

        # Privacy check: state.json has compact match_players without names/PUUIDs; site output has NO match_players
        saved_state = tracker.load_json_file(self.state_path)
        saved_mp = saved_state["players"]["playera#1"]["games"]["NA1_LEGACY"]["match_players"]
        self.assertEqual(len(saved_mp), 2)
        for rec in saved_mp:
            for forbidden in ("puuid", "riot_id", "riotIdGameName", "summonerName", "champion", "championName"):
                self.assertNotIn(forbidden, rec)
        with open(self.out_path, "r", encoding="utf-8") as f:
            self.assertNotIn("match_players", f.read())

        # Second run does NOT re-download NA1_LEGACY
        api.match_detail_calls.clear()
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: now_dt + tracker.timedelta(minutes=10))
        self.assertEqual(api.match_detail_calls, {})

    def test_true_ties_share_places_lp_and_carry_score(self) -> None:
        players = [
            {"key": "a#1", "riot_id": "Alpha#1", "eligible": True, "net_lp": 100, "carry_score": 7.5, "stats": {"win_rate": 0.6, "games": 5, "mvp_count": 2}},
            {"key": "b#2", "riot_id": "Beta#2", "eligible": True, "net_lp": 100, "carry_score": 7.5, "stats": {"win_rate": 0.6, "games": 5, "mvp_count": 2}},
            {"key": "c#3", "riot_id": "Gamma#3", "eligible": True, "net_lp": 100, "carry_score": 7.5, "stats": {"win_rate": 0.5, "games": 6, "mvp_count": 1}},
            {"key": "d#4", "riot_id": "Delta#4", "eligible": False, "net_lp": 200, "carry_score": 9.0, "stats": {"win_rate": 1.0, "games": 2, "mvp_count": 2}},
        ]
        lp_board, aa_board, _ = tracker._rank_boards(players)
        # Alpha & Beta are truly tied for 1st (same LP, win_rate, games); Gamma has lower win_rate -> 3rd
        self.assertEqual([(e["riot_id"], e["place"]) for e in lp_board], [
            ("Alpha#1", 1),
            ("Beta#2", 1),
            ("Gamma#3", 3),
            ("Delta#4", None),
        ])
        # Alpha & Beta are truly tied for 1st (same Carry Score, mvp_count, games); Gamma has fewer MVPs -> 3rd
        self.assertEqual([(e["riot_id"], e["place"]) for e in aa_board], [
            ("Alpha#1", 1),
            ("Beta#2", 1),
            ("Gamma#3", 3),
            ("Delta#4", None),
        ])

    def test_role_bound_item_saved_zero_and_backfilled(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 12, 10))
        ms1 = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)
        ms2 = int(tracker.datetime(2026, 12, 21, 11, 0, tzinfo=self.tz).timestamp() * 1000)

        api.add_match("NA1_RB_1", make_match("NA1_RB_1", ms1, 1800, [
            make_participant(puuid, 100, True, 5, 2, 12, position="UTILITY", role_bound_item=3869),
        ]), puuid)
        api.add_match("NA1_RB_MISSING", make_match("NA1_RB_MISSING", ms2, 1800, [
            make_participant(puuid, 100, True, 6, 2, 4, position="MIDDLE", role_bound_item=None),
        ]), puuid)

        # Seed NA1_RB_1 in state without role_bound_item -> loads cleanly, then backfills once
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({
                "version": 1, "frozen": False, "frozen_at": None,
                "players": {
                    "playera#1": {
                        "riot_id": "PlayerA#1", "profile_icon_id": None, "snapshots": [],
                        "games": {
                            "NA1_RB_1": {
                                "match_id": "NA1_RB_1", "game_start_ms": ms1, "game_end_ms": ms1 + 1800_000,
                                "game_duration": 1800, "win": True, "kills": 5, "deaths": 2, "assists": 12,
                                "team_kills": 15, "cs": 35, "gold_earned": 9000, "damage_to_champions": 9000,
                                "vision_score": 60, "team_position": "UTILITY", "champion": "Thresh",
                                "ddragon_champion": "Thresh", "pentakills": 0,
                                "items": [3869, 3117, 3190, 0, 0, 0, 3364], "summoner_spells": [4, 14],
                                "keystone_rune": 8465, "primary_style": 8400, "secondary_style": 8300,
                                "champ_level": 13, "opponent": None,
                                "match_players": [{"t": 0, "w": 1, "r": "UTILITY", "me": 1, "k": 5, "d": 2, "a": 12, "dmg": 9000, "gold": 9000, "cs": 35, "vis": 60, "obj": 1000, "util": 12000}],
                            }
                        },
                        "skipped_match_ids": [], "update_error": None, "finalized": False, "finalized_at": None,
                    }
                },
            }, f)

        cfg = tracker.load_json_file(self.cfg_path)
        st = tracker.load_json_file(self.state_path)
        tz = tracker.get_timezone(cfg["tournament"]["timezone"])
        s_dt = tracker.parse_config_datetime(cfg["tournament"]["start"], tz)
        e_dt = tracker.parse_config_datetime(cfg["tournament"]["end"], tz, is_end=True)
        now_dt = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=tz)

        # Older game missing role_bound_item loads with zero errors
        pre_payload = tracker.build_site_payload(cfg, st, now_dt, s_dt, e_dt, "active")
        self.assertEqual(len(pre_payload["players"][0]["recent_games"]), 1)

        # Run tracker: backfills role_bound_item=3869 for NA1_RB_1 and stores 0 for missing roleBoundItem
        factory = self._make_client_factory(api)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: now_dt)
        games = {g["match_id"]: g for g in p1["players"][0]["recent_games"]}
        self.assertEqual(games["NA1_RB_1"]["role_bound_item"], 3869)
        self.assertEqual(games["NA1_RB_MISSING"]["role_bound_item"], 0)

        # Next run does not re-download either match
        api.match_detail_calls.clear()
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: now_dt + tracker.timedelta(minutes=5))
        self.assertEqual(api.match_detail_calls, {})

    def test_player_links_sanitization_blocks_unsafe_urls(self) -> None:
        valid = tracker.sanitize_player_links({
            "riot_id": "PlayerA#1",
            "twitch": "https://www.twitch.tv/kaostanza",
            "youtube": "https://youtube.com/@kaostanza",
            "x": "https://x.com/kaostanza",
        })
        self.assertEqual(valid, {
            "twitch": "https://www.twitch.tv/kaostanza",
            "youtube": "https://youtube.com/@kaostanza",
            "x": "https://x.com/kaostanza",
        })

        nested_twitter = tracker.sanitize_player_links({
            "riot_id": "PlayerB#2",
            "links": {
                "twitch": "https://twitch.tv/streamer",
                "youtube": "https://youtu.be/abc123",
                "x": "https://twitter.com/streamer",
            },
        })
        self.assertEqual(len(nested_twitter), 3)

        unsafe = tracker.sanitize_player_links({
            "riot_id": "Bad#1",
            "twitch": "http://twitch.tv/insecure",
            "youtube": "javascript:alert(1)",
            "x": "https://twitch.tv/wrong_platform",
        })
        self.assertEqual(unsafe, {})

        spoofed = tracker.sanitize_player_links({
            "riot_id": "Spoof#1",
            "twitch": "https://twitch.tv.evil.com/user",
            "youtube": "https://youtube.com@evil.com/user",
            "x": "https://x.com/bad url",
        })
        self.assertEqual(spoofed, {})

    def test_performance_reference_table_exact(self) -> None:
        perf_cfg = {"lp_per_point": 120, "grandmaster_lp": 500, "challenger_lp": 800}
        cases = [
            (1400, 5.0, "Gold II"),
            (1400, 8.3, "Platinum III"),
            (1400, 2.3, "Silver II"),
            (1400, 6.5, "Gold I"),
            (3100, 9.6, "Challenger"),
            (3100, 7.7, "Grandmaster"),
            (3100, 3.0, "Master"),
            (3100, 2.0, "Diamond I"),
            (150, 0.2, "Iron IV"),
        ]
        for lobby_avg, carry_score, expected_display in cases:
            val = tracker.compute_performance_score(lobby_avg, carry_score, perf_cfg)
            rank_obj = tracker.performance_score_to_rank(val, perf_cfg)
            self.assertEqual(rank_obj["display"], expected_display, (lobby_avg, carry_score))

    def test_performance_unranked_players_and_too_few_ranks_fallback(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "RankedOne#1"},
            {"riot_id": "UnrankedTwo#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("RankedOne#1", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("UnrankedTwo#2", "p-2", None)
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        # Match 1 for RankedOne: 6 ranked (including p-1 at 1450 + 5 others at 1450) + 4 unranked -> lobby_avg 1450.0, lobby_ranked 6
        parts_6r = [make_participant("p-1", 100, True, 5, 5, 7, position="MIDDLE")]
        for i in range(5):
            pid = f"r6-{i}"
            api.set_rank(pid, make_rank_entry("GOLD", "II", 50, 10, 10))
            parts_6r.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 5, 5, 7, position="TOP"))
        for i in range(4):
            pid = f"u4-{i}"
            api.set_rank(pid, None)
            parts_6r.append(make_participant(pid, 200, False, 5, 5, 7, position="BOTTOM"))
        api.add_match("NA1_6R", make_match("NA1_6R", ms, 1800, parts_6r), "p-1")

        # Match 2 for RankedOne: only 3 ranked (p-1 + 2 others) -> lobby_ranked=3 < 4 -> uses p-1's own rank (1450)
        parts_3r = [make_participant("p-1", 100, True, 5, 5, 7, position="MIDDLE")]
        for i in range(2):
            pid = f"r3-{i}"
            api.set_rank(pid, make_rank_entry("IRON", "IV", 0, 1, 1))
            parts_3r.append(make_participant(pid, 200, False, 5, 5, 7, position="TOP"))
        for i in range(7):
            pid = f"u7-{i}"
            api.set_rank(pid, None)
            parts_3r.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 5, 5, 7, position="BOTTOM"))
        api.add_match("NA1_3R", make_match("NA1_3R", ms + 1000, 1800, parts_3r), "p-1")

        # Match 3 for UnrankedTwo: only 2 ranked + player is unranked too -> performance is None
        parts_u = [make_participant("p-2", 100, True, 5, 5, 7, position="MIDDLE")]
        for i in range(2):
            pid = f"ru-{i}"
            api.set_rank(pid, make_rank_entry("GOLD", "IV", 0, 5, 5))
            parts_u.append(make_participant(pid, 200, False, 5, 5, 7, position="TOP"))
        for i in range(7):
            pid = f"uu-{i}"
            api.set_rank(pid, None)
            parts_u.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 5, 5, 7, position="BOTTOM"))
        api.add_match("NA1_UNR", make_match("NA1_UNR", ms + 2000, 1800, parts_u), "p-2")

        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        by_key = {p["key"]: p for p in payload["players"]}

        g_by_id = {g["match_id"]: g for g in by_key["rankedone#1"]["recent_games"]}
        self.assertEqual(g_by_id["NA1_6R"]["lobby_ranked"], 6)
        self.assertEqual(g_by_id["NA1_6R"]["lobby_avg"], 1450.0)
        self.assertIsNotNone(g_by_id["NA1_6R"]["performance"])
        self.assertEqual(g_by_id["NA1_3R"]["lobby_ranked"], 3)
        self.assertIsNone(g_by_id["NA1_3R"]["lobby_avg"])
        self.assertEqual(g_by_id["NA1_3R"]["performance"]["tier"], "GOLD")  # Fallback to p-1's Gold II (1450)

        self.assertIsNone(by_key["unrankedtwo#2"]["recent_games"][0]["performance"])
        self.assertIsNone(by_key["unrankedtwo#2"]["performance"])

    def test_performance_failed_lookups_retries_up_to_3_and_no_player_error(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        parts = [make_participant(puuid, 100, True, 8, 2, 6, position="MIDDLE")]
        for i in range(9):
            pid = f"opp-{i}"
            api.set_rank(pid, make_rank_entry("GOLD", "I", 0, 10, 10))
            api.raw_rank_bodies[pid] = b"bad-json"  # Force error on all 9 others
            parts.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 4, 4, 4, position="TOP"))
        api.add_match("NA1_RETRY", make_match("NA1_RETRY", ms, 1800, parts), puuid)

        factory = self._make_client_factory(api)
        t0 = tracker.datetime(2026, 12, 21, 13, 0, tzinfo=self.tz)

        # Runs 1, 2, 3: errors keep lobby_ranked=1 (<4), no player update_error, retries up to 3 times
        for attempt in (1, 2, 3):
            payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0 + tracker.timedelta(minutes=attempt * 10))
            p = payload["players"][0]
            self.assertIsNone(p["update_error"])
            self.assertEqual(p["stats"]["games"], 1)
            self.assertIsNotNone(p["carry_score"])
            self.assertIsNotNone(p["recent_games"][0]["performance"])  # Uses player fallback
            st = tracker.load_json_file(self.state_path)
            rec = st["players"]["playera#1"]["games"]["NA1_RETRY"]
            self.assertEqual(rec["lobby_attempts"], attempt)

        # Run 4: stopped retrying (lobby_attempts == 3) -> does NOT call other 9 ranks anymore
        api.calls.clear()
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t0 + tracker.timedelta(minutes=40))
        other_rank_calls = [u for u in api.calls if "/lol/league/v4/entries/by-puuid/opp-" in u]
        self.assertEqual(other_rank_calls, [])

        # Invalid API key during lobby lookup still aborts immediately
        st_fresh = os.path.join(self.tmpdir.name, "state_auth.json")
        out_fresh = os.path.join(self.tmpdir.name, "out_auth.json")
        with self.assertRaises(tracker.RiotAuthError):
            tracker.run_tracker(self.cfg_path, st_fresh, out_fresh, "BAD-KEY", factory, lambda _: t0)

    def test_performance_8_game_limit_per_run_and_continuation(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Grinder#1"}]))
        api = FakeRiotAPI()
        puuid = "p-g"
        api.register_player("Grinder#1", puuid, make_rank_entry("GOLD", "II", 50, 20, 10))
        ms = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)

        for g_idx in range(10):
            parts = [make_participant(puuid, 100, True, 7, 2, 6, position="MIDDLE")]
            for i in range(9):
                pid = f"g{g_idx}-p{i}"
                api.set_rank(pid, make_rank_entry("GOLD", "II", 50, 10, 10))
                parts.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 4, 4, 4, position="TOP"))
            mid = f"NA1_CAP_{g_idx}"
            api.add_match(mid, make_match(mid, ms + g_idx * 1000, 1800, parts), puuid)

        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)
        self.assertEqual(p1["players"][0]["stats"]["games"], 10)
        st1 = tracker.load_json_file(self.state_path)
        done1 = sum(1 for g in st1["players"]["grinder#1"]["games"].values() if "lobby_ranked" in g)
        self.assertEqual(done1, 8)

        # Run 2 finishes the remaining 2 games
        t2 = tracker.datetime(2026, 12, 21, 12, 10, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t2)
        st2 = tracker.load_json_file(self.state_path)
        done2 = sum(1 for g in st2["players"]["grinder#1"]["games"].values() if "lobby_ranked" in g)
        self.assertEqual(done2, 10)

        # Run 3 makes 0 lobby rank lookups (only 1 rank call for Grinder#1)
        api.calls.clear()
        t3 = tracker.datetime(2026, 12, 21, 12, 20, tzinfo=self.tz)
        tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t3)
        rank_calls = [u for u in api.calls if "/lol/league/v4/entries/by-puuid/" in u]
        self.assertEqual(len(rank_calls), 1)

    def test_performance_duo_game_looks_up_lobby_once_and_privacy(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "DuoOne#1"},
            {"riot_id": "DuoTwo#2"},
        ]))
        api = FakeRiotAPI()
        api.register_player("DuoOne#1", "p-d1", make_rank_entry("PLATINUM", "IV", 0, 10, 10))
        api.register_player("DuoTwo#2", "p-d2", make_rank_entry("PLATINUM", "IV", 0, 10, 10))
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        parts = [
            make_participant("p-d1", 100, True, 8, 2, 7, position="BOTTOM", items=[3031, 3085, 3006, 0, 0, 0, 3363], role_bound_item=0),
            make_participant("p-d2", 100, True, 1, 2, 15, position="UTILITY", items=[3869, 3117, 0, 0, 0, 0, 3364], role_bound_item=3869),
            make_participant("enemy-bot", 200, False, 2, 7, 3, position="BOTTOM", items=[3031, 3006, 0, 0, 0, 0, 3363], role_bound_item=0),
            make_participant("enemy-sup", 200, False, 1, 6, 4, position="UTILITY", items=[3870, 3158, 0, 0, 0, 0, 3364], role_bound_item=3870),
        ]
        api.set_rank("enemy-bot", make_rank_entry("PLATINUM", "IV", 0, 10, 10))
        api.set_rank("enemy-sup", make_rank_entry("PLATINUM", "IV", 0, 10, 10))
        for i in range(6):
            pid = f"duo-other-{i}"
            api.set_rank(pid, make_rank_entry("PLATINUM", "IV", 0, 10, 10))
            parts.append(make_participant(pid, 100 if i < 3 else 200, i < 3, 4, 4, 4, position="TOP"))
        api.add_match("NA1_DUO_LOBBY", make_match("NA1_DUO_LOBBY", ms, 1800, parts), "p-d1", "p-d2")

        factory = self._make_client_factory(api)
        t1 = tracker.datetime(2026, 12, 21, 13, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: t1)

        # Each of the 8 other players looked up exactly once
        for pid in ["enemy-bot", "enemy-sup"] + [f"duo-other-{i}" for i in range(6)]:
            cnt = sum(1 for u in api.calls if u.endswith(f"/by-puuid/{pid}"))
            self.assertEqual(cnt, 1, pid)

        by_key = {p["key"]: p for p in payload["players"]}
        g1 = by_key["duoone#1"]["recent_games"][0]
        g2 = by_key["duotwo#2"]["recent_games"][0]
        self.assertEqual(g1["lobby_avg"], 1600.0)
        self.assertEqual(g1["lobby_ranked"], 10)
        self.assertEqual(g2["lobby_avg"], 1600.0)
        self.assertEqual(g1["opponent"]["items"], [3031, 3006, 0, 0, 0, 0, 3363])
        self.assertEqual(g2["opponent"]["role_bound_item"], 3870)

        # Privacy: no other player PUUIDs, names, or individual ranks saved in state.json or site output
        with open(self.state_path, "r", encoding="utf-8") as f:
            raw_state = f.read()
        with open(self.out_path, "r", encoding="utf-8") as f:
            raw_out = f.read()
        for secret in ("enemy-bot", "enemy-sup", "duo-other-0"):
            self.assertNotIn(secret, raw_state)
            self.assertNotIn(secret, raw_out)

    def test_performance_older_saved_games_load_and_backfill_enemy_items_and_lobby(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 12, 10))
        ms1 = int(tracker.datetime(2026, 12, 21, 10, 0, tzinfo=self.tz).timestamp() * 1000)

        parts = [
            make_participant(puuid, 100, True, 8, 2, 6, position="MIDDLE", items=[6655, 3020, 0, 0, 0, 0, 3363]),
            make_participant("opp-mid", 200, False, 2, 7, 3, position="MIDDLE", champion="Syndra", items=[6653, 3020, 0, 0, 0, 0, 3363], role_bound_item=3870),
        ]
        api.set_rank("opp-mid", make_rank_entry("GOLD", "II", 50, 10, 10))
        for i in range(8):
            pid = f"leg-{i}"
            api.set_rank(pid, make_rank_entry("GOLD", "II", 50, 10, 10))
            parts.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 4, 4, 4, position="TOP"))
        api.add_match("NA1_OLD_PERF", make_match("NA1_OLD_PERF", ms1, 1800, parts), puuid)

        # Seed old saved game missing opponent.items, opponent.role_bound_item, lobby_avg, lobby_ranked
        old_state = {
            "version": 1, "frozen": False, "frozen_at": None,
            "players": {
                "playera#1": {
                    "riot_id": "PlayerA#1", "profile_icon_id": None, "snapshots": [],
                    "games": {
                        "NA1_OLD_PERF": {
                            "match_id": "NA1_OLD_PERF", "game_start_ms": ms1, "game_end_ms": ms1 + 1800_000,
                            "game_duration": 1800, "win": True, "kills": 555, "deaths": 2, "assists": 6,
                            "team_kills": 16, "cs": 180, "gold_earned": 12000, "damage_to_champions": 20000,
                            "vision_score": 30, "team_position": "MIDDLE", "champion": "Ahri",
                            "ddragon_champion": "Ahri", "pentakills": 0,
                            "items": [6655, 3020, 0, 0, 0, 0, 3363], "role_bound_item": 0,
                            "summoner_spells": [4, 14], "keystone_rune": 8112, "primary_style": 8100,
                            "secondary_style": 8200, "champ_level": 15,
                            "opponent": {"champion": "Syndra", "ddragon_champion": "Syndra", "summoner_spells": [4, 12], "keystone_rune": 8229, "primary_style": 8200, "secondary_style": 8300, "champ_level": 14},
                            "match_players": [{"t": 0, "w": 1, "r": "MIDDLE", "me": 1, "k": 8, "d": 2, "a": 6, "dmg": 20000, "gold": 12000, "cs": 180, "vis": 30, "obj": 8000, "util": 12000}],
                        }
                    },
                    "skipped_match_ids": [], "update_error": None, "finalized": False, "finalized_at": None,
                }
            },
        }
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(old_state, f)

        cfg = tracker.load_json_file(self.cfg_path)
        tz = tracker.get_timezone(cfg["tournament"]["timezone"])
        s_dt = tracker.parse_config_datetime(cfg["tournament"]["start"], tz)
        e_dt = tracker.parse_config_datetime(cfg["tournament"]["end"], tz, is_end=True)
        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=tz)

        # Old state loads cleanly with 0 errors
        pre = tracker.build_site_payload(cfg, old_state, now_dt, s_dt, e_dt, "active")
        self.assertEqual(len(pre["players"][0]["recent_games"]), 1)

        # run_tracker backfills enemy items, role_bound_item, and lobby ranks without overwriting kills=555
        factory = self._make_client_factory(api)
        p1 = tracker.run_tracker(self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid", factory, lambda _: now_dt)
        g = p1["players"][0]["recent_games"][0]
        self.assertEqual(g["kills"], 555)
        self.assertEqual(g["opponent"]["items"], [6653, 3020, 0, 0, 0, 0, 3363])
        self.assertEqual(g["opponent"]["role_bound_item"], 3870)
        self.assertEqual(g["lobby_ranked"], 10)
        self.assertEqual(g["lobby_avg"], 1450.0)

    def test_live_game_ranked_other_queue_404_and_loading(self) -> None:
        self._write_cfg(base_config([
            {"riot_id": "Solo#1"},
            {"riot_id": "Flex#2"},
            {"riot_id": "Idle#3"},
            {"riot_id": "Loading#4"},
        ]))
        api = FakeRiotAPI()
        api.register_player("Solo#1", "p-solo", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("Flex#2", "p-flex", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("Idle#3", "p-idle", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("Loading#4", "p-load", make_rank_entry("GOLD", "II", 50, 10, 10))

        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        now_ms = int(now_dt.timestamp() * 1000)

        api.active_games["p-solo"] = {
            "gameId": 999001,
            "gameQueueConfigId": 420,
            "gameStartTime": now_ms - 840_000,
            "participants": [
                {"puuid": "p-solo", "championId": 103, "summonerName": "Solo"},
                {"puuid": "secret-other-puuid", "championId": 222, "riotId": "SecretEnemy#NA1"},
            ],
        }
        api.active_games["p-flex"] = {
            "gameId": 999002,
            "gameQueueConfigId": 440,
            "gameStartTime": now_ms - 300_000,
            "participants": [{"puuid": "p-flex", "championId": 103}],
        }
        # p-idle has no entry -> 404
        api.active_games["p-load"] = {
            "gameId": 999004,
            "gameQueueConfigId": 420,
            "gameStartTime": 0,
            "participants": [{"puuid": "p-load", "championId": 222}],
        }

        champ_calls = 0

        def fake_champ_map():
            nonlocal champ_calls
            champ_calls += 1
            return {103: ("Ahri", "Ahri"), 222: ("Jinx", "Jinx")}

        factory = self._make_client_factory(api)
        payload = tracker.run_tracker(
            self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
            factory, lambda _: now_dt, champion_map_fetcher=fake_champ_map,
        )
        by_key = {p["key"]: p for p in payload["players"]}

        self.assertEqual(champ_calls, 1)  # Fetched at most once per run
        self.assertEqual(by_key["solo#1"]["in_game"], {
            "champion_id": 103,
            "champion": "Ahri",
            "ddragon_champion": "Ahri",
            "started_ms": now_ms - 840_000,
            "checked_ms": now_ms,
            "match_id": "NA1_999001",
        })
        self.assertIsNone(by_key["flex#2"]["in_game"])
        self.assertIsNone(by_key["idle#3"]["in_game"])
        self.assertEqual(by_key["loading#4"]["in_game"]["started_ms"], now_ms)
        self.assertEqual(by_key["loading#4"]["in_game"]["champion"], "Jinx")

        # No other player's name, PUUID, or champion saved anywhere
        with open(self.state_path, "r", encoding="utf-8") as f:
            state_text = f.read()
        with open(self.out_path, "r", encoding="utf-8") as f:
            site_text = f.read()
        for forbidden in ("secret-other-puuid", "SecretEnemy"):
            self.assertNotIn(forbidden, state_text)
            self.assertNotIn(forbidden, site_text)

    def test_live_game_403_skips_rest_of_run_while_rank_403_stops_run(self) -> None:
        self._write_cfg(base_config([{"riot_id": "One#1"}, {"riot_id": "Two#2"}]))
        api = FakeRiotAPI()
        api.register_player("One#1", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("Two#2", "p-2", make_rank_entry("SILVER", "I", 30, 5, 5))
        api.fail_spectator_status["*"] = 403

        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        factory = self._make_client_factory(api)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            payload = tracker.run_tracker(
                self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
                factory, lambda _: now_dt,
            )

        self.assertEqual(len(api.spectator_calls), 1)
        self.assertIn("skipping live lookups", buf.getvalue().lower())
        for p in payload["players"]:
            self.assertIsNone(p["update_error"])
            self.assertIsNone(p["in_game"])
            self.assertIsNotNone(p["current_rank"])

        # 403 on rank endpoint still stops the whole run
        api_bad = FakeRiotAPI(auth_fail_status=403)
        api_bad.register_player("One#1", "p-1", make_rank_entry("GOLD", "II", 50, 10, 10))
        with self.assertRaises(tracker.RiotAuthError):
            tracker.run_tracker(
                self.cfg_path,
                os.path.join(self.tmpdir.name, "s403.json"),
                os.path.join(self.tmpdir.name, "o403.json"),
                "BAD-KEY",
                self._make_client_factory(api_bad),
                lambda _: now_dt,
            )

    def test_live_game_500_and_timeout_single_try_no_error(self) -> None:
        self._write_cfg(base_config([{"riot_id": "Err500#1"}, {"riot_id": "ErrTimeout#2"}]))
        api = FakeRiotAPI()
        api.register_player("Err500#1", "p-500", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("ErrTimeout#2", "p-to", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.fail_spectator_status["p-500"] = 500
        api.url_exceptions.append(("/lol/spectator/v5/active-games/by-summoner/p-to", TimeoutError("timed out")))

        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        payload = tracker.run_tracker(
            self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
            self._make_client_factory(api), lambda _: now_dt,
        )
        # Strictly 1 try per player (no retries)
        spec_urls = [u for u in api.calls if "/lol/spectator/v5/active-games/by-summoner/" in u]
        self.assertEqual(len(spec_urls), 2)
        self.assertEqual(api.spectator_calls, ["p-500"])
        for p in payload["players"]:
            self.assertIsNone(p["update_error"])
            self.assertIsNone(p["in_game"])

    def test_live_game_finished_match_clears_badge_and_champ_map_fail(self) -> None:
        self._write_cfg(base_config([{"riot_id": "PlayerA#1"}]))
        api = FakeRiotAPI()
        puuid = "p-a"
        api.register_player("PlayerA#1", puuid, make_rank_entry("GOLD", "II", 50, 10, 10))

        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        now_ms = int(now_dt.timestamp() * 1000)
        api.active_games[puuid] = {
            "gameId": 777,
            "gameQueueConfigId": 420,
            "gameStartTime": now_ms - 600_000,
            "participants": [{"puuid": puuid, "championId": 103}],
        }
        factory = self._make_client_factory(api)

        # champion.json fails -> badge still saved with null names
        p1 = tracker.run_tracker(
            self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
            factory, lambda _: now_dt, champion_map_fetcher=lambda: None,
        )
        ig = p1["players"][0]["in_game"]
        self.assertIsNotNone(ig)
        self.assertEqual(ig["champion_id"], 103)
        self.assertIsNone(ig["champion"])
        self.assertIsNone(ig["ddragon_champion"])
        self.assertEqual(ig["match_id"], "NA1_777")

        # Once NA1_777 finishes and appears in known_games, badge clears even if spectator still returns it
        parts = [make_participant(puuid, 100, True, 8, 2, 6, position="MIDDLE")]
        for i in range(9):
            pid = f"x-{i}"
            api.set_rank(pid, make_rank_entry("GOLD", "II", 50, 10, 10))
            parts.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 4, 4, 4, position="TOP"))
        api.add_match("NA1_777", make_match("NA1_777", now_ms - 600_000, 1800, parts), puuid)

        p2 = tracker.run_tracker(
            self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
            factory, lambda _: now_dt + tracker.timedelta(minutes=30),
            champion_map_fetcher=lambda: {103: ("Ahri", "Ahri")},
        )
        self.assertIsNone(p2["players"][0]["in_game"])

    def test_live_game_does_not_alter_lp_carry_or_leaderboards(self) -> None:
        self._write_cfg(base_config([{"riot_id": "A#1"}, {"riot_id": "B#2"}]))
        now_dt = tracker.datetime(2026, 12, 21, 14, 0, tzinfo=self.tz)
        ms = int(tracker.datetime(2026, 12, 21, 12, 0, tzinfo=self.tz).timestamp() * 1000)

        def setup_api(with_live: bool) -> FakeRiotAPI:
            api = FakeRiotAPI()
            api.register_player("A#1", "p-a", make_rank_entry("GOLD", "II", 50, 10, 10))
            api.register_player("B#2", "p-b", make_rank_entry("GOLD", "II", 20, 10, 10))
            parts = [make_participant("p-a", 100, True, 9, 1, 7, position="MIDDLE")]
            for i in range(9):
                pid = f"o-{i}"
                api.set_rank(pid, make_rank_entry("GOLD", "II", 40, 10, 10))
                parts.append(make_participant(pid, 100 if i < 4 else 200, i < 4, 4, 5, 4, position="TOP"))
            api.add_match("NA1_G1", make_match("NA1_G1", ms, 1800, parts), "p-a")
            if with_live:
                api.active_games["p-a"] = {
                    "gameId": 888,
                    "gameQueueConfigId": 420,
                    "gameStartTime": int(now_dt.timestamp() * 1000) - 300_000,
                    "participants": [{"puuid": "p-a", "championId": 103}],
                }
            return api

        api_no = setup_api(False)
        p_no = tracker.run_tracker(
            self.cfg_path, os.path.join(self.tmpdir.name, "s_no.json"), os.path.join(self.tmpdir.name, "o_no.json"),
            "RGAPI-test-valid", self._make_client_factory(api_no), lambda _: now_dt,
        )
        api_yes = setup_api(True)
        p_yes = tracker.run_tracker(
            self.cfg_path, os.path.join(self.tmpdir.name, "s_yes.json"), os.path.join(self.tmpdir.name, "o_yes.json"),
            "RGAPI-test-valid", self._make_client_factory(api_yes), lambda _: now_dt,
            champion_map_fetcher=lambda: {103: ("Ahri", "Ahri")},
        )

        self.assertEqual(p_no["leaderboards"], p_yes["leaderboards"])
        self.assertEqual(p_no["awards"], p_yes["awards"])
        for a, b in zip(p_no["players"], p_yes["players"]):
            a_copy = {k: v for k, v in a.items() if k != "in_game"}
            b_copy = {k: v for k, v in b.items() if k != "in_game"}
            self.assertEqual(a_copy, b_copy)

    def test_late_joiner_only_counts_games_after_joining(self) -> None:
        self._write_cfg(base_config([{"riot_id": "A#1"}, {"riot_id": "L#1", "joined": "2026-12-21 15:00"}]))
        api = FakeRiotAPI()
        api.register_player("A#1", "p-a", make_rank_entry("GOLD", "II", 50, 10, 10))
        api.register_player("L#1", "p-l", make_rank_entry("GOLD", "II", 20, 10, 10))

        def match(mid: str, hour: int) -> None:
            ms = int(tracker.datetime(2026, 12, 21, hour, 0, tzinfo=self.tz).timestamp() * 1000)
            parts = [make_participant("p-l", 100, True, 9, 1, 7, position="MIDDLE"),
                     make_participant("p-a", 200, False, 2, 6, 3, position="MIDDLE")]
            for i in range(8):
                parts.append(make_participant(f"o-{mid}-{i}", 100 if i < 4 else 200, i < 4, 4, 5, 4, position="TOP"))
            api.add_match(mid, make_match(mid, ms, 1800, parts), "p-l", "p-a")

        match("NA1_EARLY", 12)
        match("NA1_LATE", 16)
        payload = tracker.run_tracker(
            self.cfg_path, self.state_path, self.out_path, "RGAPI-test-valid",
            self._make_client_factory(api), lambda _: tracker.datetime(2026, 12, 21, 17, 0, tzinfo=self.tz),
        )
        by_id = {p["riot_id"]: p for p in payload["players"]}
        self.assertEqual(by_id["L#1"]["stats"]["games"], 1)
        self.assertEqual([g["match_id"] for g in by_id["L#1"]["recent_games"]], ["NA1_LATE"])
        self.assertFalse(by_id["L#1"]["eligible"])
        # Everyone else is unaffected and still counts both games
        self.assertEqual(by_id["A#1"]["stats"]["games"], 2)

    def test_carry_score_unclamped_kp_and_death_duration_sensitivity(self) -> None:
        def make_10(kp_num: int, deaths: int) -> list[dict]:
            # Team 0 has 20 total kills; player 0 has kp_num takedowns and `deaths` deaths.
            roles = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
            ps = []
            for i, r in enumerate(roles):
                if i == 0:
                    k, d, a = kp_num // 2, deaths, kp_num - (kp_num // 2)
                else:
                    k, d, a = 4, 4, 4
                ps.append({
                    "t": 0, "w": 1, "r": r, "me": 1 if i == 0 else 0,
                    "k": k, "d": d, "a": a,
                    "dmg": 20000, "gold": 12000, "cs": 200, "vis": 20, "obj": 8000, "util": 15000,
                })
            for r in roles:
                ps.append({
                    "t": 1, "w": 0, "r": r,
                    "k": 4, "d": 4, "a": 4,
                    "dmg": 20000, "gold": 12000, "cs": 200, "vis": 20, "obj": 8000, "util": 15000,
                })
            return ps

        # Unclamped KP: 85% > 70%, and 15% < 30%
        kp_85 = tracker.score_game_for_player(make_10(17, 4), game_duration=1800)["components"]["kp"]
        kp_70 = tracker.score_game_for_player(make_10(14, 4), game_duration=1800)["components"]["kp"]
        kp_30 = tracker.score_game_for_player(make_10(6, 4), game_duration=1800)["components"]["kp"]
        kp_15 = tracker.score_game_for_player(make_10(3, 4), game_duration=1800)["components"]["kp"]
        self.assertGreater(kp_85, kp_70)
        self.assertLess(kp_15, kp_30)

        # Death & duration sensitivity: 6 deaths in 15 min hurts strictly more than 6 deaths in 40 min
        short_6d = tracker.score_game_for_player(make_10(10, 6), game_duration=900)
        long_6d = tracker.score_game_for_player(make_10(10, 6), game_duration=2400)
        self.assertLess(short_6d["components"]["kda"], long_6d["components"]["kda"])
        self.assertLess(short_6d["score"], long_6d["score"])

        # Zero deaths beats 1 death at equal K+A
        zero_d = tracker.score_game_for_player(make_10(10, 0), game_duration=1800)
        one_d = tracker.score_game_for_player(make_10(10, 1), game_duration=1800)
        self.assertGreater(zero_d["components"]["kda"], one_d["components"]["kda"])

    def test_carry_score_whole_game_impact_and_opgg_ground_truth_cases(self) -> None:
        # Real match NA1_5702813200 (35m04s): GoatTeddy (TOP, 1/4/6 Yorick) placed 10th on op.gg
        m_yorick = [
            {"t": 0, "w": 0, "r": "TOP", "me": 1, "k": 1, "d": 4, "a": 6, "dmg": 28114, "gold": 11816, "cs": 245, "vis": 36, "obj": 9776, "heal": 0, "shld": 0, "cc": 15, "mit": 39092},
            {"t": 0, "w": 0, "r": "JUNGLE", "k": 11, "d": 5, "a": 7, "dmg": 17594, "gold": 15792, "cs": 232, "vis": 37, "obj": 24409, "heal": 0, "shld": 0, "cc": 24, "mit": 45745},
            {"t": 0, "w": 0, "r": "MIDDLE", "k": 1, "d": 5, "a": 8, "dmg": 20968, "gold": 13060, "cs": 275, "vis": 34, "obj": 8852, "heal": 0, "shld": 0, "cc": 22, "mit": 15102},
            {"t": 0, "w": 0, "r": "BOTTOM", "k": 9, "d": 5, "a": 6, "dmg": 32806, "gold": 17454, "cs": 314, "vis": 39, "obj": 24210, "heal": 0, "shld": 0, "cc": 7, "mit": 20148},
            {"t": 0, "w": 0, "r": "UTILITY", "k": 1, "d": 4, "a": 17, "dmg": 5275, "gold": 10000, "cs": 22, "vis": 90, "obj": 2723, "heal": 906, "shld": 3436, "cc": 25, "mit": 15318},
            {"t": 1, "w": 1, "r": "TOP", "k": 6, "d": 1, "a": 2, "dmg": 29948, "gold": 15196, "cs": 292, "vis": 38, "obj": 20690, "heal": 1704, "shld": 0, "cc": 11, "mit": 19698},
            {"t": 1, "w": 1, "r": "JUNGLE", "k": 8, "d": 9, "a": 9, "dmg": 45193, "gold": 16111, "cs": 203, "vis": 19, "obj": 44214, "heal": 0, "shld": 0, "cc": 22, "mit": 35652},
            {"t": 1, "w": 1, "r": "MIDDLE", "k": 7, "d": 6, "a": 5, "dmg": 23511, "gold": 14298, "cs": 233, "vis": 36, "obj": 11309, "heal": 0, "shld": 0, "cc": 24, "mit": 36384},
            {"t": 1, "w": 1, "r": "BOTTOM", "k": 1, "d": 3, "a": 12, "dmg": 19166, "gold": 14497, "cs": 267, "vis": 29, "obj": 9540, "heal": 0, "shld": 0, "cc": 3, "mit": 12094},
            {"t": 1, "w": 1, "r": "UTILITY", "k": 1, "d": 4, "a": 15, "dmg": 8127, "gold": 9091, "cs": 26, "vis": 102, "obj": 1599, "heal": 1124, "shld": 3751, "cc": 51, "mit": 30205},
        ]
        res_y = tracker.score_game_participants(m_yorick, game_duration=2104)
        self.assertEqual(min(range(10), key=lambda i: res_y[i]["score"]), 0)  # 1/4/6 TOP is 10th
        self.assertLess(res_y[0]["score"], 3.5)
        self.assertEqual([r["role"] for r in res_y if r["is_ace"]], ["JUNGLE"])

        # Real match NA1_5702839912 (18m45s): 0/7/0 Top is 10th (feed <= 1.0), 6/0/2 Bot is MVP, 3/0/1 Jg is ACE
        m_yone = [
            {"t": 0, "w": 1, "r": "TOP", "k": 7, "d": 1, "a": 0, "dmg": 16512, "gold": 9885, "cs": 180, "vis": 9, "obj": 8000, "util": 8000},
            {"t": 0, "w": 1, "r": "JUNGLE", "k": 2, "d": 1, "a": 3, "dmg": 4100, "gold": 7668, "cs": 167, "vis": 10, "obj": 12000, "util": 9000},
            {"t": 0, "w": 1, "r": "MIDDLE", "k": 4, "d": 4, "a": 0, "dmg": 11088, "gold": 7204, "cs": 136, "vis": 9, "obj": 2000, "util": 4000},
            {"t": 0, "w": 1, "r": "BOTTOM", "k": 6, "d": 0, "a": 2, "dmg": 9087, "gold": 9984, "cs": 157, "vis": 7, "obj": 6000, "util": 3000},
            {"t": 0, "w": 1, "r": "UTILITY", "k": 1, "d": 1, "a": 6, "dmg": 6114, "gold": 5439, "cs": 18, "vis": 32, "obj": 1000, "util": 12000},
            {"t": 1, "w": 0, "r": "TOP", "me": 1, "k": 0, "d": 7, "a": 0, "dmg": 5566, "gold": 4500, "cs": 98, "vis": 9, "obj": 500, "util": 6000},
            {"t": 1, "w": 0, "r": "JUNGLE", "k": 3, "d": 0, "a": 1, "dmg": 4324, "gold": 6793, "cs": 128, "vis": 8, "obj": 2000, "util": 8000},
            {"t": 1, "w": 0, "r": "MIDDLE", "k": 3, "d": 5, "a": 3, "dmg": 8459, "gold": 6286, "cs": 112, "vis": 13, "obj": 500, "util": 4000},
            {"t": 1, "w": 0, "r": "BOTTOM", "k": 0, "d": 4, "a": 0, "dmg": 7418, "gold": 5859, "cs": 123, "vis": 3, "obj": 1000, "util": 2000},
            {"t": 1, "w": 0, "r": "UTILITY", "k": 1, "d": 4, "a": 4, "dmg": 9236, "gold": 5915, "cs": 50, "vis": 16, "obj": 1000, "util": 8000},
        ]
        res_yone = tracker.score_game_participants(m_yone, game_duration=1125)
        self.assertLessEqual(res_yone[5]["score"], 1.0)
        self.assertEqual(min(range(10), key=lambda i: res_yone[i]["score"]), 5)
        self.assertEqual([r["role"] for r in res_yone if r["is_mvp"]], ["BOTTOM"])
        self.assertEqual([r["role"] for r in res_yone if r["is_ace"]], ["JUNGLE"])

        # Stomp game NA1_5702832491 (18m58s): 12/2/7 Bot MVP scores >= 9.0, 0/6/3 Jg scores <= 2.0
        m_stomp = [
            {"t": 0, "w": 1, "r": "TOP", "k": 6, "d": 2, "a": 2, "dmg": 12876, "gold": 8186, "cs": 123, "vis": 10, "obj": 6000, "util": 6000},
            {"t": 0, "w": 1, "r": "JUNGLE", "k": 4, "d": 1, "a": 7, "dmg": 6076, "gold": 7654, "cs": 110, "vis": 12, "obj": 14000, "util": 7000},
            {"t": 0, "w": 1, "r": "MIDDLE", "k": 4, "d": 2, "a": 6, "dmg": 10136, "gold": 7305, "cs": 124, "vis": 11, "obj": 3000, "util": 4000},
            {"t": 0, "w": 1, "r": "BOTTOM", "k": 12, "d": 2, "a": 7, "dmg": 20720, "gold": 11787, "cs": 143, "vis": 6, "obj": 8000, "util": 3000},
            {"t": 0, "w": 1, "r": "UTILITY", "k": 2, "d": 2, "a": 12, "dmg": 8141, "gold": 6630, "cs": 30, "vis": 28, "obj": 4000, "util": 12000},
            {"t": 1, "w": 0, "r": "TOP", "k": 3, "d": 3, "a": 2, "dmg": 10162, "gold": 7623, "cs": 148, "vis": 9, "obj": 1000, "util": 5000},
            {"t": 1, "w": 0, "r": "JUNGLE", "k": 0, "d": 6, "a": 3, "dmg": 3971, "gold": 6223, "cs": 121, "vis": 10, "obj": 2000, "util": 6000},
            {"t": 1, "w": 0, "r": "MIDDLE", "k": 1, "d": 5, "a": 2, "dmg": 7655, "gold": 5726, "cs": 107, "vis": 8, "obj": 500, "util": 3000},
            {"t": 1, "w": 0, "r": "BOTTOM", "k": 1, "d": 9, "a": 3, "dmg": 11997, "gold": 6822, "cs": 114, "vis": 5, "obj": 500, "util": 2000},
            {"t": 1, "w": 0, "r": "UTILITY", "k": 4, "d": 5, "a": 1, "dmg": 3541, "gold": 6322, "cs": 23, "vis": 18, "obj": 500, "util": 8000},
        ]
        res_stomp = tracker.score_game_participants(m_stomp, game_duration=1138)
        self.assertEqual([r["role"] for r in res_stomp if r["is_mvp"]], ["BOTTOM"])
        self.assertGreaterEqual(res_stomp[3]["score"], 9.0)
        self.assertLessEqual(res_stomp[6]["score"], 2.0)

    def test_site_carry_score_green_threshold(self) -> None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "site", "app.js"), "r", encoding="utf-8") as f:
            app_js = f.read()
        with open(os.path.join(root, "site", "index.html"), "r", encoding="utf-8") as f:
            index_html = f.read()
        # Colours: red 2.0 and under, orange to 3.9, white 4.0 to 5.9, green 6.0 and up
        self.assertIn('if (r >= 6) return "score-high";', app_js)
        self.assertIn('if (r <= 2) return "score-low";', app_js)
        self.assertIn('if (r < 4) return "score-warn";', app_js)
        self.assertRegex(index_html, r"\./app\.js\?v=\d+")

class SiteFileSplitTests(unittest.TestCase):
    def _payload(self) -> dict:
        def game(i: int) -> dict:
            return {"match_id": f"M{i}", "kills": i, "cs": 200, "champ_level": 15,
                    "opponent": {"champion": "Ahri", "champ_level": 14, "primary_style": 8000}}
        return {"last_updated": "2026-12-21T12:00:00-06:00", "phase": "active", "players": [
            {"key": f"p{n}", "recent_games": [game(i) for i in range(n, 0, -1)], "net_lp": 1}
            for n in (0, 3, 10, 11, 60)
        ]}

    def test_split_shape_and_input_untouched(self) -> None:
        payload = self._payload()
        site, games = tracker.split_site_payload(payload)
        self.assertEqual(payload, self._payload())
        self.assertEqual(games["last_updated"], site["last_updated"])
        for p, n in zip(site["players"], (0, 3, 10, 11, 60)):
            self.assertEqual(p["recent_games_total"], n)
            self.assertEqual(len(p["recent_games"]), min(n, 10))
            self.assertEqual([g["match_id"] for g in games["players"][p["key"]]], [f"M{i}" for i in range(n, 0, -1)])
            self.assertEqual(p["recent_games"], games["players"][p["key"]][:10])
        self.assertEqual(games["players"]["p3"][0], {"match_id": "M3", "kills": 3, "opponent": {"champion": "Ahri"}})

    def test_files_are_compact_and_only_written_on_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "data.json")
            self.assertTrue(tracker.write_site_files(out, self._payload()))
            self.assertFalse(tracker.write_site_files(out, self._payload()))
            for name in ("data.json", "games.json"):
                with open(os.path.join(tmp, name), encoding="utf-8") as f:
                    raw = f.read()
                self.assertEqual(raw, json.dumps(json.loads(raw), separators=(",", ":"), ensure_ascii=False) + "\n")
            state = os.path.join(tmp, "state.json")
            tracker.write_json_if_changed(state, {"a": [1]})
            with open(state, encoding="utf-8") as f:
                self.assertEqual(f.read(), '{\n  "a": [\n    1\n  ]\n}\n')

    def test_failed_data_write_leaves_games_file_ahead(self) -> None:
        real = tracker.write_json_if_changed

        def flaky(path: str, data: object, compact: bool = False) -> bool:
            if path.endswith("data.json"):
                raise OSError("disk full")
            return real(path, data, compact)

        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "data.json")
            with mock.patch.object(tracker, "write_json_if_changed", flaky), self.assertRaises(OSError):
                tracker.write_site_files(out, self._payload())
            self.assertTrue(os.path.exists(os.path.join(tmp, "games.json")))
            self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()

