from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import urllib.error

import discord_posts as dp
import tracker
from tracker import get_timezone


def make_rank(tier: str, division: str = "II", lp: int = 40) -> dict:
    order = {"IRON": 0, "BRONZE": 400, "SILVER": 800, "GOLD": 1200, "PLATINUM": 1600, "EMERALD": 2000}
    div_lp = {"IV": 0, "III": 100, "II": 200, "I": 300}
    score = order.get(tier, 800) + div_lp.get(division, 0) + lp
    return {
        "tier": tier,
        "division": division,
        "lp": lp,
        "score": score,
        "display": f"{tier.title()} {division}",
    }


def make_player(
    key: str,
    riot_id: str,
    eligible: bool = True,
    net_lp: int = 0,
    carry_score: float | None = 6.5,
    start_rank: dict | None = None,
    current_rank: dict | None = None,
    wins: int = 3,
    losses: int = 2,
    current_streak: int = 0,
    recent_games: list | None = None,
    top_champions: list | None = None,
) -> dict:
    games = wins + losses
    return {
        "key": key,
        "riot_id": riot_id,
        "profile_icon_id": 1234,
        "eligible": eligible,
        "eligibility_progress": f"{games} of 3 games",
        "start_rank": start_rank,
        "current_rank": current_rank,
        "net_lp": net_lp,
        "carry_score": carry_score,
        "top_champions": top_champions if top_champions is not None else [{"champion": "Jinx", "ddragon_champion": "Jinx"}],
        "recent_games": recent_games if recent_games is not None else [],
        "stats": {
            "games": games,
            "wins": wins,
            "losses": losses,
            "win_rate": round(100 * wins / games, 1) if games else 0,
            "current_streak": current_streak,
            "mvp_count": 1,
            "ace_count": 0,
        },
    }


def make_game(
    match_id: str,
    end_epoch: float,
    win: bool = True,
    kills: int = 10,
    deaths: int = 2,
    assists: int = 8,
    champion: str = "Jinx",
    duration: int = 1800,
    pentakills: int = 0,
    lp_change: int | None = 25,
    carry_score: float | None = 7.2,
    is_mvp: bool = False,
    is_ace: bool = False,
    perf_display: str | None = "Emerald II",
) -> dict:
    return {
        "match_id": match_id,
        "game_start_ms": int((end_epoch - duration) * 1000),
        "game_end_ms": int(end_epoch * 1000),
        "game_duration": duration,
        "win": win,
        "kills": kills,
        "deaths": deaths,
        "assists": assists,
        "champion": champion,
        "ddragon_champion": champion,
        "pentakills": pentakills,
        "lp_change": lp_change,
        "carry_score": carry_score,
        "is_mvp": is_mvp,
        "is_ace": is_ace,
        "performance": {"display": perf_display} if perf_display else None,
    }


def base_config() -> dict:
    return {
        "tournament": {
            "name": "LoL Climb Race",
            "timezone": "America/Chicago",
            "start": "2026-12-20 00:00",
            "end": "2027-01-05 23:59",
            "min_games": 3,
        },
        "discord": dict(dp.DEFAULT_DISCORD_CONFIG),
    }


def base_site_data(players: list[dict], phase: str = "active", frozen: bool = False) -> dict:
    return {
        "is_sample": False,
        "tournament": base_config()["tournament"],
        "phase": phase,
        "frozen": frozen,
        "players": players,
    }


class TestDiscordPosts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "config.json")
        self.state_path = os.path.join(self.tmpdir.name, "state.json")
        self.site_path = os.path.join(self.tmpdir.name, "data.json")
        self.discord_path = os.path.join(self.tmpdir.name, "discord.json")
        self.webhook = "https://discord.com/api/webhooks/123456/secret_token_value"
        self.sent_payloads: list[dict] = []
        self.tz = get_timezone("America/Chicago")

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(base_config(), f)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({"players": {}}, f)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _write_site(self, data: dict) -> None:
        with open(self.site_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def _fake_sender_ok(self, _url: str, payload: dict) -> bool:
        self.sent_payloads.append(payload)
        return True

    def _run(self, now_epoch: float, sender=None) -> int:
        return dp.run_discord_posts(
            config_path=self.cfg_path,
            state_path=self.state_path,
            site_data_path=self.site_path,
            discord_state_path=self.discord_path,
            webhook_url=self.webhook,
            now_epoch=now_epoch,
            sender=sender or self._fake_sender_ok,
            version_fetcher=lambda: "16.24.1",
        )

    def test_first_run_silent_and_idempotent_and_files_untouched(self) -> None:
        now = datetime(2026, 12, 22, 14, 0, tzinfo=self.tz).timestamp()
        players = [
            make_player("a#1", "Alice#1", net_lp=50, carry_score=7.5, start_rank=make_rank("SILVER"), current_rank=make_rank("SILVER", "I", 90)),
            make_player("b#1", "Bob#1", net_lp=20, carry_score=6.0, start_rank=make_rank("SILVER"), current_rank=make_rank("SILVER")),
        ]
        self._write_site(base_site_data(players))
        with open(self.site_path, "rb") as f:
            site_bytes_before = f.read()
        with open(self.state_path, "rb") as f:
            state_bytes_before = f.read()

        self._run(now)
        self.assertEqual(len(self.sent_payloads), 0)
        self.assertTrue(os.path.exists(self.discord_path))

        # Second run with identical data posts nothing
        self._run(now + 600)
        self.assertEqual(len(self.sent_payloads), 0)

        with open(self.site_path, "rb") as f:
            self.assertEqual(f.read(), site_bytes_before)
        with open(self.state_path, "rb") as f:
            self.assertEqual(f.read(), state_bytes_before)

    def test_new_leader_lp_tie_and_carry_cooldown(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", net_lp=0, carry_score=6.0, current_rank=make_rank("SILVER"))
        p_b = make_player("b#1", "Bob#1", net_lp=0, carry_score=5.5, current_rank=make_rank("SILVER"))
        p_c = make_player("c#1", "Carl#1", eligible=False, net_lp=200, carry_score=9.0, wins=2, losses=0, current_rank=make_rank("GOLD"))
        self._write_site(base_site_data([p_a, p_b, p_c]))
        self._run(t0)  # baseline: Carl not eligible, Alice/Bob 0 LP -> no LP leader

        # Alice takes solo LP lead (Carl still ineligible so ignored)
        p_a["net_lp"] = 40
        p_b["net_lp"] = 20
        self._write_site(base_site_data([p_a, p_b, p_c]))
        self._run(t0 + 600)
        titles = [e["title"] for e in self.sent_payloads[-1]["embeds"]]
        self.assertIn("Alice takes the lead", titles)
        self.assertEqual(self.sent_payloads[-1]["embeds"][0]["description"], "First to lead the LP race.")

        # Tie at 40 LP -> posts nothing
        self.sent_payloads.clear()
        p_b["net_lp"] = 40
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0 + 1200)
        self.assertEqual(len(self.sent_payloads), 0)

        # Alice pulls ahead again after tie -> posts nothing because she was last leader
        p_a["net_lp"] = 60
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0 + 1800)
        self.assertEqual(len(self.sent_payloads), 0)

        # Bob passes Alice in LP and Carry (by < 0.1 carry -> no carry post, only LP post)
        p_b["net_lp"] = 80
        p_b["carry_score"] = 6.04  # rounds to 6.0 vs 6.0
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0 + 2400)
        titles = [e["title"] for e in self.sent_payloads[-1]["embeds"]]
        self.assertEqual(titles, ["Bob takes the lead"])

        # Bob takes Carry lead by >= 0.1 (after 3h from baseline)
        self.sent_payloads.clear()
        p_b["carry_score"] = 6.5
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0 + 4 * 3600)
        titles = [e["title"] for e in self.sent_payloads[-1]["embeds"]]
        self.assertEqual(titles, ["Bob takes the Carry Score lead"])

        # Alice takes Carry lead 1h later -> blocked by 3h carry cooldown
        self.sent_payloads.clear()
        p_a["carry_score"] = 7.0
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0 + 5 * 3600)
        self.assertEqual(len(self.sent_payloads), 0)

    def test_placements_suppress_rank_change_and_bounce_cooldown(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", eligible=False, carry_score=None, wins=0, losses=0, current_rank=None)
        self._write_site(base_site_data([p_a]))
        self._run(t0)

        # Placements finished (5 games) -> only placements post, no rank_change
        p_a["wins"] = 3
        p_a["stats"]["wins"] = 3
        p_a["stats"]["losses"] = 2
        p_a["stats"]["games"] = 5
        p_a["eligible"] = True
        p_a["current_rank"] = make_rank("SILVER", "II", 40)
        p_a["start_rank"] = make_rank("SILVER", "II", 40)
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 600)
        self.assertEqual(len(self.sent_payloads), 1)
        embeds = self.sent_payloads[0]["embeds"]
        self.assertEqual(len(embeds), 1)
        self.assertEqual(embeds[0]["title"], "Alice placed Silver II")
        self.assertIn("Won 3 of 5 placements.", embeds[0]["description"])

        # Division change (Silver II -> Silver I) posts nothing
        self.sent_payloads.clear()
        p_a["current_rank"] = make_rank("SILVER", "I", 50)
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 1200)
        self.assertEqual(len(self.sent_payloads), 0)

        # Missing rank temporarily -> NOT a demotion
        p_a["current_rank"] = None
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 1800)
        self.assertEqual(len(self.sent_payloads), 0)

        # Tier promotion Silver -> Gold
        p_a["current_rank"] = make_rank("GOLD", "IV", 10)
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 2400)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Alice hit Gold")

        # Demote Gold -> Silver (posts once), then promote Silver -> Gold within 12h (suppressed!)
        self.sent_payloads.clear()
        p_a["current_rank"] = make_rank("SILVER", "I", 75)
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 3000)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Alice dropped to Silver")

        self.sent_payloads.clear()
        p_a["current_rank"] = make_rank("GOLD", "IV", 10)
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 3600)
        self.assertEqual(len(self.sent_payloads), 0)

    def test_standout_games_priority_and_old_game_drop(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", current_rank=make_rank("SILVER"))
        self._write_site(base_site_data([p_a]))
        self._run(t0)

        # Add 1 pentakill+high carry (pentakill wins), 1 rough game, and 1 >3h old game (dropped)
        g_penta = make_game("NA1_1", t0 + 1000, pentakills=1, carry_score=9.8, is_mvp=True)
        g_rough = make_game("NA1_2", t0 + 1100, win=False, kills=0, deaths=9, assists=1, carry_score=0.8, lp_change=-22, perf_display="Iron IV")
        g_old = make_game("NA1_OLD", t0 - 4 * 3600, carry_score=9.9)
        p_a["recent_games"] = [g_rough, g_penta, g_old]
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 1500)

        embeds = self.sent_payloads[0]["embeds"]
        self.assertEqual(len(embeds), 2)
        titles = [e["title"] for e in embeds]
        self.assertIn("Alice got a pentakill", titles)
        self.assertIn("Alice had a rough one", titles)

    def test_streaks_jump_2_to_6_then_7(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", current_rank=make_rank("SILVER"), current_streak=2)
        self._write_site(base_site_data([p_a]))
        self._run(t0)

        # Jump from 2 to 6 wins -> posts once saying 6, next post at 7
        p_a["stats"]["current_streak"] = 6
        p_a["recent_games"] = [make_game(f"NA1_{i}", t0 + 100 + i, lp_change=20) for i in range(6)]
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 600)
        self.assertEqual(len(self.sent_payloads), 1)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Alice is on a 6 win streak")
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["description"], "+120 LP since it started.")

        # 7 wins -> posts at 7
        self.sent_payloads.clear()
        p_a["stats"]["current_streak"] = 7
        p_a["recent_games"].insert(0, make_game("NA1_7", t0 + 700, lp_change=20))
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 900)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Alice is on a 7 win streak")

    def test_daily_recap_windows_and_no_games(self) -> None:
        t0 = datetime(2026, 12, 24, 15, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", net_lp=50, carry_score=7.5, current_rank=make_rank("SILVER"))
        self._write_site(base_site_data([p_a]))
        self._run(t0)  # baseline

        # Add a game played at 6 PM Dec 24
        g_time = datetime(2026, 12, 24, 18, 0, tzinfo=self.tz).timestamp()
        p_a["recent_games"] = [make_game("NA1_REC1", g_time, carry_score=8.9, lp_change=25)]
        self._write_site(base_site_data([p_a]))

        # 11:29 PM -> too early
        self._run(datetime(2026, 12, 24, 23, 29, tzinfo=self.tz).timestamp())
        self.assertEqual(len(self.sent_payloads), 0)

        # 11:30 PM -> posts Daily recap, Dec 24
        self._run(datetime(2026, 12, 24, 23, 30, tzinfo=self.tz).timestamp())
        self.assertEqual(len(self.sent_payloads), 1)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Daily recap, Dec 24")

        # Second run after 11:30 PM same day -> no duplicate
        self.sent_payloads.clear()
        self._run(datetime(2026, 12, 24, 23, 45, tzinfo=self.tz).timestamp())
        self.assertEqual(len(self.sent_payloads), 0)

        # Dec 25 game -> test 12:10 AM Dec 26 late post (for Dec 25)
        g_dec25 = datetime(2026, 12, 25, 20, 0, tzinfo=self.tz).timestamp()
        p_a["recent_games"].insert(0, make_game("NA1_REC2", g_dec25, carry_score=8.1, lp_change=20))
        self._write_site(base_site_data([p_a]))
        self._run(datetime(2026, 12, 26, 0, 10, tzinfo=self.tz).timestamp())
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Daily recap, Dec 25")

        # Dec 26 game -> test 3:01 AM Dec 27 -> missed window, no post
        self.sent_payloads.clear()
        g_dec26 = datetime(2026, 12, 26, 20, 0, tzinfo=self.tz).timestamp()
        p_a["recent_games"].insert(0, make_game("NA1_REC3", g_dec26, carry_score=8.2, lp_change=20))
        self._write_site(base_site_data([p_a]))
        self._run(datetime(2026, 12, 27, 3, 1, tzinfo=self.tz).timestamp())
        self.assertEqual(len(self.sent_payloads), 0)

    def test_last_call_and_final_results(self) -> None:
        t0 = datetime(2027, 1, 4, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", eligible=True, net_lp=120, carry_score=8.2, start_rank=make_rank("SILVER"), current_rank=make_rank("GOLD"))
        p_b = make_player("b#1", "Bob#1", eligible=False, wins=1, losses=1, net_lp=20, carry_score=6.0, current_rank=make_rank("SILVER"))
        self._write_site(base_site_data([p_a, p_b]))
        self._run(t0)

        # 20 hours left -> last call fires once
        t_lc = datetime(2027, 1, 5, 4, 0, tzinfo=self.tz).timestamp()
        self._run(t_lc)
        # Posted late, so it shows the real time left
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "20 hours left")
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["fields"][0]["value"], "Bob needs 1 more")

        # Frozen -> final results fires once (1 winner since Alice leads both)
        self.sent_payloads.clear()
        self._write_site(base_site_data([p_a, p_b], phase="finished", frozen=True))
        self._run(t_lc + 3600)
        fin = self.sent_payloads[0]["embeds"][0]
        self.assertEqual(fin["title"], "The race is over")
        self.assertIn("1 winner.", fin["description"])

    def test_failed_send_retried_next_run_and_posted_once(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "Alice#1", current_rank=make_rank("SILVER"))
        self._write_site(base_site_data([p_a]))
        self._run(t0)

        p_a["current_rank"] = make_rank("GOLD", "IV", 20)
        self._write_site(base_site_data([p_a]))

        # First attempt fails -> nothing saved as posted
        self._run(t0 + 600, sender=lambda _u, _p: False)
        self.assertEqual(len(self.sent_payloads), 0)

        # Next attempt succeeds -> posted exactly once
        self._run(t0 + 1200)
        self.assertEqual(len(self.sent_payloads), 1)
        self.assertEqual(self.sent_payloads[0]["embeds"][0]["title"], "Alice hit Gold")

        # Third run -> nothing new
        self.sent_payloads.clear()
        self._run(t0 + 1800)
        self.assertEqual(len(self.sent_payloads), 0)

    def test_escaping_and_batch_splitting(self) -> None:
        t0 = datetime(2026, 12, 22, 12, 0, tzinfo=self.tz).timestamp()
        p_a = make_player("a#1", "@everyone_*`~|>User#1", current_rank=make_rank("SILVER"))
        self._write_site(base_site_data([p_a]))
        self._run(t0)

        # Add 12 standout games so >10 embeds splits into 2 messages
        p_a["recent_games"] = [
            make_game(f"NA1_B{i}", t0 + 100 + i, carry_score=9.7)
            for i in range(12)
        ]
        self._write_site(base_site_data([p_a]))
        self._run(t0 + 600)

        self.assertEqual(len(self.sent_payloads), 2)
        self.assertEqual(len(self.sent_payloads[0]["embeds"]), 10)
        self.assertEqual(len(self.sent_payloads[1]["embeds"]), 2)
        for payload in self.sent_payloads:
            self.assertEqual(payload["allowed_mentions"], {"parse": []})
        title = self.sent_payloads[0]["embeds"][0]["title"]
        self.assertIn("@\u200beveryone", title)
        self.assertIn("\\_\\*\\`\\~\\|\\>", title)

    def test_webhook_url_never_printed_on_error(self) -> None:
        buf = io.StringIO()
        err_404 = urllib.error.HTTPError(self.webhook, 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err_404), redirect_stdout(buf):
            ok = dp.send_webhook_payload(self.webhook, {"embeds": []})
        self.assertFalse(ok)
        out = buf.getvalue()
        self.assertIn("::warning::", out)
        self.assertNotIn("secret_token_value", out)
        self.assertNotIn(self.webhook, out)


class TestReviewFixes(unittest.TestCase):
    def test_new_streak_after_a_broken_one_posts_again(self) -> None:
        cfg = dict(dp.DEFAULT_DISCORD_CONFIG)
        now = 1_800_000_000.0

        def player(results: str, prefix: str) -> dict:
            games = [
                {"match_id": f"{prefix}{i}", "win": r == "W", "game_end_ms": (now - i * 60) * 1000, "lp_change": None}
                for i, r in enumerate(results)
            ]
            run = len(results) - len(results.lstrip(results[0]))
            return {
                "key": "a#1", "riot_id": "A#1", "current_rank": None, "start_rank": None,
                "recent_games": games, "stats": {"current_streak": run if results[0] == "W" else -run},
            }

        state = {"players": {"a#1": dp._initial_player_snapshot(player("WWLL", "old"), cfg["streak_steps"])}}
        titles = []
        for results, prefix in (("WWW", "x"), ("WWW", "x"), ("WWWL", "y"), ("WWWL", "y")):
            for ev in dp._collect_player_events({"players": [player(results, prefix)]}, state, cfg, None, now):
                titles.append(ev["embed"]["title"])
                ev["apply_state"](state)
        self.assertEqual(titles, ["A is on a 3 win streak"] * 2)

    def test_bad_webhook_address_is_never_printed(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertFalse(dp.send_webhook_payload("SECRET-no-scheme", {}))
            self.assertFalse(dp.send_webhook_payload("https://discord.com/api/webhooks/1/SEC RET", {}))
            self.assertFalse(dp.send_webhook_payload("https://example.com/SECRET", {}))
        self.assertNotIn("SEC", out.getvalue())

    def test_champion_names_read_naturally(self) -> None:
        for raw, shown in (("LeeSin", "Lee Sin"), ("Kaisa", "Kai'Sa"), ("MonkeyKing", "Wukong"), ("Jinx", "Jinx"), ("JarvanIV", "Jarvan IV"), ("MissFortune", "Miss Fortune")):
            self.assertEqual(dp.champion_display_name(raw), shown)


class DiscordCardLinkTests(unittest.TestCase):
    def test_each_card_in_a_discord_message_has_its_own_link(self):
        import discord_posts as dp
        cards = [dp.build_embed(title=f"Card {i}", color=1) for i in range(3)]
        urls = [e["url"] for e in dp.build_webhook_payload(cards)["embeds"]]
        self.assertEqual(len(set(urls)), 3)
        self.assertTrue(all(u.startswith(dp.SITE_URL) for u in urls))


class SplitHistoryTests(unittest.TestCase):
    """data.json only has the newest 10 games; posts must come out as if it had them all."""

    NOW = 1_798_160_000.0

    def _player(self, key: str, count: int, extra: int = 0) -> dict:
        total = count + extra
        games = [
            make_game(
                f"{key}_{i}", self.NOW - (total - i) * 600, win=True, lp_change=20,
                carry_score=9.8 if i % 4 == 0 else 5.0, pentakills=int(i % 9 == 0),
            )
            for i in range(total)
        ][::-1]
        rank = make_rank("GOLD")
        return make_player(key, f"{key}#1", wins=total, losses=0, current_streak=total,
                           start_rank=rank, current_rank=rank, recent_games=games)

    def _post(self, mode: str) -> tuple[list[dict], dict]:
        sent: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = lambda name: os.path.join(tmp, name)
            with open(path("config.json"), "w", encoding="utf-8") as f:
                json.dump(base_config(), f)
            for extra, now in ((0, self.NOW - 30000), (12, self.NOW)):
                site = base_site_data([self._player(f"p{n}", n, extra if n else 0) for n in (0, 3, 10, 11, 60)])
                site["last_updated"] = str(now)
                if mode == "full":
                    tracker.write_json_if_changed(path("data.json"), site)
                else:
                    tracker.write_site_files(path("data.json"), site)
                    if mode == "missing":
                        os.unlink(path("games.json"))
                    elif mode == "broken":
                        with open(path("games.json"), "w", encoding="utf-8") as f:
                            f.write("{oops")
                with contextlib.redirect_stdout(io.StringIO()):
                    code = dp.run_discord_posts(
                        path("config.json"), path("state.json"), path("data.json"), path("discord.json"),
                        "https://example.invalid", now, lambda _u, p: (sent.append(p), True)[1], lambda: "16.24.1",
                    )
                self.assertEqual(code, 0)
            with open(path("discord.json"), encoding="utf-8") as f:
                return sent, json.load(f)

    def test_split_files_give_identical_posts_and_history(self) -> None:
        full, split = self._post("full"), self._post("split")
        self.assertEqual(split, full)
        text = json.dumps(full[0])
        self.assertIn("72 win streak", text)
        self.assertIn("+1440 LP since it started.", text)  # 72 games x 20 LP needs the whole list
        self.assertGreater(len(full[1]["players"]["p60"]["seen_games"]), 10)

    def test_missing_or_broken_games_file_still_posts(self) -> None:
        missing, broken = self._post("missing"), self._post("broken")
        self.assertTrue(missing[0])
        self.assertEqual(broken, missing)

    def test_files_from_different_runs_never_repeat_or_skip(self) -> None:
        ids = [f"g{i}" for i in range(30)]
        recent = [{"match_id": m} for m in ids[:10]]
        for stored, expected in ((ids, ids), (["new"] + ids, ids), (ids[4:], ids), (ids[15:], ids[:10])):
            site = {"players": [{"key": "a", "recent_games": list(recent), "recent_games_total": 30}]}
            dp._restore_full_history(site, {"players": {"a": [{"match_id": m} for m in stored]}})
            self.assertEqual([g["match_id"] for g in site["players"][0]["recent_games"]], expected)


if __name__ == "__main__":
    unittest.main()
