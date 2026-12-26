import html as html_lib
import json
import math
import os
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus
from bs4 import BeautifulSoup
import requests
import amazon as c

DEFAULT_STORES = {
    "IT": {
        "domain": "amazon.it",
        "keepa_id": 8,
        "lang": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
        "vat": 1.22,
        "flag": "🇮🇹",
    },
    "FR": {
        "domain": "amazon.fr",
        "keepa_id": 4,
        "lang": "fr-FR,fr;q=0.9,it;q=0.8,en;q=0.7",
        "vat": 1.20,
        "flag": "🇫🇷",
    },
    "DE": {
        "domain": "amazon.de",
        "keepa_id": 3,
        "lang": "de-DE,de;q=0.9,it;q=0.8,en;q=0.7",
        "vat": 1.19,
        "flag": "🇩🇪",
    },
    "ES": {
        "domain": "amazon.es",
        "keepa_id": 9,
        "lang": "es-ES,es;q=0.9,it;q=0.8,en;q=0.7",
        "vat": 1.21,
        "flag": "🇪🇸",
    },
}

PRODUCTS, STATE, DATA = "data/products.json", "data/bot_state.json", "docs/data.json"
FMT = "%Y-%m-%d %H:%M UTC"
DEFAULT_SETTINGS = {
    "max_products": 0,
    "max_asins": 16,
    "max_pages_per_run": 32,
    "dead_scan_limit": 15,
    "summary": True,
}
MAX_KEYWORDS_PER_RULE = 25
MAX_KEYWORD_LEN = 48
MAX_HISTORY_POINTS = 12
MAX_PROCESSED_UPDATES = 60
DISCOVERY_INTERVAL_SEC = 8 * 3600
OCR_MAX_PRICE_CEILING = 5000.0

GENERIC_BUNDLE_RE = re.compile(r"\+|\bbundle\b|\bpack\b|\bset\b", re.I)
MULTI_CONTROLLER_RE = re.compile(
    r"\b(?:2|due|deux|zwei|dos)\s+(?:manettes?|controllers?|dualsense|joy-?con|mandos?)\b|\b(?:avec|con|mit)\s+2\b",
    re.I,
)
EDITION_WORD_RE = re.compile(r"\b(?:edizion[ei]|[eé]dition|edici[oó]n)\b", re.I)
MAX_OCR_PER_RUN = 10
NO_BUYBOX_LIMIT = 3

BOT_COMMANDS = [
    {"command": "lista", "description": "Catalogo e soglie attive"},
    {"command": "info", "description": "Dettagli e ASIN di un prodotto (ID)"},
    {"command": "offerte", "description": "Offerte sotto soglia"},
    {"command": "stato", "description": "Stato scansioni, store e riepilogo"},
    {"command": "scansiona", "description": "Avvia subito una scansione"},
    {"command": "scopri", "description": "Cerca nuovi ASIN (ID)"},
    {"command": "aggiungi", "description": "Aggiungi prodotto (Nome | soglia | bundle)"},
    {"command": "soglia", "description": "Imposta soglie (ID [var] solo [bundle])"},
    {"command": "segui", "description": "Fissa e segui ASIN (ID ASIN)"},
    {"command": "sfissa", "description": "Rimuovi blocco fisso ASIN (ID ASIN)"},
    {"command": "ignora", "description": "Ignora ASIN (ID ASIN)"},
    {"command": "rimuovi", "description": "Rimuovi prodotto (ID)"},
]

BASE_FILTERS = {
    "venditore": ("amazon", "fba", "tutti"),
    "formato": ("console", "bundle", "tutti"),
    "condizione": ("nuovo", "usato", "tutti"),
    "verificati": ("on", "off"),
}
SELLERS = {
    "amazon": ("amazon",),
    "fba": ("amazon", "fba"),
    "tutti": ("amazon", "fba", "third", "unknown"),
}


def canonical_url(domain_or_store: str, asin: str) -> str:
    sinfo = DEFAULT_STORES.get(domain_or_store.upper())
    domain = sinfo["domain"] if sinfo else domain_or_store
    return f"https://www.{domain}/dp/{asin.upper()}"


def get_settings(cfg: dict | None) -> dict:
    return {**DEFAULT_SETTINGS, **((cfg or {}).get("settings") or {})}


def get_stores(cfg: dict | None) -> dict:
    raw = (cfg or {}).get("stores") or DEFAULT_STORES
    out = {}
    for code, val in raw.items():
        if isinstance(val, dict):
            out[code] = {
                "domain": val["domain"],
                "keepa_id": val.get("keepa_id", 8),
                "lang": val.get("lang", c.DEFAULT_STORE_LANGS.get(code, "")),
                "vat": float(val.get("vat", 1.22)),
                "flag": val.get("flag", ""),
            }
        elif isinstance(val, (list, tuple)) and len(val) >= 4:
            out[code] = {
                "domain": val[0],
                "keepa_id": val[1],
                "lang": c.DEFAULT_STORE_LANGS.get(code, ""),
                "vat": float(val[3]),
                "flag": "",
            }
    return out or DEFAULT_STORES


def get_defaults(cfg: dict | None) -> dict:
    return (cfg or {}).get("defaults") or {}


def filters(p: dict) -> dict:
    base = {
        "venditore": "amazon",
        "formato": "tutti",
        "condizione": "nuovo",
        "verificati": "off",
    }
    return {**base, **p.get("filters", {})}


def load(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def _enforce_asin_cap(p: dict, max_asins: int) -> None:
    """Garantisce che gli ASIN in pinned_asins restino sempre in testa e non vengano mai espulsi dal limite max_asins."""
    ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
    cap_n = max(1, int(max_asins))
    pinned = [
        a.upper()
        for a in dict.fromkeys(p.get("pinned_asins") or [])
        if a and a.upper() not in ignored
    ][:cap_n]
    p["pinned_asins"] = pinned
    pinned_set = set(pinned)
    others = [
        a.upper()
        for a in dict.fromkeys(p.get("asins") or [])
        if a and a.upper() not in ignored and a.upper() not in pinned_set
    ]
    rem_slots = max(0, cap_n - len(pinned))
    p["asins"] = pinned + (others[-rem_slots:] if rem_slots > 0 else [])


def _authorized_chats() -> set[str]:
    raw = os.environ.get("TELEGRAM_CHAT_ID", "")
    return {x.strip() for x in raw.split(",") if x.strip()}


def _split_html_blocks(text: str, max_len: int = 3800) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        cand = f"{cur}\n\n{block}" if cur else block
        if len(cand) <= max_len:
            cur = cand
        else:
            if cur:
                chunks.append(cur)
            cur = block[:max_len]
    if cur:
        chunks.append(cur)
    return chunks


def telegram(
    text: str,
    silent: bool = False,
    parse_mode: str | None = "HTML",
    reply_markup: dict | None = None,
) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chats = _authorized_chats()
    if not token or not chats:
        print("Telegram non configurato")
        return False
    chunks = _split_html_blocks(text)
    ok_all = True
    for chat in chats:
        for idx, chunk in enumerate(chunks):
            is_last = idx == len(chunks) - 1
            payload = {
                "chat_id": chat,
                "text": chunk,
                "disable_notification": silent,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if reply_markup and is_last:
                payload["reply_markup"] = reply_markup
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    timeout=20,
                    json=payload,
                )
                if r.status_code != 200 and parse_mode:
                    fallback = {**payload, "text": re.sub(r"<[^>]+>", "", chunk)}
                    fallback.pop("parse_mode", None)
                    r = requests.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        timeout=20,
                        json=fallback,
                    )
                if r.status_code != 200:
                    ok_all = False
            except requests.RequestException as e:
                print(f"Errore Telegram: {type(e).__name__}")
                ok_all = False
    return ok_all


def sync_bot_commands(token: str) -> bool:
    if not token:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/setMyCommands",
            timeout=15,
            json={"commands": BOT_COMMANDS},
        )
        return r.status_code == 200
    except requests.RequestException:
        return False


def _slugify_id(name: str, existing_ids: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "prod"
    if base not in existing_ids:
        return base
    idx = 2
    while f"{base}-{idx}" in existing_ids:
        idx += 1
    return f"{base}-{idx}"


def _format_rule_status(p: dict, rname: str, status: str) -> str:
    rule_labels = ((p.get("labels") or {}).get("rules") or {}).get(rname) or {}
    return rule_labels.get(status, status)


def format_thresholds_html(soglie: dict) -> str:
    entries = list((soglie or {}).items())
    if not entries:
        return "nessuna"
    if len(entries) == 1 and entries[0][0] == "base":
        solo, bundle = entries[0][1]
        return f"<b>{solo:g} €</b>" if solo == bundle else f"<b>{solo:g} €</b> solo · <b>{bundle:g} €</b> bundle"
    parts = []
    for var, pair in entries:
        solo, bundle = pair
        if solo == bundle:
            parts.append(f"{html_lib.escape(var)} <b>{solo:g} €</b>")
        else:
            parts.append(f"{html_lib.escape(var)} <b>{solo:g}/{bundle:g} €</b>")
    return " · ".join(parts)


def format_product_slim(p: dict, max_asins: int, stores_map: dict) -> str:
    esc = html_lib.escape
    icon = "⏸️" if p.get("paused") else "🟢"
    paused_tag = " <i>(in pausa)</i>" if p.get("paused") else ""
    stores_txt = " ".join(
        f"{(stores_map.get(s) or {}).get('flag', '')}{esc(s)}" for s in p.get("stores", [])
    )
    filt_txt = " · ".join(f"{k} <b>{esc(str(v))}</b>" for k, v in filters(p).items())
    rules_entries = list((p.get("regole") or {}).items())
    rules_line = ""
    if rules_entries:
        r_str = " · ".join(
            f"<b>{esc(k)}</b>={esc(v.get('mode', 'on'))}{' (trust)' if v.get('trust_saved') else ''}"
            for k, v in rules_entries
        )
        rules_line = f"\n• Regole: {r_str}"
    return (
        f"{icon} <b>{esc(p['id'])}</b> — {esc(p['name'])}{paused_tag}\n"
        f"• Soglie (min <code>{p.get('min', 0):g}€</code>): {format_thresholds_html(p.get('soglie', {}))}\n"
        f"• Store: {stores_txt or '—'} · ASIN: <b>{len(p.get('asins', []))}/{max_asins}</b>\n"
        f"• Filtri: {filt_txt}{rules_line}"
    )


def format_product_detail(p: dict, max_asins: int, stores_map: dict) -> str:
    esc = html_lib.escape
    base = format_product_slim(p, max_asins, stores_map)
    asins = p.get("asins") or []
    pinned = p.get("pinned_asins") or []
    ignored = p.get("ignored_asins") or []
    inc = p.get("include") or []
    exc = p.get("exclude") or []
    lines = [
        base,
        f"• ASIN seguiti: <code>{esc(', '.join(asins)) if asins else 'nessuno'}</code>",
        f"• ASIN fissati: <code>{esc(', '.join(pinned)) if pinned else 'nessuno'}</code>",
        f"• ASIN ignorati: <code>{esc(', '.join(ignored)) if ignored else 'nessuno'}</code>",
        f"• Includi: <code>{esc(', '.join(inc)) if inc else '-'}</code>",
        f"• Escludi: <code>{esc(', '.join(exc)) if exc else '-'}</code>",
    ]
    for rname, rule in (p.get("regole") or {}).items():
        m_kws = ", ".join(rule.get("match") or []) or "-"
        r_kws = ", ".join(rule.get("reject") or []) or "-"
        lines.append(f"• Regola <b>{esc(rname)}</b>: +[{esc(m_kws)}] / -[{esc(r_kws)}]")
    return "\n".join(lines)


def format_help_html() -> str:
    return (
        "🤖 <b>Guida PriceTracker</b>\n\n"
        "<b>Consultazione</b>\n"
        "• /lista — Catalogo e soglie attive\n"
        "• /info <code>ID</code> — Dettagli, filtri e ASIN\n"
        "• /offerte — Offerte confermate sotto soglia\n"
        "• /stato — Stato scansioni, store e riepilogo\n\n"
        "<b>Azioni e Catalogo</b>\n"
        "• /scansiona — Avvia subito una scansione\n"
        "• /scopri <code>ID</code> — Cerca nuovi ASIN\n"
        "• /aggiungi <code>Nome | soglia | bundle</code>\n"
        "• /soglia <code>ID [var] solo [bundle]</code>\n"
        "• /segui <code>ID ASIN</code> · /sfissa <code>ID ASIN</code> · /ignora <code>ID ASIN</code>\n"
        "• /rimuovi <code>ID</code> — Elimina prodotto\n\n"
        "<blockquote expandable><b>Comandi avanzati ed esempi</b>\n"
        "• /filtro <code>ID condizione nuovo|usato|tutti</code>\n"
        "• /filtro <code>ID venditore amazon|fba|tutti</code>\n"
        "• /filtro <code>ID formato console|bundle|tutti</code>\n"
        "• /filtro <code>ID verificati on|off</code>\n"
        "• /regola <code>ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>\n"
        "• /includi <code>ID kw1,kw2</code> · /escludi <code>ID kw1,kw2</code>\n"
        "• /negozi <code>ID IT,FR,DE,ES</code> · /min <code>ID valore</code>\n"
        "• /pausa <code>ID</code> · /riprendi <code>ID</code> · /riepilogo <code>on|off</code></blockquote>"
    )


def format_offer_html(x: dict, p: dict | None = None) -> str:
    esc = html_lib.escape
    head = (
        "★ <b>OFFERTA CONFERMATA</b>"
        if x.get("price_status") == "confirmed"
        else "⚠️ <b>IVA NON VERIFICATA</b>"
    )
    flag = x.get("flag", "")
    store_code = str(x.get("store", "")).lower()
    domain_lbl = f"Amazon.{store_code}"
    title = esc(x.get("title", ""))
    price = x.get("price")
    target = x.get("target")
    price_str = f"{price:.2f} €" if isinstance(price, (int, float)) else "n.d."
    target_str = f"{target:.2f} €" if isinstance(target, (int, float)) else "n.d."
    if x.get("price_status") == "estimated":
        vat_pct = x.get("vat_rate") or 22
        price_str = f"~{price_str} (IVA non verificata · +{vat_pct}%)"
    price_line = f"💰 <b>{price_str}</b>"
    if isinstance(price, (int, float)) and isinstance(target, (int, float)) and target > 0:
        diff = target - price
        pct = (diff / target) * 100
        if diff >= 0:
            price_line += f" <s>{target_str}</s> (<b>-{diff:.2f} €</b> · -{pct:.1f}%)"
        else:
            price_line += f" (soglia {target_str})"
    cond_map = {"new": "Nuovo", "used": "Usato", "unknown": "n.d."}
    cond_lbl = cond_map.get(x.get("condition", ""), "n.d.")
    seller_map = {"amazon": "Amazon", "fba": "FBA (Sped. Amazon)", "third": "Terzi", "unknown": "n.d."}
    seller_lbl = seller_map.get(x.get("seller_type", ""), x.get("seller_type", ""))
    meta_lines = [
        f"Formato: <b>{'Bundle' if x.get('bundle') else 'Singolo'}</b> · Condizione: <b>{esc(cond_lbl)}</b>",
        f"Venditore: <b>{esc(seller_lbl)}</b>",
    ]
    for k, v in (x.get("tags") or {}).items():
        lbl = _format_rule_status(p, k, v) if p else v
        meta_lines.append(f"{esc(k.capitalize())}: <b>{esc(lbl)}</b>")
    if x.get("asin"):
        meta_lines.append(f"ASIN: <code>{esc(str(x['asin']).upper())}</code>")
    keepa_amz = (x.get("keepa") or {}).get("amazon")
    if isinstance(keepa_amz, (int, float)):
        meta_lines.append(f"Keepa Amazon: <code>{keepa_amz:.2f} €</code>")
    quote_body = "\n".join(meta_lines)
    return (
        f"{head} · {flag} {esc(domain_lbl)}\n"
        f"<b>{title}</b>\n"
        f"{price_line}\n"
        f"<blockquote>{quote_body}</blockquote>"
    )


def format_discovered_asin_html(x: dict, p: dict | None = None) -> str:
    esc = html_lib.escape
    flag = x.get("flag", "")
    store_code = str(x.get("store", "")).lower()
    domain_lbl = f"Amazon.{store_code}"
    title = esc(x.get("title", ""))
    price = x.get("price")
    price_str = f"{price:.2f} €" if isinstance(price, (int, float)) else "Non disponibile"
    seller_map = {"amazon": "Amazon", "fba": "FBA", "third": "Terzi", "unknown": "n.d."}
    seller_lbl = seller_map.get(x.get("seller_type", ""), "n.d.")
    prod_name = esc((p or {}).get("name") or x.get("product", ""))
    meta = [
        f"Prodotto: <b>{prod_name}</b> · Variante: <b>{esc(x.get('variant', 'base'))}</b>",
        f"Prezzo rilevato: <b>{price_str}</b> · Venditore: <b>{esc(seller_lbl)}</b>",
        f"ASIN: <code>{esc(str(x.get('asin', '')).upper())}</code>",
    ]
    return (
        f"🆕 <b>Nuovo ASIN tracciato</b> · {flag} {esc(domain_lbl)}\n"
        f"<b>{title}</b>\n"
        f"<blockquote>{chr(10).join(meta)}</blockquote>"
    )


def offer_keyboard(x: dict) -> dict:
    store_code = str(x.get("store", "it")).lower()
    domain_lbl = f"Amazon.{store_code}"
    url = x.get("url") or canonical_url(f"amazon.{store_code}", x.get("asin", ""))
    row = [{"text": f"🛒 Apri su {domain_lbl}", "url": url}]
    if x.get("product") and x.get("asin"):
        row.append(
            {
                "text": "🚫 Ignora ASIN",
                "callback_data": f"cmd:/ignora {x['product']} {x['asin']}",
            }
        )
    return {"inline_keyboard": [row]}


def list_keyboard(products: list[dict]) -> dict:
    rows = []
    info_btns = [
        {"text": f"📦 {p['id']}", "callback_data": f"cmd:/info {p['id']}"}
        for p in products
    ]
    for i in range(0, len(info_btns), 2):
        rows.append(info_btns[i : i + 2])
    rows.append(
        [
            {"text": "🏷️ Offerte", "callback_data": "cmd:/offerte"},
            {"text": "🔄 Scansiona ora", "callback_data": "cmd:/scansiona"},
        ]
    )
    toggles = [
        {"text": f"▶️ Riprendi {p['id']}", "callback_data": f"cmd:/riprendi {p['id']}"}
        if p.get("paused")
        else {"text": f"⏸️ Pausa {p['id']}", "callback_data": f"cmd:/pausa {p['id']}"}
        for p in products
    ]
    for i in range(0, len(toggles), 2):
        rows.append(toggles[i : i + 2])
    return {"inline_keyboard": rows}


def info_keyboard(p: dict) -> dict:
    pid = p["id"]
    toggle_btn = (
        {"text": "▶️ Riprendi", "callback_data": f"cmd:/riprendi {pid}"}
        if p.get("paused")
        else {"text": "⏸️ Pausa", "callback_data": f"cmd:/pausa {pid}"}
    )
    return {
        "inline_keyboard": [
            [
                {"text": "🔍 Scopri ASIN", "callback_data": f"cmd:/scopri {pid}"},
                toggle_btn,
            ],
            [
                {"text": "🗑️ Rimuovi", "callback_data": f"cmd:/rimuovi {pid}"},
                {"text": "‹ Indietro", "callback_data": "cmd:/lista"},
            ],
        ]
    }


def status_keyboard(cfg: dict, state: dict) -> dict:
    recap_on = get_settings(cfg).get("summary", state.get("summary", True))
    toggle_btn = (
        {"text": "🔔 Recap: ON", "callback_data": "cmd:/riepilogo off"}
        if recap_on
        else {"text": "🔕 Silenzia recap", "callback_data": "cmd:/riepilogo on"}
    )
    rows = [[toggle_btn, {"text": "🔄 Scansiona ora", "callback_data": "cmd:/scansiona"}]]
    dash_url = os.environ.get("DASHBOARD_URL", "").strip()
    if dash_url:
        rows.append([{"text": "🌐 Apri Dashboard", "url": dash_url}])
    return {"inline_keyboard": rows}


def _store_metric_detail(m: dict) -> str:
    if not isinstance(m, dict):
        return ""
    notes = []
    read_c = int(m.get("read") or 0)
    pages_c = int(m.get("pages") or 0)
    if pages_c > 0:
        notes.append(f"{read_c}/{pages_c} pag")
    if m.get("geo_ok"):
        notes.append("geo✓")
    if m.get("no_buybox_trip"):
        notes.append("no-buybox")
    err_bits = []
    if m.get("http_403"):
        err_bits.append(f"403×{m['http_403']}")
    if m.get("http_429"):
        err_bits.append(f"429×{m['http_429']}")
    if m.get("http_503"):
        err_bits.append(f"503×{m['http_503']}")
    if m.get("waf_blocks"):
        err_bits.append(f"WAF×{m['waf_blocks']}")
    if m.get("net_errors"):
        err_bits.append(f"net×{m['net_errors']}")
    if err_bits:
        notes.append(",".join(err_bits))
    elif m.get("last_error") and m.get("status") in ("blocked", "partial", "skipped"):
        notes.append(str(m["last_error"]))
    return f" ({' · '.join(notes)})" if notes else ""


def _format_store_badges(
    store_status: dict, stores_map: dict, store_metrics: dict | None = None
) -> str:
    badge_map = {
        "ok": "🟢 OK",
        "partial": "🟡 Parziale",
        "warn": "🟡 Parziale",
        "skipped": "⚪ Saltato",
        "blocked": "🔴 Bloccato",
    }
    smetrics = store_metrics or {}
    parts = []
    for scode, sinfo in stores_map.items():
        st = store_status.get(scode)
        if not st:
            continue
        detail = _store_metric_detail(smetrics.get(scode) or {})
        parts.append(f"{sinfo.get('flag', '')} {scode}: {badge_map.get(st, st)}{html_lib.escape(detail)}")
    return " · ".join(parts)


def _format_scan_age(state: dict, data: dict) -> str:
    last_ts = state.get("last_scan")
    if isinstance(last_ts, (int, float)) and last_ts > 0:
        mins = max(0, int((time.time() - last_ts) // 60))
        if mins < 60:
            return f"{mins} min fa"
        hours = mins // 60
        return f"{hours}h {mins % 60}m fa"
    return str(data.get("updated_at") or "mai eseguita")


def command(text: str, cfg: dict, state: dict, data: dict):
    cmd, _, arg = text.strip().partition(" ")
    cmd, args = cmd.split("@")[0].lower(), arg.split()
    products = cfg.setdefault("products", [])
    settings = get_settings(cfg)
    stores_map = get_stores(cfg)
    max_products = int(settings["max_products"])
    max_asins = int(settings["max_asins"])

    if cmd in ("/start", "/aiuto", "/help", "/syncmenu"):
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if token and cmd in ("/start", "/syncmenu"):
            sync_bot_commands(token)
        return format_help_html()
    if cmd == "/stato":
        upd = html_lib.escape(str(data.get("updated_at") or "mai eseguita"))
        age_txt = html_lib.escape(_format_scan_age(state, data))
        read_p = data.get("read", 0)
        tot_p = data.get("pages", 0)
        deals = sum(
            1
            for x in data.get("items", [])
            if x.get("alert") and x.get("price_status") == "confirmed"
        )
        total_asins = sum(len(p.get("asins", [])) for p in products)
        queued = bool(state.get("force") or settings.get("pending_scan") or settings.get("pending_discover"))
        runner_txt = "🔄 Scansione in coda" if queued else "🟢 Pronto"
        st_line = _format_store_badges(
            data.get("store_status") or {}, stores_map, data.get("store_metrics")
        )
        store_row = f"\n• Store: {st_line}" if st_line else ""
        return (
            f"📊 <b>Stato PriceTracker</b>\n"
            f"• Ultima scansione: <b>{age_txt}</b> (<code>{upd}</code>)\n"
            f"• Runner: {runner_txt}\n"
            f"• Pagine lette: <code>{read_p}/{tot_p}</code>\n"
            f"• Prodotti attivi: <code>{sum(1 for p in products if not p.get('paused'))}/{len(products)}</code> "
            f"({total_asins} ASIN salvati)\n"
            f"• Offerte confermate: <b>{deals}</b>{store_row}"
        )
    if cmd == "/lista":
        if not products:
            return "Nessun prodotto configurato. Usa <code>/aggiungi Nome | soglia</code>."
        cards = [format_product_slim(p, max_asins, stores_map) for p in products]
        return f"📋 <b>Catalogo monitorato ({len(products)} prodotti)</b>\n\n" + "\n\n".join(cards)
    if cmd == "/offerte":
        prod_by_id = {p["id"]: p for p in products}
        alerts = [
            x
            for x in data.get("items", [])
            if x.get("alert") and x.get("price_status") == "confirmed"
        ]
        if not alerts:
            return "Nessuna offerta sotto soglia nell'ultima ricerca."
        blocks = [format_offer_html(x, prod_by_id.get(x.get("product"))) for x in alerts[:6]]
        return "\n\n".join(blocks)
    if cmd == "/scansiona":
        state["force"] = True
        return "🔄 Ricerca prezzi completa in avvio..."
    if cmd == "/riepilogo" and args and args[0].lower() in ("on", "off"):
        val = args[0].lower()
        cfg.setdefault("settings", {})["summary"] = val == "on"
        return f"Riepilogo automatico: <b>{val}</b>"
    if cmd == "/aggiungi":
        parts = [x.strip() for x in arg.split("|")]
        if max_products > 0 and len(products) >= max_products:
            return f"Massimo {max_products} prodotti: usa prima /rimuovi"
        try:
            name, solo = parts[0], float(parts[1])
            bundle = float(parts[2]) if len(parts) > 2 and parts[2] else solo
        except (IndexError, ValueError):
            return "Uso: <code>/aggiungi Nome | soglia | soglia bundle</code>"
        words = re.findall(r"\w+", name.lower())[:8]
        if not words or not (math.isfinite(solo) and math.isfinite(bundle)) or solo <= 0 or bundle <= 0:
            return "Nome o soglia non validi"
        pid = _slugify_id(name, {p["id"] for p in products})
        min_floor = 150.0 if min(solo, bundle) >= 200 else round(min(solo, bundle) / 2, 2)
        products.append(
            {
                "id": pid,
                "name": name[:80],
                "include": words,
                "exclude": [],
                "stores": list(stores_map),
                "soglie": {"base": [solo, bundle]},
                "min": min_floor,
                "min_manual": True,
                "regole": {},
                "asins": [],
                "pinned_asins": [],
                "ignored_asins": [],
            }
        )
        state["discover"] = pid
        state["force"] = True
        return f"✅ Aggiunto <b>{html_lib.escape(pid)}</b>: {html_lib.escape(name[:80])} ({solo:g} / {bundle:g} €)"

    p = next((p for p in products if args and p["id"] == args[0].lower()), None)
    if not p:
        return "ID prodotto non trovato. Usa <code>/lista</code> per vedere gli ID attivi."
    if cmd == "/info":
        return format_product_detail(p, max_asins, stores_map)
    if cmd == "/rimuovi":
        products.remove(p)
        return f"🗑️ Rimosso: <b>{html_lib.escape(p['id'])}</b> ({html_lib.escape(p['name'])})"
    if cmd in ("/pausa", "/riprendi"):
        p["paused"] = cmd == "/pausa"
        return f"{'⏸️ In pausa' if p['paused'] else '▶️ Riattivato'}: <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/scopri":
        state["discover"] = p["id"]
        state["force"] = True
        return f"🔎 Ricerca nuovi ASIN avviata per <b>{html_lib.escape(p['id'])}</b> ({html_lib.escape(p['name'])})"
    if cmd == "/min":
        if len(args) < 2:
            return "Uso: <code>/min ID valore</code>"
        try:
            mval = float(args[1])
            if not math.isfinite(mval) or mval < 0:
                return "Valore minimo non valido"
            p["min"] = mval
            p["min_manual"] = True
        except ValueError:
            return "Uso: <code>/min ID valore</code>"
        return f"✅ Soglia minima <b>{html_lib.escape(p['id'])}</b>: <code>{p.get('min', 0):g} €</code>"
    if cmd == "/includi":
        if len(args) < 2:
            return "Uso: <code>/includi ID kw1,kw2</code>"
        raw_kws = " ".join(args[1:])
        kws = [k.strip().lower()[:MAX_KEYWORD_LEN] for k in raw_kws.split(",") if k.strip()]
        if not kws:
            return "Nessuna keyword valida"
        p["include"] = kws[:12]
        return f"✅ Keyword incluse aggiornate per <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/escludi":
        if len(args) < 2:
            return "Uso: <code>/escludi ID kw1,kw2</code>"
        kws = [k.strip().lower()[:MAX_KEYWORD_LEN] for k in " ".join(args[1:]).split(",") if k.strip()]
        if not kws:
            return "Nessuna keyword valida"
        exc = p.setdefault("exclude", [])
        for kw in kws:
            if kw not in exc and len(exc) < 40:
                exc.append(kw)
        return f"✅ Escluse su <b>{html_lib.escape(p['id'])}</b>: <code>{html_lib.escape(', '.join(kws))}</code>"
    if cmd == "/negozi":
        if len(args) < 2:
            return f"Uso: <code>/negozi ID {','.join(stores_map)}</code>"
        chosen = [s for s in "".join(args[1:]).upper().split(",") if s in stores_map]
        if not chosen:
            return f"Negozi validi: <code>{','.join(stores_map)}</code>"
        p["stores"] = chosen
        return f"✅ Store <b>{html_lib.escape(p['id'])}</b>: <code>{','.join(chosen)}</code>"
    if cmd == "/segui":
        if len(args) < 2 or not re.fullmatch(r"[A-Z0-9]{10}", args[1].upper()):
            return "Uso: <code>/segui ID ASIN</code> (codice di 10 caratteri)"
        asin = args[1].upper()
        p["ignored_asins"] = [a for a in p.get("ignored_asins", []) if a != asin]
        p["pinned_asins"] = list(dict.fromkeys((p.get("pinned_asins") or []) + [asin]))
        p["asins"] = list(dict.fromkeys(p.get("asins", []) + [asin]))
        _enforce_asin_cap(p, max_asins)
        return f"📌 ASIN <code>{asin}</code> fissato e seguito su <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/sfissa":
        if len(args) < 2 or not re.fullmatch(r"[A-Z0-9]{10}", args[1].upper()):
            return "Uso: <code>/sfissa ID ASIN</code> (codice di 10 caratteri)"
        asin = args[1].upper()
        p["pinned_asins"] = [a for a in (p.get("pinned_asins") or []) if a.upper() != asin]
        return f"🔓 ASIN <code>{asin}</code> rimosso dai fissati su <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/ignora":
        if len(args) < 2 or not re.fullmatch(r"[A-Z0-9]{10}", args[1].upper()):
            return "Uso: <code>/ignora ID ASIN</code>"
        asin = args[1].upper()
        p["asins"] = [a for a in p.get("asins", []) if a != asin]
        p["pinned_asins"] = [a for a in (p.get("pinned_asins") or []) if a != asin]
        ign = p.setdefault("ignored_asins", [])
        if asin not in ign:
            ign.append(asin)
        return f"🚫 ASIN <code>{asin}</code> ignorato su <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/filtro":
        name, value = (args[1].lower(), args[2].lower()) if len(args) > 2 else ("", "")
        if name in BASE_FILTERS and value in BASE_FILTERS[name]:
            p.setdefault("filters", {})[name] = value
            return f"✅ Filtro <code>{name}={value}</code> su <b>{html_lib.escape(p['id'])}</b>"
        if name in p.get("regole", {}) and value in ("on", "tag", "off"):
            p["regole"][name]["mode"] = value
            return f"✅ Regola <code>{name}={value}</code> su <b>{html_lib.escape(p['id'])}</b>"
        return "Uso: <code>/filtro ID venditore|formato|condizione|verificati|regola valore</code>"
    if cmd == "/regola":
        if len(args) < 3:
            return "Uso: <code>/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>"
        rname = re.sub(r"[^a-z0-9_-]", "", args[1].lower())[:24]
        rest = " ".join(args[2:]).strip()
        if not rname or not rest:
            return "Nome regola non valido"
        regole = p.setdefault("regole", {})
        if rest.lower() == "del":
            regole.pop(rname, None)
            rule_labels = (p.get("labels") or {}).get("rules")
            if isinstance(rule_labels, dict):
                rule_labels.pop(rname, None)
            return f"🗑️ Regola <b>{html_lib.escape(rname)}</b> rimossa da <b>{html_lib.escape(p['id'])}</b>"
        rule = regole.setdefault(rname, {"mode": "on", "match": [], "reject": []})
        for token in [x.strip() for x in rest.split("|") if x.strip()]:
            low = token.lower()
            if low in ("on", "tag", "off"):
                rule["mode"] = low
            elif low == "trust":
                rule["trust_saved"] = True
            elif low == "notrust":
                rule["trust_saved"] = False
            elif token.startswith("+"):
                kws = [k.strip().lower()[:MAX_KEYWORD_LEN] for k in token[1:].split(",") if k.strip()]
                rule["match"] = list(dict.fromkeys(rule.get("match", []) + kws))[:MAX_KEYWORDS_PER_RULE]
            elif token.startswith("-"):
                kws = [k.strip().lower()[:MAX_KEYWORD_LEN] for k in token[1:].split(",") if k.strip()]
                rule["reject"] = list(dict.fromkeys(rule.get("reject", []) + kws))[:MAX_KEYWORDS_PER_RULE]
            else:
                return "Uso: <code>/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust</code>"
        return f"✅ Regola <b>{html_lib.escape(rname)}</b> salvata su <b>{html_lib.escape(p['id'])}</b>"
    if cmd == "/soglia":
        rest = args[1:]
        if not rest:
            return "Uso: <code>/soglia ID [variante] solo [bundle] | variante del</code>"
        if len(rest) == 2 and rest[1].lower() == "del":
            vdel = re.sub(r"[^a-z0-9_-]", "", rest[0].lower())[:20]
            if vdel == "base" or vdel not in p.get("soglie", {}):
                return "Variante non eliminabile o inesistente"
            p["soglie"].pop(vdel, None)
            return f"🗑️ Variante <b>{html_lib.escape(vdel)}</b> rimossa da <b>{html_lib.escape(p['id'])}</b>"
        variant = "base"
        nums = []
        non_nums = []
        for tok in rest:
            try:
                nums.append(float(tok))
            except ValueError:
                non_nums.append(tok)
        if len(non_nums) > 1 or not (1 <= len(nums) <= 2):
            return "Uso: <code>/soglia ID [variante] solo [bundle]</code>"
        if non_nums:
            variant = re.sub(r"[^a-z0-9_-]", "", non_nums[0].lower())[:20] or "base"
        solo = nums[0]
        bundle = nums[1] if len(nums) > 1 else solo
        if not (math.isfinite(solo) and math.isfinite(bundle)) or solo <= 0 or bundle <= 0:
            return "Soglie non valide"
        p.setdefault("soglie", {})[variant] = [solo, bundle]
        return f"✅ Soglia <b>{html_lib.escape(p['id'])}</b> [{html_lib.escape(variant)}]: <code>{solo:g} / {bundle:g} €</code>"
    return format_help_html()


def read_commands(cfg: dict, state: dict, data: dict) -> bool:
    """Esegue eventuali comandi da repository_dispatch o polling. Ritorna True se cfg è cambiato."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chats = _authorized_chats()
    if not token or not chats:
        return False
    cmd_text = os.environ.get("TELEGRAM_COMMAND_TEXT", "").strip()
    if cmd_text:
        cmd_chat = os.environ.get("TELEGRAM_COMMAND_CHAT_ID", "").strip()
        if not cmd_chat or cmd_chat not in chats:
            return False
        upd_raw = os.environ.get("TELEGRAM_UPDATE_ID", "").strip()
        processed = list(
            state.get("processed_updates") or data.get("processed_updates") or []
        )
        if upd_raw.isdigit():
            upd_id = int(upd_raw)
            if upd_id in processed:
                print(f"Update {upd_id} già elaborato, ignorato")
                return False
            processed = (processed + [upd_id])[-MAX_PROCESSED_UPDATES:]
            state["processed_updates"] = processed
            state.pop("last_update_id", None)
        before = json.dumps(cfg, sort_keys=True)
        reply = command(cmd_text, cfg, state, data)
        if not upd_raw.startswith("cron-"):
            cmd_head = cmd_text.split()[0].lower()
            cmd_parts = cmd_text.split()
            if cmd_head == "/offerte":
                prod_by_id = {p["id"]: p for p in cfg.get("products", [])}
                alerts = [
                    x
                    for x in data.get("items", [])
                    if x.get("alert") and x.get("price_status") == "confirmed"
                ]
                if alerts:
                    for x in alerts[:6]:
                        telegram(
                            format_offer_html(x, prod_by_id.get(x.get("product"))),
                            reply_markup=offer_keyboard(x),
                        )
                else:
                    telegram(reply)
            else:
                kb = None
                if cmd_head.startswith("/lista"):
                    kb = list_keyboard(cfg.get("products", []))
                elif cmd_head == "/stato":
                    kb = status_keyboard(cfg, state)
                elif cmd_head == "/info" and len(cmd_parts) > 1:
                    p_match = next((p for p in cfg.get("products", []) if p["id"] == cmd_parts[1].lower()), None)
                    if p_match:
                        kb = info_keyboard(p_match)
                telegram(reply, reply_markup=kb)
        return json.dumps(cfg, sort_keys=True) != before

    if os.environ.get("ENABLE_POLLING") != "1":
        return False
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": state.get("offset", 0)},
            timeout=20,
        )
        if r.status_code != 200:
            return False
        updates = r.json().get("result", [])
    except (requests.RequestException, ValueError) as e:
        print(f"Errore Telegram: {type(e).__name__}")
        return False
    before = json.dumps(cfg, sort_keys=True)
    for u in updates:
        state["offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) in chats and m.get("text"):
            telegram(command(m["text"], cfg, state, data))
    return json.dumps(cfg, sort_keys=True) != before


def title_ok(title: str, p: dict, default_excludes: list[str] | None = None) -> bool:
    t = title.lower()
    inc_terms = []
    for group in p.get("include", []):
        alts = [a.strip().lower() for a in str(group).split("|") if a.strip()]
        if alts and not any(_kw_in_text(alt, t) for alt in alts):
            return False
        inc_terms.extend(alts)
    inc_joined = " ".join(inc_terms)
    base_excl = default_excludes if default_excludes is not None else c.DEFAULT_EXCLUDE_WORDS
    auto_exclude = [w for w in base_excl if w not in inc_joined]
    return not any(_kw_in_text(w.lower(), t) for w in (p.get("exclude", []) + auto_exclude))


def parse_price_text(text: str) -> float | None:
    if not text:
        return None
    digits = re.sub(r"[^\d,.]", "", text)
    m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
    if not m:
        return None
    whole = re.sub(r"[.,]", "", m.group(1))
    return float(f"{whole}.{m.group(2)}")


def price_with_status(soup, html: str, price: float | None, store_vat: float = 1.22):
    """Ritorna (prezzo, stato, netto): 'confirmed', 'estimated' o 'unavailable'.
    Con consegna non italiana non deduce l'IVA dai centesimi (.00) ed applica sempre store_vat.
    """
    if price is None:
        return None, "unavailable", None
    italy = c.is_italian_delivery(soup)
    explicit_net = c.has_explicit_vat_excluded(soup)
    if explicit_net or not italy:
        return round(price * store_vat, 2), "estimated", price
    return price, "confirmed", None


def price_of(soup, html: str = "", asin: str | None = None) -> float | None:
    box = soup.select_one("#corePriceDisplay_desktop_feature_div, #corePrice_feature_div")
    if box:
        for sel in (
            ".priceToPay .a-offscreen",
            ".apexPriceToPay .a-offscreen",
            ".reinventPricePriceToPayMargin .a-offscreen",
            ".a-price:not(.a-text-price) .a-offscreen",
        ):
            for el in box.select(sel):
                parent = el.find_parent(class_="a-price")
                if parent and parent.get("data-a-color") == "secondary":
                    continue
                if el.find_parent(class_="basisPrice") or el.find_parent(class_="a-text-price"):
                    continue
                val = parse_price_text(el.get_text())
                if val is not None:
                    return val
    fb = c.extract_fallback_price(soup, html, expected_asin=asin) if html else None
    if fb is not None:
        return fb
    return c.extract_buying_choices_price(soup)


def discovery_queries(p: dict) -> list[str]:
    base = p["name"]
    low_base = base.lower()
    queries = [base]
    if "playstation 5" in low_base:
        queries.extend(["PS5", "PlayStation 5 Slim", "PlayStation 5 Digital", "PlayStation 5 Pro"])
    for variant in p.get("soglie", {}):
        if variant != "base" and variant.lower() not in low_base:
            queries.append(f"{base} {variant}")
    return list(dict.fromkeys(queries))


def _kw_in_text(kw: str, low_text: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", low_text))


def evaluate_rules(p: dict, details: str, asin: str) -> tuple[dict[str, str], bool]:
    """Valuta le regole dinamiche di p sulle specifiche prodotto. Ritorna (tags, rules_ok)."""
    low = details.lower()
    tags = {}
    rules_ok = True
    tracked_asins = set(p.get("asins") or []) | set(p.get("pinned_asins") or [])
    for rname, rule in p.get("regole", {}).items():
        mode = rule.get("mode", "on")
        if mode == "off":
            continue
        reject_kws = [k.lower() for k in rule.get("reject", []) if k]
        match_kws = [k.lower() for k in rule.get("match", []) if k]
        if any(_kw_in_text(k, low) for k in reject_kws):
            status = "no"
        elif any(_kw_in_text(k, low) for k in match_kws):
            status = "ok"
        elif rule.get("trust_saved") and asin in tracked_asins:
            status = "probabile"
        else:
            status = "n.d."
        tags[rname] = status
        if mode == "on" and status not in ("ok", "probabile"):
            rules_ok = False
    return tags, rules_ok


def match_variant_and_bundle(
    p: dict, title: str, bundle_keywords: list[str] | None = None
) -> tuple[str, bool, float]:
    """Determina variante di soglia (con priorità pro > digital) e se è bundle."""
    soglie = p.get("soglie") or {}
    matched_variant = "base"
    cleaned_title = title
    ordered_variants = sorted(
        [v for v in soglie if v != "base"],
        key=lambda v: (0 if v.lower() == "pro" else 1, -len(v)),
    )
    for variant in ordered_variants:
        pat = re.compile(rf"\b{re.escape(variant)}\w*\b", re.I)
        if pat.search(title):
            matched_variant = variant
            cleaned_title = pat.sub("", cleaned_title)
            break

    has_bundle_kw = bool(GENERIC_BUNDLE_RE.search(cleaned_title))
    if not has_bundle_kw and bundle_keywords:
        has_bundle_kw = any(
            re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", cleaned_title, re.I)
            for kw in bundle_keywords
            if kw
        )
    has_edition_kw = bool(EDITION_WORD_RE.search(cleaned_title))
    bundle = has_bundle_kw or (has_edition_kw and matched_variant == "base")
    pair = soglie.get(matched_variant) or soglie.get("base") or [0, 0]
    target = pair[int(bundle)]
    return matched_variant, bundle, target


def _rank_candidates(
    p: dict,
    store: str,
    saved_asins: list[str],
    found: list[str],
    previous: list[str],
    old: dict,
    max_asins: int,
) -> list[str]:
    """Priorità ai fissati (pinned_asins), poi salvati, poi scoperti/precedenti, ordinati per checked_at."""
    ignored = set(p.get("ignored_asins") or [])
    pinned = [a.upper() for a in (p.get("pinned_asins") or []) if a and a.upper() not in ignored]
    pinned_set = set(pinned)
    saved_set = set(saved_asins)
    pool = list(dict.fromkeys(pinned + saved_asins + found + previous))

    def sort_key(asin: str) -> tuple[int, str]:
        if asin in pinned_set:
            tier = 0
        elif asin in saved_set:
            tier = 1
        else:
            tier = 2
        checked_at = old.get((p["id"], store, asin), {}).get("checked_at", "")
        return (tier, checked_at)

    return sorted(pool, key=sort_key)[:max_asins]


def search(
    sess, domain: str, p: dict, query: str | None = None, default_excludes: list[str] | None = None
) -> list[str]:
    q = query or p["name"]
    search_url = f"https://www.{domain}/s?k={quote_plus(q)}"
    html = c.fetch_html_with_retry(sess, search_url, referer=f"https://www.{domain}/")
    if not html or html == "NOT_FOUND":
        return []
    ignored = set(p.get("ignored_asins") or [])
    found = []
    for el in BeautifulSoup(html, "html.parser").select("[data-component-type='s-search-result']"):
        asin = (el.get("data-asin") or "").upper()
        if not asin or asin in ignored:
            continue
        h = el.select_one("h2")
        if h and title_ok(h.get_text(" ", strip=True), p, default_excludes):
            cost = el.select_one(".a-price:not(.a-text-price) .a-offscreen")
            val = parse_price_text(cost.get_text()) if cost else None
            if val is None or val >= p.get("min", 0):
                found.append(asin)
    return found


def check(
    sess,
    store: str,
    p: dict,
    asin: str,
    stores_map: dict | None = None,
    defaults: dict | None = None,
    referer: str | None = None,
):
    asin = asin.upper()
    if asin in set(p.get("ignored_asins") or []):
        return False
    smap = stores_map or DEFAULT_STORES
    sinfo = smap[store]
    domain = sinfo["domain"]
    vat_mult = float(sinfo.get("vat", 1.22))
    flag = sinfo.get("flag", "")
    defs = defaults or {}
    default_excludes = defs.get("exclude_title_words")
    bundle_keywords = defs.get("bundle_keywords")

    url = canonical_url(domain, asin)
    html = c.fetch_html_with_retry(sess, url, referer=referer)
    if html == "NOT_FOUND":
        return "NOT_FOUND"
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    t = soup.select_one("#productTitle")
    if not t:
        return None
    title = t.get_text(strip=True)
    pinned = asin in set(p.get("pinned_asins") or [])
    if not pinned and not title_ok(title, p, default_excludes):
        return False
    details = c.extract_product_details(soup)
    condition = c.detect_condition(soup, title)
    amazon, seller, _ = c.detect_amazon_seller(soup, html)
    seller_type = c.classify_seller(soup, amazon, seller)
    price = price_of(soup, html, asin=asin)
    price, price_status, net_price = price_with_status(soup, html, price, vat_mult)
    vat_excluded = price_status == "estimated"

    if price is not None and price < p.get("min", 0):
        if not pinned:
            return False
        price = None
        price_status = "unavailable"

    tags, rules_ok = evaluate_rules(p, details, asin)
    variant, bundle, target = match_variant_and_bundle(p, title, bundle_keywords)
    f = filters(p)

    cond_ok = (
        f["condizione"] == "tutti"
        or (f["condizione"] == "usato" and condition == "used")
        or (f["condizione"] == "nuovo" and condition != "used")
    )
    verified = price_status == "confirmed" and condition == "new" and (
        amazon or (f["venditore"] != "amazon" and seller_type != "unknown")
    )
    ok = (
        cond_ok
        and price is not None
        and price_status == "confirmed"
        and target > 0
        and price <= target
        and rules_ok
        and seller_type in SELLERS[f["venditore"]]
        and f["formato"] in ("tutti", "bundle" if bundle else "console")
        and (f["verificati"] == "off" or verified)
    )
    return {
        "product": p["id"],
        "store": store,
        "flag": flag,
        "asin": asin,
        "title": title[:140],
        "price": price,
        "price_status": price_status,
        "net_price": net_price,
        "vat_excluded": vat_excluded,
        "vat_rate": round((vat_mult - 1) * 100),
        "target": target,
        "variant": variant,
        "bundle": bundle,
        "condition": condition,
        "seller_type": seller_type,
        "tags": tags,
        "verified": verified,
        "alert": ok,
        "url": url,
        "checked_at": datetime.now(timezone.utc).strftime(FMT),
        "stale": False,
    }


def line(x: dict) -> str:
    head = "OFFERTA" if x["verified"] else "DA VERIFICARE"
    tags_lines = "".join(f"\n{k.capitalize()}: {v}" for k, v in (x.get("tags") or {}).items())
    return f"{head}: {x['price']:.2f} € Amazon {x['store']}\n{x['title']}{tags_lines}\n{x['url']}"


def age_hours(x: dict) -> float:
    seen = datetime.strptime(x["checked_at"], FMT).replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() / 3600


def _is_valid_asin_item(
    item: dict, p: dict | None = None, default_excludes: list[str] | None = None
) -> bool:
    """Valida l'identità del prodotto scoperto, senza vincoli su soglie, venditore o disponibilità."""
    if p and item.get("asin") in set(p.get("ignored_asins") or []):
        return False
    if p and not title_ok(item.get("title", ""), p, default_excludes):
        return False
    tags = item.get("tags") or {}
    if any(v == "no" for v in tags.values()):
        return False
    if p:
        for rname, rule in p.get("regole", {}).items():
            if rule.get("mode", "on") == "on" and tags.get(rname) == "no":
                return False
    price = item.get("price")
    min_floor = float((p or {}).get("min", 0) or 0)
    if price is not None and min_floor > 0 and price < min_floor:
        return False
    return True


def _normalize_stale_item(
    x: dict,
    stores_map: dict,
    p: dict | None = None,
    default_excludes: list[str] | None = None,
) -> dict | None:
    if age_hours(x) > 12:
        return None
    clean = {k: v for k, v in x.items() if k != "raw_price"}
    if "battery" in clean:
        legacy = clean.pop("battery")
        bmap = {"dichiarata": "ok", "probabile": "probabile", "no": "no", "non verificata": "n.d."}
        tags = dict(clean.get("tags") or {})
        tags.setdefault("batteria", bmap.get(legacy, legacy))
        clean["tags"] = tags
    if p is not None:
        if p.get("paused") or clean.get("asin") in set(p.get("ignored_asins") or []):
            return None
        pinned = clean.get("asin") in set(p.get("pinned_asins") or [])
        if not pinned and not title_ok(clean.get("title", ""), p, default_excludes):
            return None
        old_tags = dict(clean.get("tags") or {})
        eval_tags, _ = evaluate_rules(p, clean.get("title", ""), clean.get("asin", ""))
        merged_tags = {}
        for rname, rule in p.get("regole", {}).items():
            mode = rule.get("mode", "on")
            if mode == "off":
                continue
            st = eval_tags.get(rname, "n.d.")
            if st == "n.d." and old_tags.get(rname) in ("ok", "no"):
                st = old_tags[rname]
            merged_tags[rname] = st
            if mode == "on" and st not in ("ok", "probabile"):
                return None
        clean["tags"] = merged_tags
    sinfo = stores_map.get(clean.get("store", ""), {})
    clean.setdefault("flag", sinfo.get("flag", ""))
    clean.setdefault("vat_rate", round((float(sinfo.get("vat", 1.22)) - 1) * 100))
    if sinfo.get("domain") and clean.get("asin"):
        clean["url"] = canonical_url(sinfo["domain"], clean["asin"])
    return {**clean, "stale": True, "alert": False}


def _placeholder_ocr_item(
    p: dict, store: str, asin: str, stores_map: dict, bundle_keywords: list[str] | None = None
) -> dict:
    sinfo = stores_map.get(store, {})
    variant, bundle, target = match_variant_and_bundle(p, p["name"], bundle_keywords)
    return {
        "product": p["id"],
        "store": store,
        "flag": sinfo.get("flag", ""),
        "asin": asin,
        "title": p["name"][:140],
        "price": None,
        "price_status": "unavailable",
        "net_price": None,
        "vat_excluded": False,
        "vat_rate": round((float(sinfo.get("vat", 1.22)) - 1) * 100),
        "target": target,
        "variant": variant,
        "bundle": bundle,
        "condition": "new",
        "seller_type": "unknown",
        "tags": {},
        "verified": False,
        "alert": False,
        "url": canonical_url(sinfo.get("domain", store), asin),
        "checked_at": datetime.now(timezone.utc).strftime(FMT),
        "stale": True,
    }


def _update_item_history(item: dict, prev_item: dict | None) -> None:
    hist = list((prev_item or {}).get("history") or []) if (prev_item or {}).get("price_status") else []
    price = item.get("price")
    if isinstance(price, (int, float)) and item.get("price_status") == "confirmed":
        if not hist or hist[-1].get("p") != price:
            hist.append({"t": item["checked_at"], "p": price})
    item["history"] = hist[-MAX_HISTORY_POINTS:]


def _merge_discovered_asins(
    discovered_by_pid: dict[str, list[str]],
    max_asins: int,
    clear_pending_scan: bool = False,
    clear_pending_discover: str | None = None,
) -> dict[str, set[str]]:
    """Rilegge data/products.json dal disco preservando modifiche concorrenti e pinned_asins."""
    added_by_pid: dict[str, set[str]] = {}
    latest_cfg = load(PRODUCTS, None)
    if not latest_cfg or "products" not in latest_cfg:
        return added_by_pid
    before_dump = json.dumps(latest_cfg, sort_keys=True)
    latest_settings = latest_cfg.get("settings")
    if isinstance(latest_settings, dict):
        if clear_pending_scan and latest_settings.get("pending_scan"):
            latest_settings.pop("pending_scan", None)
        if clear_pending_discover and latest_settings.get("pending_discover") == clear_pending_discover:
            latest_settings.pop("pending_discover", None)

    for p in latest_cfg["products"]:
        pid = p.get("id")
        ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
        _enforce_asin_cap(p, max_asins)
        cur_asins = list(p.get("asins") or [])
        for raw_asin in discovered_by_pid.get(pid, []):
            asin = raw_asin.upper()
            if asin not in ignored and asin not in cur_asins and len(cur_asins) < max_asins:
                cur_asins.append(asin)
                added_by_pid.setdefault(pid, set()).add(asin)
        p["asins"] = cur_asins
        _enforce_asin_cap(p, max_asins)

    if json.dumps(latest_cfg, sort_keys=True) != before_dump:
        save(PRODUCTS, latest_cfg)
    return added_by_pid


def _build_store_metrics(
    status: str,
    geo_ok: bool,
    store_pages: int,
    store_read: int,
    store_priced: int,
    store_blocks: int,
    store_trip_no_buybox: bool,
    raw_tele: dict | None = None,
) -> dict:
    tele = raw_tele or {}
    return {
        "status": status,
        "geo_ok": bool(tele.get("geo_ok", geo_ok)),
        "pages": store_pages,
        "read": store_read,
        "priced": store_priced,
        "blocks": store_blocks,
        "no_buybox_trip": bool(store_trip_no_buybox),
        "requests": int(tele.get("requests") or 0),
        "ok_200": int(tele.get("ok_200") or 0),
        "not_found": int(tele.get("not_found") or 0),
        "http_403": int(tele.get("http_403") or 0),
        "http_429": int(tele.get("http_429") or 0),
        "http_503": int(tele.get("http_503") or 0),
        "waf_blocks": int(tele.get("waf_blocks") or 0),
        "net_errors": int(tele.get("net_errors") or 0),
        "retries": int(tele.get("retries") or 0),
        "last_error": tele.get("last_error"),
    }


def scan(cfg: dict, state: dict, data: dict) -> None:
    started_ts = time.time()
    stores_map = get_stores(cfg)
    settings = get_settings(cfg)
    defaults = get_defaults(cfg)
    default_excludes = defaults.get("exclude_title_words")
    bundle_keywords = defaults.get("bundle_keywords")
    max_asins = int(settings["max_asins"])
    max_pages = int(settings.get("max_pages_per_run", 32))

    valid_pid_stores = {
        (p["id"], s) for p in cfg.get("products", []) for s in p.get("stores", [])
    }
    ignored_by_pid = {
        p["id"]: set(p.get("ignored_asins") or []) for p in cfg.get("products", [])
    }
    old = {
        (x["product"], x["store"], x["asin"]): x
        for x in data.get("items", [])
        if (x.get("product"), x.get("store")) in valid_pid_stores
        and x.get("asin") not in ignored_by_pid.get(x.get("product"), set())
    }

    prev_prices = state.setdefault("prev_prices", {})
    last_disc_map = state.setdefault("last_discovery", {})
    pending_scan = bool(settings.get("pending_scan"))
    pending_discover = settings.get("pending_discover")
    force_discover_pid = state.get("discover") or pending_discover
    items, pages, read = [], 0, 0
    active = [p for p in cfg["products"] if not p.get("paused")]
    prod_by_id = {p["id"]: p for p in cfg["products"]}
    discovered_notes = []
    discovered_by_pid: dict[str, list[str]] = {}
    discovered_items: list[dict] = []
    discovery_executed_pids: set[str] = set()

    store_codes = list(stores_map.keys())
    rot_s = int(state.get("store_rot", 0)) % max(1, len(store_codes))
    store_codes = store_codes[rot_s:] + store_codes[:rot_s]
    state["store_rot"] = (rot_s + 1) % max(1, len(store_codes))

    if len(active) > 1:
        rot_p = int(state.get("prod_rot", 0)) % len(active)
        active = active[rot_p:] + active[:rot_p]
        state["prod_rot"] = (rot_p + 1) % len(active)

    active_store_codes = [
        sc for sc in store_codes if any(sc in p.get("stores", []) for p in active)
    ]
    global_blocked = 0
    cooldown_used = False
    store_status: dict[str, str] = {}
    store_metrics: dict[str, dict] = {}

    for s_idx, store in enumerate(active_store_codes):
        sinfo = stores_map[store]
        domain = sinfo["domain"]
        keepa_id = sinfo.get("keepa_id", 8)
        lang = sinfo.get("lang")
        wanted = [p for p in active if store in p["stores"]]
        if not wanted:
            continue

        remaining_stores = len(active_store_codes) - s_idx
        if max_pages > 0:
            rem_global = max(0, max_pages - pages)
            store_cap = math.ceil(rem_global / max(1, remaining_stores))
            store_page_limit = pages + store_cap
        else:
            store_page_limit = 10**9

        if global_blocked >= 4:
            store_status[store] = "skipped"
            store_metrics[store] = _build_store_metrics(
                "skipped", False, 0, 0, 0, 0, False, None
            )
            for p in wanted:
                seen_asins = set()
                for k, x in old.items():
                    if k[:2] == (p["id"], store):
                        seen_asins.add(k[2])
                        rec = _normalize_stale_item(x, stores_map, p, default_excludes)
                        if rec:
                            items.append(rec)
                for asin in p.get("asins", []):
                    if asin not in seen_asins and asin not in ignored_by_pid.get(p["id"], set()):
                        items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))
            continue

        sess, geo_ok = c.create_italian_shipping_session(store, domain, lang)
        store_blocks = 0
        consecutive_no_price = 0
        store_priced = 0
        store_pages = 0
        store_read = 0
        store_trip_no_buybox = False

        for p_idx, p in enumerate(wanted):
            remaining_prods = len(wanted) - p_idx
            if max_pages > 0:
                rem_store = max(0, store_page_limit - pages)
                prod_cap = math.ceil(rem_store / max(1, remaining_prods))
                prod_page_limit = pages + prod_cap
            else:
                prod_page_limit = 10**9

            saved_asins = [a for a in p.get("asins", []) if a not in ignored_by_pid.get(p["id"], set())]
            is_manual_disc = force_discover_pid == p["id"]
            due_disc = (started_ts - float(last_disc_map.get(p["id"], 0))) >= DISCOVERY_INTERVAL_SEC
            needs_discovery = is_manual_disc or (len(saved_asins) < max_asins and due_disc)
            previous = [
                k[2]
                for k in old
                if k[:2] == (p["id"], store)
                and k[2] not in ignored_by_pid.get(p["id"], set())
            ]

            found = []
            search_referer = None
            if (
                needs_discovery
                and not store_trip_no_buybox
                and global_blocked < 4
                and pages < prod_page_limit
            ):
                queries = discovery_queries(p)
                q_idx = state.setdefault("query_idx", {}).get(f"{p['id']}_{store}", 0)
                chosen_query = queries[q_idx % len(queries)]
                state["query_idx"][f"{p['id']}_{store}"] = (q_idx + 1) % len(queries)
                pages += 1
                store_pages += 1
                discovery_executed_pids.add(p["id"])
                found = search(sess, domain, p, chosen_query, default_excludes)[:8]
                if found:
                    search_referer = f"https://www.{domain}/s?k={quote_plus(chosen_query)}"

            asins = _rank_candidates(
                p, store, saved_asins, found, previous, old, max_asins
            )
            processed_asins = set(asins)

            for asin in asins:
                prev_item = old.get((p["id"], store, asin))
                if store_trip_no_buybox:
                    if prev_item:
                        rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes)
                        if rec:
                            items.append(rec)
                    elif asin in saved_asins:
                        items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))
                    continue
                budget_ok = pages < prod_page_limit
                if global_blocked < 4 and budget_ok:
                    pages += 1
                    store_pages += 1
                    ref = search_referer if asin in found else None
                    res = check(sess, store, p, asin, stores_map, defaults, referer=ref)
                    if res == "NOT_FOUND":
                        if prev_item:
                            rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes)
                            if rec:
                                items.append(rec)
                        time.sleep(random.uniform(1.5, 3.0))
                        continue
                    if res is None:
                        global_blocked += 1
                        store_blocks += 1
                        if global_blocked == 2 and not cooldown_used:
                            cooldown_used = True
                            time.sleep(random.uniform(20, 30))
                        else:
                            time.sleep(random.uniform(4, 7))
                        if prev_item:
                            rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes)
                            if rec:
                                items.append(rec)
                        elif asin in saved_asins:
                            items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))
                        continue
                    if res is False:
                        time.sleep(random.uniform(2, 4))
                        continue

                    global_blocked = max(0, global_blocked - 1)
                    read += 1
                    store_read += 1
                    if res.get("price") is None:
                        consecutive_no_price += 1
                        if consecutive_no_price >= int(settings.get("no_buybox_limit", NO_BUYBOX_LIMIT)):
                            store_trip_no_buybox = True
                    else:
                        consecutive_no_price = 0
                        store_priced += 1
                    _update_item_history(res, prev_item)
                    items.append(res)
                    already_queued = asin in discovered_by_pid.get(p["id"], [])
                    if (
                        asin not in saved_asins
                        and not already_queued
                        and len(saved_asins) + len(discovered_by_pid.get(p["id"], [])) < max_asins
                        and _is_valid_asin_item(res, p, default_excludes)
                    ):
                        discovered_by_pid.setdefault(p["id"], []).append(asin)
                        discovered_items.append(res)
                        discovered_notes.append(f"{p['id']}: +{asin} ({res['title'][:45]})")
                    time.sleep(random.uniform(4, 7))
                else:
                    if prev_item:
                        rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes)
                        if rec:
                            items.append(rec)
                    elif asin in saved_asins:
                        items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))

            # Conserva eventuali altre schede entro 12h non incluse nello slice [:max_asins]
            for k, prev_item in old.items():
                if k[:2] == (p["id"], store) and k[2] not in processed_asins:
                    rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes)
                    if rec:
                        items.append(rec)

        if store_blocks >= 2:
            st_val = "blocked"
        elif store_trip_no_buybox:
            st_val = "partial" if store_priced > 0 else "skipped"
        elif store_priced == 0 and store_read == 0:
            st_val = "skipped"
        else:
            st_val = "partial" if store_blocks == 1 else "ok"
        store_status[store] = st_val
        get_tele = getattr(c, "get_store_telemetry", None)
        raw_tele = get_tele(sess) if callable(get_tele) else {}
        store_metrics[store] = _build_store_metrics(
            st_val,
            geo_ok,
            store_pages,
            store_read,
            store_priced,
            store_blocks,
            store_trip_no_buybox,
            raw_tele,
        )

        keepa = c.fetch_keepa_prices([x["asin"] for x in items if x["store"] == store], keepa_id)
        for x in items:
            if x["store"] == store and x["asin"] in keepa:
                x["keepa"] = keepa[x["asin"]]

    for pid in discovery_executed_pids:
        last_disc_map[pid] = started_ts

    # Fallback Keepa Chart OCR in RAM per ASIN salvati senza prezzo (anche su store bloccati/saltati, sempre come riferimento)
    ocr_used = 0
    for x in items:
        if x.get("price") is not None:
            continue
        if x.get("stale") and store_status.get(x.get("store")) not in ("blocked", "skipped"):
            continue
        p = prod_by_id.get(x["product"])
        if not p or x["asin"] not in (p.get("asins") or []):
            continue
        if ocr_used < MAX_OCR_PER_RUN:
            ocr_used += 1
            ocr_price = c.fetch_keepa_chart_ocr(
                x["asin"],
                x["store"],
                min_val=float(p.get("min", 0)),
                max_val=OCR_MAX_PRICE_CEILING,
            )
            if ocr_price is not None:
                x["price"] = ocr_price
                x["price_status"] = "estimated"
                x["price_source"] = "keepa_ocr"
                x["alert"] = False

    added_by_pid = _merge_discovered_asins(
        discovered_by_pid,
        max_asins,
        clear_pending_scan=pending_scan,
        clear_pending_discover=pending_discover,
    )
    for item in discovered_items:
        if item["asin"] in added_by_pid.get(item["product"], set()):
            telegram(
                format_discovered_asin_html(item, prod_by_id.get(item["product"])),
                silent=True,
                reply_markup=offer_keyboard(item),
            )

    if pages > 0 and read == 0 and not items and old:
        for x in old.values():
            rec = _normalize_stale_item(
                x, stores_map, prod_by_id.get(x.get("product")), default_excludes
            )
            if rec:
                items.append(rec)

    # Registra prev_prices sulle pagine reali lette (None se senza buybox, ignorando OCR)
    was_unavailable_by_key: dict[str, bool] = {}
    for x in items:
        if x.get("stale"):
            continue
        key = f"{x['product']}_{x['store']}_{x['asin']}"
        real_price = None if x.get("price_source") == "keepa_ocr" else x.get("price")
        was_unavailable_by_key[key] = key in prev_prices and prev_prices[key] is None
        prev_prices[key] = real_price

    # Mantiene tutte le schede (incluse quelle "Non disponibile" con price=None)
    deduped: dict[tuple[str, str, str], dict] = {}
    for x in items:
        sinfo = stores_map.get(x.get("store", ""), {})
        if sinfo.get("domain") and x.get("asin"):
            x["url"] = canonical_url(sinfo["domain"], x["asin"])
        dkey = (x["product"], x["store"], x["asin"])
        prev_d = deduped.get(dkey)
        if prev_d is None or (prev_d.get("stale") and not x.get("stale")):
            deduped[dkey] = x
    items = list(deduped.values())

    alerted = state.setdefault("alerted", {})
    new_alerts = []
    for x in items:
        if x["stale"]:
            continue
        if x.get("price_status") != "confirmed":
            x["alert"] = False
        key = f"{x['product']}_{x['store']}_{x['asin']}"
        was_unavailable = was_unavailable_by_key.get(key, False)

        if not x["alert"]:
            if x["price"] is not None and x["price"] > x["target"]:
                alerted.pop(key, None)
        else:
            prev_alert_price = alerted.get(key)
            if prev_alert_price is not None and prev_alert_price > x["target"]:
                alerted.pop(key, None)
                prev_alert_price = None
            significant_drop = (
                prev_alert_price is not None and (prev_alert_price - x["price"]) >= 5.0
            )
            if prev_alert_price is None or was_unavailable or significant_drop:
                new_alerts.append((key, x))

    for key, x in new_alerts[:6]:
        p = prod_by_id.get(x["product"])
        if telegram(format_offer_html(x, p), reply_markup=offer_keyboard(x)):
            alerted[key] = x["price"]

    now = datetime.now(timezone.utc)
    elapsed_s = max(1, int(round(time.time() - started_ts)))
    recap_enabled = get_settings(cfg).get("summary", state.get("summary", True))
    if recap_enabled:
        esc = html_lib.escape
        active_deals = [
            x
            for x in items
            if x.get("alert") and x.get("price_status") == "confirmed"
        ]
        st_line = _format_store_badges(store_status, stores_map, store_metrics)
        if pages > 0 and read == 0:
            recap_lines = [
                f"⚠️ <b>Recap scansione</b> · {now.strftime('%H:%M')} UTC ({elapsed_s}s)",
                "• Stato: anti-bot Amazon attivo (0 pagine lette).",
            ]
            if st_line:
                recap_lines.append(f"• Store: {st_line}")
        else:
            recap_lines = [
                f"📊 <b>Recap scansione</b> · {now.strftime('%H:%M')} UTC ({elapsed_s}s)",
                f"• Copertura: <code>{read}/{pages}</code> pagine · <code>{len(active)}/{len(cfg['products'])}</code> prodotti attivi",
            ]
            if active_deals:
                recap_lines.append(f"• <b>Offerte confermate ({len(active_deals)}):</b>")
                for idx, x in enumerate(active_deals[:6], 1):
                    pname = esc((prod_by_id.get(x["product"]) or {}).get("name", x["product"]))
                    diff = x["price"] - x["target"]
                    recap_lines.append(
                        f"  {idx}. {x.get('flag', '')} {pname} — <b>{x['price']:.2f} €</b> ({diff:+.2f} €)"
                    )
            else:
                recap_lines.append("• Offerte confermate: <b>0</b>")

            if st_line:
                recap_lines.append(f"• Store: {st_line}")

            if discovered_notes:
                recap_lines.append("• Nuovi ASIN: " + ", ".join(f"<code>{esc(n)}</code>" for n in discovered_notes[:4]))

        recap_kb = list_keyboard(cfg["products"])
        dash_url = os.environ.get("DASHBOARD_URL", "").strip()
        if dash_url:
            recap_kb["inline_keyboard"].append([{"text": "🌐 Apri Dashboard", "url": dash_url}])
        telegram(
            "\n".join(recap_lines),
            silent=True,
            reply_markup=recap_kb,
        )

    latest_disk_cfg = load(PRODUCTS, None)
    export_source_products = (
        latest_disk_cfg["products"]
        if isinstance(latest_disk_cfg, dict) and isinstance(latest_disk_cfg.get("products"), list)
        else cfg["products"]
    )
    export_stores = {
        code: {
            "domain": s["domain"],
            "vat": s["vat"],
            "flag": s.get("flag", ""),
        }
        for code, s in stores_map.items()
    }
    export_products = [
        {
            "id": p["id"],
            "name": p["name"],
            "labels": p.get("labels") or {},
            "soglie": p.get("soglie") or {},
            "variants": list((p.get("soglie") or {}).keys()),
            "rules": list((p.get("regole") or {}).keys()),
        }
        for p in export_source_products
    ]
    data.pop("processed_updates", None)
    data.update(
        updated_at=now.strftime(FMT),
        read=read,
        pages=pages,
        store_status=store_status,
        store_metrics=store_metrics,
        stores=export_stores,
        items=items,
        products=export_products,
    )
    state.pop("offset", None)
    state.pop("summary", None)
    state.update(last_scan=now.timestamp(), force=False, discover=None)


def main() -> None:
    cfg, state = load(PRODUCTS, {"products": []}), load(STATE, {})
    data = load(DATA, {})
    if "products" not in data:
        data = {}
    prev_updates = list(state.get("processed_updates") or [])
    cfg_changed = read_commands(cfg, state, data)
    updates_changed = list(state.get("processed_updates") or []) != prev_updates
    if cfg_changed:
        max_asins = int(get_settings(cfg)["max_asins"])
        for p in cfg.get("products", []):
            _enforce_asin_cap(p, max_asins)
        save(PRODUCTS, cfg)

    settings = get_settings(cfg)
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    should_scan = (
        bool(state.get("force"))
        or bool(settings.get("pending_scan"))
        or bool(settings.get("pending_discover"))
        or (
            event != "repository_dispatch"
            and (
                event == "workflow_dispatch"
                or time.time() - state.get("last_scan", 0) > 55 * 60
            )
        )
    )

    if should_scan:
        scan(cfg, state, data)
        save(DATA, data)
    elif cfg_changed or updates_changed:
        save(DATA, data)
    save(STATE, state)


if __name__ == "__main__":
    main()