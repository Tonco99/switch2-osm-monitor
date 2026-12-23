const MAX_UPDATE_AGE_SEC = 180;
const BASE_FILTERS = {
  venditore: ["amazon", "fba", "tutti"],
  formato: ["console", "bundle", "tutti"],
  verificati: ["on", "off"],
};
const STORE_FLAGS = { IT: "🇮🇹", FR: "🇫🇷", DE: "🇩🇪", ES: "🇪🇸" };
const BOT_COMMANDS_MENU = [
  { command: "lista", description: "Mostra prodotti e soglie attive" },
  { command: "offerte", description: "Mostra offerte sotto soglia" },
  { command: "stato", description: "Stato scansioni e GitHub Actions" },
  { command: "scansiona", description: "Avvia subito una scansione" },
  { command: "info", description: "Dettagli ASIN e regole di un prodotto" },
  { command: "aggiungi", description: "Aggiungi prodotto: Nome | soglia | bundle" },
  { command: "soglia", description: "Modifica soglia: ID [var] solo [bundle]" },
  { command: "scopri", description: "Cerca nuovi ASIN per ID" },
  { command: "pausa", description: "Metti in pausa un prodotto" },
  { command: "riprendi", description: "Riattiva un prodotto in pausa" },
  { command: "ignora", description: "Ignora un ASIN: ID ASIN" },
  { command: "aiuto", description: "Elenco completo dei comandi" },
];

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

async function timingSafeEqualStr(a, b) {
  if (!a || !b) return false;
  const enc = new TextEncoder();
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(a)),
    crypto.subtle.digest("SHA-256", enc.encode(b)),
  ]);
  return crypto.subtle.timingSafeEqual(ha, hb);
}

function authorizedChats(env) {
  return new Set(
    String(env.TELEGRAM_CHAT_ID || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
  );
}

async function isDuplicateUpdate(updateId) {
  if (!updateId || typeof caches === "undefined") return false;
  const cache = caches.default;
  const key = new Request(`https://dedup.internal/tg-update/${updateId}`);
  const hit = await cache.match(key);
  if (hit) return true;
  await cache.put(
    key,
    new Response("1", { headers: { "Cache-Control": "max-age=300" } })
  );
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

async function ghGetJson(env, path) {
  const res = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`,
    { headers: ghHeaders(env), cache: "no-store" }
  );
  if (res.status === 404) return { json: null, sha: null };
  if (!res.ok) throw new Error(`GitHub GET ${path}: ${res.status}`);
  const body = await res.json();
  if (body && typeof body.content === "string" && body.content.length > 0) {
    return { json: JSON.parse(b64DecodeUtf8(body.content)), sha: body.sha };
  }
  const rawRes = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`,
    {
      headers: {
        ...ghHeaders(env),
        Accept: "application/vnd.github.raw+json",
      },
      cache: "no-store",
    }
  );
  if (!rawRes.ok) throw new Error(`GitHub RAW GET ${path}: ${rawRes.status}`);
  return { json: await rawRes.json(), sha: body?.sha || null };
}

async function ghPutJson(env, path, obj, sha, message) {
  const content = b64EncodeUtf8(JSON.stringify(obj, null, 1) + "\n");
  const res = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/contents/${path}`,
    {
      method: "PUT",
      headers: ghHeaders(env),
      body: JSON.stringify({ message, content, sha }),
    }
  );
  if (res.status === 409) {
    const err = new Error("CONFLICT_409");
    err.status = 409;
    throw err;
  }
  if (!res.ok) throw new Error(`GitHub PUT ${path}: ${res.status}`);
}

async function mutateProductsWithRetry(env, mutatorFn, commitMsg, maxRetries = 3) {
  for (let attempt = 0; attempt < maxRetries; attempt++) {
    const { json: cfg, sha } = await ghGetJson(env, "data/products.json");
    if (!cfg || !sha) {
      throw new Error("Impossibile leggere data/products.json su GitHub");
    }
    const res = mutatorFn(cfg);
    if (!res.ok) return { ...res, cfg };
    try {
      await ghPutJson(env, "data/products.json", cfg, sha, commitMsg);
      return { ...res, cfg };
    } catch (err) {
      if (err.status === 409 && attempt < maxRetries - 1) continue;
      throw err;
    }
  }
  throw new Error("Conflitto persistente su data/products.json (409)");
}

async function ghDispatch(env, payload) {
  const res = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/dispatches`,
    {
      method: "POST",
      headers: ghHeaders(env),
      body: JSON.stringify({
        event_type: "telegram_command",
        client_payload: payload,
      }),
    }
  );
  if (!res.ok) throw new Error(`GitHub dispatch: ${res.status}`);
}

async function ghLatestRunStatus(env) {
  try {
    const res = await fetch(
      `https://api.github.com/repos/${env.GITHUB_REPO}/actions/runs?per_page=1`,
      { headers: ghHeaders(env), cache: "no-store" }
    );
    if (!res.ok) return null;
    const body = await res.json();
    const run = body.workflow_runs?.[0];
    if (!run) return null;
    if (run.status === "in_progress" || run.status === "queued") {
      return `⏳ Scansione in corso su GitHub Actions (${run.status})`;
    }
    if (run.conclusion === "failure") {
      return "⚠️ Ultima run GitHub Actions fallita";
    }
    return "✅ Runner GitHub Actions pronto";
  } catch {
    return null;
  }
}

async function tgCall(env, method, body) {
  if (!env.TELEGRAM_BOT_TOKEN) return null;
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok && body.parse_mode && body.text) {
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
    } else {
      if (cur) chunks.push(cur);
      cur = block.slice(0, maxLen);
    }
  }
  if (cur) chunks.push(cur);
  return chunks;
}

async function sendReply(env, chatId, text, replyMarkup = null, silent = false) {
  const chunks = splitHtmlBlocks(text);
  for (let i = 0; i < chunks.length; i++) {
    const isLast = i === chunks.length - 1;
    const payload = {
      chat_id: chatId,
      text: chunks[i],
      parse_mode: "HTML",
      disable_notification: silent,
      disable_web_page_preview: true,
    };
    if (replyMarkup && isLast) payload.reply_markup = replyMarkup;
    await tgCall(env, "sendMessage", payload);
  }
}

async function editOrSendReply(env, chatId, messageId, text, replyMarkup = null) {
  const chunks = splitHtmlBlocks(text);
  if (messageId && chunks.length === 1) {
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
  const rows = [
    [
      { text: "🏷️ Offerte", callback_data: "cmd:/offerte" },
      { text: "🔄 Scansiona ora", callback_data: "cmd:/scansiona" },
    ],
  ];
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

function offerKeyboard(x) {
  const url = x.url || canonicalUrl(x.store, x.asin);
  const row = [{ text: "🛒 Apri su Amazon", url }];
  if (x.product && x.asin) {
    row.push({
      text: "🚫 Ignora ASIN",
      callback_data: `cmd:/ignora ${x.product} ${x.asin}`,
    });
  }
  return { inline_keyboard: [row] };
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

function formatProductSlim(p, maxAsins, storesMap) {
  const statusIcon = p.paused ? "⏸️" : "🟢";
  const pausedTag = p.paused ? " <i>(in pausa)</i>" : "";
  const soglieTxt = formatThresholds(p.soglie);
  const storesTxt = (p.stores || [])
    .map((s) => `${storesMap?.[s]?.flag || STORE_FLAGS[s] || ""}${s}`)
    .join(" ");
  const base = { venditore: "amazon", formato: "tutti", verificati: "off", ...(p.filters || {}) };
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
    `• Store: ${storesTxt || "—"} · ASIN: <b>${(p.asins || []).length}/${maxAsins}</b>\n` +
    `• Filtri: ${filtTxt}${rulesLine}`
  );
}

function formatProductDetail(p, maxAsins, storesMap) {
  const base = formatProductSlim(p, maxAsins, storesMap);
  const asins = p.asins || [];
  const ignored = p.ignored_asins || [];
  const inc = p.include || [];
  const exc = p.exclude || [];
  const lines = [
    base,
    `• ASIN seguiti: <code>${asins.length ? escHtml(asins.join(", ")) : "nessuno"}</code>`,
    `• ASIN ignorati: <code>${ignored.length ? escHtml(ignored.join(", ")) : "nessuno"}</code>`,
    `• Includi: <code>${inc.length ? escHtml(inc.join(", ")) : "-"}</code>`,
    `• Escludi: <code>${exc.length ? escHtml(exc.join(", ")) : "-"}</code>`,
  ];
  for (const [rname, rule] of Object.entries(p.regole || {})) {
    const mKws = (rule.match || []).join(", ") || "-";
    const rKws = (rule.reject || []).join(", ") || "-";
    lines.push(`• Regola <b>${escHtml(rname)}</b>: +[${escHtml(mKws)}] / -[${escHtml(rKws)}]`);
  }
  return lines.join("\n");
}

function formatCatalogMessage(cfg) {
  const products = cfg?.products || [];
  const maxAsins = cfg?.settings?.max_asins || 8;
  if (!products.length) {
    return "Nessun prodotto configurato. Usa <code>/aggiungi Nome | soglia</code>.";
  }
  const header = `📋 <b>Catalogo monitorato (${products.length} prodotti)</b>`;
  const cards = products.map((p) => formatProductSlim(p, maxAsins, cfg?.stores));
  return `${header}\n\n${cards.join("\n\n")}`;
}

function formatOfferHtml(x, prod) {
  const head = x.verified ? "★ <b>OFFERTA VERIFICATA</b>" : "⚠️ <b>DA VERIFICARE</b>";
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
  const sellers = { amazon: "Amazon", fba: "FBA (Sped. Amazon)", third: "Terzi", unknown: "n.d." };
  const ruleLabels = prod?.labels?.rules || {};
  const tagsHtml = Object.entries(x.tags || {})
    .map(([k, v]) => {
      const lbl = ruleLabels[k]?.[v] || v;
      return `\n• ${escHtml(k.charAt(0).toUpperCase() + k.slice(1))}: <b>${escHtml(lbl)}</b>`;
    })
    .join("");
  const keepaAmz = x.keepa?.amazon;
  const keepaLine =
    typeof keepaAmz === "number" ? `\n• Keepa Amazon: <code>${keepaAmz.toFixed(2)} €</code>` : "";
  const url = x.url || canonicalUrl(x.store, x.asin);

  return (
    `${head} · ${flag} ${escHtml(domain)}\n` +
    `<b>${escHtml(x.title)}</b>\n` +
    `${priceLine}\n` +
    `• ${x.bundle ? "Bundle" : "Singolo"} · Venditore: <b>${escHtml(sellers[x.seller_type] || x.seller_type)}</b>` +
    `${tagsHtml}${keepaLine}\n` +
    `🔗 <a href="${escHtml(url)}">Apri su ${escHtml(domain)} ↗</a>`
  );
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

function applyEdgeConfigCommand(cmd, args, argStr, cfg) {
  const products = (cfg.products = cfg.products || []);
  const maxProducts = Number(cfg.settings?.max_products ?? 0);
  const maxAsins = Number(cfg.settings?.max_asins ?? 8);
  const storesMap = cfg.stores || { IT: {}, FR: {}, DE: {}, ES: {} };

  if (cmd === "/aggiungi") {
    if (maxProducts > 0 && products.length >= maxProducts) {
      return { ok: false, reply: `Massimo ${maxProducts} prodotti: usa prima /rimuovi` };
    }
    const parts = argStr.split("|").map((s) => s.trim());
    const name = parts[0] || "";
    const solo = Number(parts[1]);
    const bundle = parts[2] ? Number(parts[2]) : solo;
    const words = (name.toLowerCase().match(/[a-z0-9àèéìòù]+/g) || []).slice(0, 8);
    if (!words.length || !Number.isFinite(solo) || solo <= 0 || !Number.isFinite(bundle) || bundle <= 0) {
      return { ok: false, reply: "Uso: <code>/aggiungi Nome | soglia | soglia bundle</code>" };
    }
    const pid = slugifyId(name, new Set(products.map((x) => x.id)));
    products.push({
      id: pid,
      name: name.slice(0, 80),
      include: words,
      exclude: [],
      stores: Object.keys(storesMap),
      soglie: { base: [solo, bundle] },
      min: Math.round((Math.min(solo, bundle) / 2) * 100) / 100,
      min_manual: false,
      regole: {},
      asins: [],
      ignored_asins: [],
    });
    return {
      ok: true,
      dispatchDiscover: pid,
      reply: `✅ Aggiunto <b>${escHtml(pid)}</b>: ${escHtml(name.slice(0, 80))} (<code>${solo} / ${bundle} €</code>)`,
    };
  }

  const p = products.find((item) => args[0] && item.id === args[0].toLowerCase());
  if (!p) {
    return { ok: false, reply: "ID prodotto non trovato. Usa <code>/lista</code> per vedere gli ID attivi." };
  }

  if (cmd === "/rimuovi") {
    cfg.products = products.filter((item) => item.id !== p.id);
    return { ok: true, reply: `🗑️ Rimosso: <b>${escHtml(p.id)}</b> (${escHtml(p.name)})` };
  }
  if (cmd === "/pausa" || cmd === "/riprendi") {
    p.paused = cmd === "/pausa";
    return {
      ok: true,
      reply: `${p.paused ? "⏸️ In pausa" : "▶️ Riattivato"}: <b>${escHtml(p.id)}</b>`,
    };
  }
  if (cmd === "/min") {
    if (args.length < 2) return { ok: false, reply: "Uso: <code>/min ID valore|auto</code>" };
    if (args[1].toLowerCase() === "auto") {
      p.min_manual = false;
      const vals = Object.values(p.soglie || {}).flat();
      if (vals.length) p.min = Math.round((Math.min(...vals) / 2) * 100) / 100;
    } else {
      const val = Number(args[1]);
      if (!Number.isFinite(val) || val < 0) return { ok: false, reply: "Valore minimo non valido" };
      p.min = val;
      p.min_manual = true;
    }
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
    return { ok: true, reply: `✅ Store <b>${escHtml(p.id)}</b>: <code>${chosen.join(",")}</code>` };
  }
  if (cmd === "/segui") {
    if (args.length < 2 || !/^[A-Z0-9]{10}$/.test(args[1].toUpperCase())) {
      return { ok: false, reply: "Uso: <code>/segui ID ASIN</code> (codice di 10 caratteri)" };
    }
    const asin = args[1].toUpperCase();
    p.ignored_asins = (p.ignored_asins || []).filter((a) => a !== asin);
    p.asins = [...new Set([...(p.asins || []), asin])].slice(-maxAsins);
    return { ok: true, reply: `✅ ASIN <code>${asin}</code> seguito su <b>${escHtml(p.id)}</b>` };
  }
  if (cmd === "/ignora") {
    if (args.length < 2 || !/^[A-Z0-9]{10}$/.test(args[1].toUpperCase())) {
      return { ok: false, reply: "Uso: <code>/ignora ID ASIN</code>" };
    }
    const asin = args[1].toUpperCase();
    p.asins = (p.asins || []).filter((a) => a !== asin);
    p.ignored_asins = [...new Set([...(p.ignored_asins || []), asin])];
    return { ok: true, reply: `🚫 ASIN <code>${asin}</code> ignorato su <b>${escHtml(p.id)}</b>` };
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
    return { ok: false, reply: "Uso: <code>/filtro ID venditore|formato|verificati|regola valore</code>" };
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
      if (!p.min_manual) {
        const vals = Object.values(p.soglie || {}).flat();
        if (vals.length) p.min = Math.round((Math.min(...vals) / 2) * 100) / 100;
      }
      return { ok: true, reply: `🗑️ Variante <b>${escHtml(vdel)}</b> rimossa da <b>${escHtml(p.id)}</b>` };
    }
    let variant = "base";
    const nums = [];
    const nonNums = [];
    for (const tok of rest) {
      const n = Number(tok);
      if (Number.isFinite(n)) nums.push(n);
      else nonNums.push(tok);
    }
    if (nonNums.length > 1 || nums.length < 1 || nums.length > 2) {
      return { ok: false, reply: "Uso: <code>/soglia ID [variante] solo [bundle]</code>" };
    }
    if (nonNums.length === 1) {
      variant = nonNums[0].toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 20) || "base";
    }
    if (nums[0] <= 0 || (nums[1] !== undefined && nums[1] <= 0)) {
      return { ok: false, reply: "Soglie non valide" };
    }
    const solo = nums[0];
    const bundle = nums[1] ?? solo;
    p.soglie = p.soglie || {};
    p.soglie[variant] = [solo, bundle];
    if (!p.min_manual) {
      const vals = Object.values(p.soglie).flat();
      if (vals.length) p.min = Math.round((Math.min(...vals) / 2) * 100) / 100;
    }
    return {
      ok: true,
      reply: `✅ Soglia <b>${escHtml(p.id)}</b> [${escHtml(variant)}]: <code>${solo} / ${bundle} €</code>`,
    };
  }
  return { ok: false, reply: null };
}

async function handleCommand(env, chatId, text, updateId, inlineMessageId = null) {
  const spaceIdx = text.indexOf(" ");
  const rawCmd = spaceIdx === -1 ? text : text.slice(0, spaceIdx);
  const argStr = spaceIdx === -1 ? "" : text.slice(spaceIdx + 1).trim();
  const cmd = rawCmd.split("@")[0].toLowerCase();
  const args = argStr ? argStr.split(/\s+/) : [];

  if (cmd === "/syncmenu") {
    const res = await tgCall(env, "setMyCommands", { commands: BOT_COMMANDS_MENU });
    await sendReply(
      env,
      chatId,
      res && res.ok ? "✅ Menu comandi Telegram sincronizzato." : "⚠️ Errore aggiornamento menu Telegram."
    );
    return;
  }

  const readCommands = new Set(["/lista", "/info", "/offerte", "/stato", "/aiuto", "/help"]);
  const edgeWriteCommands = new Set([
    "/aggiungi",
    "/rimuovi",
    "/pausa",
    "/riprendi",
    "/min",
    "/includi",
    "/escludi",
    "/negozi",
    "/segui",
    "/ignora",
    "/filtro",
    "/regola",
    "/soglia",
  ]);

  if (readCommands.has(cmd)) {
    const { json: cfg } = await ghGetJson(env, "data/products.json");
    const products = cfg?.products || [];
    const maxAsins = cfg?.settings?.max_asins || 8;
    const helpText = cfg?.defaults?.help || "Usa /lista, /offerte, /stato, /scansiona";

    if (cmd === "/aiuto" || cmd === "/help") {
      await sendReply(env, chatId, `<pre>${escHtml(helpText)}</pre>`);
      return;
    }
    if (cmd === "/lista") {
      await sendReply(env, chatId, formatCatalogMessage(cfg), listKeyboard(products));
      return;
    }
    if (cmd === "/info") {
      const p = products.find((item) => args[0] && item.id === args[0].toLowerCase());
      if (!p) {
        await sendReply(env, chatId, "Uso: <code>/info ID</code> (vedi gli ID con /lista)");
        return;
      }
      await sendReply(env, chatId, formatProductDetail(p, maxAsins, cfg?.stores), listKeyboard(products));
      return;
    }

    const [{ json: data }, runnerLine] = await Promise.all([
      ghGetJson(env, "docs/data.json"),
      cmd === "/stato" ? ghLatestRunStatus(env) : Promise.resolve(null),
    ]);

    if (cmd === "/stato") {
      const upd = escHtml(data?.updated_at || "mai eseguita");
      const deals = (data?.items || []).filter((x) => x.alert).length;
      const activeCount = products.filter((p) => !p.paused).length;
      const totalAsins = products.reduce((acc, p) => acc + (p.asins || []).length, 0);
      const runnerRow = runnerLine ? `\n• Runner: ${escHtml(runnerLine)}` : "";
      const hint = deals > 0 ? "\n👉 Premi <b>🏷️ Offerte</b> per vederle." : "";
      await sendReply(
        env,
        chatId,
        `📊 <b>Stato PriceTracker</b>\n` +
          `• Ultima scansione: <code>${upd}</code>\n` +
          `• Pagine lette: <code>${data?.read ?? 0}/${data?.pages ?? 0}</code>\n` +
          `• Prodotti attivi: <code>${activeCount}/${products.length}</code> (${totalAsins} ASIN salvati)\n` +
          `• Offerte sotto soglia: <b>${deals}</b>${runnerRow}${hint}`,
        listKeyboard(products)
      );
      return;
    }
    if (cmd === "/offerte") {
      const prodById = Object.fromEntries(products.map((p) => [p.id, p]));
      const alerts = (data?.items || []).filter((x) => x.alert);
      if (!alerts.length) {
        await sendReply(env, chatId, "Nessuna offerta sotto soglia nell'ultima ricerca.", listKeyboard(products));
        return;
      }
      if (alerts.length <= 3) {
        for (const x of alerts) {
          await sendReply(env, chatId, formatOfferHtml(x, prodById[x.product]), offerKeyboard(x));
        }
      } else {
        const msg = alerts.map((x) => formatOfferHtml(x, prodById[x.product])).join("\n\n");
        await sendReply(env, chatId, msg, listKeyboard(products));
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
    await sendReply(env, chatId, res.reply);
    if (res.dispatchDiscover) {
      await ghDispatch(env, {
        text: `/scopri ${res.dispatchDiscover}`,
        chat_id: String(chatId),
        update_id: updateId,
      });
    }
    return;
  }

  await ghDispatch(env, {
    text,
    chat_id: String(chatId),
    update_id: updateId,
  });

  const actionNote =
    cmd === "/scansiona" || cmd === "/scopri"
      ? "⏳ Scansione Amazon avviata su GitHub Actions..."
      : "⏳ Comando inoltrato a GitHub Actions...";
  await sendReply(env, chatId, actionNote, null, true);
}

async function runScheduledScan(env) {
  const defaultChat = String(env.TELEGRAM_CHAT_ID || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)[0];
  if (!defaultChat || !env.GITHUB_REPO || !env.GITHUB_TOKEN) return;

  try {
    const runsRes = await fetch(
      `https://api.github.com/repos/${env.GITHUB_REPO}/actions/runs?per_page=5`,
      { headers: ghHeaders(env), cache: "no-store" }
    );
    if (runsRes.ok) {
      const runsData = await runsRes.json();
      const runs = Array.isArray(runsData.workflow_runs) ? runsData.workflow_runs : [];
      const hasActive = runs.some(
        (r) => r.status === "in_progress" || r.status === "queued"
      );
      if (hasActive) return;

      const latest = runs[0];
      const lastFailed = latest && latest.conclusion === "failure";
      if (!lastFailed) {
        const docRes = await fetch(
          `https://api.github.com/repos/${env.GITHUB_REPO}/contents/docs/data.json`,
          {
            headers: {
              ...ghHeaders(env),
              Accept: "application/vnd.github.raw+json",
            },
            cache: "no-store",
          }
        );
        if (docRes.ok) {
          const doc = await docRes.json();
          const ts = Date.parse(doc?.updated_at || doc?.generated_at || "");
          if (Number.isFinite(ts) && Date.now() - ts < 60 * 60 * 1000) {
            return;
          }
        }
      }
    }
  } catch (err) {
    console.error("PriceTracker scheduled precheck error:", err?.message || err);
  }

  await ghDispatch(env, {
    text: "/scansiona",
    chat_id: defaultChat,
    update_id: `cron-${Math.floor(Date.now() / 60000)}`,
    source: "cron",
  });
}

export default {
  async scheduled(_event, env, ctx) {
    const task = runScheduledScan(env);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(task);
    } else {
      await task;
    }
  },
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("OK", { status: 200 });
    }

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

    if (await isDuplicateUpdate(update.update_id)) {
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
        await handleCommand(env, chatId, cmdStr, update.update_id, isInline ? msgId : null);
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
      await handleCommand(env, chatId, text, update.update_id);
    } catch (err) {
      await sendReply(env, chatId, `⚠️ Errore bridge GitHub: <code>${escHtml(err.message)}</code>`);
    }

    return new Response("OK", { status: 200 });
  },
};
