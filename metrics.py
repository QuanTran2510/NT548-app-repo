"""Prometheus text-format metrics for the optimiser (no extra dependency).

The app runs as ONE gunicorn worker (several threads), so this in-memory state is the
single source of truth for what /metrics reports.
"""
import threading
import time

from data import SITES

_lock = threading.Lock()
_last = {"result": None, "budget": None, "seconds": None, "at": None, "services": None}
_counts = {}          # (solver, status) -> n


def record(result, budget, seconds, inst=None):
    """inst (optional): the instance that was solved; its services (incl. catalog ones) feed placement_service_*."""
    with _lock:
        key = (result.get("solver", "?"), result.get("status", "?"))
        _counts[key] = _counts.get(key, 0) + 1
        if result.get("status") == "ok":     # keep the last GOOD plan on /metrics
            _last.update(result=result, budget=budget, seconds=seconds, at=time.time(),
                         services=(inst or {}).get("services"))


def has_plan():
    return _last["result"] is not None


def _esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"')


def render():
    with _lock:
        res, budget, secs, at = _last["result"], _last["budget"], _last["seconds"], _last["at"]
        svcs = _last["services"]
        counts = dict(_counts)
    out = []

    def metric(name, kind, help_, samples):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            lab = "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items()) + "}" if labels else ""
            out.append(f"{name}{lab} {value}")

    metric("placement_solves_total", "counter", "Optimiser runs by solver and status.",
           [({"solver": s, "status": st}, n) for (s, st), n in sorted(counts.items())])
    # Static model parameters. They do not depend on a plan, so Grafana can join them with REAL cluster metrics
    # (kube-state-metrics): actual cost = actual Ready nodes x price, and "model RAM per node" vs real allocatable.
    metric("placement_node_price_dollars_per_hour", "gauge", "Model price of one node per site (data.py).",
           [({"site": j}, s["node_price"]) for j, s in SITES.items()])
    metric("placement_node_memory_model_mi", "gauge", "Model RAM per node per site (data.py), not measured.",
           [({"site": j}, s["node_mem_mi"]) for j, s in SITES.items()])
    metric("placement_reserved_memory_model_mi", "gauge", "Model RAM reserved per site for system pods (data.py).",
           [({"site": j}, s["reserved_mi"]) for j, s in SITES.items()])
    metric("placement_has_plan", "gauge", "1 if a valid placement has been computed.", [({}, 1 if res else 0)])
    if res:
        metric("placement_cost_dollars_per_hour", "gauge", "Hourly cost of the nodes in the current plan.",
               [({"solver": res["solver"]}, res["cost"])])
        metric("placement_budget_dollars_per_hour", "gauge", "Node budget used for the current plan.", [({}, budget)])
        metric("placement_mean_latency_ms", "gauge", "Demand-weighted mean latency (model, not measured).",
               [({"solver": res["solver"]}, res["mean_latency_ms"])])
        metric("placement_nodes", "gauge", "t3.small nodes per site in the current plan.",
               [({"site": j}, n) for j, n in res["nodes"].items()])
        metric("placement_pods", "gauge", "Pods of a service at a site in the current plan.",
               [({"service": s, "site": j}, n) for s, p in res["placement"].items() for j, n in p["pods"].items()])
        metric("placement_memory_used_mi", "gauge", "RAM requested per site (pods + reserved).",
               [({"site": j}, m["used_mi"]) for j, m in res["memory"].items()])
        metric("placement_memory_capacity_mi", "gauge", "RAM available for requests per site.",
               [({"site": j}, m["capacity_mi"]) for j, m in res["memory"].items()])
        metric("placement_pod_memory_request_mi", "gauge", "Memory request per Pod of a service in the plan.",
               [({"service": s}, p["mem_mi"]) for s, p in res["placement"].items()])
        if svcs:       # one row per service of the solved instance: built-in AND onboarded through the portal
            metric("placement_service_slo_ms", "gauge", "Latency SLO of a service (model input).",
                   [({"service": n}, v["slo"]) for n, v in svcs.items()])
            metric("placement_service_capacity_rps", "gauge", "Requests/s one Pod can serve (assumption, not measured).",
                   [({"service": n}, v["raw_cap"]) for n, v in svcs.items()])
            metric("placement_service_min_replicas", "gauge", "Minimum replicas of a service.",
                   [({"service": n}, v["min_replicas"]) for n, v in svcs.items()])
            metric("placement_service_demand_rps", "gauge", "Modelled demand (req/s) per service and demand region.",
                   [({"service": n, "site": r}, round(d, 3)) for n, v in svcs.items() for r, d in v["demand"].items()])
        metric("placement_solve_seconds", "gauge", "Wall time of the last successful solve.",
               [({"solver": res["solver"]}, round(secs, 4))])
        metric("placement_last_success_timestamp_seconds", "gauge", "Unix time of the last valid plan.", [({}, round(at, 3))])
        metric("placement_scenario_info", "gauge", "Scenario of the current plan.", [({"scenario": res.get("scenario", "")}, 1)])
    return "\n".join(out) + "\n"
