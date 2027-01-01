from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

COOLDOWN_NO_PRICE_SEC = 6 * 3600  # 6 ore (21.600 s) dopo 2 tentativi vuoti
DISCOVERY_INTERVAL_SEC = 23 * 3600  # 23 ore su IP USA / EU (gratis)
PROXY_DISCOVERY_INTERVAL_SEC = 48 * 3600  # 48 ore su proxy IP Italiano (se IT < 8 ASIN)

MAX_ASINS_IT = 8
MAX_ASINS_OTHER = 4
MAX_ASINS_PER_STORE: dict[str, int] = {
    "IT": MAX_ASINS_IT,
    "FR": MAX_ASINS_OTHER,
    "DE": MAX_ASINS_OTHER,
    "ES": MAX_ASINS_OTHER,
}

PROXY_MONTHLY_LIMIT = 1000
PROXY_DISCOVERY_CAP = 900
PROXY_AUTO_CAP = 950
MAX_PROXY_PER_RUN = 12
MAX_PROXY_PER_RUN_LOW = 5

FMT = "%Y-%m-%d %H:%M UTC"


@dataclass(frozen=True)
class Job:
    kind: str  # "search" | "check"
    store: str
    product_id: str
    asin: str | None = None
    query: str | None = None
    use_proxy: bool = False


@dataclass(frozen=True)
class ProxyBudget:
    enabled: bool
    month: str
    monthly_count: int
    monthly_limit: int
    allowed: bool
    allow_discovery: bool
    run_limit: int


@dataclass(frozen=True)
class PlanResult:
    jobs: list[Job]
    next_store_rot: int
    next_prod_rot: int
    next_query_idx: dict[str, int]
    paused_by_store: dict[str, int]
    proxy_budget: ProxyBudget


def stat_key(product_id: str, store: str, asin: str) -> str:
    return f"{product_id}_{store.upper()}_{asin.upper()}"


def store_cap(store: str, settings: dict | None = None) -> int:
    """Restituisce il tetto ASIN per singolo store (8 per IT, 4 per FR/DE/ES)."""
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
    """Legge gli ASIN salvati per uno specifico store (con fallback retrocompatibile su asins)."""
    st = store.upper()
    ignored = {a.upper() for a in (product.get("ignored_asins") or []) if a}
    by_store = product.get("asins_by_store")
    if isinstance(by_store, dict):
        raw = by_store.get(st) or by_store.get(store) or []
    else:
        raw = product.get("asins") or []
    return [
        a.upper()
        for a in dict.fromkeys(raw)
        if a and a.upper() not in ignored
    ]


def month_key(now_ts: float) -> str:
    return datetime.fromtimestamp(float(now_ts), tz=timezone.utc).strftime("%Y-%m")


def get_proxy_budget(
    state: dict,
    settings: dict,
    now_ts: float,
    is_manual: bool = False,
) -> ProxyBudget:
    """Calcola il budget proxy disponibile per la run corrente con reset automatico mensile."""
    cur_month = month_key(now_ts)
    enabled = bool(settings.get("proxy_enabled", True))
    usage = state.get("proxy_usage") if isinstance(state.get("proxy_usage"), dict) else {}
    count = int(usage.get("count") or 0) if usage.get("month") == cur_month else 0

    if not enabled:
        return ProxyBudget(
            enabled=False,
            month=cur_month,
            monthly_count=count,
            monthly_limit=PROXY_MONTHLY_LIMIT,
            allowed=False,
            allow_discovery=False,
            run_limit=0,
        )

    hard_cap = PROXY_MONTHLY_LIMIT if is_manual else PROXY_AUTO_CAP
    if count >= hard_cap:
        return ProxyBudget(
            enabled=True,
            month=cur_month,
            monthly_count=count,
            monthly_limit=PROXY_MONTHLY_LIMIT,
            allowed=False,
            allow_discovery=False,
            run_limit=0,
        )

    allow_discovery = count < PROXY_DISCOVERY_CAP or (is_manual and count < PROXY_MONTHLY_LIMIT)
    run_limit = MAX_PROXY_PER_RUN if count < PROXY_DISCOVERY_CAP else MAX_PROXY_PER_RUN_LOW
    run_limit = min(run_limit, hard_cap - count)

    return ProxyBudget(
        enabled=True,
        month=cur_month,
        monthly_count=count,
        monthly_limit=PROXY_MONTHLY_LIMIT,
        allowed=run_limit > 0,
        allow_discovery=allow_discovery,
        run_limit=max(0, run_limit),
    )


def record_proxy_call(state: dict, now_ts: float, calls: int = 1) -> int:
    """Incrementa il contatore mensile del proxy in state['proxy_usage'], azzerando al cambio mese."""
    cur_month = month_key(now_ts)
    usage = state.get("proxy_usage") if isinstance(state.get("proxy_usage"), dict) else {}
    prev_count = int(usage.get("count") or 0) if usage.get("month") == cur_month else 0
    new_count = max(0, prev_count + int(calls))
    state["proxy_usage"] = {
        "month": cur_month,
        "count": new_count,
    }
    return new_count


def try_consume_proxy_call(
    state: dict,
    now_ts: float,
    is_manual: bool = False,
    calls: int = 1,
) -> bool:
    """Verifica il tetto mensile e consuma atomicamente le chiamate prima della richiesta HTTP."""
    step = int(calls)
    if step <= 0:
        return True
    cur_month = month_key(now_ts)
    usage = state.get("proxy_usage") if isinstance(state.get("proxy_usage"), dict) else {}
    prev_count = int(usage.get("count") or 0) if usage.get("month") == cur_month else 0
    hard_cap = PROXY_MONTHLY_LIMIT if is_manual else PROXY_AUTO_CAP
    if prev_count + step > hard_cap:
        return False
    state["proxy_usage"] = {
        "month": cur_month,
        "count": prev_count + step,
    }
    return True


def pause_duration_sec(no_price_count: int, is_pinned: bool = False) -> int:
    """Restituisce la durata della pausa in secondi (6 ore dopo 2 vuoti; 0 se fissato)."""
    if is_pinned or no_price_count < 2:
        return 0
    return COOLDOWN_NO_PRICE_SEC


def is_in_cooldown(entry: dict | None, now_ts: float, is_pinned: bool = False) -> bool:
    """Verifica se la coppia (ASIN, store) è attualmente in cooldown."""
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
    use_proxy: bool | None = None,
) -> dict:
    """Aggiorna ultimo_tentativo, contatore vuoti e flag use_proxy per (prodotto, store, ASIN)."""
    key = stat_key(product_id, store, asin)
    prev = asin_stats.get(key) if isinstance(asin_stats.get(key), dict) else {}
    no_price = 0 if has_price else int(prev.get("no_price") or 0) + 1
    updated: dict = {
        "last_attempt": float(now_ts),
        "no_price": no_price,
    }
    resolved_proxy = bool(prev.get("use_proxy")) if use_proxy is None else bool(use_proxy)
    if resolved_proxy:
        updated["use_proxy"] = True
    asin_stats[key] = updated
    return updated


def count_paused_asins(
    products: list[dict],
    asin_stats: dict,
    now_ts: float,
) -> dict[str, int]:
    """Conta per ogni store quanti ASIN attivi (non fissati) sono attualmente in cooldown."""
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
                if asin in pinned:
                    continue
                if is_in_cooldown(asin_stats.get(stat_key(pid, st, asin)), now_ts, is_pinned=False):
                    counts[st] += 1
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


def _last_discovery_ts(last_disc_map: dict, pid: str, store: str) -> float:
    st_key = f"{pid}_{store.upper()}"
    if st_key in last_disc_map:
        return float(last_disc_map.get(st_key) or 0.0)
    return float(last_disc_map.get(pid) or 0.0)


def build_plan(
    products: list[dict],
    stores_map: dict,
    state: dict,
    old_items: dict,
    settings: dict,
    now_ts: float,
    discovery_queries_fn: Callable[[dict], list[str]] | None = None,
) -> PlanResult:
    """Costruisce la coda globale round-robin (store, prodotto, ASIN) isolata per singolo store."""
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

    force_discover_pid = state.get("discover") or settings.get("pending_discover")
    is_manual_run = bool(force_discover_pid or state.get("manual_scan") or settings.get("pending_scan"))
    budget = get_proxy_budget(state, settings, now_ts, is_manual=is_manual_run)
    proxy_slots_left = budget.run_limit

    last_disc_map = state.get("last_discovery") or {}
    last_proxy_disc_map = state.get("last_proxy_discovery") or {}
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
        all_saved_across_stores = {
            a for s in p_stores for a in get_store_asins(p, s)
        }
        is_manual_disc = force_discover_pid == pid

        search_jobs: list[Job] = []
        per_store_check_queues: list[list[Job]] = []

        for store in p_stores:
            st = store.upper()
            cap = store_cap(st, settings)
            store_saved = get_store_asins(p, st)
            store_saved_set = set(store_saved)
            store_pinned = [
                a for a in pinned
                if a in store_saved_set or a not in all_saved_across_stores
            ]

            healthy_saved = [
                a for a in store_saved
                if a in pinned_set
                or int((asin_stats.get(stat_key(pid, st, a)) or {}).get("no_price") or 0) < 2
            ]

            # 1. Discovery isolata per singolo store (USA/EU ogni 23h; proxy IT ogni 48h se slot non pieni/sani)
            if len(healthy_saved) < cap or is_manual_disc:
                last_disc = _last_discovery_ts(last_disc_map, pid, st)
                due_free_disc = (now_ts - last_disc) >= DISCOVERY_INTERVAL_SEC
                needs_free_disc = is_manual_disc or len(healthy_saved) == 0 or due_free_disc

                use_proxy_disc = False
                if st == "IT" and budget.allow_discovery and proxy_slots_left >= 2:
                    last_p_disc = float(last_proxy_disc_map.get(pid) or 0.0)
                    due_proxy_disc = (now_ts - last_p_disc) >= PROXY_DISCOVERY_INTERVAL_SEC
                    if is_manual_disc or due_proxy_disc:
                        use_proxy_disc = True

                if needs_free_disc or use_proxy_disc:
                    queries = q_fn(p) or [p["name"]]
                    q_key = f"{pid}_{st}"
                    q_i = int(next_query_idx.get(q_key, 0))
                    chosen_query = queries[q_i % len(queries)]
                    next_query_idx[q_key] = (q_i + 1) % len(queries)
                    if use_proxy_disc:
                        # Riserva almeno 1 chiamata ricerca + 1 verifica /dp/ nel budget della run
                        proxy_slots_left = max(0, proxy_slots_left - 2)
                    search_jobs.append(
                        Job(
                            kind="search",
                            store=st,
                            product_id=pid,
                            query=chosen_query,
                            use_proxy=use_proxy_disc,
                        )
                    )

            # 2. Controllo prezzi /dp/ basato esclusivamente sul catalogo attivo dello store
            pool = list(dict.fromkeys(store_pinned + store_saved))

            eligible: list[str] = []
            for asin in pool:
                is_pin = asin in pinned_set
                if is_in_cooldown(asin_stats.get(stat_key(pid, st, asin)), now_ts, is_pinned=is_pin):
                    continue
                eligible.append(asin)

            def sort_key(asin: str, cur_st: str = st) -> tuple[int, float]:
                tier = 0 if asin in pinned_set else 1
                entry = asin_stats.get(stat_key(pid, cur_st, asin))
                if isinstance(entry, dict) and entry.get("last_attempt") is not None:
                    last_ts = float(entry["last_attempt"])
                else:
                    prev_rec = old_items.get((pid, cur_st, asin)) or {}
                    last_ts = _parse_checked_at_ts(prev_rec.get("checked_at"))
                return (tier, last_ts)

            ranked = sorted(eligible, key=sort_key)[:cap]
            store_checks: list[Job] = []
            for asin in ranked:
                entry = asin_stats.get(stat_key(pid, st, asin))
                # Al rientro dal cooldown di 6 ore (no_price >= 2), riprova prima da IP USA gratuito
                was_in_cooldown = isinstance(entry, dict) and int(entry.get("no_price") or 0) >= 2
                wants_proxy = (
                    st == "IT"
                    and isinstance(entry, dict)
                    and bool(entry.get("use_proxy"))
                    and not was_in_cooldown
                )
                job_proxy = False
                if wants_proxy and budget.allowed and proxy_slots_left > 0:
                    job_proxy = True
                    proxy_slots_left -= 1
                store_checks.append(
                    Job(
                        kind="check",
                        store=st,
                        product_id=pid,
                        asin=asin,
                        use_proxy=job_proxy,
                    )
                )
            per_store_check_queues.append(store_checks)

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
        proxy_budget=budget,
    )