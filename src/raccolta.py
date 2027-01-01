from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
import logging
import os
import random
import re
import time
from typing import Callable
import unicodedata
from urllib.parse import quote, quote_plus, urlsplit
from bs4 import BeautifulSoup
import requests

try:
    from curl_cffi import requests as curl_requests
except ImportError:
    curl_requests = None

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

try:
    import pytesseract
except ImportError:
    pytesseract = None

logger = logging.getLogger(__name__)

FMT = "%Y-%m-%d %H:%M UTC"

ESITO_PRICED = "priced"
ESITO_NO_OFFER = "no_offer"
ESITO_NOT_FOUND = "not_found"
ESITO_FILTERED = "filtered"
ESITO_BLOCKED = "blocked"
ESITO_NET_ERROR = "net_error"

PROXY_ENABLED = True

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

ITALY_MARKERS = ("italia", "italy", "italien", "italie", "20100", "milano")
NON_ITALY_MARKERS = (
    "united states",
    "deliver to usa",
    "deliver to u.s.",
    "stati uniti",
    "états-unis",
    "vereinigte staaten",
    "estados unidos",
)

VAT_CONTAINER_SELECTORS = (
    "#corePriceDisplay_desktop_feature_div",
    "#corePrice_feature_div",
    "#apex_desktop",
    "#buybox",
    "#taxInclusiveMessage",
    "#vatMessage_feature_div",
)

VAT_INCLUDED_SELECTORS = (
    "#corePriceDisplay_desktop_feature_div",
    "#corePrice_feature_div",
    "#taxInclusiveMessage",
    "#vatMessage_feature_div",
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

VAT_INCLUDED_MARKERS = (
    "includono l'iva",
    "includono l’iva",
    "iva inclusa",
    "iva incl.",
    "comprensivi di iva",
    "include vat",
    "including vat",
    "vat included",
    "incluent la tva",
    "tva incluse",
    "tva comprise",
    "prix ttc",
    "inkl. mwst",
    "inklusive mwst",
    "inkl. ust",
    "inklusive ust",
    "incluyen el iva",
    "iva incluido",
)

USED_MARKERS = (
    "amazon warehouse",
    "amazon seconda mano",
    "amazon resale",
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

AMAZON_SELLER_ALLOWLIST = frozenset(
    {
        "amazon",
        "amazon.it",
        "amazon.fr",
        "amazon.de",
        "amazon.es",
        "amazon eu s.a.r.l.",
        "amazon eu s.à r.l.",
        "amazon media eu s.à r.l.",
    }
)

SELLER_ROW_LABELS = (
    "venduto da",
    "sold by",
    "vendu par",
    "verkauf durch",
    "vendido por",
)

SOLD_BY_AMAZON_RE = re.compile(
    r"(?:venduto e spedito da|venduto da|sold by|vendu par|verkauf durch|vendido por)\s*:?\s*"
    r"(amazon(?:\.(?:it|fr|de|es)| eu s\.[aà] r\.l\.| media eu s\.[aà] r\.l\.)?)\b",
    re.I,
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

SELLERS = {
    "amazon": ("amazon",),
    "fba": ("amazon", "fba"),
    "tutti": ("amazon", "fba", "third", "unknown"),
}

GENERIC_BUNDLE_RE = re.compile(r"(?:^|\s)\+(?:\s|$)|\bbundle\b|\bpack\b|\bset\b", re.I)
EDITION_WORD_RE = re.compile(r"\b(?:edizion[ei]|[eé]dition|edici[oó]n)\b", re.I)
ASIN_RE = re.compile(r"^(?:B0[A-Z0-9]{8}|\d{9}[0-9X])$")


@dataclass(frozen=True)
class FetchResult:
    status: str  # "ok" | "not_found" | "blocked" | "net_error"
    html: str | None = None
    reason: str | None = None
    proxy_calls: int = 0
    via_proxy: bool = False


@dataclass(frozen=True)
class EsitoCheck:
    kind: str  # "priced" | "no_offer" | "not_found" | "filtered" | "blocked" | "net_error"
    reason: str | None = None
    item: dict | None = None
    variant_asins: list[str] = field(default_factory=list)
    proxy_calls: int = 0
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True)
class EsitoSearch:
    kind: str  # "ok" | "not_found" | "blocked" | "net_error"
    asins: list[str]
    reason: str | None = None
    proxy_calls: int = 0


def set_proxy_enabled(enabled: bool) -> bool:
    """Abilita o disabilita a runtime l'uso di AMAZON_PROXY_URL (0 chiamate proxy se False)."""
    global PROXY_ENABLED
    PROXY_ENABLED = bool(enabled)
    return PROXY_ENABLED


def is_proxy_configured() -> bool:
    return bool(PROXY_ENABLED and os.environ.get("AMAZON_PROXY_URL", "").strip().strip("\"'"))


def canonical_url(domain_or_store: str, asin: str) -> str:
    sinfo = DEFAULT_STORES.get(domain_or_store.upper())
    domain = sinfo["domain"] if sinfo else domain_or_store
    return f"https://www.{domain}/dp/{asin.upper()}"


def product_filters(p: dict) -> dict:
    base = {
        "venditore": "tutti",
        "formato": "tutti",
        "condizione": "nuovo",
        "verificati": "off",
    }
    return {**base, **p.get("filters", {})}


def new_telemetry() -> dict:
    return {
        "geo_ok": False,
        "home_status": None,
        "geo_status": None,
        "requests": 0,
        "proxy_requests": 0,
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


def _apply_proxy_url(url: str, use_proxy: bool = True) -> str:
    """Instrada tramite proxy solo se abilitato, esplicitamente richiesto e su /dp/ o /s di amazon.it."""
    if not use_proxy or not PROXY_ENABLED:
        return url
    proxy = os.environ.get("AMAZON_PROXY_URL", "").strip().strip("\"'")
    if not proxy:
        return url
    parts = urlsplit(url)
    if parts.hostname not in ("amazon.it", "www.amazon.it"):
        return url
    if not (parts.path.startswith("/dp/") or parts.path == "/s"):
        return url
    if "{url}" in proxy:
        return proxy.replace("{url}", quote(url, safe=""))
    return f"{proxy.rstrip('/')}/{url}"


def fetch_page(
    sess,
    url: str,
    referer: str | None = None,
    retries: int = 3,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> FetchResult:
    """Scarica una pagina Amazon distinguendo 404, blocchi anti-bot, errori di rete e budget proxy atomico."""
    client = sess or _new_http_session()
    tele = getattr(sess, "telemetry", None) if sess is not None else None
    if not isinstance(tele, dict):
        tele = None
    target_url = _apply_proxy_url(url, use_proxy=use_proxy)
    via_proxy = target_url != url
    max_attempts = min(retries, 2) if via_proxy else retries
    timeout = 45 if via_proxy else 22
    last_status = ESITO_NET_ERROR
    last_reason = "unknown"
    proxy_calls = 0

    for attempt in range(max_attempts):
        if via_proxy:
            if on_proxy_attempt is not None and not on_proxy_attempt():
                return FetchResult(
                    status=ESITO_BLOCKED,
                    reason="proxy_budget_exceeded",
                    proxy_calls=proxy_calls,
                    via_proxy=False,
                )
            proxy_calls += 1
        if tele is not None:
            tele["requests"] = tele.get("requests", 0) + 1
            if via_proxy:
                tele["proxy_requests"] = tele.get("proxy_requests", 0) + 1
            if attempt > 0:
                tele["retries"] = tele.get("retries", 0) + 1
        headers = {}
        if referer:
            headers["Referer"] = referer
        try:
            resp = client.get(target_url, headers=headers or None, timeout=timeout)
        except Exception as exc:
            err_name = type(exc).__name__
            if tele is not None:
                tele["net_errors"] = tele.get("net_errors", 0) + 1
                tele["last_error"] = err_name
            last_status = ESITO_NET_ERROR
            last_reason = err_name
            if attempt < max_attempts - 1:
                time.sleep(random.uniform(1.5, 3.0))
                continue
            return FetchResult(
                status=ESITO_NET_ERROR,
                reason=err_name,
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        if resp.status_code == 404:
            if tele is not None:
                tele["not_found"] = tele.get("not_found", 0) + 1
            return FetchResult(
                status=ESITO_NOT_FOUND,
                reason="http_404",
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        text = resp.text or ""
        low = text.lower()
        if any(m in low for m in NOT_FOUND_MARKERS) and "producttitle" not in low:
            if tele is not None:
                tele["not_found"] = tele.get("not_found", 0) + 1
            return FetchResult(
                status=ESITO_NOT_FOUND,
                reason="not_found_marker",
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        if resp.status_code in (403, 429, 503):
            reason = f"http_{resp.status_code}"
            if tele is not None:
                key = f"http_{resp.status_code}"
                tele[key] = tele.get(key, 0) + 1
                tele["last_error"] = f"HTTP_{resp.status_code}"
            last_status = ESITO_BLOCKED
            last_reason = reason
            if not via_proxy and attempt < max_attempts - 1:
                time.sleep(random.uniform(2.0, 4.5) * (attempt + 1))
                continue
            return FetchResult(
                status=ESITO_BLOCKED,
                reason=reason,
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        if is_bot_blocked(text):
            has_marker = any(m in low for m in BOT_MARKERS)
            reason = "waf_block" if has_marker else "short_html"
            if tele is not None:
                tele["waf_blocks"] = tele.get("waf_blocks", 0) + 1
                tele["last_error"] = "WAF_BLOCK" if has_marker else "SHORT_HTML"
            last_status = ESITO_BLOCKED
            last_reason = reason
            if not via_proxy and attempt < max_attempts - 1:
                time.sleep(random.uniform(2.0, 4.5) * (attempt + 1))
                continue
            return FetchResult(
                status=ESITO_BLOCKED,
                reason=reason,
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        if resp.status_code == 200:
            if tele is not None:
                tele["ok_200"] = tele.get("ok_200", 0) + 1
            return FetchResult(
                status="ok",
                html=text,
                proxy_calls=proxy_calls,
                via_proxy=via_proxy,
            )

        reason = f"http_{resp.status_code}"
        if tele is not None:
            tele["last_error"] = f"HTTP_{resp.status_code}"
        last_status = ESITO_NET_ERROR
        last_reason = reason

    return FetchResult(
        status=last_status,
        reason=last_reason,
        proxy_calls=proxy_calls,
        via_proxy=via_proxy,
    )


def fetch_html_with_retry(
    sess,
    url: str,
    referer: str | None = None,
    retries: int = 3,
    use_proxy: bool = False,
) -> str | None:
    res = fetch_page(sess, url, referer=referer, retries=retries, use_proxy=use_proxy)
    if res.status == "ok":
        return res.html
    if res.status == ESITO_NOT_FOUND:
        return "NOT_FOUND"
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
    st = store.upper()
    accept_lang = lang or DEFAULT_STORE_LANGS.get(st, "it-IT,it;q=0.9,en;q=0.8")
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
    sess.cookies.set(
        f"lc-acb{tld_suffix}",
        "it_IT" if st == "IT" else "en_GB",
        domain=cookie_domain,
    )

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

        if st == "IT":
            payload = {
                "locationType": "LOCATION_INPUT",
                "zipCode": "20100",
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
        geo_body = (getattr(r_geo, "text", None) or "").lower()
        rejected = '"isvalidaddress":false' in geo_body.replace(" ", "") or "invalidzipcode" in geo_body
        ok = geo_code == 200 and not rejected
    except Exception as exc:
        ok = False
        tele["last_error"] = f"GEO_{type(exc).__name__}"

    tele["geo_ok"] = ok
    return sess, ok


def extract_delivery_geo_text(soup: BeautifulSoup) -> str:
    primary = soup.select("#glow-ingress-block, #contextualIngressPtLabel_deliveryShortLine")
    blocks = primary or soup.select("#deliveryBlockMessage, #mir-layout-DELIVERY_BLOCK")
    if not blocks:
        return ""
    return " ".join(b.get_text(" ", strip=True) for b in blocks).strip()


def is_italian_delivery(soup: BeautifulSoup) -> bool:
    txt = extract_delivery_geo_text(soup).lower()
    if not txt:
        return False
    if any(m in txt for m in NON_ITALY_MARKERS):
        return False
    return any(m in txt for m in ITALY_MARKERS)


def has_explicit_vat_excluded(soup: BeautifulSoup) -> bool:
    nodes = soup.select(", ".join(VAT_CONTAINER_SELECTORS))
    txt = " ".join(n.get_text(" ", strip=True).lower() for n in nodes)
    return any(m in txt for m in VAT_EXCLUDED_MARKERS)


def has_explicit_vat_included(soup: BeautifulSoup) -> bool:
    nodes = soup.select(", ".join(VAT_INCLUDED_SELECTORS))
    txt = " ".join(n.get_text(" ", strip=True).lower() for n in nodes)
    return any(m in txt for m in VAT_INCLUDED_MARKERS)


def is_us_vat_excluded(html: str) -> bool:
    if not html:
        return False
    low = html.lower()
    return bool(
        re.search(r'"countrycode"\s*:\s*"us"', low)
        or re.search(r'"marketplaceid"\s*:\s*"atvpdkikx0der"', low)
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


def parse_price_text(text: str) -> float | None:
    if not text:
        return None
    digits = re.sub(r"[^\d,.]", "", text)
    m = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{2})", digits)
    if not m:
        return None
    whole = re.sub(r"[.,]", "", m.group(1))
    return float(f"{whole}.{m.group(2)}")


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

    inp = clean_soup.select_one(
        "input#attach-base-product-price, input#twister-plus-price-data-price"
    )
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


def price_of(soup: BeautifulSoup, html: str = "", asin: str | None = None) -> float | None:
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
    fb = extract_fallback_price(soup, html, expected_asin=asin) if html else None
    if fb is not None:
        return fb
    return extract_buying_choices_price(soup)


def is_foreign_delivery(soup: BeautifulSoup, html: str = "") -> bool:
    txt = extract_delivery_geo_text(soup).lower()
    return any(m in txt for m in NON_ITALY_MARKERS)


def _looks_like_gross_retail_price(price: float) -> bool:
    cents = round((price % 1) * 100)
    return cents in (0, 99, 95, 90)


def _evaluate_vat(
    soup: BeautifulSoup,
    html: str,
    price: float | None,
    store_vat: float = 1.22,
    domestic: bool = False,
    store: str = "",
) -> tuple[float | None, str, float | None, str]:
    """Determina prezzo lordo, stato, prezzo netto e segnale diagnostico IVA in base alla consegna."""
    if price is None:
        return None, "unavailable", None, "none"
    if has_explicit_vat_excluded(soup):
        return round(price * store_vat, 2), "confirmed", price, "explicit_excluded"
    foreign_geo = is_foreign_delivery(soup, html) or is_us_vat_excluded(html)
    if has_explicit_vat_included(soup):
        if foreign_geo and store.upper() == "ES" and not _looks_like_gross_retail_price(price):
            return round(price * store_vat, 2), "confirmed", price, "foreign_or_us_geo"
        return price, "confirmed", None, "explicit_included"
    if foreign_geo:
        return round(price * store_vat, 2), "confirmed", price, "foreign_or_us_geo"
    if domestic or is_italian_delivery(soup):
        return price, "confirmed", None, "domestic_or_it_geo"
    return round(price * store_vat, 2), "confirmed", price, "unverified_geo_net"


def price_with_status(
    soup: BeautifulSoup,
    html: str,
    price: float | None,
    store_vat: float = 1.22,
    domestic: bool = False,
    is_amazon: bool = False,
):
    """Restituisce (prezzo lordo, stato, netto) senza euristiche basate sul venditore."""
    gross, status, net, _ = _evaluate_vat(
        soup, html, price, store_vat=store_vat, domestic=domestic
    )
    return gross, status, net


def extract_twister_asins(
    html: str,
    current_asin: str | None = None,
    soup: BeautifulSoup | None = None,
    max_variants: int = 12,
) -> list[str]:
    """Estrae a costo zero gli ASIN delle varianti (twister) dal JSON interno della pagina /dp/."""
    if not html:
        return []
    cur = current_asin.upper() if current_asin else ""
    found: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        code = candidate.strip().upper()
        if not code or code == cur or code in seen:
            return
        if ASIN_RE.match(code):
            seen.add(code)
            found.append(code)

    for pattern in (
        r'"dimensionValuesDisplayData"\s*:\s*\{([^}]+)\}',
        r'"asinToDimensionIndexMap"\s*:\s*\{([^}]+)\}',
        r'"asinVariationValues"\s*:\s*\{(.+?)\}\s*,\s*"[a-zA-Z0-9_]+"',
    ):
        for m in re.finditer(pattern, html, re.S):
            for asin_m in re.finditer(r'"([A-Z0-9]{10})"\s*:', m.group(1), re.I):
                _add(asin_m.group(1))
                if len(found) >= max_variants:
                    return found

    parsed = soup or BeautifulSoup(html, "html.parser")
    for el in parsed.select(
        "#twister [data-defaultasin], #twister_feature_div [data-defaultasin], "
        "#twisterPlusWWDesktop [data-defaultasin], #twister [data-dp-url], #twister_feature_div [data-dp-url]"
    ):
        raw_asin = el.get("data-defaultasin") or ""
        if raw_asin:
            _add(raw_asin)
        dp_url = el.get("data-dp-url") or ""
        m_dp = re.search(r"/dp/([A-Z0-9]{10})", dp_url, re.I)
        if m_dp:
            _add(m_dp.group(1))
        if len(found) >= max_variants:
            break

    return found[:max_variants]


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


def _extract_dedicated_seller_name(soup: BeautifulSoup) -> str:
    """Estrae il nome del venditore dai selettori dedicati prima di qualsiasi fallback testo libero."""
    for sel in (
        "#sellerProfileTriggerId",
        "[offer-display-feature-name='desktop-merchant-info'] .offer-display-feature-text-message",
    ):
        el = soup.select_one(sel)
        if el:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt:
                return txt

    for row in soup.select("#tabular-buybox tr, #tabular-buybox .tabular-buybox-container"):
        cells = row.select("td, .tabular-buybox-label, .tabular-buybox-text")
        if len(cells) >= 2:
            lbl = cells[0].get_text(" ", strip=True).lower()
            if any(k in lbl for k in SELLER_ROW_LABELS):
                val = " ".join(cells[1].get_text(" ", strip=True).split())
                if val:
                    return val

    for sel in ("#merchant-info", "#merchantInfoFeature_feature_div"):
        box = soup.select_one(sel)
        if not box:
            continue
        link = box.select_one("a")
        if link:
            txt = " ".join(link.get_text(" ", strip=True).split())
            if txt:
                return txt
        raw_txt = " ".join(box.get_text(" ", strip=True).split())
        m = re.search(
            r"(?:venduto e spedito da|venduto da|sold by|vendu par|verkauf durch|vendido por)\s*:?\s*([^.;|]+)",
            raw_txt,
            re.I,
        )
        if m:
            candidate = m.group(1).strip()
            candidate = re.split(r"\s+(?:e spedito da|and fulfilled by|et expédié par|und versandt durch|y enviado por)\b", candidate, maxsplit=1, flags=re.I)[0].strip()
            if candidate:
                return candidate

    return ""


def detect_condition(soup: BeautifulSoup, title: str = "", seller_name: str = "") -> str:
    clean_soup = BeautifulSoup(str(soup), "html.parser")
    for sel in SECONDARY_USED_SELECTORS:
        for bad in clean_soup.select(sel):
            bad.decompose()
    nodes = clean_soup.select(
        "#merchant-info, #merchantInfoFeature_feature_div, #tabular-buybox, "
        "#newAccordionRow, #buybox, #qualifiedBuybox"
    )
    blob = " ".join([title, seller_name] + [n.get_text(" ", strip=True) for n in nodes]).lower()
    if any(m in blob for m in USED_MARKERS):
        return "used"
    if clean_soup.select_one("#add-to-cart-button, #buy-now-button, #newAccordionRow"):
        return "new"
    return "unknown"


def detect_amazon_seller(soup: BeautifulSoup, html: str = "") -> tuple[bool, str, str]:
    seller_name = _extract_dedicated_seller_name(soup)
    fulfiller_name = ""

    f_el = soup.select_one("#fulfillerInfoFeature_feature_div")
    if f_el:
        fulfiller_name = " ".join(f_el.get_text(" ", strip=True).split())

    # Precedenza assoluta al nodo venditore dedicato quando presente
    if seller_name:
        norm_seller = " ".join(seller_name.lower().split())
        is_amazon = norm_seller in AMAZON_SELLER_ALLOWLIST
        return is_amazon, seller_name, fulfiller_name

    # Fallback su testo libero solo se manca del tutto il nome del venditore
    fallback_nodes = soup.select("#merchant-info, #merchantInfoFeature_feature_div, #tabular-buybox")
    combined = " ".join(n.get_text(" ", strip=True) for n in fallback_nodes).lower()
    if not any(m in combined for m in USED_MARKERS):
        m_amz = SOLD_BY_AMAZON_RE.search(combined)
        if m_amz:
            matched_name = " ".join(m_amz.group(1).split())
            if matched_name.lower() in AMAZON_SELLER_ALLOWLIST:
                return True, matched_name, fulfiller_name

    return False, "", fulfiller_name


def classify_seller(soup: BeautifulSoup, amazon: bool, seller: str = "") -> str:
    if amazon:
        return "amazon"
    blob = " ".join(
        el.get_text(" ", strip=True).lower()
        for el in soup.select("#tabular-buybox, #merchant-info, #fulfillerInfoFeature_feature_div")
    )
    ship = soup.select_one(
        "[offer-display-feature-name='desktop-fulfiller-info'] .offer-display-feature-text-message"
    )
    shipped_by_amazon = bool(ship and ship.get_text(strip=True).lower().startswith("amazon"))
    if shipped_by_amazon or any(m in blob for m in FBA_MARKERS):
        return "fba"
    if seller or soup.select_one("#sellerProfileTriggerId"):
        return "third"
    return "unknown"


def _fold(text: str) -> str:
    """Minuscolo senza accenti (tivùsat == tivusat)."""
    norm = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def clean_query(query: str) -> str:
    """Per la ricerca Amazon tiene solo la prima alternativa di "a|b"."""
    return re.sub(r"\s*\|\s*[^\s|]+", "", query).strip()


def _kw_in_text(kw: str, low_text: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(_fold(kw))}(?!\w)", _fold(low_text)))


def _has_used_marker(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in USED_MARKERS)


def title_ok(title: str, p: dict, default_excludes: list[str] | None = None) -> bool:
    t = title.lower()
    inc_terms = []
    for group in p.get("include", []):
        alts = [a.strip().lower() for a in str(group).split("|") if a.strip()]
        if alts and not any(_kw_in_text(alt, t) for alt in alts):
            return False
        inc_terms.extend(alts)
    inc_joined = _fold(" ".join(inc_terms))
    base_excl = default_excludes if default_excludes is not None else DEFAULT_EXCLUDE_WORDS
    auto_exclude = [w for w in base_excl if _fold(w) not in inc_joined]
    return not any(_kw_in_text(w.lower(), t) for w in (p.get("exclude", []) + auto_exclude))


def evaluate_rules(p: dict, details: str, asin: str) -> tuple[dict[str, str], bool]:
    low = details.lower()
    asin_up = asin.upper()
    tags = {}
    rules_ok = True
    tracked_asins = {a.upper() for a in (p.get("asins") or []) if a} | {
        a.upper() for a in (p.get("pinned_asins") or []) if a
    }
    by_store = p.get("asins_by_store")
    if isinstance(by_store, dict):
        for st_list in by_store.values():
            tracked_asins.update(a.upper() for a in (st_list or []) if a)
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
        elif rule.get("trust_saved") and asin_up in tracked_asins:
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
    soglie = p.get("soglie") or {}
    matched_variant = "base"
    cleaned_title = title
    ordered_variants = sorted(
        [v for v in soglie if v != "base"],
        key=lambda v: (0 if v.lower() == "pro" else 1, -len(v)),
    )
    for variant in ordered_variants:
        pat = re.compile(rf"\b{re.escape(variant)}\b", re.I)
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


def _obtain_page(
    sess,
    url: str,
    referer: str | None = None,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> FetchResult:
    """Usa fetch_page, rispettando eventuali monkeypatch su fetch_html_with_retry nei test."""
    if fetch_html_with_retry is not _ORIG_FETCH_HTML:
        try:
            raw = fetch_html_with_retry(sess, url, referer=referer, use_proxy=use_proxy)
        except TypeError:
            raw = fetch_html_with_retry(sess, url, referer=referer)
        if raw == "NOT_FOUND":
            return FetchResult(status=ESITO_NOT_FOUND, reason="not_found")
        if not raw:
            return FetchResult(status=ESITO_BLOCKED, reason="blocked_or_empty")
        via_proxy = _apply_proxy_url(url, use_proxy=use_proxy) != url
        return FetchResult(status="ok", html=raw, via_proxy=via_proxy)
    return fetch_page(
        sess,
        url,
        referer=referer,
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )


_ORIG_FETCH_HTML = fetch_html_with_retry


def search_esito(
    sess,
    domain: str,
    p: dict,
    query: str | None = None,
    default_excludes: list[str] | None = None,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> EsitoSearch:
    q = clean_query(query or p["name"])
    search_url = f"https://www.{domain}/s?k={quote_plus(q)}"
    fetched = _obtain_page(
        sess,
        search_url,
        referer=f"https://www.{domain}/",
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )
    if fetched.status != "ok" or not fetched.html:
        return EsitoSearch(
            kind=fetched.status,
            asins=[],
            reason=fetched.reason,
            proxy_calls=fetched.proxy_calls,
        )

    f = product_filters(p)
    only_new = f.get("condizione", "nuovo") == "nuovo"
    ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
    found: list[str] = []
    cards = BeautifulSoup(fetched.html, "html.parser").select(
        "[data-component-type='s-search-result']"
    )
    rejected: list[str] = []
    for el in cards:
        asin = (el.get("data-asin") or "").upper()
        if not asin or asin in ignored:
            continue
        parts = [h.get_text(" ", strip=True) for h in el.select("h2")]
        parts += [img.get("alt", "") for img in el.select("img.s-image")]
        title = " ".join(x for x in parts if x)
        card_blob = el.get_text(" ", strip=True)
        if only_new and (_has_used_marker(title) or _has_used_marker(card_blob)):
            rejected.append(f"[usato/ricond.] {title[:80]}")
            continue
        if not title_ok(title, p, default_excludes):
            rejected.append(title[:90])
            continue
        cost = el.select_one(".a-price:not(.a-text-price) .a-offscreen")
        val = parse_price_text(cost.get_text()) if cost else None
        if val is None or val >= p.get("min", 0):
            found.append(asin)
    print(f"Ricerca {domain} '{q}': {len(cards)} risultati, {len(found)} accettati")
    for title in rejected[:5]:
        print(f"  scartato dal filtro titolo: {title}")
    return EsitoSearch(kind="ok", asins=found, proxy_calls=fetched.proxy_calls)


def check_esito(
    sess,
    store: str,
    p: dict,
    asin: str,
    stores_map: dict | None = None,
    defaults: dict | None = None,
    referer: str | None = None,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> EsitoCheck:
    asin = asin.upper()
    if asin in {a.upper() for a in (p.get("ignored_asins") or []) if a}:
        return EsitoCheck(kind=ESITO_FILTERED, reason="ignored_asin")

    smap = stores_map or DEFAULT_STORES
    sinfo = smap[store]
    domain = sinfo["domain"]
    vat_mult = float(sinfo.get("vat", 1.22))
    flag = sinfo.get("flag", "")
    defs = defaults or {}
    default_excludes = defs.get("exclude_title_words")
    bundle_keywords = defs.get("bundle_keywords")

    url = canonical_url(domain, asin)
    fetched = _obtain_page(
        sess,
        url,
        referer=referer,
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )
    if fetched.status != "ok" or not fetched.html:
        return EsitoCheck(
            kind=fetched.status,
            reason=fetched.reason,
            proxy_calls=fetched.proxy_calls,
        )

    html = fetched.html
    soup = BeautifulSoup(html, "html.parser")
    t = soup.select_one("#productTitle")
    if not t:
        return EsitoCheck(
            kind=ESITO_BLOCKED,
            reason="missing_product_title",
            proxy_calls=fetched.proxy_calls,
        )

    title = t.get_text(strip=True)
    pinned = asin in {a.upper() for a in (p.get("pinned_asins") or []) if a}
    if not pinned and not title_ok(title, p, default_excludes):
        return EsitoCheck(
            kind=ESITO_FILTERED,
            reason="title_mismatch",
            proxy_calls=fetched.proxy_calls,
        )

    variant_asins = extract_twister_asins(html, current_asin=asin, soup=soup)
    details = extract_product_details(soup)
    raw_price = price_of(soup, html, asin=asin)
    amazon, seller_name, _ = detect_amazon_seller(soup, html)
    if raw_price is None:
        condition = "unknown"
        seller_type = classify_seller(soup, amazon, seller_name) if seller_name else "unknown"
        amazon = False
    else:
        condition = detect_condition(soup, title, seller_name=seller_name)
        seller_type = classify_seller(soup, amazon, seller_name)

    used_proxy = bool(fetched.via_proxy or (use_proxy and _apply_proxy_url(url, use_proxy=True) != url))
    domestic = store.upper() == "IT" and used_proxy
    price, price_status, net_price, vat_signal = _evaluate_vat(
        soup, html, raw_price, vat_mult, domestic=domestic, store=store
    )
    vat_excluded = net_price is not None
    geo_text = extract_delivery_geo_text(soup)

    diagnostics = {
        "raw_price": raw_price,
        "geo_text": geo_text,
        "vat_signal": vat_signal,
        "seller_name": seller_name or None,
        "used_proxy": used_proxy,
    }
    logger.info(
        "Check %s[%s] %s: raw=%s final=%s vat=%s geo=%r seller=%r (%s) proxy=%s",
        p["id"],
        store,
        asin,
        raw_price,
        price,
        vat_signal,
        geo_text,
        seller_name or None,
        seller_type,
        used_proxy,
    )

    if price is not None and price < p.get("min", 0):
        if not pinned:
            return EsitoCheck(
                kind=ESITO_FILTERED,
                reason="below_min",
                variant_asins=variant_asins,
                proxy_calls=fetched.proxy_calls,
                diagnostics=diagnostics,
            )
        price = None
        price_status = "unavailable"
        net_price = None
        vat_excluded = False
        condition = "unknown"
        seller_type = "unknown"
        amazon = False

    tags, rules_ok = evaluate_rules(p, details, asin)
    variant, bundle, target = match_variant_and_bundle(p, title, bundle_keywords)
    f = product_filters(p)

    cond_ok = (
        f["condizione"] == "tutti"
        or (f["condizione"] == "usato" and condition == "used")
        or (f["condizione"] == "nuovo" and condition == "new")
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

    item = {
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
        "seller_name": seller_name or None,
        "tags": tags,
        "verified": verified,
        "alert": ok,
        "diagnostics": diagnostics,
        "url": url,
        "checked_at": datetime.now(timezone.utc).strftime(FMT),
        "stale": False,
    }

    if price is None:
        return EsitoCheck(
            kind=ESITO_NO_OFFER,
            reason="no_buybox",
            item=item,
            variant_asins=variant_asins,
            proxy_calls=fetched.proxy_calls,
            diagnostics=diagnostics,
        )
    return EsitoCheck(
        kind=ESITO_PRICED,
        reason="ok",
        item=item,
        variant_asins=variant_asins,
        proxy_calls=fetched.proxy_calls,
        diagnostics=diagnostics,
    )


def preprocess_keepa_image(image_bytes: bytes):
    """Pre-processa il grafico PNG Keepa (grayscale, autocontrast, upscale 3x, binarizzazione) per OCR."""
    if Image is None or ImageOps is None:
        return None
    with Image.open(BytesIO(image_bytes)) as raw_img:
        img = raw_img.convert("L")
    img = ImageOps.autocontrast(img, cutoff=2)
    w, h = img.size
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    img = img.resize((max(1, w * 3), max(1, h * 3)), resampling)
    img = img.point(lambda px: 255 if px > 180 else 0)
    return img


def _extract_ocr_prices(img) -> list[float]:
    text = pytesseract.image_to_string(img, config="--psm 6")
    prices: list[float] = []
    for m in re.finditer(r"(?:€\s*)?(\d{1,3}(?:[.,]\d{3})*[.,]\d{2})(?:\s*€)?", text):
        val = _parse_num(m.group(1))
        if val is not None and 1.0 <= val <= 10000.0:
            prices.append(val)
    return prices


def fetch_keepa_ocr_price(
    sess,
    store: str,
    asin: str,
    stores_map: dict | None = None,
) -> tuple[float | None, str]:
    """Scarica il grafico pubblico Keepa e legge l'ultimo prezzo con Tesseract dopo pre-processing."""
    if Image is None or pytesseract is None:
        return None, "ocr_unavailable"
    smap = stores_map or DEFAULT_STORES
    sinfo = smap.get(store.upper())
    if not sinfo or not sinfo.get("keepa_id"):
        return None, "unsupported_store"

    keepa_id = int(sinfo["keepa_id"])
    url = (
        f"https://graph.keepa.com/pricehistory.png?asin={asin.upper()}"
        f"&domain={keepa_id}&salesrank=0&amazon=1&new=1&used=0&range=30"
    )
    client = sess or _new_http_session()
    try:
        resp = client.get(url, timeout=20)
    except Exception as exc:
        return None, f"net_error_{type(exc).__name__}"

    code = getattr(resp, "status_code", 0)
    if code in (429, 503):
        return None, f"http_{code}_rate_limit"
    if code != 200 or not getattr(resp, "content", None):
        return None, f"http_{code}"

    processed = preprocess_keepa_image(resp.content)
    if processed is None:
        return None, "preprocess_failed"

    try:
        w, h = processed.size
        regions = []
        if w >= 60 and h >= 60:
            regions.append(processed.crop((int(w * 0.72), 0, w, h)))
            regions.append(processed.crop((int(w * 0.15), int(h * 0.75), w, h)))
        regions.append(processed)

        for region in regions:
            prices = _extract_ocr_prices(region)
            if prices:
                return prices[-1], "ok"
    except Exception as exc:
        return None, f"ocr_error_{type(exc).__name__}"

    return None, "no_price_detected"