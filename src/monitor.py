from __future__ import annotations

import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

import pianificatore as plan
import raccolta as r
from storage import TrackerDB, load_dotenv

logger = logging.getLogger(__name__)

PRODUCTS_FILE = "data/products.json"
DATA_FILE = "docs/data.json"

DEFAULT_SETTINGS = {
    "max_products": 0,
    "max_asins_it": plan.MAX_ASINS_IT,
    "max_asins_other": plan.MAX_ASINS_OTHER,
    "max_pages_per_run": 32,
    "summary": True,
}
MAX_DASHBOARD_HISTORY = 12
OCR_MAX_PRICE_CEILING = 5000.0
MAX_OCR_PER_RUN = 10
MAX_DISCOVERY_CHECKS_PER_SEARCH = 4


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp_path, path)


def get_settings(cfg: dict | None) -> dict:
    return {**DEFAULT_SETTINGS, **((cfg or {}).get("settings") or {})}


def get_stores(cfg: dict | None) -> dict:
    raw = (cfg or {}).get("stores") or r.DEFAULT_STORES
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
    return out or r.DEFAULT_STORES


def _store_pinned_asins(p: dict, store: str, p_stores: list[str]) -> list[str]:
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
    all_assigned = {a.upper() for s in p_stores for a in (by_store.get(s) or []) if a}
    st_assigned = {a.upper() for a in (by_store.get(st) or []) if a}
    return [a for a in pinned if a in st_assigned or a not in all_assigned]


def ensure_product_store_asins(
    p: dict, stores_map: dict, settings: dict
) -> dict[str, list[str]]:
    ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
    p["ignored_asins"] = sorted(ignored)
    pinned = [
        a.upper()
        for a in dict.fromkeys(p.get("pinned_asins") or [])
        if a and a.upper() not in ignored
    ]
    p["pinned_asins"] = pinned

    p_stores = [
        s.upper()
        for s in (p.get("stores") or list(stores_map.keys()))
        if s.upper() in stores_map
    ]
    legacy_asins = [
        a.upper()
        for a in dict.fromkeys(p.get("asins") or [])
        if a and a.upper() not in ignored
    ]
    raw_by_store = (
        p.get("asins_by_store") if isinstance(p.get("asins_by_store"), dict) else {}
    )

    normalized: dict[str, list[str]] = {}
    for st in p_stores:
        cap = plan.store_cap(st, settings)
        st_pinned = _store_pinned_asins(p, st, p_stores)[:cap]
        st_pinned_set = set(st_pinned)
        source_list = (
            raw_by_store.get(st) or []
            if isinstance(p.get("asins_by_store"), dict)
            else legacy_asins
        )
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


def _healthy_store_asins(
    saved_asins: list[str],
    pinned_set: set[str],
    stats_map: dict[tuple[str, str, str], dict],
    pid: str,
    store: str,
) -> list[str]:
    st = store.upper()
    return [
        a.upper()
        for a in saved_asins
        if a.upper() in pinned_set
        or int((stats_map.get((pid, st, a.upper())) or {}).get("no_price") or 0) < 2
    ]


def _is_valid_discovery_item(
    item: dict, p: dict, default_excludes: list[str] | None
) -> bool:
    if item.get("asin") in set(p.get("ignored_asins") or []):
        return False
    if not r.title_ok(item.get("title", ""), p, default_excludes):
        return False
    tags = item.get("tags") or {}
    if any(v == "no" for v in tags.values()):
        return False
    price = item.get("price")
    min_floor = float(p.get("min", 0) or 0)
    return not (price is not None and min_floor > 0 and price < min_floor)


def _age_hours(x: dict) -> float:
    seen = datetime.strptime(x["checked_at"], r.FMT).replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() / 3600


def _normalize_stale_item(
    x: dict,
    stores_map: dict,
    p: dict,
    default_excludes: list[str] | None,
    bundle_keywords: list[str] | None,
) -> dict | None:
    if _age_hours(x) > 12 or p.get("paused") or x.get("asin") in set(p.get("ignored_asins") or []):
        return None
    clean = dict(x)
    pinned = clean.get("asin") in set(p.get("pinned_asins") or [])
    if not pinned and not r.title_ok(clean.get("title", ""), p, default_excludes):
        return None
    clean["variant"], clean["bundle"], clean["target"] = r.match_variant_and_bundle(
        p, clean.get("title", ""), bundle_keywords
    )
    if clean.get("price") is None:
        clean["condition"] = "unknown"
    sinfo = stores_map.get(clean.get("store", ""), {})
    if sinfo.get("domain") and clean.get("asin"):
        clean["url"] = r.canonical_url(sinfo["domain"], clean["asin"])
    return {
        **clean,
        "stale": True,
        "alert": False,
        "was_unavailable": False,
        "is_new_discovery": False,
    }


def _placeholder_item(
    p: dict,
    store: str,
    asin: str,
    stores_map: dict,
    bundle_keywords: list[str] | None,
) -> dict:
    sinfo = stores_map.get(store, {})
    variant, bundle, target = r.match_variant_and_bundle(p, p["name"], bundle_keywords)
    return {
        "product": p["id"],
        "store": store,
        "flag": sinfo.get("flag", ""),
        "asin": asin,
        "title": p["name"][:140],
        "price": None,
        "prev_price": None,
        "price_status": "unavailable",
        "target": target,
        "variant": variant,
        "bundle": bundle,
        "condition": "unknown",
        "seller_type": "unknown",
        "seller_name": None,
        "tags": {},
        "verified": False,
        "alert": False,
        "was_unavailable": False,
        "is_new_discovery": False,
        "history": [],
        "url": r.canonical_url(sinfo.get("domain", store), asin),
        "checked_at": datetime.now(timezone.utc).strftime(r.FMT),
        "stale": True,
    }


def _sync_products_on_disk(
    discovered_by_pid_store: dict[tuple[str, str], list[str]],
    expelled_by_pid_store: dict[tuple[str, str], set[str]],
    stores_map: dict,
    settings: dict,
    stats_map: dict[tuple[str, str, str], dict],
    clear_pending: bool = True,
) -> tuple[dict[tuple[str, str], set[str]], bool]:
    """Aggiorna data/products.json solo se esistono variazioni reali o flag pending da rimuovere."""
    added_by_pid_store: dict[tuple[str, str], set[str]] = {}
    latest_cfg = load_json(PRODUCTS_FILE, None)
    if not isinstance(latest_cfg, dict) or "products" not in latest_cfg:
        return added_by_pid_store, False

    before_dump = json.dumps(latest_cfg, sort_keys=True)
    latest_settings = latest_cfg.get("settings")
    if clear_pending and isinstance(latest_settings, dict):
        latest_settings.pop("pending_scan", None)
        latest_settings.pop("pending_discover", None)

    for p in latest_cfg["products"]:
        pid = p.get("id")
        ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
        pinned_set = {a.upper() for a in (p.get("pinned_asins") or []) if a}
        by_store = ensure_product_store_asins(p, stores_map, settings)

        for st, cur_list in by_store.items():
            cap = plan.store_cap(st, settings)
            expelled = expelled_by_pid_store.get((pid, st), set()) - pinned_set
            updated = [a for a in cur_list if a not in expelled and a not in ignored]
            for raw_asin in discovered_by_pid_store.get((pid, st), []):
                asin = raw_asin.upper()
                if asin in ignored or asin in expelled or asin in updated:
                    continue
                if len(updated) >= cap:
                    dead = [
                        a
                        for a in updated
                        if a not in pinned_set
                        and int((stats_map.get((pid, st, a)) or {}).get("no_price") or 0) >= 2
                    ]
                    if not dead:
                        break
                    victim = max(
                        dead,
                        key=lambda a: int(
                            (stats_map.get((pid, st, a)) or {}).get("no_price") or 0
                        ),
                    )
                    updated.remove(victim)
                updated.append(asin)
                added_by_pid_store.setdefault((pid, st), set()).add(asin)
            by_store[st] = updated

        p["asins_by_store"] = by_store
        ensure_product_store_asins(p, stores_map, settings)

    changed = json.dumps(latest_cfg, sort_keys=True) != before_dump
    if changed:
        save_json(PRODUCTS_FILE, latest_cfg)
    return added_by_pid_store, changed


def scan(
    cfg: dict, db: TrackerDB, data: dict, force_discover_pid: str | None = None
) -> bool:
    started_ts = time.time()
    stores_map = get_stores(cfg)
    settings = get_settings(cfg)
    defaults = cfg.get("defaults") or {}
    default_excludes = defaults.get("exclude_title_words")
    bundle_keywords = defaults.get("bundle_keywords")
    max_pages = int(settings.get("max_pages_per_run", 32))

    for p in cfg.get("products", []):
        ensure_product_store_asins(p, stores_map, settings)

    valid_pid_stores = {
        (p["id"], s.upper())
        for p in cfg.get("products", [])
        for s in p.get("stores", [])
    }
    ignored_by_pid = {
        p["id"]: {a.upper() for a in (p.get("ignored_asins") or []) if a}
        for p in cfg.get("products", [])
    }

    old_items = {
        (x["product"], str(x["store"]).upper(), x["asin"].upper()): x
        for x in data.get("items", [])
        if (x.get("product"), str(x.get("store", "")).upper()) in valid_pid_stores
        and x.get("asin", "").upper() not in ignored_by_pid.get(x.get("product"), set())
    }

    plan_res = plan.build_plan(
        cfg["products"],
        stores_map,
        db,
        old_items,
        settings,
        started_ts,
        force_discover_pid=force_discover_pid,
    )

    active = [p for p in cfg["products"] if not p.get("paused")]
    prod_by_id = {p["id"]: p for p in cfg["products"]}
    active_store_codes = [
        sc for sc in stores_map if any(sc in (p.get("stores") or []) for p in active)
    ]

    sessions: dict[str, tuple[object, bool]] = {}

    def get_session(st: str):
        if st not in sessions:
            sinfo = stores_map[st]
            cached = db.load_cookies(st, now_ts=started_ts)
            sess, geo_ok = r.create_italian_shipping_session(
                st, sinfo["domain"], sinfo.get("lang"), cached_cookies=cached
            )
            sessions[st] = (sess, geo_ok)
        return sessions[st]

    items: list[dict] = []
    pages = 0
    read = 0
    store_blocks = {sc: 0 for sc in active_store_codes}
    store_pages = {sc: 0 for sc in active_store_codes}
    store_read = {sc: 0 for sc in active_store_codes}
    store_priced = {sc: 0 for sc in active_store_codes}
    store_blocked_flag = {sc: False for sc in active_store_codes}

    discovered_by_pid_store: dict[tuple[str, str], list[str]] = {}
    expelled_by_pid_store: dict[tuple[str, str], set[str]] = {}
    discovered_candidates: list[dict] = []

    planned_checks = {
        (j.product_id, j.store, j.asin)
        for j in plan_res.jobs
        if j.kind == "check" and j.asin
    }
    search_referers: dict[tuple[str, str, str], str] = {}
    attempted_checks: set[tuple[str, str, str]] = set()
    dynamic_jobs: list[plan.Job] = []
    stats_cache = db.get_all_asin_stats()

    def _register_block(store: str) -> None:
        store_blocks[store] = store_blocks.get(store, 0) + 1
        if store_blocks[store] >= 2:
            store_blocked_flag[store] = True
            db.clear_cookies(store)
        time.sleep(random.uniform(5.0, 9.0))

    def _enqueue_dynamic(
        pid: str, store: str, asin: str, ref_url: str | None = None
    ) -> None:
        st = store.upper()
        code = asin.upper()
        ckey = (pid, st, code)
        if not code or code in ignored_by_pid.get(pid, set()) or ckey in planned_checks:
            return
        p_obj = prod_by_id.get(pid)
        if not p_obj or st not in {s.upper() for s in (p_obj.get("stores") or [])}:
            return
        cap = plan.store_cap(st, settings)
        cur_saved = plan.get_store_asins(p_obj, st)
        pinned_set = {a.upper() for a in (p_obj.get("pinned_asins") or []) if a}
        healthy = _healthy_store_asins(cur_saved, pinned_set, stats_cache, pid, st)
        queued = discovered_by_pid_store.get((pid, st), [])
        if code not in cur_saved and len(healthy) + len(queued) >= cap:
            return
        if plan.is_in_cooldown(
            stats_cache.get(ckey), started_ts, is_pinned=(code in pinned_set)
        ):
            return
        planned_checks.add(ckey)
        if ref_url:
            search_referers[ckey] = ref_url
        dynamic_jobs.append(
            plan.Job(kind="check", store=st, product_id=pid, asin=code)
        )

    def execute_job(job: plan.Job) -> None:
        nonlocal pages, read
        store = job.store.upper()
        pid = job.product_id
        p = prod_by_id.get(pid)
        if not p or store not in stores_map or store_blocked_flag.get(store):
            return
        if max_pages > 0 and pages >= max_pages:
            return

        sinfo = stores_map[store]
        domain = sinfo["domain"]
        cap = plan.store_cap(store, settings)
        saved_asins = plan.get_store_asins(p, store)
        pinned_set = {a.upper() for a in (p.get("pinned_asins") or []) if a}

        if job.kind == "search":
            sess, _ = get_session(store)
            pages += 1
            store_pages[store] = store_pages.get(store, 0) + 1
            chosen_query = r.clean_query(job.query or p["name"])
            esito_s = r.search_esito(sess, domain, p, chosen_query, default_excludes)
            if esito_s.kind == r.ESITO_BLOCKED:
                _register_block(store)
                return
            if esito_s.kind in (r.ESITO_NET_ERROR, r.ESITO_NOT_FOUND):
                time.sleep(random.uniform(1.5, 3.0))
                return
            db.set_last_discovery(pid, store, started_ts)
            ref_url = f"https://www.{domain}/s?k={quote_plus(chosen_query)}"
            for raw_a in esito_s.asins[:MAX_DISCOVERY_CHECKS_PER_SEARCH]:
                _enqueue_dynamic(pid, store, raw_a, ref_url=ref_url)
            time.sleep(random.uniform(2.5, 4.5))
            return

        asin = (job.asin or "").upper()
        ckey = (pid, store, asin)
        if not asin or asin in ignored_by_pid.get(pid, set()):
            return
        attempted_checks.add(ckey)
        prev_item = old_items.get(ckey)
        prev_stat = stats_cache.get(ckey) or {}
        is_pinned = asin in pinned_set

        sess, _ = get_session(store)
        pages += 1
        store_pages[store] = store_pages.get(store, 0) + 1
        esito = r.check_esito(
            sess,
            store,
            p,
            asin,
            stores_map=stores_map,
            defaults=defaults,
            referer=search_referers.get(ckey),
        )

        if esito.kind == r.ESITO_NOT_FOUND:
            if not is_pinned:
                expelled_by_pid_store.setdefault((pid, store), set()).add(asin)
            stats_cache[ckey] = db.record_attempt(pid, store, asin, started_ts, price=None)
            time.sleep(random.uniform(1.5, 3.0))
            return

        if esito.kind in (r.ESITO_BLOCKED, r.ESITO_NET_ERROR):
            if esito.kind == r.ESITO_BLOCKED:
                _register_block(store)
            else:
                time.sleep(random.uniform(1.5, 3.0))
            if asin in saved_asins:
                rec = (
                    _normalize_stale_item(
                        prev_item, stores_map, p, default_excludes, bundle_keywords
                    )
                    if prev_item
                    else _placeholder_item(p, store, asin, stores_map, bundle_keywords)
                )
                if rec:
                    items.append(rec)
            return

        for v_asin in esito.variant_asins:
            _enqueue_dynamic(pid, store, v_asin, ref_url=r.canonical_url(domain, asin))

        if esito.kind == r.ESITO_FILTERED or esito.item is None:
            if esito.reason == "below_min":
                stats_cache[ckey] = db.record_attempt(
                    pid, store, asin, started_ts, price=None
                )
            time.sleep(random.uniform(2.0, 4.0))
            return

        res = esito.item
        read += 1
        store_read[store] = store_read.get(store, 0) + 1
        price = res.get("price")
        if price is not None:
            store_priced[store] = store_priced.get(store, 0) + 1
            db.append_price(pid, store, asin, res["checked_at"], float(price))

        prev_known_price = prev_stat.get("last_price")
        res["prev_price"] = (
            float(prev_known_price) if isinstance(prev_known_price, (int, float)) else None
        )
        res["was_unavailable"] = bool(prev_stat) and prev_known_price is None
        res["is_new_discovery"] = False

        new_stat = db.record_attempt(pid, store, asin, started_ts, price=price)
        stats_cache[ckey] = new_stat

        if plan.is_in_cooldown(new_stat, started_ts, is_pinned=is_pinned):
            time.sleep(random.uniform(3.5, 6.5))
            return

        res["history"] = db.get_recent_history(
            pid, store, asin, limit=MAX_DASHBOARD_HISTORY
        )
        items.append(res)

        queued_for_store = discovered_by_pid_store.get((pid, store), [])
        healthy_saved = _healthy_store_asins(
            saved_asins, pinned_set, stats_cache, pid, store
        )
        if (
            asin not in saved_asins
            and asin not in queued_for_store
            and len(healthy_saved) + len(queued_for_store) < cap
            and _is_valid_discovery_item(res, p, default_excludes)
        ):
            discovered_by_pid_store.setdefault((pid, store), []).append(asin)
            discovered_candidates.append(res)

        time.sleep(random.uniform(3.5, 6.5))

    for job in plan_res.jobs:
        try:
            execute_job(job)
        except Exception as exc:
            logger.exception("Errore job %s: %s", job, exc)

    idx_dyn = 0
    while idx_dyn < len(dynamic_jobs):
        try:
            execute_job(dynamic_jobs[idx_dyn])
        except Exception as exc:
            logger.exception("Errore job dinamico %s: %s", dynamic_jobs[idx_dyn], exc)
        idx_dyn += 1

    # Persisti i cookie solo per gli store che non sono stati bloccati
    for st, (sess_obj, _) in sessions.items():
        if store_blocked_flag.get(st):
            continue
        cookies_dict = r.export_session_cookies(sess_obj)
        if cookies_dict:
            db.save_cookies(st, cookies_dict, started_ts)

    # Conserva schede valide entro 12h o placeholder per gli ASIN non tentati in questo turno
    for p in active:
        pid = p["id"]
        ign = ignored_by_pid.get(pid, set())
        p_stores = [
            s.upper() for s in (p.get("stores") or []) if s.upper() in stores_map
        ]
        for st in p_stores:
            expelled = expelled_by_pid_store.get((pid, st), set())
            st_pinned = _store_pinned_asins(p, st, p_stores)
            pinned_set = set(st_pinned)
            saved_list = [
                a
                for a in dict.fromkeys(st_pinned + plan.get_store_asins(p, st))
                if a not in ign and a not in expelled
            ]
            for asin in saved_list:
                ckey = (pid, st, asin)
                if ckey in attempted_checks or plan.is_in_cooldown(
                    stats_cache.get(ckey), started_ts, is_pinned=(asin in pinned_set)
                ):
                    continue
                prev_item = old_items.get(ckey)
                if prev_item:
                    rec = _normalize_stale_item(
                        prev_item, stores_map, p, default_excludes, bundle_keywords
                    )
                    if rec:
                        items.append(rec)
                else:
                    items.append(
                        _placeholder_item(p, st, asin, stores_map, bundle_keywords)
                    )

    paused_now_by_store = plan.count_paused_asins(active, stats_cache, started_ts)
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
        raw_tele = r.get_store_telemetry(sess_entry[0]) if sess_entry else {}
        store_metrics[store] = {
            "status": st_val,
            "geo_ok": bool(
                raw_tele.get("geo_ok", sess_entry[1] if sess_entry else False)
            ),
            "pages": s_pages,
            "read": s_read,
            "priced": s_priced,
            "blocks": s_blocks,
            "paused_asins": paused_now_by_store.get(store, 0),
            "requests": int(raw_tele.get("requests") or 0),
            "ok_200": int(raw_tele.get("ok_200") or 0),
            "not_found": int(raw_tele.get("not_found") or 0),
            "http_403": int(raw_tele.get("http_403") or 0),
            "http_429": int(raw_tele.get("http_429") or 0),
            "http_503": int(raw_tele.get("http_503") or 0),
            "waf_blocks": int(raw_tele.get("waf_blocks") or 0),
            "net_errors": int(raw_tele.get("net_errors") or 0),
            "last_error": raw_tele.get("last_error"),
        }

    # Fallback Keepa Chart OCR in RAM per ASIN senza buybox
    ocr_used = 0
    for x in items:
        if ocr_used >= MAX_OCR_PER_RUN or x.get("price") is not None:
            continue
        if x.get("stale") and store_status.get(x.get("store")) not in (
            "blocked",
            "skipped",
        ):
            continue
        p = prod_by_id.get(x["product"])
        if not p:
            continue
        ocr_used += 1
        sess_ocr, _ = get_session(x["store"])
        ocr_price, ocr_status = r.fetch_keepa_ocr_price(
            sess_ocr, x["store"], x["asin"], stores_map=stores_map
        )
        if "rate_limit" in ocr_status:
            break
        if (
            ocr_price is not None
            and float(p.get("min", 0)) <= ocr_price <= OCR_MAX_PRICE_CEILING
        ):
            x["price"] = ocr_price
            x["price_status"] = "estimated"
            x["price_source"] = "keepa_ocr"
            x["alert"] = False

    added_by_pid_store, products_changed = _sync_products_on_disk(
        discovered_by_pid_store,
        expelled_by_pid_store,
        stores_map,
        settings,
        stats_cache,
        clear_pending=True,
    )

    confirmed_discoveries: list[dict] = []
    for item in discovered_candidates:
        if item["asin"] in added_by_pid_store.get(
            (item["product"], item["store"]), set()
        ):
            item["is_new_discovery"] = True
            p_meta = prod_by_id.get(item["product"]) or {}
            confirmed_discoveries.append(
                {
                    "product": item["product"],
                    "product_name": p_meta.get("name", item["product"]),
                    "store": item["store"],
                    "flag": item.get("flag", ""),
                    "asin": item["asin"],
                    "title": item.get("title", ""),
                    "price": item.get("price"),
                    "variant": item.get("variant", "base"),
                    "bundle": bool(item.get("bundle")),
                    "seller_type": item.get("seller_type", "unknown"),
                    "seller_name": item.get("seller_name"),
                    "url": item.get("url"),
                }
            )

    # Deduplica finale
    deduped: dict[tuple[str, str, str], dict] = {}
    for x in items:
        if x.get("stale") or x.get("price_status") != "confirmed":
            x["alert"] = False
        dkey = (x["product"], x["store"], x["asin"])
        prev_d = deduped.get(dkey)
        if prev_d is None or (prev_d.get("stale") and not x.get("stale")):
            deduped[dkey] = x
    items = list(deduped.values())

    # Watchdog IP residenziale: se tutti gli store tentati sono bloccati, sospendi per 6 ore
    now = datetime.now(timezone.utc)
    elapsed_s = max(1, int(round(time.time() - started_ts)))
    watchdog_active = pages > 0 and read == 0
    if watchdog_active:
        db.set_meta("global_block_until", started_ts + 6 * 3600)

    # Garbage collection DB ed export docs/data.json
    latest_disk_cfg = load_json(PRODUCTS_FILE, None)
    export_source = (
        latest_disk_cfg["products"]
        if isinstance(latest_disk_cfg, dict)
        and isinstance(latest_disk_cfg.get("products"), list)
        else cfg["products"]
    )
    valid_pids = {p["id"] for p in export_source}
    valid_triples = {
        (p["id"], st.upper(), a.upper())
        for p in export_source
        for st in (p.get("stores") or [])
        for a in (plan.get_store_asins(p, st) + (p.get("pinned_asins") or []))
    }
    db.gc(valid_pids, valid_triples)
    db.set_meta("last_scan", now.timestamp())

    export_stores = {
        code: {"domain": s["domain"], "vat": s["vat"], "flag": s.get("flag", "")}
        for code, s in stores_map.items()
    }
    export_products = [
        {
            "id": p["id"],
            "name": p["name"],
            "paused": bool(p.get("paused")),
            "labels": p.get("labels") or {},
            "soglie": p.get("soglie") or {},
            "variants": list((p.get("soglie") or {}).keys()),
            "rules": list((p.get("regole") or {}).keys()),
        }
        for p in export_source
    ]
    data.update(
        scan_id=int(started_ts),
        updated_at=now.strftime(r.FMT),
        elapsed_s=elapsed_s,
        read=read,
        pages=pages,
        active_products=len(active),
        total_products=len(export_source),
        summary_enabled=bool(settings.get("summary", True)),
        watchdog_active=watchdog_active,
        discovered_asins=confirmed_discoveries,
        store_status=store_status,
        store_metrics=store_metrics,
        stores=export_stores,
        items=items,
        products=export_products,
    )
    save_json(DATA_FILE, data)
    return products_changed


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
    )
    with TrackerDB() as db:
        cfg = load_json(PRODUCTS_FILE, {"products": []})
        data = load_json(DATA_FILE, {})
        if "products" not in data:
            data = {}

        settings = get_settings(cfg)
        action = os.environ.get("ACTION", "").strip().lower()
        target_pid = os.environ.get("TARGET_PID", "").strip().lower()
        pending_discover = settings.get("pending_discover")

        force_pid = (
            target_pid
            if action == "discover" and target_pid
            else (pending_discover if isinstance(pending_discover, str) else None)
        )
        is_manual = (
            action in ("scan", "discover")
            or bool(settings.get("pending_scan"))
            or bool(pending_discover)
            or "--scan" in sys.argv
        )

        block_until = float(db.get_meta("global_block_until", "0") or 0)
        if not is_manual and time.time() < block_until:
            logger.info(
                "Watchdog IP attivo fino a %s: salto scansione automatica.", block_until
            )
            return

        scan(cfg, db, data, force_discover_pid=force_pid)


if __name__ == "__main__":
    main()