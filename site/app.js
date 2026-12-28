(function () {
  "use strict";

  const DDRAGON_HOST = "https://ddragon.leagueoflegends.com";
  const FALLBACK_DDRAGON = "16.24.1";
  // Every icon in use is saved in ./img/dd, so a normal visit never contacts Riot's image host.
  // These are the profile icons saved there. Any other one is loaded straight from Riot.
  const LOCAL_PROFILE_ICONS = new Set([907, 1301, 3539, 3592, 3804, 6071, 6379, 6934, 7241, 7249]);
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

  const ROLE_ICON_FILES = {
    TOP: "role-top.webp",
    JUNGLE: "role-jungle.webp",
    MIDDLE: "role-middle.webp",
    BOTTOM: "role-bottom.webp",
    UTILITY: "role-utility.webp",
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
    spellMap: new Map(), // numeric spell id -> image.full (e.g. "SummonerFlash.png")
    runeMap: new Map(),  // numeric rune/style id -> icon path (e.g. "perk-images/...")
    payload: null,
    sampleBundle: null,
    samplePhase: "active",
    sampleLoadedAt: 0,
    sortMode: "lp_race",
    lastIsPhone: window.innerWidth <= 768,
    chartMode: "lp",
    awardTab: "today",
    expandedKey: null,
    closingRows: new Map(),
    openingJob: null,
    chartTooltipEntered: false,
    lastAwardTabIndex: 0,
    hoveredKey: null,
    headerArtKey: null,
    ladderAnimatedOnce: false,
    rowMap: new Map(),
    rowInputs: new Map(), // what each board row was built from, to tell which rows changed
    liveNotes: new Map(), // last live badge and note drawn per player
    chartIsNarrow: false,
    railBtnMap: new Map(),
    chartNodes: new Map(),
    chartSeriesLayer: null,
    expandedCache: new Map(),
    preloadedIconKeys: new Set(),
    preloadedUrls: new Set(),
    idleHandle: null,
    idleUsesRic: false,
    visibleCols: 13,
    lastWindowWidth: window.innerWidth,
    lastWindowHeight: window.innerHeight,
    missingIcons: new Set(), // "type/id" of icons that are not in ./img/dd but load from Riot
    lastTimeLeftText: "",
    lastUpdatedText: "",
    activePayload: null,
    countdownTimer: null,
    chartRenderFn: null,
    isSampleMode: false,
    refreshTimer: null,
    refreshInFlight: false,
    manualInFlight: false,
    raceDataTag: null, // ETag and Last-Modified of the last data.json we downloaded
    lastCheckAt: 0,
    lastManualClickAt: 0,
    refreshStatusText: "",
    refreshStatusTimer: null,
    pendingRefreshPayload: null,
    carryTooltip: {
      timer: null,
      playerKey: null,
      trigger: null,
      isMobile: false,
      mode: null,
      visible: false,
      pointerDownOnTrigger: false,
    },
  };

  function prefersReducedMotion() {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, String(v)));
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }

  // Deep compare for plain JSON data. Key order counts, since some lists are drawn in key order.
  function sameData(a, b) {
    if (a === b) return true;
    if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
    if (Array.isArray(a) !== Array.isArray(b)) return false;
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    if (keysA.length !== keysB.length) return false;
    for (let i = 0; i < keysA.length; i++) {
      if (keysA[i] !== keysB[i] || !sameData(a[keysA[i]], b[keysA[i]])) return false;
    }
    return true;
  }

  function currentPlayer(key) {
    return ((state.payload && state.payload.players) || []).find((p) => p.key === key) || null;
  }

  // An icon and its box are swapped together, because the image's load-failure handler belongs to both
  function ownsImage(node) {
    return node.tagName === "IMG" || Array.from(node.children).some((child) => child.tagName === "IMG");
  }

  // Turns oldNode into newNode while touching only what differs, so icons that stay the same
  // are never reloaded and hover, focus and scroll survive.
  function syncNode(oldNode, newNode) {
    if (oldNode.isEqualNode(newNode)) return;
    const canPatch =
      oldNode instanceof HTMLElement &&
      newNode instanceof HTMLElement &&
      oldNode.tagName === newNode.tagName &&
      !ownsImage(oldNode) &&
      !ownsImage(newNode) &&
      oldNode.childNodes.length === newNode.childNodes.length;
    if (!canPatch) {
      oldNode.replaceWith(newNode);
      return;
    }
    Array.from(oldNode.attributes).forEach(({ name }) => {
      if (!newNode.hasAttribute(name)) oldNode.removeAttribute(name);
    });
    Array.from(newNode.attributes).forEach(({ name, value }) => {
      if (oldNode.getAttribute(name) !== value) oldNode.setAttribute(name, value);
    });
    const newKids = Array.from(newNode.childNodes);
    Array.from(oldNode.childNodes).forEach((kid, i) => syncNode(kid, newKids[i]));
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

  // Building a date formatter is slow, so each kind is made once and kept
  const dateFormatters = new Map();
  function dateFormatter(kind, options) {
    if (!dateFormatters.has(kind)) dateFormatters.set(kind, new Intl.DateTimeFormat("en-US", options));
    return dateFormatters.get(kind);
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
    return dateFormatter("ago", { month: "short", day: "numeric" }).format(new Date(epochMs));
  }

  function formatExactTime(isoStr, tzName) {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr || "");
    try {
      return dateFormatter(`exact ${tzName}`, {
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

  function riotIconUrl(type, id) {
    const versioned = `${DDRAGON_HOST}/cdn/${state.ddragonVersion}/img`;
    if (type === "profile") return `${versioned}/profileicon/${encodeURIComponent(id)}.png`;
    if (type === "champion") return `${versioned}/champion/${encodeURIComponent(id)}.png`;
    if (type === "item") return `${versioned}/item/${encodeURIComponent(id)}.png`;
    if (type === "spell") {
      const file = state.spellMap.get(Number(id));
      return file ? `${versioned}/spell/${encodeURIComponent(file)}` : null;
    }
    const rel = state.runeMap.get(Number(id));
    return rel ? `${DDRAGON_HOST}/cdn/img/${rel}` : null;
  }

  function iconUrl(type, id) {
    const isLocal = type === "profile"
      ? LOCAL_PROFILE_ICONS.has(Number(id))
      : !state.missingIcons.has(`${type}/${id}`);
    return isLocal ? `./img/dd/${type}/${encodeURIComponent(id)}.webp` : riotIconUrl(type, id);
  }

  function championFileName(champ) {
    return champ === "FiddleSticks" ? "Fiddlesticks" : champ;
  }

  function profileIconUrl(iconId) {
    return iconId === null || iconId === undefined ? null : iconUrl("profile", iconId);
  }

  function championIconUrl(champ) {
    return champ ? iconUrl("champion", championFileName(champ)) : null;
  }

  function itemIconUrl(itemId) {
    return Number(itemId) > 0 ? iconUrl("item", itemId) : null;
  }

  function spellIconUrl(spellId) {
    return Number(spellId) > 0 ? iconUrl("spell", spellId) : null;
  }

  function runeIconUrl(runeId) {
    return Number(runeId) > 0 ? iconUrl("rune", runeId) : null;
  }

  // When an icon fails to load, try Riot's copy once. showEmpty puts the letter (or nothing)
  // in its place, and showIcon puts the image back when there is another copy to try.
  function useRiotIconOnError(img, meta, showEmpty, showIcon) {
    const srcAttr = img instanceof SVGElement ? "href" : "src";
    let tried = false;
    img.addEventListener("error", async () => {
      showEmpty();
      if (tried || !meta) return;
      tried = true;
      await loadDdragonAssets();
      const id = meta.type === "champion" ? championFileName(meta.id) : meta.id;
      const url = riotIconUrl(meta.type, id);
      if (!url || url === img.getAttribute(srcAttr)) return;
      img.addEventListener("load", () => state.missingIcons.add(`${meta.type}/${id}`), { once: true });
      img.setAttribute(srcAttr, url);
      showIcon();
    });
  }

  // The board's icons (and other copies of the same files) are drawn together with their row,
  // so nothing pops in when rows are rebuilt. Hidden columns and match icons wait until visible.
  function setIconLoading(img, className) {
    const isTopIcon =
      className === "avatar-circle" ||
      className === "avatar-role-icon" ||
      className === "rail-player-avatar" ||
      className === "award-avatar" ||
      (className === "champ-portrait" && window.innerWidth > 990);
    img.loading = isTopIcon ? "eager" : "lazy";
    img.decoding = isTopIcon ? "sync" : "async";
    if (className === "avatar-circle") img.fetchPriority = "high";
  }

  function createAvatarImg(src, altText, fallbackLetter, className, sizePx, ddMeta) {
    const wrap = el("span", className);
    const showLetter = () => { wrap.textContent = fallbackLetter; };
    if (!src) {
      showLetter();
      return wrap;
    }
    const img = document.createElement("img");
    setIconLoading(img, className);
    img.alt = altText;
    img.width = sizePx;
    img.height = sizePx;
    useRiotIconOnError(img, ddMeta, showLetter, () => wrap.replaceChildren(img));
    img.src = src;
    wrap.appendChild(img);
    return wrap;
  }

  function createAegisImg(sizePx) {
    const sz = sizePx || 20;
    const img = document.createElement("img");
    img.src = "./img/aegis.png";
    img.alt = "Aegis of Valor";
    img.className = "aegis-icon";
    img.width = sz;
    img.height = sz;
    img.decoding = "sync";
    img.addEventListener("error", () => img.remove());
    return img;
  }

  function createRoleIcon(role, className, sizePx) {
    const key = typeof role === "string" ? role.trim().toUpperCase() : "";
    if (!Object.prototype.hasOwnProperty.call(ROLE_ICON_FILES, key)) return null;
    const sz = sizePx || 14;
    const label = ROLE_LABELS[key] || key;
    const img = document.createElement("img");
    setIconLoading(img, className);
    img.src = `./img/${ROLE_ICON_FILES[key]}`;
    img.alt = label;
    img.title = label;
    if (className) img.className = className;
    img.width = sz;
    img.height = sz;
    img.addEventListener("error", () => img.remove());
    return img;
  }

  function wrapChampWithRoleBadge(champTile, role) {
    const roleIcon = createRoleIcon(role, "match-champ-role-icon", 11);
    if (!roleIcon) return champTile;
    const wrap = el("span", "match-champ-wrap");
    wrap.appendChild(champTile);
    const badge = el("span", "match-champ-role-badge");
    badge.appendChild(roleIcon);
    wrap.appendChild(badge);
    return wrap;
  }

  function createLockSvg() {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "rank-lock-icon");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("aria-label", "Rank locked");
    const title = document.createElementNS(svgNS, "title");
    title.textContent = "Final rank locked";
    svg.appendChild(title);

    const body = document.createElementNS(svgNS, "rect");
    body.setAttribute("x", "3");
    body.setAttribute("y", "7");
    body.setAttribute("width", "10");
    body.setAttribute("height", "7");
    body.setAttribute("rx", "1.5");
    body.setAttribute("fill", "currentColor");
    svg.appendChild(body);

    const shackle = document.createElementNS(svgNS, "path");
    shackle.setAttribute("d", "M5.2 7V5a2.8 2.8 0 0 1 5.6 0v2");
    shackle.setAttribute("fill", "none");
    shackle.setAttribute("stroke", "currentColor");
    shackle.setAttribute("stroke-width", "1.5");
    svg.appendChild(shackle);
    return svg;
  }

  const ALLOWED_LINK_HOSTS = {
    twitch: new Set(["twitch.tv", "www.twitch.tv", "m.twitch.tv"]),
    youtube: new Set(["youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"]),
    x: new Set(["x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"]),
  };

  function sanitizePlayerLinks(rawLinks) {
    if (!rawLinks || typeof rawLinks !== "object") return {};
    const out = {};
    Object.keys(ALLOWED_LINK_HOSTS).forEach((platform) => {
      const raw = rawLinks[platform];
      if (typeof raw !== "string") return;
      const trimmed = raw.trim();
      if (!trimmed || /\s/.test(trimmed)) return;
      try {
        const u = new URL(trimmed);
        if (u.protocol !== "https:" || u.username || u.password) return;
        if (ALLOWED_LINK_HOSTS[platform].has(u.hostname.toLowerCase())) {
          out[platform] = trimmed;
        }
      } catch (_) {
        // Ignore invalid URLs
      }
    });
    return out;
  }

  function createSocialIconSvg(platform) {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "player-link-icon");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "13");
    svg.setAttribute("height", "13");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svgNS, "path");
    path.setAttribute("fill", "currentColor");
    if (platform === "twitch") {
      path.setAttribute("d", "M2.5 1L1 4v9.5h3.5V15h2l1.5-1.5H10.5L14 10V1H2.5zm10 8.5l-2 2H7.5L6 13v-1.5H3.5V2.5h9v7zM10.2 4.5h1.3v3.8h-1.3V4.5zm-3.2 0h1.3v3.8H7V4.5z");
    } else if (platform === "youtube") {
      path.setAttribute("d", "M14.7 4.4a1.8 1.8 0 0 0-1.3-1.3C12.2 2.8 8 2.8 8 2.8s-4.2 0-5.4.3A1.8 1.8 0 0 0 1.3 4.4C1 5.6 1 8 1 8s0 2.4.3 3.6a1.8 1.8 0 0 0 1.3 1.3c1.2.3 5.4.3 5.4.3s4.2 0 5.4-.3a1.8 1.8 0 0 0 1.3-1.3C15 10.4 15 8 15 8s0-2.4-.3-3.6zM6.5 10.2V5.8L10.3 8l-3.8 2.2z");
    } else {
      path.setAttribute("d", "M12.2 1.8h2.2l-4.8 5.5 5.6 6.9h-4.4L7.3 9.7l-3.9 4.5H1.2l5.1-5.8L1 1.8h4.5l3.1 4.1 3.6-4.1zm-.8 11.1h1.2L4.9 3H3.6l7.8 9.9z");
    }
    svg.appendChild(path);
    return svg;
  }

  function buildPlayerLinksNode(player) {
    const links = sanitizePlayerLinks(player && player.links);
    const entries = Object.entries(links);
    if (entries.length === 0) return null;
    const wrap = el("span", "player-links");
    const labels = { twitch: "Twitch", youtube: "YouTube", x: "X" };
    entries.forEach(([platform, url]) => {
      const a = document.createElement("a");
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "player-link-a";
      a.setAttribute("aria-label", `${player.riot_id} on ${labels[platform] || platform}`);
      a.title = labels[platform] || platform;
      a.addEventListener("click", (ev) => ev.stopPropagation());
      a.addEventListener("keydown", (ev) => ev.stopPropagation());
      a.appendChild(createSocialIconSvg(platform));
      wrap.appendChild(a);
    });
    return wrap;
  }

  function buildOpggLinkNode(player) {
    const [gameName, tagWithHash] = splitRiotId(player && player.riot_id);
    const tag = tagWithHash.startsWith("#") ? tagWithHash.slice(1) : tagWithHash;
    if (!gameName || !tag) return null;
    const a = document.createElement("a");
    a.href = `https://op.gg/lol/summoners/na/${encodeURIComponent(gameName)}-${encodeURIComponent(tag)}`;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.className = "opgg-link";
    a.textContent = "op.gg";
    a.setAttribute("aria-label", `${gameName} on op.gg`);
    a.addEventListener("click", (ev) => ev.stopPropagation());
    a.addEventListener("keydown", (ev) => ev.stopPropagation());
    return a;
  }

  const LIVE_CHECK_MAX_AGE_MS = 20 * 60 * 1000;
  const LIVE_GAME_MAX_AGE_MS = 75 * 60 * 1000;

  function getLiveInGame(player, payload, nowMs) {
    if (!player || !player.in_game || typeof player.in_game !== "object") return null;
    if (payload && (payload.phase !== "active" || payload.frozen)) return null;
    const ig = player.in_game;
    const checkedMs = Number(ig.checked_ms || 0);
    const startedMs = Number(ig.started_ms || 0);
    if (!checkedMs || !startedMs) return null;
    if (nowMs - checkedMs > LIVE_CHECK_MAX_AGE_MS) return null;
    if (nowMs - startedMs > LIVE_GAME_MAX_AGE_MS) return null;
    if (ig.match_id && Array.isArray(player.recent_games)) {
      if (player.recent_games.some((g) => g && g.match_id === ig.match_id)) return null;
    }
    const mins = Math.max(0, Math.floor((nowMs - startedMs) / 60000));
    const champName = ig.champion || ig.ddragon_champion || null;
    const tooltip = champName ? `Playing ${champName}, started ${mins} min ago` : `In game, started ${mins} min ago`;
    return {
      champion_id: ig.champion_id,
      champion: ig.champion || null,
      ddragon_champion: ig.ddragon_champion || null,
      started_ms: startedMs,
      checked_ms: checkedMs,
      match_id: ig.match_id || null,
      mins,
      champName,
      tooltip,
    };
  }

  function updateLiveBadges(payload) {
    if (!payload) return;
    const nowMs = getReferenceNowMs(payload);
    const playersByKey = new Map((payload.players || []).map((p) => [p.key, p]));

    state.rowMap.forEach((tr, key) => {
      const player = playersByKey.get(key);
      if (!player) return;
      const live = getLiveInGame(player, payload, nowMs);
      // This runs every second, so leave the page alone while nothing changed
      const noteKey = JSON.stringify([live && live.tooltip, player.eligible, player.eligibility_progress, player.update_error]);
      if (state.liveNotes.get(key) === noteKey) return;
      state.liveNotes.set(key, noteKey);

      const avatarWrap = tr.querySelector(".avatar-wrap");
      if (avatarWrap) {
        const dot = avatarWrap.querySelector(".avatar-live-dot");
        if (live && !dot) {
          avatarWrap.insertBefore(el("span", "avatar-live-dot"), avatarWrap.querySelector(".avatar-role-badge"));
        } else if (!live && dot) {
          dot.remove();
        }
      }

      const metaLine = tr.querySelector(".player-meta-line");
      if (metaLine) {
        const liveEl = metaLine.querySelector(".player-live-text");
        const subEl = metaLine.querySelector(".player-subnote-text");
        if (live) {
          if (liveEl) {
            if (liveEl.title !== live.tooltip) liveEl.title = live.tooltip;
          } else {
            const node = el("span", "player-live-text", "In game");
            node.title = live.tooltip;
            if (subEl) metaLine.insertBefore(node, subEl);
            else metaLine.appendChild(node);
          }
          const notes = [];
          if (player.update_error) notes.push("Couldn't update");
          if (notes.length > 0) {
            if (subEl) subEl.textContent = notes.join(", ");
            else metaLine.appendChild(el("span", "player-subnote-text", notes.join(", ")));
          } else if (subEl) {
            subEl.remove();
          }
        } else {
          if (liveEl) liveEl.remove();
          const notes = [];
          if (!player.eligible && player.eligibility_progress) notes.push(player.eligibility_progress);
          if (player.update_error) notes.push("Couldn't update");
          if (notes.length > 0) {
            if (subEl) subEl.textContent = notes.join(", ");
            else metaLine.appendChild(el("span", "player-subnote-text", notes.join(", ")));
          } else if (subEl) {
            subEl.remove();
          }
        }
      }

      const railBtn = state.railBtnMap.get(key);
      if (railBtn) {
        const railWrap = railBtn.querySelector(".rail-avatar-wrap");
        if (railWrap) {
          const rDot = railWrap.querySelector(".rail-live-dot");
          if (live && !rDot) railWrap.appendChild(el("span", "rail-live-dot"));
          else if (!live && rDot) rDot.remove();
        }
      }
    });
  }

  function appendSignedLpParts(container, val, numClass) {
    const n = val === null || val === undefined ? 0 : Math.round(Number(val));
    const numTxt = n > 0 ? `+${n}` : `${n}`;
    container.appendChild(el("span", numClass, numTxt));
    container.appendChild(el("span", "lp-unit", "LP"));
  }

  function appendRankDisplayParts(container, displayStr, tierClass) {
    const text = String(displayStr || "");
    if (text.endsWith(" LP")) {
      const wrap = el("span", "metric-inline");
      wrap.appendChild(el("span", tierClass, text.slice(0, -3)));
      wrap.appendChild(el("span", "lp-unit", "LP"));
      container.appendChild(wrap);
    } else {
      container.appendChild(el("span", tierClass, text));
    }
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
    const sz = sizePx || 24;
    img.width = sz;
    img.height = sz;
    img.decoding = "sync";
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

  function updateHeaderTimes(payload) {
    const timeLeftEl = document.getElementById("time-left");
    const updatedEl = document.getElementById("last-updated");
    const nowMs = getReferenceNowMs(payload);

    let timeLeftText;
    if (payload.phase === "finished") {
      timeLeftText = payload.frozen ? "Final results" : "Tournament ended";
    } else if (payload.phase === "warmup") {
      const startMs = Date.parse(payload.start_iso || "");
      const diffSec = Math.max(0, Math.floor((startMs - nowMs) / 1000));
      const h = Math.floor(diffSec / 3600);
      const m = Math.floor((diffSec % 3600) / 60);
      const s = diffSec % 60;
      timeLeftText = `Starts in ${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`;
    } else {
      const endMs = Date.parse(payload.end_iso || "");
      const diffMs = Math.max(0, endMs - nowMs);
      const days = Math.floor(diffMs / 86400000);
      if (days >= 1) {
        timeLeftText = `${days} ${days === 1 ? "day" : "days"} left`;
      } else {
        const diffSec = Math.floor(diffMs / 1000);
        const h = Math.floor(diffSec / 3600);
        const m = Math.floor((diffSec % 3600) / 60);
        const s = diffSec % 60;
        timeLeftText = `${h}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s left`;
      }
    }
    if (timeLeftText !== state.lastTimeLeftText) {
      state.lastTimeLeftText = timeLeftText;
      timeLeftEl.textContent = timeLeftText;
    }

    const updatedMs = Date.parse(payload.last_updated || "");
    const updatedText = !Number.isNaN(updatedMs)
      ? `Updated ${formatTimeAgo(updatedMs, nowMs)}`
      : "Waiting for first update";
    state.lastUpdatedText = updatedText;
    if (!state.refreshStatusText && updatedEl.textContent !== updatedText) {
      updatedEl.textContent = updatedText;
    }
    updateLiveBadges(payload);
  }

  function startCountdownTimer() {
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
    if (!state.activePayload || document.hidden) return;
    state.countdownTimer = setInterval(() => {
      if (!document.hidden && state.activePayload) updateHeaderTimes(state.activePayload);
    }, 1000);
  }

  function renderHeader(payload) {
    const t = payload.tournament || {};
    document.title = t.name || "LoL Climb Race";

    const startMs = Date.parse(payload.start_iso || "");
    const endMs = Date.parse(payload.end_iso || "");
    let totalDays = 17;
    if (!Number.isNaN(startMs) && !Number.isNaN(endMs)) {
      totalDays = Math.max(1, Math.round((endMs - startMs) / 86400000));
    }
    setText(document.getElementById("headline-days"), `${totalDays} ${totalDays === 1 ? "day" : "days"}.`);

    const platformRaw = String(t.platform || "na1").toLowerCase();
    const regionLabel = platformRaw.startsWith("na") ? "NA" : platformRaw.toUpperCase();
    const queueLabel = Number(t.queue_id || 420) === 420 ? "Solo/Duo queue" : `Queue ${t.queue_id}`;
    const minGames = Number(t.min_games || 3);
    setText(
      document.getElementById("subhead"),
      `${queueLabel} on ${regionLabel}, main accounts only. One winner for most LP climbed, one for highest Carry Score. Play at least ${minGames} games before the deadline to qualify.`
    );

    const tzName = t.timezone || "America/Chicago";
    const shownStart = t.display_start || payload.start_iso;
    const startTxt = formatExactTime(shownStart, tzName);
    const startWord = Date.parse(shownStart) > Date.now() ? "Starts" : "Started";
    const endTxt = formatExactTime(payload.end_iso, tzName);
    const tzShort = tzName === "America/Chicago" ? " CT" : "";
    setText(document.getElementById("header-dates"), `${startWord} ${startTxt}. Ends ${endTxt}${tzShort}.`);

    state.activePayload = payload;
    updateHeaderTimes(payload);
    startCountdownTimer();
    renderHeaderArt(payload);
  }

  const CHAMP_SPLASH_RE = /^[A-Za-z0-9]+$/;
  // Shown until someone is in first place with a champion to show
  const PLACEHOLDER_CHAMP = "Sona";

  function renderHeaderArt(payload) {
    const backdrop = document.getElementById("header-backdrop");
    const captionEl = document.getElementById("leader-caption");
    const headerEl = document.querySelector(".page-header");
    if (!backdrop || !captionEl || !headerEl) return;

    const players = payload.players || [];
    const { lpLeaderKeys } = getWinnerKeys(players);
    const lpSorted = sortPlayersForMode(players, "lp_race");
    const leader = lpSorted.find((p) => lpLeaderKeys.has(p.key)) || null;

    let highestRanked = null;
    let bestScore = -Infinity;
    players.forEach((p) => {
      if (p.current_rank && p.current_rank.tier) {
        const s = Number(p.current_rank.score || 0);
        if (!highestRanked || s > bestScore) {
          highestRanked = p;
          bestScore = s;
        }
      }
    });
    const fallbackTier = highestRanked ? String(highestRanked.current_rank.tier).toLowerCase() : null;

    const topChamp = leader && Array.isArray(leader.top_champions) && leader.top_champions[0] ? leader.top_champions[0] : null;
    const rawSplash = topChamp && topChamp.ddragon_champion
      ? championFileName(String(topChamp.ddragon_champion))
      : "";
    const validSplash = CHAMP_SPLASH_RE.test(rawSplash) ? rawSplash : "";

    const showCrestFallback = (tier) => {
      clearNode(backdrop);
      headerEl.classList.remove("has-leader-art");
      captionEl.textContent = "";
      captionEl.classList.add("hidden");
      if (!tier) {
        state.headerArtKey = "none";
        return;
      }
      const key = `crest:${tier}`;
      state.headerArtKey = key;
      const img = document.createElement("img");
      img.className = "header-crest-img";
      img.alt = "";
      img.setAttribute("aria-hidden", "true");
      img.decoding = "async";
      img.addEventListener("load", () => {
        if (state.headerArtKey === key) img.classList.add("is-loaded");
      });
      img.addEventListener("error", () => img.remove());
      img.src = `./img/${encodeURIComponent(tier)}.svg`;
      backdrop.appendChild(img);
      if (img.complete && img.naturalWidth > 0) img.classList.add("is-loaded");
    };

    const showSplash = (champId) => {
      headerEl.classList.add("has-leader-art");
      const desiredKey = `splash:${champId}`;
      if (state.headerArtKey === desiredKey) return;

      clearNode(backdrop);
      state.headerArtKey = desiredKey;
      const stage = el("div", "header-art-stage");
      const img = document.createElement("img");
      img.className = "header-art-img";
      img.alt = "";
      img.setAttribute("aria-hidden", "true");
      img.decoding = "async";
      img.addEventListener("load", () => {
        if (state.headerArtKey === desiredKey) img.classList.add("is-loaded");
      });
      const riotUrl = `${DDRAGON_HOST}/cdn/img/champion/splash/${encodeURIComponent(champId)}_0.jpg`;
      img.addEventListener("error", () => {
        if (state.headerArtKey !== desiredKey) return;
        if (img.src !== riotUrl) {
          img.src = riotUrl;
          return;
        }
        captionEl.textContent = "";
        captionEl.classList.add("hidden");
        if (champId !== PLACEHOLDER_CHAMP) showSplash(PLACEHOLDER_CHAMP);
        else showCrestFallback(fallbackTier);
      });
      img.fetchPriority = "low";
      img.src = `./img/dd/splash/${encodeURIComponent(champId)}.webp`;
      stage.appendChild(img);
      stage.appendChild(el("div", "header-art-fade"));
      backdrop.appendChild(stage);
      if (img.complete && img.naturalWidth > 0) img.classList.add("is-loaded");
    };

    if (leader && validSplash) {
      const [leaderName] = splitRiotId(leader.riot_id);
      setText(captionEl, `${leaderName} leads on ${topChamp.champion || validSplash}`);
      captionEl.classList.remove("hidden");
      showSplash(validSplash);
    } else {
      captionEl.textContent = "";
      captionEl.classList.add("hidden");
      showSplash(PLACEHOLDER_CHAMP);
    }
  }

  function applyChartHover(prevKey, nextKey) {
    const svg = document.getElementById("climb-chart");
    if (!svg || state.chartNodes.size === 0) return;

    if (prevKey && state.chartNodes.has(prevKey)) {
      const prevNode = state.chartNodes.get(prevKey);
      prevNode.seriesGroup.classList.remove("is-hovered");
      prevNode.labelGrp.classList.remove("is-hovered");
      for (let i = 0; i < prevNode.dots.length; i++) {
        prevNode.dots[i].setAttribute("r", "3");
      }
    }

    if (nextKey && state.chartNodes.has(nextKey)) {
      const nextNode = state.chartNodes.get(nextKey);
      nextNode.seriesGroup.classList.add("is-hovered");
      nextNode.labelGrp.classList.add("is-hovered");
      for (let i = 0; i < nextNode.dots.length; i++) {
        nextNode.dots[i].setAttribute("r", "4.2");
      }
      if (state.chartSeriesLayer && state.chartSeriesLayer.lastChild !== nextNode.seriesGroup) {
        state.chartSeriesLayer.appendChild(nextNode.seriesGroup);
      }
    }

    svg.classList.toggle("has-hover", Boolean(nextKey));
  }

  function setHoveredPlayer(key) {
    const nextKey = key || null;
    const prevKey = state.hoveredKey;
    if (prevKey === nextKey) return;
    state.hoveredKey = nextKey;

    if (prevKey) {
      const prevRow = state.rowMap.get(prevKey);
      if (prevRow) prevRow.classList.remove("is-rail-hovered");
      const prevBtn = state.railBtnMap.get(prevKey);
      if (prevBtn) prevBtn.classList.remove("is-hovered");
    }
    if (nextKey) {
      const nextRow = state.rowMap.get(nextKey);
      if (nextRow) nextRow.classList.add("is-rail-hovered");
      const nextBtn = state.railBtnMap.get(nextKey);
      if (nextBtn) nextBtn.classList.add("is-hovered");
    }
    applyChartHover(prevKey, nextKey);
  }

  function buildSparkline(player) {
    const pts = (player.snapshots || []).filter((s) => s.score !== null && s.score !== undefined);
    const startScore = player.start_rank ? Number(player.start_rank.score) : (pts[0] ? Number(pts[0].score) : 0);
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "sparkline-svg");
    svg.setAttribute("viewBox", "0 0 62 22");
    svg.setAttribute("aria-hidden", "true");

    const deltas = pts.map((s) => Number(s.score) - startScore);
    if (deltas.length < 2) {
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", "2");
      line.setAttribute("x2", "60");
      line.setAttribute("y1", "11");
      line.setAttribute("y2", "11");
      line.setAttribute("stroke", "#3a3a40");
      line.setAttribute("stroke-width", "1.5");
      svg.appendChild(line);
      return svg;
    }

    const minD = Math.min(...deltas);
    const maxD = Math.max(...deltas);
    const span = Math.max(10, maxD - minD);
    const padX = 3;
    const padY = 4;
    const w = 62 - padX * 2;
    const h = 22 - padY * 2;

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
    path.setAttribute("stroke-width", "1.25");
    path.setAttribute("stroke-linecap", "butt");
    path.setAttribute("stroke-linejoin", "miter");
    svg.appendChild(path);

    const [lx, ly] = coords[coords.length - 1];
    const dot = document.createElementNS(svgNS, "circle");
    dot.setAttribute("cx", lx.toFixed(1));
    dot.setAttribute("cy", ly.toFixed(1));
    dot.setAttribute("r", "2");
    dot.setAttribute("fill", strokeColor);
    svg.appendChild(dot);

    return svg;
  }

  function buildLoadoutSide(champName, spells, keystone, secStyle, isOpponent, role) {
    const wrap = el("div", `match-loadout${isOpponent ? " match-loadout-opp" : ""}`);
    const champTile = createAvatarImg(
      championIconUrl(champName),
      champName,
      champName.slice(0, 1).toUpperCase(),
      "match-champ-icon",
      32,
      { type: "champion", id: champName }
    );
    const champNode = wrapChampWithRoleBadge(champTile, role);

    const spellStack = el("div", "icon-stack");
    (spells || [0, 0]).slice(0, 2).forEach((sid) => {
      spellStack.appendChild(createAvatarImg(spellIconUrl(sid), "Spell", "", "mini-sq", 15, { type: "spell", id: sid }));
    });

    const runeStack = el("div", "icon-stack");
    runeStack.appendChild(createAvatarImg(runeIconUrl(keystone), "Keystone", "", "mini-sq is-round", 15, { type: "rune", id: keystone }));
    runeStack.appendChild(createAvatarImg(runeIconUrl(secStyle), "Secondary rune", "", "mini-sq is-round", 15, { type: "rune", id: secStyle }));

    if (isOpponent) {
      wrap.appendChild(runeStack);
      wrap.appendChild(spellStack);
      wrap.appendChild(champNode);
    } else {
      wrap.appendChild(champNode);
      wrap.appendChild(spellStack);
      wrap.appendChild(runeStack);
    }
    return wrap;
  }

  const PERF_TOOLTIP = "Estimated from Carry Score and the average rank in this lobby. Not an official rank.";

  function buildItemsBlock(items, roleBoundItem, extraClass) {
    const list = Array.isArray(items) ? items : [0, 0, 0, 0, 0, 0, 0];
    const orderedIds = [
      Number(list[0] || 0),
      Number(list[1] || 0),
      Number(list[2] || 0),
      Number(list[6] || 0),
      Number(list[3] || 0),
      Number(list[4] || 0),
      Number(list[5] || 0),
      Number(roleBoundItem || 0),
    ];
    const grid = el("div", `items-grid-4x2${extraClass ? ` ${extraClass}` : ""}`);

    orderedIds.forEach((id, idx) => {
      const slot = el("div", "item-slot");
      const url = itemIconUrl(id);
      if (url) {
        const img = document.createElement("img");
        setIconLoading(img, "item-slot");
        img.alt = idx === 3 ? `Trinket ${id}` : (idx === 7 ? `Role quest item ${id}` : `Item ${id}`);
        img.width = 22;
        img.height = 22;
        useRiotIconOnError(img, { type: "item", id }, () => img.remove(), () => slot.appendChild(img));
        img.src = url;
        slot.appendChild(img);
      }
      grid.appendChild(slot);
    });
    return grid;
  }

  function buildPerformanceNode(perf, compact) {
    const wrap = el("div", "match-perf-stack");
    if (!perf || !perf.display) return wrap;
    wrap.title = PERF_TOOLTIP;
    wrap.appendChild(el("span", "match-perf-label", "Performance"));
    const rankLine = el("span", "match-perf-rank");
    const crest = createRankCrest(perf.tier, "match-perf-crest", compact ? 15 : 17);
    if (crest) rankLine.appendChild(crest);
    rankLine.appendChild(el("span", tierClassName(perf.tier), perf.display));
    wrap.appendChild(rankLine);
    return wrap;
  }

  function buildLpCellNode(g, player) {
    const lpWrap = el("div", "match-lp");
    if (g.lp_change === null || g.lp_change === undefined) {
      const dash = el("span", "match-lp-dash", "—");
      dash.title = "LP for this game was not recorded separately";
      lpWrap.appendChild(dash);
      return lpWrap;
    }

    const tierForCrest = (g.rank_after && g.rank_after.tier) || (player.current_rank && player.current_rank.tier);
    if (tierForCrest) {
      const crest = createRankCrest(tierForCrest, "match-lp-crest", 18);
      if (crest) lpWrap.appendChild(crest);
    }

    const numClass = g.is_valor ? "lp-aegis" : lpClass(g.lp_change);
    if (g.is_valor) {
      lpWrap.title = "Aegis of Valor win, estimated from LP gained";
    }
    const valSpan = el("span", "metric-inline");
    appendSignedLpParts(valSpan, g.lp_change, numClass);
    lpWrap.appendChild(valSpan);
    return lpWrap;
  }

  function getPlayerCarryScore(player) {
    if (!player || !player.stats || Number(player.stats.games || 0) === 0) return null;
    if (player.carry_score === null || player.carry_score === undefined) return null;
    return Number(player.carry_score);
  }

  function carryScoreClass(val) {
    if (val === null || val === undefined) return "score-mid";
    const n = Number(val);
    // Rounded to the shown decimal, so a 2.0 is red and a 2.1 is orange
    const r = Math.round(n * 10) / 10;
    if (r >= 6) return "score-high";
    if (r <= 2) return "score-low";
    if (r < 4) return "score-warn";
    return "score-mid";
  }

  function createCrownSvg(titleText) {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "crown-icon");
    svg.setAttribute("viewBox", "0 0 16 14");
    svg.setAttribute("width", "14");
    svg.setAttribute("height", "12");
    svg.setAttribute("aria-label", titleText);
    const title = document.createElementNS(svgNS, "title");
    title.textContent = titleText;
    svg.appendChild(title);

    const crown = document.createElementNS(svgNS, "path");
    crown.setAttribute("d", "M2 11.5L1 4l4 3.5L8 2l3 5.5L15 4l-1 7.5H2z");
    crown.setAttribute("fill", "#d4a84f");
    crown.setAttribute("stroke", "#d4a84f");
    crown.setAttribute("stroke-width", "0.8");
    crown.setAttribute("stroke-linejoin", "round");
    svg.appendChild(crown);

    const base = document.createElementNS(svgNS, "rect");
    base.setAttribute("x", "2");
    base.setAttribute("y", "12.3");
    base.setAttribute("width", "12");
    base.setAttribute("height", "1.2");
    base.setAttribute("rx", "0.5");
    base.setAttribute("fill", "#d4a84f");
    svg.appendChild(base);
    return svg;
  }

  function buildCarryScoreNode(score, isLeader) {
    const wrap = el("span", "metric-inline");
    if (score === null || score === undefined) return wrap;
    const num = el("span", `carry-num ${carryScoreClass(score)}`, Number(score).toFixed(1));
    wrap.appendChild(num);
    wrap.appendChild(el("span", "carry-denom", "/10"));
    if (isLeader) {
      wrap.appendChild(createCrownSvg("Carry Score leader"));
    }
    return wrap;
  }

  const CARRY_TOOLTIP_DESC =
    "Each game is scored 0 to 10 against all 10 players in that game, adjusted for role and game length. 5 is an average game, and Carry Score is the average of a player's race games.";

  function clearCarryTooltipTimer() {
    if (state.carryTooltip.timer !== null) {
      clearTimeout(state.carryTooltip.timer);
      state.carryTooltip.timer = null;
    }
  }

  function hideCarryTooltip() {
    clearCarryTooltipTimer();
    const ct = state.carryTooltip;
    if (ct.trigger) {
      ct.trigger.removeAttribute("aria-describedby");
    }
    ct.playerKey = null;
    ct.trigger = null;
    ct.isMobile = false;
    ct.mode = null;
    ct.visible = false;
    const tipEl = document.getElementById("carry-tooltip");
    if (tipEl) {
      tipEl.classList.add("hidden");
      tipEl.classList.remove("is-entering");
    }
  }

  function populateCarryTooltip(tipEl, player) {
    clearNode(tipEl);
    tipEl.appendChild(el("p", "carry-tooltip-desc", CARRY_TOOLTIP_DESC));

    const playerCarry = getPlayerCarryScore(player);
    const validItems = Array.isArray(player && player.carry_breakdown)
      ? player.carry_breakdown.filter((cat) => cat && cat.score !== null && cat.score !== undefined)
      : [];

    if (playerCarry !== null && validItems.length > 0) {
      const grid = el("div", "carry-tooltip-grid");
      validItems.forEach((cat) => {
        const row = el("div", "carry-tooltip-row");
        row.appendChild(el("span", "carry-tooltip-label", cat.label));
        row.appendChild(el("span", `carry-tooltip-val ${carryScoreClass(cat.score)}`, Number(cat.score).toFixed(1)));
        grid.appendChild(row);
      });
      tipEl.appendChild(grid);
    }
  }

  function positionCarryTooltip(tipEl, triggerEl) {
    const rect = triggerEl.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return false;

    tipEl.classList.remove("hidden");
    const tipRect = tipEl.getBoundingClientRect();
    const vw = document.documentElement.clientWidth || window.innerWidth;
    const vh = document.documentElement.clientHeight || window.innerHeight;
    const margin = 12;
    const gap = 8;

    let top = rect.bottom + gap;
    if (top + tipRect.height > vh - margin) {
      top = rect.top - gap - tipRect.height;
    }
    top = clampNum(top, margin, Math.max(margin, vh - margin - tipRect.height));

    let left = rect.left + (rect.width - tipRect.width) / 2;
    left = clampNum(left, margin, Math.max(margin, vw - margin - tipRect.width));

    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
    return true;
  }

  function showCarryTooltip(player, triggerEl, mode, isMobile, skipAnimate) {
    clearCarryTooltipTimer();
    const tipEl = document.getElementById("carry-tooltip");
    if (!tipEl || !triggerEl || !triggerEl.isConnected) return;

    const ct = state.carryTooltip;
    if (ct.trigger && ct.trigger !== triggerEl) {
      ct.trigger.removeAttribute("aria-describedby");
    }

    populateCarryTooltip(tipEl, player);
    tipEl.classList.remove("is-entering");
    if (!positionCarryTooltip(tipEl, triggerEl)) {
      hideCarryTooltip();
      return;
    }

    if (!skipAnimate && !prefersReducedMotion()) {
      void tipEl.offsetWidth;
      tipEl.classList.add("is-entering");
    }

    triggerEl.setAttribute("aria-describedby", "carry-tooltip");
    ct.playerKey = player.key;
    ct.trigger = triggerEl;
    ct.isMobile = Boolean(isMobile);
    ct.mode = mode;
    ct.visible = true;
  }

  function buildCarryScoreTrigger(player, score, isLeader, isMobile) {
    const cls = `carry-trigger${isMobile ? " mobile-carry-wrap" : ""}${score === null ? " is-empty" : ""}`;
    const btn = el("button", cls);
    btn.type = "button";
    btn.setAttribute(
      "aria-label",
      score !== null ? `Carry Score ${Number(score).toFixed(1)} out of 10` : "Carry Score, no games yet"
    );
    if (score !== null) {
      btn.appendChild(buildCarryScoreNode(score, isLeader));
    }

    // The row stays on the page across refreshes, so always show the newest scores
    const shownPlayer = () => currentPlayer(player.key) || player;

    btn.addEventListener("pointerenter", (ev) => {
      if (ev.pointerType === "touch") return;
      const ct = state.carryTooltip;
      if (ct.visible && ct.trigger === btn) return;
      clearCarryTooltipTimer();
      ct.timer = setTimeout(() => {
        ct.timer = null;
        showCarryTooltip(shownPlayer(), btn, "hover", isMobile, false);
      }, 500);
    });

    btn.addEventListener("pointerleave", (ev) => {
      if (ev.pointerType === "touch") return;
      clearCarryTooltipTimer();
      const ct = state.carryTooltip;
      if (ct.visible && ct.trigger === btn && ct.mode !== "focus") {
        hideCarryTooltip();
      }
    });

    btn.addEventListener("pointerdown", () => {
      state.carryTooltip.pointerDownOnTrigger = true;
      setTimeout(() => {
        state.carryTooltip.pointerDownOnTrigger = false;
      }, 0);
    });

    btn.addEventListener("focus", () => {
      if (state.carryTooltip.pointerDownOnTrigger) return;
      showCarryTooltip(shownPlayer(), btn, "focus", isMobile, false);
    });

    btn.addEventListener("blur", () => {
      if (state.carryTooltip.trigger === btn) {
        hideCarryTooltip();
      } else {
        clearCarryTooltipTimer();
      }
    });

    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const ct = state.carryTooltip;
      if (ct.visible && ct.trigger === btn && ct.mode === "tap") {
        hideCarryTooltip();
      } else {
        showCarryTooltip(shownPlayer(), btn, "tap", isMobile, false);
      }
    });

    btn.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        hideCarryTooltip();
      } else if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        ev.stopPropagation();
        const ct = state.carryTooltip;
        if (ct.visible && ct.trigger === btn) {
          hideCarryTooltip();
        } else {
          showCarryTooltip(shownPlayer(), btn, "focus", isMobile, false);
        }
      }
    });

    return btn;
  }

  function buildLpValueNode(player, isLeader) {
    const wrap = el("span", "metric-inline");
    if (!player.current_rank) return wrap;
    appendSignedLpParts(wrap, player.net_lp, `lp-val ${lpClass(player.net_lp)}`);
    if (isLeader) {
      wrap.appendChild(createCrownSvg("LP climbed leader"));
    }
    return wrap;
  }

  function buildMatchScoreNode(g) {
    const stack = el("div", "match-score-stack");
    const hasScore = g.carry_score !== null && g.carry_score !== undefined;
    if (hasScore) {
      stack.appendChild(el("span", `match-score-val ${carryScoreClass(g.carry_score)}`, Number(g.carry_score).toFixed(1)));
      if (g.is_mvp) {
        stack.appendChild(el("span", "match-badge match-badge-mvp", "MVP"));
      } else if (g.is_ace) {
        stack.appendChild(el("span", "match-badge match-badge-ace", "ACE"));
      }
    } else {
      stack.appendChild(el("span", "match-muted", "—"));
    }
    return stack;
  }

  function sortPlayersForMode(playersList, mode) {
    const copy = playersList.slice();
    if (mode === "carry_score") {
      copy.sort((a, b) => {
        if (Boolean(a.eligible) !== Boolean(b.eligible)) return a.eligible ? -1 : 1;
        const sa = getPlayerCarryScore(a);
        const sb = getPlayerCarryScore(b);
        if ((sa !== null) !== (sb !== null)) return sa !== null ? -1 : 1;
        if (sa !== null && sb !== null && sa !== sb) return sb - sa;
        const mvpa = Number((a.stats && a.stats.mvp_count) || 0);
        const mvpb = Number((b.stats && b.stats.mvp_count) || 0);
        if (mvpa !== mvpb) return mvpb - mvpa;
        const ga = Number((a.stats && a.stats.games) || 0);
        const gb = Number((b.stats && b.stats.games) || 0);
        if (ga !== gb) return gb - ga;
        return String(a.riot_id || "").toLowerCase().localeCompare(String(b.riot_id || "").toLowerCase());
      });
    } else {
      copy.sort((a, b) => {
        if (Boolean(a.eligible) !== Boolean(b.eligible)) return a.eligible ? -1 : 1;
        const la = a.net_lp !== null && a.net_lp !== undefined ? Number(a.net_lp) : null;
        const lb = b.net_lp !== null && b.net_lp !== undefined ? Number(b.net_lp) : null;
        if ((la !== null) !== (lb !== null)) return la !== null ? -1 : 1;
        if (la !== null && lb !== null && la !== lb) return lb - la;
        const wra = Number((a.stats && a.stats.win_rate) || 0);
        const wrb = Number((b.stats && b.stats.win_rate) || 0);
        if (wra !== wrb) return wrb - wra;
        const ga = Number((a.stats && a.stats.games) || 0);
        const gb = Number((b.stats && b.stats.games) || 0);
        if (ga !== gb) return gb - ga;
        return String(a.riot_id || "").toLowerCase().localeCompare(String(b.riot_id || "").toLowerCase());
      });
    }
    return copy;
  }

  function computePlacesForSorted(sortedPlayers, mode) {
    const places = [];
    let prevSig = null;
    let prevPlace = null;
    sortedPlayers.forEach((p, idx) => {
      let place = null;
      if (p.eligible) {
        let sig = null;
        if (mode === "carry_score") {
          const cs = getPlayerCarryScore(p);
          if (cs !== null) {
            sig = `${cs}|${Number((p.stats && p.stats.mvp_count) || 0)}|${Number((p.stats && p.stats.games) || 0)}`;
          }
        } else {
          const lp = p.net_lp !== null && p.net_lp !== undefined ? Number(p.net_lp) : "none";
          sig = `${lp}|${Number((p.stats && p.stats.win_rate) || 0)}|${Number((p.stats && p.stats.games) || 0)}`;
        }
        if (sig !== null) {
          if (sig === prevSig && prevPlace !== null) {
            place = prevPlace;
          } else {
            place = idx + 1;
            prevSig = sig;
            prevPlace = place;
          }
        }
      }
      places.push(place);
    });
    return places;
  }

  function getWinnerKeys(playersList) {
    const lpSorted = sortPlayersForMode(playersList, "lp_race");
    const lpPlaces = computePlacesForSorted(lpSorted, "lp_race");
    const lpLeaderKeys = new Set();
    lpSorted.forEach((p, idx) => {
      if (lpPlaces[idx] === 1 && p.net_lp !== null && p.net_lp !== undefined) {
        lpLeaderKeys.add(p.key);
      }
    });

    const csSorted = sortPlayersForMode(playersList, "carry_score");
    const csPlaces = computePlacesForSorted(csSorted, "carry_score");
    const carryLeaderKeys = new Set();
    csSorted.forEach((p, idx) => {
      if (csPlaces[idx] === 1 && getPlayerCarryScore(p) !== null) {
        carryLeaderKeys.add(p.key);
      }
    });

    return { lpLeaderKeys, carryLeaderKeys };
  }

  // Columns are hidden on narrower screens, so the open row must span only the visible ones.
  function visibleColumnCount() {
    const heads = Array.from(document.querySelectorAll(".lb-table thead th"));
    return heads.filter((th) => getComputedStyle(th).display !== "none").length || 13;
  }

  // data.json only carries each player's newest 10 games. games.json has all of them and is
  // fetched when someone asks for more. One request is shared until newer scores arrive.
  const gamesCache = { file: null, request: null, retry: false };

  function loadGamesFile() {
    const stamp = (state.payload && state.payload.last_updated) || "";
    if (gamesCache.request && gamesCache.request.stamp === stamp) return gamesCache.request.promise;
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), 15000) : null;
    // A retry needs its own address, so a bad or outdated copy is not handed out again
    const url = `./games.json?t=${encodeURIComponent(stamp)}${gamesCache.retry ? `&r=${Date.now()}` : ""}`;
    const request = { stamp, promise: null };
    gamesCache.request = request;
    request.promise = fetch(url, { signal: ctrl ? ctrl.signal : undefined })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((json) => {
        if (!json || !json.players) throw new Error("Invalid data");
        // Requests can finish out of order: never swap a newer file for an older one
        const haveMs = Date.parse((gamesCache.file && gamesCache.file.last_updated) || "");
        if (!(Date.parse(json.last_updated || "") < haveMs)) gamesCache.file = json;
      })
      .catch((err) => {
        forgetGamesRequest(request);
        throw err;
      })
      .finally(() => { if (timer) clearTimeout(timer); });
    return request.promise;
  }

  function forgetGamesRequest(request) {
    if (gamesCache.request === request) gamesCache.request = null;
    gamesCache.retry = true;
  }

  // Every race game of a player, or null while the older ones are not loaded. The lists are
  // joined at the oldest game data.json has, so two files from different updates can never
  // repeat or skip a game. The total must match too.
  function getAllGames(player) {
    const recent = player.recent_games || [];
    const total = Number(player.recent_games_total || 0);
    if (total <= recent.length) return recent;
    const list = gamesCache.file && gamesCache.file.players[player.key];
    if (!Array.isArray(list) || recent.length === 0) return null;
    const lastId = recent[recent.length - 1].match_id;
    const at = list.findIndex((g) => g.match_id === lastId);
    if (at < 0) return null;
    const all = recent.concat(list.slice(at + 1));
    return all.length === total ? all : null;
  }

  function buildMatchTime(g, nowMs) {
    const node = el("span", "match-time", formatTimeAgo(g.game_start_ms, nowMs));
    node.gameStartMs = g.game_start_ms;
    return node;
  }

  // Kept match lists show "5 minutes ago", so bring those texts up to date before showing them
  function refreshMatchTimes(entry) {
    const nowMs = getReferenceNowMs(state.payload);
    entry.body.querySelectorAll(".match-time").forEach((node) => {
      if (node.gameStartMs !== undefined) setText(node, formatTimeAgo(node.gameStartMs, nowMs));
    });
  }

  function buildExpandedRow(player, colCount, payload, startOpen) {
    const tr = el("tr", "expanded-row");
    tr.dataset.playerKey = player.key;
    const td = el("td");
    td.colSpan = colCount;

    const collapse = el("div", `expanded-collapse${startOpen ? " is-open" : ""}`);
    if (startOpen) collapse.style.height = "auto";
    const inner = el("div", "expanded-inner");
    const body = el("div", "expanded-body");
    const nowMs = getReferenceNowMs(payload);
    const isPhone = window.innerWidth <= 768;
    const recentGames = player.recent_games || [];

    // Scrollable match list
    if (recentGames.length === 0) {
      body.appendChild(el("div", "match-muted", "No games played yet"));
    } else {
      const scroll = el("div", "match-scroll");
      const renderGame = (g) => {
        const row = el("div", `match-row${g.win ? "" : " is-loss"}`);
        const outcomeWord = g.win ? "Win" : "Loss";
        const wlBar = el("span", "match-wl-bar");
        wlBar.title = outcomeWord;
        wlBar.setAttribute("aria-hidden", "true");
        row.appendChild(wlBar);
        row.appendChild(el("span", "sr-only", outcomeWord));
        const cName = g.ddragon_champion || g.champion || "Unknown";
        const kdaVal = (Number(g.kills) + Number(g.assists)) / Math.max(1, Number(g.deaths));
        const kpVal = g.team_kills > 0 ? (Number(g.kills) + Number(g.assists)) / Number(g.team_kills) : 0;

        if (isPhone) {
          const line1 = el("div", "match-line1");
          const l1Left = el("div", "match-line1-left");
          const ourPhoneChamp = createAvatarImg(championIconUrl(cName), cName, cName.slice(0, 1).toUpperCase(), "match-champ-icon", 28, { type: "champion", id: cName });
          l1Left.appendChild(wrapChampWithRoleBadge(ourPhoneChamp, g.team_position));
          if (g.opponent && g.opponent.champion) {
            l1Left.appendChild(el("span", "match-vs", "vs"));
            const oName = g.opponent.ddragon_champion || g.opponent.champion;
            l1Left.appendChild(
              wrapChampWithRoleBadge(
                createAvatarImg(championIconUrl(oName), oName, oName.slice(0, 1).toUpperCase(), "match-champ-icon", 28, { type: "champion", id: oName }),
                g.team_position
              )
            );
          }
          line1.appendChild(l1Left);

          const kdaStack = el("div", "match-kda-stack");
          kdaStack.appendChild(el("span", "match-kda-raw", `${g.kills} / ${g.deaths} / ${g.assists}`));
          kdaStack.appendChild(el("span", "match-kda-sub", `${kdaVal.toFixed(1)} KDA`));
          line1.appendChild(kdaStack);
          line1.appendChild(buildMatchScoreNode(g));
          line1.appendChild(buildLpCellNode(g, player));

          const line2 = el("div", "match-line2");
          line2.appendChild(buildItemsBlock(g.items, g.role_bound_item));
          line2.appendChild(buildPerformanceNode(g.performance, true));
          const timeStack = el("div", "match-time-stack");
          timeStack.appendChild(buildMatchTime(g, nowMs));
          timeStack.appendChild(el("span", "match-dur", formatDuration(g.game_duration)));
          line2.appendChild(timeStack);

          row.appendChild(line1);
          row.appendChild(line2);
        } else {
          row.appendChild(buildMatchTime(g, nowMs));
          row.appendChild(el("span", "match-dur", formatDuration(g.game_duration)));
          row.appendChild(buildItemsBlock(g.items, g.role_bound_item, "match-our-build"));
          row.appendChild(buildLoadoutSide(cName, g.summoner_spells, g.keystone_rune, g.secondary_style, false, g.team_position));
          row.appendChild(el("span", "match-vs", g.opponent ? "vs" : ""));
          if (g.opponent && g.opponent.champion) {
            const oName = g.opponent.ddragon_champion || g.opponent.champion;
            row.appendChild(
              buildLoadoutSide(oName, g.opponent.summoner_spells, g.opponent.keystone_rune, g.opponent.secondary_style, true, g.team_position)
            );
            row.appendChild(buildItemsBlock(g.opponent.items, g.opponent.role_bound_item, "match-opp-build"));
          } else {
            row.appendChild(el("span", "match-muted", ""));
            row.appendChild(el("span", "match-opp-build", ""));
          }

          const kdaStack = el("div", "match-kda-stack");
          kdaStack.appendChild(el("span", "match-kda-raw", `${g.kills} / ${g.deaths} / ${g.assists}`));
          kdaStack.appendChild(el("span", "match-kda-sub", `${kdaVal.toFixed(1)} KDA · ${formatPct(kpVal)} KP`));
          row.appendChild(kdaStack);

          row.appendChild(buildMatchScoreNode(g));
          row.appendChild(buildPerformanceNode(g.performance, false));
          row.appendChild(buildLpCellNode(g, player));
        }

        scroll.appendChild(row);
      };

      // Show 10 games at a time; "Show more" adds 10 more. The count is remembered per
      // player so an auto-refresh or re-open keeps what was already opened.
      const PAGE = 10;
      if (!state.gamesShown) state.gamesShown = new Map();
      const isSplit = Number(player.recent_games_total || 0) > recentGames.length;
      const total = isSplit ? Number(player.recent_games_total) : recentGames.length;
      const wanted = Math.min(total, Math.max(PAGE, state.gamesShown.get(player.key) || PAGE));
      let games = getAllGames(player) || recentGames;
      let gamesFrom = gamesCache.file;
      let shown = Math.min(games.length, wanted);
      games.slice(0, shown).forEach(renderGame);
      body.appendChild(scroll);

      if (total > shown) {
        const moreBtn = el("button", "match-more-btn");
        moreBtn.type = "button";
        const setLabel = () => {
          const left = total - shown;
          moreBtn.textContent = `Show more (${left} ${left === 1 ? "game" : "games"} left)`;
        };
        setLabel();
        const showUpTo = (count) => {
          games.slice(shown, count).forEach(renderGame);
          shown = Math.max(shown, Math.min(games.length, count));
          if (shown >= total) {
            moreBtn.remove();
          } else {
            setLabel();
          }
        };
        let loading = false;
        const loadAndShowUpTo = (count) => {
          loading = true;
          moreBtn.setAttribute("aria-busy", "true");
          const pending = loadGamesFile();
          const request = gamesCache.request;
          pending.catch(() => {}).then(() => {
            loading = false;
            moreBtn.removeAttribute("aria-busy");
            const all = getAllGames(player);
            if (!all) {
              // Still not complete: the button stays, and the next press asks again
              forgetGamesRequest(request);
              return;
            }
            if (gamesCache.file !== gamesFrom && shown > recentGames.length) {
              // Older rows came from the previous file: draw them again with the new details
              while (scroll.children.length > recentGames.length) scroll.lastChild.remove();
              shown = recentGames.length;
            }
            games = all;
            gamesFrom = gamesCache.file;
            showUpTo(count);
            const entry = state.expandedCache.get(player.key);
            if (entry && entry.body === body) entry.measuredHeight = null;
          });
        };
        moreBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (loading) return;
          const count = Math.min(total, shown + PAGE);
          // Saved right away, so a refresh in the middle of loading still opens this many
          state.gamesShown.set(player.key, count);
          if (isSplit) {
            loadAndShowUpTo(count);
          } else {
            showUpTo(count);
          }
        });
        if (isSplit) {
          // Start loading as soon as the button is pointed at or touched, so the press feels instant
          const prefetch = () => { loadGamesFile().catch(() => {}); };
          moreBtn.addEventListener("pointerenter", prefetch);
          moreBtn.addEventListener("touchstart", prefetch, { passive: true });
          // An earlier press opened more than data.json has, and the older games are not here yet
          if (wanted > shown) loadAndShowUpTo(wanted);
        }
        body.appendChild(moreBtn);
      }
    }

    inner.appendChild(body);
    collapse.appendChild(inner);
    td.appendChild(collapse);
    tr.appendChild(td);
    return { tr, td, collapse, inner, body, colCount, measuredHeight: null };
  }

  function clearExpandedCache() {
    if (state.idleHandle !== null) {
      if (state.idleUsesRic && typeof window.cancelIdleCallback === "function") {
        window.cancelIdleCallback(state.idleHandle);
      } else {
        clearTimeout(state.idleHandle);
      }
      state.idleHandle = null;
    }
    state.expandedCache.clear();
    state.preloadedIconKeys.clear();
  }

  // After a refresh, keep the match lists of players whose data did not change
  function keepUnchangedDetails(prevPayload, nextPayload) {
    const openKey = state.expandedKey;
    const openEntry = openKey ? state.expandedCache.get(openKey) : null;
    const nextByKey = new Map(nextPayload.players.map((p) => [p.key, p]));
    ((prevPayload && prevPayload.players) || []).forEach((prev) => {
      const next = nextByKey.get(prev.key);
      if (next && sameData({ ...prev, in_game: null }, { ...next, in_game: null })) return;
      state.expandedCache.delete(prev.key);
      state.preloadedIconKeys.delete(prev.key);
    });
    if (!openEntry || !nextByKey.has(openKey)) return;

    refreshMatchTimes(openEntry);
    if (state.expandedCache.has(openKey)) return;
    // The open list changed: rebuild it, but move over the games that look the same
    const entry = getOrBuildExpandedEntry(nextByKey.get(openKey), state.visibleCols, true);
    const oldRows = Array.from(openEntry.body.querySelectorAll(".match-row"));
    let from = 0;
    entry.body.querySelectorAll(".match-row").forEach((row) => {
      const at = oldRows.findIndex((old, i) => i >= from && old.isEqualNode(row));
      if (at === -1) return;
      row.replaceWith(oldRows[at]);
      from = at + 1;
    });
  }

  function getOrBuildExpandedEntry(player, colCount, startOpen) {
    const existing = state.expandedCache.get(player.key);
    if (existing) {
      if (existing.colCount !== colCount) {
        existing.td.colSpan = colCount;
        existing.colCount = colCount;
        existing.measuredHeight = null;
      }
      return existing;
    }
    const entry = buildExpandedRow(player, colCount, state.payload, Boolean(startOpen));
    state.expandedCache.set(player.key, entry);
    return entry;
  }

  function scheduleDetailsPrebuild(payload) {
    if (state.idleHandle !== null) {
      if (state.idleUsesRic && typeof window.cancelIdleCallback === "function") {
        window.cancelIdleCallback(state.idleHandle);
      } else {
        clearTimeout(state.idleHandle);
      }
      state.idleHandle = null;
    }
    if (!payload || !Array.isArray(payload.players)) return;
    const queue = payload.players.filter((p) => !state.expandedCache.has(p.key));
    if (queue.length === 0) return;

    const runStep = () => {
      state.idleHandle = null;
      if (state.payload !== payload) return;
      while (queue.length > 0) {
        const nextPlayer = queue.shift();
        if (!state.expandedCache.has(nextPlayer.key)) {
          getOrBuildExpandedEntry(nextPlayer, state.visibleCols, false);
          break;
        }
      }
      if (queue.length > 0) queueNext();
    };

    const queueNext = () => {
      if (typeof window.requestIdleCallback === "function") {
        state.idleUsesRic = true;
        state.idleHandle = window.requestIdleCallback(runStep, { timeout: 1000 });
      } else {
        state.idleUsesRic = false;
        state.idleHandle = setTimeout(runStep, 20);
      }
    };
    queueNext();
  }

  function preloadUrl(url) {
    if (!url || state.preloadedUrls.has(url)) return;
    state.preloadedUrls.add(url);
    const img = new Image();
    img.decoding = "async";
    img.src = url;
  }

  function preloadPlayerDetailsIcons(player) {
    if (!player || state.preloadedIconKeys.has(player.key)) return;
    state.preloadedIconKeys.add(player.key);
    // Only what opening the row shows: the first page of games, and the shorter phone layout
    const isPhone = window.innerWidth <= 768;
    const preloadItems = (side) => {
      (side.items || []).concat(side.role_bound_item).forEach((id) => preloadUrl(itemIconUrl(id)));
    };
    const preloadSpellsAndRunes = (side) => {
      (side.summoner_spells || []).forEach((id) => preloadUrl(spellIconUrl(id)));
      preloadUrl(runeIconUrl(side.keystone_rune));
      preloadUrl(runeIconUrl(side.secondary_style));
    };
    (player.recent_games || []).slice(0, 10).forEach((g) => {
      preloadUrl(championIconUrl(g.ddragon_champion || g.champion));
      preloadItems(g);
      if (!isPhone) preloadSpellsAndRunes(g);
      if (!g.opponent) return;
      preloadUrl(championIconUrl(g.opponent.ddragon_champion || g.opponent.champion));
      if (!isPhone) {
        preloadItems(g.opponent);
        preloadSpellsAndRunes(g.opponent);
      }
    });
  }

  function cleanupExpandedAnimations() {
    state.closingRows.forEach((entry) => {
      if (entry.rafId) cancelAnimationFrame(entry.rafId);
      clearTimeout(entry.timer);
      if (entry.collapse && entry.onEnd) {
        entry.collapse.removeEventListener("transitionend", entry.onEnd);
      }
    });
    state.closingRows.clear();
    if (state.openingJob) {
      if (state.openingJob.rafId) cancelAnimationFrame(state.openingJob.rafId);
      clearTimeout(state.openingJob.timer);
      if (state.openingJob.collapse && state.openingJob.onEnd) {
        state.openingJob.collapse.removeEventListener("transitionend", state.openingJob.onEnd);
      }
      state.openingJob = null;
    }
  }

  function findRowByKey(tbody, className, key) {
    if (className === "lb-row" && state.rowMap.has(key)) {
      return state.rowMap.get(key);
    }
    const children = tbody.children;
    for (let i = 0; i < children.length; i++) {
      const node = children[i];
      if (node.classList.contains(className) && node.dataset.playerKey === key) {
        return node;
      }
    }
    return null;
  }

  // Tells the outline how far up it must reach to wrap the player row above the details
  function syncOutlineHeights() {
    document.querySelectorAll(".expanded-row").forEach((row) => {
      const above = row.previousElementSibling;
      if (!above) return;
      const rowH = `${above.getBoundingClientRect().height}px`;
      if (row.style.getPropertyValue("--row-h") !== rowH) row.style.setProperty("--row-h", rowH);
    });
  }

  function pruneOrphanExpandedRows(tbody) {
    Array.from(tbody.querySelectorAll(".expanded-row")).forEach((row) => {
      const k = row.dataset.playerKey;
      if (k !== state.expandedKey && !state.closingRows.has(k)) {
        row.remove();
      }
    });
  }

  function setExpanded(nextKey, options) {
    const key = nextKey || null;
    const scrollAfterOpen = Boolean(options && options.scrollAfterOpen);
    const tbody = document.getElementById("leaderboard-body");
    if (!tbody || !state.payload) return;
    hideCarryTooltip();

    if (key === state.expandedKey) {
      if (key !== null && scrollAfterOpen) {
        const existingRow = findRowByKey(tbody, "lb-row", key);
        if (existingRow) {
          existingRow.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "center" });
        }
      }
      return;
    }

    if (state.openingJob) {
      if (state.openingJob.rafId) cancelAnimationFrame(state.openingJob.rafId);
      clearTimeout(state.openingJob.timer);
      if (state.openingJob.collapse) {
        if (state.openingJob.onEnd) {
          state.openingJob.collapse.removeEventListener("transitionend", state.openingJob.onEnd);
        }
        state.openingJob.collapse.style.willChange = "";
        state.openingJob.collapse.classList.remove("is-opening");
      }
      if (state.openingJob.body) {
        state.openingJob.body.style.willChange = "";
      }
      state.openingJob = null;
    }

    const prevKey = state.expandedKey;
    const reduced = prefersReducedMotion();

    // READ PHASE: measure heights before any DOM writes
    const prevLbRow = prevKey !== null ? findRowByKey(tbody, "lb-row", prevKey) : null;
    const prevDetails = prevKey !== null ? findRowByKey(tbody, "expanded-row", prevKey) : null;
    const prevCollapse = prevDetails ? prevDetails.querySelector(".expanded-collapse") : null;
    const prevBody = prevDetails ? prevDetails.querySelector(".expanded-body") : null;
    const prevCurH = (!reduced && prevCollapse) ? prevCollapse.getBoundingClientRect().height : 0;

    const nextLbRow = key !== null ? findRowByKey(tbody, "lb-row", key) : null;
    const nextPlayer = key !== null ? (state.payload.players || []).find((p) => p.key === key) : null;
    const nextRowH = nextLbRow ? nextLbRow.getBoundingClientRect().height : 70;

    // WRITE PHASE: close previous
    if (prevKey !== null) {
      if (prevLbRow) {
        prevLbRow.classList.remove("is-expanded");
        prevLbRow.setAttribute("aria-expanded", "false");
      }
      if (reduced || !prevDetails || !prevCollapse || prevCurH <= 0) {
        if (prevLbRow) prevLbRow.classList.remove("is-closing");
        if (prevCollapse) {
          prevCollapse.style.willChange = "";
          prevCollapse.style.height = "0px";
          prevCollapse.classList.remove("is-open", "is-opening");
        }
        if (prevBody) prevBody.style.willChange = "";
        if (prevDetails && prevDetails.parentNode) prevDetails.remove();
        state.closingRows.delete(prevKey);
      } else {
        const existingClose = state.closingRows.get(prevKey);
        if (existingClose) {
          if (existingClose.rafId) cancelAnimationFrame(existingClose.rafId);
          clearTimeout(existingClose.timer);
          if (existingClose.collapse && existingClose.onEnd) {
            existingClose.collapse.removeEventListener("transitionend", existingClose.onEnd);
          }
          state.closingRows.delete(prevKey);
        }
        if (prevLbRow) prevLbRow.classList.add("is-closing");
        prevCollapse.classList.remove("is-opening");
        prevCollapse.style.willChange = "height";
        if (prevBody) prevBody.style.willChange = "opacity, transform";
        prevCollapse.style.height = `${prevCurH.toFixed(1)}px`;

        let done = false;
        const finalizeClose = () => {
          if (done) return;
          done = true;
          if (closeEntry.rafId) cancelAnimationFrame(closeEntry.rafId);
          clearTimeout(closeEntry.timer);
          prevCollapse.removeEventListener("transitionend", onCloseEnd);
          prevCollapse.style.willChange = "";
          if (prevBody) prevBody.style.willChange = "";
          if (prevLbRow) prevLbRow.classList.remove("is-closing");
          if (prevDetails.parentNode) prevDetails.remove();
          if (state.closingRows.get(prevKey) === closeEntry) {
            state.closingRows.delete(prevKey);
          }
          pruneOrphanExpandedRows(tbody);
          flushPendingRefresh();
        };
        const onCloseEnd = (ev) => {
          if (ev.target === prevCollapse && ev.propertyName === "height") {
            finalizeClose();
          }
        };
        const closeEntry = {
          detailsTr: prevDetails,
          collapse: prevCollapse,
          body: prevBody,
          onEnd: onCloseEnd,
          rafId: 0,
          timer: setTimeout(finalizeClose, 180),
        };
        state.closingRows.set(prevKey, closeEntry);
        prevCollapse.addEventListener("transitionend", onCloseEnd);
        closeEntry.rafId = requestAnimationFrame(() => {
          closeEntry.rafId = 0;
          if (done) return;
          prevCollapse.classList.remove("is-open");
          prevCollapse.style.height = "0px";
        });
      }
    }

    // WRITE PHASE: open next
    if (key !== null) {
      if (!nextLbRow || !nextPlayer) {
        state.expandedKey = null;
        pruneOrphanExpandedRows(tbody);
        return;
      }

      state.expandedKey = key;
      const entry = getOrBuildExpandedEntry(nextPlayer, state.visibleCols, reduced);
      refreshMatchTimes(entry);
      const detailsTr = entry.tr;
      const collapse = entry.collapse;
      const body = entry.body;

      const reversingEntry = state.closingRows.get(key);
      if (reversingEntry) {
        if (reversingEntry.rafId) cancelAnimationFrame(reversingEntry.rafId);
        clearTimeout(reversingEntry.timer);
        if (reversingEntry.collapse && reversingEntry.onEnd) {
          reversingEntry.collapse.removeEventListener("transitionend", reversingEntry.onEnd);
        }
        state.closingRows.delete(key);
        nextLbRow.classList.remove("is-closing");
      } else {
        const staleDetails = findRowByKey(tbody, "expanded-row", key);
        if (staleDetails && staleDetails !== detailsTr) staleDetails.remove();
        if (!reduced) {
          collapse.classList.remove("is-open", "is-opening");
          collapse.style.height = "0px";
        }
        if (detailsTr.previousElementSibling !== nextLbRow) {
          nextLbRow.insertAdjacentElement("afterend", detailsTr);
        }
      }

      detailsTr.style.setProperty("--row-h", `${nextRowH}px`);

      if (reduced) {
        collapse.style.willChange = "";
        body.style.willChange = "";
        collapse.classList.remove("is-opening");
        collapse.classList.add("is-open");
        collapse.style.height = "auto";
        nextLbRow.setAttribute("aria-expanded", "true");
        nextLbRow.classList.add("is-expanded");
        if (scrollAfterOpen) {
          nextLbRow.scrollIntoView({ behavior: "auto", block: "center" });
        }
        return;
      }

      const targetH = entry.measuredHeight || entry.inner.offsetHeight;
      entry.measuredHeight = targetH;

      collapse.style.willChange = "height";
      body.style.willChange = "opacity, transform";

      const applyOpenState = () => {
        nextLbRow.setAttribute("aria-expanded", "true");
        nextLbRow.classList.add("is-expanded");
        collapse.classList.add("is-open");
      };
      let finishedOpen = false;
      const finalizeOpen = () => {
        if (finishedOpen) return;
        finishedOpen = true;
        // If no frame was drawn in time, the open state was never applied, so apply it now
        if (openJob.rafId) cancelAnimationFrame(openJob.rafId);
        if (state.expandedKey === key) applyOpenState();
        clearTimeout(openJob.timer);
        collapse.removeEventListener("transitionend", onOpenEnd);
        collapse.style.willChange = "";
        body.style.willChange = "";
        collapse.classList.remove("is-opening");
        if (state.expandedKey === key) {
          collapse.style.height = "auto";
          if (scrollAfterOpen) {
            nextLbRow.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        }
        if (state.openingJob === openJob) state.openingJob = null;
        flushPendingRefresh();
      };
      const onOpenEnd = (ev) => {
        if (ev.target === collapse && ev.propertyName === "height") {
          finalizeOpen();
        }
      };
      const openJob = {
        collapse,
        body,
        onEnd: onOpenEnd,
        rafId: 0,
        timer: setTimeout(finalizeOpen, 230),
      };
      state.openingJob = openJob;
      collapse.addEventListener("transitionend", onOpenEnd);
      openJob.rafId = requestAnimationFrame(() => {
        openJob.rafId = 0;
        if (finishedOpen || state.expandedKey !== key) return;
        collapse.classList.add("is-opening");
        applyOpenState();
        collapse.style.height = `${targetH}px`;
      });
    } else {
      state.expandedKey = null;
      if (reduced) pruneOrphanExpandedRows(tbody);
    }
  }

  // True ties share a place, and the top 3 get a soft glow
  function setRowPlace(tr, placeNum) {
    const text = placeNum ? String(placeNum) : "";
    const topClass = placeNum && placeNum <= 3 ? `place-${placeNum}` : "";
    [
      [tr.firstChild, "place-badge"],
      [tr.querySelector(".mobile-line1-left"), "mobile-place"],
    ].forEach(([box, className]) => {
      const old = box.querySelector(`.${className}`);
      if ((old ? old.textContent : "") === text) return;
      if (old) old.remove();
      if (text) box.insertBefore(el("span", `${className} ${topClass}`, text), box.firstChild);
    });
  }

  function renderLeaderboard(payload) {
    hideCarryTooltip();
    cleanupExpandedAnimations();
    const tbody = document.getElementById("leaderboard-body");

    const isCarrySort = state.sortMode === "carry_score";
    const thLp = document.getElementById("th-lp");
    const thCarry = document.getElementById("th-carry");
    if (thLp) thLp.setAttribute("aria-sort", isCarrySort ? "none" : "descending");
    if (thCarry) thCarry.setAttribute("aria-sort", isCarrySort ? "descending" : "none");
    document.querySelectorAll("[data-sort-mode]").forEach((btn) => {
      const active = btn.dataset.sortMode === state.sortMode;
      btn.classList.toggle("active", active);
      if (btn.hasAttribute("aria-pressed")) {
        btn.setAttribute("aria-pressed", String(active));
      }
    });

    const playersList = payload.players || [];
    const sortedPlayers = sortPlayersForMode(playersList, state.sortMode);
    const places = computePlacesForSorted(sortedPlayers, state.sortMode);
    const { lpLeaderKeys, carryLeaderKeys } = getWinnerKeys(playersList);
    const anyQualified = playersList.some((p) => p.eligible);
    const isFinalLocked = payload.phase === "finished" || Boolean(payload.frozen);
    const maxGames = Math.max(1, ...playersList.map((p) => Number(p.stats.games || 0)));
    const minGames = Number((payload.tournament && payload.tournament.min_games) || 3);
    const colCount = state.visibleCols;
    const nowMs = getReferenceNowMs(payload);

    // Handlers use only the key, because a row stays on the page when newer data arrives
    const buildRow = (p) => {
      const tr = el("tr");
      tr.dataset.playerKey = p.key;
      tr.tabIndex = 0;

      const toggleExpand = () => {
        setExpanded(state.expandedKey === p.key ? null : p.key);
      };
      tr.addEventListener("click", toggleExpand);
      tr.addEventListener("keydown", (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest("a, button")) return;
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          toggleExpand();
        }
      });
      tr.addEventListener("mouseenter", () => {
        setHoveredPlayer(p.key);
        if (!state.preloadedIconKeys.has(p.key)) {
          setTimeout(() => preloadPlayerDetailsIcons(currentPlayer(p.key)), 0);
        }
      });
      tr.addEventListener("mouseleave", () => {
        if (state.hoveredKey === p.key) setHoveredPlayer(null);
      });

      const isLpLeader = lpLeaderKeys.has(p.key);
      const isCarryLeader = carryLeaderKeys.has(p.key);
      const carryScore = getPlayerCarryScore(p);

      // 1. Place (filled in by setRowPlace, since it changes with the sort)
      tr.appendChild(el("td", "cell-place"));

      // 2. Player (+ optional links + mobile 2-line layout with both LP climbed and Carry Score)
      const tdPlayer = el("td", "cell-player");
      const [gameName, tagPart] = splitRiotId(p.riot_id);
      const avatar = createAvatarImg(
        profileIconUrl(p.profile_icon_id),
        `${p.riot_id} profile icon`,
        gameName.slice(0, 1).toUpperCase(),
        "avatar-circle",
        34,
        { type: "profile", id: p.profile_icon_id }
      );
      const avatarWrap = el("span", "avatar-wrap");
      avatarWrap.appendChild(avatar);
      const live = getLiveInGame(p, payload, nowMs);
      if (live) {
        avatarWrap.appendChild(el("span", "avatar-live-dot"));
      }
      const mainRoleBadgeIcon = createRoleIcon(p.stats && p.stats.main_role, "avatar-role-icon", 12);
      if (mainRoleBadgeIcon) {
        const avatarBadge = el("span", "avatar-role-badge");
        avatarBadge.appendChild(mainRoleBadgeIcon);
        avatarWrap.appendChild(avatarBadge);
      }

      const pText = el("div", "player-text");
      const nameLine = el("div", "player-name-line");
      nameLine.appendChild(el("span", "player-game-name", gameName));
      if (tagPart) nameLine.appendChild(el("span", "player-tag", tagPart));
      const linksNode = buildPlayerLinksNode(p);
      if (linksNode) nameLine.appendChild(linksNode);
      pText.appendChild(nameLine);

      const metaLine = el("div", "player-meta-line");
      const opggNode = buildOpggLinkNode(p);
      if (opggNode) metaLine.appendChild(opggNode);
      if (live) {
        const liveSpan = el("span", "player-live-text", "In game");
        liveSpan.title = live.tooltip;
        metaLine.appendChild(liveSpan);
      }
      const notes = [];
      if (!live && !p.eligible) notes.push(p.eligibility_progress);
      if (p.update_error) notes.push("Couldn't update");
      if (notes.length > 0) metaLine.appendChild(el("span", "player-subnote-text", notes.join(", ")));
      if (metaLine.childNodes.length > 0) pText.appendChild(metaLine);

      const pWrap = el("div", "player-wrap");
      pWrap.appendChild(avatarWrap);
      pWrap.appendChild(pText);

      const mobileLine1 = el("div", "mobile-line1");
      const mobileLeft = el("div", "mobile-line1-left");
      mobileLeft.appendChild(pWrap);
      mobileLine1.appendChild(mobileLeft);

      const mobileLp = buildLpValueNode(p, isLpLeader);
      mobileLp.classList.add("mobile-only-val");
      mobileLine1.appendChild(mobileLp);
      tdPlayer.appendChild(mobileLine1);

      const mobileLine2 = el("div", "mobile-subline");
      const mRankWrap = el("div", "mobile-rank-wrap");
      if (p.current_rank) {
        const crest = createRankCrest(p.current_rank.tier, "rank-crest", 18);
        if (crest) mRankWrap.appendChild(crest);
        if (isFinalLocked) mRankWrap.appendChild(createLockSvg());
        appendRankDisplayParts(mRankWrap, p.current_rank.display, tierClassName(p.current_rank.tier));
      } else {
        mRankWrap.appendChild(el("span", "rank-sub", "Unranked"));
      }
      mobileLine2.appendChild(mRankWrap);

      const mRight = el("div", "mobile-line2-right");
      mRight.appendChild(
        el(
          "span",
          p.stats.games > 0 ? "mobile-wl-text" : "mobile-wl-text no-games-text",
          p.stats.games > 0 ? `${p.stats.wins}W ${p.stats.losses}L (${formatPct(p.stats.win_rate)})` : "No games yet"
        )
      );
      if (carryScore !== null) {
        mRight.appendChild(buildCarryScoreTrigger(p, carryScore, isCarryLeader, true));
      }
      mobileLine2.appendChild(mRight);
      tdPlayer.appendChild(mobileLine2);
      tr.appendChild(tdPlayer);

      // 3. Rank
      const tdRank = el("td", "cell-rank");
      const rankWrap = el("div", "rank-cell");
      if (p.current_rank) {
        const crest = createRankCrest(p.current_rank.tier, "rank-crest", 24);
        if (crest) rankWrap.appendChild(crest);
        const rText = el("div");
        const rMain = el("div", `rank-main ${tierClassName(p.current_rank.tier)}`);
        if (isFinalLocked) rMain.appendChild(createLockSvg());
        appendRankDisplayParts(rMain, p.current_rank.display, "");
        rText.appendChild(rMain);
        const subText =
          p.start_rank && p.start_rank.display !== p.current_rank.display
            ? `from ${p.start_rank.display}`
            : (p.stats.games > 0 && p.start_rank ? `from ${p.start_rank.display}` : "Starting rank");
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

      // 4. LP climbed
      const tdLp = el("td", "cell-lp");
      tdLp.appendChild(buildLpValueNode(p, isLpLeader));
      tr.appendChild(tdLp);

      // 5. Carry Score
      const tdCarry = el("td", "cell-carry");
      tdCarry.appendChild(buildCarryScoreTrigger(p, carryScore, isCarryLeader, false));
      tr.appendChild(tdCarry);

      // 6..13. Remaining columns (or quiet "No games yet" across all 8)
      if (p.stats.games === 0) {
        const tdQuiet = el("td", "cell-no-games", "No games yet");
        tdQuiet.colSpan = Math.max(1, colCount - 5);
        tr.appendChild(tdQuiet);
      } else {
        // 5. Trend
        const tdTrend = el("td", "cell-trend");
        tdTrend.appendChild(buildSparkline(p));
        tr.appendChild(tdTrend);

        // 6. W / L Total
        const tdWl = el("td", "cell-wl");
        const wlTop = el("div", "wl-top");
        const wlLeft = el("span", "wl-left");
        wlLeft.appendChild(el("span", "wl-w", `${p.stats.wins}W`));
        wlLeft.appendChild(el("span", "wl-dash", "-"));
        wlLeft.appendChild(el("span", "wl-l", `${p.stats.losses}L`));
        wlLeft.appendChild(el("span", "wl-wr", formatPct(p.stats.win_rate)));
        wlTop.appendChild(wlLeft);
        const totalSpan = el("span", "wl-total");
        totalSpan.appendChild(el("span", "wl-count-gold", String(p.stats.games)));
        if (p.stats.games < minGames) {
          totalSpan.appendChild(el("span", "wl-count-denom", `/${minGames}`));
        }
        wlTop.appendChild(totalSpan);
        tdWl.appendChild(wlTop);

        const track = el("div", "wl-track");
        const fillWrap = el("div", "wl-fill-wrap");
        const progressPct = Math.max(4, Math.min(100, (p.stats.games / maxGames) * 100));
        fillWrap.style.width = `${progressPct.toFixed(1)}%`;
        const winPct = Number(p.stats.win_rate || 0) * 100;
        const winPart = el("span", "wl-fill-win");
        winPart.style.width = `${winPct.toFixed(1)}%`;
        const lossPart = el("span", "wl-fill-loss");
        lossPart.style.width = `${(100 - winPct).toFixed(1)}%`;
        fillWrap.appendChild(winPart);
        fillWrap.appendChild(lossPart);
        track.appendChild(fillWrap);
        tdWl.appendChild(track);
        tr.appendChild(tdWl);

        // 7. LP gains
        const tdGains = el("td", "cell-gains");
        tdGains.title = "Average LP per win and per loss. Valor wins are left out.";
        if (p.stats.avg_win_lp !== null && p.stats.avg_win_lp !== undefined) {
          tdGains.appendChild(el("span", "gain-win", `+${Number(p.stats.avg_win_lp).toFixed(1)}`));
        }
        if (p.stats.avg_loss_lp !== null && p.stats.avg_loss_lp !== undefined) {
          tdGains.appendChild(el("span", "gain-loss", `${Number(p.stats.avg_loss_lp).toFixed(1)}`));
        }
        tr.appendChild(tdGains);

        // 8. Valor
        const tdValor = el("td", "cell-valor");
        // Only players with a game get here, so 0 means "played, but no Valor wins yet"
        const valorCount = Number(p.stats.valor_count || 0);
        const badge = el("span", `valor-badge${valorCount === 0 ? " is-zero" : ""}`);
        badge.title = valorCount === 0 ? "No Aegis of Valor wins yet" : "Aegis of Valor wins, estimated from LP gained";
        badge.appendChild(el("span", "", String(valorCount)));
        badge.appendChild(createAegisImg(20));
        tdValor.appendChild(badge);
        tr.appendChild(tdValor);

        // 9..11. KDA, GPM, CSM
        tr.appendChild(el("td", "cell-num cell-kda", p.stats.kda.toFixed(2)));
        tr.appendChild(el("td", "cell-num cell-gpm", p.stats.gpm.toFixed(0)));
        tr.appendChild(el("td", "cell-num cell-csm", p.stats.csm.toFixed(1)));

        // 12. Top champions
        const tdChamps = el("td", "cell-champs");
        const cRow = el("div", "champs-row");
        (p.top_champions || []).slice(0, 3).forEach((c) => {
          const item = el("div", "champ-mini");
          const cName = c.ddragon_champion || c.champion;
          item.appendChild(
            createAvatarImg(championIconUrl(cName), c.champion, c.champion.slice(0, 1).toUpperCase(), "champ-portrait", 28, { type: "champion", id: cName })
          );
          const losses = Number(c.games || 0) - Number(c.wins || 0);
          const wl = el("span", "champ-wl");
          wl.appendChild(el("span", "wl-w", `${c.wins}W`));
          wl.appendChild(el("span", "", " "));
          wl.appendChild(el("span", "wl-l", `${losses}L`));
          item.appendChild(wl);
          cRow.appendChild(item);
        });
        tdChamps.appendChild(cRow);
        tr.appendChild(tdChamps);
      }

      return tr;
    };

    // Rows whose data did not change are kept, changed rows are patched, and rows only move
    // when the order changed. So a refresh or a new sort never rebuilds the whole board.
    let cursor = tbody.firstChild;
    const putNext = (node) => {
      if (node === cursor) cursor = cursor.nextSibling;
      else tbody.insertBefore(node, cursor);
    };

    sortedPlayers.forEach((p, idx) => {
      const isExpanded = state.expandedKey === p.key;
      const placeNum = anyQualified ? places[idx] : null;
      const inputs = {
        player: { ...p, recent_games: null, recent_games_total: null, in_game: null },
        live: Boolean(getLiveInGame(p, payload, nowMs)),
        lpLeader: lpLeaderKeys.has(p.key),
        carryLeader: carryLeaderKeys.has(p.key),
        isFinalLocked,
        minGames,
        maxGames,
        colCount: p.stats.games === 0 ? colCount : null,
      };
      let tr = state.rowMap.get(p.key);
      if (!tr) {
        tr = buildRow(p);
        setRowPlace(tr, placeNum);
      } else {
        setRowPlace(tr, placeNum);
        if (!sameData(state.rowInputs.get(p.key), inputs)) {
          const fresh = buildRow(p);
          setRowPlace(fresh, placeNum);
          const freshCells = Array.from(fresh.children);
          if (freshCells.length === tr.children.length) {
            Array.from(tr.children).forEach((cell, i) => syncNode(cell, freshCells[i]));
          } else {
            // First game played: the quiet "No games yet" cell becomes the stat cells
            tr.replaceChildren(...freshCells);
          }
          state.liveNotes.delete(p.key);
        }
      }
      state.rowMap.set(p.key, tr);
      state.rowInputs.set(p.key, inputs);
      const rowClass = `lb-row${p.eligible ? "" : " ineligible"}${isExpanded ? " is-expanded" : ""}${
        state.hoveredKey === p.key ? " is-rail-hovered" : ""
      }`;
      if (tr.className !== rowClass) tr.className = rowClass;
      if (tr.getAttribute("aria-expanded") !== String(isExpanded)) tr.setAttribute("aria-expanded", String(isExpanded));
      putNext(tr);

      if (isExpanded) {
        const entry = getOrBuildExpandedEntry(p, colCount, true);
        entry.collapse.style.willChange = "";
        entry.body.style.willChange = "";
        entry.collapse.classList.remove("is-opening");
        entry.collapse.classList.add("is-open");
        entry.collapse.style.height = "auto";
        putNext(entry.tr);
      }
    });

    // Anything left over is a closed match list or a player who is gone
    while (cursor) {
      const next = cursor.nextSibling;
      cursor.remove();
      cursor = next;
    }
    const keys = new Set(playersList.map((p) => p.key));
    Array.from(state.rowMap.keys()).forEach((key) => {
      if (keys.has(key)) return;
      state.rowMap.delete(key);
      state.rowInputs.delete(key);
      state.liveNotes.delete(key);
    });
    syncOutlineHeights();
  }

  function renderClimbChart(payload) {
    const svg = document.getElementById("climb-chart");
    const empty = document.getElementById("chart-empty");
    const wrap = document.getElementById("chart-wrap");
    const tooltip = document.getElementById("chart-tooltip");
    clearNode(svg);
    state.chartNodes.clear();
    state.chartSeriesLayer = null;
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
    state.chartIsNarrow = isNarrow;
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

    const tickStep = (isRankMode ? [100, 200, 400, 800] : [25, 50, 100, 200, 250, 500, 1000])
      .find((s) => (maxY - minY) / s <= 6) || 1000;
    if (!isRankMode) {
      minY = Math.floor(minY / tickStep) * tickStep;
      maxY = Math.ceil(maxY / tickStep) * tickStep;
    }

    const xOf = (ep) => pad.left + ((ep - minX) / (maxX - minX)) * plotW;
    const yOf = (val) => pad.top + plotH - ((val - minY) / (maxY - minY)) * plotH;

    const defs = svgEl("defs");
    svg.appendChild(defs);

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

    const tzName = payload.tournament && payload.tournament.timezone;
    const xTicks = 4;
    for (let i = 0; i <= xTicks; i++) {
      const ep = minX + ((maxX - minX) * i) / xTicks;
      const x = xOf(ep);
      const d = new Date(ep * 1000);
      let txt = "";
      try {
        txt = dateFormatter(`axis ${tzName}`, {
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

    const seriesLayer = svgEl("g", { class: "chart-series-layer" });
    const labelsLayer = svgEl("g", { class: "chart-labels-layer" });
    svg.appendChild(seriesLayer);
    svg.appendChild(labelsLayer);
    state.chartSeriesLayer = seriesLayer;

    const endLabels = [];
    series.forEach(({ player, points }) => {
      const tierColor = player.current_rank ? tierColorHex(player.current_rank.tier) : "#a3a3a8";
      const lastPt = points[points.length - 1];
      const lineColor = isRankMode
        ? tierColor
        : (lastPt.lpDelta > 0 ? "#34c77b" : lastPt.lpDelta < 0 ? "#e55353" : "#a3a3a8");

      const seriesGroup = svgEl("g", { class: "chart-series" });
      const dPath = points
        .map((pt, idx) => {
          const v = isRankMode ? pt.score : pt.lpDelta;
          return `${idx === 0 ? "M" : "L"}${xOf(pt.epoch).toFixed(1)},${yOf(v).toFixed(1)}`;
        })
        .join(" ");

      const pathEl = svgEl("path", {
        class: "chart-line",
        d: dPath,
        fill: "none",
        stroke: lineColor,
        "stroke-linejoin": "round",
        "stroke-linecap": "round",
      });
      pathEl.addEventListener("mouseenter", () => setHoveredPlayer(player.key));
      pathEl.addEventListener("mouseleave", () => {
        if (state.hoveredKey === player.key) setHoveredPlayer(null);
      });
      seriesGroup.appendChild(pathEl);

      const dots = [];
      points.forEach((pt) => {
        const v = isRankMode ? pt.score : pt.lpDelta;
        const cx = xOf(pt.epoch);
        const cy = yOf(v);
        const dot = svgEl("circle", {
          class: "chart-dot",
          cx,
          cy,
          r: 3,
          fill: lineColor,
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
          const shouldAnimate = !state.chartTooltipEntered;
          state.chartTooltipEntered = true;
          tooltip.classList.remove("is-entering");
          tooltip.classList.remove("hidden");
          if (shouldAnimate) {
            void tooltip.offsetWidth;
            tooltip.classList.add("is-entering");
          }

          const rect = svg.getBoundingClientRect();
          const relX = (cx / W) * rect.width;
          const relY = (cy / H) * rect.height;
          tooltip.style.left = `${Math.min(rect.width - 185, Math.max(8, relX + 10))}px`;
          tooltip.style.top = `${Math.max(6, relY - 56)}px`;
          if (ev) ev.stopPropagation();
        };

        dot.addEventListener("mouseenter", showTip);
        dot.addEventListener("click", showTip);
        dot.addEventListener("mouseleave", () => {
          tooltip.classList.add("hidden");
          tooltip.classList.remove("is-entering");
        });
        seriesGroup.appendChild(dot);
        dots.push(dot);
      });

      seriesLayer.appendChild(seriesGroup);
      state.chartNodes.set(player.key, { seriesGroup, pathEl, dots, labelGrp: null });

      const lastVal = isRankMode ? lastPt.score : lastPt.lpDelta;
      endLabels.push({
        player,
        rawY: yOf(lastVal),
        y: yOf(lastVal),
        x: xOf(lastPt.epoch),
        color: lineColor,
      });
    });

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
      const grp = svgEl("g", { class: "chart-label", style: "cursor:pointer" });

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
      const avatarUrl = profileIconUrl(lbl.player.profile_icon_id);
      if (avatarUrl) {
        const imgEl = svgEl("image", {
          href: avatarUrl,
          x: labelX,
          y: lbl.y - 9,
          width: 18,
          height: 18,
          "clip-path": `url(#${clipId})`,
        });
        useRiotIconOnError(
          imgEl,
          { type: "profile", id: lbl.player.profile_icon_id },
          () => imgEl.remove(),
          () => grp.appendChild(imgEl)
        );
        grp.appendChild(imgEl);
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
        fill: "#f4f4f6",
        "font-size": 12,
        "font-weight": 500,
      });
      nameTxt.textContent = gName;
      grp.appendChild(nameTxt);

      grp.addEventListener("mouseenter", () => setHoveredPlayer(lbl.player.key));
      grp.addEventListener("mouseleave", () => {
        if (state.hoveredKey === lbl.player.key) setHoveredPlayer(null);
      });
      labelsLayer.appendChild(grp);
      const entry = state.chartNodes.get(lbl.player.key);
      if (entry) entry.labelGrp = grp;
    });
    if (state.hoveredKey) {
      applyChartHover(null, state.hoveredKey);
    }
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

  function renderAwards(payload, slideDir) {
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
    const activeTabIndex = Math.max(0, tabs.findIndex((t) => t.id === state.awardTab));
    if (!slideDir) {
      state.lastAwardTabIndex = activeTabIndex;
    }

    tabs.forEach((t, idx) => {
      const btn = el("button", `seg-btn${state.awardTab === t.id ? " active" : ""}`, t.label);
      btn.type = "button";
      btn.dataset.awardTabId = t.id;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(state.awardTab === t.id));
      btn.addEventListener("click", () => {
        if (state.awardTab === t.id) return;
        const dir = idx > state.lastAwardTabIndex ? "right" : "left";
        state.lastAwardTabIndex = idx;
        state.awardTab = t.id;
        renderAwards(state.payload, dir);
      });
      tabsEl.appendChild(btn);
    });

    const listInner = el(
      "div",
      `awards-list-inner${slideDir === "right" ? " slide-from-right" : slideDir === "left" ? " slide-from-left" : ""}`
    );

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
      listInner.appendChild(el("div", "awards-empty", "No qualifying awards for this period yet."));
      listEl.appendChild(listInner);
      return;
    }

    if (groupTitle) {
      listInner.appendChild(el("div", "award-group-header", groupTitle));
    }

    Object.keys(awardMap).forEach((k) => {
      const item = awardMap[k];
      if (!item) return;
      const meta = AWARD_META[k] || { label: k, format: (v) => String(v) };
      const player = playersByKey.get(item.key);
      const [gName] = splitRiotId(item.riot_id);

      const row = el("div", "award-row");
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      const openWinner = () => {
        setExpanded(item.key, { scrollAfterOpen: true });
      };
      row.addEventListener("click", openWinner);
      row.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openWinner();
        }
      });

      row.appendChild(el("span", "award-name", meta.label));

      const winner = el("span", "award-winner");
      winner.appendChild(
        createAvatarImg(
          player ? profileIconUrl(player.profile_icon_id) : null,
          `${item.riot_id} profile icon`,
          gName.slice(0, 1).toUpperCase(),
          "award-avatar",
          24,
          player ? { type: "profile", id: player.profile_icon_id } : null
        )
      );
      winner.appendChild(el("span", "", gName));
      row.appendChild(winner);

      row.appendChild(el("span", "award-value", meta.format(item.value)));
      listInner.appendChild(row);
    });
    listEl.appendChild(listInner);
  }

  const LEFT_TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM"];
  const RIGHT_TIERS = ["EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"];
  const TIER_DISPLAY_NAMES = {
    IRON: "Iron",
    BRONZE: "Bronze",
    SILVER: "Silver",
    GOLD: "Gold",
    PLATINUM: "Platinum",
    EMERALD: "Emerald",
    DIAMOND: "Diamond",
    MASTER: "Master",
    GRANDMASTER: "Grandmaster",
    CHALLENGER: "Challenger",
  };

  function clampNum(v, lo, hi) {
    return Math.min(hi, Math.max(lo, v));
  }

  function rankToRailPos(rankObj) {
    if (!rankObj) return null;
    const tierUpper = String(rankObj.tier || "").toUpperCase();
    const lp = Number(rankObj.lp || 0);
    if (tierUpper === "MASTER") {
      return { rail: "right", yNorm: 0.40 + clampNum(lp / 500, 0.08, 0.92) * 0.20 };
    }
    if (tierUpper === "GRANDMASTER") {
      return { rail: "right", yNorm: 0.60 + clampNum((lp - 500) / 500, 0.08, 0.92) * 0.20 };
    }
    if (tierUpper === "CHALLENGER") {
      return { rail: "right", yNorm: 0.80 + clampNum((lp - 800) / 800, 0.08, 0.92) * 0.20 };
    }
    const score = Number(rankObj.score || 0);
    if (score < 2000) {
      return { rail: "left", yNorm: clampNum(score / 2000, 0, 1) };
    }
    return { rail: "right", yNorm: clampNum((score - 2000) / 2000, 0, 0.40) };
  }

  function buildUnrankedBlock(unrankedPlayers, isSpacer, payload, nowMs) {
    const box = el("div", `rail-unranked${isSpacer ? " rail-unranked-spacer" : ""}`);
    if (isSpacer) box.setAttribute("aria-hidden", "true");
    box.appendChild(el("div", "rail-unranked-label", "Unranked"));
    const list = el("div", "rail-unranked-list");
    unrankedPlayers.forEach((p) => {
      const [gName] = splitRiotId(p.riot_id);
      if (isSpacer) {
        const ph = el("span", "rail-unranked-btn");
        ph.appendChild(el("span", "rail-player-avatar", gName.slice(0, 1).toUpperCase()));
        list.appendChild(ph);
        return;
      }
      const btn = el("button", "rail-unranked-btn");
      btn.type = "button";
      btn.dataset.playerKey = p.key;
      btn.setAttribute("aria-label", `${gName}, Unranked`);
      btn.title = `${gName}, Unranked`;
      const avatarWrap = el("span", "rail-avatar-wrap");
      avatarWrap.appendChild(
        createAvatarImg(
          profileIconUrl(p.profile_icon_id),
          `${gName} avatar`,
          gName.slice(0, 1).toUpperCase(),
          "rail-player-avatar",
          26,
          { type: "profile", id: p.profile_icon_id }
        )
      );
      if (getLiveInGame(p, payload, nowMs)) {
        avatarWrap.appendChild(el("span", "rail-live-dot"));
      }
      btn.appendChild(avatarWrap);
      state.railBtnMap.set(p.key, btn);
      btn.addEventListener("click", () => setExpanded(p.key, { scrollAfterOpen: true }));
      btn.addEventListener("mouseenter", () => setHoveredPlayer(p.key));
      btn.addEventListener("mouseleave", () => {
        if (state.hoveredKey === p.key) setHoveredPlayer(null);
      });
      list.appendChild(btn);
    });
    box.appendChild(list);
    return box;
  }

  function renderRankLadders(payload) {
    const leftRail = document.getElementById("ladder-left");
    const rightRail = document.getElementById("ladder-right");
    if (!leftRail || !rightRail) return;
    clearNode(leftRail);
    clearNode(rightRail);
    state.railBtnMap.clear();

    if (window.innerWidth < 1640) return;

    const players = payload.players || [];
    const leftPlayers = [];
    const rightPlayers = [];
    const unrankedPlayers = [];

    players.forEach((p) => {
      if (!p.current_rank) {
        unrankedPlayers.push(p);
        return;
      }
      const pos = rankToRailPos(p.current_rank);
      if (!pos) return;
      if (pos.rail === "left") leftPlayers.push({ player: p, curPos: pos });
      else rightPlayers.push({ player: p, curPos: pos });
    });

    const leftArea = el("div", "rail-track-area");
    const leftTrack = el("div", "rail-track");
    leftArea.appendChild(leftTrack);
    leftRail.appendChild(leftArea);

    const rightArea = el("div", "rail-track-area");
    const rightTrack = el("div", "rail-track");
    rightArea.appendChild(rightTrack);
    rightRail.appendChild(rightArea);

    const nowMs = getReferenceNowMs(payload);
    if (unrankedPlayers.length > 0) {
      leftRail.appendChild(buildUnrankedBlock(unrankedPlayers, false, payload, nowMs));
      rightRail.appendChild(buildUnrankedBlock(unrankedPlayers, true, payload, nowMs));
    }

    const trackH = Math.max(200, leftTrack.clientHeight || rightTrack.clientHeight || 680);
    const shouldAnimate = !state.ladderAnimatedOnce && !prefersReducedMotion();
    const animatedAnchors = [];

    const populateRail = (side, tiers, entries, trackEl) => {
      const frag = document.createDocumentFragment();
      frag.appendChild(el("div", "rail-line"));

      tiers.forEach((tier, i) => {
        const yPx = (1 - i * 0.20) * trackH;
        const tTick = el("div", "rail-tier-tick");
        tTick.style.top = `${yPx.toFixed(1)}px`;
        frag.appendChild(tTick);

        const mark = el("div", "rail-tier-mark");
        mark.style.top = `${yPx.toFixed(1)}px`;
        const crest = createRankCrest(tier, "rail-tier-crest", 20);
        if (crest) mark.appendChild(crest);
        mark.appendChild(el("span", "rail-tier-name", TIER_DISPLAY_NAMES[tier] || tier));
        frag.appendChild(mark);

        const hasDivisions = side === "left" || i <= 1;
        if (hasDivisions) {
          [0.05, 0.10, 0.15].forEach((offset) => {
            const dy = (1 - (i * 0.20 + offset)) * trackH;
            const dTick = el("div", "rail-div-tick");
            dTick.style.top = `${dy.toFixed(1)}px`;
            frag.appendChild(dTick);
          });
        }
      });

      const items = entries.map(({ player, curPos }) => {
        const startPos = player.start_rank ? rankToRailPos(player.start_rank) : null;
        const trueY = (1 - curPos.yNorm) * trackH;
        let startY = trueY;
        let trailStartNorm = null;

        if (player.start_rank && startPos && Number(player.start_rank.score) !== Number(player.current_rank.score)) {
          if (startPos.rail === side) {
            trailStartNorm = startPos.yNorm;
            startY = (1 - startPos.yNorm) * trackH;
          } else if (side === "right" && startPos.rail === "left") {
            trailStartNorm = 0;
            startY = trackH;
          } else if (side === "left" && startPos.rail === "right") {
            trailStartNorm = 1;
            startY = 0;
          }
        }

        if (trailStartNorm !== null) {
          const trailY = (1 - trailStartNorm) * trackH;
          const topPx = Math.min(trueY, trailY);
          const hPx = Math.abs(trueY - trailY);
          if (hPx >= 1) {
            const isUp = Number(player.current_rank.score) > Number(player.start_rank.score);
            const trail = el("div", `rail-trail ${isUp ? "rail-trail-up" : "rail-trail-down"}`);
            trail.style.top = `${topPx.toFixed(1)}px`;
            trail.style.height = `${hPx.toFixed(1)}px`;
            frag.appendChild(trail);
          }
        }

        return {
          player,
          curPos,
          trueY,
          y: trueY,
          startY,
        };
      });

      items.sort((a, b) => {
        if (b.curPos.yNorm !== a.curPos.yNorm) return b.curPos.yNorm - a.curPos.yNorm;
        const sa = Number((a.player.current_rank && a.player.current_rank.score) || 0);
        const sb = Number((b.player.current_rank && b.player.current_rank.score) || 0);
        if (sb !== sa) return sb - sa;
        return String(a.player.key || "").localeCompare(String(b.player.key || ""));
      });

      const minGap = 30;
      if (items.length > 1) {
        for (let i = 1; i < items.length; i++) {
          if (items[i].y - items[i - 1].y < minGap) {
            items[i].y = items[i - 1].y + minGap;
          }
        }
        if (items[items.length - 1].y > trackH) {
          items[items.length - 1].y = trackH;
          for (let i = items.length - 2; i >= 0; i--) {
            if (items[i + 1].y - items[i].y < minGap) {
              items[i].y = items[i + 1].y - minGap;
            }
          }
        }
        if (items[0].y < 0) {
          items[0].y = 0;
          for (let i = 1; i < items.length; i++) {
            if (items[i].y - items[i - 1].y < minGap) {
              items[i].y = Math.min(trackH, items[i - 1].y + minGap);
            }
          }
        }
      }

      const trackW = trackEl.clientWidth || 120;
      const lineX = side === "left" ? trackW - 16 : 16;
      const outOffset = side === "left" ? -16 : 16;
      const svgNS = "http://www.w3.org/2000/svg";
      const nudgeSvg = document.createElementNS(svgNS, "svg");
      nudgeSvg.setAttribute("class", "rail-nudge-svg");
      nudgeSvg.setAttribute("aria-hidden", "true");
      let hasNudge = false;

      items.forEach((item) => {
        if (Math.abs(item.y - item.trueY) > 2) {
          hasNudge = true;
          const path = document.createElementNS(svgNS, "path");
          path.setAttribute(
            "d",
            `M${lineX.toFixed(1)},${item.y.toFixed(1)} L${(lineX + outOffset).toFixed(1)},${item.trueY.toFixed(1)} L${lineX.toFixed(1)},${item.trueY.toFixed(1)}`
          );
          path.setAttribute("fill", "none");
          path.setAttribute("stroke", "#4a4a52");
          path.setAttribute("stroke-width", "1");
          nudgeSvg.appendChild(path);
        }
      });
      if (hasNudge) frag.appendChild(nudgeSvg);

      items.forEach((item) => {
        const p = item.player;
        const [gName] = splitRiotId(p.riot_id);
        const anchor = el("div", "rail-player-anchor");
        anchor.style.top = `${item.y.toFixed(1)}px`;

        const btn = el("button", `rail-player${state.hoveredKey === p.key ? " is-hovered" : ""}`);
        btn.type = "button";
        btn.dataset.playerKey = p.key;
        state.railBtnMap.set(p.key, btn);
        const labelText = `${gName}, ${p.current_rank.display}`;
        btn.setAttribute("aria-label", labelText);
        btn.title = labelText;

        const avatarWrap = el("span", "rail-avatar-wrap");
        const avatar = createAvatarImg(
          profileIconUrl(p.profile_icon_id),
          `${gName} avatar`,
          gName.slice(0, 1).toUpperCase(),
          "rail-player-avatar",
          26,
          { type: "profile", id: p.profile_icon_id }
        );
        avatar.style.setProperty("--tier-ring", tierColorHex(p.current_rank.tier));
        avatarWrap.appendChild(avatar);
        if (getLiveInGame(p, payload, nowMs)) {
          avatarWrap.appendChild(el("span", "rail-live-dot"));
        }
        btn.appendChild(avatarWrap);
        btn.appendChild(el("span", "rail-player-name", gName));

        btn.addEventListener("click", () => setExpanded(p.key, { scrollAfterOpen: true }));
        btn.addEventListener("mouseenter", () => setHoveredPlayer(p.key));
        btn.addEventListener("mouseleave", () => {
          if (state.hoveredKey === p.key) setHoveredPlayer(null);
        });

        anchor.appendChild(btn);
        frag.appendChild(anchor);

        const deltaY = item.startY - item.y;
        if (shouldAnimate && Math.abs(deltaY) > 1) {
          anchor.style.transform = `translateY(${deltaY.toFixed(1)}px)`;
          animatedAnchors.push(anchor);
        }
      });
      trackEl.appendChild(frag);
    };

    populateRail("left", LEFT_TIERS, leftPlayers, leftTrack);
    populateRail("right", RIGHT_TIERS, rightPlayers, rightTrack);

    if (!state.ladderAnimatedOnce) {
      state.ladderAnimatedOnce = true;
      if (animatedAnchors.length > 0) {
        void leftRail.offsetHeight;
        animatedAnchors.forEach((anchor) => {
          anchor.style.transition = "transform 700ms cubic-bezier(0.22, 1, 0.36, 1)";
          anchor.style.transform = "translateY(0)";
        });
        setTimeout(() => {
          animatedAnchors.forEach((anchor) => {
            anchor.style.transition = "";
            anchor.style.transform = "";
          });
        }, 760);
      }
    }
  }

  function renderAll(payload) {
    document.body.classList.remove("is-loading");
    hideCarryTooltip();
    state.pendingRefreshPayload = null;
    clearExpandedCache();
    state.payload = payload;
    state.expandedKey = null;
    state.hoveredKey = null;
    state.chartTooltipEntered = false;

    const sampleBar = document.getElementById("sample-bar");
    sampleBar.classList.toggle("hidden", !payload.is_sample);
    document.querySelectorAll("#sample-bar .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.phase === state.samplePhase);
    });

    const refreshBtn = document.getElementById("refresh-btn");
    if (refreshBtn) refreshBtn.classList.toggle("hidden", Boolean(payload.is_sample));

    // A different data set (first load or a sample phase): start the board from scratch
    state.rowMap.clear();
    state.rowInputs.clear();
    state.liveNotes.clear();
    clearNode(document.getElementById("leaderboard-body"));
    state.visibleCols = visibleColumnCount();

    renderHeader(payload);
    renderLeaderboard(payload);
    state.chartRenderFn = () => renderClimbChart(state.payload);
    renderClimbChart(payload);
    renderAwards(payload);
    renderRankLadders(payload);
    scheduleDetailsPrebuild(payload);
  }

  // GitHub's servers keep copies of data.json for up to 10 minutes. A unique address skips
  // those copies, so the newest published scores always come back. The time limit covers
  // reading the answer too, so a stalled connection can't block later checks.
  async function requestRaceData(method, timeoutMs, readResponse) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch(`./data.json?t=${Date.now()}`, { method, cache: "no-store", signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await readResponse(res);
    } finally {
      clearTimeout(timer);
    }
  }

  function readVersionTag(res) {
    const etag = (res.headers.get("etag") || "").replace(/^W\//, "");
    const modified = res.headers.get("last-modified") || "";
    return etag || modified ? `${etag} ${modified}` : null;
  }

  async function readRaceData(res) {
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const text = await res.text();
    const json = JSON.parse(text);
    if (!json || !Array.isArray(json.players)) throw new Error("Invalid data");
    state.raceDataTag = readVersionTag(res);
    return { json, text };
  }

  // Asks only for the headers, which is far smaller than the scores. Any doubt counts as new.
  async function hasNewRaceData() {
    if (!state.payload || !state.raceDataTag) return true;
    try {
      const tag = await requestRaceData("HEAD", 8000, readVersionTag);
      return !tag || tag !== state.raceDataTag;
    } catch (_) {
      return true;
    }
  }

  // Only move forward: a GitHub server can briefly hand out an older copy
  function acceptRaceData(result) {
    const current = state.pendingRefreshPayload || state.payload;
    const currentMs = Date.parse((current && current.last_updated) || "");
    const nextMs = Date.parse(result.json.last_updated || "");
    if (!current) {
      showFirstRaceData(result.json);
    } else if (Number.isNaN(currentMs) || nextMs > currentMs) {
      applyRefresh(result.json);
    } else if (nextMs !== currentMs) {
      return;
    }
    saveRaceData(result);
  }

  function showFirstRaceData(payload) {
    hideLoadError();
    try {
      renderAll(payload);
    } catch (err) {
      state.payload = null;
      throw err;
    }
  }

  // The last scores are kept in the browser so the next visit shows them at once, while the
  // newest ones download. First line: when they were saved. After it: data.json as it came.
  const SAVED_RACE_KEY = "lol_climb_race_v1";
  const SAVED_RACE_MAX_AGE_MS = 24 * 60 * 60 * 1000;

  function readSavedRace() {
    const raw = localStorage.getItem(SAVED_RACE_KEY);
    if (!raw) return null;
    const cut = raw.indexOf("\n");
    return { meta: JSON.parse(raw.slice(0, cut)), text: raw.slice(cut + 1) };
  }

  function saveRaceData(result) {
    const meta = JSON.stringify({ saved_at: Date.now(), last_updated: result.json.last_updated });
    const write = () => {
      try {
        let saved = null;
        try {
          saved = readSavedRace();
        } catch (_) {
          // Unreadable: replace it
        }
        // Another tab may have saved newer scores in the meantime
        if (saved && Date.parse(saved.meta.last_updated) > Date.parse(result.json.last_updated)) return;
        localStorage.setItem(SAVED_RACE_KEY, `${meta}\n${result.text}`);
      } catch (_) {
        // Ignore storage quota or private mode errors
      }
    };
    if (typeof window.requestIdleCallback === "function") window.requestIdleCallback(write, { timeout: 5000 });
    else setTimeout(write, 1000);
  }

  function showSavedRace() {
    try {
      const saved = readSavedRace();
      if (!saved) return;
      const ageMs = Date.now() - saved.meta.saved_at;
      if (!(ageMs >= 0 && ageMs < SAVED_RACE_MAX_AGE_MS)) return;
      const payload = JSON.parse(saved.text);
      if (Array.isArray(payload.players) && !payload.is_sample) showFirstRaceData(payload);
    } catch (_) {
      // Blocked or damaged storage: the download fills the page instead
    }
  }

  function flushPendingRefresh() {
    if (!state.pendingRefreshPayload) return;
    if (state.openingJob !== null || state.closingRows.size > 0) {
      // An animation is still running: try again shortly, so new scores are never left waiting
      setTimeout(flushPendingRefresh, 300);
      return;
    }
    const next = state.pendingRefreshPayload;
    state.pendingRefreshPayload = null;
    applyRefresh(next);
  }

  function captureFocusDescriptor() {
    const active = document.activeElement;
    if (!active || active === document.body) return null;
    if (active.id === "refresh-btn") return { type: "refresh" };
    if (active.classList && active.classList.contains("carry-trigger")) {
      const lbRow = active.closest && active.closest(".lb-row");
      if (lbRow && lbRow.dataset.playerKey) {
        return {
          type: "carry-trigger",
          key: lbRow.dataset.playerKey,
          isMobile: active.classList.contains("mobile-carry-wrap"),
        };
      }
    }
    const lbRow = active.closest && active.closest(".lb-row");
    if (lbRow && lbRow.dataset.playerKey) return { type: "row", key: lbRow.dataset.playerKey };
    if (active.closest && active.closest("#awards-tabs") && active.dataset.awardTabId) {
      return { type: "award-tab", id: active.dataset.awardTabId };
    }
    return null;
  }

  function restoreFocusDescriptor(desc) {
    if (!desc) return;
    let target = null;
    if (desc.type === "refresh") {
      target = document.getElementById("refresh-btn");
    } else if (desc.type === "carry-trigger") {
      const row = state.rowMap.get(desc.key);
      if (row) {
        target = row.querySelector(desc.isMobile ? ".carry-trigger.mobile-carry-wrap" : ".cell-carry .carry-trigger");
      }
    } else if (desc.type === "row") {
      target = state.rowMap.get(desc.key) || null;
    } else if (desc.type === "award-tab") {
      target = document.querySelector(`#awards-tabs button[data-award-tab-id="${CSS.escape(desc.id)}"]`);
    }
    if (target && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
    }
  }

  // What each section draws from. A refresh redraws only the sections whose part changed.
  function chartInputs(payload) {
    return {
      tournament: payload.tournament,
      players: payload.players.map((p) => [p.key, p.riot_id, p.profile_icon_id, p.start_rank, p.current_rank, p.snapshots]),
    };
  }

  function awardInputs(payload) {
    return {
      awards: payload.awards,
      phase: payload.phase,
      tournament: payload.tournament,
      dates: [payload.start_iso, payload.end_iso],
      players: payload.players.map((p) => [p.key, p.profile_icon_id, Boolean(p.eligible)]),
    };
  }

  // Live dots on the ladder are kept up to date by updateLiveBadges
  function ladderInputs(payload) {
    return payload.players.map((p) => [p.key, p.riot_id, p.profile_icon_id, p.start_rank, p.current_rank]);
  }

  function applyRefresh(nextPayload) {
    if (!nextPayload || !Array.isArray(nextPayload.players)) return;
    if (state.openingJob !== null || state.closingRows.size > 0) {
      state.pendingRefreshPayload = nextPayload;
      setTimeout(flushPendingRefresh, 300);
      return;
    }

    const prevPayload = state.payload;
    const inputsChanged = (pick) =>
      !prevPayload || !Array.isArray(prevPayload.players) || !sameData(pick(prevPayload), pick(nextPayload));
    let matchScrollTop = 0;
    if (state.expandedKey) {
      const openEntry = state.expandedCache.get(state.expandedKey);
      const scrollEl = openEntry && openEntry.body ? openEntry.body.querySelector(".match-scroll") : null;
      if (scrollEl) matchScrollTop = scrollEl.scrollTop;
    }
    const focusedEl = document.activeElement;
    const focusDesc = captureFocusDescriptor();
    const prevHovered = state.hoveredKey;
    const prevTip = state.carryTooltip.visible
      ? {
          key: state.carryTooltip.playerKey,
          mode: state.carryTooltip.mode,
          isMobile: state.carryTooltip.isMobile,
        }
      : null;

    state.payload = nextPayload;
    if (state.expandedKey && !(nextPayload.players || []).some((p) => p.key === state.expandedKey)) {
      state.expandedKey = null;
    }
    if (prevHovered && !currentPlayer(prevHovered)) setHoveredPlayer(null);
    keepUnchangedDetails(prevPayload, nextPayload);

    renderHeader(nextPayload);
    renderLeaderboard(nextPayload);
    if (inputsChanged(chartInputs)) renderClimbChart(nextPayload);
    if (inputsChanged(awardInputs)) renderAwards(nextPayload);
    if (inputsChanged(ladderInputs)) {
      renderRankLadders(nextPayload);
      const hoveredBtn = state.railBtnMap.get(state.hoveredKey);
      if (hoveredBtn) hoveredBtn.classList.add("is-hovered");
    }
    if (state.expandedKey && matchScrollTop > 0) {
      const newEntry = state.expandedCache.get(state.expandedKey);
      const newScrollEl = newEntry && newEntry.body ? newEntry.body.querySelector(".match-scroll") : null;
      if (newScrollEl) newScrollEl.scrollTop = matchScrollTop;
    }

    // Moving or rebuilding the focused element drops its focus
    if (focusedEl && document.activeElement !== focusedEl) {
      if (focusedEl.isConnected && focusedEl !== document.body) focusedEl.focus({ preventScroll: true });
      else restoreFocusDescriptor(focusDesc);
    }
    if (prevTip) {
      const nextPlayer = (nextPayload.players || []).find((p) => p.key === prevTip.key);
      const nextRow = state.rowMap.get(prevTip.key);
      const newTrigger = nextRow
        ? nextRow.querySelector(prevTip.isMobile ? ".carry-trigger.mobile-carry-wrap" : ".cell-carry .carry-trigger")
        : null;
      if (nextPlayer && newTrigger) {
        const shouldReopen =
          (prevTip.mode === "focus" && document.activeElement === newTrigger) ||
          (prevTip.mode === "hover" && newTrigger.matches && newTrigger.matches(":hover")) ||
          prevTip.mode === "tap";
        if (shouldReopen) {
          showCarryTooltip(nextPlayer, newTrigger, prevTip.mode, prevTip.isMobile, true);
        }
      }
    }
    scheduleDetailsPrebuild(nextPayload);
  }

  function setRefreshStatus(msg) {
    const updatedEl = document.getElementById("last-updated");
    clearTimeout(state.refreshStatusTimer);
    state.refreshStatusText = msg;
    if (updatedEl) {
      updatedEl.setAttribute("aria-live", "polite");
      updatedEl.textContent = msg;
    }
    state.refreshStatusTimer = setTimeout(() => {
      if (updatedEl) updatedEl.removeAttribute("aria-live");
      state.refreshStatusText = "";
      if (updatedEl && state.lastUpdatedText) {
        updatedEl.textContent = state.lastUpdatedText;
      }
    }, 2000);
  }

  function triggerRefreshSpin() {
    const btn = document.getElementById("refresh-btn");
    if (!btn || prefersReducedMotion()) return;
    btn.classList.remove("is-spinning");
    void btn.offsetWidth;
    btn.classList.add("is-spinning");
    setTimeout(() => btn.classList.remove("is-spinning"), 700);
  }

  async function checkForNewScores(options) {
    const manual = Boolean(options && options.manual);
    // The button always downloads, even while an automatic check is running
    if (state.isSampleMode || (manual ? state.manualInFlight : state.refreshInFlight)) return;
    const now = Date.now();
    if (manual && now - state.lastManualClickAt < 2000) {
      setRefreshStatus("Just checked");
      return;
    }
    if (manual) {
      state.lastManualClickAt = now;
      triggerRefreshSpin();
    }

    const inFlightKey = manual ? "manualInFlight" : "refreshInFlight";
    const shownUpdate = () => {
      const shown = state.pendingRefreshPayload || state.payload;
      return shown ? shown.last_updated : null;
    };
    const before = shownUpdate();
    state[inFlightKey] = true;
    state.lastCheckAt = now;
    try {
      if (!manual && !(await hasNewRaceData())) return;
      acceptRaceData(await requestRaceData("GET", 8000, readRaceData));
      if (manual) setRefreshStatus(shownUpdate() === before ? "No new games yet" : "Scores updated");
    } catch (_) {
      if (manual) setRefreshStatus("Couldn't check, try again");
    } finally {
      state[inFlightKey] = false;
    }
  }

  function startAutoRefreshTimer() {
    if (state.refreshTimer) {
      clearInterval(state.refreshTimer);
      state.refreshTimer = null;
    }
    if (state.isSampleMode || document.hidden) return;
    state.refreshTimer = setInterval(() => {
      if (!document.hidden && !state.isSampleMode) {
        checkForNewScores({ manual: false });
      }
    }, 60000);
  }

  function setupRefreshButton() {
    const btn = document.getElementById("refresh-btn");
    if (!btn) return;
    clearNode(btn);
    const svg = svgEl("svg", {
      viewBox: "0 0 16 16",
      width: 14,
      height: 14,
      "aria-hidden": "true",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.6,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    });
    svg.appendChild(svgEl("path", { d: "M13.5 8a5.5 5.5 0 1 1-1.35-3.6" }));
    svg.appendChild(svgEl("path", { d: "M13.5 2.5v2.75h-2.75" }));
    btn.appendChild(svg);
    btn.addEventListener("click", () => checkForNewScores({ manual: true }));
  }

  function showLoadError(message, onRetry) {
    document.body.classList.remove("is-loading");
    const shellEl = document.getElementById("content-shell");
    const mainEl = document.getElementById("main-content");
    const sampleBar = document.getElementById("sample-bar");
    const errBox = document.getElementById("load-error");
    if (shellEl) shellEl.classList.add("hidden");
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
    const shellEl = document.getElementById("content-shell");
    const mainEl = document.getElementById("main-content");
    const errBox = document.getElementById("load-error");
    if (shellEl) shellEl.classList.remove("hidden");
    if (mainEl) mainEl.classList.remove("hidden");
    if (errBox) errBox.classList.add("hidden");
  }

  const DD_CACHE_KEY = "lol_climb_dd_cache_v1";

  function loadCachedDdragon() {
    try {
      const raw = localStorage.getItem(DD_CACHE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.version !== "string" || !parsed.version) return;
      state.ddragonVersion = parsed.version;
      if (Array.isArray(parsed.spells)) {
        state.spellMap = new Map(parsed.spells);
      }
      if (Array.isArray(parsed.runes)) {
        state.runeMap = new Map(parsed.runes);
      }
    } catch (_) {
      // Ignore blocked or damaged storage
    }
  }

  function saveCachedDdragon() {
    try {
      localStorage.setItem(
        DD_CACHE_KEY,
        JSON.stringify({
          version: state.ddragonVersion,
          spells: Array.from(state.spellMap.entries()),
          runes: Array.from(state.runeMap.entries()),
        })
      );
    } catch (_) {
      // Ignore storage quota or private mode errors
    }
  }

  let ddragonPromise = null;

  // Riot's current version and file names, needed only when an icon is missing from ./img/dd.
  // All missing icons share one download. It runs again later if it didn't work.
  function loadDdragonAssets() {
    if (!ddragonPromise) {
      ddragonPromise = fetchDdragonAssets().catch(() => {}).then(() => {
        if (state.spellMap.size === 0 || state.runeMap.size === 0) ddragonPromise = null;
      });
    }
    return ddragonPromise;
  }

  async function fetchDdragonAssets() {
    const prevVersion = state.ddragonVersion;
    const hadMaps = state.spellMap.size > 0 && state.runeMap.size > 0;
    let nextVersion = prevVersion;

    try {
      const verRes = await fetch(`${DDRAGON_HOST}/api/versions.json`, {
        signal: AbortSignal.timeout(3000),
      });
      if (verRes.ok) {
        const versions = await verRes.json();
        if (Array.isArray(versions) && typeof versions[0] === "string" && versions[0]) {
          nextVersion = versions[0];
          state.ddragonVersion = nextVersion;
        }
      }
    } catch (_) {
      // Keep cached or fallback version
    }

    if (hadMaps && nextVersion === prevVersion) return;

    const v = state.ddragonVersion;
    await Promise.allSettled([
      fetch(`${DDRAGON_HOST}/cdn/${v}/data/en_US/summoner.json`, {
        signal: AbortSignal.timeout(3000),
      })
        .then((r) => (r.ok ? r.json() : null))
        .then((json) => {
          if (!json || !json.data) return;
          const nextSpells = new Map();
          Object.values(json.data).forEach((sp) => {
            if (sp && sp.key && sp.image && sp.image.full) {
              nextSpells.set(Number(sp.key), sp.image.full);
            }
          });
          if (nextSpells.size > 0) state.spellMap = nextSpells;
        }),
      fetch(`${DDRAGON_HOST}/cdn/${v}/data/en_US/runesReforged.json`, {
        signal: AbortSignal.timeout(3000),
      })
        .then((r) => (r.ok ? r.json() : null))
        .then((trees) => {
          if (!Array.isArray(trees)) return;
          const nextRunes = new Map();
          trees.forEach((tree) => {
            if (tree && tree.id && tree.icon) {
              nextRunes.set(Number(tree.id), tree.icon);
            }
            (tree.slots || []).forEach((slot) => {
              (slot.runes || []).forEach((r) => {
                if (r && r.id && r.icon) {
                  nextRunes.set(Number(r.id), r.icon);
                }
              });
            });
          });
          if (nextRunes.size > 0) state.runeMap = nextRunes;
        }),
    ]);

    saveCachedDdragon();
  }

  async function fetchRaceData(useSample, forceNoStore) {
    if (useSample) {
      const sampleRes = await fetch("./sample-data.json", { cache: "no-store" });
      if (!sampleRes.ok) throw new Error(`HTTP ${sampleRes.status}`);
      return { isSample: true, json: await sampleRes.json() };
    }
    // index.html starts this request early, so the scores are on their way before this file has loaded
    const early = forceNoStore ? null : window.raceDataRequest;
    window.raceDataRequest = null;
    return early ? readRaceData(await early) : requestRaceData("GET", 15000, readRaceData);
  }

  function applyLoadedRaceData(result) {
    if (result.isSample) {
      hideLoadError();
      state.sampleBundle = result.json;
      state.sampleLoadedAt = Date.now();
      renderAll(state.sampleBundle[state.samplePhase]);
    } else {
      acceptRaceData(result);
    }
  }

  function showDataLoadError(err, useSample) {
    // Saved scores are already on screen: keep them, the next automatic check tries again
    if (state.payload) return;
    const hint =
      window.location.protocol === "file:"
        ? " Open via a local server instead of file:// (python -m http.server 8000 --directory site)."
        : "";
    showLoadError(`Couldn't load tournament data (${err.message || "network error"}).${hint}`, async () => {
      try {
        const res = await fetchRaceData(useSample, true);
        applyLoadedRaceData(res);
      } catch (retryErr) {
        showDataLoadError(retryErr, useSample);
      }
    });
  }

  async function init() {
    const params = new URLSearchParams(window.location.search);
    const useSample = params.has("sample");
    state.isSampleMode = useSample;
    const forcedSample = params.get("sample");
    if (forcedSample && ["warmup", "active", "finished"].includes(forcedSample)) {
      state.samplePhase = forcedSample;
    }
    setupRefreshButton();

    document.querySelectorAll("[data-sort-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.sortMode;
        if (!nextMode || nextMode === state.sortMode) return;
        state.sortMode = nextMode;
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

    const chartWrap = document.getElementById("chart-wrap");
    if (chartWrap) {
      chartWrap.addEventListener("mouseleave", () => {
        state.chartTooltipEntered = false;
        const tip = document.getElementById("chart-tooltip");
        if (tip) {
          tip.classList.add("hidden");
          tip.classList.remove("is-entering");
        }
      });
    }

    document.addEventListener("click", () => {
      state.chartTooltipEntered = false;
      const tip = document.getElementById("chart-tooltip");
      if (tip) {
        tip.classList.add("hidden");
        tip.classList.remove("is-entering");
      }
    });

    document.addEventListener(
      "pointerdown",
      (ev) => {
        if (!state.carryTooltip.visible) return;
        if (ev.target && ev.target.closest && ev.target.closest(".carry-trigger")) return;
        hideCarryTooltip();
      },
      true
    );

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && state.carryTooltip.visible) {
        hideCarryTooltip();
      }
    });

    window.addEventListener(
      "scroll",
      () => {
        if (state.carryTooltip.visible || state.carryTooltip.timer !== null) {
          hideCarryTooltip();
        }
      },
      { passive: true }
    );

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        hideCarryTooltip();
        if (state.countdownTimer) {
          clearInterval(state.countdownTimer);
          state.countdownTimer = null;
        }
        if (state.refreshTimer) {
          clearInterval(state.refreshTimer);
          state.refreshTimer = null;
        }
      } else {
        if (state.activePayload) {
          updateHeaderTimes(state.activePayload);
          startCountdownTimer();
        }
        if (!state.isSampleMode) {
          startAutoRefreshTimer();
          if (Date.now() - state.lastCheckAt >= 60000) {
            checkForNewScores({ manual: false });
          }
        }
      }
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      hideCarryTooltip();
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const widthNow = window.innerWidth;
        const heightChanged = window.innerHeight !== state.lastWindowHeight;
        state.lastWindowHeight = window.innerHeight;
        if (widthNow === state.lastWindowWidth) {
          // The ladder is sized from the window height, and it only exists on wide windows
          if (heightChanged && widthNow >= 1640 && state.payload) renderRankLadders(state.payload);
          return;
        }
        state.lastWindowWidth = widthNow;

        const isPhoneNow = widthNow <= 768;
        const cols = visibleColumnCount();
        state.visibleCols = cols;
        const crossedPhone = isPhoneNow !== state.lastIsPhone;
        if (crossedPhone) {
          state.lastIsPhone = isPhoneNow;
          clearExpandedCache();
          if (state.payload && state.expandedKey) renderLeaderboard(state.payload);
        } else {
          state.expandedCache.forEach((entry) => {
            entry.measuredHeight = null;
            if (entry.colCount !== cols) {
              entry.td.colSpan = cols;
              entry.colCount = cols;
            }
          });
        }
        document.querySelectorAll(".expanded-row > td").forEach((cell) => {
          cell.colSpan = cols;
        });
        syncOutlineHeights();
        document.querySelectorAll(".lb-row > .cell-no-games").forEach((td) => {
          td.colSpan = Math.max(1, cols - 5);
        });
        if (state.payload) {
          // The chart scales by itself; only its narrow layout needs a redraw
          if ((widthNow <= 640) !== state.chartIsNarrow) renderClimbChart(state.payload);
          renderRankLadders(state.payload);
          if (crossedPhone) scheduleDetailsPrebuild(state.payload);
        }
      }, 120);
    }, { passive: true });

    // Touch and keyboard users get the match icons early too, like hovering does with a mouse
    const tbody = document.getElementById("leaderboard-body");
    const preloadRowIcons = (ev) => {
      const row = ev.target.closest(".lb-row");
      const player = row && state.payload && state.payload.players.find((p) => p.key === row.dataset.playerKey);
      if (player) setTimeout(() => preloadPlayerDetailsIcons(player), 0);
    };
    tbody.addEventListener("touchstart", preloadRowIcons, { passive: true });
    tbody.addEventListener("focusin", preloadRowIcons);

    loadCachedDdragon();
    state.lastCheckAt = Date.now();
    if (!useSample) showSavedRace();
    try {
      applyLoadedRaceData(await fetchRaceData(useSample, false));
    } catch (err) {
      showDataLoadError(err, useSample);
    }
    startAutoRefreshTimer();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
