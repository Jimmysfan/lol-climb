# LoL Climb Race

Automated two-week League of Legends Solo/Duo climbing tournament tracker powered by Python 3 (standard library only), GitHub Actions, and GitHub Pages.

- Updates automatically on the schedule set at cron-job.org, right after any change to the site or tracker is pushed, and from the manual **Run workflow** button.
- Stores rank history and processed games in `data/state.json` and writes the website payload to `site/data.json` (scores plus each player's newest 10 games) and `site/games.json` (every race game, loaded only when someone presses "Show more").
- Deploys `site/` to GitHub Pages.

---

## Setup Guide (Click-by-Click)

### 1. Create a GitHub Repository

1. Sign in to [GitHub](https://github.com).
2. Click the **+** icon in the top-right corner → **New repository**.
3. Enter a repository name (for example, `lol-climb`).
4. Choose **Public** (GitHub Free requires a **Public** repository for GitHub Pages; your API key and Discord webhook stay private in GitHub Secrets).
5. Leave **"Add a README file"** and **".gitignore"** unchecked (this folder already has them).
6. Click **Create repository**.
7. Keep the page open — you will need the repository URL (e.g. `https://github.com/<your-username>/lol-climb.git`).

---

### 2. Enable GitHub Pages (GitHub Actions)

1. In your new repository on GitHub, click the **Settings** tab.
2. In the left sidebar under **Code and automation**, click **Pages**.
3. Under **Build and deployment** → **Source**, change the dropdown from **Deploy from a branch** to **GitHub Actions**.

---

### 3. Add Your Secrets (`RIOT_API_KEY` and `DISCORD_WEBHOOK_URL`)

Never put your API key or webhook URL in any file or commit. Add them directly in GitHub:

1. In your repository on GitHub, click the **Settings** tab.
2. In the left sidebar under **Security**, click **Secrets and variables** → **Actions**.
3. Click **New repository secret**:
   - **Name:** `RIOT_API_KEY`
   - **Secret:** paste your Riot API key
   - Click **Add secret**.
4. *(Optional, for Discord posts in Phase 4)* Click **New repository secret** again:
   - **Name:** `DISCORD_WEBHOOK_URL`
   - **Secret:** paste your Discord channel webhook URL
   - Click **Add secret**.

---

### 4. Hand Over From the PC Tracker Without Losing `data/state.json`

Follow these steps in order so your recorded starting ranks and snapshots in `data/state.json` move cleanly to GitHub:

1. **Wait for a clean pause in the PC tracker:** Look at the running `LoL Climb tracker` PowerShell window and wait until it prints `Next update in 5 minutes.`
2. **Close the PC tracker window** so it is no longer writing files while you push.
3. **Verify your data files exist** in the `Documents\lol-climb` folder:
   - `data\state.json`
   - `site\data.json`
4. Open PowerShell in the `Documents\lol-climb` folder and push the folder (including `data/state.json` and `site/data.json`) to your GitHub repository:

   ```powershell
   git init
   git branch -M main
   git add .
   git status
   git commit -m "Initial LoL Climb Race setup with starting rank snapshots"
   git remote add origin https://github.com/<your-username>/lol-climb.git
   git push -u origin main
   ```

   *(Before running `git commit`, check `git status` to make sure `data/state.json` and `site/data.json` are listed and no `.env` or secret files are present.)*
5. **Run the first GitHub Actions update manually:**
   - Go to your repository on GitHub → **Actions** tab.
   - Click **Update LoL Climb Race** in the left sidebar.
   - Click **Run workflow** → **Run workflow**.
   - Wait ~30–60 seconds for the green checkmark.
6. **Open your live site:** Go to **Settings** → **Pages** (or click the link under the `Deploy to GitHub Pages` step) to view your live URL.
7. **Leave the PC tracker closed** from now on — GitHub Actions handles every update automatically.

---

## Replacing an Expired Riot API Key

If you are using a 24-hour Riot development key, it will expire once a day. When that happens:

- The **Update LoL Climb Race** workflow fails with a red **X** and an error message:
  `Riot API key is invalid or expired. Replace RIOT_API_KEY in GitHub repository secrets and re-run.`
- **Your saved rank history (`data/state.json`) and website (`site/data.json`, `site/games.json`) are left completely untouched.**

To replace the key:

1. Visit the [Riot Developer Portal](https://developer.riotgames.com/) and regenerate your API key.
2. In your GitHub repository, go to **Settings** → **Secrets and variables** → **Actions**.
3. Click the pencil icon next to **`RIOT_API_KEY`**, paste the new key, and click **Update secret**.
4. Go to **Actions** → **Update LoL Climb Race** → **Run workflow** → **Run workflow** to resume updates immediately.

---

## Local Preview & Testing

- **Preview real `site/data.json`:**
  ```powershell
  python -m http.server 8000 --directory site
  ```
  Open `http://localhost:8000`
- **Preview sample data** (separate from real data):
  - `http://localhost:8000/?sample=warmup`
  - `http://localhost:8000/?sample=active`
  - `http://localhost:8000/?sample=finished`
- **Run unit tests** (uses an in-memory fake Riot API; never touches `data/state.json`, `site/data.json` or `site/games.json`):
  ```powershell
  python -m unittest discover -s tests -v
  ```

---

## Discord Posts

`discord_posts.py` posts race updates to the `DISCORD_WEBHOOK_URL` secret after each GitHub Pages deploy and stores posted event history in `data/discord.json`.

- **What posts:** `new_leader` (LP and Carry Score), `rank_change` (tier promotions/demotions), `daily_recap` (11:30 PM Chicago time), `final_results`, `streaks`, `standout_games` (pentakills, great/rough Carry Score games), `placements`, and `last_call` (24 hours left). The first run initializes silently without posting.
- **Settings (`config.json` -> `"discord"`):** `enabled`, `recap_time` (`"23:30"`), `last_call_hours` (`24`), `streak_steps` (`[3, 5, 7, 10]`), `great_game` (`9.5`), `rough_game` (`1.0`), and individual boolean switches for each of the 8 post types.
- **Send a test:** Run `python discord_posts.py --preview` locally to print JSON without sending, `python discord_posts.py --test` with `DISCORD_WEBHOOK_URL` set, or use the **Run workflow** button in GitHub Actions with `discord_test` checked.
- **Turn it off:** Set `"enabled": false` under `"discord"` in `config.json` (or remove the `DISCORD_WEBHOOK_URL` secret).

---

## Live Game Lookup & Auto-Refresh

- **In-game badge:** While the race is active, `tracker.py` checks Riot's Spectator v5 active-game endpoint once per player (ranked Solo/Duo queue only, single try with no retries). Auth or network errors on this lookup never fail a player or stop the run, and other players' names/IDs are never saved. Stale badges (>20 minutes since last check, >75 minutes since game start, or already in finished games) are hidden automatically on the site.
- **Auto-refresh:** Live pages check `./data.json` every 60 seconds (paused while the tab is hidden) and include a manual refresh button next to the "Updated..." timestamp. Updates refresh scores in place without closing an open player, resetting scroll position, or changing sort/chart/awards selections.
