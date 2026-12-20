(function () {
  "use strict";

  const DDRAGON_VERSION = "14.24.1";
  const PLAYER_PALETTE = [
    "#e6b44a",
    "#36c98e",
    "#57a8ff",
    "#f27457",
    "#5dd8c8",
    "#e887b5",
    "#b7c956",
    "#f09d51",
  ];

  const ROLE_LABELS = {
    TOP: "Top",
    JUNGLE: "Jungle",
    MIDDLE: "Mid",
    BOTTOM: "Bot",
    UTILITY: "Support",
  };

  const AWARD_META = {
    biggest_climb: { label: "Biggest Climb", format: (v) => formatSignedLp(v) },
    biggest_drop: { label: "Biggest Drop", format: (v) => formatSignedLp(v) },
    best_kda_game: { label: "Best KDA Game", format: (v) => `${Number(v).toFixed(2)} KDA` },
    best_kda: { label: "Best KDA (3+ games)", format: (v) => `${Number(v).toFixed(2)} KDA` },
    most_deaths_game: { label: "Most Deaths (1 game)", format: (v) => `${v} ${Number(v) === 1 ? "death" : "deaths"}` },
    most_games: { label: "Most Games Played", format: (v) => `${v} ${Number(v) === 1 ? "game" : "games"}` },
    longest_win_streak: { label: "Longest Win Streak", format: (v) => `${v} ${Number(v) === 1 ? "win" : "wins"}` },
    worst_loss_streak: { label: "Worst Loss Streak", format: (v) => `${v} ${Number(v) === 1 ? "loss" : "losses"}` },
    highest_damage_game: { label: "Highest Damage Game", format: (v) => `${Number(v).toLocaleString()} dmg` },
  };

  const state = {
    payload: null,
    sampleBundle: null,
    samplePhase: "active",
    boardMode: "lp_race",
    awardTab: "today",
    highlightedKey: null,
    expandedMobileKey: null,
    colorMap: new Map(),
    countdownTimer: null,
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

  function formatSignedLp(val) {
    if (val === null || val === undefined) return "--";
    const n = Number(val);
    if (n > 0) return `+${n} LP`;
    if (n < 0) return `${n} LP`;
    return "0 LP";
  }

  function netLpClass(val) {
    if (val === null || val === undefined || Number(val) === 0) return "net-zero";
    return Number(val) > 0 ? "net-pos" : "net-neg";
  }

  function formatPct(ratio) {
    return `${(Number(ratio || 0) * 100).toFixed(1)}%`;
  }

  function formatDateTime(isoStr, tzName) {
    if (!isoStr) return "--";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr);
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

  function scoreToRankAxisLabel(score) {
    const s = Math.round(score);
    if (s >= 2800) {
      return `Master ${s - 2800} LP`;
    }
    const tiers = ["Iron", "Bronze", "Silver", "Gold", "Platinum", "Emerald", "Diamond"];
    const divs = ["IV", "III", "II", "I"];
    const clamped = Math.max(0, s);
    const tierIdx = Math.min(tiers.length - 1, Math.floor(clamped / 400));
    const rem = clamped - tierIdx * 400;
    const divIdx = Math.min(3, Math.floor(rem / 100));
    const lp = rem - divIdx * 100;
    if (lp === 0) {
      return `${tiers[tierIdx]} ${divs[divIdx]}`;
    }
    return `${tiers[tierIdx]} ${divs[divIdx]} ${lp} LP`;
  }

  function assignColors(players) {
    state.colorMap.clear();
    players.forEach((p, idx) => {
      state.colorMap.set(p.key, PLAYER_PALETTE[idx % PLAYER_PALETTE.length]);
    });
  }

  function getColor(key) {
    return state.colorMap.get(key) || PLAYER_PALETTE[0];
  }

  function getPlayerByKey(key) {
    if (!state.payload) return null;
    return state.payload.players.find((p) => p.key === key) || null;
  }

  function ddragonIconUrl(champ) {
    const normalized = champ === "FiddleSticks" ? "Fiddlesticks" : champ;
    return `https://ddragon.leagueoflegends.com/cdn/${DDRAGON_VERSION}/img/champion/${encodeURIComponent(normalized)}.png`;
  }

  function formatDuration(seconds) {
    const mins = Math.floor(Number(seconds || 0) / 60);
    const secs = Number(seconds || 0) % 60;
    return `${mins}:${String(secs).padStart(2, "0")}`;
  }

  function formatCountdownParts(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const days = Math.floor(totalSec / 86400);
    const hours = Math.floor((totalSec % 86400) / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    if (days > 0) {
      return `${days}d ${hours}h ${String(mins).padStart(2, "0")}m`;
    }
    return `${hours}h ${String(mins).padStart(2, "0")}m ${String(secs).padStart(2, "0")}s`;
  }

  function updateHeaderCountdown() {
    const payload = state.payload;
    if (!payload) return;
    const labelEl = document.getElementById("countdown-label");
    const valEl = document.getElementById("countdown-value");
    const phase = payload.phase;

    if (phase === "finished") {
      labelEl.textContent = "Tournament Status";
      valEl.textContent = payload.frozen ? "Final · Locked" : "Ended";
      return;
    }

    const startMs = Date.parse(payload.start_iso || "");
    const endMs = Date.parse(payload.end_iso || "");
    // In sample mode, anchor relative to sample last_updated so countdown always looks realistic
    const nowMs = payload.is_sample && payload.last_updated
      ? Date.parse(payload.last_updated) + (Date.now() - state.sampleLoadedAt)
      : Date.now();

    if (phase === "warmup" && !Number.isNaN(startMs)) {
      labelEl.textContent = "Starts In";
      valEl.textContent = formatCountdownParts(startMs - nowMs);
    } else if (!Number.isNaN(endMs)) {
      labelEl.textContent = "Time Left";
      const diff = Math.max(0, endMs - nowMs);
      const days = Math.ceil(diff / 86400000);
      valEl.textContent = `${days} day${days === 1 ? "" : "s"} (${formatCountdownParts(diff)})`;
    } else {
      labelEl.textContent = "Status";
      valEl.textContent = phase.toUpperCase();
    }
  }

  function renderHeader(payload) {
    const t = payload.tournament || {};
    document.title = t.name || "LoL Climb Race";
    document.getElementById("tournament-name").textContent = t.name || "LoL Climb Race";
    document.getElementById("queue-label").textContent =
      `${String(t.platform || "na1").toUpperCase()} · Ranked Solo/Duo`;

    const badge = document.getElementById("phase-badge");
    badge.className = "phase-badge";
    if (payload.phase === "warmup") {
      badge.textContent = "WARMUP";
      badge.classList.add("phase-warmup");
    } else if (payload.phase === "finished") {
      badge.textContent = "FINAL RESULTS";
      badge.classList.add("phase-finished");
    } else {
      badge.textContent = "LIVE RACE";
    }

    document.getElementById("last-updated").textContent = formatDateTime(
      payload.last_updated,
      t.timezone
    );

    if (state.countdownTimer) clearInterval(state.countdownTimer);
    updateHeaderCountdown();
    state.countdownTimer = setInterval(updateHeaderCountdown, 1000);
  }

  function renderLeaders(payload) {
    const lpCard = document.getElementById("leader-lp-card");
    const aaCard = document.getElementById("leader-aa-card");
    const lpBody = document.getElementById("leader-lp-body");
    const aaBody = document.getElementById("leader-aa-body");
    clearNode(lpBody);
    clearNode(aaBody);

    const lpLeader = payload.leaders && payload.leaders.lp_race;
    const aaLeader = payload.leaders && payload.leaders.all_around;
    const minGames = (payload.tournament && payload.tournament.min_games) || 3;

    function fillCard(card, body, leader, isLp) {
      const crown = card.querySelector(".leader-crown");
      if (payload.phase === "warmup") {
        if (crown) crown.textContent = "WARMUP";
        card.onclick = null;
        const msg = el("div", "leader-name", "Race starts soon");
        const sub = el("div", "leader-sub", "Snapshots are active. Games count once the tournament begins.");
        body.appendChild(msg);
        body.appendChild(sub);
        return;
      }
      if (crown) crown.textContent = "1ST PLACE";

      if (!leader) {
        card.onclick = null;
        const msg = el("div", "leader-name", "No eligible leader yet");
        const sub = el("div", "leader-sub", `Requires at least ${minGames} ranked solo/duo games.`);
        body.appendChild(msg);
        body.appendChild(sub);
        return;
      }

      const player = getPlayerByKey(leader.key);
      card.onclick = () => openPlayerModal(leader.key);
      card.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openPlayerModal(leader.key);
        }
      };

      const main = el("div", "leader-main");
      const nameWrap = el("div", "leader-name-wrap");
      const dot = el("span", "player-dot");
      dot.style.backgroundColor = getColor(leader.key);
      nameWrap.appendChild(dot);
      nameWrap.appendChild(el("span", "leader-name", leader.riot_id));

      const metric = el(
        "span",
        `leader-metric tabular ${isLp ? netLpClass(leader.net_lp) : ""}`,
        isLp ? formatSignedLp(leader.net_lp) : `${Number(leader.points).toFixed(1)} / 60 pts`
      );
      if (!isLp) metric.style.color = "#5cd6c6";

      main.appendChild(nameWrap);
      main.appendChild(metric);
      body.appendChild(main);

      if (player) {
        const curRank = player.current_rank ? player.current_rank.display : "Unranked";
        const subText = isLp
          ? `${curRank} · ${player.stats.wins}W-${player.stats.losses}L (${formatPct(player.stats.win_rate)})`
          : `${curRank} · ${formatSignedLp(player.net_lp)} · ${player.stats.kda.toFixed(2)} KDA`;
        body.appendChild(el("div", "leader-sub", subText));
      }
    }

    fillCard(lpCard, lpBody, lpLeader, true);
    fillCard(aaCard, aaBody, aaLeader, false);
  }

  function renderLeaderboard(payload) {
    const tbody = document.getElementById("leaderboard-body");
    const pointsHdr = document.getElementById("col-points-hdr");
    clearNode(tbody);

    const isAA = state.boardMode === "all_around";
    pointsHdr.classList.toggle("hidden", !isAA);

    const boardRows = (payload.leaderboards && payload.leaderboards[state.boardMode]) || [];
    boardRows.forEach((entry) => {
      const p = getPlayerByKey(entry.key);
      if (!p) return;

      const tr = el("tr", `lb-row${p.eligible ? "" : " ineligible"}`);
      const isExpanded = state.expandedMobileKey === p.key;

      // Place
      const tdPlace = el("td");
      const badge = el(
        "span",
        `place-badge${entry.place === 1 ? " place-1" : ""}`,
        entry.place !== null && entry.place !== undefined ? String(entry.place) : "-"
      );
      tdPlace.appendChild(badge);
      tr.appendChild(tdPlace);

      // Player
      const tdPlayer = el("td");
      const pCell = el("div", "player-cell");
      const dot = el("span", "player-dot");
      dot.style.backgroundColor = getColor(p.key);
      const nameBtn = el("button", "player-name-btn", p.riot_id);
      nameBtn.type = "button";
      nameBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        openPlayerModal(p.key);
      });
      pCell.appendChild(dot);
      pCell.appendChild(nameBtn);
      tdPlayer.appendChild(pCell);

      const tags = el("div", "tag-row");
      if (!p.eligible && payload.phase !== "warmup") {
        tags.appendChild(el("span", "mini-tag", p.eligibility_progress));
      }
      if (p.stats.is_support) {
        tags.appendChild(el("span", "mini-tag role", "Support track"));
      }
      if (p.late_start) {
        tags.appendChild(el("span", "mini-tag", "Late start"));
      }
      if (p.update_error) {
        const errTag = el("span", "mini-tag warn", "Couldn't update");
        errTag.title = p.update_error;
        tags.appendChild(errTag);
      }
      if (tags.childNodes.length > 0) tdPlayer.appendChild(tags);
      tr.appendChild(tdPlayer);

      // Desktop Start Rank
      tr.appendChild(el("td", "col-desktop", p.start_rank ? p.start_rank.display : "Unranked"));

      // Current Rank
      tr.appendChild(el("td", "col-current", p.current_rank ? p.current_rank.display : "Unranked"));

      // Net LP
      tr.appendChild(el("td", `col-net ${netLpClass(p.net_lp)}`, formatSignedLp(p.net_lp)));

      // Points (All-around mode)
      if (isAA) {
        const ptsTd = el("td", "col-desktop", `${Number(p.points.total).toFixed(1)}`);
        ptsTd.style.fontWeight = "700";
        ptsTd.style.color = "#5cd6c6";
        tr.appendChild(ptsTd);
      }

      // Games, Win Rate, KDA, GPM, CSM
      tr.appendChild(el("td", "col-desktop", String(p.stats.games)));
      tr.appendChild(el("td", "col-desktop", p.stats.games > 0 ? formatPct(p.stats.win_rate) : "--"));
      tr.appendChild(el("td", "col-desktop", p.stats.games > 0 ? p.stats.kda.toFixed(2) : "--"));
      tr.appendChild(el("td", "col-desktop", p.stats.games > 0 ? p.stats.gpm.toFixed(0) : "--"));
      tr.appendChild(el("td", "col-desktop", p.stats.games > 0 ? p.stats.csm.toFixed(1) : "--"));

      // Mobile expand indicator
      const tdExpand = el("td", "col-expand-cell", isExpanded ? "▾" : "▸");
      tr.appendChild(tdExpand);

      tr.addEventListener("click", () => {
        if (window.matchMedia("(max-width: 680px)").matches) {
          state.expandedMobileKey = state.expandedMobileKey === p.key ? null : p.key;
          renderLeaderboard(state.payload);
        } else {
          openPlayerModal(p.key);
        }
      });

      tbody.appendChild(tr);

      // Mobile expandable drawer row
      const drawerTr = el("tr", `mobile-drawer-row${isExpanded ? " open" : ""}`);
      const drawerTd = el("td");
      drawerTd.colSpan = isAA ? 12 : 11;
      const drawerInner = el("div", "mobile-drawer-inner");
      const grid = el("div", "mobile-drawer-grid");

      const mobileStats = [
        ["Start Rank", p.start_rank ? p.start_rank.display : "Unranked"],
        ["Games", String(p.stats.games)],
        ["Win Rate", p.stats.games > 0 ? formatPct(p.stats.win_rate) : "--"],
        ["KDA", p.stats.games > 0 ? p.stats.kda.toFixed(2) : "--"],
        ["GPM", p.stats.games > 0 ? p.stats.gpm.toFixed(0) : "--"],
        ["CSM", p.stats.games > 0 ? p.stats.csm.toFixed(1) : "--"],
      ];
      if (isAA) {
        mobileStats.unshift(["Points", `${Number(p.points.total).toFixed(1)} / 60`]);
      }

      mobileStats.forEach(([lbl, val]) => {
        const box = el("div");
        box.appendChild(el("span", "drawer-stat-label", lbl));
        box.appendChild(el("span", "drawer-stat-val tabular", val));
        grid.appendChild(box);
      });

      const detailBtn = el("button", "drawer-detail-btn", "Open Full Player Detail");
      detailBtn.type = "button";
      detailBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        openPlayerModal(p.key);
      });

      drawerInner.appendChild(grid);
      drawerInner.appendChild(detailBtn);
      drawerTd.appendChild(drawerInner);
      drawerTr.appendChild(drawerTd);
      tbody.appendChild(drawerTr);
    });
  }

  function renderChart(payload) {
    const svg = document.getElementById("rank-chart");
    const legend = document.getElementById("chart-legend");
    const empty = document.getElementById("chart-empty");
    const tooltip = document.getElementById("chart-tooltip");
    clearNode(svg);
    clearNode(legend);
    tooltip.classList.add("hidden");

    const series = [];
    payload.players.forEach((p) => {
      const pts = (p.snapshots || []).filter((s) => s.score !== null && s.score !== undefined);
      if (pts.length > 0) {
        series.push({ player: p, points: pts });
      }
    });

    if (series.length === 0) {
      svg.classList.add("hidden");
      empty.classList.remove("hidden");
      return;
    }

    svg.classList.remove("hidden");
    empty.classList.add("hidden");

    // Legend
    series.forEach(({ player }) => {
      const btn = el("button", "legend-item");
      btn.type = "button";
      if (state.highlightedKey) {
        if (state.highlightedKey === player.key) btn.classList.add("active");
        else btn.classList.add("dimmed");
      }
      const dot = el("span", "player-dot");
      dot.style.backgroundColor = getColor(player.key);
      btn.appendChild(dot);
      btn.appendChild(el("span", "", player.riot_id));
      btn.addEventListener("click", () => {
        state.highlightedKey = state.highlightedKey === player.key ? null : player.key;
        renderChart(state.payload);
      });
      legend.appendChild(btn);
    });

    const W = 900;
    const H = 320;
    const pad = { top: 18, right: 24, bottom: 34, left: 108 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

    const allEpochs = [];
    const allScores = [];
    series.forEach(({ points }) => {
      points.forEach((pt) => {
        allEpochs.push(Number(pt.epoch));
        allScores.push(Number(pt.score));
      });
    });

    let minX = Math.min(...allEpochs);
    let maxX = Math.max(...allEpochs);
    if (minX === maxX) {
      minX -= 3600;
      maxX += 3600;
    }

    let minY = Math.floor((Math.min(...allScores) - 40) / 100) * 100;
    let maxY = Math.ceil((Math.max(...allScores) + 40) / 100) * 100;
    if (maxY - minY < 200) {
      minY -= 100;
      maxY += 100;
    }

    const xOf = (epoch) => pad.left + ((epoch - minX) / (maxX - minX)) * plotW;
    const yOf = (score) => pad.top + plotH - ((score - minY) / (maxY - minY)) * plotH;

    const svgNS = "http://www.w3.org/2000/svg";
    function svgEl(tag, attrs) {
      const node = document.createElementNS(svgNS, tag);
      Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, String(v)));
      return node;
    }

    // Horizontal Y gridlines & rank-name labels
    const tickCount = 5;
    for (let i = 0; i <= tickCount; i++) {
      const score = minY + ((maxY - minY) * i) / tickCount;
      const y = yOf(score);
      svg.appendChild(
        svgEl("line", {
          x1: pad.left,
          x2: W - pad.right,
          y1: y,
          y2: y,
          stroke: "#1d293a",
          "stroke-width": 1,
        })
      );
      const label = svgEl("text", {
        x: pad.left - 10,
        y: y + 4,
        "text-anchor": "end",
        fill: "#8da0ba",
        "font-size": 11,
      });
      label.textContent = scoreToRankAxisLabel(score);
      svg.appendChild(label);
    }

    // X-axis date ticks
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
      const label = svgEl("text", {
        x,
        y: H - 10,
        "text-anchor": "middle",
        fill: "#8da0ba",
        "font-size": 11,
      });
      label.textContent = txt;
      svg.appendChild(label);
    }

    // Lines & points
    const ordered = [...series].sort((a, b) => {
      if (state.highlightedKey === a.player.key) return 1;
      if (state.highlightedKey === b.player.key) return -1;
      return 0;
    });

    ordered.forEach(({ player, points }) => {
      const color = getColor(player.key);
      const isDimmed = state.highlightedKey && state.highlightedKey !== player.key;
      const isActive = state.highlightedKey === player.key;
      const opacity = isDimmed ? 0.18 : 1;
      const strokeWidth = isActive ? 3.5 : 2.25;

      if (points.length > 1) {
        const dPath = points
          .map((pt, idx) => `${idx === 0 ? "M" : "L"}${xOf(pt.epoch).toFixed(1)},${yOf(pt.score).toFixed(1)}`)
          .join(" ");
        svg.appendChild(
          svgEl("path", {
            d: dPath,
            fill: "none",
            stroke: color,
            "stroke-width": strokeWidth,
            "stroke-opacity": opacity,
            "stroke-linejoin": "round",
            "stroke-linecap": "round",
          })
        );
      }

      points.forEach((pt) => {
        const cx = xOf(pt.epoch);
        const cy = yOf(pt.score);
        const circle = svgEl("circle", {
          cx,
          cy,
          r: isActive ? 4.5 : 3.5,
          fill: color,
          "fill-opacity": opacity,
          stroke: "#0b1017",
          "stroke-width": 1.2,
          style: "cursor:pointer",
        });

        const showTip = (ev) => {
          clearNode(tooltip);
          const title = el("div", "tooltip-title", player.riot_id);
          title.style.color = color;
          tooltip.appendChild(title);
          tooltip.appendChild(el("div", "tooltip-rank", pt.display));
          tooltip.appendChild(el("div", "tooltip-time", formatDateTime(pt.timestamp, tzName)));
          tooltip.classList.remove("hidden");

          const rect = svg.getBoundingClientRect();
          const relX = (cx / W) * rect.width;
          const relY = (cy / H) * rect.height;
          const left = Math.min(rect.width - 185, Math.max(8, relX + 10));
          const top = Math.max(8, relY - 58);
          tooltip.style.left = `${left}px`;
          tooltip.style.top = `${top}px`;
          if (ev) ev.stopPropagation();
        };

        circle.addEventListener("mouseenter", showTip);
        circle.addEventListener("click", showTip);
        circle.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
        svg.appendChild(circle);
      });
    });
  }

  function renderAwardCards(awardMap) {
    const grid = el("div", "awards-grid");
    const keys = Object.keys(awardMap || {});
    keys.forEach((k) => {
      const item = awardMap[k];
      if (!item) return;
      const meta = AWARD_META[k] || { label: k, format: (v) => String(v) };
      const card = el("div", "award-card");
      card.addEventListener("click", () => openPlayerModal(item.key));

      card.appendChild(el("div", "award-label", meta.label));
      const winner = el("div", "award-winner");
      const dot = el("span", "player-dot");
      dot.style.backgroundColor = getColor(item.key);
      winner.appendChild(dot);
      winner.appendChild(el("span", "", item.riot_id));
      card.appendChild(winner);

      card.appendChild(el("div", "award-value tabular", meta.format(item.value)));
      if (item.detail) {
        card.appendChild(el("div", "award-detail", item.detail));
      }
      grid.appendChild(card);
    });
    return grid;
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
    const dt = new Date(Date.UTC(y, m - 1, d + delta));
    return dt.toISOString().slice(0, 10);
  }

  function deriveWeeklyPeriodsFromPayload(payload) {
    const awards = payload.awards || {};
    if (Array.isArray(awards.weekly_periods) && awards.weekly_periods.length > 0) {
      return awards.weekly_periods;
    }
    const t = payload.tournament || {};
    const startStr = String(t.start || payload.start_iso || "");
    const endStr = String(t.end || payload.end_iso || "");
    const startDateMatch = startStr.match(/^(\d{4}-\d{2}-\d{2})/);
    const endDateMatch = endStr.match(/^(\d{4}-\d{2}-\d{2})/);
    if (!startDateMatch || !endDateMatch) {
      return [
        { key: "week_1", label: "Week 1" },
        { key: "week_2", label: "Week 2" },
        { key: "final_days", label: "Final Days" },
      ];
    }
    const sDate = startDateMatch[1];
    const eDate = endDateMatch[1];
    const hourMatch = startStr.match(/[T ](\d{2}):/);
    const startHour = hourMatch ? Number(hourMatch[1]) : 0;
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
        periods.push({ key: "final_days", label: "Final Days", start_date: finStart, end_date: eDate });
      }
    }
    return periods;
  }

  function renderAwards(payload) {
    const container = document.getElementById("awards-content");
    clearNode(container);

    if (payload.phase === "warmup") {
      container.appendChild(el("div", "empty-state", "Awards unlock once the tournament begins."));
      return;
    }

    const awards = payload.awards || {};
    const daily = awards.daily || {};
    const weekly = awards.weekly || {};

    if (state.awardTab === "today") {
      const dayKey = awards.today_date || Object.keys(daily).sort().pop();
      const dayMap = dayKey ? daily[dayKey] : null;
      if (!dayMap || Object.keys(dayMap).length === 0) {
        container.appendChild(el("div", "empty-state", "No qualifying daily awards for today yet."));
        return;
      }
      container.appendChild(renderAwardCards(dayMap));
    } else if (state.awardTab === "yesterday") {
      const yKey = awards.yesterday_date;
      const yMap = yKey ? daily[yKey] : null;
      if (!yMap || Object.keys(yMap).length === 0) {
        container.appendChild(el("div", "empty-state", "No qualifying awards recorded for yesterday."));
        return;
      }
      container.appendChild(renderAwardCards(yMap));
    } else {
      const periods = deriveWeeklyPeriodsFromPayload(payload).filter(
        (p) => weekly[p.key] && Object.keys(weekly[p.key]).length > 0
      );

      if (periods.length === 0) {
        container.appendChild(el("div", "empty-state", "No weekly awards qualified yet."));
        return;
      }
      periods.forEach((p) => {
        const group = el("div", "awards-week-group");
        const rangeTxt =
          p.start_date && p.end_date
            ? ` · ${formatShortIsoDate(p.start_date)} – ${formatShortIsoDate(p.end_date)}`
            : "";
        group.appendChild(el("h3", "awards-week-title", `${p.label}${rangeTxt}`));
        group.appendChild(renderAwardCards(weekly[p.key]));
        container.appendChild(group);
      });
    }
  }

  function openPlayerModal(playerKey) {
    const p = getPlayerByKey(playerKey);
    if (!p) return;

    const modal = document.getElementById("player-modal");
    const dot = document.getElementById("modal-player-dot");
    const nameEl = document.getElementById("modal-player-name");
    const subEl = document.getElementById("modal-player-sub");
    const body = document.getElementById("modal-body");

    dot.style.backgroundColor = getColor(p.key);
    nameEl.textContent = p.riot_id;
    const roleTxt = p.stats.main_role ? ROLE_LABELS[p.stats.main_role] || p.stats.main_role : "No games yet";
    subEl.textContent = `${p.current_rank ? p.current_rank.display : "Unranked"} · ${roleTxt} · ${p.eligibility_progress}`;

    clearNode(body);

    // 1. Climb & Grind Stats
    const statsSec = el("section");
    statsSec.appendChild(el("h3", "detail-section-title", "Climb & Performance"));
    const grid = el("div", "stat-grid");
    const statItems = [
      ["Start Rank", p.start_rank ? p.start_rank.display : "Unranked"],
      ["Current Rank", p.current_rank ? p.current_rank.display : "Unranked"],
      ["Peak Rank", p.peak_rank ? p.peak_rank.display : "Unranked"],
      ["Net LP", formatSignedLp(p.net_lp), netLpClass(p.net_lp)],
      ["Record", `${p.stats.wins}W - ${p.stats.losses}L (${formatPct(p.stats.win_rate)})`],
      ["KDA", p.stats.games > 0 ? p.stats.kda.toFixed(2) : "--"],
      ["GPM / CSM", p.stats.games > 0 ? `${p.stats.gpm.toFixed(0)} / ${p.stats.csm.toFixed(1)}` : "--"],
      ["DPM / VPM", p.stats.games > 0 ? `${p.stats.dpm.toFixed(0)} / ${p.stats.vision_per_min.toFixed(2)}` : "--"],
      ["Kill Part.", p.stats.games > 0 ? formatPct(p.stats.kill_participation) : "--"],
      ["LP / Game", p.lp_per_game !== null && p.lp_per_game !== undefined ? formatSignedLp(p.lp_per_game.toFixed(1)) : "--"],
      ["Current Streak", p.stats.current_streak > 0 ? `${p.stats.current_streak}W` : p.stats.current_streak < 0 ? `${Math.abs(p.stats.current_streak)}L` : "--"],
      ["Best Win Streak", `${p.stats.longest_win_streak}W`],
    ];
    statItems.forEach(([label, val, extraClass]) => {
      const box = el("div", "stat-box");
      box.appendChild(el("div", "stat-box-label", label));
      box.appendChild(el("div", `stat-box-val tabular ${extraClass || ""}`, val));
      grid.appendChild(box);
    });
    statsSec.appendChild(grid);
    body.appendChild(statsSec);

    // 2. All-Around Points Breakdown
    const ptsSec = el("section");
    ptsSec.appendChild(
      el(
        "h3",
        "detail-section-title",
        `All-Around Points Breakdown (${Number(p.points.total).toFixed(1)} / ${p.points.max_total} · ${p.points.role_track === "support" ? "Support" : "Non-Support"})`
      )
    );
    const bList = el("div", "breakdown-list");
    (p.points.breakdown || []).forEach((cat) => {
      const row = el("div", "breakdown-row");
      const top = el("div", "breakdown-top");
      top.appendChild(el("span", "", `${cat.label} (wt ${cat.weight})`));
      top.appendChild(
        el("span", "tabular", `${Number(cat.weighted_points).toFixed(2)} / ${Number(cat.max_points).toFixed(0)}`)
      );
      const track = el("div", "breakdown-bar-track");
      const fill = el("div", "breakdown-bar-fill");
      const pct = cat.max_points > 0 ? (cat.weighted_points / cat.max_points) * 100 : 0;
      fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
      track.appendChild(fill);
      row.appendChild(top);
      row.appendChild(track);
      bList.appendChild(row);
    });
    ptsSec.appendChild(bList);
    body.appendChild(ptsSec);

    // 3. Top Champions
    const champSec = el("section");
    champSec.appendChild(el("h3", "detail-section-title", "Top Champions"));
    if (!p.top_champions || p.top_champions.length === 0) {
      champSec.appendChild(el("div", "empty-state", "No games played yet."));
    } else {
      const cGrid = el("div", "champs-grid");
      p.top_champions.forEach((c) => {
        const card = el("div", "champ-card");
        const iconWrap = el("div", "champ-icon-wrap");
        const img = document.createElement("img");
        img.src = ddragonIconUrl(c.ddragon_champion || c.champion);
        img.alt = c.champion;
        img.loading = "lazy";
        img.addEventListener("error", () => {
          clearNode(iconWrap);
          iconWrap.textContent = String(c.champion || "?").slice(0, 2).toUpperCase();
        });
        iconWrap.appendChild(img);

        const info = el("div");
        info.appendChild(el("div", "champ-name", c.champion));
        info.appendChild(
          el("div", "champ-meta tabular", `${c.games}G · ${formatPct(c.win_rate)} WR · ${Number(c.kda).toFixed(2)} KDA`)
        );
        card.appendChild(iconWrap);
        card.appendChild(info);
        cGrid.appendChild(card);
      });
      champSec.appendChild(cGrid);
    }
    body.appendChild(champSec);

    // 4. Recent Games
    const gamesSec = el("section");
    gamesSec.appendChild(el("h3", "detail-section-title", "Recent Games"));
    if (!p.recent_games || p.recent_games.length === 0) {
      gamesSec.appendChild(el("div", "empty-state", "No games recorded yet."));
    } else {
      const gList = el("div", "recent-games-list");
      p.recent_games.forEach((g) => {
        const row = el("div", `recent-game-row${g.win ? "" : " loss"}`);
        const left = el("div", "recent-game-left");
        left.appendChild(el("span", `game-res ${g.win ? "win" : "loss"}`, g.win ? "W" : "L"));
        left.appendChild(el("strong", "", g.ddragon_champion || g.champion));
        left.appendChild(el("span", "tabular", `${g.kills}/${g.deaths}/${g.assists}`));
        row.appendChild(left);
        row.appendChild(
          el("span", "champ-meta tabular", `${g.cs} CS · ${formatDuration(g.game_duration)}`)
        );
        gList.appendChild(row);
      });
      gamesSec.appendChild(gList);
    }
    body.appendChild(gamesSec);

    modal.classList.remove("hidden");
    document.getElementById("modal-close").focus();
  }

  function closeModal() {
    document.getElementById("player-modal").classList.add("hidden");
  }

  function renderAll(payload) {
    state.payload = payload;
    state.highlightedKey = null;
    state.expandedMobileKey = null;
    assignColors(payload.players || []);

    const banner = document.getElementById("sample-banner");
    banner.classList.toggle("hidden", !payload.is_sample);

    document.querySelectorAll(".phase-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.phase === state.samplePhase);
    });

    renderHeader(payload);
    renderLeaders(payload);
    renderLeaderboard(payload);
    renderChart(payload);
    renderAwards(payload);
  }

  function showLoadError(message, onRetry) {
    const mainEl = document.querySelector("main.main-content");
    const banner = document.getElementById("sample-banner");
    const errBox = document.getElementById("load-error");
    if (mainEl) mainEl.classList.add("hidden");
    if (banner) banner.classList.add("hidden");
    clearNode(errBox);
    errBox.appendChild(el("span", "", message));
    const retryBtn = el("button", "retry-btn", "Retry");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", onRetry);
    errBox.appendChild(retryBtn);
    errBox.classList.remove("hidden");
  }

  function hideLoadError() {
    const mainEl = document.querySelector("main.main-content");
    const errBox = document.getElementById("load-error");
    if (mainEl) mainEl.classList.remove("hidden");
    if (errBox) errBox.classList.add("hidden");
  }

  async function loadData(useSample) {
    hideLoadError();
    try {
      if (useSample) {
        const sampleRes = await fetch("./sample-data.json", { cache: "no-store" });
        if (!sampleRes.ok) {
          throw new Error(`HTTP ${sampleRes.status}`);
        }
        state.sampleBundle = await sampleRes.json();
        state.sampleLoadedAt = Date.now();
        renderAll(state.sampleBundle[state.samplePhase]);
        return;
      }

      const res = await fetch("./data.json", { cache: "no-store" });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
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

    // Wire UI controls
    document.querySelectorAll(".board-switch .switch-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.boardMode = btn.dataset.board;
        document.querySelectorAll(".board-switch .switch-btn").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.payload) renderLeaderboard(state.payload);
      });
    });

    document.querySelectorAll(".awards-tabs .switch-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.awardTab = btn.dataset.awardTab;
        document.querySelectorAll(".awards-tabs .switch-btn").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if (state.payload) renderAwards(state.payload);
      });
    });

    document.querySelectorAll(".phase-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!state.sampleBundle) return;
        state.samplePhase = btn.dataset.phase;
        state.sampleLoadedAt = Date.now();
        renderAll(state.sampleBundle[state.samplePhase]);
      });
    });

    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("player-modal").addEventListener("click", (ev) => {
      if (ev.target.id === "player-modal") closeModal();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closeModal();
    });
    document.addEventListener("click", () => {
      document.getElementById("chart-tooltip").classList.add("hidden");
    });

    await loadData(useSample);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
