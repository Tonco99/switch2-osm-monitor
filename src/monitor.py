import html as html_lib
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
    "max_products": 5,
    "max_asins": 8,
    "dead_scan_limit": 15,
    "price_drop_step": 5,
}
MAX_KEYWORDS_PER_RULE = 25
MAX_KEYWORD_LEN = 48

GENERIC_BUNDLE_RE = re.compile(r"\+|\bbundle\b|\bpack\b|\bset\b", re.I)
EDITION_WORD_RE = re.compile(r"\b(?:edizion[ei]|edition)\b", re.I)
RETAIL_CENTS = (0.0, 0.5, 0.9, 0.95, 0.99)

DEFAULT_HELP = """/lista  /offerte  /stato  /scansiona
/scopri ID (cerca nuovi ASIN)
/aggiungi Nome | soglia | soglia bundle
/soglia ID [variante] solo [bundle] | variante del
/min ID valore|auto
/regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust
/pausa ID  /riprendi ID  /rimuovi ID
/includi ID kw1,kw2  /escludi ID parola
/negozi ID IT,FR,DE,ES
/segui ID ASIN
/riepilogo on|off
Filtri:
/filtro ID venditore amazon|fba|tutti
/filtro ID formato console|bundle|tutti
/filtro ID verificati on|off
/filtro ID <regola> on|tag|off"""

BASE_FILTERS = {
    "venditore": ("amazon", "fba", "tutti"),
    "formato": ("console", "bundle", "tutti"),
    "verificati": ("on", "off"),
}
SELLERS = {
    "amazon": ("amazon",),
    "fba": ("amazon", "fba"),
    "tutti": ("amazon", "fba", "third", "unknown"),
}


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


def _authorized_chats() -> set[str]:
    raw = os.environ.get("TELEGRAM_CHAT_ID", "")
    return {x.strip() for x in raw.split(",") if x.strip()}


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
    ok_all = True
    for chat in chats:
        payload = {
            "chat_id": chat,
            "text": text[:4000],
            "disable_notification": silent,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                timeout=20,
                json=payload,
            )
            if r.status_code != 200:
                ok_all = False
        except requests.RequestException as e:
            print(f"Errore Telegram: {type(e).__name__}")
            ok_all = False
    return ok_all


def _recalc_min(p: dict, force: bool = False) -> None:
    if p.get("min_manual") and not force:
        return
    all_thresholds = [v for vals in p.get("soglie", {}).values() for v in vals]
    if all_thresholds:
        p["min"] = round(min(all_thresholds) / 2, 2)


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


def format_offer_html(x: dict, p: dict | None = None) -> str:
    esc = html_lib.escape
    head = "★ <b>OFFERTA VERIFICATA</b>" if x.get("verified") else "⚠️ <b>DA VERIFICARE</b>"
    flag = x.get("flag", "")
    title = esc(x.get("title", ""))
    price = x.get("price")
    target = x.get("target")
    price_str = f"{price:.2f} €" if isinstance(price, (int, float)) else "n.d."
    target_str = f"{target:.2f} €" if isinstance(target, (int, float)) else "n.d."
    savings_txt = ""
    if isinstance(price, (int, float)) and isinstance(target, (int, float)) and target > 0:
        diff = target - price
        pct = (diff / target) * 100
        if diff >= 0:
            savings_txt = f" (<b>-{diff:.2f} €</b> / -{pct:.1f}%)"
    seller_map = {"amazon": "Amazon", "fba": "FBA (Sped. Amazon)", "third": "Terzi", "unknown": "n.d."}
    seller_lbl = seller_map.get(x.get("seller_type", ""), x.get("seller_type", ""))
    tags_lines = ""
    for k, v in (x.get("tags") or {}).items():
        lbl = _format_rule_status(p, k, v) if p else v
        tags_lines += f"\n• {esc(k.capitalize())}: <b>{esc(lbl)}</b>"
    keepa_line = ""
    keepa_amz = (x.get("keepa") or {}).get("amazon")
    if isinstance(keepa_amz, (int, float)):
        keepa_line = f"\n• Keepa Amazon: <code>{keepa_amz:.2f} €</code>"
    return (
        f"{head} • {flag} Amazon.{esc(x['store'].lower())}\n"
        f"<b>{title}</b>\n"
        f"Prezzo: <b>{price_str}</b> (soglia {target_str}){savings_txt}\n"
        f"• Venditore: {esc(seller_lbl)} • {'Bundle' if x.get('bundle') else 'Singolo'}"
        f"{tags_lines}{keepa_line}"
    )


def offer_keyboard(url: str) -> dict:
    return {"inline_keyboard": [[{"text": "🛒 Apri su Amazon", "url": url}]]}


def list_keyboard(products: list[dict]) -> dict:
    rows = [
        [
            {"text": "🏷️ Offerte", "callback_data": "cmd:/offerte"},
            {"text": "🔄 Scansiona ora", "callback_data": "cmd:/scansiona"},
        ]
    ]
    toggles = []
    for p in products[:4]:
        if p.get("paused"):
            toggles.append({"text": f"▶️ Riprendi {p['id']}", "callback_data": f"cmd:/riprendi {p['id']}"})
        else:
            toggles.append({"text": f"⏸️ Pausa {p['id']}", "callback_data": f"cmd:/pausa {p['id']}"})
    if toggles:
        rows.append(toggles[:2])
    return {"inline_keyboard": rows}


def command(text: str, cfg: dict, state: dict, data: dict):
    cmd, _, arg = text.strip().partition(" ")
    cmd, args = cmd.split("@")[0].lower(), arg.split()
    products = cfg.setdefault("products", [])
    settings = get_settings(cfg)
    stores_map = get_stores(cfg)
    defaults = get_defaults(cfg)
    help_text = defaults.get("help") or DEFAULT_HELP
    max_products = int(settings["max_products"])
    max_asins = int(settings["max_asins"])

    if cmd in ("/aiuto", "/help"):
        return f"<pre>{html_lib.escape(help_text)}</pre>"
    if cmd == "/stato":
        upd = html_lib.escape(str(data.get("updated_at") or "mai eseguita"))
        read_p = data.get("read", 0)
        tot_p = data.get("pages", 0)
        deals = sum(1 for x in data.get("items", []) if x.get("alert"))
        return (
            f"📊 <b>Stato Monitor Prezzi</b>\n"
            f"• Ultima scansione: <code>{upd}</code>\n"
            f"• Pagine lette: <code>{read_p}/{tot_p}</code>\n"
            f"• Prodotti attivi: <code>{sum(1 for p in products if not p.get('paused'))}/{len(products)}</code>\n"
            f"• Offerte sotto soglia: <code>{deals}</code>"
        )
    if cmd == "/lista":
        esc = html_lib.escape
        lines = []
        for p in products:
            rules_txt = ", ".join(
                f"{k}={v.get('mode', 'on')}{'(trust)' if v.get('trust_saved') else ''}"
                for k, v in p.get("regole", {}).items()
            )
            filt_txt = ", ".join(f"{k}={v}" for k, v in filters(p).items())
            extra = f" | regole: <code>{esc(rules_txt)}</code>" if rules_txt else ""
            status_badge = " ⏸️ <i>(in pausa)</i>" if p.get("paused") else ""
            lines.append(
                f"• <b>{esc(p['id'])}</b>: {esc(p['name'])}{status_badge}\n"
                f"  Soglie: <code>{esc(str(p['soglie']))}</code> (min <code>{p.get('min', 0):g}€</code>) | "
                f"Store: <code>{esc(','.join(p['stores']))}</code>\n"
                f"  ASIN ({len(p.get('asins', []))}/{max_asins}): <code>{esc(','.join(p.get('asins', [])) or '-')}</code>\n"
                f"  Filtri: <code>{esc(filt_txt)}</code>{extra}"
            )
        return "\n\n".join(lines) or "Nessun prodotto configurato"
    if cmd == "/offerte":
        prod_by_id = {p["id"]: p for p in products}
        alerts = [x for x in data.get("items", []) if x.get("alert")]
        if not alerts:
            return "Nessuna offerta sotto soglia nell'ultima ricerca."
        blocks = []
        for x in alerts[:10]:
            p = prod_by_id.get(x.get("product"))
            blocks.append(f"{format_offer_html(x, p)}\n🔗 {html_lib.escape(x['url'])}")
        return "\n\n".join(blocks)
    if cmd == "/scansiona":
        state["force"] = True
        return "🔄 Ricerca prezzi completa in avvio..."
    if cmd == "/riepilogo" and args and args[0].lower() in ("on", "off"):
        val = args[0].lower()
        state["summary"] = val == "on"
        return f"Riepilogo automatico: <b>{val}</b>"
    if cmd == "/aggiungi":
        parts = [x.strip() for x in arg.split("|")]
        if len(products) >= max_products:
            return f"Massimo {max_products} prodotti: usa prima /rimuovi"
        try:
            name, solo = parts[0], float(parts[1])
            bundle = float(parts[2]) if len(parts) > 2 else solo
        except (IndexError, ValueError):
            return "Uso: /aggiungi Nome | soglia | soglia bundle"
        words = re.findall(r"\w+", name.lower())[:8]
        if not words or solo <= 0 or bundle <= 0:
            return "Nome o soglia non validi"
        pid = _slugify_id(name, {p["id"] for p in products})
        products.append(
            {
                "id": pid,
                "name": name[:80],
                "include": words,
                "exclude": [],
                "stores": list(stores_map),
                "soglie": {"base": [solo, bundle]},
                "min": round(min(solo, bundle) / 2, 2),
                "min_manual": False,
                "regole": {},
                "asins": [],
            }
        )
        state["force"] = True
        return f"✅ Aggiunto <b>{html_lib.escape(pid)}</b>: {html_lib.escape(name[:80])} ({solo:g} / {bundle:g} €)"

    p = next((p for p in products if args and p["id"] == args[0].lower()), None)
    if not p:
        return f"<pre>{html_lib.escape(help_text)}</pre>"
    if cmd == "/rimuovi":
        products.remove(p)
    elif cmd in ("/pausa", "/riprendi"):
        p["paused"] = cmd == "/pausa"
    elif cmd == "/scopri":
        state["discover"] = p["id"]
        state["force"] = True
        return f"🔎 Ricerca nuovi ASIN avviata per <b>{html_lib.escape(p['id'])}</b> ({html_lib.escape(p['name'])})"
    elif cmd == "/min":
        if len(args) < 2:
            return "Uso: /min ID valore|auto"
        val = args[1].lower()
        if val == "auto":
            p["min_manual"] = False
            _recalc_min(p, force=True)
        else:
            try:
                mval = float(val)
                if mval < 0:
                    return "Valore minimo non valido"
                p["min"] = mval
                p["min_manual"] = True
            except ValueError:
                return "Uso: /min ID valore|auto"
    elif cmd == "/includi":
        if len(args) < 2:
            return "Uso: /includi ID kw1,kw2"
        raw_kws = " ".join(args[1:])
        kws = [k.strip().lower()[:MAX_KEYWORD_LEN] for k in raw_kws.split(",") if k.strip()]
        if not kws:
            return "Nessuna keyword valida"
        p["include"] = kws[:12]
    elif cmd == "/filtro":
        name, value = (args[1].lower(), args[2].lower()) if len(args) > 2 else ("", "")
        if name in BASE_FILTERS and value in BASE_FILTERS[name]:
            p.setdefault("filters", {})[name] = value
            state["force"] = True
        elif name in p.get("regole", {}) and value in ("on", "tag", "off"):
            p["regole"][name]["mode"] = value
            state["force"] = True
        else:
            return f"<pre>{html_lib.escape(help_text)}</pre>"
    elif cmd == "/regola":
        if len(args) < 3:
            return "Uso: /regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust"
        rname = re.sub(r"[^a-z0-9_-]", "", args[1].lower())[:24]
        rest = " ".join(args[2:]).strip()
        if not rname or not rest:
            return f"<pre>{html_lib.escape(help_text)}</pre>"
        regole = p.setdefault("regole", {})
        if rest.lower() == "del":
            regole.pop(rname, None)
            state["force"] = True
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
                return "Uso: /regola ID nome +kw1,kw2 | -kw3 | on|tag|off|del | trust|notrust"
        state["force"] = True
    elif cmd == "/soglia":
        rest = args[1:]
        if not rest:
            return "Uso: /soglia ID [variante] solo [bundle] | variante del"
        if len(rest) >= 2 and rest[1].lower() == "del":
            vdel = re.sub(r"[^a-z0-9_-]", "", rest[0].lower())[:20]
            if vdel == "base" or vdel not in p.get("soglie", {}):
                return "Variante non eliminabile o inesistente"
            p["soglie"].pop(vdel, None)
            _recalc_min(p)
            return f"🗑️ Variante <b>{html_lib.escape(vdel)}</b> rimossa da <b>{html_lib.escape(p['id'])}</b>"
        variant = "base"
        nums = []
        for tok in rest:
            try:
                nums.append(float(tok))
            except ValueError:
                variant = re.sub(r"[^a-z0-9_-]", "", tok.lower())[:20] or "base"
        if not nums:
            return "Uso: /soglia ID [variante] solo [bundle]"
        solo = nums[0]
        bundle = nums[1] if len(nums) > 1 else solo
        if solo <= 0 or bundle <= 0:
            return "Soglie non valide"
        p.setdefault("soglie", {})[variant] = [solo, bundle]
        _recalc_min(p)
    elif cmd == "/escludi" and len(args) > 1:
        kw = " ".join(args[1:]).lower()[:MAX_KEYWORD_LEN]
        exc = p.setdefault("exclude", [])
        if kw not in exc and len(exc) < 40:
            exc.append(kw)
    elif cmd == "/negozi" and len(args) > 1:
        chosen = [s for s in "".join(args[1:]).upper().split(",") if s in stores_map]
        if not chosen:
            return f"Negozi validi: {','.join(stores_map)}"
        p["stores"] = chosen
    elif cmd == "/segui" and len(args) > 1 and re.fullmatch(r"[A-Z0-9]{10}", args[1].upper()):
        asin = args[1].upper()
        p["asins"] = list(dict.fromkeys(p.get("asins", []) + [asin]))[-max_asins:]
    else:
        return f"<pre>{html_lib.escape(help_text)}</pre>"
    return f"✅ Salvato: <b>{html_lib.escape(p['id'])}</b> ({html_lib.escape(p['name'])})"


def read_commands(cfg: dict, state: dict, data: dict) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chats = _authorized_chats()
    if not token or not chats:
        return
    cmd_text = os.environ.get("TELEGRAM_COMMAND_TEXT", "").strip()
    if cmd_text:
        cmd_chat = os.environ.get("TELEGRAM_COMMAND_CHAT_ID", "").strip()
        if cmd_chat and cmd_chat not in chats:
            return
        upd_raw = os.environ.get("TELEGRAM_UPDATE_ID", "").strip()
        if upd_raw.isdigit():
            upd_id = int(upd_raw)
            if upd_id <= int(state.get("last_update_id", 0)):
                print(f"Update {upd_id} già elaborato, ignorato")
                return
            state["last_update_id"] = upd_id
        reply = command(cmd_text, cfg, state, data)
        kb = list_keyboard(cfg.get("products", [])) if cmd_text.split()[0].lower().startswith("/lista") else None
        telegram(reply, reply_markup=kb)
        return

    if os.environ.get("ENABLE_POLLING") != "1":
        return
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": state.get("offset", 0)},
            timeout=20,
        )
        if r.status_code != 200:
            return
        updates = r.json().get("result", [])
    except (requests.RequestException, ValueError) as e:
        print(f"Errore Telegram: {type(e).__name__}")
        return
    for u in updates:
        state["offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) in chats and m.get("text"):
            telegram(command(m["text"], cfg, state, data))


def title_ok(title: str, p: dict, default_excludes: list[str] | None = None) -> bool:
    t = title.lower()
    if not all(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", t) for w in p["include"]):
        return False
    inc_joined = " ".join(p["include"]).lower()
    base_excl = default_excludes if default_excludes is not None else c.DEFAULT_EXCLUDE_WORDS
    auto_exclude = [w for w in base_excl if w not in inc_joined]
    return not any(w in t for w in (p.get("exclude", []) + auto_exclude))


def parse_price_text(text: str) -> float | None:
    if not text:
        return None
    digits = re.sub(r"[^\d,.]", "", text)
    m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
    if not m:
        return None
    whole = re.sub(r"[.,]", "", m.group(1))
    return float(f"{whole}.{m.group(2)}")


def is_net_eu_price(
    price: float | None, raw_vat_flag: bool, store: str = "IT", stores_map: dict | None = None
) -> bool:
    """True solo se la pagina ha marker export USA e il prezzo diventa un listino retail aggiungendo l'IVA dello store."""
    if not raw_vat_flag or price is None:
        return False
    cents = round(price % 1, 2)
    if cents in RETAIL_CENTS:
        return False
    smap = stores_map or DEFAULT_STORES
    vat_mult = float((smap.get(store) or {}).get("vat", 1.22))
    gross = round(price * vat_mult, 2)
    return round(gross % 1, 2) in RETAIL_CENTS


def price_of(soup) -> float | None:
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


def discovery_queries(p: dict) -> list[str]:
    base = p["name"]
    queries = [base]
    for variant in p.get("soglie", {}):
        if variant != "base" and variant.lower() not in base.lower():
            queries.append(f"{base} {variant}")
    return queries


def _kw_in_text(kw: str, low_text: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", low_text))


def evaluate_rules(p: dict, details: str, asin: str) -> tuple[dict[str, str], bool]:
    """Valuta le regole dinamiche di p sulle specifiche prodotto. Ritorna (tags, rules_ok)."""
    low = details.lower()
    tags = {}
    rules_ok = True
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
        elif rule.get("trust_saved") and asin in p.get("asins", []):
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
    """Determina variante di soglia e se è bundle in modo dinamico."""
    soglie = p.get("soglie", {"base": [0, 0]})
    matched_variant = "base"
    cleaned_title = title
    for variant in soglie:
        if variant == "base":
            continue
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


def search(
    sess, domain: str, p: dict, query: str | None = None, default_excludes: list[str] | None = None
) -> list[str]:
    q = query or p["name"]
    html = c.fetch_html_with_retry(sess, f"https://www.{domain}/s?k={quote_plus(q)}")
    found = []
    for el in BeautifulSoup(html or "", "html.parser").select("[data-component-type='s-search-result']"):
        h = el.select_one("h2")
        if h and el.get("data-asin") and title_ok(h.get_text(" ", strip=True), p, default_excludes):
            cost = el.select_one(".a-price:not(.a-text-price) .a-offscreen")
            val = parse_price_text(cost.get_text()) if cost else None
            if val is None or val >= p.get("min", 0):
                found.append(el["data-asin"])
    return found


def check(
    sess,
    store: str,
    p: dict,
    asin: str,
    stores_map: dict | None = None,
    defaults: dict | None = None,
):
    smap = stores_map or DEFAULT_STORES
    sinfo = smap[store]
    domain = sinfo["domain"]
    vat_mult = float(sinfo.get("vat", 1.22))
    flag = sinfo.get("flag", "")
    defs = defaults or {}
    default_excludes = defs.get("exclude_title_words")
    bundle_keywords = defs.get("bundle_keywords")

    html = c.fetch_html_with_retry(sess, f"https://www.{domain}/dp/{asin}")
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    t = soup.select_one("#productTitle")
    if not t:
        return None
    title = t.get_text(strip=True)
    if asin not in p["asins"] and not title_ok(title, p, default_excludes):
        return False
    details = " ".join(
        e.get_text(" ", strip=True)
        for e in soup.select(
            "#productTitle, #feature-bullets, #detailBullets_feature_div, "
            "#productDetails_techSpec_section_1, #productDetails_techSpec_section_2, "
            "#productDetails_detailBullets_sections1, #prodDetails"
        )
    )
    condition = c.detect_condition(soup, title)
    amazon, seller, _ = c.detect_amazon_seller(soup, html)
    seller_type = c.classify_seller(soup, amazon, seller)
    price = None if condition == "used" else price_of(soup)
    vat_excluded = is_net_eu_price(price, c.is_us_vat_excluded(html), store, smap)

    glow_el = soup.select_one("#glow-ingress-block, #nav-global-location-popover-link")
    glow_text = glow_el.get_text(" ", strip=True) if glow_el else ""
    italy = not vat_excluded and (
        c.is_italian_delivery(soup)
        or (not glow_text and price is not None)
        or (seller_type in ("amazon", "fba") and price is not None)
    )

    if price is not None and price < p.get("min", 0):
        return False

    tags, rules_ok = evaluate_rules(p, details, asin)
    variant, bundle, target = match_variant_and_bundle(p, title, bundle_keywords)
    f = filters(p)

    verified = italy and condition == "new" and (
        amazon or (f["venditore"] != "amazon" and seller_type != "unknown")
    )
    ok = (
        price is not None
        and not vat_excluded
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
        "url": f"https://www.{domain}/dp/{asin}",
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


def _is_valid_asin_item(item: dict, p: dict | None = None) -> bool:
    tags = item.get("tags") or {}
    if any(v == "no" for v in tags.values()):
        return False
    if p:
        for rname, rule in p.get("regole", {}).items():
            if rule.get("mode", "on") == "on" and tags.get(rname) != "ok":
                return False
    price = item.get("price")
    target = item.get("target") or 0
    return (
        item.get("condition") == "new"
        and item.get("seller_type") in ("amazon", "fba")
        and price is not None
        and (target <= 0 or price <= target * 1.25)
    )


def _normalize_stale_item(x: dict, stores_map: dict) -> dict:
    clean = {k: v for k, v in x.items() if k != "raw_price"}
    if "battery" in clean:
        legacy = clean.pop("battery")
        bmap = {"dichiarata": "ok", "probabile": "probabile", "no": "no", "non verificata": "n.d."}
        tags = dict(clean.get("tags") or {})
        tags.setdefault("batteria", bmap.get(legacy, legacy))
        clean["tags"] = tags
    sinfo = stores_map.get(clean.get("store", ""), {})
    clean.setdefault("flag", sinfo.get("flag", ""))
    clean.setdefault("vat_rate", round((float(sinfo.get("vat", 1.22)) - 1) * 100))
    return {**clean, "stale": True, "alert": False}


def scan(cfg: dict, state: dict, data: dict) -> None:
    stores_map = get_stores(cfg)
    settings = get_settings(cfg)
    defaults = get_defaults(cfg)
    max_asins = int(settings["max_asins"])
    dead_limit = int(settings["dead_scan_limit"])
    drop_step = float(settings["price_drop_step"])

    old = {(x["product"], x["store"], x["asin"]): x for x in data.get("items", [])}
    missing_counts = state.setdefault("missing_counts", {})
    prev_prices = state.setdefault("prev_prices", {})
    force_discover_pid = state.get("discover")
    items, pages, read = [], 0, 0
    active = [p for p in cfg["products"] if not p.get("paused")]
    prod_by_id = {p["id"]: p for p in cfg["products"]}
    discovered_notes = []

    for store, sinfo in stores_map.items():
        domain = sinfo["domain"]
        keepa_id = sinfo.get("keepa_id", 8)
        lang = sinfo.get("lang")
        wanted = [p for p in active if store in p["stores"]]
        if not wanted:
            continue
        sess, _ = c.create_italian_shipping_session(store, domain, lang)
        blocked = 0
        for p in wanted:
            saved_asins = p.setdefault("asins", [])
            needs_discovery = len(saved_asins) < max_asins or force_discover_pid == p["id"]
            previous = [k[2] for k in old if k[:2] == (p["id"], store)]

            found = []
            if needs_discovery and blocked < 3:
                queries = discovery_queries(p)
                q_idx = state.setdefault("query_idx", {}).get(f"{p['id']}_{store}", 0)
                chosen_query = queries[q_idx % len(queries)]
                state["query_idx"][f"{p['id']}_{store}"] = (q_idx + 1) % len(queries)
                found = search(sess, domain, p, chosen_query, defaults.get("exclude_title_words"))[:6]

            candidates = list(dict.fromkeys(saved_asins[:max_asins] + found + previous))
            asins = sorted(
                candidates,
                key=lambda a: old.get((p["id"], store, a), {}).get("checked_at", ""),
            )[:10]

            for asin in asins:
                item = None
                if blocked < 3:
                    pages += 1
                    item = check(sess, store, p, asin, stores_map, defaults)
                    blocked = blocked + 1 if item is None else 0
                    read += item is not None
                    time.sleep(random.uniform(4, 7))
                if item:
                    items.append(item)
                    if (
                        asin not in p["asins"]
                        and len(p["asins"]) < max_asins
                        and _is_valid_asin_item(item, p)
                    ):
                        p["asins"].append(asin)
                        discovered_notes.append(f"{p['id']}: +{asin} ({item['title'][:45]})")
                elif item is None:
                    x = old.get((p["id"], store, asin))
                    if x and age_hours(x) <= 24:
                        items.append(_normalize_stale_item(x, stores_map))

        keepa = c.fetch_keepa_prices([x["asin"] for x in items if x["store"] == store], keepa_id)
        for x in items:
            if x["store"] == store and x["asin"] in keepa:
                x["keepa"] = keepa[x["asin"]]

    for p in active:
        live_items = [x for x in items if x["product"] == p["id"] and not x["stale"]]
        if not live_items:
            continue
        for asin in list(p.get("asins", [])):
            asin_checks = [x for x in live_items if x["asin"] == asin]
            if not asin_checks:
                continue
            mkey = f"{p['id']}_{asin}"
            if any(x["price"] is not None and x["seller_type"] != "unknown" for x in asin_checks):
                missing_counts.pop(mkey, None)
            else:
                missing_counts[mkey] = missing_counts.get(mkey, 0) + 1
                if missing_counts[mkey] >= dead_limit:
                    p["asins"].remove(asin)
                    missing_counts.pop(mkey, None)

    alerted = state.setdefault("alerted", {})
    new_alerts = []
    for x in items:
        if x["stale"]:
            continue
        key = f"{x['product']}_{x['store']}_{x['asin']}"
        was_unavailable = key in prev_prices and prev_prices[key] is None
        prev_prices[key] = x["price"]

        if not x["alert"]:
            if x["price"] is not None and x["price"] > x["target"]:
                alerted.pop(key, None)
        else:
            if key in alerted and alerted[key] > x["target"]:
                alerted.pop(key, None)
            should_notify = (
                key not in alerted
                or x["price"] <= alerted[key] - drop_step
                or was_unavailable
            )
            if should_notify:
                new_alerts.append((key, x))

    if len(new_alerts) <= 3:
        for key, x in new_alerts:
            p = prod_by_id.get(x["product"])
            if telegram(format_offer_html(x, p), reply_markup=offer_keyboard(x["url"])):
                alerted[key] = x["price"]
    else:
        esc = html_lib.escape
        digest = [f"🔥 <b>Trovate {len(new_alerts)} offerte sotto soglia!</b>"]
        for key, x in new_alerts[:10]:
            digest.append(
                f"• {x.get('flag', '')} <b>{x['price']:.2f} €</b> (soglia {x['target']:.2f} €) — "
                f"<a href=\"{esc(x['url'])}\">{esc(x['title'][:65])}</a>"
            )
            alerted[key] = x["price"]
        telegram("\n".join(digest), reply_markup=list_keyboard(cfg["products"]))

    now = datetime.now(timezone.utc)
    if state.get("summary", True):
        esc = html_lib.escape
        if pages > 0 and read == 0:
            summary_body = "⚠️ Scansione bloccata dall'anti-bot Amazon (0 pagine lette)."
        else:
            summary_body = "\n".join(
                f"• <b>{esc(p['name'])}</b>: {sum(x['alert'] for x in items if x['product'] == p['id'])} offerte "
                f"(ASIN: {len(p.get('asins', []))}/{max_asins})"
                for p in active
            )
            if discovered_notes:
                summary_body += "\n\n🆕 <b>Nuovi ASIN salvati:</b>\n" + "\n".join(
                    f"• <code>{esc(n)}</code>" for n in discovered_notes[:5]
                )
        telegram(
            f"✅ <b>Ricerca completata</b> ({now.strftime('%H:%M')} UTC)\n{summary_body}\n"
            f"Pagine lette: <code>{read}/{pages}</code>",
            silent=True,
            reply_markup=list_keyboard(cfg["products"]),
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
            "variants": list((p.get("soglie") or {}).keys()),
            "rules": list((p.get("regole") or {}).keys()),
        }
        for p in cfg["products"]
    ]
    data.update(
        updated_at=now.strftime(FMT),
        read=read,
        pages=pages,
        stores=export_stores,
        items=items,
        products=export_products,
    )
    state.pop("offset", None)
    state.update(last_scan=now.timestamp(), force=False, discover=None)


def main() -> None:
    cfg, state = load(PRODUCTS, {"products": []}), load(STATE, {})
    data = load(DATA, {})
    if "products" not in data:
        data = {}
    read_commands(cfg, state, data)
    save(PRODUCTS, cfg)

    event = os.environ.get("GITHUB_EVENT_NAME", "")
    should_scan = bool(state.get("force")) or (
        event != "repository_dispatch"
        and (
            event == "workflow_dispatch"
            or time.time() - state.get("last_scan", 0) > 55 * 60
        )
    )

    if should_scan:
        scan(cfg, state, data)
        save(PRODUCTS, cfg)
        save(DATA, data)
    save(STATE, state)


if __name__ == "__main__":
    main()
