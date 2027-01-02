from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from storage import TrackerDB

COOLDOWN_NO_PRICE_SEC = 6 * 3600  # 6 ore di pausa dopo 2 tentativi senza offerta
DISCOVERY_INTERVAL_SEC = 23 * 3600  # 1 ricerca discovery al giorno per store

MAX_ASINS_IT = 8
MAX_ASINS_OTHER = 4
MAX_ASINS_PER_STORE: dict[str, int] = {
    "IT": MAX_ASINS_IT,
    "FR": MAX_ASINS_OTHER,
    "DE": MAX_ASINS_OTHER,
    "ES": MAX_ASINS_OTHER,
}

FMT = "%Y-%m-%d %H:%M UTC"


@dataclass(frozen=True)
class Job:
    kind: str  # "search" | "check"
    store: str
    product_id: str
    asin: str | None = None
    query: str | None = None


@dataclass(frozen=True)
class PlanResult:
    jobs: list[Job]
    paused_by_store: dict[str, int]


def store_cap(store: str, settings: dict | None = None) -> int:
    """Restituisce il tetto ASIN per singolo store (8 su IT, 4 su FR/DE/ES)."""
    st = store.upper()
    if isinstance(settings, dict):
        custom_map = settings.get("max_asins_by_store")
        if isinstance(custom_map, dict) and st in custom_map:
            return max(1, int(custom_map[st]))
        if st == "IT" and "max_asins_it" in settings:
            return max(1, int(settings["max_asins_it"]))
        if st != "IT" and "max_asins_other" in settings:
            return max(1, int(settings["max_asins_other"]))
    return MAX_ASINS_PER_STORE.get(st, MAX_ASINS_OTHER)


def get_store_asins(product: dict, store: str) -> list[str]:
    """Restituisce gli ASIN seguiti per uno specifico store escludendo gli ignorati."""
    st = store.upper()
    ignored = {a.upper() for a in (product.get("ignored_asins") or []) if a}
    by_store = product.get("asins_by_store")
    if isinstance(by_store, dict):
        raw = by_store.get(st) or by_store.get(store) or []
    else:
        raw = product.get("asins") or []
    return [a.upper() for a in dict.fromkeys(raw) if a and a.upper() not in ignored]


def is_in_cooldown(stat_entry: dict | None, now_ts: float, is_pinned: bool = False) -> bool:
    """Verifica se la coppia (ASIN, store) è in pausa dopo 2 letture vuote consecutive."""
    if is_pinned or not isinstance(stat_entry, dict):
        return False
    if int(stat_entry.get("no_price") or 0) < 2:
        return False
    last_attempt = float(stat_entry.get("last_attempt") or 0.0)
    return last_attempt > 0 and (now_ts - last_attempt) < COOLDOWN_NO_PRICE_SEC


def count_paused_asins(
    products: list[dict],
    stats_map: dict[tuple[str, str, str], dict],
    now_ts: float,
) -> dict[str, int]:
    """Conta per singolo store gli ASIN attivi (non fissati) attualmente in cooldown."""
    counts: dict[str, int] = {}
    for p in products:
        if p.get("paused"):
            continue
        pid = p["id"]
        pinned = {a.upper() for a in (p.get("pinned_asins") or []) if a}
        for store in p.get("stores") or []:
            st = store.upper()
            counts.setdefault(st, 0)
            for asin in get_store_asins(p, st):
                if asin not in pinned and is_in_cooldown(stats_map.get((pid, st, asin)), now_ts):
                    counts[st] += 1
    return counts


def default_queries(p: dict) -> list[str]:
    base = p["name"]
    low_base = base.lower()
    queries = [base]
    if "playstation 5" in low_base:
        queries.extend(["PS5", "PlayStation 5 Slim", "PlayStation 5 Digital", "PlayStation 5 Pro"])
    for variant in p.get("soglie") or {}:
        if variant != "base" and variant.lower() not in low_base:
            queries.append(f"{base} {variant}")
    return list(dict.fromkeys(queries))


def _interleave(queues: list[list[Job]]) -> list[Job]:
    out: list[Job] = []
    cursors = [0] * len(queues)
    remaining = True
    while remaining:
        remaining = False
        for idx, q in enumerate(queues):
            c_idx = cursors[idx]
            if c_idx < len(q):
                out.append(q[c_idx])
                cursors[idx] = c_idx + 1
                remaining = True
    return out


def _parse_checked_at_ts(checked_at: str | None) -> float:
    if not checked_at:
        return 0.0
    try:
        return datetime.strptime(checked_at, FMT).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def build_plan(
    products: list[dict],
    stores_map: dict,
    db: TrackerDB,
    old_items: dict,
    settings: dict,
    now_ts: float,
    force_discover_pid: str | None = None,
    discovery_queries_fn: Callable[[dict], list[str]] | None = None,
) -> PlanResult:
    """Costruisce la coda round-robin equa tra store, prodotti e ASIN isolati per mercato."""
    active = [p for p in products if not p.get("paused")]
    store_codes = list(stores_map.keys())
    rot_s = int(db.get_meta("store_rot", "0") or 0) % max(1, len(store_codes))
    rotated_stores = store_codes[rot_s:] + store_codes[:rot_s]
    db.set_meta("store_rot", (rot_s + 1) % max(1, len(store_codes)))

    if len(active) > 1:
        rot_p = int(db.get_meta("prod_rot", "0") or 0) % len(active)
        rotated_products = active[rot_p:] + active[:rot_p]
        db.set_meta("prod_rot", (rot_p + 1) % len(active))
    else:
        rotated_products = list(active)
        db.set_meta("prod_rot", 0)

    stats_map = db.get_all_asin_stats()
    q_fn = discovery_queries_fn or default_queries
    per_product_queues: list[list[Job]] = []

    for p in rotated_products:
        pid = p["id"]
        p_stores = [s for s in rotated_stores if s in (p.get("stores") or [])]
        if not p_stores:
            continue

        ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
        pinned = [
            a.upper()
            for a in dict.fromkeys(p.get("pinned_asins") or [])
            if a and a.upper() not in ignored
        ]
        pinned_set = set(pinned)
        all_saved_across_stores = {a for s in p_stores for a in get_store_asins(p, s)}
        is_manual_disc = force_discover_pid == pid

        search_jobs: list[Job] = []
        per_store_check_queues: list[list[Job]] = []

        for store in p_stores:
            st = store.upper()
            cap = store_cap(st, settings)
            store_saved = get_store_asins(p, st)
            store_saved_set = set(store_saved)
            store_pinned = [
                a for a in pinned if a in store_saved_set or a not in all_saved_across_stores
            ]
            healthy_saved = [
                a
                for a in store_saved
                if a in pinned_set or int((stats_map.get((pid, st, a)) or {}).get("no_price") or 0) < 2
            ]

            # 1. Discovery per store (subito se manuale o store vuoto, altrimenti ogni 23h)
            if len(healthy_saved) < cap or is_manual_disc:
                last_disc = db.get_last_discovery(pid, st)
                if is_manual_disc or len(healthy_saved) == 0 or (now_ts - last_disc) >= DISCOVERY_INTERVAL_SEC:
                    queries = q_fn(p) or [p["name"]]
                    q_i = db.get_query_idx(pid, st)
                    chosen_query = queries[q_i % len(queries)]
                    db.set_query_idx(pid, st, (q_i + 1) % len(queries))
                    search_jobs.append(
                        Job(kind="search", store=st, product_id=pid, query=chosen_query)
                    )

            # 2. Controllo prezzi /dp/ con priorità agli ASIN fissati e ai meno recenti
            pool = list(dict.fromkeys(store_pinned + store_saved))
            eligible = [
                asin
                for asin in pool
                if not is_in_cooldown(stats_map.get((pid, st, asin)), now_ts, is_pinned=(asin in pinned_set))
            ]

            def sort_key(asin: str, cur_st: str = st) -> tuple[int, float]:
                tier = 0 if asin in pinned_set else 1
                entry = stats_map.get((pid, cur_st, asin))
                if entry and entry.get("last_attempt"):
                    last_ts = float(entry["last_attempt"])
                else:
                    prev_rec = old_items.get((pid, cur_st, asin)) or {}
                    last_ts = _parse_checked_at_ts(prev_rec.get("checked_at"))
                return (tier, last_ts)

            ranked = sorted(eligible, key=sort_key)[:cap]
            per_store_check_queues.append(
                [Job(kind="check", store=st, product_id=pid, asin=asin) for asin in ranked]
            )

        prod_queue = search_jobs + _interleave(per_store_check_queues)
        if prod_queue:
            per_product_queues.append(prod_queue)

    jobs = _interleave(per_product_queues)
    paused_by_store = count_paused_asins(active, stats_map, now_ts)
    return PlanResult(jobs=jobs, paused_by_store=paused_by_store)