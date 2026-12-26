import io
import logging
import os
import random
import re
import time
from urllib.parse import quote
from bs4 import BeautifulSoup
import requests

try:
    from curl_cffi import requests as curl_requests
except ImportError:
    curl_requests = None

logger = logging.getLogger(__name__)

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

BOT_MARKERS = (
    "awswaf.com",
    "validatecaptcha",
    "opfcaptcha",
    "automated access to amazon data",
    "api-services-support@amazon.com",
    "robot check",
    "sorry, we just need to make sure you're not a robot",
)

NOT_FOUND_MARKERS = (
    "sorry! we couldn't find that page",
    "dogsofamazon",
    "looking for something?",
    "spiace! non riusciamo a trovare questa pagina",
    "désolé ! nous ne pouvons pas trouver cette page",
    "entschuldigung! wir konnten diese seite nicht finden",
    "lo sentimos, no podemos encontrar esta página",
)

ITALY_MARKERS = ("italia", "italy", "italien", "italie")
NON_ITALY_MARKERS = (
    "united states",
    "deliver to usa",
    "deliver to u.s.",
    "stati uniti",
    "états-unis",
    "vereinigte staaten",
    "estados unidos",
)

VAT_EXCLUDED_MARKERS = (
    "iva esclusa",
    "esclusa iva",
    "escl. iva",
    "excl. vat",
    "excluding vat",
    "vat excluded",
    "hors tva",
    "prix ht",
    "zzgl. mwst",
    "ohne mwst",
    "sin iva",
)

USED_MARKERS = (
    "amazon warehouse",
    "amazon seconda mano",
    "seconda mano",
    "usato",
    "d'occasion",
    "occasion",
    "gebraucht",
    "segunda mano",
    "ricondizionato",
    "reconditionné",
    "generalüberholt",
    "reacondicionado",
    "renewed",
    "refurbished",
)

FBA_MARKERS = (
    "spedito da amazon",
    "fulfilled by amazon",
    "expédié par amazon",
    "versand durch amazon",
    "enviado por amazon",
)

SPONSORED_SELECTORS = (
    "#sp_detail",
    "#sp_detail2",
    "#sp_detail_thematic",
    "[data-cel-widget*='sp_detail']",
    "[id*='sponsored']",
    ".s-result-item",
    "#sims-consolidated-1_feature_div",
    "#sims-consolidated-2_feature_div",
    "#rhf",
)

SECONDARY_USED_SELECTORS = (
    "#usedAccordionRow",
    "#usedBuySection",
    "#secondaryUsedAndNew_feature_div",
    "#olp_feature_div",
    "#buybox-see-all-buying-choices",
    "#usedOnlyBuybox",
)


def new_telemetry() -> dict:
    return {
        "geo_ok": False,
        "home_status": None,
        "geo_status": None,
        "requests": 0,
        "ok_200": 0,
        "not_found": 0,
        "http_403": 0,
        "http_429": 0,
        "http_503": 0,
        "waf_blocks": 0,
        "net_errors": 0,
        "retries": 0,
        "last_error": None,
    }


def get_store_telemetry(sess) -> dict:
    tele = getattr(sess, "telemetry", None) if sess is not None else None
    return dict(tele) if isinstance(tele, dict) else {}


def _new_http_session():
    if curl_requests is not None:
        return curl_requests.Session(impersonate="chrome")
    logger.warning("curl_cffi non disponibile: uso fallback requests.Session")
    return requests.Session()


def is_bot_blocked(html: str) -> bool:
    if not html:
        return True
    low = html.lower()
    if any(m in low for m in BOT_MARKERS):
        return True
    return len(html) < 4000 and "#producttitle" not in low and "s-search-result" not in low


def _apply_proxy_url(url: str) -> str:
    proxy = os.environ.get("AMAZON_PROXY_URL", "").strip()
    if not proxy:
        return url
    if "{url}" in proxy:
        return proxy.replace("{url}", quote(url, safe=""))
    return f"{proxy.rstrip('/')}/{url}"


def fetch_html_with_retry(
    sess,
    url: str,
    referer: str | None = None,
    retries: int = 3,
) -> str | None:
    client = sess or _new_http_session()
    tele = getattr(sess, "telemetry", None) if sess is not None else None
    if not isinstance(tele, dict):
        tele = None
    target_url = _apply_proxy_url(url)
    for attempt in range(retries):
        if tele is not None:
            tele["requests"] = tele.get("requests", 0) + 1
            if attempt > 0:
                tele["retries"] = tele.get("retries", 0) + 1
        headers = {}
        if referer:
            headers["Referer"] = referer
        try:
            resp = client.get(target_url, headers=headers or None, timeout=22)
        except Exception as exc:
            if tele is not None:
                tele["net_errors"] = tele.get("net_errors", 0) + 1
                tele["last_error"] = type(exc).__name__
            if attempt < retries - 1:
                time.sleep(random.uniform(1.5, 3.0))
                continue
            return None

        if resp.status_code == 404:
            if tele is not None:
                tele["not_found"] = tele.get("not_found", 0) + 1
            return "NOT_FOUND"
        text = resp.text or ""
        low = text.lower()
        if any(m in low for m in NOT_FOUND_MARKERS) and "producttitle" not in low:
            if tele is not None:
                tele["not_found"] = tele.get("not_found", 0) + 1
            return "NOT_FOUND"
        if resp.status_code in (403, 429, 503):
            if tele is not None:
                key = f"http_{resp.status_code}"
                tele[key] = tele.get(key, 0) + 1
                tele["last_error"] = f"HTTP_{resp.status_code}"
            if attempt < retries - 1:
                time.sleep(random.uniform(2.0, 4.5) * (attempt + 1))
                continue
            return None
        if is_bot_blocked(text):
            if tele is not None:
                tele["waf_blocks"] = tele.get("waf_blocks", 0) + 1
                has_marker = any(m in low for m in BOT_MARKERS)
                tele["last_error"] = "WAF_BLOCK" if has_marker else "SHORT_HTML"
            if attempt < retries - 1:
                time.sleep(random.uniform(2.0, 4.5) * (attempt + 1))
                continue
            return None
        if resp.status_code == 200:
            if tele is not None:
                tele["ok_200"] = tele.get("ok_200", 0) + 1
            return text
        if tele is not None:
            tele["last_error"] = f"HTTP_{resp.status_code}"
    return None


def create_italian_shipping_session(
    store: str, domain: str, lang: str | None = None
) -> tuple[object, bool]:
    sess = _new_http_session()
    tele = new_telemetry()
    try:
        sess.telemetry = tele
    except Exception:
        pass
    accept_lang = lang or DEFAULT_STORE_LANGS.get(store.upper(), "it-IT,it;q=0.9,en;q=0.8")
    sess.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": accept_lang,
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
        }
    )

    tld_suffix = domain.split(".")[-1]
    cookie_domain = f".{domain}"
    sess.cookies.set("i18n-prefs", "EUR", domain=cookie_domain)
    sess.cookies.set(f"lc-acb{tld_suffix}", "it_IT" if store.upper() == "IT" else "en_GB", domain=cookie_domain)

    base_url = f"https://www.{domain}"
    ok = False
    try:
        r_home = sess.get(f"{base_url}/", timeout=18)
        tele["home_status"] = getattr(r_home, "status_code", None)
        csrf_match = re.search(
            r'anti-csrftoken-a2z["\']?\s*(?:value=|content=|:)\s*["\']([^"\']+)["\']',
            r_home.text or "",
            re.I,
        )
        ajax_headers = {
            "Referer": f"{base_url}/",
            "Origin": base_url,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        if csrf_match:
            ajax_headers["anti-csrftoken-a2z"] = csrf_match.group(1)

        if store.upper() == "IT":
            payload = {
                "locationType": "LOCATION_INPUT",
                "zipCode": "10121",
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
        r_geo = sess.post(
            f"{base_url}/gp/delivery/ajax/address-change.html",
            data=payload,
            headers=ajax_headers,
            timeout=15,
        )
        geo_code = getattr(r_geo, "status_code", None)
        tele["geo_status"] = geo_code
        ok = geo_code == 200
    except Exception as exc:
        ok = False
        tele["last_error"] = f"GEO_{type(exc).__name__}"

    tele["geo_ok"] = ok
    return sess, ok


def is_italian_delivery(soup: BeautifulSoup) -> bool:
    blocks = soup.select(
        "#glow-ingress-block, #contextualIngressPtLabel_deliveryShortLine, "
        "#deliveryBlockMessage, #mir-layout-DELIVERY_BLOCK"
    )
    if not blocks:
        return False
    txt = " ".join(b.get_text(" ", strip=True).lower() for b in blocks)
    if any(m in txt for m in NON_ITALY_MARKERS):
        return False
    return any(m in txt for m in ITALY_MARKERS)


def has_explicit_vat_excluded(soup: BeautifulSoup) -> bool:
    nodes = soup.select(
        "#corePriceDisplay_desktop_feature_div, #corePrice_feature_div, "
        "#taxInclusiveMessage, #vatMessage_feature_div, #price"
    )
    txt = " ".join(n.get_text(" ", strip=True).lower() for n in nodes)
    return any(m in txt for m in VAT_EXCLUDED_MARKERS)


def is_us_vat_excluded(html: str) -> bool:
    if not html:
        return False
    low = html.lower()
    return (
        '"countrycode":"us"' in low
        or '"marketplaceid":"atvpdkikx0der"' in low
        or any(m in low for m in NON_ITALY_MARKERS)
    )


def _parse_num(raw: str) -> float | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d,.]", "", str(raw))
    m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", cleaned)
    if not m:
        return None
    whole = re.sub(r"[.,]", "", m.group(1))
    val = float(f"{whole}.{m.group(2)}")
    return val if val > 0 else None


def extract_fallback_price(
    soup: BeautifulSoup, html: str, expected_asin: str | None = None
) -> float | None:
    clean_soup = BeautifulSoup(str(soup), "html.parser")
    for sel in SPONSORED_SELECTORS:
        for bad in clean_soup.select(sel):
            bad.decompose()

    for sel in (
        "#priceblock_ourprice",
        "#priceblock_dealprice",
        "#priceblock_saleprice",
        "#newBuyBoxPrice",
        "#price_inside_buybox",
    ):
        el = clean_soup.select_one(sel)
        if el:
            val = _parse_num(el.get_text())
            if val is not None:
                return val

    inp = clean_soup.select_one("input#attach-base-product-price, input#twister-plus-price-data-price")
    if inp and inp.get("value"):
        val = _parse_num(inp.get("value"))
        if val is not None:
            return val

    exp = expected_asin.upper() if expected_asin else None
    price_containers = clean_soup.select(
        "#corePriceDisplay_desktop_feature_div, #corePrice_feature_div, #apex_desktop"
    )
    search_targets = [(str(node), True) for node in price_containers]
    if exp:
        search_targets.append((str(clean_soup), False))

    for target_html, in_product_box in search_targets:
        for m in re.finditer(
            r"\{[^{}]{0,400}\"priceAmount\"\s*:\s*([0-9]+(?:\.[0-9]{1,2})?)[^{}]{0,400}\}",
            target_html,
        ):
            blob = m.group(0)
            asin_m = re.search(r'"asin"\s*:\s*"([A-Z0-9]{10})"', blob, re.I)
            if asin_m:
                if exp and asin_m.group(1).upper() != exp:
                    continue
            elif not in_product_box:
                continue
            try:
                val = float(m.group(1))
                if val > 0:
                    return val
            except ValueError:
                continue

    return None


def extract_buying_choices_price(soup: BeautifulSoup) -> float | None:
    for sel in (
        "#olp_feature_div .a-color-price",
        "#buybox-see-all-buying-choices .a-color-price",
        "#olpLinkWidget_feature_div .a-color-price",
    ):
        for el in soup.select(sel):
            val = _parse_num(el.get_text())
            if val is not None:
                return val
    return None


def extract_product_details(soup: BeautifulSoup) -> str:
    selectors = (
        "#productTitle",
        "#feature-bullets",
        "#productDetails_techSpec_section_1",
        "#productDetails_techSpec_section_2",
        "#productDetails_detailBullets_sections1",
        "#detailBullets_feature_div",
        "#productOverview_feature_div",
        "#aplus",
    )
    parts = []
    for sel in selectors:
        for el in soup.select(sel):
            txt = el.get_text(" ", strip=True)
            if txt:
                parts.append(txt)
    return " ".join(parts)


def detect_condition(soup: BeautifulSoup, title: str = "") -> str:
    clean_soup = BeautifulSoup(str(soup), "html.parser")
    for sel in SECONDARY_USED_SELECTORS:
        for bad in clean_soup.select(sel):
            bad.decompose()
    nodes = clean_soup.select(
        "#merchant-info, #tabular-buybox, #newAccordionRow, #buybox, #qualifiedBuybox"
    )
    blob = " ".join([title] + [n.get_text(" ", strip=True) for n in nodes]).lower()
    if any(m in blob for m in USED_MARKERS):
        return "used"
    if clean_soup.select_one("#add-to-cart-button, #buy-now-button, #newAccordionRow"):
        return "new"
    return "unknown"


def detect_amazon_seller(soup: BeautifulSoup, html: str = "") -> tuple[bool, str, str]:
    seller_name = ""
    fulfiller_name = ""

    tab_rows = soup.select("#tabular-buybox tr, #tabular-buybox .tabular-buybox-text")
    tab_text = " ".join(r.get_text(" ", strip=True) for r in tab_rows)

    s_el = soup.select_one("#sellerProfileTriggerId")
    if s_el:
        seller_name = s_el.get_text(strip=True)

    m_el = soup.select_one("#merchant-info")
    m_text = m_el.get_text(" ", strip=True) if m_el else ""

    f_el = soup.select_one("#fulfillerInfoFeature_feature_div")
    if f_el:
        fulfiller_name = f_el.get_text(" ", strip=True)

    combined = f"{tab_text} {m_text} {seller_name}".lower()
    if not seller_name and "amazon" in combined and "warehouse" not in combined:
        seller_name = "Amazon"

    is_amazon = False
    if seller_name.lower().startswith("amazon") and "warehouse" not in seller_name.lower():
        is_amazon = True
    elif re.search(
        r"(?:venduto e spedito da|sold by|vendu par|verkauf durch|vendido por)\s*:?\s*amazon(?:\.[a-z]{2})?\b",
        combined,
    ):
        is_amazon = True

    return is_amazon, seller_name, fulfiller_name


def classify_seller(soup: BeautifulSoup, amazon: bool, seller: str = "") -> str:
    if amazon:
        return "amazon"
    blob = " ".join(
        el.get_text(" ", strip=True).lower()
        for el in soup.select("#tabular-buybox, #merchant-info, #fulfillerInfoFeature_feature_div")
    )
    if any(m in blob for m in FBA_MARKERS):
        return "fba"
    if seller or soup.select_one("#sellerProfileTriggerId"):
        return "third"
    return "unknown"


def fetch_keepa_prices(asins: list[str], keepa_id: int = 8) -> dict[str, dict]:
    api_key = os.environ.get("KEEPA_API_KEY", "").strip()
    clean_asins = list(dict.fromkeys(a.upper() for a in asins if a))
    if not api_key or not clean_asins:
        return {}
    out: dict[str, dict] = {}
    try:
        resp = requests.get(
            "https://api.keepa.com/product",
            params={
                "key": api_key,
                "domain": keepa_id,
                "asin": ",".join(clean_asins[:20]),
                "stats": 1,
            },
            timeout=15,
        )
        if resp.status_code != 200:
            return {}
        for prod in resp.json().get("products") or []:
            asin = (prod.get("asin") or "").upper()
            cur = ((prod.get("stats") or {}).get("current") or [])
            if asin and len(cur) > 0 and isinstance(cur[0], int) and cur[0] > 0:
                out[asin] = {"amazon": round(cur[0] / 100.0, 2)}
    except (requests.RequestException, ValueError):
        return {}
    return out


def fetch_keepa_chart_ocr(
    asin: str, store: str, min_val: float = 0.0, max_val: float = 5000.0
) -> float | None:
    domain_map = {"IT": "it", "FR": "fr", "DE": "de", "ES": "es"}
    dom = domain_map.get(store.upper())
    if not dom or not asin:
        return None
    try:
        from PIL import Image
        import pytesseract
    except ImportError as exc:
        logger.warning("Keepa OCR disabilitato (dipendenze mancanti): %s", exc)
        return None

    url = (
        f"https://graph.keepa.com/pricehistory.png"
        f"?asin={asin.upper()}&domain={dom}&amazon=1&new=1&used=0&salesrank=0&range=30"
    )
    try:
        resp = requests.get(url, timeout=15)
        if resp.status_code != 200 or not resp.content:
            logger.warning(
                "Keepa OCR HTTP %s per %s (%s)", resp.status_code, asin.upper(), store.upper()
            )
            return None
        img = Image.open(io.BytesIO(resp.content))
        w, h = img.size
        crops = [
            img.crop((int(w * 0.76), 0, w, int(h * 0.85))),
            img.crop((int(w * 0.55), int(h * 0.72), w, h)),
        ]
        candidates = []
        for idx, crop in enumerate(crops):
            text = pytesseract.image_to_string(crop, config="--psm 6")
            pattern = (
                r"(?:€\s*)?(\d{1,4}[.,]\d{2})(?:\s*€)?"
                if idx == 0
                else r"€\s*(\d{1,4}(?:[.,]\d{2})?)|(\d{1,4}[.,]\d{2})\s*€"
            )
            for m in re.finditer(pattern, text):
                raw = next((g for g in m.groups() if g), None)
                if not raw:
                    continue
                val = _parse_num(raw if ("," in raw or "." in raw) else f"{raw}.00")
                if val is not None and min_val <= val <= max_val:
                    candidates.append(val)
            if candidates:
                return candidates[0]
        return None
    except Exception as exc:
        logger.warning(
            "Keepa OCR errore su %s (%s): %s", asin.upper(), store.upper(), exc
        )
        return None