import io
import logging
import os
import re
from typing import Callable
import requests
import raccolta as r

logger = logging.getLogger(__name__)

DEFAULT_STORES = r.DEFAULT_STORES
DEFAULT_STORE_LANGS = r.DEFAULT_STORE_LANGS
DEFAULT_EXCLUDE_WORDS = r.DEFAULT_EXCLUDE_WORDS
BOT_MARKERS = r.BOT_MARKERS
NOT_FOUND_MARKERS = r.NOT_FOUND_MARKERS
ITALY_MARKERS = r.ITALY_MARKERS
NON_ITALY_MARKERS = r.NON_ITALY_MARKERS
VAT_CONTAINER_SELECTORS = r.VAT_CONTAINER_SELECTORS
VAT_EXCLUDED_MARKERS = r.VAT_EXCLUDED_MARKERS
VAT_INCLUDED_MARKERS = r.VAT_INCLUDED_MARKERS
USED_MARKERS = r.USED_MARKERS
FBA_MARKERS = r.FBA_MARKERS
AMAZON_SELLER_ALLOWLIST = r.AMAZON_SELLER_ALLOWLIST
SELLER_ROW_LABELS = r.SELLER_ROW_LABELS
SPONSORED_SELECTORS = r.SPONSORED_SELECTORS
SECONDARY_USED_SELECTORS = r.SECONDARY_USED_SELECTORS

set_proxy_enabled = r.set_proxy_enabled
is_proxy_configured = r.is_proxy_configured
new_telemetry = r.new_telemetry
get_store_telemetry = r.get_store_telemetry
is_bot_blocked = r.is_bot_blocked
extract_delivery_geo_text = r.extract_delivery_geo_text
is_italian_delivery = r.is_italian_delivery
is_foreign_delivery = r.is_foreign_delivery
has_explicit_vat_excluded = r.has_explicit_vat_excluded
has_explicit_vat_included = r.has_explicit_vat_included
is_us_vat_excluded = r.is_us_vat_excluded
extract_fallback_price = r.extract_fallback_price
extract_buying_choices_price = r.extract_buying_choices_price
extract_twister_asins = r.extract_twister_asins
extract_product_details = r.extract_product_details
detect_condition = r.detect_condition
detect_amazon_seller = r.detect_amazon_seller
classify_seller = r.classify_seller
clean_query = r.clean_query
preprocess_keepa_image = r.preprocess_keepa_image
fetch_keepa_ocr_price = r.fetch_keepa_ocr_price

_ORIG_NEW_SESSION = r._new_http_session
_ORIG_FETCH_HTML = r.fetch_html_with_retry


def _new_http_session():
    return _ORIG_NEW_SESSION()


def fetch_page(
    sess,
    url: str,
    referer: str | None = None,
    retries: int = 3,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> r.FetchResult:
    _sync_hooks()
    return r.fetch_page(
        sess,
        url,
        referer=referer,
        retries=retries,
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )


def fetch_html_with_retry(
    sess,
    url: str,
    referer: str | None = None,
    retries: int = 3,
    use_proxy: bool = False,
) -> str | None:
    _sync_hooks()
    return _ORIG_FETCH_HTML(sess, url, referer=referer, retries=retries, use_proxy=use_proxy)


_ORIG_AMZ_FETCH_HTML = fetch_html_with_retry


def _sync_hooks():
    r._new_http_session = (
        _new_http_session if _new_http_session is not _ORIG_NEW_SESSION else _ORIG_NEW_SESSION
    )
    # Propaga l'hook a raccolta.py solo se fetch_html_with_retry è stato monkeypatchato nei test
    r.fetch_html_with_retry = (
        fetch_html_with_retry if fetch_html_with_retry is not _ORIG_AMZ_FETCH_HTML else _ORIG_FETCH_HTML
    )


def create_italian_shipping_session(
    store: str, domain: str, lang: str | None = None
) -> tuple[object, bool]:
    _sync_hooks()
    return r.create_italian_shipping_session(store, domain, lang=lang)


def search_esito(
    sess,
    domain: str,
    p: dict,
    query: str | None = None,
    default_excludes: list[str] | None = None,
    use_proxy: bool = False,
    on_proxy_attempt: Callable[[], bool] | None = None,
) -> r.EsitoSearch:
    _sync_hooks()
    return r.search_esito(
        sess,
        domain,
        p,
        query=query,
        default_excludes=default_excludes,
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )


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
) -> r.EsitoCheck:
    _sync_hooks()
    return r.check_esito(
        sess,
        store,
        p,
        asin,
        stores_map=stores_map,
        defaults=defaults,
        referer=referer,
        use_proxy=use_proxy,
        on_proxy_attempt=on_proxy_attempt,
    )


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


_keepa_ocr_blocked = False


def reset_keepa_ocr_breaker() -> None:
    global _keepa_ocr_blocked
    _keepa_ocr_blocked = False


def fetch_keepa_chart_ocr(
    asin: str, store: str, min_val: float = 0.0, max_val: float = 5000.0
) -> float | None:
    global _keepa_ocr_blocked
    if _keepa_ocr_blocked:
        return None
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
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code in (403, 429, 503):
            _keepa_ocr_blocked = True
        if resp.status_code != 200 or not resp.content:
            logger.warning(
                "Keepa OCR HTTP %s per %s (%s)", resp.status_code, asin.upper(), store.upper()
            )
            return None

        img = preprocess_keepa_image(resp.content)
        if img is None:
            with Image.open(io.BytesIO(resp.content)) as raw_img:
                img = raw_img.convert("L")

        w, h = img.size
        crops = [
            img.crop((int(w * 0.72), 0, w, int(h * 0.85))),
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
                val = r._parse_num(raw if ("," in raw or "." in raw) else f"{raw}.00")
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