import json
import os
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus
from bs4 import BeautifulSoup
import requests
import amazon as c

STORES = {
    "IT": ("amazon.it", 8, "it"),
    "FR": ("amazon.fr", 4, "fr"),
    "DE": ("amazon.de", 3, "de"),
    "ES": ("amazon.es", 9, "es"),
}
PRODUCTS, STATE, DATA = "data/products.json", "data/bot_state.json", "docs/data.json"
FMT = "%Y-%m-%d %H:%M UTC"
MAX_ASINS = 8
DEAD_SCAN_LIMIT = 15

OSM_RE = re.compile(
    r"batteria (sostituibile|rimovibile)|batterie rempla[cç]able|austauschbare[rmn]? akku|"
    r"bater[ií]a (reemplazable|extra[ií]ble)|replaceable battery|BEE-001\s?\(-01\)|"
    r"(?:modello|model|eur|codice|code)\s+osm\b|0045496337414|0045496337421|10019857|10019866",
    re.I,
)
NON_OSM_RE = re.compile(
    r"\b(?:0045496321444|10015151|(?:modello|model)\s+bee)\b",
    re.I,
)
DIGITAL_EDITION_RE = re.compile(
    r"\b(?:edizion[ei]\s+digital[ei]|digital\s+edition|edition\s+digital)\b",
    re.I,
)
BUNDLE_RE = re.compile(
    r"\+|bundle|pack|\bset\b|edizione|edition|mario kart|sports|zelda|pok[eé]mon|metroid|donkey kong",
    re.I,
)
RETAIL_CENTS = (0.0, 0.9, 0.95, 0.99)

HELP = """/lista  /offerte  /scansiona
/scopri ID (cerca nuovi ASIN)
/aggiungi Nome | soglia | soglia bundle
/soglia ID solo [bundle] [digital]
/pausa ID  /riprendi ID  /rimuovi ID
/escludi ID parola
/negozi ID IT,FR,DE,ES
/segui ID ASIN
/riepilogo on|off
Filtri:
/filtro ID batteria on|off
/filtro ID venditore amazon|fba|tutti
/filtro ID formato console|bundle|tutti
/filtro ID verificati on|off"""

FILTERS = {
    "batteria": ("on", "off"),
    "venditore": ("amazon", "fba", "tutti"),
    "formato": ("console", "bundle", "tutti"),
    "verificati": ("on", "off"),
}
SELLERS = {
    "amazon": ("amazon",),
    "fba": ("amazon", "fba"),
    "tutti": ("amazon", "fba", "third", "unknown"),
}


def filters(p):
    base = {
        "batteria": "on" if p.get("battery") else "off",
        "venditore": "amazon",
        "formato": "tutti",
        "verificati": "off",
    }
    return {**base, **p.get("filters", {})}


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def telegram(text, silent=False):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram non configurato")
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            timeout=20,
            json={
                "chat_id": chat,
                "text": text[:4000],
                "disable_notification": silent,
                "disable_web_page_preview": True,
            },
        )
        return r.status_code == 200
    except requests.RequestException as e:
        print(f"Errore Telegram: {type(e).__name__}")
        return False


def command(text, cfg, state, data):
    cmd, _, arg = text.strip().partition(" ")
    cmd, args = cmd.split("@")[0].lower(), arg.split()
    products = cfg["products"]

    if cmd in ("/aiuto", "/help"):
        return HELP
    if cmd == "/lista":
        return (
            "\n".join(
                f"{p['id']}: {p['name']} | {p['soglie']} | {','.join(p['stores'])} | "
                f"ASIN ({len(p.get('asins', []))}/{MAX_ASINS}): {','.join(p.get('asins', [])) or '-'} | "
                f"{', '.join(f'{k}={v}' for k, v in filters(p).items())}"
                f"{' (in pausa)' if p.get('paused') else ''}"
                for p in products
            )
            or "Nessun prodotto"
        )
    if cmd == "/offerte":
        return (
            "\n\n".join(line(x) for x in data.get("items", []) if x.get("alert"))
            or "Nessuna offerta nell'ultima ricerca"
        )
    if cmd == "/scansiona":
        state["force"] = True
        return "Ricerca in avvio"
    if cmd == "/riepilogo" and args and args[0] in ("on", "off"):
        state["summary"] = args[0] == "on"
        return f"Riepilogo {args[0]}"
    if cmd == "/aggiungi":
        parts = [x.strip() for x in arg.split("|")]
        if len(products) >= 3:
            return "Massimo 3 prodotti: usa prima /rimuovi"
        try:
            name, solo = parts[0], float(parts[1])
            bundle = float(parts[2]) if len(parts) > 2 else solo
        except (IndexError, ValueError):
            return "Uso: /aggiungi Nome | soglia | soglia bundle"
        words = re.findall(r"\w+", name.lower())[:8]
        if not words or solo <= 0 or bundle <= 0:
            return "Nome o soglia non validi"
        pid = next(i for i in ("p1", "p2", "p3", "p4") if i not in [p["id"] for p in products])
        is_switch = "switch" in words
        products.append(
            {
                "id": pid,
                "name": name[:80],
                "include": words,
                "exclude": [],
                "stores": list(STORES),
                "soglie": {"base": [solo, bundle]},
                "min": min(solo, bundle) / 2,
                "battery": is_switch,
                "asins": [],
            }
        )
        state["force"] = True
        return f"Aggiunto {pid}: {name[:80]} ({solo:g} / {bundle:g} €)"

    p = next((p for p in products if args and p["id"] == args[0].lower()), None)
    if not p:
        return HELP
    if cmd == "/rimuovi":
        products.remove(p)
    elif cmd in ("/pausa", "/riprendi"):
        p["paused"] = cmd == "/pausa"
    elif cmd == "/scopri":
        state["discover"] = p["id"]
        state["force"] = True
        return f"Ricerca nuovi ASIN avviata per {p['id']} ({p['name']})"
    elif cmd == "/filtro":
        name, value = (args[1].lower(), args[2].lower()) if len(args) > 2 else ("", "")
        if value not in FILTERS.get(name, ()):
            return HELP
        p.setdefault("filters", {})[name] = value
        if name == "batteria" and value == "on":
            p["battery"] = True
        state["force"] = True
    elif cmd == "/soglia":
        is_digital = args[-1].lower() == "digital"
        nums = args[1:-1] if is_digital else args[1:]
        try:
            solo = float(nums[0])
            bundle = float(nums[1]) if len(nums) > 1 else solo
        except (IndexError, ValueError):
            return "Uso: /soglia ID solo [bundle] [digital]"
        if solo <= 0 or bundle <= 0:
            return "Soglie non valide"
        p["soglie"]["digital" if is_digital else "base"] = [solo, bundle]
        all_thresholds = [v for vals in p["soglie"].values() for v in vals]
        p["min"] = min(all_thresholds) / 2
    elif cmd == "/escludi" and len(args) > 1:
        p["exclude"].append(" ".join(args[1:]).lower()[:40])
    elif cmd == "/negozi" and len(args) > 1:
        chosen = [s for s in "".join(args[1:]).upper().split(",") if s in STORES]
        if not chosen:
            return "Negozi validi: IT,FR,DE,ES"
        p["stores"] = chosen
    elif cmd == "/segui" and len(args) > 1 and re.fullmatch(r"[A-Z0-9]{10}", args[1].upper()):
        asin = args[1].upper()
        p["asins"] = list(dict.fromkeys(p.get("asins", []) + [asin]))[-MAX_ASINS:]
    else:
        return HELP
    return f"Salvato: {p['id']} {p['name']}"


def read_commands(cfg, state, data):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": state.get("offset", 0)},
            timeout=20,
        )
        updates = r.json().get("result", [])
    except (requests.RequestException, ValueError) as e:
        print(f"Errore Telegram: {type(e).__name__}")
        return
    for u in updates:
        state["offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) == chat and m.get("text"):
            telegram(command(m["text"], cfg, state, data))


def title_ok(title, p):
    t = title.lower()
    if not all(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", t) for w in p["include"]):
        return False
    inc_joined = " ".join(p["include"]).lower()
    auto_exclude = [w for w in c.EXCLUDE_TITLE_WORDS if w not in inc_joined]
    return not any(w in t for w in (p["exclude"] + auto_exclude))


def parse_price_text(text: str) -> float | None:
    if not text:
        return None
    digits = re.sub(r"[^\d,.]", "", text)
    m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
    if not m:
        return None
    whole = re.sub(r"[.,]", "", m.group(1))
    return float(f"{whole}.{m.group(2)}")


def is_net_eu_price(price: float | None, raw_vat_flag: bool) -> bool:
    """True solo se la pagina ha marker export USA e il prezzo diventa un listino retail aggiungendo il 22%."""
    if not raw_vat_flag or price is None:
        return False
    cents = round(price % 1, 2)
    if cents in RETAIL_CENTS:
        return False
    gross = round(price * 1.22, 2)
    return round(gross % 1, 2) in RETAIL_CENTS


def price_of(soup):
    box = soup.select_one("#corePriceDisplay_desktop_feature_div, #corePrice_feature_div")
    if not box:
        return None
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
    return None


def discovery_queries(p) -> list[str]:
    base = p["name"]
    inc = " ".join(p.get("include", [])).lower()
    if "playstation" in inc and "5" in inc:
        return [base, "PlayStation 5 Slim", "PlayStation 5 Digital Edition", "PlayStation 5 Pro"]
    return [base]


def search(sess, domain, p, query: str | None = None):
    q = query or p["name"]
    html = c.fetch_html_with_retry(sess, f"https://www.{domain}/s?k={quote_plus(q)}")
    found = []
    for el in BeautifulSoup(html or "", "html.parser").select("[data-component-type='s-search-result']"):
        h = el.select_one("h2")
        if h and el.get("data-asin") and title_ok(h.get_text(" ", strip=True), p):
            cost = el.select_one(".a-price:not(.a-text-price) .a-offscreen")
            val = parse_price_text(cost.get_text()) if cost else None
            if val is None or val >= p.get("min", 0):
                found.append(el["data-asin"])
    return found


def check(sess, store, p, asin):
    domain = STORES[store][0]
    html = c.fetch_html_with_retry(sess, f"https://www.{domain}/dp/{asin}")
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    t = soup.select_one("#productTitle")
    if not t:
        return None
    title = t.get_text(strip=True)
    if asin not in p["asins"] and not title_ok(title, p):
        return False
    details = " ".join(
        e.get_text(" ", strip=True)
        for e in soup.select(
            "#productTitle, #feature-bullets, #detailBullets_feature_div, #productDetails_techSpec_section_1"
        )
    )
    condition = c.detect_condition(soup, title)
    amazon, seller, _ = c.detect_amazon_seller(soup, html)
    price = None if condition == "used" else price_of(soup)
    vat_excluded = is_net_eu_price(price, c.is_us_vat_excluded(html))

    glow_el = soup.select_one("#glow-ingress-block, #nav-global-location-popover-link")
    glow_text = glow_el.get_text(" ", strip=True) if glow_el else ""
    italy = not vat_excluded and (
        c.is_italian_delivery(soup) or (not glow_text and price is not None)
    )

    if price is not None and price < p.get("min", 0):
        return False

    battery = ""
    if p.get("battery"):
        battery = (
            "dichiarata"
            if OSM_RE.search(details)
            else "no"
            if NON_OSM_RE.search(details)
            else "probabile"
            if asin in p["asins"]
            else "non verificata"
        )

    digital = "digital" in p["soglie"] and bool(re.search(r"\bdigital[ei]?\b", title, re.I))
    title_for_bundle = DIGITAL_EDITION_RE.sub("", title)
    bundle = bool(BUNDLE_RE.search(title_for_bundle))
    target = p["soglie"]["digital" if digital else "base"][int(bundle)]
    seller_type = c.classify_seller(soup, amazon, seller)
    f = filters(p)

    verified = italy and condition == "new" and (
        amazon or (f["venditore"] != "amazon" and seller_type != "unknown")
    )
    ok = (
        price is not None
        and not vat_excluded
        and price <= target
        and (f["batteria"] == "off" or not p.get("battery") or battery in ("dichiarata", "probabile"))
        and seller_type in SELLERS[f["venditore"]]
        and f["formato"] in ("tutti", "bundle" if bundle else "console")
        and (f["verificati"] == "off" or verified)
    )
    return {
        "product": p["id"],
        "store": store,
        "asin": asin,
        "title": title[:140],
        "price": price,
        "vat_excluded": vat_excluded,
        "target": target,
        "bundle": bundle,
        "condition": condition,
        "seller_type": seller_type,
        "battery": battery,
        "verified": verified,
        "alert": ok,
        "url": f"https://www.{domain}/dp/{asin}",
        "checked_at": datetime.now(timezone.utc).strftime(FMT),
        "stale": False,
    }


def line(x):
    head = "OFFERTA" if x["verified"] else "DA VERIFICARE"
    battery = f"\nBatteria removibile: {x['battery']}" if x["battery"] else ""
    return f"{head}: {x['price']:.2f} € Amazon {x['store']}\n{x['title']}{battery}\n{x['url']}"


def age_hours(x):
    seen = datetime.strptime(x["checked_at"], FMT).replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() / 3600


def _is_valid_asin_item(item: dict) -> bool:
    return (
        item.get("condition") != "used"
        and (item.get("price") is not None or item.get("seller_type") in ("amazon", "fba"))
    )


def scan(cfg, state, data):
    old = {(x["product"], x["store"], x["asin"]): x for x in data.get("items", [])}
    missing_counts = state.setdefault("missing_counts", {})
    force_discover_pid = state.get("discover")
    items, pages, read = [], 0, 0
    active = [p for p in cfg["products"] if not p.get("paused")]
    discovered_notes = []

    for store, (domain, keepa_id, _) in STORES.items():
        wanted = [p for p in active if store in p["stores"]]
        if not wanted:
            continue
        sess, _ = c.create_italian_shipping_session(store, domain)
        blocked = 0
        for p in wanted:
            saved_asins = p.setdefault("asins", [])
            needs_discovery = len(saved_asins) < MAX_ASINS or force_discover_pid == p["id"]
            previous = [k[2] for k in old if k[:2] == (p["id"], store)]

            found = []
            if needs_discovery and blocked < 3:
                queries = discovery_queries(p)
                q_idx = state.setdefault("query_idx", {}).get(f"{p['id']}_{store}", 0)
                chosen_query = queries[q_idx % len(queries)]
                state["query_idx"][f"{p['id']}_{store}"] = (q_idx + 1) % len(queries)
                found = search(sess, domain, p, chosen_query)[:6]

            candidates = list(dict.fromkeys(saved_asins[:MAX_ASINS] + found + previous))
            asins = sorted(
                candidates,
                key=lambda a: old.get((p["id"], store, a), {}).get("checked_at", ""),
            )[:10]

            for asin in asins:
                item = None
                if blocked < 3:
                    pages += 1
                    item = check(sess, store, p, asin)
                    blocked = blocked + 1 if item is None else 0
                    read += item is not None
                    time.sleep(random.uniform(4, 7))
                if item:
                    items.append(item)
                    if (
                        asin not in p["asins"]
                        and len(p["asins"]) < MAX_ASINS
                        and _is_valid_asin_item(item)
                    ):
                        p["asins"].append(asin)
                        discovered_notes.append(f"{p['id']}: +{asin} ({item['title'][:45]})")
                elif item is None:
                    x = old.get((p["id"], store, asin))
                    if x and age_hours(x) <= 24:
                        items.append({**x, "stale": True, "alert": False})

        keepa = c.fetch_keepa_prices([x["asin"] for x in items if x["store"] == store], keepa_id)
        for x in items:
            if x["store"] == store and x["asin"] in keepa:
                x["keepa"] = keepa[x["asin"]]

    # Aggiorna contatori assenza e ruota eventuali ASIN morti da troppi giri consecutivi
    for p in active:
        live_items = [x for x in items if x["product"] == p["id"] and not x["stale"]]
        if not live_items:
            continue
        for asin in list(p.get("asins", [])):
            asin_checks = [x for x in live_items if x["asin"] == asin]
            if not asin_checks:
                continue
            mkey = f"{p['id']}_{asin}"
            if any(x["price"] is not None or x["seller_type"] != "unknown" for x in asin_checks):
                missing_counts.pop(mkey, None)
            else:
                missing_counts[mkey] = missing_counts.get(mkey, 0) + 1
                if missing_counts[mkey] >= DEAD_SCAN_LIMIT:
                    p["asins"].remove(asin)
                    missing_counts.pop(mkey, None)

    alerted = state.setdefault("alerted", {})
    for x in items:
        if x["stale"]:
            continue
        key = f"{x['product']}_{x['store']}_{x['asin']}_{int(x['verified'])}"
        if not x["alert"]:
            if x["price"] is not None and x["price"] > x["target"]:
                alerted.pop(key, None)
        else:
            if key in alerted and alerted[key] > x["target"]:
                alerted.pop(key, None)
            if (key not in alerted or x["price"] <= alerted[key] - 5) and telegram(line(x)):
                alerted[key] = x["price"]

    now = datetime.now(timezone.utc)
    if state.get("summary", True):
        if pages > 0 and read == 0:
            summary_body = "Scansione bloccata dall'anti-bot Amazon (0 pagine lette)."
        else:
            summary_body = "\n".join(
                f"{p['name']}: {sum(x['alert'] for x in items if x['product'] == p['id'])} offerte sotto soglia "
                f"(ASIN salvati: {len(p.get('asins', []))}/{MAX_ASINS})"
                for p in active
            )
            if discovered_notes:
                summary_body += "\nNuovi ASIN salvati:\n" + "\n".join(discovered_notes[:5])
        telegram(
            f"Ricerca completata {now.strftime('%H:%M')} UTC\n{summary_body}\nPagine prodotto lette: {read} su {pages}",
            silent=True,
        )
    data.update(
        updated_at=now.strftime(FMT),
        read=read,
        pages=pages,
        items=items,
        products=[{"id": p["id"], "name": p["name"]} for p in cfg["products"]],
    )
    state.update(last_scan=now.timestamp(), force=False, discover=None)


def main():
    cfg, state = load(PRODUCTS, {"products": []}), load(STATE, {})
    data = load(DATA, {})
    if "products" not in data:
        data = {}
    read_commands(cfg, state, data)
    save(PRODUCTS, cfg)
    if (
        state.get("force")
        or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        or time.time() - state.get("last_scan", 0) > 55 * 60
    ):
        scan(cfg, state, data)
        save(PRODUCTS, cfg)
        save(DATA, data)
    save(STATE, state)


if __name__ == "__main__":
    main()
