// Saves the site's own files in the browser so repeat visits do not download them again.
//
// TO TURN THIS OFF: set OFF to true, publish, and leave the file in place. Every browser picks
// that up on its next visit, deletes its saved files and removes this worker.
// Do not just delete sw.js: browsers that already have it could keep using it.
//
// What it does with each request:
//   the page itself     network first; the saved page only if the network is slow, down or erroring
//   app.js?v=, .css?v=  saved copy; a new ?v= number is a new file
//   fonts, img/dd       saved copy, for good. Never change these in place, use a new file name
//   other images        saved copy, checked for changes in the background about once an hour
//   *.json, other sites never touched
"use strict";

const OFF = false;

// github.io is shared with the owner's other projects, so only ever touch names with this prefix.
const PREFIX = "lol-climb-";
const APP = PREFIX + "app-1";
const ICONS = PREFIX + "icons-1";
const CHECKED = PREFIX + "checked-1";

const PAGE_WAIT = 400;
const RELOAD_WAIT = 3000;
const GIVE_UP = 15000;
const MAX_ICONS = 600;
const MINUTE = 60 * 1000;

const BASE = new URL("./", self.location.href);
const PAGE = BASE.href;

// Use the browser's own copy if it has one, however old, before going to the network.
const FROM_BROWSER = { cache: "force-cache" };

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const cacheName = (url) => (url.startsWith(BASE.href + "img/dd/") ? ICONS : APP);
const find = async (url) => (await caches.open(cacheName(url))).match(url, { ignoreVary: true });

// "page", "version", "forever", "loose", or "" for anything that is left alone.
function kindOf(href) {
  const url = new URL(href, BASE);
  if (url.origin !== BASE.origin || !url.pathname.startsWith(BASE.pathname)) return "";
  const path = url.pathname.slice(BASE.pathname.length);
  if (path === "" || path === "index.html") return "page";
  if (/^(img\/dd|fonts)\/.+\.\w+$/.test(path) && !path.endsWith(".json")) return "forever";
  if (/\.(js|css|png|svg|webp|ico)$/.test(path) && url.searchParams.has("v")) return "version";
  if (/^(img\/|favicon\.|apple-touch-icon).*\.(png|svg|webp|ico)$/.test(path)) return "loose";
  return "";
}

// How long ago the server sent this response. Unknown counts as very old.
function age(res) {
  const sent = Date.parse(res.headers.get("date") || "");
  return Number.isNaN(sent) ? Infinity : Date.now() - sent;
}

const isGood = (res) => res.status === 200 && res.type === "basic" && !res.redirected;

// Downloads a file and saves it. Two callers asking for the same file share one download.
// `saved` resolves to true once the whole file is stored.
const downloads = new Map();
function download(url, request, options) {
  let job = downloads.get(url);
  if (!job) {
    const res = fetch(request || url, options);
    const saved = res
      .then(async (r) => {
        if (!isGood(r)) return false;
        const copy = r.clone();
        await (await caches.open(cacheName(url))).put(url, copy);
        return true;
      })
      .catch(() => false)
      .then((ok) => {
        downloads.delete(url);
        return ok;
      });
    job = { res, saved };
    downloads.set(url, job);
  }
  return { res: job.res.then((r) => r.clone()), saved: job.saved };
}

// Saving a page and clearing old files must not overlap, so they take turns.
let turn = Promise.resolve();
const inTurn = (job) => (turn = turn.then(job).catch(() => {}));

const versionedIn = (html) =>
  Array.from(html.matchAll(/(?:src|href)="([^"]+)"/g), (m) => new URL(m[1], BASE).href)
    .filter((url) => kindOf(url) === "version");

// The page is only saved once every ?v= file it names is saved too, so a saved page always works.
async function savePage(res) {
  const html = await res.clone().text();
  const files = versionedIn(html);
  if (!files.some((url) => url.includes("/app.js?"))) return;
  for (const url of files) {
    if (await find(url)) continue;
    // The second try goes to the server: the browser's copy can be a saved error, or the visitor
    // may have left while the page's own download was running.
    if (!(await download(url, null, FROM_BROWSER).saved)
      && !(await download(url, null, { cache: "reload" }).saved)) return;
  }
  const saved = await find(PAGE);
  if (saved && (await saved.text()) === html) return;
  await (await caches.open(APP)).put(PAGE, res);
}

// The browser may answer its early request from its own 10 minute copy. Only a response the
// server sent just now can be trusted to show a new deploy.
async function pageFromNetwork(event) {
  const early = await Promise.race([
    Promise.resolve(event.preloadResponse).catch(() => null),
    wait(GIVE_UP),
  ]);
  if (early && Math.abs(age(early)) < 5000) return early;
  // A request that hangs would make later visits queue behind it, so it is dropped in the end.
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), GIVE_UP);
  try {
    return await fetch(event.request, { cache: "no-cache", signal: stop.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function servePage(event, network) {
  const saved = await find(PAGE).catch(() => null);
  if (!saved) return network;
  // Someone who presses reload or adds a ?query is looking for the newest page: wait longer.
  const eager = event.request.cache !== "default" || new URL(event.request.url).search;
  const working = network.then((res) => {
    if (res.status >= 500 || res.status === 429 || res.status === 403) throw new Error("server");
    return res;
  });
  return Promise.race([working, wait(eager ? RELOAD_WAIT : PAGE_WAIT).then(() => saved)])
    .catch(() => saved);
}

let iconsAdded = 0;
async function serveFile(event, url, kind) {
  const hit = await find(url).catch(() => null);
  if (hit) {
    if (kind === "loose" && age(hit) > 60 * MINUTE) {
      event.waitUntil(wait(3000).then(() => download(url, null, { cache: "no-cache" }).saved));
    }
    return hit;
  }
  const { res, saved } = download(url, event.request);
  event.waitUntil(saved);
  if (cacheName(url) === ICONS && ++iconsAdded % 50 === 0) event.waitUntil(saved.then(trimIcons));
  return res;
}

async function trimIcons() {
  const cache = await caches.open(ICONS);
  const keys = await cache.keys();
  for (const key of keys.slice(0, Math.max(0, keys.length - MAX_ICONS))) await cache.delete(key);
}

// Clears older ?v= copies. This waits for a page to finish loading, because a page that came
// from the saved copy may still be about to ask for its own, older files.
async function clearOldVersions(current) {
  const pathOf = (url) => url.split("?")[0];
  const cache = await caches.open(APP);
  const checked = await caches.open(CHECKED);
  const keep = new Map();
  const stored = (await cache.keys()).map((r) => r.url).filter((url) => kindOf(url) === "version");
  for (const url of stored.concat(current)) keep.set(pathOf(url), url);
  for (const url of stored) {
    if (keep.get(pathOf(url)) === url) continue;
    await cache.delete(url);
    await checked.delete(url);
  }
}

// If a visitor hits the site in the middle of a deploy, a new ?v= number could be saved with the
// old file inside. Each version is downloaded once more, 10+ minutes later, to rule that out.
async function checkOnce(files) {
  const checked = await caches.open(CHECKED);
  for (const url of files) {
    const hit = await find(url);
    if (!hit || age(hit) < 10 * MINUTE || (await checked.match(url))) continue;
    if (await download(url, null, { cache: "no-cache" }).saved) {
      await checked.put(url, new Response("1"));
    }
  }
}

// The page sends this once it is loaded and idle. `used` lists the files it loaded before this
// worker was running, so they normally come from the browser's own copy, not the network.
async function tidy({ page, used }) {
  if (!(await find(PAGE)) && kindOf(page) === "page") {
    const res = await fetch(page, FROM_BROWSER);
    if (isGood(res)) await savePage(res);
  }
  const files = used.filter((url) => ["version", "forever", "loose"].includes(kindOf(url)));
  for (let i = 0; i < files.length; i += 6) {
    await Promise.all(files.slice(i, i + 6).map(async (url) =>
      (await find(url)) || download(url, null, FROM_BROWSER).saved));
  }
  const saved = await find(PAGE);
  if (saved) {
    const current = versionedIn(await saved.text());
    await clearOldVersions(current);
    await checkOnce(current);
  }
  await trimIcons();
}

async function deleteCaches(keep) {
  for (const name of await caches.keys()) {
    if (name.startsWith(PREFIX) && !keep.includes(name)) await caches.delete(name);
  }
}

self.addEventListener("install", (event) => {
  // Safe to take over at once: saved files are looked up by exact address, so an open page
  // can never be handed another version's file.
  self.skipWaiting();
  // Lets newer Chromes send score requests straight out without waking this worker.
  if (!OFF && event.addRoutes) {
    try {
      event.addRoutes({
        condition: { urlPattern: new URLPattern({ pathname: BASE.pathname + "*.json", baseURL: BASE.href, search: "*" }) },
        source: "network",
      }).catch(() => {});
    } catch (err) {
      // Not supported in this form. The fetch handler below ignores these files anyway.
    }
  }
});

self.addEventListener("activate", (event) => {
  if (OFF) {
    event.waitUntil(deleteCaches([]).catch(() => {}).then(() => self.registration.unregister()));
    return;
  }
  event.waitUntil(Promise.all([
    deleteCaches([APP, ICONS, CHECKED]),
    self.registration.navigationPreload && self.registration.navigationPreload.enable(),
    self.clients.claim(),
  ]).catch(() => {}));
});

self.addEventListener("message", (event) => {
  const data = event.data;
  if (OFF || !data || data.type !== "page-idle" || !Array.isArray(data.used)) return;
  event.waitUntil(inTurn(() => tidy(data)));
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (OFF || request.method !== "GET" || request.headers.has("range")) return;
  const url = request.url.split("#")[0];
  const kind = kindOf(url);
  if (!kind || (kind === "page") !== (request.mode === "navigate")) return;

  if (kind === "page") {
    const network = pageFromNetwork(event);
    // Copy it before the browser starts reading it. Saving goes on even if the saved page was
    // shown, so the next visit gets the new one.
    event.waitUntil(network
      .then((res) => {
        if (!isGood(res)) return undefined;
        const copy = res.clone();
        return inTurn(() => savePage(copy));
      })
      .catch(() => {}));
    event.respondWith(servePage(event, network).catch(() => fetch(request)));
    return;
  }
  event.respondWith(serveFile(event, url, kind).catch(() => fetch(request)));
});
