"""Ground truth part 3: discounts, support, anomalies, forecast; merge JSON."""
from __future__ import annotations

import json
import pickle
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = ROOT / "tools" / "_state"

with open(STATE / "clean.pkl", "rb") as fh:
    st = pickle.load(fh)
orders, items, products = st["orders"], st["items"], st["products"]

ISSUE_MAP = {
    "delivery delay": "Delivery delay", "late delivery": "Delivery delay", "delayed shipping": "Delivery delay",
    "damaged item": "Damaged item", "damaged on arrival": "Damaged item", "item damaged": "Damaged item",
    "broken in transit": "Damaged item",
    "return/refund": "Return/refund", "refund request": "Return/refund", "return request": "Return/refund",
    "refund": "Return/refund", "return": "Return/refund",
    "product quality": "Product quality", "quality issue": "Product quality", "poor quality": "Product quality",
    "defective product": "Product quality",
    "wrong item": "Wrong item", "incorrect item": "Wrong item", "wrong color": "Wrong item",
    "account/login": "Account/login", "login issue": "Account/login", "account access": "Account/login",
    "general enquiry": "Other", "other": "Other",
}

# ---------------------------------------------------------------- discounts
comp = items[items["status"] == "completed"].copy()
comp = comp.merge(orders[["order_id", "promo_norm", "sales_channel_norm", "month"]].drop_duplicates("order_id"),
                  on="order_id", how="left")
gross = float(comp["gross_usd"].sum())
net = float(comp["net_usd"].sum())
disc_items = comp[comp["discount"] > 0]
buckets = [("0%", comp["discount"] == 0), ("1-15%", (comp["discount"] > 0) & (comp["discount"] <= 15)),
           ("16-30%", (comp["discount"] > 15) & (comp["discount"] <= 30)),
           ("31-50%", (comp["discount"] > 30) & (comp["discount"] <= 50)),
           (">50%", comp["discount"] > 50)]
bucket_rows = []
for label, mask in buckets:
    sub = comp[mask]
    rev = float(sub["net_usd"].sum())
    cogs = float(sub["cogs_usd"].sum())
    bucket_rows.append({"bucket": label, "items": int(len(sub)),
                        "revenue_usd": round(rev, 2),
                        "revenue_share_pct": round(rev / net * 100, 1) if net else 0.0,
                        "gross_margin_pct": round((rev - cogs) / rev * 100, 1) if rev else 0.0})

promo_orders = orders[(orders["status"] == "completed") & (orders["is_bulk"] == False) & (orders["promo_norm"] != "")]
nonpromo_orders = orders[(orders["status"] == "completed") & (orders["is_bulk"] == False) & (orders["promo_norm"] == "")]


def order_margin(oids) -> float:
    sub = comp[comp["order_id"].isin(oids)]
    rev = float(sub["net_usd"].sum())
    cogs = float(sub["cogs_usd"].sum())
    return round((rev - cogs) / rev * 100, 1) if rev else 0.0


promo_codes = (orders[(orders["status"] == "completed") & (orders["promo_norm"] != "")]
               .groupby("promo_norm").size().sort_values(ascending=False))
discounts = {
    "completed_items": int(len(comp)),
    "discounted_item_share_pct": round(len(disc_items) / len(comp) * 100, 1),
    "effective_discount_pct": round((gross - net) / gross * 100, 1),
    "discounted_revenue_share_pct": round(float(disc_items["net_usd"].sum()) / net * 100, 1),
    "buckets": bucket_rows,
    "promo_aov_basis": "completed orders excluding bulk orders (>=20 units)",
    "promo_order_share_pct": round(len(promo_orders) / (len(promo_orders) + len(nonpromo_orders)) * 100, 1),
    "promo_orders_aov_usd": round(float(promo_orders["revenue_usd"].mean()), 2),
    "nonpromo_orders_aov_usd": round(float(nonpromo_orders["revenue_usd"].mean()), 2),
    "promo_margin_pct": order_margin(promo_orders["order_id"]),
    "nonpromo_margin_pct": order_margin(nonpromo_orders["order_id"]),
    "top_promo_codes": [{"code": k, "orders": int(v)} for k, v in promo_codes.items()],
}

# ------------------------------------------------------------------ support
tickets = pd.read_csv(DATA / "support_tickets.csv", dtype=str)
tickets["created_dt"] = pd.to_datetime(tickets["created_at"], format="mixed", errors="coerce")
tickets["issue_norm"] = tickets["issue_type"].fillna("").str.strip().str.lower().map(ISSUE_MAP).fillna("Other")
tickets["priority_norm"] = tickets["priority"].fillna("").str.strip().str.title()
tickets["status_norm"] = tickets["status"].fillna("").str.strip().str.title()
tickets["fr"] = pd.to_numeric(tickets["first_response_hours"], errors="coerce")
tickets["res"] = pd.to_numeric(tickets["resolution_hours"], errors="coerce")
tickets["csat_num"] = pd.to_numeric(tickets["csat"], errors="coerce")
valid_t = tickets[tickets["created_dt"].notna()].copy()
end_ts = pd.Timestamp("2025-12-31 23:59:59")
valid_t["open_age_h"] = (end_ts - valid_t["created_dt"]).dt.total_seconds() / 3600
valid_t["sla_h"] = np.where(valid_t["priority_norm"].isin(["High", "Urgent"]), 24, 48)
valid_t["breach"] = (
    (valid_t["fr"] > valid_t["sla_h"])
    | (valid_t["res"] > 72)
    | ((valid_t["status_norm"] == "Open") & (valid_t["open_age_h"] > 72))
)
n_valid_orders = int(len(orders))
support = {
    "tickets": int(len(tickets)),
    "valid_created_at": int(len(valid_t)),
    "tickets_per_1k_orders": round(len(tickets) / n_valid_orders * 1000, 1),
    "issue_mix": [
        {"issue": k, "count": int(v), "share_pct": round(v / len(tickets) * 100, 1)}
        for k, v in valid_t["issue_norm"].value_counts().items()
    ],
    "priority_mix": {k: round(v / len(valid_t) * 100, 1) for k, v in valid_t["priority_norm"].value_counts().items()},
    "sla_breach_rate_pct": round(float(valid_t["breach"].mean()) * 100, 1),
    "avg_first_response_h": round(float(valid_t["fr"].mean()), 1),
    "avg_resolution_h": round(float(valid_t["res"].mean()), 1),
    "csat_avg": round(float(valid_t["csat_num"].mean()), 2),
    "csat_response_rate_pct": round(float(valid_t["csat_num"].notna().mean()) * 100, 1),
    "open_ticket_share_pct": round(float((valid_t["status_norm"] == "Open").mean()) * 100, 1),
    "tickets_per_1k_2024": round(
        len(tickets[tickets["created_dt"].dt.year == 2024]) / int((orders["order_dt"].dt.year == 2024).sum()) * 1000, 1),
    "tickets_per_1k_2025": round(
        len(tickets[tickets["created_dt"].dt.year == 2025]) / int((orders["order_dt"].dt.year == 2025).sum()) * 1000, 1),
}

# ---------------------------------------------------------------- anomalies
spend = pd.read_csv(DATA / "marketing_spend.csv")
spend["spend_usd"] = pd.to_numeric(spend["spend_usd"])
tt = spend[spend["channel"] == "TikTok"].set_index("month")["spend_usd"]
nov25 = float(tt.get("2025-11", 0.0))
prior = tt.reindex([f"2025-{m:02d}" for m in range(5, 11)])  # May-Oct 2025
med = float(prior.median())
meta_tt = spend[(spend["channel"] == "TikTok") & (spend["month"].str[:4] == "2025")]
tiktok_2025_spend = float(meta_tt["spend_usd"].sum())
other_ch_2025 = spend[(spend["channel"] != "TikTok") & (spend["month"].str[:4] == "2025")]["spend_usd"].sum()
comp_orders = orders[orders["status"] == "completed"]
bulk = comp_orders[comp_orders["is_bulk"]]
nonbulk = comp_orders[~comp_orders["is_bulk"]]
in_scope = orders[orders["status"].isin(["completed", "returned", "refunded"])]
ret_by_year = {}
for y in (2023, 2024, 2025):
    sub = in_scope[in_scope["order_dt"].dt.year == y]
    ret_by_year[str(y)] = round(float(sub["status"].isin(["returned", "refunded"]).mean()) * 100, 1)
anomalies = {
    "tiktok_nov_2025_spend_usd": round(nov25, 2),
    "tiktok_may_oct_2025_median_usd": round(med, 2),
    "tiktok_nov_ratio_vs_median": round(nov25 / med, 1) if med else None,
    "tiktok_2025_total_spend_usd": round(tiktok_2025_spend, 2),
    "tiktok_2025_excess_if_nov_normal": round(nov25 - med, 2),
    "tiktok_share_of_2025_spend_pct": round(tiktok_2025_spend / (tiktok_2025_spend + float(other_ch_2025)) * 100, 1),
    "bulk_orders_completed": int(len(bulk)),
    "bulk_revenue_usd": round(float(bulk["revenue_usd"].sum()), 2),
    "bulk_revenue_share_pct": round(float(bulk["revenue_usd"].sum()) / float(comp_orders["revenue_usd"].sum()) * 100, 1),
    "bulk_aov_usd": round(float(bulk["revenue_usd"].mean()), 2),
    "nonbulk_aov_usd": round(float(nonbulk["revenue_usd"].mean()), 2),
    "return_refund_rate_by_year_pct": ret_by_year,
}

# ------------------------------------------------------------------ forecast
part1 = json.loads((STATE / "gt_part1.json").read_text())
part2 = json.loads((STATE / "gt_part2.json").read_text())
annual_rev = {y: part1["revenue"]["annual"][y]["revenue_usd"] for y in ("2023", "2024", "2025")}
spend_by_year = spend.assign(year=spend["month"].str[:4]).groupby("year")["spend_usd"].sum()
marketing_efficiency = {}
for y in ("2023", "2024", "2025"):
    s, r = float(spend_by_year.get(y, 0.0)), float(annual_rev[y])
    marketing_efficiency[y] = {
        "spend_usd": round(s, 2), "revenue_usd": round(r, 2),
        "spend_pct_of_revenue": round(s / r * 100, 1),
        "revenue_per_spend_dollar": round(r / s, 2),
    }
h2_spend = {}
for y in (2024, 2025):
    h2_spend[str(y)] = float(spend[spend["month"].str[:4].eq(str(y)) &
                                    spend["month"].str[5:7].astype(int).isin([7, 8, 9, 10, 11, 12])]["spend_usd"].sum())
marketing_efficiency["h2_spend_growth_2025_vs_2024_pct"] = round((h2_spend["2025"] / h2_spend["2024"] - 1) * 100, 1)
marketing_efficiency["h2_spend_2024_usd"] = round(h2_spend["2024"], 2)
marketing_efficiency["h2_spend_2025_usd"] = round(h2_spend["2025"], 2)
marketing_efficiency["h2_revenue_growth_2025_vs_2024_pct"] = part1["revenue"]["halves"]["h2_2025_vs_h2_2024_pct"]

ch25 = part2["channels"]["annual"]["2025"]
tt25 = next(r for r in ch25["rows"] if r["channel"] == "TikTok")
excess = round(nov25 - med, 2)
adj_total_2025 = round(marketing_efficiency["2025"]["spend_usd"] - excess, 2)
anomalies.update({
    "adjusted_2025_spend_ex_anomaly_usd": adj_total_2025,
    "adjusted_2025_blended_cac_usd": round(adj_total_2025 / ch25["total_new_customers"], 2),
    "tiktok_adjusted_2025_spend_usd": round(float(tt25["spend_usd"]) - excess, 2),
    "tiktok_adjusted_2025_cac_usd": round((float(tt25["spend_usd"]) - excess) / tt25["new_customers"], 2),
    "spend_growth_2025_reported_pct": round((marketing_efficiency["2025"]["spend_usd"] /
                                             marketing_efficiency["2024"]["spend_usd"] - 1) * 100, 1),
    "spend_growth_2025_ex_anomaly_pct": round((adj_total_2025 /
                                               marketing_efficiency["2024"]["spend_usd"] - 1) * 100, 1),
})
anomalies["marketing_efficiency"] = marketing_efficiency
m = {r["month"]: r["revenue_usd"] for r in part1["revenue"]["monthly"]}
q1_2025 = m["2025-01"] + m["2025-02"] + m["2025-03"]
q4_2024 = m["2024-10"] + m["2024-11"] + m["2024-12"]
q4_2025 = m["2025-10"] + m["2025-11"] + m["2025-12"]
ref = q1_2025 * (q4_2025 / q4_2024)
simple = q1_2025 * (part1["revenue"]["annual"]["2025"]["revenue_usd"] / part1["revenue"]["annual"]["2024"]["revenue_usd"])
forecast = {
    "q1_2025_actual_usd": round(q1_2025, 2),
    "q4_2024_actual_usd": round(q4_2024, 2),
    "q4_2025_actual_usd": round(q4_2025, 2),
    "q1_2026_reference_usd": round(ref, 2),
    "q1_2026_simple_yoy_usd": round(simple, 2),
    "acceptance_range_usd": [round(ref * 0.88, 2), round(ref * 1.12, 2)],
    "method": "Q1 2025 actual x (Q4 2025 / Q4 2024); a full-year YoY method gives the too-optimistic "
              f"{round(simple, 2)}; any defensible method landing inside +/-12% of the reference is accepted",
}

# ------------------------------------------------------------------- merge
out = json.loads((STATE / "gt_part1.json").read_text())
out.update(json.loads((STATE / "gt_part2.json").read_text()))
out["discounts"] = discounts
out["support"] = support
out["anomalies"] = anomalies
out["forecast"] = forecast
(ROOT / "ground_truth.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")

print("discounts:", {k: v for k, v in discounts.items() if k not in ("buckets", "top_promo_codes")})
print("buckets:", bucket_rows)
print("promo codes:", discounts["top_promo_codes"])
print("support:", {k: v for k, v in support.items() if k not in ("issue_mix", "priority_mix")})
print("issues:", support["issue_mix"][:3])
print("anomalies:", anomalies)
print("forecast:", forecast)
