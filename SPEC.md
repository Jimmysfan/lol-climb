# Build: League of Legends climbing tournament tracker

You are building a small website that tracks a two-week solo queue climbing race between friends. It must run for free on GitHub (Actions + Pages) and update itself with no PC left on.

Work in the phases at the bottom. Stop after each phase, show me what works, and wait for me. If something in this spec is impossible or the Riot API behaves differently than described, tell me. Do not silently work around it and do not invent data.

## 1. Tournament settings

Put all of this in `config.json`. Nothing below may be hardcoded elsewhere.

- Name: "LoL Climb Race" (placeholder, I may rename it)
- Start: 2026-12-19 23:05, America/Chicago
- End: 2027-01-05 23:59, America/Chicago
- Hard limit: ranked closes January 6, 2027 at 11:59 PM server time, then visible ranks reset to Iron IV. Never track past the tournament end date.
- Region: NA (platform `na1`, regional route `americas`)
- Queue: 420 only (Ranked Solo/Duo). Duo games count. Flex does not count.
- Minimum games to be eligible to win: 3
- Players (main accounts only, more may be added later):
  - Firebird#bravo
  - AgentED15#1501
  - IBG Emperor#7600
  - Wyattcool#2013
  - TheSeatbelt#Five2
  - Danielzbozz#LoL
  - CN ADKING#ruki

Riot IDs contain spaces, so URL-encode the name and tag separately.

## 2. How it runs

- `tracker.py`: Python 3, standard library only. Pulls data, computes scores, writes JSON.
- `data/state.json`: saved history (rank snapshots, processed games). Committed back to the repo by the workflow.
- `site/`: static HTML, CSS and plain JavaScript, no build step. Reads `site/data.json`, and `site/games.json` on demand.
- `site/data.json` (compact JSON): everything the page needs to draw, with `players[i].recent_games` holding only the newest 10 games and `players[i].recent_games_total` the full count.
- `site/games.json` (compact JSON): `{"last_updated": <same as data.json>, "players": {<key>: [every race game, newest first]}}`. The site loads it when someone presses "Show more"; `discord_posts.py` reads it for the full history and falls back to `data.json` if it is missing.
- `.github/workflows/update.yml`: runs at minutes 7 and 37 of every hour, plus a manual "Run workflow" button. It runs the tracker, commits changed data, then deploys `site/` to GitHub Pages.
  - Use `actions/checkout@v7`, `configure-pages@v6`, `upload-pages-artifact@v5`, `deploy-pages@v5`.
  - Deploy Pages from this workflow. Do not rely on a branch push to trigger it.
  - Permissions: `contents: write`, `pages: write`, `id-token: write`.
  - Add a concurrency group so two runs never overlap.

### Secrets

- `RIOT_API_KEY` and `DISCORD_WEBHOOK_URL` come from environment variables, set as GitHub Actions secrets.
- Never write them to a file, log, commit or the website. Never ask me to paste them in chat. Tell me where to enter them myself.
- The browser must never call the Riot API. Only `tracker.py` does.

## 3. Riot API

| Need | Endpoint |
|---|---|
| Riot ID to PUUID | `americas` `/riot/account/v1/accounts/by-riot-id/{name}/{tag}` |
| Current rank | `na1` `/lol/league/v4/entries/by-puuid/{puuid}`, entry where `queueType` is `RANKED_SOLO_5x5` |
| Game list | `americas` `/lol/match/v5/matches/by-puuid/{puuid}/ids?queue=420&startTime=&endTime=&start=&count=100` |
| Game details | `americas` `/lol/match/v5/matches/{matchId}` |

- Send the key in the `X-Riot-Token` header.
- Rate limit is 20 requests per second and 100 per 2 minutes. Throttle below that and obey `Retry-After` on a 429.
- PUUIDs are encrypted per API key, so look them up again every run. Do not assume a saved PUUID works after the key changes.
- Page through the game list if someone has over 100 games.
- Fetch each match once per run even if two tracked players were in it together.
- Never count the same game twice for the same player.
- Skip remakes (`gameEndedInEarlySurrender` is true, or the game lasted under 5 minutes).
- Count a game only if it started inside the tournament window.
- If one player fails, keep updating the others and show a small "couldn't update" note on that player.
- If the key is invalid or expired (401 or 403), stop, change no saved data, and fail the workflow with a message that says to replace the key.

## 4. Rank and LP

Convert every rank to one number:

- Iron 0, Bronze 400, Silver 800, Gold 1200, Platinum 1600, Emerald 2000, Diamond 2400
- Division IV +0, III +100, II +200, I +300, then add current LP
- Master, Grandmaster and Challenger are one ladder: 2800 + LP

**Riot has no rank history, so snapshots are critical.**

- Every run, save a timestamped snapshot for each player if their rank, LP, wins or losses changed.
- Start rank = the last snapshot before the start time. If there is none, use the first one after it and mark it "late start".
- Let me set a manual `start_rank` per player in the config to override this.
- An unranked player's start rank is the first rank seen after placements. Their placement games still count for stats.
- Before the start date, run in warmup mode: take snapshots, show current ranks and a countdown, count no games.
- The first run after the end takes the final snapshot and freezes everything permanently.

## 5. Stats per player

- **Climb:** start rank, current rank, peak rank, net LP gained or lost, LP per game
- **Performance:** KDA, gold per minute (GPM), CS per minute (CSM), damage to champions per minute, vision per minute, kill participation
- **Grind:** games, wins, losses, win rate, current streak, longest win streak, main role, top 3 champions

Compute averages from totals, not by averaging each game:

- KDA = (kills + assists) / max(1, deaths)
- CS = `totalMinionsKilled` + `neutralMinionsKilled`
- Per-minute stats = total / total minutes played
- Kill participation = (kills + assists) / team kills, summed over all games

Main role = most common `teamPosition`. `UTILITY` is support.

## 6. Two separate winners

### Board 1: LP race
Ranked by raw net LP. Most LP climbed wins.

### Board 2: All-around points
Each category gives 0 to 10 points on a straight line between a floor and a ceiling, clamped at both ends. Put the numbers in the config so I can tune them.

| Category | Who | 0 points | 10 points | Weight |
|---|---|---|---|---|
| Net LP | Everyone | -100 | +400 | 2 |
| KDA | Everyone | 1.0 | 5.0 | 1 |
| Win rate | Everyone | 40% | 65% | 1 |
| GPM | Non-supports | 300 | 500 | 1 |
| CSM | Non-supports | 5.0 | 9.0 | 1 |
| Vision per minute | Supports | 1.0 | 3.0 | 1 |
| Kill participation | Supports | 40% | 70% | 1 |

Both groups total the same weight (6), so the maximum is 60 for everyone. Show the breakdown by category so nobody argues about the math.

**Ties:** higher win rate, then more games.

**Eligibility:** players under the minimum still appear, but below eligible players, with "2 of 3 games" style progress.

## 7. Awards

Days run midnight to midnight, America/Chicago.

- **Daily:** biggest climb, biggest drop, best KDA game, most deaths in one game, most games played
- **Weekly (week 1 and week 2):** biggest climb, best KDA (3+ games), longest win streak, worst loss streak, most games played, highest damage game

Skip an award if nobody qualifies. Never show an empty or zero-value winner.

## 8. Website

One page that works well on phone and desktop. Order:

1. Header: tournament name, days left (or countdown), last updated time
2. Both leaders, side by side
3. Leaderboard with a switch between "LP race" and "All-around". Columns: place, player, start rank, current rank, net LP, games, win rate, KDA, GPM, CSM. On phones show place, player, current rank and net LP, with the rest on tap.
4. Rank over time: one line per player, hover or tap for exact rank and time, click a name to highlight that line. Label the axis with rank names, not raw numbers.
5. Awards: today, yesterday and weekly
6. Player detail on click: all stats, top champions, recent games, points breakdown

Design: make it look like it belongs to competitive League without copying Riot's client, logos or art. Avoid generic AI styling (purple gradients, identical rounded cards, glowing everything). Net LP must use a + or - sign as well as color. Player line colors must be distinguishable and stay the same for each player everywhere.

Champion icons can come from Data Dragon, with champion names as a fallback if images fail. `FiddleSticks` in match data is `Fiddlesticks` in Data Dragon.

Insert all names as text, never as raw HTML.

Footer: "Not endorsed by Riot Games and does not reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties."

## 9. Discord

Post through the webhook. Skip quietly if no webhook is set.

- **Daily recap**, first run after 9 AM: yesterday's awards and both top 3s, with a link to the site
- **Big moments**, combined into one message per run: new leader on either board, promotion to a new tier, pentakill, 5+ win streak, 5+ loss streak
- **Final results** once, after the end

Save what has been posted so nothing repeats. Set a custom `User-Agent`, since Discord can block Python's default one. Send `allowed_mentions: {"parse": []}` so a name can never ping anyone.

## 10. Testing

- Build a fake Riot API for tests that covers: a promotion to a new tier, a demotion, a Master player, an unranked player, a support, a remake, a duo game with two tracked players, a misspelled Riot ID, a 429, and an expired key.
- Check that running the tracker twice in a row changes nothing the second time.
- Work out one player's LP and points by hand and confirm they match.
- Any demo data must be clearly labelled "Sample data" on the page and must never end up in the real `data/state.json`.

## Phases

1. `tracker.py`, config and tests with the fake API
2. Website with sample data, so I can approve the look
3. GitHub workflow and Pages, with click-by-click setup steps for me
4. Discord posts
5. Live check: run with my real key and confirm every player's rank matches the client

**Phases 1, 3 and 5 matter most. The tracker must be live before Monday, December 21 so it records everyone's true starting rank. If time runs short, ship a plain website first and improve it after.**
