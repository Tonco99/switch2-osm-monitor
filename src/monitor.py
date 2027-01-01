import html as html_lib
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus
import requests

try:
    import amazon as c
except ImportError:
    c = None

import pianificatore as plan
import raccolta as r

if c is None:
    c = r

logger = logging.getLogger(__name__)

DEFAULT_STORES = r.DEFAULT_STORES

PRODUCTS, STATE, DATA = "data/products.json", "data/bot_state.json", "docs/data.json"
FMT = r.FMT
DEFAULT_SETTINGS = {
    "max_products": 0,
    "max_asins_it": plan.MAX_ASINS_IT,
    "max_asins_other": plan.MAX_ASINS_OTHER,
    "max_pages_per_run": 32,
    "dead_scan_limit": 15,
    "proxy_enabled": True,
    "summary": True,
}
MAX_HISTORY_POINTS = 12
# Allineato al secondo con worker.js (225 minuti) per sincronizzare cron primario e backup
FULL_SCAN_COOLDOWN_SEC = 225 * 60
OCR_MAX_PRICE_CEILING = 5000.0
MAX_OCR_PER_RUN = 10
MAX_DISCOVERY_CHECKS_PER_SEARCH = 4

canonical_url = r.canonical_url
filters = r.product_filters
title_ok = r.title_ok
parse_price_text = r.parse_price_text
price_with_status = r.price_with_status
price_of = r.price_of
evaluate_rules = r.evaluate_rules
match_variant_and_bundle = r.match_variant_and_bundle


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
                "lang": val.get("lang", r.DEFAULT_STORE_LANGS.get(code, "")),
                "vat": float(val.get("vat", 1.22)),
                "flag": val.get("flag", ""),
            }
        elif isinstance(val, (list, tuple)) and len(val) >= 4:
            out[code] = {
                "domain": val[0],
                "keepa_id": val[1],
                "lang": r.DEFAULT_STORE_LANGS.get(code, ""),
                "vat": float(val[3]),
                "flag": "",
            }
    return out or DEFAULT_STORES


def get_defaults(cfg: dict | None) -> dict:
    return (cfg or {}).get("defaults") or {}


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


def _sync_proxy_switch(enabled: bool) -> None:
    r.set_proxy_enabled(enabled)
    fn = getattr(c, "set_proxy_enabled", None)
    if callable(fn) and fn is not r.set_proxy_enabled:
        fn(enabled)


def _store_pinned_asins(p: dict, store: str, p_stores: list[str]) -> list[str]:
    """Restituisce i pinned_asins pertinenti allo store (o globali se non ancora assegnati a nessuno store)."""
    st = store.upper()
    ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
    pinned = [
        a.upper()
        for a in dict.fromkeys(p.get("pinned_asins") or [])
        if a and a.upper() not in ignored
    ]
    by_store = p.get("asins_by_store")
    if not isinstance(by_store, dict):
        return pinned
    all_assigned = {
        a.upper()
        for s in p_stores
        for a in (by_store.get(s) or [])
        if a
    }
    st_assigned = {a.upper() for a in (by_store.get(st) or []) if a}
    return [a for a in pinned if a in st_assigned or a not in all_assigned]


def _ensure_product_store_asins(p: dict, stores_map: dict, settings: dict) -> dict[str, list[str]]:
    """Normalizza le liste ASIN isolate per store (8 su IT, 4 sugli altri) preservando i pinned_asins."""
    ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
    p["ignored_asins"] = sorted(ignored)
    pinned = [
        a.upper()
        for a in dict.fromkeys(p.get("pinned_asins") or [])
        if a and a.upper() not in ignored
    ]
    p["pinned_asins"] = pinned

    p_stores = [s.upper() for s in (p.get("stores") or list(stores_map.keys())) if s.upper() in stores_map]
    legacy_asins = [
        a.upper()
        for a in dict.fromkeys(p.get("asins") or [])
        if a and a.upper() not in ignored
    ]
    raw_by_store = p.get("asins_by_store") if isinstance(p.get("asins_by_store"), dict) else {}

    normalized: dict[str, list[str]] = {}
    for st in p_stores:
        cap = plan.store_cap(st, settings)
        st_pinned = _store_pinned_asins(p, st, p_stores)[:cap]
        st_pinned_set = set(st_pinned)
        if isinstance(p.get("asins_by_store"), dict):
            source_list = raw_by_store.get(st) or []
        else:
            source_list = legacy_asins
        others = [
            a.upper()
            for a in dict.fromkeys(source_list)
            if a and a.upper() not in ignored and a.upper() not in st_pinned_set
        ]
        rem_slots = max(0, cap - len(st_pinned))
        normalized[st] = st_pinned + (others[-rem_slots:] if rem_slots > 0 else [])

    p["asins_by_store"] = normalized
    union_asins: list[str] = []
    for st in p_stores:
        for a in normalized.get(st, []):
            if a not in union_asins:
                union_asins.append(a)
    p["asins"] = union_asins
    return normalized


def _all_product_asins(p: dict) -> set[str]:
    out = {a.upper() for a in (p.get("pinned_asins") or []) if a}
    by_store = p.get("asins_by_store")
    if isinstance(by_store, dict):
        for lst in by_store.values():
            out.update(a.upper() for a in (lst or []) if a)
    else:
        out.update(a.upper() for a in (p.get("asins") or []) if a)
    return out


def _healthy_store_asins(
    saved_asins: list[str],
    pinned_set: set[str],
    asin_stats: dict,
    pid: str,
    store: str,
) -> list[str]:
    """Restituisce gli ASIN attivi dello store che non sono bloccati in no-offer (no_price < 2 o pinned)."""
    st = store.upper()
    healthy: list[str] = []
    for asin in saved_asins:
        code = asin.upper()
        if code in pinned_set:
            healthy.append(code)
            continue
        entry = asin_stats.get(plan.stat_key(pid, st, code))
        no_price = int(entry.get("no_price") or 0) if isinstance(entry, dict) else 0
        if no_price < 2:
            healthy.append(code)
    return healthy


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
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(block) <= max_len:
            cur = block
            continue
        for line in block.split("\n"):
            line_cand = f"{cur}\n{line}" if cur else line
            if len(line_cand) <= max_len:
                cur = line_cand
            else:
                if cur:
                    chunks.append(cur)
                cur = line[:max_len]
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
                r_tg = requests.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    timeout=20,
                    json=payload,
                )
                if r_tg.status_code != 200 and parse_mode:
                    fallback = {**payload, "text": re.sub(r"<[^>]+>", "", chunk)}
                    fallback.pop("parse_mode", None)
                    r_tg = requests.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        timeout=20,
                        json=fallback,
                    )
                if r_tg.status_code != 200:
                    ok_all = False
            except requests.RequestException as e:
                print(f"Errore Telegram: {type(e).__name__}")
                ok_all = False
    return ok_all


def _format_rule_status(p: dict, rname: str, status: str) -> str:
    rule_labels = ((p.get("labels") or {}).get("rules") or {}).get(rname) or {}
    return rule_labels.get(status, status)


def _format_seller_display(x: dict) -> str:
    seller_map = {"amazon": "Amazon", "fba": "FBA (Sped. Amazon)", "third": "Terzi", "unknown": "n.d."}
    base_lbl = seller_map.get(x.get("seller_type", ""), x.get("seller_type", "") or "n.d.")
    raw_name = (x.get("seller_name") or "").strip()
    if raw_name and raw_name.lower() != base_lbl.lower():
        return f"{base_lbl} ({raw_name})"
    return base_lbl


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
    elif x.get("vat_excluded"):
        price_str = f"{price_str} (IVA calcolata +{x.get('vat_rate') or 22}%)"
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
    seller_lbl = _format_seller_display(x)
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
    seller_lbl = _format_seller_display(x)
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
    paused_c = int(m.get("paused_asins") or 0)
    if paused_c > 0:
        notes.append(f"{paused_c} in pausa")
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


def search(
    sess,
    domain: str,
    p: dict,
    query: str | None = None,
    default_excludes: list[str] | None = None,
    use_proxy: bool = False,
) -> list[str]:
    esito = c.search_esito(
        sess,
        domain,
        p,
        query=query,
        default_excludes=default_excludes,
        use_proxy=use_proxy,
    )
    return esito.asins


def check(
    sess,
    store: str,
    p: dict,
    asin: str,
    stores_map: dict | None = None,
    defaults: dict | None = None,
    referer: str | None = None,
    use_proxy: bool = False,
):
    esito = c.check_esito(
        sess,
        store,
        p,
        asin,
        stores_map=stores_map,
        defaults=defaults,
        referer=referer,
        use_proxy=use_proxy,
    )
    if esito.kind in (r.ESITO_PRICED, r.ESITO_NO_OFFER):
        return esito.item
    if esito.kind == r.ESITO_NOT_FOUND:
        return "NOT_FOUND"
    if esito.kind == r.ESITO_FILTERED:
        return False
    return None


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
    bundle_keywords: list[str] | None = None,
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
        clean["variant"], clean["bundle"], clean["target"] = match_variant_and_bundle(
            p, clean.get("title", ""), bundle_keywords
        )
    if clean.get("price") is None:
        clean["condition"] = "unknown"
    clean.setdefault("seller_name", None)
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
        "condition": "unknown",
        "seller_type": "unknown",
        "seller_name": None,
        "tags": {},
        "verified": False,
        "alert": False,
        "history": [],
        "url": canonical_url(sinfo.get("domain", store), asin),
        "checked_at": datetime.now(timezone.utc).strftime(FMT),
        "stale": True,
    }


def _update_item_history(item: dict, prev_item: dict | None) -> None:
    hist = list((prev_item or {}).get("history") or []) if (prev_item or {}).get("price_status") else []
    price = item.get("price")
    net_price = item.get("net_price")
    if isinstance(price, (int, float)) and item.get("price_status") == "confirmed":
        if (
            hist
            and item.get("vat_excluded")
            and isinstance(net_price, (int, float))
            and not (prev_item or {}).get("vat_excluded")
            and abs(float(hist[-1].get("p") or 0) - float(net_price)) <= 0.02
        ):
            hist.pop()
        if not hist or hist[-1].get("p") != price:
            hist.append({"t": item["checked_at"], "p": price})
    item["history"] = hist[-MAX_HISTORY_POINTS:]


def _clear_pending_flags(clear_scan: bool = True, clear_discover: str | None = None) -> None:
    """Garantisce la pulizia dei flag pending_scan e pending_discover su data/products.json."""
    latest_cfg = load(PRODUCTS, None)
    if not isinstance(latest_cfg, dict):
        return
    latest_settings = latest_cfg.get("settings")
    if not isinstance(latest_settings, dict):
        return
    changed = False
    if clear_scan and latest_settings.get("pending_scan"):
        latest_settings.pop("pending_scan", None)
        changed = True
    if latest_settings.get("pending_discover"):
        if clear_discover is None or latest_settings.get("pending_discover") == clear_discover:
            latest_settings.pop("pending_discover", None)
            changed = True
    if changed:
        save(PRODUCTS, latest_cfg)


def _sync_products_on_disk(
    discovered_by_pid_store: dict[tuple[str, str], list[str]],
    expelled_by_pid_store: dict[tuple[str, str], set[str]],
    stores_map: dict,
    settings: dict,
    asin_stats: dict | None = None,
    clear_pending_scan: bool = True,
    clear_pending_discover: str | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Aggiorna data/products.json per singolo store (8 IT / 4 estero), espellendo i 404 e sostituendo i no-offer."""
    added_by_pid_store: dict[tuple[str, str], set[str]] = {}
    latest_cfg = load(PRODUCTS, None)
    if not latest_cfg or "products" not in latest_cfg:
        return added_by_pid_store
    before_dump = json.dumps(latest_cfg, sort_keys=True)
    latest_settings = latest_cfg.get("settings")
    if isinstance(latest_settings, dict):
        if clear_pending_scan and latest_settings.get("pending_scan"):
            latest_settings.pop("pending_scan", None)
        if latest_settings.get("pending_discover"):
            if clear_pending_discover is None or latest_settings.get("pending_discover") == clear_pending_discover:
                latest_settings.pop("pending_discover", None)

    stats = asin_stats or {}
    for p in latest_cfg["products"]:
        pid = p.get("id")
        ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
        pinned_set = {a.upper() for a in (p.get("pinned_asins") or []) if a}
        by_store = _ensure_product_store_asins(p, stores_map, settings)

        for st, cur_list in by_store.items():
            cap = plan.store_cap(st, settings)
            expelled = expelled_by_pid_store.get((pid, st), set()) - pinned_set
            updated = [a for a in cur_list if a not in expelled and a not in ignored]
            for raw_asin in discovered_by_pid_store.get((pid, st), []):
                asin = raw_asin.upper()
                if asin in ignored or asin in expelled or asin in updated:
                    continue
                if len(updated) >= cap:
                    dead_candidates = [
                        a for a in updated
                        if a not in pinned_set
                        and int((stats.get(plan.stat_key(pid, st, a)) or {}).get("no_price") or 0) >= 2
                    ]
                    if not dead_candidates:
                        break
                    victim = max(
                        dead_candidates,
                        key=lambda a: (
                            int((stats.get(plan.stat_key(pid, st, a)) or {}).get("no_price") or 0),
                            -float((stats.get(plan.stat_key(pid, st, a)) or {}).get("last_attempt") or 0.0),
                        ),
                    )
                    updated.remove(victim)
                updated.append(asin)
                added_by_pid_store.setdefault((pid, st), set()).add(asin)
            by_store[st] = updated

        p["asins_by_store"] = by_store
        _ensure_product_store_asins(p, stores_map, settings)

    if json.dumps(latest_cfg, sort_keys=True) != before_dump:
        save(PRODUCTS, latest_cfg)
    return added_by_pid_store


def _build_store_metrics(
    status: str,
    geo_ok: bool,
    store_pages: int,
    store_read: int,
    store_priced: int,
    store_blocks: int,
    paused_asins: int = 0,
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
        "paused_asins": int(paused_asins),
        "requests": int(tele.get("requests") or 0),
        "proxy_requests": int(tele.get("proxy_requests") or 0),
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


def _gc_state(state: dict, products: list[dict], items: list[dict]) -> None:
    """Rimuove da bot_state.json le chiavi orfane di prodotti, store o ASIN non più seguiti."""
    stores_by_pid = {p["id"]: {s.upper() for s in (p.get("stores") or [])} for p in products}
    asins_by_pid_store: dict[tuple[str, str], set[str]] = {}
    for p in products:
        pid = p["id"]
        p_stores = list(stores_by_pid[pid])
        for st in p_stores:
            st_pinned = set(_store_pinned_asins(p, st, p_stores))
            asins_by_pid_store[(pid, st)] = set(plan.get_store_asins(p, st)) | st_pinned

    ignored_by_pid = {
        p["id"]: {a.upper() for a in (p.get("ignored_asins") or []) if a} for p in products
    }
    live = {
        (x.get("product"), str(x.get("store", "")).upper(), str(x.get("asin", "")).upper())
        for x in items
        if str(x.get("asin", "")).upper()
        in asins_by_pid_store.get((x.get("product"), str(x.get("store", "")).upper()), set())
    }

    def keep_asin_key(key: str) -> bool:
        parts = key.rsplit("_", 2)
        if len(parts) != 3:
            return False
        pid, store, asin = parts
        store = store.upper()
        asin = asin.upper()
        if store not in stores_by_pid.get(pid, ()) or asin in ignored_by_pid.get(pid, set()):
            return False
        return asin in asins_by_pid_store.get((pid, store), set()) or (pid, store, asin) in live

    def keep_query_key(key: str) -> bool:
        pid, _, store = key.rpartition("_")
        return store.upper() in stores_by_pid.get(pid, ())

    rules = {
        "prev_prices": keep_asin_key,
        "asin_stats": keep_asin_key,
        "alerted": keep_asin_key,
        "query_idx": keep_query_key,
        "last_discovery": lambda k: k in stores_by_pid or keep_query_key(k),
        "last_proxy_discovery": stores_by_pid.__contains__,
    }
    for name, keep in rules.items():
        if isinstance(state.get(name), dict):
            state[name] = {k: v for k, v in state[name].items() if keep(k)}
    state.pop("processed_updates", None)
    state.pop("last_update_id", None)


def scan(cfg: dict, state: dict, data: dict) -> None:
    started_ts = time.time()
    reset_ocr = getattr(c, "reset_keepa_ocr_breaker", None)
    if callable(reset_ocr):
        reset_ocr()

    stores_map = get_stores(cfg)
    settings = get_settings(cfg)
    defaults = get_defaults(cfg)
    default_excludes = defaults.get("exclude_title_words")
    bundle_keywords = defaults.get("bundle_keywords")
    max_pages = int(settings.get("max_pages_per_run", 32))

    proxy_enabled = bool(settings.get("proxy_enabled", True))
    _sync_proxy_switch(proxy_enabled)

    for p in cfg.get("products", []):
        _ensure_product_store_asins(p, stores_map, settings)

    valid_pid_stores = {
        (p["id"], s.upper()) for p in cfg.get("products", []) for s in p.get("stores", [])
    }
    ignored_by_pid = {
        p["id"]: {a.upper() for a in (p.get("ignored_asins") or []) if a}
        for p in cfg.get("products", [])
    }
    old = {
        (x["product"], str(x["store"]).upper(), x["asin"].upper()): x
        for x in data.get("items", [])
        if (x.get("product"), str(x.get("store", "")).upper()) in valid_pid_stores
        and x.get("asin", "").upper() not in ignored_by_pid.get(x.get("product"), set())
    }

    prev_prices = state.setdefault("prev_prices", {})
    last_disc_map = state.setdefault("last_discovery", {})
    last_proxy_disc_map = state.setdefault("last_proxy_discovery", {})
    asin_stats = state.setdefault("asin_stats", {})
    pending_scan = bool(settings.get("pending_scan"))
    pending_discover = settings.get("pending_discover")

    items, pages, read = [], 0, 0
    active = [p for p in cfg["products"] if not p.get("paused")]
    prod_by_id = {p["id"]: p for p in cfg["products"]}
    discovered_notes: list[str] = []
    discovered_by_pid_store: dict[tuple[str, str], list[str]] = {}
    expelled_by_pid_store: dict[tuple[str, str], set[str]] = {}
    discovered_items: list[dict] = []

    plan_res = plan.build_plan(
        cfg["products"],
        stores_map,
        state,
        old,
        settings,
        started_ts,
        discovery_queries_fn=discovery_queries,
    )
    state["store_rot"] = plan_res.next_store_rot
    state["prod_rot"] = plan_res.next_prod_rot
    state["query_idx"] = plan_res.next_query_idx

    is_manual_run = bool(
        state.get("discover")
        or state.get("manual_scan")
        or state.get("force")
        or pending_scan
        or pending_discover
    )
    proxy_budget = plan_res.proxy_budget
    proxy_calls_in_run = 0

    def _can_spend_proxy(calls: int = 1) -> bool:
        if not proxy_budget.enabled or not proxy_budget.allowed:
            return False
        if proxy_calls_in_run + calls > proxy_budget.run_limit:
            return False
        cur_m = plan.month_key(started_ts)
        u = state.get("proxy_usage") if isinstance(state.get("proxy_usage"), dict) else {}
        cur_cnt = int(u.get("count") or 0) if u.get("month") == cur_m else 0
        hard_cap = plan.PROXY_MONTHLY_LIMIT if is_manual_run else plan.PROXY_AUTO_CAP
        return (cur_cnt + calls) <= hard_cap

    def _consume_proxy_calls(calls: int) -> bool:
        nonlocal proxy_calls_in_run
        step = int(calls)
        if step <= 0:
            return True
        if not _can_spend_proxy(step):
            return False
        if not plan.try_consume_proxy_call(state, started_ts, is_manual=is_manual_run, calls=step):
            return False
        proxy_calls_in_run += step
        return True

    def _run_search(sess, domain: str, p: dict, query: str, use_proxy: bool):
        consumed = 0

        def _on_attempt() -> bool:
            nonlocal consumed
            if _consume_proxy_calls(1):
                consumed += 1
                return True
            return False

        try:
            esito_s = c.search_esito(
                sess,
                domain,
                p,
                query,
                default_excludes,
                use_proxy=use_proxy,
                on_proxy_attempt=_on_attempt,
            )
        except TypeError:
            esito_s = c.search_esito(
                sess,
                domain,
                p,
                query,
                default_excludes,
                use_proxy=use_proxy,
            )
        extra = getattr(esito_s, "proxy_calls", 0) - consumed
        if extra > 0:
            _consume_proxy_calls(extra)
        return esito_s

    def _run_check(sess, store: str, p: dict, asin: str, referer: str | None, use_proxy: bool):
        consumed = 0

        def _on_attempt() -> bool:
            nonlocal consumed
            if _consume_proxy_calls(1):
                consumed += 1
                return True
            return False

        try:
            esito_c = c.check_esito(
                sess,
                store,
                p,
                asin,
                stores_map,
                defaults,
                referer=referer,
                use_proxy=use_proxy,
                on_proxy_attempt=_on_attempt,
            )
        except TypeError:
            esito_c = c.check_esito(
                sess,
                store,
                p,
                asin,
                stores_map,
                defaults,
                referer=referer,
                use_proxy=use_proxy,
            )
        extra = getattr(esito_c, "proxy_calls", 0) - consumed
        if extra > 0:
            _consume_proxy_calls(extra)
        return esito_c

    active_store_codes = [
        sc for sc in stores_map if any(sc in (p.get("stores") or []) for p in active)
    ]
    sessions: dict[str, tuple[object, bool]] = {}

    def get_session(st: str):
        if st not in sessions:
            sinfo = stores_map[st]
            sessions[st] = c.create_italian_shipping_session(st, sinfo["domain"], sinfo.get("lang"))
        return sessions[st]

    store_blocks: dict[str, int] = {sc: 0 for sc in active_store_codes}
    store_pages: dict[str, int] = {sc: 0 for sc in active_store_codes}
    store_read: dict[str, int] = {sc: 0 for sc in active_store_codes}
    store_priced: dict[str, int] = {sc: 0 for sc in active_store_codes}
    store_blocked_flag: dict[str, bool] = {sc: False for sc in active_store_codes}

    global_blocked = 0
    cooldown_used = False

    planned_checks = {
        (j.product_id, j.store, j.asin)
        for j in plan_res.jobs
        if j.kind == "check" and j.asin
    }
    search_referers: dict[tuple[str, str, str], str] = {}
    attempted_checks: set[tuple[str, str, str]] = set()
    dynamic_jobs: list[plan.Job] = []

    def _register_block(store: str) -> None:
        nonlocal global_blocked, cooldown_used
        global_blocked += 1
        store_blocks[store] = store_blocks.get(store, 0) + 1
        if store_blocks[store] >= 2:
            store_blocked_flag[store] = True
        if global_blocked == 2 and not cooldown_used:
            cooldown_used = True
            time.sleep(random.uniform(20, 30))
        else:
            time.sleep(random.uniform(4, 7))

    def _enqueue_dynamic_check(pid: str, store: str, asin: str, ref_url: str | None = None) -> bool:
        st = store.upper()
        code = asin.upper()
        if not code or code in ignored_by_pid.get(pid, set()):
            return False
        ckey = (pid, st, code)
        if ckey in planned_checks:
            return False
        p_obj = prod_by_id.get(pid)
        if not p_obj or st not in {s.upper() for s in (p_obj.get("stores") or [])}:
            return False
        cap = plan.store_cap(st, settings)
        cur_saved = plan.get_store_asins(p_obj, st)
        pinned_set = {a.upper() for a in (p_obj.get("pinned_asins") or []) if a}
        healthy_saved = _healthy_store_asins(cur_saved, pinned_set, asin_stats, pid, st)
        queued_for_st = discovered_by_pid_store.get((pid, st), [])
        if code not in cur_saved and len(healthy_saved) + len(queued_for_st) >= cap:
            return False
        if plan.is_in_cooldown(
            asin_stats.get(plan.stat_key(pid, st, code)),
            started_ts,
            is_pinned=(code in pinned_set),
        ):
            return False
        planned_checks.add(ckey)
        if ref_url:
            search_referers[ckey] = ref_url
        dynamic_jobs.append(plan.Job(kind="check", store=st, product_id=pid, asin=code, use_proxy=False))
        return True

    def execute_job(job: plan.Job) -> None:
        nonlocal pages, read, global_blocked
        store = job.store.upper()
        pid = job.product_id
        p = prod_by_id.get(pid)
        if not p or store not in stores_map:
            return
        if store_blocked_flag.get(store):
            return
        if max_pages > 0 and pages >= max_pages:
            return

        sinfo = stores_map[store]
        domain = sinfo["domain"]
        cap = plan.store_cap(store, settings)
        saved_asins = plan.get_store_asins(p, store)
        pinned_set = {a.upper() for a in (p.get("pinned_asins") or []) if a}

        if job.kind == "search":
            use_proxy_search = bool(job.use_proxy and store == "IT" and _can_spend_proxy(1))
            sess, _ = get_session(store)
            pages += 1
            store_pages[store] = store_pages.get(store, 0) + 1
            chosen_query = r.clean_query(job.query or p["name"])
            esito_s = _run_search(sess, domain, p, chosen_query, use_proxy=use_proxy_search)

            if esito_s.kind == r.ESITO_BLOCKED:
                _register_block(store)
                return
            if esito_s.kind in (r.ESITO_NET_ERROR, r.ESITO_NOT_FOUND):
                time.sleep(random.uniform(1.5, 3.0))
                return

            last_disc_map[f"{pid}_{store}"] = started_ts
            if use_proxy_search:
                last_proxy_disc_map[pid] = started_ts

            global_blocked = max(0, global_blocked - 1)
            found = esito_s.asins[:MAX_DISCOVERY_CHECKS_PER_SEARCH]
            if found:
                ref_url = f"https://www.{domain}/s?k={quote_plus(chosen_query)}"
                for raw_a in found:
                    _enqueue_dynamic_check(pid, store, raw_a, ref_url=ref_url)
            return

        asin = (job.asin or "").upper()
        if not asin or asin in ignored_by_pid.get(pid, set()):
            return
        ckey = (pid, store, asin)
        attempted_checks.add(ckey)
        prev_item = old.get(ckey)
        is_pinned = asin in pinned_set

        sess, _ = get_session(store)
        pages += 1
        store_pages[store] = store_pages.get(store, 0) + 1
        ref = search_referers.get(ckey)

        initial_proxy = bool(job.use_proxy and store == "IT" and _can_spend_proxy(1))
        esito = _run_check(sess, store, p, asin, referer=ref, use_proxy=initial_proxy)
        resolved_use_proxy = initial_proxy

        # Verifica proxy su IT: (1) scheda valida senza buybox, oppure (2) prezzo diretto sotto soglia pre-alert
        direct_candidate = esito.item if (esito.kind == r.ESITO_PRICED and isinstance(esito.item, dict)) else None
        needs_proxy_deal_check = bool(
            direct_candidate
            and (
                direct_candidate.get("alert")
                or (
                    isinstance(direct_candidate.get("price"), (int, float))
                    and isinstance(direct_candidate.get("target"), (int, float))
                    and direct_candidate["target"] > 0
                    and direct_candidate["price"] <= direct_candidate["target"]
                )
            )
        )
        if (
            store == "IT"
            and not initial_proxy
            and (esito.kind == r.ESITO_NO_OFFER or needs_proxy_deal_check)
            and _can_spend_proxy(1)
            and (max_pages <= 0 or pages < max_pages)
        ):
            pages += 1
            store_pages[store] = store_pages.get(store, 0) + 1
            esito_proxy = _run_check(sess, store, p, asin, referer=ref, use_proxy=True)
            if esito_proxy.kind in (r.ESITO_PRICED, r.ESITO_NO_OFFER, r.ESITO_NOT_FOUND, r.ESITO_FILTERED):
                esito = esito_proxy
                resolved_use_proxy = True
            elif needs_proxy_deal_check and isinstance(esito.item, dict):
                esito.item["alert"] = False

        if esito.kind == r.ESITO_NOT_FOUND:
            if not is_pinned:
                expelled_by_pid_store.setdefault((pid, store), set()).add(asin)
            plan.record_attempt(
                asin_stats,
                pid,
                store,
                asin,
                started_ts,
                has_price=False,
                use_proxy=False,
            )
            time.sleep(random.uniform(1.5, 3.0))
            return

        if esito.kind == r.ESITO_BLOCKED:
            _register_block(store)
            if prev_item and asin in saved_asins:
                rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes, bundle_keywords)
                if rec:
                    items.append(rec)
            elif asin in saved_asins:
                items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))
            return

        if esito.kind == r.ESITO_NET_ERROR:
            time.sleep(random.uniform(1.5, 3.0))
            if prev_item and asin in saved_asins:
                rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes, bundle_keywords)
                if rec:
                    items.append(rec)
            elif asin in saved_asins:
                items.append(_placeholder_ocr_item(p, store, asin, stores_map, bundle_keywords))
            return

        # Accoda eventuali varianti twister estratte dalla pagina /dp/ (0 ricerche extra)
        for v_asin in getattr(esito, "variant_asins", []) or []:
            _enqueue_dynamic_check(pid, store, v_asin, ref_url=canonical_url(domain, asin))

        if esito.kind == r.ESITO_FILTERED or esito.item is None:
            if getattr(esito, "reason", None) == "below_min":
                plan.record_attempt(
                    asin_stats,
                    pid,
                    store,
                    asin,
                    started_ts,
                    has_price=False,
                    use_proxy=resolved_use_proxy,
                )
            time.sleep(random.uniform(2, 4))
            return

        res = esito.item
        global_blocked = max(0, global_blocked - 1)
        read += 1
        store_read[store] = store_read.get(store, 0) + 1
        has_price = esito.kind == r.ESITO_PRICED and res.get("price") is not None
        if has_price:
            store_priced[store] = store_priced.get(store, 0) + 1
        stat_entry = plan.record_attempt(
            asin_stats,
            pid,
            store,
            asin,
            started_ts,
            has_price=has_price,
            use_proxy=resolved_use_proxy if has_price else False,
        )
        if plan.is_in_cooldown(
            stat_entry,
            started_ts,
            is_pinned=is_pinned,
        ):
            if int(stat_entry.get("no_price") or 0) >= 2:
                prev_prices[f"{pid}_{store}_{asin}"] = None
            time.sleep(random.uniform(4, 7))
            return

        _update_item_history(res, prev_item)
        items.append(res)
        queued_for_store = discovered_by_pid_store.get((pid, store), [])
        healthy_saved = _healthy_store_asins(saved_asins, pinned_set, asin_stats, pid, store)
        if (
            asin not in saved_asins
            and asin not in queued_for_store
            and len(healthy_saved) + len(queued_for_store) < cap
            and _is_valid_asin_item(res, p, default_excludes)
        ):
            discovered_by_pid_store.setdefault((pid, store), []).append(asin)
            discovered_items.append(res)
            discovered_notes.append(f"{pid}[{store}]: +{asin} ({res['title'][:40]})")
        time.sleep(random.uniform(4, 7))

    for job in plan_res.jobs:
        try:
            execute_job(job)
        except Exception as exc:
            logger.exception("Errore durante elaborazione job %s: %s", job, exc)

    idx_dyn = 0
    while idx_dyn < len(dynamic_jobs):
        dyn_job = dynamic_jobs[idx_dyn]
        try:
            execute_job(dyn_job)
        except Exception as exc:
            logger.exception("Errore durante elaborazione job dinamico %s: %s", dyn_job, exc)
        idx_dyn += 1

    # Conserva schede entro 12h o placeholder esclusivamente per gli ASIN attivi dello store non tentati
    for p in active:
        pid = p["id"]
        ign = ignored_by_pid.get(pid, set())
        p_stores = [s.upper() for s in (p.get("stores") or []) if s.upper() in stores_map]
        for st in p_stores:
            expelled = expelled_by_pid_store.get((pid, st), set())
            st_pinned = _store_pinned_asins(p, st, p_stores)
            pinned_set = set(st_pinned)
            saved_list = [
                a for a in dict.fromkeys(st_pinned + plan.get_store_asins(p, st))
                if a not in ign and a not in expelled
            ]
            saved_set = set(saved_list)
            for asin in saved_list:
                ckey = (pid, st, asin)
                if ckey in attempted_checks:
                    continue
                if plan.is_in_cooldown(
                    asin_stats.get(plan.stat_key(pid, st, asin)),
                    started_ts,
                    is_pinned=(asin in pinned_set),
                ):
                    continue
                prev_item = old.get(ckey)
                if prev_item:
                    rec = _normalize_stale_item(prev_item, stores_map, p, default_excludes, bundle_keywords)
                    if rec:
                        items.append(rec)
                elif asin in saved_set:
                    items.append(_placeholder_ocr_item(p, st, asin, stores_map, bundle_keywords))

    paused_now_by_store = plan.count_paused_asins(active, asin_stats, started_ts)
    store_status: dict[str, str] = {}
    store_metrics: dict[str, dict] = {}

    for store in active_store_codes:
        s_blocks = store_blocks.get(store, 0)
        s_pages = store_pages.get(store, 0)
        s_read = store_read.get(store, 0)
        s_priced = store_priced.get(store, 0)
        if s_pages == 0 and s_read == 0:
            st_val = "skipped"
        elif (store_blocked_flag.get(store) or s_blocks >= 2) and s_read == 0:
            st_val = "blocked"
        elif s_blocks > 0:
            st_val = "partial"
        else:
            st_val = "ok"
        store_status[store] = st_val

        sess_entry = sessions.get(store)
        sess_obj = sess_entry[0] if sess_entry else None
        geo_ok = sess_entry[1] if sess_entry else False
        get_tele = getattr(c, "get_store_telemetry", None)
        raw_tele = get_tele(sess_obj) if (sess_obj is not None and callable(get_tele)) else {}
        store_metrics[store] = _build_store_metrics(
            st_val,
            geo_ok,
            s_pages,
            s_read,
            s_priced,
            s_blocks,
            paused_asins=paused_now_by_store.get(store, 0),
            raw_tele=raw_tele,
        )

        store_asins = [x["asin"] for x in items if x["store"] == store]
        fetch_keepa = getattr(c, "fetch_keepa_prices", None)
        if store_asins and callable(fetch_keepa):
            keepa_id = stores_map[store].get("keepa_id", 8)
            keepa = fetch_keepa(store_asins, keepa_id)
            for x in items:
                if x["store"] == store and x["asin"] in keepa:
                    x["keepa"] = keepa[x["asin"]]

    # Fallback Keepa Chart OCR in RAM per ASIN salvati senza prezzo (sempre come riferimento)
    ocr_used = 0
    ocr_rate_limited = False
    for x in items:
        if ocr_rate_limited or ocr_used >= MAX_OCR_PER_RUN:
            break
        if x.get("price") is not None:
            continue
        if x.get("stale") and store_status.get(x.get("store")) not in ("blocked", "skipped"):
            continue
        p = prod_by_id.get(x["product"])
        if not p or x["asin"] not in _all_product_asins(p):
            continue
        ocr_used += 1
        legacy_ocr = getattr(c, "fetch_keepa_chart_ocr", None)
        if callable(legacy_ocr):
            ocr_price = legacy_ocr(
                x["asin"],
                x["store"],
                min_val=float(p.get("min", 0)),
                max_val=OCR_MAX_PRICE_CEILING,
            )
            ocr_status = "ok" if ocr_price is not None else "no_price_detected"
        else:
            sess_ocr, _ = get_session(x["store"])
            ocr_price, ocr_status = r.fetch_keepa_ocr_price(
                sess_ocr,
                x["store"],
                x["asin"],
                stores_map=stores_map,
            )
            if ocr_price is not None and (
                ocr_price < float(p.get("min", 0)) or ocr_price > OCR_MAX_PRICE_CEILING
            ):
                ocr_price = None

        if "rate_limit" in ocr_status:
            ocr_rate_limited = True
            continue
        if ocr_price is not None:
            x["price"] = ocr_price
            x["price_status"] = "estimated"
            x["price_source"] = "keepa_ocr"
            x["alert"] = False

    added_by_pid_store = _sync_products_on_disk(
        discovered_by_pid_store,
        expelled_by_pid_store,
        stores_map,
        settings,
        asin_stats=asin_stats,
        clear_pending_scan=pending_scan,
        clear_pending_discover=pending_discover,
    )
    for item in discovered_items:
        if item["asin"] in added_by_pid_store.get((item["product"], item["store"]), set()):
            telegram(
                format_discovered_asin_html(item, prod_by_id.get(item["product"])),
                silent=True,
                reply_markup=offer_keyboard(item),
            )

    if pages > 0 and read == 0 and not items and old:
        for x in old.values():
            p_old = prod_by_id.get(x.get("product"))
            if not p_old:
                continue
            st_old = str(x.get("store", "")).upper()
            asin_old = str(x.get("asin", "")).upper()
            p_stores_old = [s.upper() for s in (p_old.get("stores") or []) if s.upper() in stores_map]
            st_pinned_old = set(_store_pinned_asins(p_old, st_old, p_stores_old))
            allowed_old = set(plan.get_store_asins(p_old, st_old)) | st_pinned_old
            if asin_old not in allowed_old:
                continue
            if plan.is_in_cooldown(
                asin_stats.get(plan.stat_key(x.get("product", ""), st_old, asin_old)),
                started_ts,
                is_pinned=(asin_old in st_pinned_old),
            ):
                continue
            rec = _normalize_stale_item(
                x, stores_map, p_old, default_excludes, bundle_keywords
            )
            if rec:
                items.append(rec)

    # Registra prev_prices sulle pagine reali lette (azzerando solo dopo >= 2 letture vuote consecutive)
    was_unavailable_by_key: dict[str, bool] = {}
    for x in items:
        if x.get("stale"):
            continue
        key = f"{x['product']}_{x['store']}_{x['asin']}"
        real_price = None if x.get("price_source") == "keepa_ocr" else x.get("price")
        was_unavailable_by_key[key] = key in prev_prices and prev_prices[key] is None
        if real_price is None:
            st_entry = asin_stats.get(plan.stat_key(x["product"], x["store"], x["asin"])) or {}
            if int(st_entry.get("no_price") or 0) >= 2:
                prev_prices[key] = None
        else:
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
        usage_info = state.get("proxy_usage") or {}
        proxy_tag = (
            f"ON ({usage_info.get('count', 0)}/{plan.PROXY_MONTHLY_LIMIT})"
            if proxy_enabled
            else "OFF"
        )
        if pages > 0 and read == 0:
            recap_lines = [
                f"⚠️ <b>Recap scansione</b> · {now.strftime('%H:%M')} UTC ({elapsed_s}s)",
                f"• Stato: anti-bot Amazon attivo (0 pagine lette) · Proxy: <code>{proxy_tag}</code>",
            ]
            if st_line:
                recap_lines.append(f"• Store: {st_line}")
        else:
            recap_lines = [
                f"📊 <b>Recap scansione</b> · {now.strftime('%H:%M')} UTC ({elapsed_s}s)",
                f"• Copertura: <code>{read}/{pages}</code> pagine · <code>{len(active)}/{len(cfg['products'])}</code> prodotti · Proxy: <code>{proxy_tag}</code>",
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
    _gc_state(state, export_source_products, items)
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
    state.update(last_scan=now.timestamp(), force=False, discover=None, manual_scan=False)


def main() -> None:
    cfg, state = load(PRODUCTS, {"products": []}), load(STATE, {})
    data = load(DATA, {})
    if "products" not in data:
        data = {}

    settings = get_settings(cfg)
    event = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    action = os.environ.get("ACTION", "").strip().lower()
    target_pid = os.environ.get("TARGET_PID", "").strip().lower()
    source = os.environ.get("TRIGGER_SOURCE", "").strip().lower()

    if action == "discover":
        if target_pid:
            state["discover"] = target_pid
        state["manual_scan"] = True
    elif action == "scan":
        state["manual_scan"] = True

    is_cron_trigger = (
        action == "cron"
        or source == "cron"
        or event == "schedule"
    )
    is_manual_trigger = (
        action in ("scan", "discover")
        or bool(state.get("force"))
        or bool(state.get("manual_scan"))
        or bool(state.get("discover"))
        or bool(settings.get("pending_scan"))
        or bool(settings.get("pending_discover"))
        or event == "workflow_dispatch"
    )
    cooldown_over = (time.time() - float(state.get("last_scan") or 0.0)) >= FULL_SCAN_COOLDOWN_SEC
    should_scan = is_manual_trigger or (cooldown_over and (is_cron_trigger or event != "repository_dispatch"))

    if should_scan:
        try:
            scan(cfg, state, data)
            save(DATA, data)
        finally:
            _clear_pending_flags(clear_scan=True, clear_discover=None)
            state["force"] = False
            state["discover"] = None
            state["manual_scan"] = False
    else:
        _clear_pending_flags(clear_scan=True, clear_discover=None)
        state["force"] = False
        state["discover"] = None
        state["manual_scan"] = False

    save(STATE, state)


if __name__ == "__main__":
    main()