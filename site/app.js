(function () {
  "use strict";

  const FALLBACK_DDRAGON = "16.24.1";
  const TIER_BANDS = [
    { name: "Iron", min: 0, max: 400, color: "#7a7572" },
    { name: "Bronze", min: 400, max: 800, color: "#b0744f" },
    { name: "Silver", min: 800, max: 1200, color: "#94a3b3" },
    { name: "Gold", min: 1200, max: 1600, color: "#d4a84f" },
    { name: "Platinum", min: 1600, max: 2000, color: "#38a89d" },
    { name: "Emerald", min: 2000, max: 2400, color: "#2fb873" },
    { name: "Diamond", min: 2400, max: 2800, color: "#5b9cf5" },
    { name: "Master+", min: 2800, max: 3800, color: "#a66ef0" },
  ];

  const ROLE_LABELS = {
    TOP: "Top",
    JUNGLE: "Jungle",
    MIDDLE: "Mid",
    BOTTOM: "Bot",
    UTILITY: "Support",
  };

  const AWARD_META = {
    biggest_climb: { label: "Biggest climb", format: (v) => formatSignedLp(v) },
    biggest_drop: { label: "Biggest drop", format: (v) => formatSignedLp(v) },
    best_kda_game: { label: "Best KDA in a game", format: (v) => `${Number(v).toFixed(2)} KDA` },
    best_kda: { label: "Best KDA (3+ games)", format: (v) => `${Number(v).toFixed(2)} KDA` },
    most_deaths_game: { label: "Most deaths in a game", format: (v) => `${v} ${Number(v) === 1 ? "death" : "deaths"}` },
    most_games: { label: "Most games played", format: (v) => `${v} ${Number(v) === 1 ? "game" : "games"}` },
    longest_win_streak: { label: "Longest win streak", format: (v) => `${v} ${Number(v) === 1 ? "win" : "wins"}` },
    worst_loss_streak: { label: "Worst loss streak", format: (v) => `${v} ${Number(v) === 1 ? "loss" : "losses"}` },
    highest_damage_game: { label: "Highest damage in a game", format: (v) => `${Number(v).toLocaleString()} damage` },
  };

  const state = {
    ddragonVersion: FALLBACK_DDRAGON,
    payload: null,
    sampleBundle: null,
    samplePhase: "active",
    sampleLoadedAt: 0,
    boardMode: "lp_race",
    chartMode: "lp",
    awardTab: "today",
    expandedKey: null,
    hoveredKey: null,
    countdownTimer: null,
    chartRenderFn: null,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function splitRiotId(riotId) {
    const str = String(riotId || "");
    const idx = str.indexOf("#");
    if (idx === -1) return [str, ""];
    return [str.slice(0, idx), str.slice(idx)];
  }

  function formatSignedLp(val) {
    if (val === null || val === undefined) return "0 LP";
    const n = Math.round(Number(val));
    if (n > 0) return `+${n} LP`;
    if (n < 0) return `${n} LP`;
    return "0 LP";
  }

  function formatSignedNum(val) {
    if (val === null || val === undefined) return "0";
    const n = Math.round(Number(val));
    if (n > 0) return `+${n}`;
    if (n < 0) return `${n}`;
    return "0";
  }

  function lpClass(val) {
    if (val === null || val === undefined || Number(val) === 0) return "lp-zero";
    return Number(val) > 0 ? "lp-pos" : "lp-neg";
  }

  function formatPct(ratio) {
    return `${(Number(ratio || 0) * 100).toFixed(0)}%`;
  }

  function formatDuration(sec) {
    const s = Math.max(0, Number(sec || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  function formatTimeAgo(epochMs, nowMs) {
    const diffSec = Math.max(0, Math.floor((nowMs - epochMs) / 1000));
    if (diffSec < 60) return "just now";
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) return `${mins} ${mins === 1 ? "minute" : "minutes"} ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
    const days = Math.floor(hours / 24);
    if (days < 7) return `${days} ${days === 1 ? "day" : "days"} ago`;
    return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" }).format(new Date(epochMs));
  }

  function formatExactTime(isoStr, tzName) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr || "");
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: tzName || "America/Chicago",
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      }).format(d);
    } catch (_) {
      return d.toLocaleString();
    }
  }

  function profileIconUrl(iconId) {
    if (iconId === null || iconId === undefined) return null;
    return `https://ddragon.leagueoflegends.com/cdn/${state.ddragonVersion}/img/profileicon/${encodeURIComponent(iconId)}.png`;
  }

  function championIconUrl(champ) {
    const norm = champ === "FiddleSticks" ? "Fiddlesticks" : champ;
    return `https://ddragon.leagueoflegends.com/cdn/${state.ddragonVersion}/img/champion/${encodeURIComponent(norm)}.png`;
  }

  function createAvatarImg(src, altText, fallbackLetter, className, sizePx) {
    const wrap = el("span", className);
    if (!src) {
      wrap.textContent = fallbackLetter;
      return wrap;
    }
    const img = document.createElement("img");
    img.src = src;
    img.alt = altText;
    img.width = sizePx;
    img.height = sizePx;
    img.loading = "lazy";
    img.addEventListener("error", () => {
      clearNode(wrap);
      wrap.textContent = fallbackLetter;
    });
    wrap.appendChild(img);
    return wrap;
  }

  function tierClassName(tier) {
    if (!tier) return "";
    return `tier-${String(tier).toLowerCase()}`;
  }

  function tierColorHex(tier) {
    const map = {
      iron: "#7a7572",
      bronze: "#b0744f",
      silver: "#94a3b3",
      gold: "#d4a84f",
      platinum: "#38a89d",
      emerald: "#2fb873",
      diamond: "#5b9cf5",
      master: "#a66ef0",
      grandmaster: "#e0525c",
      challenger: "#69c5f0",
    };
    return map[String(tier || "").toLowerCase()] || "#a3a3a8";
  }

  function createRankCrest(tier, className, sizePx) {
    const t = String(tier || "").toLowerCase();
    if (!t) return null;
    const img = document.createElement("img");
    img.src = `./img/${t}.svg`;
    img.alt = `${tier} crest`;
    img.className = className || "rank-crest";
    img.width = sizePx || 24;
    img.height = sizePx || 24;
    img.addEventListener("error", () => img.remove());
    return img;
  }

  function scoreToRankLabel(score) {
    const s = Math.round(score);
    if (s === 2800) return "Master";
    if (s > 2800) return `Master ${s - 2800} LP`;
    const tiers = ["Iron", "Bronze", "Silver", "Gold", "Platinum", "Emerald", "Diamond"];
    const divs = ["IV", "III", "II", "I"];
    const clamped = Math.max(0, s);
    const tierIdx = Math.min(tiers.length - 1, Math.floor(clamped / 400));
    const rem = clamped - tierIdx * 400;
    const divIdx = Math.min(3, Math.floor(rem / 100));
    const lp = rem - divIdx * 100;
    return lp === 0 ? `${tiers[tierIdx]} ${divs[divIdx]}` : `${tiers[tierIdx]} ${divs[divIdx]} ${lp} LP`;
  }

  function getReferenceNowMs(payload) {
    if (payload.is_sample && payload.last_updated) {
      return Date.parse(payload.last_updated) + (Date.now() - state.sampleLoadedAt);
    }
    return Date.now();
  }

  function formatHeadlineDate(payload) {
    const t = payload.tournament || {};
    const endStr = String(payload.end_iso || t.end || "");
    const d = new Date(endStr.includes("T") ? endStr : endStr.replace(" ", "T"));
    if (Number.isNaN(d.getTime())) return "tournament end";
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: t.timezone || "America/Chicago",
        month: "long",
        day: "numeric",
      }).format(d);
    } catch (_) {
      return "January 5";
    }
  }

  function updateHeaderTimes(payload) {
    const timeLeftEl = document.getElementById("time-left");
    const updatedEl = document.getElementById("last-updated");
    const nowMs = getReferenceNowMs(payload);

    if (payload.phase === "finished") {
      timeLeftEl.textContent = payload.frozen ? "Final results" : "Tournament ended";
    } else if (payload.phase === "warmup") {
      const startMs = Date.parse(payload.start_iso || "");
      const diffSec = Math.max(0, Math.floor((startMs - nowMs) / 1000));
      const h = Math.floor(diffSec / 3600);
      const m = Math.floor((diffSec % 3600) / 60);
      const s = diffSec % 60;
      timeLeftEl.textContent = `Starts in ${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`;
    } else {
      const endMs = Date.parse(payload.end_iso || "");
      const diffMs = Math.max(0, endMs - nowMs);
      const days = Math.floor(diffMs / 86400000);
      if (days >= 1) {
        timeLeftEl.textContent = `${days} ${days === 1 ? "day" : "days"} left`;
      } else {
        const diffSec = Math.floor(diffMs / 1000);
        const h = Math.floor(diffSec / 3600);
        const m = Math.floor((diffSec % 3600) / 60);
        const s = diffSec % 60;
        timeLeftEl.textContent = `${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s left`;
      }
    }

    const updatedMs = Date.parse(payload.last_updated || "");
    if (!Number.isNaN(updatedMs)) {
      updatedEl.textContent = `Updated ${formatTimeAgo(updatedMs, nowMs)}`;
    } else {
      updatedEl.textContent = "Waiting for first update";
    }
  }

  function renderHeader(payload) {
    const t = payload.tournament || {};
    const endLabel = formatHeadlineDate(payload);
    document.title = t.name || "LoL Climb Race";
    document.getElementById("headline").textContent = `Who climbs the most by ${endLabel}?`;

    const count = (payload.players || []).length;
    const minGames = t.min_games || 3;
    document.getElementById("subhead").textContent =
      `Solo/Duo queue, ${count} players, ${minGames} games to qualify, two winners.`;

    if (state.countdownTimer) clearInterval(state.countdownTimer);
    updateHeaderTimes(payload);
    state.countdownTimer = setInterval(() => updateHeaderTimes(payload), 1000);
  }

  function buildSparkline(player) {
    const pts = (player.snapshots || []).filter((s) => s.score !== null && s.score !== undefined);
    const startScore = player.start_rank ? Number(player.start_rank.score) : (pts[0] ? Number(pts[0].score) : 0);
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "sparkline-svg");
    svg.setAttribute("viewBox", "0 0 68 24");
    svg.setAttribute("aria-hidden", "true");

    const deltas = pts.map((s) => Number(s.score) - startScore);
    if (deltas.length < 2) {
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", "2");
      line.setAttribute("x2", "66");
      line.setAttribute("y1", "12");
      line.setAttribute("y2", "12");
      line.setAttribute("stroke", "#3a3a40");
      line.setAttribute("stroke-width", "1.5");
      svg.appendChild(line);
      return svg;
    }

    const minD = Math.min(0, ...deltas);
    const maxD = Math.max(0, ...deltas);
    const span = Math.max(20, maxD - minD);
    const padX = 4;
    const padY = 4;
    const w = 68 - padX * 2;
    const h = 24 - padY * 2;

    const coords = deltas.map((d, i) => {
      const x = padX + (i / (deltas.length - 1)) * w;
      const y = padY + h - ((d - minD) / span) * h;
      return [x, y];
    });

    const lastDelta = deltas[deltas.length - 1];
    const strokeColor = lastDelta > 0 ? "#34c77b" : lastDelta < 0 ? "#e55353" : "#6e6e75";

    const path = document.createElementNS(svgNS, "path");
    path.setAttribute(
      "d",
      coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
    );
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", strokeColor);
    path.setAttribute("stroke-width", "1.75");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    svg.appendChild(path);

    const [lx, ly] = coords[coords.length - 1];
    const dot = document.createElementNS(svgNS, "circle");
    dot.setAttribute("cx", lx.toFixed(1));
    dot.setAttribute("cy", ly.toFixed(1));
    dot.setAttribute("r", "2.2");
    dot.setAttribute("fill", strokeColor);
    svg.appendChild(dot);

    return svg;
  }

  function buildExpandedRow(player, colCount, payload) {
    const tr = el("tr", "expanded-row");
    const td = el("td");
    td.colSpan = colCount;

    const grid = el("div", "expanded-grid");
    const nowMs = getReferenceNowMs(payload);

    // Left: Recent games
    const left = el("div");
    left.appendChild(el("h3", "expanded-heading", "Recent games"));
    const games = player.recent_games || [];
    if (games.length === 0) {
      left.appendChild(el("div", "match-muted", "No games played yet"));
    } else {
      const list = el("div", "match-list");
      games.forEach((g) => {
        const row = el("div", `match-row${g.win ? "" : " is-loss"}`);
        row.appendChild(el("span", "match-muted match-time", formatTimeAgo(g.game_start_ms, nowMs)));
        row.appendChild(el("span", "match-muted match-dur", formatDuration(g.game_duration)));

        const champCell = el("div", "match-champ");
        const cName = g.ddragon_champion || g.champion || "Unknown";
        champCell.appendChild(
          createAvatarImg(championIconUrl(cName), cName, cName.slice(0, 1).toUpperCase(), "champ-portrait", 28)
        );
        champCell.appendChild(el("span", "match-champ-name", cName));
        row.appendChild(champCell);

        const kdaStack = el("div", "match-kda-stack");
        kdaStack.appendChild(el("span", "match-kda-raw", `${g.kills}/${g.deaths}/${g.assists}`));
        const kdaVal = (Number(g.kills) + Number(g.assists)) / Math.max(1, Number(g.deaths));
        kdaStack.appendChild(el("span", "match-kda-ratio", `${kdaVal.toFixed(2)} KDA`));
        row.appendChild(kdaStack);

        const mins = Math.max(1 / 60, Number(g.game_duration || 0) / 60);
        const csm = Number(g.cs || 0) / mins;
        row.appendChild(el("span", "match-num match-num-csm", `${csm.toFixed(1)} CS/m`));
        row.appendChild(el("span", "match-num", `${Number(g.damage_to_champions || 0).toLocaleString()} dmg`));

        list.appendChild(row);
      });
      left.appendChild(list);
    }

    // Right: Side summary + All-around breakdown
    const right = el("div");
    right.appendChild(el("h3", "expanded-heading", "Summary"));

    const facts = el("div", "side-facts");
    const addFact = (label, valueNodeOrText) => {
      const box = el("div");
      box.appendChild(el("div", "fact-label", label));
      const valEl = el("div", "fact-value");
      if (typeof valueNodeOrText === "string") valEl.textContent = valueNodeOrText;
      else valEl.appendChild(valueNodeOrText);
      box.appendChild(valEl);
      facts.appendChild(box);
    };

    if (player.peak_rank) {
      const peakWrap = el("span", "fact-value");
      const crest = createRankCrest(player.peak_rank.tier, "fact-crest", 18);
      if (crest) peakWrap.appendChild(crest);
      peakWrap.appendChild(el("span", tierClassName(player.peak_rank.tier), player.peak_rank.display));
      addFact("Peak rank", peakWrap);
    } else {
      addFact("Peak rank", "Unranked");
    }

    const roleName = player.stats.main_role ? (ROLE_LABELS[player.stats.main_role] || player.stats.main_role) : "None yet";
    addFact("Main role", roleName);

    const curStreak = player.stats.current_streak || 0;
    const curStreakText = curStreak > 0 ? `${curStreak}W` : curStreak < 0 ? `${Math.abs(curStreak)}L` : "0";
    addFact("Streaks", `${curStreakText} current, ${player.stats.longest_win_streak || 0}W best`);

    addFact(
      "Vision and KP",
      player.stats.games > 0
        ? `${Number(player.stats.vision_per_min).toFixed(2)}/m and ${formatPct(player.stats.kill_participation)}`
        : "No games yet"
    );
    right.appendChild(facts);

    right.appendChild(
      el(
        "h3",
        "expanded-heading",
        `All-around (${Number(player.points.total).toFixed(1)} / ${player.points.max_total})`
      )
    );
    const bList = el("div", "breakdown-list");
    (player.points.breakdown || []).forEach((cat) => {
      const item = el("div");
      const top = el("div", "breakdown-item-top");
      top.appendChild(el("span", "", cat.label));
      top.appendChild(el("strong", "", `${Number(cat.weighted_points).toFixed(1)} / ${Number(cat.max_points).toFixed(0)}`));
      const track = el("div", "breakdown-track");
      const fill = el("div", `breakdown-fill${cat.key === "net_lp" ? " is-lp" : ""}`);
      const pct = cat.max_points > 0 ? (cat.weighted_points / cat.max_points) * 100 : 0;
      fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
      track.appendChild(fill);
      item.appendChild(top);
      item.appendChild(track);
      bList.appendChild(item);
    });
    right.appendChild(bList);

    grid.appendChild(left);
    grid.appendChild(right);
    td.appendChild(grid);
    tr.appendChild(td);
    return tr;
  }

  function renderLeaderboard(payload) {
    const tbody = document.getElementById("leaderboard-body");
    const hdrPrimary = document.getElementById("hdr-primary");
    clearNode(tbody);

    const isAA = state.boardMode === "all_around";
    hdrPrimary.textContent = isAA ? "All-around" : "LP climbed";

    const playersByKey = new Map((payload.players || []).map((p) => [p.key, p]));
    const boardRows = (payload.leaderboards && payload.leaderboards[state.boardMode]) || [];
    const anyQualified = (payload.players || []).some((p) => p.eligible);
    const colCount = 10;

    boardRows.forEach((entry) => {
      const p = playersByKey.get(entry.key);
      if (!p) return;

      const isExpanded = state.expandedKey === p.key;
      const tr = el("tr", `lb-row${p.eligible ? "" : " ineligible"}${isExpanded ? " is-expanded" : ""}`);
      tr.tabIndex = 0;
      tr.setAttribute("aria-expanded", String(isExpanded));

      const toggleExpand = () => {
        state.expandedKey = state.expandedKey === p.key ? null : p.key;
        renderLeaderboard(state.payload);
      };
      tr.addEventListener("click", toggleExpand);
      tr.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          toggleExpand();
        }
      });
      tr.addEventListener("mouseenter", () => {
        if (state.hoveredKey !== p.key) {
          state.hoveredKey = p.key;
          if (state.chartRenderFn) state.chartRenderFn();
        }
      });
      tr.addEventListener("mouseleave", () => {
        if (state.hoveredKey === p.key) {
          state.hoveredKey = null;
          if (state.chartRenderFn) state.chartRenderFn();
        }
      });

      // 1. Place (blank until someone qualifies, gold/silver/bronze for 1-3)
      const placeText = anyQualified && entry.place ? String(entry.place) : "";
      const placeClass =
        anyQualified && entry.place && entry.place <= 3 ? `place-${entry.place}` : "";
      tr.appendChild(el("td", `cell-place ${placeClass}`, placeText));

      // 2. Player (also hosts compact 2-line mobile content)
      const tdPlayer = el("td", "cell-player");
      const [gameName, tagPart] = splitRiotId(p.riot_id);
      const avatar = createAvatarImg(
        profileIconUrl(p.profile_icon_id),
        `${p.riot_id} profile icon`,
        gameName.slice(0, 1).toUpperCase(),
        "avatar-circle",
        36
      );

      const pText = el("div", "player-text");
      const nameLine = el("div", "player-name-line");
      nameLine.appendChild(el("span", "player-game-name", gameName));
      if (tagPart) nameLine.appendChild(el("span", "player-tag", tagPart));
      pText.appendChild(nameLine);

      const notes = [];
      if (!p.eligible) notes.push(p.eligibility_progress);
      if (p.late_start) notes.push("Late start");
      if (p.update_error) notes.push("Couldn't update");
      if (notes.length > 0) {
        pText.appendChild(el("div", "player-subnote", notes.join(", ")));
      }

      const pWrap = el("div", "player-wrap");
      pWrap.appendChild(avatar);
      pWrap.appendChild(pText);

      // Mobile line 1 wrapper (desktop just renders pWrap; CSS makes mobile-line1 flex)
      const mobileLine1 = el("div", "mobile-line1");
      const mobileLeft = el("div", "mobile-line1-left");
      if (placeText) {
        mobileLeft.appendChild(el("span", `mobile-place ${placeClass}`, placeText));
      }
      mobileLeft.appendChild(pWrap);
      mobileLine1.appendChild(mobileLeft);

      const mobilePrimary = el(
        "span",
        `mobile-primary ${isAA ? "points-num" : `lp-val ${lpClass(p.net_lp)}`}`,
        isAA
          ? `${Number(p.points.total).toFixed(1)} / 60`
          : (p.current_rank ? formatSignedLp(p.net_lp) : "")
      );
      mobilePrimary.classList.add("mobile-only-val");
      // Hide mobilePrimary on desktop via CSS (we keep it inside mobile-line1 and hide with display:none on desktop)
      mobileLine1.appendChild(mobilePrimary);
      tdPlayer.appendChild(mobileLine1);

      // Mobile line 2
      const mobileLine2 = el("div", "mobile-subline");
      const mRankWrap = el("div", "mobile-rank-wrap");
      if (p.current_rank) {
        const crest = createRankCrest(p.current_rank.tier, "rank-crest", 18);
        if (crest) mRankWrap.appendChild(crest);
        mRankWrap.appendChild(el("span", tierClassName(p.current_rank.tier), p.current_rank.display));
      } else {
        mRankWrap.appendChild(el("span", "rank-sub", "Unranked"));
      }
      mobileLine2.appendChild(mRankWrap);
      mobileLine2.appendChild(
        el(
          "span",
          "mobile-wl-text",
          p.stats.games > 0 ? `${p.stats.wins}W ${p.stats.losses}L (${formatPct(p.stats.win_rate)})` : "No games yet"
        )
      );
      tdPlayer.appendChild(mobileLine2);
      tr.appendChild(tdPlayer);

      // 3. Rank
      const tdRank = el("td", "cell-rank");
      const rankWrap = el("div", "rank-cell");
      if (p.current_rank) {
        const crest = createRankCrest(p.current_rank.tier, "rank-crest", 24);
        if (crest) rankWrap.appendChild(crest);
        const rText = el("div");
        rText.appendChild(el("div", `rank-main ${tierClassName(p.current_rank.tier)}`, p.current_rank.display));
        const subText =
          p.start_rank && p.start_rank.display !== p.current_rank.display
            ? `from ${p.start_rank.display}`
            : (p.stats.games > 0 ? `from ${p.start_rank.display}` : "Starting rank");
        rText.appendChild(el("div", "rank-sub", subText));
        rankWrap.appendChild(rText);
      } else {
        rankWrap.appendChild(el("span", "rank-crest-spacer"));
        const rText = el("div");
        rText.appendChild(el("div", "rank-main", "Unranked"));
        rText.appendChild(el("div", "rank-sub", "Starts after placements"));
        rankWrap.appendChild(rText);
      }
      tdRank.appendChild(rankWrap);
      tr.appendChild(tdRank);

      // 4. Primary metric (LP climbed or All-around points)
      const tdPrimary = el("td", "cell-primary");
      if (isAA) {
        const pBox = el("div", "points-cell");
        const numLine = el("div");
        numLine.appendChild(el("span", "points-num", Number(p.points.total).toFixed(1)));
        numLine.appendChild(el("span", "points-denom", ` / ${p.points.max_total}`));
        pBox.appendChild(numLine);

        const seg = el("div", "seg-bar");
        (p.points.breakdown || []).forEach((cat) => {
          const piece = el("span", `seg-bar-piece${cat.key === "net_lp" ? " is-lp" : ""}`);
          const share = p.points.max_total > 0 ? (cat.weighted_points / p.points.max_total) * 100 : 0;
          piece.style.width = `${Math.max(0, share).toFixed(1)}%`;
          piece.title = `${cat.label}: ${Number(cat.weighted_points).toFixed(1)}/${cat.max_points}`;
          seg.appendChild(piece);
        });
        pBox.appendChild(seg);
        tdPrimary.appendChild(pBox);
      } else {
        const lpText = p.current_rank ? formatSignedLp(p.net_lp) : "";
        tdPrimary.appendChild(el("span", `lp-val ${lpClass(p.net_lp)}`, lpText));
      }
      tr.appendChild(tdPrimary);

      // 5..10. Remaining stat columns (or one quiet "No games yet" across all 6)
      if (p.stats.games === 0) {
        const tdQuiet = el("td", "cell-no-games", "No games yet");
        tdQuiet.colSpan = 6;
        tr.appendChild(tdQuiet);
      } else {
        const tdTrend = el("td", "cell-trend");
        tdTrend.appendChild(buildSparkline(p));
        tr.appendChild(tdTrend);

        const tdWl = el("td", "cell-wl");
        const wlTop = el("div", "wl-top");
        wlTop.appendChild(el("span", "wl-record", `${p.stats.wins}W ${p.stats.losses}L`));
        wlTop.appendChild(el("span", "wl-wr", formatPct(p.stats.win_rate)));
        const bar = el("div", "wl-bar");
        const winFill = el("div", "wl-bar-win");
        winFill.style.width = `${(Number(p.stats.win_rate || 0) * 100).toFixed(1)}%`;
        bar.appendChild(winFill);
        tdWl.appendChild(wlTop);
        tdWl.appendChild(bar);
        tr.appendChild(tdWl);

        tr.appendChild(el("td", "cell-num", p.stats.kda.toFixed(2)));
        tr.appendChild(el("td", "cell-num", p.stats.gpm.toFixed(0)));
        tr.appendChild(el("td", "cell-num", p.stats.csm.toFixed(1)));

        const tdChamps = el("td", "cell-champs");
        const cRow = el("div", "champs-row");
        (p.top_champions || []).slice(0, 3).forEach((c) => {
          const item = el("div", "champ-mini");
          const cName = c.ddragon_champion || c.champion;
          item.appendChild(
            createAvatarImg(championIconUrl(cName), c.champion, c.champion.slice(0, 1).toUpperCase(), "champ-portrait", 28)
          );
          const losses = Number(c.games || 0) - Number(c.wins || 0);
          item.appendChild(el("span", "champ-wl", `${c.wins}W ${losses}L`));
          cRow.appendChild(item);
        });
        tdChamps.appendChild(cRow);
        tr.appendChild(tdChamps);
      }

      tbody.appendChild(tr);

      if (isExpanded) {
        tbody.appendChild(buildExpandedRow(p, colCount, payload));
      }
    });
  }

  function renderClimbChart(payload) {
    const svg = document.getElementById("climb-chart");
    const empty = document.getElementById("chart-empty");
    const wrap = document.getElementById("chart-wrap");
    const tooltip = document.getElementById("chart-tooltip");
    clearNode(svg);
    tooltip.classList.add("hidden");

    const series = [];
    (payload.players || []).forEach((p) => {
      const pts = (p.snapshots || []).filter((s) => s.score !== null && s.score !== undefined);
      if (pts.length > 0) {
        const baseScore = p.start_rank ? Number(p.start_rank.score) : Number(pts[0].score);
        series.push({
          player: p,
          points: pts.map((s) => ({
            epoch: Number(s.epoch),
            score: Number(s.score),
            lpDelta: Number(s.score) - baseScore,
            display: s.display,
            timestamp: s.timestamp,
          })),
        });
      }
    });

    const hasMultiPoint = series.some((s) => s.points.length >= 2);
    if (!hasMultiPoint) {
      wrap.classList.add("hidden");
      empty.classList.remove("hidden");
      return;
    }

    wrap.classList.remove("hidden");
    empty.classList.add("hidden");

    const isRankMode = state.chartMode === "rank";
    const isNarrow = window.innerWidth <= 640;
    const W = isNarrow ? 460 : 1120;
    const H = isNarrow ? 270 : 340;
    const pad = isNarrow
      ? { top: 16, right: 118, bottom: 26, left: isRankMode ? 84 : 44 }
      : { top: 20, right: 175, bottom: 32, left: isRankMode ? 112 : 58 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

    const allEpochs = [];
    const allValues = [];
    series.forEach(({ points }) => {
      points.forEach((pt) => {
        allEpochs.push(pt.epoch);
        allValues.push(isRankMode ? pt.score : pt.lpDelta);
      });
    });

    let minX = Math.min(...allEpochs);
    let maxX = Math.max(...allEpochs);
    if (minX === maxX) {
      minX -= 3600;
      maxX += 3600;
    }

    let minY;
    let maxY;
    if (isRankMode) {
      minY = Math.floor((Math.min(...allValues) - 40) / 100) * 100;
      maxY = Math.ceil((Math.max(...allValues) + 40) / 100) * 100;
      if (maxY - minY < 200) {
        minY -= 100;
        maxY += 100;
      }
    } else {
      minY = Math.min(0, Math.floor((Math.min(...allValues) - 20) / 50) * 50);
      maxY = Math.max(50, Math.ceil((Math.max(...allValues) + 20) / 50) * 50);
    }

    // Round tick steps, so labels read +100 or Gold IV instead of +188 or Emerald III 50 LP
    const tickStep = (isRankMode ? [100, 200, 400, 800] : [25, 50, 100, 200, 250, 500, 1000])
      .find((s) => (maxY - minY) / s <= 6) || 1000;
    if (!isRankMode) {
      minY = Math.floor(minY / tickStep) * tickStep;
      maxY = Math.ceil(maxY / tickStep) * tickStep;
    }

    const xOf = (ep) => pad.left + ((ep - minX) / (maxX - minX)) * plotW;
    const yOf = (val) => pad.top + plotH - ((val - minY) / (maxY - minY)) * plotH;

    const svgNS = "http://www.w3.org/2000/svg";
    function svgEl(tag, attrs) {
      const node = document.createElementNS(svgNS, tag);
      Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, String(v)));
      return node;
    }

    const defs = svgEl("defs");
    svg.appendChild(defs);

    // Tier bands in Rank mode
    if (isRankMode) {
      TIER_BANDS.forEach((band) => {
        const lo = Math.max(minY, band.min);
        const hi = Math.min(maxY, band.max);
        if (hi <= lo) return;
        const yTop = yOf(hi);
        const yBot = yOf(lo);
        svg.appendChild(
          svgEl("rect", {
            x: pad.left,
            y: yTop,
            width: plotW,
            height: yBot - yTop,
            fill: band.color,
            "fill-opacity": 0.08,
          })
        );
      });
    }

    // Horizontal grid & Y labels
    for (let val = Math.ceil(minY / tickStep) * tickStep; val <= maxY; val += tickStep) {
      const y = yOf(val);
      svg.appendChild(
        svgEl("line", {
          x1: pad.left,
          x2: pad.left + plotW,
          y1: y,
          y2: y,
          stroke: "#26262a",
          "stroke-width": 1,
        })
      );
      const lbl = svgEl("text", {
        x: pad.left - 10,
        y: y + 4,
        "text-anchor": "end",
        fill: "#6e6e75",
        "font-size": 11,
      });
      lbl.textContent = isRankMode ? scoreToRankLabel(val) : formatSignedNum(val);
      svg.appendChild(lbl);
    }

    // Zero baseline in LP climbed mode
    if (!isRankMode && minY < 0 && maxY > 0) {
      const y0 = yOf(0);
      svg.appendChild(
        svgEl("line", {
          x1: pad.left,
          x2: pad.left + plotW,
          y1: y0,
          y2: y0,
          stroke: "#3a3a40",
          "stroke-width": 1,
          "stroke-dasharray": "4 4",
        })
      );
    }

    // X-axis date labels
    const tzName = payload.tournament && payload.tournament.timezone;
    const xTicks = 4;
    for (let i = 0; i <= xTicks; i++) {
      const ep = minX + ((maxX - minX) * i) / xTicks;
      const x = xOf(ep);
      const d = new Date(ep * 1000);
      let txt = "";
      try {
        txt = new Intl.DateTimeFormat("en-US", {
          timeZone: tzName || "America/Chicago",
          month: "short",
          day: "numeric",
        }).format(d);
      } catch (_) {
        txt = d.toLocaleDateString();
      }
      const lbl = svgEl("text", {
        x,
        y: H - 8,
        "text-anchor": "middle",
        fill: "#6e6e75",
        "font-size": 11,
      });
      lbl.textContent = txt;
      svg.appendChild(lbl);
    }

    // Draw lines (hovered player on top)
    const ordered = [...series].sort((a, b) => {
      if (state.hoveredKey === a.player.key) return 1;
      if (state.hoveredKey === b.player.key) return -1;
      return 0;
    });

    const endLabels = [];

    ordered.forEach(({ player, points }) => {
      const isDimmed = state.hoveredKey && state.hoveredKey !== player.key;
      const isFocused = state.hoveredKey === player.key;
      const tierColor = player.current_rank ? tierColorHex(player.current_rank.tier) : "#a3a3a8";
      const lastPt = points[points.length - 1];
      const lineColor = isRankMode
        ? tierColor
        : (lastPt.lpDelta > 0 ? "#34c77b" : lastPt.lpDelta < 0 ? "#e55353" : "#a3a3a8");

      const opacity = isDimmed ? 0.16 : 0.92;
      const strokeW = isFocused ? 2.8 : 1.85;

      const dPath = points
        .map((pt, idx) => {
          const v = isRankMode ? pt.score : pt.lpDelta;
          return `${idx === 0 ? "M" : "L"}${xOf(pt.epoch).toFixed(1)},${yOf(v).toFixed(1)}`;
        })
        .join(" ");

      const pathEl = svgEl("path", {
        d: dPath,
        fill: "none",
        stroke: lineColor,
        "stroke-width": strokeW,
        "stroke-opacity": opacity,
        "stroke-linejoin": "round",
        "stroke-linecap": "round",
      });
      pathEl.addEventListener("mouseenter", () => {
        if (state.hoveredKey !== player.key) {
          state.hoveredKey = player.key;
          renderClimbChart(state.payload);
        }
      });
      pathEl.addEventListener("mouseleave", () => {
        if (state.hoveredKey === player.key) {
          state.hoveredKey = null;
          renderClimbChart(state.payload);
        }
      });
      svg.appendChild(pathEl);

      points.forEach((pt) => {
        const v = isRankMode ? pt.score : pt.lpDelta;
        const cx = xOf(pt.epoch);
        const cy = yOf(v);
        const dot = svgEl("circle", {
          cx,
          cy,
          r: isFocused ? 4.2 : 3,
          fill: lineColor,
          "fill-opacity": opacity,
          stroke: "#17171a",
          "stroke-width": 1.2,
          style: "cursor:pointer",
        });

        const showTip = (ev) => {
          clearNode(tooltip);
          const [gName] = splitRiotId(player.riot_id);
          tooltip.appendChild(el("div", "tooltip-name", gName));
          tooltip.appendChild(
            el("div", `tooltip-val ${lpClass(pt.lpDelta)}`, `${pt.display} (${formatSignedLp(pt.lpDelta)})`)
          );
          tooltip.appendChild(el("div", "tooltip-time", formatExactTime(pt.timestamp, tzName)));
          tooltip.classList.remove("hidden");

          const rect = svg.getBoundingClientRect();
          const relX = (cx / W) * rect.width;
          const relY = (cy / H) * rect.height;
          tooltip.style.left = `${Math.min(rect.width - 185, Math.max(8, relX + 10))}px`;
          tooltip.style.top = `${Math.max(6, relY - 56)}px`;
          if (ev) ev.stopPropagation();
        };

        dot.addEventListener("mouseenter", showTip);
        dot.addEventListener("click", showTip);
        dot.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
        svg.appendChild(dot);
      });

      const lastVal = isRankMode ? lastPt.score : lastPt.lpDelta;
      endLabels.push({
        player,
        rawY: yOf(lastVal),
        y: yOf(lastVal),
        x: xOf(lastPt.epoch),
        color: lineColor,
        opacity,
      });
    });

    // Nudge end-of-line labels vertically so they never overlap
    endLabels.sort((a, b) => a.rawY - b.rawY);
    const minGap = 22;
    const minBound = pad.top + 10;
    const maxBound = pad.top + plotH - 6;

    for (let pass = 0; pass < 8; pass++) {
      for (let i = 1; i < endLabels.length; i++) {
        const diff = endLabels[i].y - endLabels[i - 1].y;
        if (diff < minGap) {
          const push = (minGap - diff) / 2;
          endLabels[i - 1].y -= push;
          endLabels[i].y += push;
        }
      }
      if (endLabels.length > 0) {
        if (endLabels[0].y < minBound) endLabels[0].y = minBound;
        if (endLabels[endLabels.length - 1].y > maxBound) endLabels[endLabels.length - 1].y = maxBound;
        for (let i = endLabels.length - 2; i >= 0; i--) {
          if (endLabels[i + 1].y - endLabels[i].y < minGap) {
            endLabels[i].y = endLabels[i + 1].y - minGap;
          }
        }
      }
    }

    const labelX = pad.left + plotW + 14;
    endLabels.forEach((lbl, idx) => {
      const [gName] = splitRiotId(lbl.player.riot_id);
      const grp = svgEl("g", { opacity: lbl.opacity, style: "cursor:pointer" });

      // Subtle leader line if nudged or endpoint is left of right edge
      if (Math.abs(lbl.y - lbl.rawY) > 2 || Math.abs(labelX - lbl.x) > 10) {
        grp.appendChild(
          svgEl("line", {
            x1: lbl.x + 3,
            y1: lbl.rawY,
            x2: labelX - 4,
            y2: lbl.y,
            stroke: "#323238",
            "stroke-width": 1,
          })
        );
      }

      const clipId = `clip-chart-avatar-${idx}`;
      const clip = svgEl("clipPath", { id: clipId });
      clip.appendChild(svgEl("circle", { cx: labelX + 9, cy: lbl.y, r: 9 }));
      defs.appendChild(clip);

      grp.appendChild(svgEl("circle", { cx: labelX + 9, cy: lbl.y, r: 9, fill: "#232327" }));
      const iconUrl = profileIconUrl(lbl.player.profile_icon_id);
      if (iconUrl) {
        const img = svgEl("image", {
          href: iconUrl,
          x: labelX,
          y: lbl.y - 9,
          width: 18,
          height: 18,
          "clip-path": `url(#${clipId})`,
        });
        grp.appendChild(img);
      } else {
        const initTxt = svgEl("text", {
          x: labelX + 9,
          y: lbl.y + 3.5,
          "text-anchor": "middle",
          fill: "#a3a3a8",
          "font-size": 9,
          "font-weight": 600,
        });
        initTxt.textContent = gName.slice(0, 1).toUpperCase();
        grp.appendChild(initTxt);
      }

      const nameTxt = svgEl("text", {
        x: labelX + 24,
        y: lbl.y + 4,
        fill: "#f4f4f2",
        "font-size": 12,
        "font-weight": 500,
      });
      nameTxt.textContent = gName;
      grp.appendChild(nameTxt);

      grp.addEventListener("mouseenter", () => {
        if (state.hoveredKey !== lbl.player.key) {
          state.hoveredKey = lbl.player.key;
          renderClimbChart(state.payload);
        }
      });
      grp.addEventListener("mouseleave", () => {
        if (state.hoveredKey === lbl.player.key) {
          state.hoveredKey = null;
          renderClimbChart(state.payload);
        }
      });
      svg.appendChild(grp);
    });
  }

  function formatShortIsoDate(isoDate) {
    if (!isoDate) return "";
    const parts = String(isoDate).split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return String(isoDate);
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return `${months[parts[1] - 1] || ""} ${parts[2]}`;
  }

  function addIsoDays(isoDate, delta) {
    const [y, m, d] = isoDate.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d + delta)).toISOString().slice(0, 10);
  }

  function getWeeklyPeriods(payload) {
    const awards = payload.awards || {};
    if (Array.isArray(awards.weekly_periods) && awards.weekly_periods.length > 0) {
      return awards.weekly_periods;
    }
    const t = payload.tournament || {};
    const startStr = String(t.start || payload.start_iso || "");
    const endStr = String(t.end || payload.end_iso || "");
    const sm = startStr.match(/^(\d{4}-\d{2}-\d{2})/);
    const em = endStr.match(/^(\d{4}-\d{2}-\d{2})/);
    if (!sm || !em) {
      return [
        { key: "week_1", label: "Week 1" },
        { key: "week_2", label: "Week 2" },
        { key: "final_days", label: "Final days" },
      ];
    }
    const sDate = sm[1];
    const eDate = em[1];
    const hm = startStr.match(/[T ](\d{2}):/);
    const startHour = hm ? Number(hm[1]) : 0;
    const effFirst = sDate < eDate && startHour >= 23 ? addIsoDays(sDate, 1) : sDate;

    const periods = [];
    const w1Plus6 = addIsoDays(effFirst, 6);
    const w1End = w1Plus6 < eDate ? w1Plus6 : eDate;
    periods.push({ key: "week_1", label: "Week 1", start_date: effFirst, end_date: w1End });

    const w2Start = addIsoDays(w1End, 1);
    if (w2Start <= eDate) {
      const w2Plus6 = addIsoDays(w2Start, 6);
      const w2End = w2Plus6 < eDate ? w2Plus6 : eDate;
      periods.push({ key: "week_2", label: "Week 2", start_date: w2Start, end_date: w2End });
      const finStart = addIsoDays(w2End, 1);
      if (finStart <= eDate) {
        periods.push({ key: "final_days", label: "Final days", start_date: finStart, end_date: eDate });
      }
    }
    return periods;
  }

  function renderAwards(payload) {
    const section = document.getElementById("awards-section");
    const tabsEl = document.getElementById("awards-tabs");
    const listEl = document.getElementById("awards-list");
    clearNode(tabsEl);
    clearNode(listEl);

    const anyQualified = (payload.players || []).some((p) => p.eligible);
    if (!anyQualified || payload.phase === "warmup") {
      section.classList.add("hidden");
      return;
    }
    section.classList.remove("hidden");

    const awards = payload.awards || {};
    const daily = awards.daily || {};
    const weekly = awards.weekly || {};
    const periods = getWeeklyPeriods(payload);
    const playersByKey = new Map((payload.players || []).map((p) => [p.key, p]));

    const tabs = [
      { id: "today", label: "Today" },
      { id: "yesterday", label: "Yesterday" },
      ...periods.map((p) => ({
        id: p.key,
        label: p.key === "final_days" ? "Final days" : p.label,
      })),
    ];

    if (!tabs.some((t) => t.id === state.awardTab)) {
      state.awardTab = "today";
    }

    tabs.forEach((t) => {
      const btn = el("button", `seg-btn${state.awardTab === t.id ? " active" : ""}`, t.label);
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(state.awardTab === t.id));
      btn.addEventListener("click", () => {
        state.awardTab = t.id;
        renderAwards(state.payload);
      });
      tabsEl.appendChild(btn);
    });

    let awardMap = null;
    let groupTitle = null;
    if (state.awardTab === "today") {
      const dayKey = awards.today_date || Object.keys(daily).sort().pop();
      awardMap = dayKey ? daily[dayKey] : null;
    } else if (state.awardTab === "yesterday") {
      awardMap = awards.yesterday_date ? daily[awards.yesterday_date] : null;
    } else {
      const period = periods.find((p) => p.key === state.awardTab);
      awardMap = weekly[state.awardTab] || null;
      if (period && period.start_date && period.end_date) {
        groupTitle = `${period.label} (${formatShortIsoDate(period.start_date)} to ${formatShortIsoDate(period.end_date)})`;
      }
    }

    if (!awardMap || Object.keys(awardMap).length === 0) {
      listEl.appendChild(el("div", "awards-empty", "No qualifying awards for this period yet."));
      return;
    }

    if (groupTitle) {
      listEl.appendChild(el("div", "award-group-header", groupTitle));
    }

    Object.keys(awardMap).forEach((k) => {
      const item = awardMap[k];
      if (!item) return;
      const meta = AWARD_META[k] || { label: k, format: (v) => String(v) };
      const player = playersByKey.get(item.key);
      const [gName] = splitRiotId(item.riot_id);

      const row = el("div", "award-row");
      row.addEventListener("click", () => {
        state.expandedKey = item.key;
        renderLeaderboard(state.payload);
        const target = document.querySelector(".lb-row.is-expanded");
        if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
      });

      row.appendChild(el("span", "award-name", meta.label));

      const winner = el("span", "award-winner");
      winner.appendChild(
        createAvatarImg(
          player ? profileIconUrl(player.profile_icon_id) : null,
          `${item.riot_id} profile icon`,
          gName.slice(0, 1).toUpperCase(),
          "award-avatar",
          24
        )
      );
      winner.appendChild(el("span", "", gName));
      row.appendChild(winner);

      row.appendChild(el("span", "award-value", meta.format(item.value)));
      listEl.appendChild(row);
    });
  }

  function renderAll(payload) {
    state.payload = payload;
    state.expandedKey = null;
    state.hoveredKey = null;

    const sampleBar = document.getElementById("sample-bar");
    sampleBar.classList.toggle("hidden", !payload.is_sample);
    document.querySelectorAll("#sample-bar .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.phase === state.samplePhase);
    });

    renderHeader(payload);
    renderLeaderboard(payload);
    state.chartRenderFn = () => renderClimbChart(state.payload);
    renderClimbChart(payload);
    renderAwards(payload);
  }

  function showLoadError(message, onRetry) {
    const mainEl = document.getElementById("main-content");
    const sampleBar = document.getElementById("sample-bar");
    const errBox = document.getElementById("load-error");
    if (mainEl) mainEl.classList.add("hidden");
    if (sampleBar) sampleBar.classList.add("hidden");
    clearNode(errBox);
    errBox.appendChild(el("span", "", message));
    const retryBtn = el("button", "retry-btn", "Retry");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", onRetry);
    errBox.appendChild(retryBtn);
    errBox.classList.remove("hidden");
  }

  function hideLoadError() {
    const mainEl = document.getElementById("main-content");
    const errBox = document.getElementById("load-error");
    if (mainEl) mainEl.classList.remove("hidden");
    if (errBox) errBox.classList.add("hidden");
  }

  async function fetchLatestDdragonVersion() {
    try {
      const res = await fetch("https://ddragon.leagueoflegends.com/api/versions.json", { signal: AbortSignal.timeout(3000) });
      if (!res.ok) return;
      const versions = await res.json();
      if (Array.isArray(versions) && typeof versions[0] === "string" && versions[0]) {
        state.ddragonVersion = versions[0];
      }
    } catch (_) {
      // Keep fallback version
    }
  }

  async function loadData(useSample) {
    hideLoadError();
    try {
      if (useSample) {
        const sampleRes = await fetch("./sample-data.json", { cache: "no-store" });
        if (!sampleRes.ok) throw new Error(`HTTP ${sampleRes.status}`);
        state.sampleBundle = await sampleRes.json();
        state.sampleLoadedAt = Date.now();
        renderAll(state.sampleBundle[state.samplePhase]);
        return;
      }

      const res = await fetch("./data.json", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const realData = await res.json();
      renderAll(realData);
    } catch (err) {
      const hint =
        window.location.protocol === "file:"
          ? " Open via a local server instead of file:// (python -m http.server 8000 --directory site)."
          : "";
      showLoadError(`Couldn't load tournament data (${err.message || "network error"}).${hint}`, () =>
        loadData(useSample)
      );
    }
  }

  async function init() {
    const params = new URLSearchParams(window.location.search);
    const useSample = params.has("sample");
    const forcedSample = params.get("sample");
    if (forcedSample && ["warmup", "active", "finished"].includes(forcedSample)) {
      state.samplePhase = forcedSample;
    }

    document.querySelectorAll(".board-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.boardMode = btn.dataset.board;
        document.querySelectorAll(".board-tab").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.payload) renderLeaderboard(state.payload);
      });
    });

    document.querySelectorAll("[data-chart-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.chartMode = btn.dataset.chartMode;
        document.querySelectorAll("[data-chart-mode]").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.payload) renderClimbChart(state.payload);
      });
    });

    document.querySelectorAll("#sample-bar .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!state.sampleBundle) return;
        state.samplePhase = btn.dataset.phase;
        state.sampleLoadedAt = Date.now();
        renderAll(state.sampleBundle[state.samplePhase]);
      });
    });

    document.addEventListener("click", () => {
      const tip = document.getElementById("chart-tooltip");
      if (tip) tip.classList.add("hidden");
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (state.payload) renderClimbChart(state.payload);
      }, 120);
    });

    // Get the current patch first, so new icons and champions are found
    await fetchLatestDdragonVersion();
    await loadData(useSample);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
