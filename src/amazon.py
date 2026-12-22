from collections import deque
from datetime import datetime, timezone
# from email.mime.image import MIMEImage
# from email.mime.multipart import MIMEMultipart
# from email.mime.text import MIMEText
import html as html_lib
import json
import os
import random
import re
# import smtplib
# import ssl
import time
from urllib.parse import quote_plus
from bs4 import BeautifulSoup
from PIL import Image
import requests

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:135.0) Gecko/20100101 Firefox/135.0",
]

ASIN_RE = re.compile(r"^B0[A-Z0-9]{8}$")
VALID_STORES = {"IT", "FR", "DE", "ES"}

EXCLUDE_TITLE_WORDS = [
    "solo custodia",
    "custodia per",
    "cover per",
    "copri levette",
    "thumb grip",
    "pellicola per",
    "vetro temperato",
    "screen protector",
    "carrying case",
    "travel case",
    "hard case",
    "schutzhülle",
    "docking station",
    "charging dock",
    "joy-con charging",
    "alimentatore",
    "caricatore",
    "cavo hdmi",
    "impugnatura",
    "volante per",
    "amiibo",
    "codice download",
    "gioco venduto",
    "compatible with",
    "compatibile con",
    "per nintendo switch",
    "for switch 2",
    "für switch 2",
    "mic bundle",
    "let's sing",
    "version ksa",
    "version jp",
    "hong kong",
]

CONSOLE_REQUIRED_MARKERS = [
    "console",
    "consola",
    "konsole",
    " + ",
    "bundle",
    "pack",
    "-set",
    "batteria",
    "batterie",
]

OSM_SIGNATURES = [
    "batteria sostituibile",
    "batteria rimovibile",
    "replaceable battery",
    "batterie remplaçable",
    "austauschbarer akku",
    "batería reemplazable",
    "0045496337414",
    "0045496337421",
    "10019857",
    "10019866",
    "modello osm",
    "model osm",
    "eur osm",
]

BEE_SIGNATURES = [
    "0045496321444",
    "10015151",
    "modello bee",
    "model bee",
]

AMAZON_SELLER_KEYWORDS = [
    "venduto e spedito da amazon",
    "spedito e venduto da amazon",
    "venditore amazon",
    "expédié et vendu par amazon",
    "verkauf und versand durch amazon",
    "vendido y enviado por amazon",
    "shipper / seller amazon",
    "ships from and sold by amazon",
    "dispatched from and sold by amazon",
    "sold by amazon",
    "amazon eu",
    "amazon.it",
    "amazon.fr",
    "amazon.de",
    "amazon.es",
]

AMAZON_RAW_HTML_PATTERNS = [
    r'"merchantName"\s*:\s*"Amazon[^"]*"',
    r'"soldBy"\s*:\s*"Amazon[^"]*"',
    r'"sellerName"\s*:\s*"Amazon[^"]*"',
    r'id=["\']sellerProfileTriggerId["\'][^>]*>\s*Amazon',
]

US_GEO_MARKERS = [
    "deliver to united states",
    "il tuo indirizzo di consegna: stati uniti",
    "livrer en états-unis",
    "lieferung nach vereinigte staaten",
    "enviar a estados unidos",
    "dispatching to united states",
    "cannot be dispatched to your selected delivery location",
]

ITALY_GEO_MARKERS = [
    "torino",
    "10121",
    "consegna a italia",
    "deliver to italy",
    "livrer en italie",
    "lieferung nach italien",
    "enviar a italia",
]

os.makedirs("charts", exist_ok=True)


def make_headers(domain: str) -> dict:
    return {
        "User-Agent": random.choice(USER_AGENTS),
        "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Referer": f"https://www.{domain}/",
        "Upgrade-Insecure-Requests": "1",
    }


def create_italian_shipping_session(store_code: str, domain: str, postal_code: str = "10121") -> tuple[requests.Session, bool]:
    """
    Configura una sessione HTTP con destinazione di consegna in Italia (Torino 10121)
    anche quando il runner gira su IP statunitensi di GitHub Actions.
    """
    sess = requests.Session()
    sess.headers.update(make_headers(domain))
    sess.cookies.set("i18n-prefs", "EUR", domain=f".{domain}")

    confirmed_italy = False
    try:
        home = sess.get(f"https://www.{domain}/", timeout=15)
        if home.status_code != 200 or "Type the characters you see" in home.text:
            return sess, False

        csrf_match = re.search(r'anti-csrftoken-a2z["\']?\s*(?:value=|content=|:)\s*["\']([^"\']+)["\']', home.text)
        ajax_headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": f"https://www.{domain}",
            "Referer": f"https://www.{domain}/",
        }
        if csrf_match:
            ajax_headers["anti-csrftoken-a2z"] = csrf_match.group(1)

        if store_code == "IT":
            payload = {
                "locationType": "LOCATION_INPUT",
                "zipCode": postal_code,
                "storeContext": "generic",
                "deviceType": "web",
                "pageType": "Gateway",
                "actionSource": "glow",
            }
        else:
            payload = {
                "locationType": "COUNTRY",
                "district": "IT",
                "countryCode": "IT",
                "storeContext": "generic",
                "deviceType": "web",
                "pageType": "Gateway",
                "actionSource": "glow",
            }

        resp = sess.post(
            f"https://www.{domain}/portal-migration/hz/glow/address-change?actionSource=glow",
            data=payload,
            headers=ajax_headers,
            timeout=12,
        )
        if resp.status_code == 200:
            low_resp = resp.text.lower()
            if "10121" in low_resp or "torino" in low_resp or '"isvalidaddress":true' in low_resp or '"countrycode":"it"' in low_resp:
                confirmed_italy = True
    except Exception:
        pass

    return sess, confirmed_italy


def load_json(path: str, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def save_json(path: str, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def is_valid_console_title(title: str, asin: str = "", known_asins: set | None = None) -> bool:
    t = title.lower().strip()
    if "switch 2" not in t:
        return False
    if any(bad in t for bad in EXCLUDE_TITLE_WORDS):
        return False
    if known_asins and asin in known_asins:
        return True
    if t in ("nintendo switch 2", "nintendo switch 2 (2026)"):
        return True
    return any(m in t for m in CONSOLE_REQUIRED_MARKERS)


def parse_console_price(text: str) -> float | None:
    if not text:
        return None
    clean = text.replace("\xa0", " ").strip()
    m = re.search(r"(\d{3})[.,](\d{2})", clean)
    if m:
        val = float(f"{m.group(1)}.{m.group(2)}")
        if 350.0 <= val <= 850.0:
            return val
    return None


def is_italian_delivery(soup: BeautifulSoup) -> bool:
    """True solo se la pagina dichiara una destinazione di consegna italiana."""
    el = soup.select_one("#glow-ingress-block, #nav-global-location-popover-link")
    if not el:
        return False
    text = el.get_text(" ", strip=True).lower()
    return any(m in text for m in ("italia", "italie", "italien", "italy", "torino", "10121"))


USED_TITLE_RE = re.compile(
    r"\b(usato|usata|ricondizionat\w*|renewed|refurbished|reconditionn\w*|d'occasion|"
    r"gebraucht\w*|generalüberholt\w*|reacondicionad\w*|segunda mano|seconda mano|seconde main)\b",
    re.IGNORECASE,
)


def detect_condition(soup: BeautifulSoup, title: str) -> str:
    """Ritorna "new", "used" o "unknown". Rimuove dalla pagina i riquadri dell'usato,
    così prezzo e venditore vengono letti solo dall'offerta del nuovo."""
    if USED_TITLE_RE.search(title):
        return "used"
    used = soup.select("#usedOnlyBuybox, #usedBuySection, #usedAccordionRow")
    for el in used:
        el.decompose()
    if soup.select_one("#add-to-cart-button, #buy-now-button"):
        return "new"
    return "used" if used else "unknown"


def classify_bundle(title: str, rules: list[dict]) -> tuple[bool, list[str]]:
    t = title.lower()
    matched_labels = []
    for rule in rules:
        if any(k in t for k in rule.get("keywords", [])):
            lbl = rule.get("label", "Bundle")
            if lbl not in matched_labels:
                matched_labels.append(lbl)
    if not matched_labels and (" + " in title or "bundle" in t or "pack" in t):
        return True, ["Bundle"]
    if not matched_labels:
        return False, ["Solo Console"]
    return True, matched_labels


def detect_osm_status(asin: str, text: str, known_osm: dict, known_bee: list) -> str:
    if asin in known_osm:
        return "OSM"
    if asin in known_bee:
        return "BEE"
    low = text.lower()
    if any(sig in low for sig in OSM_SIGNATURES):
        return "OSM"
    if any(sig in low for sig in BEE_SIGNATURES):
        return "BEE"
    return "UNKNOWN"


def search_store_seeds(
    sess: requests.Session,
    domain: str,
    known_asins: set,
) -> dict[str, dict]:
    seeds = {}
    url = f"https://www.{domain}/s?k={quote_plus('Nintendo Switch 2')}&i=videogames"
    try:
        r = sess.get(url, timeout=15)
        if "Type the characters you see" in r.text:
            return seeds
        soup = BeautifulSoup(r.text, "html.parser")
        for card in soup.select("[data-asin]"):
            asin = card.get("data-asin", "").strip()
            if not ASIN_RE.fullmatch(asin):
                continue
            h2 = card.select_one("h2")
            title = h2.get_text(" ", strip=True) if h2 else ""
            if not is_valid_console_title(title, asin, known_asins):
                continue
            price_el = card.select_one(".a-price:not(.a-text-price) .a-offscreen")
            raw_p = parse_console_price(price_el.get_text()) if price_el else None
            seeds[asin] = {"title": title[:140], "search_price": raw_p}
    except Exception:
        pass
    return seeds


def extract_twister_variants(html: str, soup: BeautifulSoup) -> list[str]:
    """Estrae SOLO le varianti ufficiali del selettore prodotto (Twister), ignorando caroselli e accessori."""
    variants = set()
    m = re.search(r'"dimensionValuesDisplayData"\s*:\s*(\{.*?\})\s*,', html, re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(1))
            for k in data.keys():
                if ASIN_RE.fullmatch(k):
                    variants.add(k)
        except Exception:
            pass

    twister_box = soup.select_one("#twister, #twister_feature_div, #twister-plus-inline-twister")
    if twister_box:
        for el in twister_box.select("[data-defaultasin], [data-asin]"):
            cand = (el.get("data-defaultasin") or el.get("data-asin") or "").strip()
            if ASIN_RE.fullmatch(cand):
                variants.add(cand)

    return list(variants)


def download_and_scan_keepa(asin: str, store_code: str, keepa_id: int) -> tuple[str | None, bool, bool]:
    """Ritorna (chart_path, keepa_amazon_active, has_valid_chart_data)."""
    if store_code not in VALID_STORES or not ASIN_RE.fullmatch(asin):
        return None, False, False

    url = (
        f"https://graph.keepa.com/pricehistory.png"
        f"?asin={asin}&domain={int(keepa_id)}&amazon=1&new=1&used=0&range=90"
    )
    rel_path = f"charts/{store_code}_{asin}.png"
    has_orange = False
    has_chart_data = False
    fresh = False

    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENTS[0]}, timeout=15)
        if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
            with open(rel_path, "wb") as f:
                f.write(r.content)
            fresh = True
    except Exception:
        pass

    if os.path.exists(rel_path):
        file_size = os.path.getsize(rel_path)
        has_chart_data = file_size > 6000
        try:
            with Image.open(rel_path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                x_start, x_end = max(0, w - 95), max(0, w - 45)
                orange_px = 0
                for x in range(x_start, x_end):
                    for y in range(25, h - 25):
                        rc, gc, bc = rgb.getpixel((x, y))
                        if rc > 220 and 110 <= gc <= 185 and bc < 90:
                            orange_px += 1
                has_orange = fresh and orange_px >= 8
        except Exception:
            pass
        return rel_path, has_orange, has_chart_data
    return None, False, False


def extract_price(soup: BeautifulSoup) -> float | None:
    box = soup.select_one("#corePriceDisplay_desktop_feature_div, #corePrice_feature_div")
    if not box:
        return None

    raw_val = None
    for sel in [
        ".priceToPay .a-offscreen",
        ".apexPriceToPay .a-offscreen",
        ".reinventPricePriceToPayMargin .a-offscreen",
    ]:
        for tag in box.select(sel):
            if tag.find_parent(class_="basisPrice") or tag.find_parent(class_="a-text-price"):
                continue
            val = parse_console_price(tag.get_text())
            if val is not None:
                raw_val = val
                break
        if raw_val is not None:
            break

    if raw_val is None:
        for tag in box.select(".a-price:not(.a-text-price) .a-offscreen"):
            parent_price = tag.find_parent(class_="a-price")
            if parent_price and parent_price.get("data-a-color") == "secondary":
                continue
            if tag.find_parent(class_="basisPrice"):
                continue
            val = parse_console_price(tag.get_text())
            if val is not None:
                raw_val = val
                break

    return raw_val


AMAZON_NAME_RE = re.compile(r"^amazon(\.(it|fr|de|es))?( eu( s\.? ?[aà] ?r\.? ?l\.?)?)?\.?$", re.IGNORECASE)
SOLD_BY_RE = re.compile(
    r"(?:venduto(?: e spedito)? da|vendu(?: et expédié)? par|expédié et vendu par|"
    r"verkauf(?: und versand)? durch|vendido(?: y enviado)? por|sold by)\s*:?\s*([^|.]{2,40})",
    re.IGNORECASE,
)


def detect_amazon_seller(soup: BeautifulSoup, html: str) -> tuple[bool, str, bool]:
    """Ritorna (sold_by_amazon, seller_text, is_geo_or_bot_blocked)."""
    is_us_geo = any(m in html.lower() for m in US_GEO_MARKERS)

    el = soup.select_one(
        "#sellerProfileTriggerId, "
        "[offer-display-feature-name='desktop-merchant-info'] .offer-display-feature-text-message"
    )
    name = el.get_text(" ", strip=True) if el else ""

    if not name:
        for box in soup.select("#merchant-info, #tabular-buybox"):
            m = SOLD_BY_RE.search(box.get_text(" ", strip=True))
            if m:
                name = m.group(1).strip()
                if name.lower().startswith("amazon"):
                    name = "Amazon"  # la frase può proseguire dopo il nome
                    if re.search(r"warehouse|resale|seconda mano|seconde main|segunda mano|gebraucht", box.get_text(), re.IGNORECASE):
                        name = "Amazon Warehouse (usato)"
                break

    if name:
        if AMAZON_NAME_RE.match(name):
            return True, "Venduto da Amazon", is_us_geo
        return False, f"Venditore: {name[:60]}", is_us_geo

    return False, "Venditore non rilevato", True


def classify_seller(soup: BeautifulSoup, sold_by_amazon: bool, seller_text: str) -> str:
    """"amazon", "fba" (venduto da altri, spedito da Amazon), "third" o "unknown"."""
    if sold_by_amazon:
        return "amazon"
    if not seller_text.startswith("Venditore:"):
        return "unknown"
    el = soup.select_one("[offer-display-feature-name='desktop-fulfiller-info'] .offer-display-feature-text-message")
    shipper = el.get_text(" ", strip=True) if el else ""
    if not shipper:
        box = soup.select_one("#merchant-info, #tabular-buybox")
        text = box.get_text(" ", strip=True) if box else ""
        if re.search(r"(spedito|expédié|versand|enviado|ships)\s+(da|par|durch|por|from)\s+amazon", text, re.IGNORECASE):
            return "fba"
        m = re.search(r"(?:spedizione da|spedito da|expédié par|versand durch|enviado por|ships from)\s*:?\s*(\S+)", text, re.IGNORECASE)
        shipper = m.group(1) if m else ""
    if not shipper:
        return "unknown"
    return "fba" if shipper.lower().startswith("amazon") else "third"


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("Telegram non configurato: mancano i secret.")
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"Telegram ha rifiutato il messaggio: HTTP {r.status_code}")
        return r.status_code == 200
    except requests.RequestException as exc:
        print(f"Invio Telegram fallito: {type(exc).__name__}")  # l'URL contiene il token
        return False


def deal_line(d: dict) -> str:
    head = "OFFERTA" if d["is_fully_valid"] else "DA VERIFICARE"
    notes = "".join(f"\n- {n}" for n in d["check_notes"])
    return f"{head}: {d['price']:.2f} EUR su Amazon {d['store']}\n{d['title']}{notes}\n{d['url']}"


def fetch_keepa_prices(asins: list, keepa_id: int) -> dict:
    """Prezzi attuali dall'API ufficiale Keepa (serve il secret KEEPA_API_KEY)."""
    key = os.environ.get("KEEPA_API_KEY", "").strip()
    if not key or not asins:
        return {}
    try:
        r = requests.get(
            "https://api.keepa.com/product",
            params={"key": key, "domain": keepa_id, "asin": ",".join(asins[:100]), "stats": 1},
            timeout=30,
        )
        r.raise_for_status()
        out = {}
        for p in r.json().get("products") or []:
            cur = (p.get("stats") or {}).get("current") or []
            vals = [cur[i] / 100 if len(cur) > i and cur[i] and cur[i] > 0 else None for i in (0, 1)]
            out[p.get("asin")] = {"amazon": vals[0], "new": vals[1]}
        return out
    except (requests.RequestException, ValueError) as exc:
        print(f"Keepa API non disponibile: {type(exc).__name__}")  # mai stampare l'URL: contiene la chiave
        return {}


def fetch_html_with_retry(sess: requests.Session, url: str) -> str | None:
    for target_url in [url]:
        try:
            r = sess.get(target_url, timeout=15)
            if (
                r.status_code == 200
                and "Type the characters you see" not in r.text
                and "api-services-support@amazon.com" not in r.text
            ):
                return r.text
        except Exception:
            pass
        time.sleep(1.0)
    return None


def inspect_product_page(
    sess: requests.Session,
    asin: str,
    domain: str,
    seed_title: str,
    search_price: float | None,
    rules: list[dict],
    known_osm: dict,
    known_bee: list,
) -> dict:
    url = f"https://www.{domain}/dp/{asin}"
    known_all = set(known_osm.keys()) | set(known_bee)
    initial_title = (
        known_osm.get(asin)
        if seed_title.startswith("Nintendo Switch 2 (B0") and asin in known_osm
        else seed_title
    )
    is_bundle, bundle_items = classify_bundle(initial_title, rules)
    res = {
        "url": url,
        "title": initial_title,
        "price": search_price,
        "price_verified": False,
        "condition": "unknown",
        "seller_type": "unknown",
        "blocked": False,
        "sold_by_amazon": False,
        "seller_text": "Prezzo da ricerca (vedi Keepa)" if search_price else "Anti-bot Amazon (vedi Keepa)",
        "is_geo_or_bot_blocked": True,
        "osm_status": detect_osm_status(asin, initial_title, known_osm, known_bee),
        "is_bundle": is_bundle,
        "bundle_items": bundle_items,
        "sibling_asins": [],
        "is_console": is_valid_console_title(initial_title, asin, known_all),
    }

    html = fetch_html_with_retry(sess, url)
    if not html:
        res["blocked"] = True
        return res

    soup = BeautifulSoup(html, "html.parser")
    res["sibling_asins"] = extract_twister_variants(html, soup)

    h1 = soup.select_one("#productTitle, #title")
    if h1:
        t = h1.get_text(" ", strip=True)
        if t:
            res["title"] = t[:140]

    if not is_valid_console_title(res["title"], asin, known_all):
        res["is_console"] = False
        return res

    res["is_bundle"], res["bundle_items"] = classify_bundle(res["title"], rules)
    res["condition"] = detect_condition(soup, res["title"])
    if res["condition"] == "used":
        res.update(price=None, seller_text="Solo usato/ricondizionato", is_geo_or_bot_blocked=False)
        return res
    live_price = extract_price(soup)
    if live_price is not None:
        res["price"] = live_price
        us_geo = any(m in html.lower() for m in US_GEO_MARKERS)
        res["price_verified"] = res["condition"] == "new" and is_italian_delivery(soup) and not us_geo

    res["sold_by_amazon"], res["seller_text"], res["is_geo_or_bot_blocked"] = detect_amazon_seller(soup, html)
    res["seller_type"] = classify_seller(soup, res["sold_by_amazon"], res["seller_text"])

    if res["osm_status"] == "UNKNOWN":
        res["osm_status"] = detect_osm_status(asin, soup.get_text(" ", strip=True), known_osm, known_bee)

    return res


# EMAIL DISATTIVATA: togliere i commenti per riattivarla
# def send_email_alert(deals: list[dict], target_price: float, updated_at: str) -> bool:
#     gmail_user = os.environ.get("GMAIL_USER", "").strip()
#     gmail_pass = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
#     alert_to = os.environ.get("ALERT_EMAIL", gmail_user).strip()
#     if not gmail_user or not gmail_pass or not alert_to:
#         print("Secret Gmail mancanti: email non inviata.")
#         return False

#     best = min(deals, key=lambda x: x["price"])
#     raw_subject = (
#         f"🔥 Switch 2 EU (OSM) Trovata: {best['price']:.2f} € su Amazon {best['store']} "
#         f"(Spedizione Torino)"
#     )
#     if not any(d["is_fully_valid"] for d in deals):
#         raw_subject = "DA VERIFICARE - " + raw_subject
#     subject = re.sub(r"[\r\n]+", " ", raw_subject)

#     rows = ""
#     for d in deals:
#         delta = d["price"] - target_price
#         safe_store = html_lib.escape(str(d["store"]))
#         safe_asin = html_lib.escape(str(d["asin"]))
#         safe_title = html_lib.escape(str(d["title"]))
#         safe_bundle = html_lib.escape(", ".join(d["bundle_items"]))
#         if not d["is_fully_valid"]:
#             safe_bundle += "<br><b>DA VERIFICARE: " + html_lib.escape("; ".join(d["check_notes"])) + "</b>"
#         safe_url = html_lib.escape(str(d["url"]), quote=True)
#         rows += f"""
#         <tr>
#           <td style="padding:10px;border-bottom:1px solid #e2e8f0;"><strong>Amazon {safe_store}</strong><br><small>{safe_asin}</small></td>
#           <td style="padding:10px;border-bottom:1px solid #e2e8f0;">{safe_title}<br><small style="color:#0284c7;">{safe_bundle}</small></td>
#           <td style="padding:10px;border-bottom:1px solid #e2e8f0;font-size:15px;font-weight:bold;color:#059669;">
#             {d['price']:.2f} €<br><small style="color:#475569;">({delta:+.2f} € vs target)</small>
#           </td>
#           <td style="padding:10px;border-bottom:1px solid #e2e8f0;">
#             <a href="{safe_url}" style="background:#0284c7;color:#fff;padding:7px 11px;border-radius:6px;text-decoration:none;font-weight:bold;display:inline-block;">Compra ↗</a>
#           </td>
#         </tr>
#         """

#     safe_updated = html_lib.escape(updated_at)
#     html_body = f"""
#     <div style="font-family:Arial,sans-serif;max-width:740px;margin:0 auto;color:#0f172a;">
#       <div style="background:#064e3b;color:#ecfdf5;padding:18px;border-radius:10px 10px 0 0;">
#         <h2 style="margin:0;">Offerta Switch 2 EU (OSM) intercettata</h2>
#         <p style="margin:6px 0 0 0;font-size:14px;">Controlla prezzo e venditore nel carrello prima di comprare • Target: {target_price:.2f} €</p>
#       </div>
#       <div style="border:1px solid #cbd5e1;border-top:none;padding:16px;border-radius:0 0 10px 10px;">
#         <table style="width:100%;border-collapse:collapse;font-size:14px;">
#           <thead>
#             <tr style="background:#f1f5f9;text-align:left;">
#               <th style="padding:8px;">Store</th>
#               <th style="padding:8px;">Articolo</th>
#               <th style="padding:8px;">Prezzo rilevato</th>
#               <th style="padding:8px;">Azione</th>
#             </tr>
#           </thead>
#           <tbody>{rows}</tbody>
#         </table>
#         <p style="font-size:12px;color:#64748b;margin-top:14px;">Scansione automatica del {safe_updated}. In allegato il grafico Keepa.</p>
#       </div>
#     </div>
#     """

#     msg = MIMEMultipart("related")
#     msg["Subject"] = subject
#     msg["From"] = gmail_user
#     msg["To"] = alert_to
#     msg.attach(MIMEText(html_body, "html", "utf-8"))

#     if best.get("chart_path") and os.path.exists(best["chart_path"]):
#         with open(best["chart_path"], "rb") as f:
#             img = MIMEImage(f.read())
#             img.add_header(
#                 "Content-Disposition",
#                 "attachment",
#                 filename=f"keepa_{best['store']}_{best['asin']}.png",
#             )
#             msg.attach(img)

#     tls_ctx = ssl.create_default_context()
#     with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
#         server.starttls(context=tls_ctx)
#         server.login(gmail_user, gmail_pass)
#         server.sendmail(gmail_user, [alert_to], msg.as_string())
#     return True


def main():
    cfg = load_json("config.json", {})
    target_price = float(cfg.get("target_price", 470.0))
    min_drop = float(cfg.get("min_alert_drop_eur", 2.0))
    max_per_store = int(cfg.get("max_products_per_store", 12))
    shipping_cfg = cfg.get("shipping", {})
    postal_code = str(shipping_cfg.get("postal_code", "10121"))
    city_label = str(shipping_cfg.get("city", "Torino"))
    italy_vat_rate = float(shipping_cfg.get("italy_vat_rate", 0.22))

    stores = cfg.get("stores", {})
    known_osm = cfg.get("known_osm_asins", {})
    known_bee = cfg.get("known_bee_asins", [])
    known_all = set(known_osm.keys()) | set(known_bee)
    rules = cfg.get("bundle_tag_rules", [])

    catalog = load_json("catalog.json", {})
    state = load_json("state.json", {"alerted_prices": {}, "alerts_log": []})

    state.setdefault("alerted_prices", {})
    state.setdefault("alerts_log", [])
    pending = []

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    items = []
    previous = {(x["store"], x["asin"]): x for x in load_json("data.json", {}).get("items", [])}

    previous_update = load_json("data.json", {}).get("updated_at", "")
    max_age_h = float(cfg.get("max_price_age_hours", 6))
    scan_stats = {}

    def as_stale(old):
        seen = old["checked_at"] if "checked_at" in old else previous_update
        try:
            age = datetime.now(timezone.utc) - datetime.strptime(seen, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
            expired = age.total_seconds() > max_age_h * 3600
        except ValueError:
            expired = True
        item = {**old, "checked_at": seen, "stale": True, "price_verified": False, "is_fully_valid": False, "needs_check": False}
        if expired:
            item.update(price=None, within_target=False)
        return item

    geo_confirmed_stores = []

    for code, s_info in stores.items():
        if code not in VALID_STORES:
            continue
        domain = s_info["domain"]
        keepa_id = int(s_info["keepa_id"])
        local_vat_rate = float(s_info.get("local_vat_rate", italy_vat_rate))
        catalog.setdefault(code, {})

        sess, geo_ok = create_italian_shipping_session(code, domain, postal_code)
        if geo_ok:
            geo_confirmed_stores.append(code)

        clean_cat = {}
        for k, v in catalog[code].items():
            if ASIN_RE.fullmatch(k) and is_valid_console_title(v, k, known_all):
                if v.startswith("Nintendo Switch 2 (B0") and k in known_osm:
                    clean_cat[k] = known_osm[k]
                else:
                    clean_cat[k] = v
        catalog[code] = clean_cat

        for fb_asin, fb_label in known_osm.items():
            catalog[code].setdefault(fb_asin, fb_label)

        seeds = search_store_seeds(sess, domain, known_all)
        search_prices = {}
        for asin, sdata in seeds.items():
            catalog[code][asin] = sdata["title"]
            if sdata.get("search_price") is not None:
                search_prices[asin] = sdata["search_price"]

        # prima i prodotti controllati meno di recente
        queue = deque(sorted(catalog[code], key=lambda a: previous.get((code, a), {}).get("checked_at", "")))
        blocked_in_a_row = 0
        blocked_total = 0
        visited = set()

        while queue and len(visited) < max_per_store and blocked_in_a_row < 3:
            asin = queue.popleft()
            if asin in visited or not ASIN_RE.fullmatch(asin):
                continue
            visited.add(asin)

            seed_title = catalog[code].get(asin, known_osm.get(asin, f"Nintendo Switch 2 ({asin})"))
            info = inspect_product_page(
                sess,
                asin,
                domain,
                seed_title,
                search_prices.get(asin),
                rules,
                known_osm,
                known_bee,
            )

            blocked_in_a_row = blocked_in_a_row + 1 if info["blocked"] else 0
            old = previous.get((code, asin))
            blocked_total += int(info["blocked"])
            if info["blocked"] and old and old.get("price") is not None:
                items.append(as_stale(old))
                time.sleep(random.uniform(4, 8))
                continue

            if not info["is_console"]:
                catalog[code].pop(asin, None)
                continue

            catalog[code][asin] = info["title"]

            for sib in info["sibling_asins"]:
                if sib not in visited and sib not in queue:
                    queue.append(sib)

            chart_path, keepa_in_stock, has_chart_data = download_and_scan_keepa(asin, code, keepa_id)

            sold_by_amz = info["sold_by_amazon"]
            seller_txt = info["seller_text"]

            price = info["price"]
            is_osm = info["osm_status"] == "OSM"
            item_target = float(cfg.get("target_price_bundle" if info["is_bundle"] else "target_price_console", target_price))
            within_target = (price is not None) and (price <= item_target)
            verified = info["price_verified"]
            is_fully_valid = is_osm and sold_by_amz and within_target and verified
            # Venditore ignoto (pagina bloccata) ma Keepa mostra Amazon: da controllare a mano
            maybe_amz = info["is_geo_or_bot_blocked"] and keepa_in_stock
            condition = info["condition"]
            needs_check = is_osm and within_target and not is_fully_valid and (sold_by_amz or maybe_amz)
            check_notes = []
            if needs_check and condition != "new":
                check_notes.append("condizione non verificata: controlla che sia nuovo")
            if needs_check and not verified:
                estimate = price * (1 + italy_vat_rate)
                check_notes.append(f"consegna in Italia non confermata (se il prezzo è senza IVA: circa {estimate:.2f} €)")
            if needs_check and not sold_by_amz:
                check_notes.append("venditore non letto, Amazon presente solo nel grafico Keepa")

            item = {
                "store": code,
                "asin": asin,
                "title": info["title"],
                "osm_status": info["osm_status"],
                "is_osm": is_osm,
                "is_bundle": info["is_bundle"],
                "bundle_items": info["bundle_items"],
                "price": price,
                "price_verified": verified,
                "condition": condition,
                "target": item_target,
                "seller_type": info["seller_type"],
                "stale": False,
                "checked_at": "" if info["blocked"] else now_str,
                "needs_check": needs_check,
                "check_notes": check_notes,
                "sold_by_amazon": sold_by_amz,
                "seller_text": seller_txt,
                "keepa_amazon_active": keepa_in_stock,
                "within_target": within_target,
                "is_fully_valid": is_fully_valid,
                "url": info["url"],
                "keepa_url": f"https://keepa.com/#!product/{keepa_id}-{asin}",
                "chart_path": chart_path if has_chart_data else None,
            }
            items.append(item)

            state_key = f"{code}_{asin}"
            if is_fully_valid or needs_check:
                key = state_key if is_fully_valid else f"{state_key}_check"
                prev = state["alerted_prices"].get(key)
                if prev is None or price <= prev - min_drop:
                    pending.append((key, item))
            elif price is not None and not within_target:
                state["alerted_prices"].pop(state_key, None)
                state["alerted_prices"].pop(f"{state_key}_check", None)

            time.sleep(random.uniform(4, 8))

        scan_stats[code] = {"checked": len(visited), "blocked": blocked_total}

        done = {x["asin"] for x in items if x["store"] == code}
        items += [as_stale(old) for (store, asin), old in previous.items() if store == code and asin not in done and asin in catalog[code]]
        keepa = fetch_keepa_prices([x["asin"] for x in items if x["store"] == code], keepa_id)
        for x in items:
            if x["store"] == code:
                x["keepa_prices"] = keepa.get(x["asin"])

    eligible = [x for x in items if x["is_osm"] and x["sold_by_amazon"] and x["price_verified"]]
    best_match = min(eligible, key=lambda x: x["price"]) if eligible else None

    # EMAIL DISATTIVATA: togliere i commenti per riattivarla
#     # Un'offerta è segnata come notificata solo dopo l'invio riuscito
#     try:
#         sent = bool(pending) and send_email_alert([d for _, d in pending], target_price, now_str)
#     except (smtplib.SMTPException, OSError) as exc:
#         print(f"Invio email fallito: {type(exc).__name__}")
#         sent = False
#     if sent:
#         for key, d in pending:
#             state["alerted_prices"][key] = d["price"]
#             state["alerts_log"].insert(
#                 0,
#                 {"date": now_str, "store": d["store"], "asin": d["asin"], "title": d["title"], "price": d["price"]},
#             )

    # Telegram: un'offerta è segnata come notificata solo dopo l'invio riuscito
    if pending and send_telegram("\n\n".join(deal_line(d) for _, d in pending[:8])):
        for key, d in pending[:8]:
            state["alerted_prices"][key] = d["price"]
            state["alerts_log"].insert(0, {"date": now_str, "store": d["store"], "asin": d["asin"], "title": d["title"], "price": d["price"]})
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        valid = sum(bool(x.get("is_fully_valid")) for x in items)
        send_telegram(f"Prova: bot collegato. Inserzioni: {len(items)}, offerte confermate: {valid}.")

    state["alerts_log"] = state["alerts_log"][:50]
    save_json("catalog.json", catalog)
    save_json("state.json", state)

    save_json(
        "data.json",
        {
            "updated_at": now_str,
            "shipping_destination": f"{city_label} ({postal_code}), IT",
            "geo_confirmed_stores": geo_confirmed_stores,
            "target_price": target_price,
            "scan_stats": scan_stats,
            "total_discovered": len(items),
            "best_match": best_match,
            "alerts_sent_count": len(state["alerts_log"]),
            "items": items,
        },
    )


if __name__ == "__main__":
    main()
