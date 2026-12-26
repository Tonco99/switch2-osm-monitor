from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

PAUSE_2_NO_PRICE_SEC = 3 * 3600
PAUSE_4_NO_PRICE_SEC = 6 * 3600
DISCOVERY_INTERVAL_SEC = 8 * 3600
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
    next_store_rot: int
    next_prod_rot: int
    next_query_idx: dict[str, int]
    paused_by_store: dict[str, int]


def stat_key(product_id: str, store: str, asin: str) -> str:
    return f"{product_id}_{store.upper()}_{asin.upper()}"


def pause_duration_sec(no_price_count: int, is_pinned: bool = False) -> int:
    """Restituisce la durata della pausa in secondi (3h dopo 2 vuoti, 6h dopo 4; 0 se fissato)."""
    if is_pinned or no_price_count < 2:
        return 0
    if no_price_count >= 4:
        return PAUSE_4_NO_PRICE_SEC
    return PAUSE_2_NO_PRICE_SEC


def is_in_cooldown(entry: dict | None, now_ts: float, is_pinned: bool = False) -> bool:
    """Verifica se la coppia (ASIN, store) è attualmente in pausa."""
    if is_pinned or not isinstance(entry, dict):
        return False
    no_price = int(entry.get("no_price") or 0)
    dur = pause_duration_sec(no_price, is_pinned=False)
    if dur <= 0:
        return False
    last_attempt = float(entry.get("last_attempt") or 0.0)
    if last_attempt <= 0:
        return False
    return (now_ts - last_attempt) < dur


def record_attempt(
    asin_stats: dict,
    product_id: str,
    store: str,
    asin: str,
    now_ts: float,
    has_price: bool,
) -> dict:
    """Aggiorna ultimo_tentativo e il contatore consecutivo senza offerta per (prodotto, store, ASIN)."""
    key = stat_key(product_id, store, asin)
    prev = asin_stats.get(key) if isinstance(asin_stats.get(key), dict) else {}
    no_price = 0 if has_price else int(prev.get("no_price") or 0) + 1
    updated = {
        "last_attempt": float(now_ts),
        "no_price": no_price,
    }
    asin_stats[key] = updated
    return updated


def count_paused_asins(
    products: list[dict],
    asin_stats: dict,
    now_ts: float,
) -> dict[str, int]:
    """Conta per ogni store quanti ASIN attivi (non fissati) sono attualmente in pausa."""
    counts: dict[str, int] = {}
    for p in products:
        if p.get("paused"):
            continue
        pid = p["id"]
        ignored = {a.upper() for a in (p.get("ignored_asins") or []) if a}
        pinned = {a.upper() for a in (p.get("pinned_asins") or []) if a}
        saved = [
            a.upper()
            for a in dict.fromkeys(p.get("asins") or [])
            if a and a.upper() not in ignored
        ]
        for store in p.get("stores") or []:
            counts.setdefault(store, 0)
            for asin in saved:
                if asin in pinned:
                    continue
                if is_in_cooldown(asin_stats.get(stat_key(pid, store, asin)), now_ts, is_pinned=False):
                    counts[store] += 1
    return counts


def _parse_checked_at_ts(checked_at: str | None) -> float:
    if not checked_at:
        return 0.0
    try:
        dt = datetime.strptime(checked_at, FMT).replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _default_queries(p: dict) -> list[str]:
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


def build_plan(
    products: list[dict],
    stores_map: dict,
    state: dict,
    old_items: dict,
    settings: dict,
    now_ts: float,
    discovery_queries_fn: Callable[[dict], list[str]] | None = None,
) -> PlanResult:
    """Costruisce la coda globale round-robin (store, prodotto, ASIN) senza I/O."""
    active = [p for p in products if not p.get("paused")]
    store_codes = list(stores_map.keys())
    rot_s = int(state.get("store_rot", 0)) % max(1, len(store_codes))
    rotated_stores = store_codes[rot_s:] + store_codes[:rot_s]
    next_store_rot = (rot_s + 1) % max(1, len(store_codes))

    if len(active) > 1:
        rot_p = int(state.get("prod_rot", 0)) % len(active)
        rotated_products = active[rot_p:] + active[:rot_p]
        next_prod_rot = (rot_p + 1) % len(active)
    else:
        rotated_products = list(active)
        next_prod_rot = 0

    max_asins = max(1, int(settings.get("max_asins", 16)))
    force_discover_pid = state.get("discover") or settings.get("pending_discover")
    last_disc_map = state.get("last_discovery") or {}
    asin_stats = state.get("asin_stats") or {}
    next_query_idx = dict(state.get("query_idx") or {})
    q_fn = discovery_queries_fn or _default_queries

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
        saved = [
            a.upper()
            for a in dict.fromkeys(p.get("asins") or [])
            if a and a.upper() not in ignored
        ]
        saved_set = set(saved)

        is_manual_disc = force_discover_pid == pid
        due_disc = (now_ts - float(last_disc_map.get(pid, 0.0))) >= DISCOVERY_INTERVAL_SEC
        # Ricerca garantita ai prodotti senza ASIN (es. decoder) o in finestra discovery
        needs_discovery = is_manual_disc or len(saved) == 0 or (len(saved) < max_asins and due_disc)

        search_jobs: list[Job] = []
        if needs_discovery:
            queries = q_fn(p) or [p["name"]]
            for store in p_stores:
                q_key = f"{pid}_{store}"
                q_i = int(next_query_idx.get(q_key, 0))
                chosen_query = queries[q_i % len(queries)]
                next_query_idx[q_key] = (q_i + 1) % len(queries)
                search_jobs.append(
                    Job(kind="search", store=store, product_id=pid, query=chosen_query)
                )

        per_store_check_queues: list[list[Job]] = []
        for store in p_stores:
            previous = [
                k[2].upper()
                for k in old_items
                if k[:2] == (pid, store) and k[2].upper() not in ignored
            ]
            pool = list(dict.fromkeys(pinned + saved + previous))

            eligible: list[str] = []
            for asin in pool:
                is_pin = asin in pinned_set
                if is_in_cooldown(asin_stats.get(stat_key(pid, store, asin)), now_ts, is_pinned=is_pin):
                    continue
                eligible.append(asin)

            def sort_key(asin: str, st: str = store) -> tuple[int, float]:
                if asin in pinned_set:
                    tier = 0
                elif asin in saved_set:
                    tier = 1
                else:
                    tier = 2
                entry = asin_stats.get(stat_key(pid, st, asin))
                if isinstance(entry, dict) and entry.get("last_attempt") is not None:
                    last_ts = float(entry["last_attempt"])
                else:
                    prev_rec = old_items.get((pid, st, asin)) or {}
                    last_ts = _parse_checked_at_ts(prev_rec.get("checked_at"))
                return (tier, last_ts)

            ranked = sorted(eligible, key=sort_key)[:max_asins]
            per_store_check_queues.append(
                [Job(kind="check", store=store, product_id=pid, asin=asin) for asin in ranked]
            )

        prod_queue = search_jobs + _interleave(per_store_check_queues)
        if prod_queue:
            per_product_queues.append(prod_queue)

    jobs = _interleave(per_product_queues)
    paused_by_store = count_paused_asins(active, asin_stats, now_ts)
    return PlanResult(
        jobs=jobs,
        next_store_rot=next_store_rot,
        next_prod_rot=next_prod_rot,
        next_query_idx=next_query_idx,
        paused_by_store=paused_by_store,
    )