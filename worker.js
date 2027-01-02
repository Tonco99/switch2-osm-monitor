const MAX_UPDATE_AGE_SEC = 180;
const MAX_ASINS_IT = 8;
const MAX_ASINS_OTHER = 4;
const MAX_INDIVIDUAL_CARDS = 3;
const GH_TIMEOUT_MS = 15000;
const DEFAULT_BRANCH = "self-hosted";
const RECENT_UPDATES = new Map();
const RECENT_SCANS = new Map();

const BASE_FILTERS = {
  venditore: ["amazon", "fba", "tutti"],
  formato: ["console", "bundle", "tutti"],
  condizione: ["nuovo", "usato", "tutti"],
  verificati: ["on", "off"],
};

const GENERIC_ADD_STOPWORDS = new Set([
  "console",
  "decoder",
  "ricevitore",
  "edizione",
  "versione",
  "nuovo",
  "nuova",
  "con",
  "per",
  "del",
  "della",
  "dei",
  "delle",
  "gli",
  "una",
  "uno",
]);

const STORE_FLAGS = { IT: "🇮🇹", FR: "🇫🇷", DE: "🇩🇪", ES: "🇪🇸" };
const BOT_COMMANDS_MENU = [
  { command: "lista", description: "Catalogo e soglie attive" },
  { command: "info", description: "Dettagli e ASIN di un prodotto (ID)" },
  { command: "offerte", description: "Offerte sotto soglia" },
  { command: "stato", description: "Stato scansioni, runner e store" },
  { command: "scansiona", description: "Avvia subito una scansione" },
  { command: "scopri", description: "Cerca nuovi ASIN (ID)" },
  { command: "aggiungi", description: "Aggiungi prodotto (Nome | soglia | bundle)" },
  { command: "soglia", description: "Imposta soglie (ID [var] solo [bundle])" },
  { command: "segui", description: "Fissa e segui ASIN (ID ASIN [STORE])" },
  { command: "sfissa", description: "Rimuovi blocco fisso ASIN (ID ASIN)" },
  { command: "ignora", description: "Ignora ASIN (ID ASIN)" },
  { command: "rimuovi", description: "Rimuovi prodotto (ID)" },
  { command: "aiuto", description: "Guida completa ai comandi" },
];

function ghBranch(env) {
  return String(env?.GITHUB_BRANCH || DEFAULT_BRANCH).trim() || DEFAULT_BRANCH;
}

function escHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function canonicalUrl(storeCode, asin) {
  return `https://www.amazon.${String(storeCode || "it").toLowerCase()}/dp/${String(asin || "").toUpperCase()}`;
}

function getConfirmedDeals(data) {
  return (data?.items || []).filter(
    (x) => x.alert && x.price_status === "confirmed" && !x.stale
  );
}

function storeCap(store, settings = {}) {
  const st = String(store || "").toUpperCase();
  if (settings?.max_asins_by_store && Object.hasOwn(settings.max_asins_by_store, st)) {
    return Math.max(1, Number(settings.max_asins_by_store[st]));
  }
  if (st === "IT") {
    return Math.max(1, Number(settings?.max_asins_it ?? MAX_ASINS_IT));
  }
  return Math.max(1, Number(settings?.max_asins_other ?? MAX_ASINS_OTHER));
}

function getStoreAsins(p, store) {
  const st = String(store || "").toUpperCase();
  const ignored = new Set(
    (p.ignored_asins || []).map((a) => String(a).toUpperCase()).filter(Boolean)
  );
  const raw =
    p.asins_by_store && typeof p.asins_by_store === "object"
      ? p.asins_by_store[st] || []
      : p.asins || [];
  return [
    ...new Set(
      raw.map((a) => String(a).toUpperCase()).filter((a) => a && !ignored.has(a))
    ),
  ];
}

function storePinnedAsins(p, store, pStores) {
  const st = String(store || "").toUpperCase();
  const ignored = new Set(
    (p.ignored_asins || []).map((a) => String(a).toUpperCase()).filter(Boolean)
  );
  const pinned = [
    ...new Set(
      (p.pinned_asins || [])
        .map((a) => String(a).toUpperCase())
        .filter((a) => a && !ignored.has(a))
    ),
  ];
  const byStore = p.asins_by_store;
  if (!byStore || typeof byStore !== "object") {
    return pinned;
  }
  const allAssigned = new Set();
  for (const s of pStores) {
    for (const a of byStore[s] || []) {
      if (a) allAssigned.add(String(a).toUpperCase());
    }
  }
  const stAssigned = new Set(
    (byStore[st] || []).map((a) => String(a).toUpperCase()).filter(Boolean)
  );
  return pinned.filter((a) => stAssigned.has(a) || !allAssigned.has(a));
}

function enforceAsinCap(p, settings = {}, storesMap = { IT: {}, FR: {}, DE: {}, ES: {} }) {
  const ignored = new Set(
    (p.ignored_asins || []).map((a) => String(a).toUpperCase()).filter(Boolean)
  );
  p.ignored_asins = [...ignored].sort();

  const pinned = [
    ...new Set(
      (p.pinned_asins || [])
        .map((a) => String(a).toUpperCase())
        .filter((a) => a && !ignored.has(a))
    ),
  ];
  p.pinned_asins = pinned;

  const pStores = (p.stores || Object.keys(storesMap))
    .map((s) => String(s).toUpperCase())
    .filter((s) => Object.hasOwn(storesMap, s));
  const legacyAsins = [
    ...new Set(
      (p.asins || [])
        .map((a) => String(a).toUpperCase())
        .filter((a) => a && !ignored.has(a))
    ),
  ];
  const hasByStore = p.asins_by_store && typeof p.asins_by_store === "object";
  const normalized = {};

  for (const st of pStores) {
    const cap = storeCap(st, settings);
    const stPinned = storePinnedAsins(p, st, pStores).slice(0, cap);
    const stPinnedSet = new Set(stPinned);
    const sourceList = hasByStore ? p.asins_by_store[st] || [] : legacyAsins;
    const others = [
      ...new Set(
        sourceList
          .map((a) => String(a).toUpperCase())
          .filter((a) => a && !ignored.has(a) && !stPinnedSet.has(a))
      ),
    ];
    const remSlots = Math.max(0, cap - stPinned.length);
    normalized[st] = [...stPinned, ...(remSlots > 0 ? others.slice(-remSlots) : [])];
  }

  p.asins_by_store = normalized;
  const unionAsins = [];
  for (const st of pStores) {
    for (const a of normalized[st] || []) {
      if (!unionAsins.includes(a)) unionAsins.push(a);
    }
  }
  p.asins = unionAsins;
}

async function timingSafeEqualStr(a, b) {
  if (!a || !b) return false;
  const enc = new TextEncoder();
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(a)),
    crypto.subtle.digest("SHA-256", enc.encode(b)),
  ]);
  return crypto.subtle.timingSafeEqual(ha, hb);
}

async function verifyGitHubSignature(rawBody, signatureHeader, secret) {
  if (!rawBody || !signatureHeader || !secret) return false;
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign("HMAC", key, enc.encode(rawBody));
  const hex = [...new Uint8Array(sigBuf)]
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return timingSafeEqualStr(`sha256=${hex}`, signatureHeader);
}

function authorizedChats(env) {
  return new Set(
    String(env.TELEGRAM_CHAT_ID || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
  );
}

async function hasDuplicateKey(memMap, cacheNamespace, rawId) {
  if (!rawId) return false;
  const idKey = String(rawId);
  const now = Date.now();
  for (const [k, exp] of memMap.entries()) {
    if (exp <= now) memMap.delete(k);
  }
  if (memMap.has(idKey)) return true;

  if (typeof caches === "undefined") return false;
  try {
    const cache = caches.default;
    const req = new Request(`https://dedup.internal/${cacheNamespace}/${idKey}`);
    const hit = await cache.match(req);
    return Boolean(hit);
  } catch {
    return false;
  }
}

async function markDuplicateKey(memMap, cacheNamespace, rawId, ttlSec = 300) {
  if (!rawId) return;
  const idKey = String(rawId);
  memMap.set(idKey, Date.now() + ttlSec * 1000);
  if (memMap.size > 500) {
    const oldestKey = memMap.keys().next().value;
    if (oldestKey) memMap.delete(oldestKey);
  }

  if (typeof caches === "undefined") return;
  try {
    const cache = caches.default;
    const req = new Request(`https://dedup.internal/${cacheNamespace}/${idKey}`);
    await cache.put(
      req,
      new Response("1", { headers: { "Cache-Control": `max-age=${ttlSec}` } })
    );
  } catch {
    // Fallback su memMap già registrato sopra
  }
}

async function isDuplicateKey(memMap, cacheNamespace, rawId, ttlSec = 300) {
  if (await hasDuplicateKey(memMap, cacheNamespace, rawId)) return true;
  await markDuplicateKey(memMap, cacheNamespace, rawId, ttlSec);
  return false;
}

function b64EncodeUtf8(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

function b64DecodeUtf8(b64) {
  const bin = atob(b64.replace(/\n/g, ""));
  const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
  return new TextDecoder().decode(bytes);
}

function ghHeaders(env) {
  return {
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "cloudflare-telegram-bridge",
    "Content-Type": "application/json",
  };
}

/**
 * @param {string} url
 * @param {RequestInit} [opts]
 */
function ghFetch(url, opts = {}) {
  return fetch(url, {
    ...opts,
    signal: opts.signal || AbortSignal.timeout(GH_TIMEOUT_MS),
  });
}

/**
 * @param {Record<string, any>} env
 * @param {string} path
 */
async function ghGetJson(env, path) {
  const branch = encodeURIComponent(ghBranch(env));
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}?ref=${branch}`;
  const res = await ghFetch(url, { headers: ghHeaders(env), cache: "no-store" });
  if (res.status === 404) return { json: null, sha: null };
  if (!res.ok) throw new Error(`GitHub GET ${path}: ${res.status}`);
  const body = await res.json();
  if (body && typeof body.content === "string" && body.content.length > 0) {
    return { json: JSON.parse(b64DecodeUtf8(body.content)), sha: body.sha };
  }
  const rawRes = await ghFetch(url, {
    headers: {
      ...ghHeaders(env),
      Accept: "application/vnd.github.raw+json",
    },
    cache: "no-store",
  });
  if (!rawRes.ok) throw new Error(`GitHub RAW GET ${path}: ${rawRes.status}`);
  return { json: await rawRes.json(), sha: body?.sha || null };
}

/**
 * @param {Record<string, any>} env
 * @param {string} path
 * @param {unknown} obj
 * @param {string | null | undefined} sha
 * @param {string} message
 */
async function ghPutJson(env, path, obj, sha, message) {
  const content = b64EncodeUtf8(JSON.stringify(obj, null, 1) + "\n");
  /** @type {{ message: string, content: string, branch: string, sha?: string }} */
  const payload = { message, content, branch: ghBranch(env) };
  if (sha) payload.sha = sha;
  const res = await ghFetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`,
    {
      method: "PUT",
      headers: ghHeaders(env),
      body: JSON.stringify(payload),
    }
  );
  if (res.status === 409) {
    throw Object.assign(new Error("CONFLICT_409"), { status: 409 });
  }
  if (!res.ok) throw new Error(`GitHub PUT ${path}: ${res.status}`);
}

async function mutateProductsWithRetry(env, mutatorFn, commitMsg, maxRetries = 3) {
  for (let attempt = 0; attempt < maxRetries; attempt++) {
    const { json: current, sha } = await ghGetJson(env, "data/products.json");
    if (!current) {
      throw new Error(`Impossibile leggere data/products.json su branch ${ghBranch(env)}`);
    }
    const res = mutatorFn(current);
    if (!res.ok) return { ...res, cfg: current };
    try {
      await ghPutJson(env, "data/products.json", current, sha, commitMsg);
      return { ...res, cfg: current };
    } catch (err) {
      if (err.status === 409 && attempt < maxRetries - 1) continue;
      throw err;
    }
  }
  throw new Error("Conflitto persistente su data/products.json (409)");
}

/**
 * @param {Record<string, any>} env
 * @param {string} method
 * @param {Record<string, any>} body
 */
async function tgCall(env, method, body) {
  if (!env.TELEGRAM_BOT_TOKEN) return null;
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok && body.parse_mode && body.text) {
    /** @type {Record<string, any>} */
    const fallback = { ...body, text: body.text.replace(/<[^>]+>/g, "") };
    delete fallback.parse_mode;
    return fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fallback),
    });
  }
  return res;
}

function splitHtmlBlocks(text, maxLen = 3800) {
  if (text.length <= maxLen) return [text];
  const blocks = text.split("\n\n");
  const chunks = [];
  let cur = "";
  for (const block of blocks) {
    const candidate = cur ? `${cur}\n\n${block}` : block;
    if (candidate.length <= maxLen) {
      cur = candidate;
      continue;
    }
    if (cur) {
      chunks.push(cur);
      cur = "";
    }
    if (block.length <= maxLen) {
      cur = block;
      continue;
    }
    for (const line of block.split("\n")) {
      const lineCand = cur ? `${cur}\n${line}` : line;
      if (lineCand.length <= maxLen) {
        cur = lineCand;
      } else {
        if (cur) chunks.push(cur);
        cur = line.slice(0, maxLen);
      }
    }
  }
  if (cur) chunks.push(cur);
  return chunks;
}

async function sendReply(env, chatId, text, replyMarkup = null, silent = false) {
  const chunks = splitHtmlBlocks(text);
  let allOk = true;
  for (let i = 0; i < chunks.length; i++) {
    const isLast = i === chunks.length - 1;
    /** @type {Record<string, any>} */
    const payload = {
      chat_id: chatId,
      text: chunks[i],
      parse_mode: "HTML",
      disable_notification: silent,
      disable_web_page_preview: true,
    };
    if (replyMarkup && isLast) payload.reply_markup = replyMarkup;
    const res = await tgCall(env, "sendMessage", payload);
    if (!res || !res.ok) allOk = false;
  }
  return allOk;
}

async function broadcastToAllChats(env, text, replyMarkup = null, silent = false) {
  const chats = [...authorizedChats(env)];
  if (!chats.length) return true;
  let allOk = true;
  for (const chatId of chats) {
    const ok = await sendReply(env, chatId, text, replyMarkup, silent);
    if (!ok) allOk = false;
  }
  return allOk;
}

async function editOrSendReply(env, chatId, messageId, text, replyMarkup = null) {
  const chunks = splitHtmlBlocks(text);
  if (messageId && chunks.length === 1) {
    /** @type {Record<string, any>} */
    const payload = {
      chat_id: chatId,
      message_id: messageId,
      text: chunks[0],
      parse_mode: "HTML",
      disable_web_page_preview: true,
    };
    if (replyMarkup) payload.reply_markup = replyMarkup;
    const res = await tgCall(env, "editMessageText", payload);
    if (res && res.ok) return;
  }
  await sendReply(env, chatId, text, replyMarkup);
}

function listKeyboard(products) {
  const rows = [];
  const infoBtns = (products || []).map((p) => ({
    text: `📦 ${p.id}`,
    callback_data: `inline:/info ${p.id}`,
  }));
  for (let i = 0; i < infoBtns.length; i += 2) {
    rows.push(infoBtns.slice(i, i + 2));
  }
  rows.push([
    { text: "🏷️ Offerte", callback_data: "cmd:/offerte" },
    { text: "🔄 Scansiona ora", callback_data: "cmd:/scansiona" },
  ]);
  const toggles = (products || []).map((p) =>
    p.paused
      ? { text: `▶️ Riprendi ${p.id}`, callback_data: `inline:/riprendi ${p.id}` }
      : { text: `⏸️ Pausa ${p.id}`, callback_data: `inline:/pausa ${p.id}` }
  );
  for (let i = 0; i < toggles.length; i += 2) {
    rows.push(toggles.slice(i, i + 2));
  }
  return { inline_keyboard: rows };
}

function infoKeyboard(p) {
  const toggleBtn = p.paused
    ? { text: "▶️ Riprendi", callback_data: `inline:/riprendi ${p.id}` }
    : { text: "⏸️ Pausa", callback_data: `inline:/pausa ${p.id}` };
  return {
    inline_keyboard: [
      [
        { text: "🔍 Scopri ASIN", callback_data: `cmd:/scopri ${p.id}` },
        toggleBtn,
      ],
      [
        { text: "🗑️ Rimuovi", callback_data: `cmd:/rimuovi ${p.id}` },
        { text: "‹ Indietro", callback_data: "inline:/lista" },
      ],
    ],
  };
}

/**
 * @param {Record<string, any>} env
 * @param {boolean} summaryOn
 */
function statusKeyboard(env, summaryOn) {
  const toggleRecap = summaryOn
    ? { text: "🔔 Recap: ON", callback_data: "inline:/riepilogo off" }
    : { text: "🔕 Silenzia recap", callback_data: "inline:/riepilogo on" };
  /** @type {Array<Array<{ text: string, callback_data?: string, url?: string }>>} */
  const rows = [
    [toggleRecap, { text: "🔄 Scansiona ora", callback_data: "cmd:/scansiona" }],
  ];
  const dashUrl = String(env.DASHBOARD_URL || "").trim();
  if (dashUrl) {
    rows.push([{ text: "🌐 Apri Dashboard", url: dashUrl }]);
  }
  return { inline_keyboard: rows };
}

function offerKeyboard(x) {
  const storeCode = String(x.store || "it").toLowerCase();
  const domainLbl = `Amazon.${storeCode}`;
  const url = x.url || canonicalUrl(storeCode, x.asin);
  /** @type {Array<{ text: string, url?: string, callback_data?: string }>} */
  const row = [{ text: `🛒 Apri su ${domainLbl}`, url }];
  if (x.product && x.asin) {
    row.push({
      text: "🚫 Ignora ASIN",
      callback_data: `cmd:/ignora ${x.product} ${x.asin}`,
    });
  }
  return { inline_keyboard: [row] };
}

function formatHelpHtml() {
  return (
    "🤖 <b>Guida PriceTracker</b>\n\n" +
    "<b>Consultazione</b>\n" +
    "• /lista — Catalogo e soglie attive\n" +
    "• /info <code>ID</code> — Dettagli, filtri e ASIN\n" +
    "• /offerte — Offerte confermate sotto soglia\n" +
    "• /stato — Stato scansioni, runner e store\n\n" +
    "<b>Azioni e Catalogo</b>\n" +
    "• /scansiona — Avvia subito una scansione\n" +
    "• /scopri <code>ID</code> — Cerca nuovi ASIN\n" +
    "• /aggiungi <code>Nome | soglia | bundle</code>\n" +
    "• /soglia <code>ID [var] solo [bundle]</code>\n" +
    "• /segui <code>ID ASIN [STORE]</code> · /sfissa <code>ID ASIN</code> · /ignora <code>ID ASIN</code>\n" +
    "• /rimuovi <code>ID</code> — Elimina prodotto\n\n" +
    "<blockquote expandable><b>Comandi avanzati ed esempi</b>\n" +
    "• <code>/filtro ID condizione nuovo|usato|tutti</code>\n" +
    "• <code>/filtro ID venditore amazon|fba|tutti</code>\n" +
    "• <code>/filtro ID formato console|bundle|tutti</code>\n" +
    "• <code>/filtro ID verificati on|off</code>\n" +
    "• <code>/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>\n" +
    "• <code>/includi ID kw1,kw2</code> · <code>/escludi ID kw1,kw2</code>\n" +
    "• <code>/negozi ID IT,FR,DE,ES</code> · <code>/min ID valore</code>\n" +
    "• <code>/pausa ID</code> · <code>/riprendi ID</code> · <code>/riepilogo on|off</code></blockquote>"
  );
}

function storeMetricDetail(m) {
  if (!m || typeof m !== "object") return "";
  const notes = [];
  const readC = Number(m.read || 0);
  const pagesC = Number(m.pages || 0);
  const pausedC = Number(m.paused_asins || 0);
  if (pagesC > 0) notes.push(`${readC}/${pagesC} pag`);
  if (m.geo_ok) notes.push("geo✓");
  if (pausedC > 0) notes.push(`${pausedC} in pausa`);
  const errBits = [];
  if (m.http_403) errBits.push(`403×${m.http_403}`);
  if (m.http_429) errBits.push(`429×${m.http_429}`);
  if (m.http_503) errBits.push(`503×${m.http_503}`);
  if (m.waf_blocks) errBits.push(`WAF×${m.waf_blocks}`);
  if (m.net_errors) errBits.push(`net×${m.net_errors}`);
  if (errBits.length) {
    notes.push(errBits.join(","));
  } else if (m.last_error && ["blocked", "partial", "skipped"].includes(m.status)) {
    notes.push(String(m.last_error));
  }
  return notes.length ? ` (${notes.join(" · ")})` : "";
}

function formatStoreBadges(storeStatus, storesMap, storeMetrics = null) {
  const badgeMap = {
    ok: "🟢 OK",
    partial: "🟡 Parziale",
    warn: "🟡 Parziale",
    skipped: "⚪ Saltato",
    blocked: "🔴 Bloccato",
  };
  const keys = Object.keys(storesMap || STORE_FLAGS);
  const parts = [];
  for (const code of keys) {
    const st = storeStatus?.[code];
    if (!st) continue;
    const flag = storesMap?.[code]?.flag || STORE_FLAGS[code] || "";
    const detail = storeMetricDetail(storeMetrics?.[code]);
    parts.push(`${flag} ${code}: ${badgeMap[st] || escHtml(st)}${escHtml(detail)}`);
  }
  return parts.join(" · ");
}

function formatScanAge(utcStr) {
  if (!utcStr) return "mai eseguita";
  const iso = String(utcStr).replace(" UTC", "Z").replace(" ", "T");
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return escHtml(utcStr);
  const mins = Math.max(0, Math.floor((Date.now() - ts) / 60000));
  if (mins < 60) return `${mins} min fa`;
  const hrs = Math.floor(mins / 60);
  return `${hrs}h ${mins % 60}m fa`;
}

function formatThresholds(soglie) {
  const entries = Object.entries(soglie || {});
  if (!entries.length) return "nessuna";
  if (entries.length === 1 && entries[0][0] === "base") {
    const [solo, bundle] = entries[0][1];
    return solo === bundle
      ? `<b>${solo} €</b>`
      : `<b>${solo} €</b> solo · <b>${bundle} €</b> bundle`;
  }
  return entries
    .map(([v, [solo, bundle]]) =>
      solo === bundle
        ? `${escHtml(v)} <b>${solo} €</b>`
        : `${escHtml(v)} <b>${solo}/${bundle} €</b>`
    )
    .join(" · ");
}

function formatProductSlim(p, settings, storesMap) {
  const statusIcon = p.paused ? "⏸️" : "🟢";
  const pausedTag = p.paused ? " <i>(in pausa)</i>" : "";
  const soglieTxt = formatThresholds(p.soglie);
  const pStores = (p.stores || []).map((s) => String(s).toUpperCase());
  const storeCounts = pStores
    .map((s) => {
      const flag = storesMap?.[s]?.flag || STORE_FLAGS[s] || "";
      const cnt = getStoreAsins(p, s).length;
      const cap = storeCap(s, settings);
      return `${flag}${s} <b>${cnt}/${cap}</b>`;
    })
    .join(" · ");
  const base = { venditore: "tutti", formato: "tutti", condizione: "nuovo", verificati: "off", ...(p.filters || {}) };
  const filtTxt = Object.entries(base)
    .map(([k, v]) => `${k} <b>${escHtml(v)}</b>`)
    .join(" · ");
  const rulesEntries = Object.entries(p.regole || {});
  const rulesLine = rulesEntries.length
    ? `\n• Regole: ${rulesEntries
        .map(([k, v]) => `<b>${escHtml(k)}</b>=${escHtml(v.mode || "on")}${v.trust_saved ? " (trust)" : ""}`)
        .join(" · ")}`
    : "";

  return (
    `${statusIcon} <b>${escHtml(p.id)}</b> — ${escHtml(p.name)}${pausedTag}\n` +
    `• Soglie (min <code>${p.min ?? 0}€</code>): ${soglieTxt}\n` +
    `• Store ASIN: ${storeCounts || "—"}\n` +
    `• Filtri: ${filtTxt}${rulesLine}`
  );
}

function formatProductDetail(p, settings, storesMap) {
  const base = formatProductSlim(p, settings, storesMap);
  const pStores = (p.stores || []).map((s) => String(s).toUpperCase());
  const pinned = p.pinned_asins || [];
  const ignored = p.ignored_asins || [];
  const inc = p.include || [];
  const exc = p.exclude || [];
  const lines = [base];
  for (const st of pStores) {
    const flag = storesMap?.[st]?.flag || STORE_FLAGS[st] || "";
    const stAsins = getStoreAsins(p, st);
    lines.push(
      `• ${flag} ${st} (${stAsins.length}/${storeCap(st, settings)}): <code>${stAsins.length ? escHtml(stAsins.join(", ")) : "nessuno"}</code>`
    );
  }
  lines.push(
    `• ASIN fissati: <code>${pinned.length ? escHtml(pinned.join(", ")) : "nessuno"}</code>`,
    `• ASIN ignorati: <code>${ignored.length ? escHtml(ignored.join(", ")) : "nessuno"}</code>`,
    `• Includi: <code>${inc.length ? escHtml(inc.join(", ")) : "-"}</code>`,
    `• Escludi: <code>${exc.length ? escHtml(exc.join(", ")) : "-"}</code>`
  );
  for (const [rname, rule] of Object.entries(p.regole || {})) {
    const mKws = (rule.match || []).join(", ") || "-";
    const rKws = (rule.reject || []).join(", ") || "-";
    lines.push(`• Regola <b>${escHtml(rname)}</b>: +[${escHtml(mKws)}] / -[${escHtml(rKws)}]`);
  }
  return lines.join("\n");
}

function formatCatalogMessage(cfg) {
  const products = cfg?.products || [];
  const settings = cfg?.settings || {};
  if (!products.length) {
    return "Nessun prodotto configurato. Usa <code>/aggiungi Nome | soglia</code>.";
  }
  const header = `📋 <b>Catalogo monitorato (${products.length} prodotti)</b>`;
  const cards = products.map((p) => formatProductSlim(p, settings, cfg?.stores));
  return `${header}\n\n${cards.join("\n\n")}`;
}

function formatSellerDisplay(x) {
  const sellers = { amazon: "Amazon", fba: "FBA (Sped. Amazon)", third: "Terzi", unknown: "n.d." };
  const baseLbl = sellers[x.seller_type] || x.seller_type || "n.d.";
  const rawName = String(x.seller_name || "").trim();
  if (rawName && rawName.toLowerCase() !== baseLbl.toLowerCase()) {
    return `${baseLbl} (${rawName})`;
  }
  return baseLbl;
}

function formatOfferHtml(x, prod) {
  const head = x.price_status === "confirmed" ? "★ <b>OFFERTA CONFERMATA</b>" : "⚠️ <b>PREZZO STIMATO</b>";
  const flag = x.flag || STORE_FLAGS[x.store] || "";
  const domain = `Amazon.${String(x.store || "").toLowerCase()}`;
  const priceStr = typeof x.price === "number" ? `${x.price.toFixed(2)} €` : "n.d.";
  const targetStr = typeof x.target === "number" ? `${x.target.toFixed(2)} €` : "n.d.";
  let priceLine = `💰 <b>${priceStr}</b>`;
  if (typeof x.price === "number" && typeof x.target === "number" && x.target > 0) {
    const diff = x.target - x.price;
    const pct = (diff / x.target) * 100;
    priceLine +=
      diff >= 0
        ? ` <s>${targetStr}</s> (<b>-${diff.toFixed(2)} €</b> · -${pct.toFixed(1)}%)`
        : ` (soglia ${targetStr})`;
  }
  if (typeof x.prev_price === "number" && Math.abs(x.prev_price - x.price) >= 0.01) {
    const deltaPrev = x.price - x.prev_price;
    priceLine += ` · prec. <code>${x.prev_price.toFixed(2)} €</code> (${deltaPrev > 0 ? "+" : ""}${deltaPrev.toFixed(2)} €)`;
  }

  const condMap = { new: "Nuovo", used: "Usato", unknown: "n.d." };
  const condLbl = condMap[x.condition] || "n.d.";
  const sellerLbl = formatSellerDisplay(x);
  const metaLines = [
    `Formato: <b>${x.bundle ? "Bundle" : "Singolo"}</b> · Condizione: <b>${escHtml(condLbl)}</b>`,
    `Venditore: <b>${escHtml(sellerLbl)}</b>`,
  ];
  const ruleLabels = prod?.labels?.rules || {};
  for (const [k, v] of Object.entries(x.tags || {})) {
    const lbl = ruleLabels[k]?.[v] || v;
    metaLines.push(`${escHtml(k.charAt(0).toUpperCase() + k.slice(1))}: <b>${escHtml(lbl)}</b>`);
  }
  if (x.asin) {
    metaLines.push(`ASIN: <code>${escHtml(String(x.asin).toUpperCase())}</code>`);
  }

  return (
    `${head} · ${flag} ${escHtml(domain)}\n` +
    `<b>${escHtml(x.title)}</b>\n` +
    `${priceLine}\n` +
    `<blockquote>${metaLines.join("\n")}</blockquote>`
  );
}

function formatGroupedOffersHtml(offers, prodById) {
  const header = `★ <b>${offers.length} OFFERTE CONFERMATE SOTTO SOGLIA</b>`;
  const blocks = offers.map((x, idx) => {
    const flag = x.flag || STORE_FLAGS[x.store] || "";
    const storeCode = String(x.store || "it").toLowerCase();
    const url = escHtml(x.url || canonicalUrl(storeCode, x.asin));
    const pname = escHtml(prodById[x.product]?.name || x.product || "");
    const priceStr = typeof x.price === "number" ? `${x.price.toFixed(2)} €` : "n.d.";
    const targetStr = typeof x.target === "number" ? `${x.target.toFixed(2)} €` : "n.d.";
    const diff = Number(x.target || 0) - Number(x.price || 0);
    const diffTxt = diff >= 0 ? ` (-${diff.toFixed(2)} €)` : "";
    const sellerLbl = escHtml(formatSellerDisplay(x));
    return (
      `${idx + 1}. ${flag} <b>${pname}</b> · <b>${priceStr}</b> <s>${targetStr}</s>${diffTxt}\n` +
      `   <a href="${url}">${escHtml(x.title || x.asin)}</a>\n` +
      `   <code>${escHtml(String(x.asin || "").toUpperCase())}</code> · ${x.bundle ? "Bundle" : "Singolo"} · ${sellerLbl}`
    );
  });
  return `${header}\n\n${blocks.join("\n\n")}`;
}

function formatDiscoveredAsinHtml(d) {
  const flag = d.flag || STORE_FLAGS[d.store] || "";
  const storeCode = String(d.store || "").toLowerCase();
  const priceStr = typeof d.price === "number" ? `${d.price.toFixed(2)} €` : "Non disponibile";
  const prodName = escHtml(d.product_name || d.product || "");
  const meta = [
    `Prodotto: <b>${prodName}</b> · Variante: <b>${escHtml(d.variant || "base")}</b>`,
    `Prezzo rilevato: <b>${priceStr}</b> · Venditore: <b>${escHtml(formatSellerDisplay(d))}</b>`,
    `ASIN: <code>${escHtml(String(d.asin || "").toUpperCase())}</code>`,
  ];
  return (
    `🆕 <b>Nuovo ASIN tracciato</b> · ${flag} Amazon.${escHtml(storeCode)}\n` +
    `<b>${escHtml(d.title || "")}</b>\n` +
    `<blockquote>${meta.join("\n")}</blockquote>`
  );
}

function formatGroupedDiscoveriesHtml(discovered) {
  const header = `🆕 <b>${discovered.length} nuovi ASIN tracciati</b>`;
  const blocks = discovered.map((d, idx) => {
    const flag = d.flag || STORE_FLAGS[d.store] || "";
    const storeCode = String(d.store || "it").toLowerCase();
    const url = escHtml(d.url || canonicalUrl(storeCode, d.asin));
    const priceStr = typeof d.price === "number" ? `${d.price.toFixed(2)} €` : "n.d.";
    const prodName = escHtml(d.product_name || d.product || "");
    return (
      `${idx + 1}. ${flag} <b>${prodName}</b> · <b>${priceStr}</b>\n` +
      `   <a href="${url}">${escHtml(d.title || d.asin)}</a>\n` +
      `   <code>${escHtml(String(d.asin || "").toUpperCase())}</code> · ${escHtml(formatSellerDisplay(d))}`
    );
  });
  return `${header}\n\n${blocks.join("\n\n")}`;
}

function formatScanRecapHtml(data, cfg) {
  const timeMatch = String(data?.updated_at || "").match(/(\d{2}:\d{2})\s*UTC/);
  const timeStr = timeMatch ? `${timeMatch[1]} UTC` : escHtml(data?.updated_at || "");
  const elapsedTxt = data?.elapsed_s ? ` (${Number(data.elapsed_s)}s)` : "";
  const stLine = formatStoreBadges(data?.store_status, cfg?.stores, data?.store_metrics);

  if (data?.watchdog_active) {
    const lines = [
      `⚠️ <b>Watchdog IP · Recap scansione</b> · ${timeStr}${elapsedTxt}`,
      "• Stato: anti-bot Amazon attivo su tutti gli store (pausa cautelativa 6h)",
    ];
    if (stLine) lines.push(`• Store: ${stLine}`);
    return lines.join("\n");
  }

  const activeDeals = getConfirmedDeals(data);
  const prodById = Object.fromEntries((cfg?.products || []).map((p) => [p.id, p]));
  const lines = [
    `📊 <b>Recap scansione</b> · ${timeStr}${elapsedTxt}`,
    `• Copertura: <code>${data?.read ?? 0}/${data?.pages ?? 0}</code> pagine · <code>${data?.active_products ?? 0}/${data?.total_products ?? 0}</code> prodotti`,
    `• Offerte confermate: <b>${activeDeals.length}</b>`,
  ];
  activeDeals.slice(0, 6).forEach((x, idx) => {
    const pname = prodById[x.product]?.name || x.product;
    const diff = Number(x.price) - Number(x.target);
    lines.push(
      `  ${idx + 1}. ${x.flag || STORE_FLAGS[x.store] || ""} ${escHtml(pname)} — <b>${Number(x.price).toFixed(2)} €</b> (${diff >= 0 ? "+" : ""}${diff.toFixed(2)} €)`
    );
  });
  if (stLine) lines.push(`• Store: ${stLine}`);
  const discs = Array.isArray(data?.discovered_asins) ? data.discovered_asins : [];
  if (discs.length) {
    const notes = discs
      .slice(0, 4)
      .map((d) => `${d.product}[${d.store}]: +${d.asin}`);
    lines.push(`• Nuovi ASIN: ${notes.map((n) => `<code>${escHtml(n)}</code>`).join(", ")}`);
  }
  return lines.join("\n");
}

function slugifyId(name, existingIds) {
  const base =
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 24) || "prod";
  if (!existingIds.has(base)) return base;
  let idx = 2;
  while (existingIds.has(`${base}-${idx}`)) idx++;
  return `${base}-${idx}`;
}

function extractAddKeywords(name) {
  const rawTokens = name.toLowerCase().match(/[a-z0-9àèéìòù]+/g) || [];
  const filtered = rawTokens.filter(
    (w) => (w.length >= 2 || /^\d+$/.test(w)) && !GENERIC_ADD_STOPWORDS.has(w)
  );
  const chosen = filtered.length ? filtered : rawTokens.filter((w) => w.length >= 2);
  return [...new Set(chosen)].slice(0, 4);
}

function applyEdgeConfigCommand(cmd, args, argStr, cfg) {
  const products = (cfg.products = cfg.products || []);
  cfg.settings = cfg.settings || {};
  const maxProducts = Number(cfg.settings?.max_products ?? 0);
  const storesMap = cfg.stores || { IT: {}, FR: {}, DE: {}, ES: {} };

  if (cmd === "/riepilogo") {
    const val = (args[0] || "").toLowerCase();
    if (!["on", "off"].includes(val)) {
      return { ok: false, reply: "Uso: <code>/riepilogo on|off</code>" };
    }
    cfg.settings.summary = val === "on";
    return { ok: true, summary: cfg.settings.summary, reply: `Riepilogo automatico: <b>${val}</b>` };
  }

  if (cmd === "/scansiona") {
    cfg.settings.pending_scan = true;
    return {
      ok: true,
      reply: "⏳ Scansione Amazon accodata per il server locale (avvio entro ~1 min)...",
    };
  }

  if (cmd === "/aggiungi") {
    if (maxProducts > 0 && products.length >= maxProducts) {
      return { ok: false, reply: `Massimo ${maxProducts} prodotti: usa prima /rimuovi` };
    }
    const parts = argStr.split("|").map((s) => s.trim());
    const name = parts[0] || "";
    const solo = Number(String(parts[1] || "").replace(",", "."));
    const bundle = parts[2] ? Number(String(parts[2]).replace(",", ".")) : solo;
    const words = extractAddKeywords(name);
    if (
      !words.length ||
      !Number.isFinite(solo) ||
      solo <= 0 ||
      !Number.isFinite(bundle) ||
      bundle <= 0
    ) {
      return { ok: false, reply: "Uso: <code>/aggiungi Nome | soglia | soglia bundle</code>" };
    }
    const pid = slugifyId(name, new Set(products.map((x) => x.id)));
    const minFloor = Math.min(solo, bundle) >= 200 ? 150 : Math.round((Math.min(solo, bundle) / 2) * 100) / 100;
    const storeKeys = Object.keys(storesMap);
    const byStore = Object.fromEntries(storeKeys.map((s) => [s.toUpperCase(), []]));
    products.push({
      id: pid,
      name: name.slice(0, 80),
      include: words,
      exclude: [],
      stores: storeKeys,
      filters: { condizione: "nuovo", venditore: "tutti" },
      soglie: { base: [solo, bundle] },
      min: minFloor,
      min_manual: true,
      regole: {},
      asins: [],
      asins_by_store: byStore,
      pinned_asins: [],
      ignored_asins: [],
    });
    cfg.settings.pending_discover = pid;
    return {
      ok: true,
      reply:
        `✅ Aggiunto <b>${escHtml(pid)}</b>: ${escHtml(name.slice(0, 80))} (<code>${solo} / ${bundle} €</code>)\n` +
        `🔎 Ricerca nuovi ASIN accodata...`,
    };
  }

  const p = products.find((item) => args[0] && item.id === args[0].toLowerCase());
  if (!p) {
    return { ok: false, reply: "ID prodotto non trovato. Usa <code>/lista</code> per vedere gli ID attivi." };
  }

  if (cmd === "/scopri") {
    cfg.settings.pending_discover = p.id;
    return {
      ok: true,
      pid: p.id,
      reply: `⏳ Ricerca nuovi ASIN accodata per <b>${escHtml(p.id)}</b>...`,
    };
  }

  if (cmd === "/rimuovi") {
    cfg.products = products.filter((item) => item.id !== p.id);
    return { ok: true, pid: p.id, reply: `🗑️ Rimosso: <b>${escHtml(p.id)}</b> (${escHtml(p.name)})` };
  }
  if (cmd === "/pausa" || cmd === "/riprendi") {
    p.paused = cmd === "/pausa";
    return {
      ok: true,
      pid: p.id,
      product: p,
      reply: `${p.paused ? "⏸️ In pausa" : "▶️ Riattivato"}: <b>${escHtml(p.id)}</b>`,
    };
  }
  if (cmd === "/min") {
    if (args.length < 2) return { ok: false, reply: "Uso: <code>/min ID valore</code>" };
    const val = Number(String(args[1]).replace(",", "."));
    if (!Number.isFinite(val) || val < 0) return { ok: false, reply: "Valore minimo non valido" };
    p.min = val;
    p.min_manual = true;
    return { ok: true, reply: `✅ Soglia minima <b>${escHtml(p.id)}</b>: <code>${p.min} €</code>` };
  }
  if (cmd === "/includi") {
    if (args.length < 2) return { ok: false, reply: "Uso: <code>/includi ID kw1,kw2</code>" };
    const kws = args
      .slice(1)
      .join(" ")
      .split(",")
      .map((s) => s.trim().toLowerCase().slice(0, 48))
      .filter(Boolean);
    if (!kws.length) return { ok: false, reply: "Nessuna keyword valida" };
    p.include = kws.slice(0, 12);
    return { ok: true, reply: `✅ Keyword incluse aggiornate per <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/escludi") {
    if (args.length < 2) return { ok: false, reply: "Uso: <code>/escludi ID kw1,kw2</code>" };
    const kws = args
      .slice(1)
      .join(" ")
      .split(",")
      .map((s) => s.trim().toLowerCase().slice(0, 48))
      .filter(Boolean);
    if (!kws.length) return { ok: false, reply: "Nessuna keyword valida" };
    p.exclude = p.exclude || [];
    for (const kw of kws) {
      if (!p.exclude.includes(kw) && p.exclude.length < 40) p.exclude.push(kw);
    }
    return {
      ok: true,
      reply: `✅ Escluse su <b>${escHtml(p.id)}</b>: <code>${escHtml(kws.join(", "))}</code>`,
    };
  }
  if (cmd === "/negozi") {
    if (args.length < 2) {
      return { ok: false, reply: `Uso: <code>/negozi ID ${Object.keys(storesMap).join(",")}</code>` };
    }
    const chosen = args
      .slice(1)
      .join("")
      .toUpperCase()
      .split(",")
      .filter((s) => Object.hasOwn(storesMap, s));
    if (!chosen.length) {
      return { ok: false, reply: `Negozi validi: <code>${Object.keys(storesMap).join(",")}</code>` };
    }
    p.stores = chosen;
    enforceAsinCap(p, cfg.settings, storesMap);
    return { ok: true, reply: `✅ Store <b>${escHtml(p.id)}</b>: <code>${chosen.join(",")}</code>` };
  }
  if (cmd === "/segui") {
    if (args.length < 2 || args.length > 3 || !/^[A-Z0-9]{10}$/.test(args[1].toUpperCase())) {
      return { ok: false, reply: "Uso: <code>/segui ID ASIN [STORE]</code> (es. <code>/segui ps5 B0CLTBHXWQ IT</code>)" };
    }
    const asin = args[1].toUpperCase();
    const pStores = (p.stores || Object.keys(storesMap)).map((s) => String(s).toUpperCase());
    const targetStore = args[2] ? args[2].toUpperCase() : null;
    if (targetStore && !pStores.includes(targetStore)) {
      return { ok: false, reply: `Store non attivo per <b>${escHtml(p.id)}</b>. Validi: <code>${pStores.join(",")}</code>` };
    }

    p.ignored_asins = (p.ignored_asins || []).filter((a) => String(a).toUpperCase() !== asin);
    enforceAsinCap(p, cfg.settings, storesMap);
    const byStore = p.asins_by_store || {};
    const existingStores = pStores.filter((st) => (byStore[st] || []).includes(asin));
    const targetStores = targetStore
      ? [targetStore]
      : existingStores.length
        ? existingStores
        : pStores;

    for (const st of targetStores) {
      const cap = storeCap(st, cfg.settings);
      const stPinned = storePinnedAsins(p, st, pStores);
      if (!stPinned.includes(asin) && stPinned.length >= cap) {
        return {
          ok: false,
          reply: `Limite di ${cap} ASIN fissati raggiunto su <b>${st}</b>: usa prima /sfissa`,
        };
      }
    }

    const pinnedCur = (p.pinned_asins || []).map((a) => String(a).toUpperCase());
    p.pinned_asins = [...new Set([...pinnedCur, asin])];
    for (const st of targetStores) {
      if (Object.hasOwn(byStore, st) && !byStore[st].includes(asin)) {
        byStore[st] = [...byStore[st], asin];
      }
    }
    p.asins_by_store = byStore;
    enforceAsinCap(p, cfg.settings, storesMap);
    const scopeTxt = targetStore ? ` su <b>${targetStore}</b>` : "";
    return { ok: true, reply: `📌 ASIN <code>${asin}</code> fissato e seguito${scopeTxt} per <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/sfissa") {
    if (args.length < 2 || !/^[A-Z0-9]{10}$/.test(args[1].toUpperCase())) {
      return { ok: false, reply: "Uso: <code>/sfissa ID ASIN</code> (codice di 10 caratteri)" };
    }
    const asin = args[1].toUpperCase();
    p.pinned_asins = (p.pinned_asins || []).filter((a) => String(a).toUpperCase() !== asin);
    enforceAsinCap(p, cfg.settings, storesMap);
    return { ok: true, reply: `🔓 ASIN <code>${asin}</code> rimosso dai fissati su <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/ignora") {
    if (args.length < 2 || !/^[A-Z0-9]{10}$/.test(args[1].toUpperCase())) {
      return { ok: false, reply: "Uso: <code>/ignora ID ASIN</code>" };
    }
    const asin = args[1].toUpperCase();
    p.ignored_asins = [...new Set([...(p.ignored_asins || []), asin])];
    enforceAsinCap(p, cfg.settings, storesMap);
    return { ok: true, pid: p.id, asin, reply: `🚫 ASIN <code>${asin}</code> ignorato su <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/filtro") {
    const name = (args[1] || "").toLowerCase();
    const val = (args[2] || "").toLowerCase();
    if (BASE_FILTERS[name]?.includes(val)) {
      p.filters = { ...(p.filters || {}), [name]: val };
      return { ok: true, reply: `✅ Filtro <code>${name}=${val}</code> su <b>${escHtml(p.id)}</b>` };
    }
    if (p.regole?.[name] && ["on", "tag", "off"].includes(val)) {
      p.regole[name].mode = val;
      return { ok: true, reply: `✅ Regola <code>${name}=${val}</code> su <b>${escHtml(p.id)}</b>` };
    }
    return { ok: false, reply: "Uso: <code>/filtro ID venditore|formato|condizione|verificati|regola valore</code>" };
  }
  if (cmd === "/regola") {
    if (args.length < 3) {
      return { ok: false, reply: "Uso: <code>/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>" };
    }
    const rname = args[1].toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 24);
    const rest = args.slice(2).join(" ").trim();
    if (!rname || !rest) return { ok: false, reply: "Nome regola non valido" };
    p.regole = p.regole || {};
    if (rest.toLowerCase() === "del") {
      delete p.regole[rname];
      if (p.labels?.rules) delete p.labels.rules[rname];
      return { ok: true, reply: `🗑️ Regola <b>${escHtml(rname)}</b> rimossa da <b>${escHtml(p.id)}</b>` };
    }
    const rule = p.regole[rname] || { mode: "on", match: [], reject: [] };
    for (const tok of rest.split("|").map((s) => s.trim()).filter(Boolean)) {
      const low = tok.toLowerCase();
      if (["on", "tag", "off"].includes(low)) rule.mode = low;
      else if (low === "trust") rule.trust_saved = true;
      else if (low === "notrust") rule.trust_saved = false;
      else if (tok.startsWith("+")) {
        const kws = tok.slice(1).split(",").map((s) => s.trim().toLowerCase().slice(0, 48)).filter(Boolean);
        rule.match = [...new Set([...(rule.match || []), ...kws])].slice(0, 25);
      } else if (tok.startsWith("-")) {
        const kws = tok.slice(1).split(",").map((s) => s.trim().toLowerCase().slice(0, 48)).filter(Boolean);
        rule.reject = [...new Set([...(rule.reject || []), ...kws])].slice(0, 25);
      } else {
        return { ok: false, reply: "Uso: <code>/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>" };
      }
    }
    p.regole[rname] = rule;
    return { ok: true, reply: `✅ Regola <b>${escHtml(rname)}</b> salvata su <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/soglia") {
    const rest = args.slice(1);
    if (!rest.length) return { ok: false, reply: "Uso: <code>/soglia ID [variante] solo [bundle] | variante del</code>" };
    if (rest.length === 2 && rest[1].toLowerCase() === "del") {
      const vdel = rest[0].toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 20);
      if (vdel === "base" || !p.soglie?.[vdel]) {
        return { ok: false, reply: "Variante non eliminabile o inesistente" };
      }
      delete p.soglie[vdel];
      return { ok: true, reply: `🗑️ Variante <b>${escHtml(vdel)}</b> rimossa da <b>${escHtml(p.id)}</b>` };
    }
    let variant = "base";
    const nums = [];
    const nonNums = [];
    for (const tok of rest) {
      const normalized = tok.replace(",", ".");
      if (/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(normalized)) {
        const n = Number(normalized);
        if (Number.isFinite(n)) nums.push(n);
        else nonNums.push(tok);
      } else {
        nonNums.push(tok);
      }
    }
    if (nonNums.length > 1 || nums.length < 1 || nums.length > 2) {
      return { ok: false, reply: "Uso: <code>/soglia ID [variante] solo [bundle]</code>" };
    }
    if (nonNums.length === 1) {
      variant = nonNums[0].toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 20);
      if (!variant || /^\d+$/.test(variant)) {
        return { ok: false, reply: "Nome variante non valido" };
      }
    }
    if (nums[0] <= 0 || (nums[1] !== undefined && nums[1] <= 0)) {
      return { ok: false, reply: "Soglie non valide" };
    }
    const solo = nums[0];
    const bundle = nums[1] ?? solo;
    p.soglie = p.soglie || {};
    p.soglie[variant] = [solo, bundle];
    return {
      ok: true,
      reply: `✅ Soglia <b>${escHtml(p.id)}</b> [${escHtml(variant)}]: <code>${solo} / ${bundle} €</code>`,
    };
  }
  return { ok: false, reply: null };
}

function buildStatusView(env, cfg, data) {
  const products = cfg?.products || [];
  const summaryOn = cfg?.settings?.summary ?? true;
  const upd = escHtml(data?.updated_at || "mai eseguita");
  const ageTxt = formatScanAge(data?.updated_at);
  const deals = getConfirmedDeals(data).length;
  const activeCount = products.filter((p) => !p.paused).length;
  const totalItAsins = products.reduce((acc, p) => acc + getStoreAsins(p, "IT").length, 0);
  const totalAsins = products.reduce((acc, p) => acc + (p.asins || []).length, 0);
  const hasPending = Boolean(cfg?.settings?.pending_scan || cfg?.settings?.pending_discover);
  let runnerStatus = `🖥️ Server locale (${ghBranch(env)})`;
  if (hasPending) {
    runnerStatus = "🔄 Scansione in coda";
  } else if (data?.watchdog_active) {
    runnerStatus = "⚠️ Watchdog IP attivo (pausa 6h)";
  }
  const storeBadges = formatStoreBadges(data?.store_status, cfg?.stores, data?.store_metrics);
  const storeRow = storeBadges ? `\n• Store: ${storeBadges}` : "";
  const text =
    `📊 <b>Stato PriceTracker</b>\n` +
    `• Ultima scansione: <b>${ageTxt}</b> (<code>${upd}</code>)\n` +
    `• Runner: ${escHtml(runnerStatus)}\n` +
    `• Pagine lette: <code>${data?.read ?? 0}/${data?.pages ?? 0}</code>\n` +
    `• Prodotti attivi: <code>${activeCount}/${products.length}</code> (${totalItAsins} IT / ${totalAsins} totali)\n` +
    `• Offerte confermate: <b>${deals}</b>${storeRow}`;
  return { text, keyboard: statusKeyboard(env, summaryOn) };
}

async function handleCommand(env, chatId, text, inlineMessageId = null) {
  const spaceIdx = text.indexOf(" ");
  const rawCmd = spaceIdx === -1 ? text : text.slice(0, spaceIdx);
  const argStr = spaceIdx === -1 ? "" : text.slice(spaceIdx + 1).trim();
  const cmd = rawCmd.split("@")[0].toLowerCase();
  const args = argStr ? argStr.split(/\s+/) : [];

  if (cmd === "/start" || cmd === "/syncmenu") {
    const res = await tgCall(env, "setMyCommands", { commands: BOT_COMMANDS_MENU });
    if (cmd === "/syncmenu") {
      await sendReply(
        env,
        chatId,
        res && res.ok ? "✅ Menu comandi Telegram sincronizzato." : "⚠️ Errore aggiornamento menu Telegram."
      );
      return;
    }
    await sendReply(env, chatId, formatHelpHtml());
    return;
  }

  const readCommands = new Set(["/lista", "/info", "/offerte", "/stato", "/aiuto", "/help"]);
  const edgeWriteCommands = new Set([
    "/riepilogo",
    "/scansiona",
    "/scopri",
    "/aggiungi",
    "/rimuovi",
    "/pausa",
    "/riprendi",
    "/min",
    "/includi",
    "/escludi",
    "/negozi",
    "/segui",
    "/sfissa",
    "/ignora",
    "/filtro",
    "/regola",
    "/soglia",
  ]);

  if (readCommands.has(cmd)) {
    if (cmd === "/aiuto" || cmd === "/help") {
      await sendReply(env, chatId, formatHelpHtml());
      return;
    }

    const { json: cfg } = await ghGetJson(env, "data/products.json");
    const products = cfg?.products || [];
    const settings = cfg?.settings || {};

    if (cmd === "/lista") {
      await editOrSendReply(env, chatId, inlineMessageId, formatCatalogMessage(cfg), listKeyboard(products));
      return;
    }
    if (cmd === "/info") {
      const p = products.find((item) => args[0] && item.id === args[0].toLowerCase());
      if (!p) {
        await sendReply(env, chatId, "Uso: <code>/info ID</code> (vedi gli ID con /lista)");
        return;
      }
      await editOrSendReply(
        env,
        chatId,
        inlineMessageId,
        formatProductDetail(p, settings, cfg?.stores),
        infoKeyboard(p)
      );
      return;
    }

    const { json: data } = await ghGetJson(env, "docs/data.json");

    if (cmd === "/stato") {
      const view = buildStatusView(env, cfg, data);
      await editOrSendReply(env, chatId, inlineMessageId, view.text, view.keyboard);
      return;
    }
    if (cmd === "/offerte") {
      const prodById = Object.fromEntries(products.map((p) => [p.id, p]));
      const alerts = getConfirmedDeals(data);
      if (!alerts.length) {
        await sendReply(env, chatId, "Nessuna offerta sotto soglia nell'ultima ricerca.", listKeyboard(products));
        return;
      }
      if (alerts.length <= MAX_INDIVIDUAL_CARDS) {
        for (const x of alerts) {
          await sendReply(env, chatId, formatOfferHtml(x, prodById[x.product]), offerKeyboard(x));
        }
      } else {
        await sendReply(env, chatId, formatGroupedOffersHtml(alerts, prodById), listKeyboard(products));
      }
      return;
    }
  }

  if (edgeWriteCommands.has(cmd)) {
    const res = await mutateProductsWithRetry(
      env,
      (cfg) => applyEdgeConfigCommand(cmd, args, argStr, cfg),
      `Aggiorna configurazione (${cmd})`
    );
    if (!res.ok) {
      await sendReply(env, chatId, res.reply || "Comando non valido. Usa <code>/aiuto</code>.");
      return;
    }
    if (inlineMessageId && cmd === "/riepilogo") {
      const { json: data } = await ghGetJson(env, "docs/data.json");
      const view = buildStatusView(env, res.cfg, data);
      await editOrSendReply(env, chatId, inlineMessageId, view.text, view.keyboard);
      return;
    }
    if (inlineMessageId && (cmd === "/pausa" || cmd === "/riprendi")) {
      await editOrSendReply(
        env,
        chatId,
        inlineMessageId,
        formatCatalogMessage(res.cfg),
        listKeyboard(res.cfg.products)
      );
      return;
    }
    const isSilent = cmd === "/scansiona" || cmd === "/scopri";
    await sendReply(env, chatId, res.reply, null, isSilent);
    return;
  }

  await sendReply(
    env,
    chatId,
    `❓ Comando <code>${escHtml(cmd)}</code> non riconosciuto. Usa <code>/aiuto</code> per l'elenco completo.`
  );
}

async function handleGitHubPush(env, payload) {
  const expectedRef = `refs/heads/${ghBranch(env)}`;
  if (payload?.ref !== expectedRef) {
    return;
  }

  const commits = Array.isArray(payload?.commits) ? payload.commits : [];
  const touchedDataJson = commits.some(
    (c) =>
      (Array.isArray(c?.added) && c.added.includes("docs/data.json")) ||
      (Array.isArray(c?.modified) && c.modified.includes("docs/data.json"))
  );
  if (commits.length > 0 && !touchedDataJson) {
    return;
  }

  const [{ json: data }, { json: cfg }] = await Promise.all([
    ghGetJson(env, "docs/data.json"),
    ghGetJson(env, "data/products.json"),
  ]);
  if (!data || !data.scan_id) {
    return;
  }

  if (await hasDuplicateKey(RECENT_SCANS, "gh-scan", data.scan_id)) {
    return;
  }

  const products = cfg?.products || [];
  const prodById = Object.fromEntries(products.map((p) => [p.id, p]));
  let deliveryOk = true;

  // 1. Nuovi ASIN scoperti automaticamente (nessun taglio a 6: raggruppa se > 3)
  const discovered = Array.isArray(data.discovered_asins) ? data.discovered_asins : [];
  if (discovered.length > 0 && discovered.length <= MAX_INDIVIDUAL_CARDS) {
    for (const d of discovered) {
      const ok = await broadcastToAllChats(
        env,
        formatDiscoveredAsinHtml(d),
        offerKeyboard(d),
        true
      );
      if (!ok) deliveryOk = false;
    }
  } else if (discovered.length > MAX_INDIVIDUAL_CARDS) {
    const ok = await broadcastToAllChats(
      env,
      formatGroupedDiscoveriesHtml(discovered),
      listKeyboard(products),
      true
    );
    if (!ok) deliveryOk = false;
  }

  // 2. Offerte confermate sotto soglia (solo novità, rientro in stock o cali >= 5.0 €)
  const freshAlerts = getConfirmedDeals(data).filter((x) => {
    if (typeof x.price !== "number") return false;
    if (x.was_unavailable || typeof x.prev_price !== "number") return true;
    if (x.prev_price > Number(x.target || 0)) return true;
    return x.prev_price - x.price >= 5.0;
  });

  if (freshAlerts.length > 0 && freshAlerts.length <= MAX_INDIVIDUAL_CARDS) {
    for (const x of freshAlerts) {
      const ok = await broadcastToAllChats(
        env,
        formatOfferHtml(x, prodById[x.product]),
        offerKeyboard(x),
        false
      );
      if (!ok) deliveryOk = false;
    }
  } else if (freshAlerts.length > MAX_INDIVIDUAL_CARDS) {
    const ok = await broadcastToAllChats(
      env,
      formatGroupedOffersHtml(freshAlerts, prodById),
      listKeyboard(products),
      false
    );
    if (!ok) deliveryOk = false;
  }

  // 3. Recap scansione silenzioso (o avviso Watchdog IP)
  if (data.summary_enabled !== false || data.watchdog_active) {
    const ok = await broadcastToAllChats(
      env,
      formatScanRecapHtml(data, cfg),
      listKeyboard(products),
      true
    );
    if (!ok) deliveryOk = false;
  }

  if (deliveryOk) {
    await markDuplicateKey(RECENT_SCANS, "gh-scan", data.scan_id, 86400);
  }
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "POST") {
      return new Response("OK", { status: 200 });
    }

    // Ramo 1: Webhook GitHub push (notifiche post-scansione)
    const ghEvent = request.headers.get("X-GitHub-Event");
    if (ghEvent) {
      const rawBody = await request.text();
      const ghSecret = env.GITHUB_WEBHOOK_SECRET || env.WEBHOOK_SECRET;
      const sigHeader = request.headers.get("X-Hub-Signature-256");
      if (!(await verifyGitHubSignature(rawBody, sigHeader, ghSecret))) {
        return new Response("Unauthorized", { status: 401 });
      }
      if (ghEvent !== "push") {
        return new Response("Ignored event", { status: 200 });
      }
      let payload;
      try {
        payload = JSON.parse(rawBody);
      } catch {
        return new Response("Bad Request", { status: 400 });
      }
      const task = handleGitHubPush(env, payload).catch((err) => {
        console.error("GitHub push handler error:", err?.message || err);
      });
      if (ctx && typeof ctx.waitUntil === "function") {
        ctx.waitUntil(task);
      } else {
        await task;
      }
      return new Response("Accepted", { status: 202 });
    }

    // Ramo 2: Webhook Telegram (comandi interattivi)
    const secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (!(await timingSafeEqualStr(secret, env.WEBHOOK_SECRET))) {
      return new Response("Unauthorized", { status: 401 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    if (await isDuplicateKey(RECENT_UPDATES, "tg-update", update.update_id, 300)) {
      return new Response("Duplicate", { status: 200 });
    }

    const allowed = authorizedChats(env);
    const cb = update.callback_query;
    if (cb) {
      const chatId = cb.message?.chat?.id;
      const msgId = cb.message?.message_id;
      const data = String(cb.data || "");
      const isInline = data.startsWith("inline:/");
      const isCmd = data.startsWith("cmd:/");
      if (!chatId || !allowed.has(String(chatId)) || (!isInline && !isCmd)) {
        return new Response("Ignored", { status: 200 });
      }
      await tgCall(env, "answerCallbackQuery", { callback_query_id: cb.id });
      const cmdStr = isInline ? data.slice(7) : data.slice(4);
      try {
        await handleCommand(env, chatId, cmdStr, isInline ? msgId : null);
      } catch (err) {
        await sendReply(env, chatId, `⚠️ Errore esecuzione comando: <code>${escHtml(err.message)}</code>`);
      }
      return new Response("OK", { status: 200 });
    }

    const msg = update.message;
    const chatId = msg?.chat?.id;
    const text = (msg?.text || "").trim();
    const nowSec = Math.floor(Date.now() / 1000);

    if (
      !chatId ||
      !allowed.has(String(chatId)) ||
      !text.startsWith("/") ||
      (msg.date && nowSec - msg.date > MAX_UPDATE_AGE_SEC)
    ) {
      return new Response("Ignored", { status: 200 });
    }

    try {
      await handleCommand(env, chatId, text);
    } catch (err) {
      await sendReply(env, chatId, `⚠️ Errore bridge GitHub: <code>${escHtml(err.message)}</code>`);
    }

    return new Response("OK", { status: 200 });
  },
};