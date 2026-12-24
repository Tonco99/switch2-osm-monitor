import html as html_lib
import io
import json
import os
import random
import re
import subprocess
import time
from bs4 import BeautifulSoup
import requests

try:
    from curl_cffi import requests as http_client

    HAS_CURL_CFFI = True
except ImportError:
    http_client = requests
    HAS_CURL_CFFI = False

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:136.0) Gecko/20100101 Firefox/136.0",
]

DEFAULT_STORE_LANGS = {
    "IT": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
    "FR": "fr-FR,fr;q=0.9,it;q=0.8,en;q=0.7",
    "DE": "de-DE,de;q=0.9,it;q=0.8,en;q=0.7",
    "ES": "es-ES,es;q=0.9,it;q=0.8,en;q=0.7",
}

DEFAULT_EXCLUDE_WORDS = [
    "solo custodia",
    "custodia per",
    "cover per",
    "pellicola per",
    "vetro temperato",
    "screen protector",
    "carrying case",
    "travel case",
    "hard case",
    "schutzhülle",
    "codice download",
    "compatible with",
    "compatibile con",
    "version ksa",
    "version jp",
    "hong kong",
    "plaque",
    "coque",
    "façade",
    "accessoire",
    "remplacement",
    "autocollant",
    "carcasa",
    "funda",
    "faceplate",
    "decal",
    "sticker",
]

US_EXPORT_MARKERS = [
    "deliver to united states",
    "il tuo indirizzo di consegna: stati uniti",
    "livrer en états-unis",
    "lieferung nach vereinigte staaten",
    "enviar a estados unidos",
    "dispatching to united states",
]

NON_US_SHIPPABLE_MARKERS = [
    "cannot be dispatched to your selected delivery location",
    "non può essere spedito all'indirizzo di consegna selezionato",
]

VAT_EXCLUDED_MARKERS = (
    "iva esclusa",
    "esclusa iva",
    "senza iva",
    "hors tva",
    "hors taxes",
    "tva non comprise",
    "sans tva",
    "prix ht",
    "htva",
    "ohne mwst",
    "exkl. mwst",
    "ohne mehrwertsteuer",
    "zzgl. mwst",
    "sin iva",
    "iva no incluida",
    "más iva",
    "no incluye iva",
    "excluding vat",
    "vat excluded",
    "vat not included",
    "excl. vat",
    "import fees deposit",
    "deposito per i costi di importazione",
)

HT_MARKER_RE = re.compile(r"(?:\bht\b|\bh\.t\.)", re.IGNORECASE)

VAT_INCLUDED_MARKERS = (
    "iva inclusa",
    "inclusa iva",
    "tva incluse",
    "incluent la tva",
    "prix ttc",
    "inkl. mwst",
    "inklusive mehrwertsteuer",
    "iva incluido",
    "incluyen el iva",
    "including vat",
    "vat included",
    "incl. vat",
)

BOT_BLOCK_MARKERS = (
    "type the characters you see",
    "api-services-support@amazon.com",
    "inserisci i caratteri",
    "saisissez les caractères",
    "geben sie die zeichen ein",
    "introduzca los caracteres",
    "validatecaptcha",
    "opfcaptcha",
    "awswaf",
    "challenge.js",
    "gokuprops",
)

THROTTLE_STATUS_CODES = {202, 429, 503}

USED_TITLE_RE = re.compile(
    r"\b(usato|usata|ricondizionat\w*|renewed|refurbished|reconditionn\w*|d'occasion|"
    r"gebraucht\w*|generalüberholt\w*|reacondicionad\w*|segunda mano|seconda mano|seconde main)\b",
    re.IGNORECASE,
)

USED_SELLER_BUYBOX_RE = re.compile(
    r"\b(amazon\s+warehouse|amazon\s+resale|seconda\s+mano|seconde\s+main|segunda\s+mano|"
    r"renewed|refurbished|usato|usata|ricondizionat\w*|reconditionn\w*|d'occasion|"
    r"gebraucht\w*|generalüberholt\w*|reacondicionad\w*)\b",
    re.IGNORECASE,
)

DETAIL_SELECTORS = (
    "#productTitle, #feature-bullets, #detailBullets_feature_div, "
    "#productDetails_techSpec_section_1, #productDetails_techSpec_section_2, "
    "#productDetails_detailBullets_sections1, #prodDetails, "
    "#productDescription, #aplus_feature_div, #technicalSpecifications_feature_div"
)

OSM_MARKER_RE = re.compile(
    r"(?:\bosm\b|bee-001\s*\(-01\)|batteria\s+(?:sostituibile|rimovibile)|"
    r"batterie\s+rempla[cç]able|austauschbar\w*\s+akku|"
    r"bater[ií]a\s+(?:reemplazable|extra[ií]ble)|replaceable\s+battery)",
    re.IGNORECASE,
)

AMAZON_NAME_RE = re.compile(
    r"^amazon(\.(it|fr|de|es|co\.uk|nl|pl|se|be))?( eu( s\.? ?[aà] ?r\.? ?l\.?)?)?\.?$",
    re.IGNORECASE,
)

SOLD_BY_RE = re.compile(
    r"(?:venduto(?: e spedito)? da|venditore|vendu(?: et expédié)? par|expédié et vendu par|vendeur|"
    r"verkauf(?: und versand)? durch|verkäufer|vendido(?: y enviado)? por|vendedor|sold by|seller)\s*:?\s*([^|.]{2,40})",
    re.IGNORECASE,
)


def is_bot_blocked(html: str) -> bool:
    if not html:
        return False
    low = html.lower()
    return any(marker in low for marker in BOT_BLOCK_MARKERS)


def make_headers(
    domain: str,
    store_code: str = "IT",
    accept_language: str | None = None,
    referer: str | None = None,
) -> dict:
    lang = accept_language or DEFAULT_STORE_LANGS.get(store_code, DEFAULT_STORE_LANGS["IT"])
    headers = {
        "Accept-Language": lang,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Upgrade-Insecure-Requests": "1",
    }
    if referer:
        headers["Referer"] = referer
    if not HAS_CURL_CFFI:
        headers["User-Agent"] = random.choice(USER_AGENTS)
    return headers


def _generate_csm_hit() -> str:
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
    token = "".join(random.choice(chars) for _ in range(20))
    ts = int(time.time() * 1000)
    return f"tb:{token}+s-{token}|{ts}&t:{ts}&adb:adblk_no"


def _new_session():
    proxy = os.environ.get("AMAZON_PROXY_URL", "").strip()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    if HAS_CURL_CFFI:
        sess = http_client.Session(impersonate="chrome")
    else:
        sess = requests.Session()
    if proxies:
        sess.proxies.update(proxies)
    return sess


def _extract_glow_csrf(html_text: str) -> str | None:
    if not html_text:
        return None
    decoded = html_lib.unescape(html_text)
    csrf_match = re.search(
        r"""anti-csrftoken-a2z["']?\s*(?:value=|content=|:)\s*["']([^"']+)["']""",
        decoded,
    )
    return csrf_match.group(1) if csrf_match else None


def _fetch_glow_modal_csrf(sess, domain: str) -> str | None:
    modal_url = (
        f"https://www.{domain}/gp/glow/get-address-selections.html"
        "?deviceType=desktop&pageType=Gateway&storeContext=NoStoreName&actionSource=desktop-modal"
    )
    headers = {
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": f"https://www.{domain}/",
    }
    resp = sess.get(modal_url, headers=headers, timeout=12)
    if resp.status_code != 200 or is_bot_blocked(resp.text):
        return None
    return _extract_glow_csrf(resp.text)


def _post_glow_address(sess, domain: str, html_text: str, payload: dict) -> bool:
    token = _extract_glow_csrf(html_text) or _fetch_glow_modal_csrf(sess, domain)
    ajax_headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": f"https://www.{domain}",
        "Referer": f"https://www.{domain}/",
    }
    if token:
        ajax_headers["anti-csrftoken-a2z"] = token

    resp = sess.post(
        f"https://www.{domain}/portal-migration/hz/glow/address-change?actionSource=glow",
        data=payload,
        headers=ajax_headers,
        timeout=12,
    )
    if resp.status_code != 200:
        return False
    low_resp = resp.text.lower()
    return any(
        k in low_resp
        for k in (
            "italia",
            "italie",
            "italien",
            "italy",
            "20121",
            "milano",
            '"isvalidaddress":true',
            '"countrycode":"it"',
        )
    )


def create_italian_shipping_session(
    store_code: str, domain: str, accept_language: str | None = None
):
    """Configura una sessione HTTP con cookie di telemetria e destinazione di consegna in Italia."""
    sess = _new_session()
    sess.headers.update(make_headers(domain, store_code, accept_language))
    sess.cookies.set("i18n-prefs", "EUR", domain=f".{domain}")
    sess.cookies.set("csm-hit", _generate_csm_hit(), domain=f".{domain}")

    confirmed_italy = False
    domestic_it_payload = {
        "locationType": "LOCATION_INPUT",
        "zipCode": "20121",
        "storeContext": "generic",
        "deviceType": "web",
        "pageType": "Gateway",
        "actionSource": "glow",
    }
    country_payload = {
        "locationType": "COUNTRY",
        "district": "IT",
        "countryCode": "IT",
        "storeContext": "generic",
        "deviceType": "web",
        "pageType": "Gateway",
        "actionSource": "glow",
    }

    try:
        home = sess.get(f"https://www.{domain}/", timeout=15)
        if home.status_code in THROTTLE_STATUS_CODES or is_bot_blocked(home.text):
            return sess, False
        if home.status_code != 200:
            return sess, False

        home_soup = BeautifulSoup(home.text, "html.parser")
        if is_italian_delivery(home_soup):
            return sess, True

        time.sleep(random.uniform(1.0, 2.2))
        payload = domestic_it_payload if store_code.upper() == "IT" else country_payload
        confirmed_italy = _post_glow_address(sess, domain, home.text, payload)
    except Exception:
        pass

    return sess, confirmed_italy


def is_italian_delivery(soup: BeautifulSoup) -> bool:
    """True solo se la pagina dichiara una destinazione di consegna italiana."""
    el = soup.select_one("#glow-ingress-block, #nav-global-location-popover-link")
    if not el:
        return False
    text = el.get_text(" ", strip=True).lower()
    return any(m in text for m in ("italia", "italie", "italien", "italy", "20121", "milano"))


def is_us_vat_excluded(html: str) -> bool:
    """True se Amazon mostra listino export extra-UE senza IVA europea."""
    low = html.lower()
    if any(m in low for m in NON_US_SHIPPABLE_MARKERS):
        return False
    return any(m in low for m in US_EXPORT_MARKERS)


def has_explicit_vat_excluded(html_or_soup) -> bool:
    """True se il box prezzo dichiara esplicitamente IVA esclusa / Hors TVA / Import Fees Deposit."""
    if isinstance(html_or_soup, BeautifulSoup):
        nodes = html_or_soup.select(
            "#corePriceDisplay_desktop_feature_div, #corePrice_feature_div, #taxInclusiveMessage"
        )
        if not nodes:
            return False
        low = " ".join(n.get_text(" ", strip=True) for n in nodes).lower()
        return any(m in low for m in VAT_EXCLUDED_MARKERS) or bool(HT_MARKER_RE.search(low))
    if "<" in str(html_or_soup):
        return has_explicit_vat_excluded(BeautifulSoup(str(html_or_soup), "html.parser"))
    low = str(html_or_soup).lower()
    return any(m in low for m in VAT_EXCLUDED_MARKERS) or bool(HT_MARKER_RE.search(low))


def has_explicit_vat_included(html: str) -> bool:
    """True se la pagina dichiara esplicitamente che il prezzo include l'IVA."""
    low = html.lower()
    return any(m in low for m in VAT_INCLUDED_MARKERS)


def extract_product_details(soup: BeautifulSoup) -> str:
    """Estrae testo completo da titolo, bullet, tabelle tecniche, descrizione e contenuti A+."""
    return " ".join(e.get_text(" ", strip=True) for e in soup.select(DETAIL_SELECTORS))


def has_osm_battery_marker(soup: BeautifulSoup) -> bool:
    """True se le specifiche/descrizione/A+ contengono marcatori OSM o BEE-001 (-01)."""
    return bool(OSM_MARKER_RE.search(extract_product_details(soup)))


def detect_condition(soup: BeautifulSoup, title: str) -> str:
    """Ritorna 'new', 'used' o 'unknown' ispezionando titolo, venditore e buybox."""
    if USED_TITLE_RE.search(title):
        return "used"
    if soup.select_one("#usedOnlyBuybox"):
        return "used"
    for el in soup.select("#usedOnlyBuybox, #usedBuySection, #usedAccordionRow"):
        el.decompose()
    seller_buybox_nodes = soup.select(
        "#merchant-info, #tabular-buybox, #merchantInfoFeature_feature_div, "
        "#sellerProfileTriggerId, [offer-display-feature-name='desktop-merchant-info'], "
        "#buybox, #desktop_qualifiedBuyBox, #exports_desktop_qualifiedBuybox_tlc_feature_div, "
        "#corePrice_feature_div"
    )
    if seller_buybox_nodes:
        box_text = " ".join(n.get_text(" ", strip=True) for n in seller_buybox_nodes)
        if USED_SELLER_BUYBOX_RE.search(box_text):
            return "used"
    for el in soup.select("#usedOnlyBuybox, #usedBuySection, #usedAccordionRow"):
        el.decompose()
    if soup.select_one("#add-to-cart-button, #buy-now-button"):
        return "new"
    return "unknown"


def detect_amazon_seller(soup: BeautifulSoup, html: str) -> tuple[bool, str, bool]:
    """Ritorna (sold_by_amazon, seller_text, is_us_geo)."""
    is_us_geo = any(m in html.lower() for m in US_EXPORT_MARKERS)

    el = soup.select_one(
        "#sellerProfileTriggerId, "
        "[offer-display-feature-name='desktop-merchant-info'] .offer-display-feature-text-message"
    )
    name = el.get_text(" ", strip=True) if el else ""

    if not name:
        for box in soup.select("#merchant-info, #tabular-buybox, #merchantInfoFeature_feature_div"):
            box_text = box.get_text(" ", strip=True)
            m = SOLD_BY_RE.search(box_text)
            if m:
                name = m.group(1).strip()
                if name.lower().startswith("amazon"):
                    name = "Amazon"
                    if re.search(
                        r"warehouse|resale|seconda mano|seconde main|segunda mano|gebraucht",
                        box_text,
                        re.IGNORECASE,
                    ):
                        name = "Amazon Warehouse (usato)"
                break

    if name:
        if AMAZON_NAME_RE.match(name):
            return True, "Venduto da Amazon", is_us_geo
        return False, f"Venditore: {name[:60]}", is_us_geo

    return False, "Venditore non rilevato", True


def classify_seller(soup: BeautifulSoup, sold_by_amazon: bool, seller_text: str) -> str:
    """Ritorna 'amazon', 'fba' (venduto da altri, spedito da Amazon), 'third' o 'unknown'."""
    if sold_by_amazon:
        return "amazon"
    if not seller_text.startswith("Venditore:"):
        return "unknown"
    el = soup.select_one(
        "[offer-display-feature-name='desktop-fulfiller-info'] .offer-display-feature-text-message"
    )
    shipper = el.get_text(" ", strip=True) if el else ""
    if not shipper:
        box = soup.select_one("#merchant-info, #tabular-buybox, #merchantInfoFeature_feature_div")
        text = box.get_text(" ", strip=True) if box else ""
        if re.search(
            r"(spedito|expédié|versand|enviado|ships)\s+(da|par|durch|por|from)\s+amazon",
            text,
            re.IGNORECASE,
        ):
            return "fba"
        m = re.search(
            r"(?:spedizione da|spedito da|expédié par|versand durch|enviado por|ships from)\s*:?\s*(\S+)",
            text,
            re.IGNORECASE,
        )
        shipper = m.group(1) if m else ""
    if not shipper:
        return "unknown"
    return "fba" if shipper.lower().startswith("amazon") else "third"


def extract_fallback_price(soup: BeautifulSoup, html: str) -> float | None:
    """Estrazione di riserva quando il blocco prezzo principale non è renderizzato."""
    meta_price = soup.select_one("meta[itemprop='price'][content], [data-asin-price]")
    if meta_price:
        raw = meta_price.get("content") or meta_price.get("data-asin-price") or ""
        try:
            val = float(str(raw).replace(",", "."))
            if val > 0:
                return round(val, 2)
        except ValueError:
            pass

    for pat in (
        r'"priceAmount"\s*:\s*(\d+(?:\.\d{1,2})?)',
        r'"buyingPrice"\s*:\s*(\d+(?:\.\d{1,2})?)',
    ):
        m = re.search(pat, html)
        if m:
            try:
                val = float(m.group(1))
                if val > 0:
                    return round(val, 2)
            except ValueError:
                pass
    return None


def extract_buying_choices_price(soup: BeautifulSoup) -> float | None:
    """Estrae il prezzo dal box 'Tutte le opzioni di acquisto' quando la buybox principale è nascosta."""
    for sel in (
        "#buybox-see-all-buying-choices .a-price .a-offscreen",
        "#olpLinkWidget_feature_div .a-price .a-offscreen",
        "#aod-ingress-link .a-price .a-offscreen",
        "#exports_desktop_qualifiedBuybox_tlc_feature_div .a-price .a-offscreen",
    ):
        for el in soup.select(sel):
            digits = re.sub(r"[^\d,.]", "", el.get_text())
            m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
            if m:
                val = float(f"{re.sub(r'[.,]', '', m.group(1))}.{m.group(2)}")
                if val > 0:
                    return round(val, 2)
    return None


def parse_keepa_chart_png(png_bytes: bytes, min_val: float = 0.0, max_val: float = 0.0) -> float | None:
    """Estrae via OCR in RAM il prezzo attuale dal riquadro arancione Amazon di un grafico PNG Keepa."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    except Exception:
        return None
    w, h = img.size
    if w < 200 or h < 100:
        return None
    strip = img.crop((int(w * 0.78), 0, w, h))
    sw, sh = strip.size
    px = strip.load()
    orange_ys = []
    for y in range(sh):
        for x in range(sw):
            r, g, b = px[x, y]
            if r >= 200 and 100 <= g <= 190 and b <= 90:
                orange_ys.append(y)
                break
    if len(orange_ys) < 6:
        return None
    y0 = max(0, min(orange_ys) - 6)
    y1 = min(sh, max(orange_ys) + 7)
    badge = strip.crop((0, y0, sw, y1))
    bw, bh = badge.size
    mask = Image.new("L", (bw, bh), 255)
    bpx = badge.load()
    mpx = mask.load()
    for y in range(bh):
        for x in range(bw):
            r, g, b = bpx[x, y]
            if r < 110 and g < 110 and b < 110:
                mpx[x, y] = 0
    up = mask.resize((bw * 2, bh * 2), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    up.save(buf, format="PNG")
    try:
        proc = subprocess.run(
            [
                "tesseract",
                "stdin",
                "stdout",
                "--psm",
                "6",
                "-c",
                "tessedit_char_whitelist=0123456789.,€",
            ],
            input=buf.getvalue(),
            capture_output=True,
            timeout=8,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    raw_txt = proc.stdout.decode("utf-8", errors="ignore")
    for tok in re.findall(r"\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})?", raw_txt):
        if "." in tok or "," in tok:
            digits = re.sub(r"[^\d,.]", "", tok)
            m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
            if not m:
                continue
            val = float(f"{re.sub(r'[.,]', '', m.group(1))}.{m.group(2)}")
        else:
            val = float(tok)
        if val <= 0:
            continue
        if min_val > 0 and val < min_val:
            continue
        if max_val > 0 and val > max_val:
            continue
        return round(val, 2)
    return None


def fetch_keepa_chart_ocr(
    asin: str, store_code: str, min_val: float = 0.0, max_val: float = 0.0
) -> float | None:
    """Scarica in RAM il grafico Keepa (range=7, solo Amazon, 800x400) e legge via OCR il prezzo attuale."""
    try:
        r = requests.get(
            "https://graph.keepa.com/pricehistory.png",
            params={
                "asin": asin.upper(),
                "domain": store_code.lower(),
                "amazon": 1,
                "new": 0,
                "used": 0,
                "range": 7,
                "width": 800,
                "height": 400,
            },
            headers={"User-Agent": random.choice(USER_AGENTS)},
            timeout=12,
        )
        if r.status_code != 200 or not r.content:
            return None
        return parse_keepa_chart_png(r.content, min_val=min_val, max_val=max_val)
    except Exception:
        return None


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
        print(f"Keepa API non disponibile: {type(exc).__name__}")
        return {}


def fetch_html_with_retry(
    sess, url: str, retries: int = 2, referer: str | None = None
) -> str | None:
    """Scarica HTML gestendo 404 ('NOT_FOUND') senza retry e fermandosi subito su throttling WAF."""
    req_headers = {"Referer": referer} if referer else None
    for attempt in range(retries):
        try:
            r = sess.get(url, timeout=15, headers=req_headers) if req_headers else sess.get(url, timeout=15)
            if r.status_code == 404:
                return "NOT_FOUND"
            if r.status_code in THROTTLE_STATUS_CODES or is_bot_blocked(r.text):
                return None
            if r.status_code == 200:
                return r.text
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(2.0 * (attempt + 1))
    return None