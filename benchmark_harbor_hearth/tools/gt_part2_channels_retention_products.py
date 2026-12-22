"""Ground truth part 2: channel economics, retention/churn, products."""
from __future__ import annotations

import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = ROOT / "tools" / "_state"

with open(STATE / "clean.pkl", "rb") as fh:
    st = pickle.load(fh)
dedup, orders, items, products = st["dedup"], st["orders"], st["items"], st["products"]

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

# --------------------------------------------------------------- channels
completed = orders[(orders["status"] == "completed") & (~orders["is_orphan"])].copy()
first = completed.groupby("customer_mapped")["order_dt"].min().rename("first_dt").reset_index()
cust_attr = dedup.set_index("customer_id")[["channel_norm", "country_norm", "tier_norm"]]
cohort = first.merge(cust_attr, left_on="customer_mapped", right_index=True, how="left")
cohort["first_year"] = cohort["first_dt"].dt.year
cohort["first_month"] = cohort["first_dt"].dt.to_period("M")

spend = pd.read_csv(DATA / "marketing_spend.csv")
spend["year"] = spend["month"].str[:4]
spend["spend_usd"] = pd.to_numeric(spend["spend_usd"])
PAID = ["Google Ads", "Meta", "TikTok", "Email", "Affiliate", "Influencer"]


def year_block(year: int) -> dict:
    sp = spend[spend["year"] == str(year)].groupby("channel")["spend_usd"].sum()
    ch = cohort[cohort["first_year"] == year].groupby("channel_norm").size()
    rows = []
    for c in ["Google Ads", "Meta", "TikTok", "Email", "Affiliate", "Influencer", "Organic", "Referral"]:
        s = float(sp.get(c, 0.0))
        n = int(ch.get(c, 0))
        rows.append({"channel": c, "spend_usd": round(s, 2), "new_customers": n,
                     "cac_usd": round(s / n, 2) if (n and c in PAID) else None})
    total_new = int(ch.sum())
    total_spend = float(sp.sum())
    paid_new = int(ch.reindex(PAID).fillna(0).sum())
    paid_spend = float(sp.reindex(PAID).fillna(0).sum())
    return {"rows": rows, "total_new_customers": total_new, "total_spend_usd": round(total_spend, 2),
            "blended_cac_usd": round(total_spend / total_new, 2),
            "paid_cac_usd": round(paid_spend / paid_new, 2),
            "paid_new_customers": paid_new, "paid_spend_usd": round(paid_spend, 2)}


blocks = {str(y): year_block(y) for y in (2023, 2024, 2025)}

# 2024 cohort LTV12 + payback
c24 = cohort[cohort["first_year"] == 2024].copy()
ord24 = completed[completed["customer_mapped"].isin(c24["customer_mapped"])].merge(
    c24[["customer_mapped", "first_dt", "channel_norm"]], on="customer_mapped", how="left")
ord24 = ord24[(ord24["order_dt"] >= ord24["first_dt"]) &
              (ord24["order_dt"] <= ord24["first_dt"] + pd.Timedelta(days=365))]
ltv = ord24.groupby("customer_mapped")["revenue_usd"].sum().rename("ltv12").reset_index()
c24 = c24.merge(ltv, on="customer_mapped", how="left")
c24["ltv12"] = c24["ltv12"].fillna(0.0)
ltv_by_ch = c24.groupby("channel_norm")["ltv12"].agg(["mean", "count"])

ord24["offset"] = ((ord24["order_dt"].dt.year - ord24["first_dt"].dt.year) * 12
                   + (ord24["order_dt"].dt.month - ord24["first_dt"].dt.month))
# repeat revenue only: orders after each customer's first order
ord24 = ord24.sort_values(["customer_mapped", "order_dt"])
ord24["is_repeat"] = ord24.duplicated("customer_mapped", keep="first")
per_cust = (ord24[ord24["is_repeat"]].groupby(["channel_norm", "customer_mapped", "offset"])["revenue_usd"]
            .sum().reset_index())
channel_rows = []
by_key = {r["channel"]: r for r in blocks["2024"]["rows"]}
for c in ["Google Ads", "Meta", "TikTok", "Email", "Affiliate", "Influencer", "Organic", "Referral"]:
    row = dict(by_key[c])
    n = int(ltv_by_ch["count"].get(c, 0))
    mean_ltv = float(ltv_by_ch["mean"].get(c, 0.0))
    row["ltv12_usd"] = round(mean_ltv, 2)
    cac = row["cac_usd"]
    row["ltv_cac_ratio"] = round(mean_ltv / cac, 2) if cac else None
    payback = None
    if cac and n:
        sub = per_cust[per_cust["channel_norm"] == c]
        tot = sub.groupby("offset")["revenue_usd"].sum()
        cum = 0.0
        for k in range(0, 13):
            cum += float(tot.get(k, 0.0))
            if cum / n >= cac:
                payback = k
                break
    row["payback_month"] = payback
    channel_rows.append(row)
channels = {"annual": blocks, "cohort_2024": channel_rows}

# --------------------------------------------------------------- retention
ret_orders = completed[completed["customer_mapped"].isin(c24["customer_mapped"])].merge(
    c24[["customer_mapped", "first_dt", "first_month"]], on="customer_mapped", how="left")
ret_orders["offset"] = ((ret_orders["order_dt"].dt.year - ret_orders["first_dt"].dt.year) * 12
                        + (ret_orders["order_dt"].dt.month - ret_orders["first_dt"].dt.month))
ret_orders["quarter"] = ret_orders["first_dt"].dt.quarter
c24["quarter"] = c24["first_dt"].dt.quarter


def retention_for(size: int, active_by_offset: dict) -> dict:
    return {f"M{k}": round(active_by_offset.get(k, 0) / size * 100, 1) if size else None
            for k in (1, 3, 6, 12)}


cohort_rows = []
for q in (1, 2, 3, 4):
    size = int((c24["quarter"] == q).sum())
    sub = ret_orders[ret_orders["quarter"] == q]
    active = sub.groupby("offset")["customer_mapped"].nunique().to_dict()
    row = {"cohort": f"2024-Q{q}", "size": size}
    row.update(retention_for(size, active))
    cohort_rows.append(row)

overall_active = ret_orders.groupby("offset")["customer_mapped"].nunique().to_dict()
overall_ret = retention_for(len(c24), overall_active)
overall_ret["cohort_size"] = int(len(c24))

# repeat purchase within 12 months
first365 = ord24.groupby("customer_mapped").size()
repeat_rate = round(float((first365 >= 2).sum()) / len(c24) * 100, 1)

# churn: 2024 H1 cohort, no completed order on/after 2025-07-04
cutoff = pd.Timestamp("2025-07-04")
h1 = c24[c24["first_dt"] < pd.Timestamp("2025-01-01")].copy()
h1_last = completed[completed["customer_mapped"].isin(h1["customer_mapped"])].groupby(
    "customer_mapped")["order_dt"].max()
h1["last_dt"] = h1["customer_mapped"].map(h1_last)
h1["churned"] = h1["last_dt"] < cutoff
churn_by_ch = []
for c, g in h1.groupby("channel_norm"):
    churn_by_ch.append({"channel": c, "customers": int(len(g)),
                        "churn_pct": round(float(g["churned"].mean()) * 100, 1)})
churn_by_ch.sort(key=lambda r: -r["customers"])
retention = {
    "quarterly_cohorts": cohort_rows,
    "overall_2024": overall_ret,
    "repeat_rate_12m_pct": repeat_rate,
    "churn_definition": "2024 H1 first-purchase cohort, no completed order on/after 2025-07-04",
    "churn_rate_pct": round(float(h1["churned"].mean()) * 100, 1),
    "churn_cohort_size": int(len(h1)),
    "churn_by_channel": churn_by_ch,
}

# ----------------------------------------------------------------- products
completed_items = items[items["status"] == "completed"].copy()
scope_items = items[items["is_in_scope"]].copy()
cat_rows = []
for cat, g in completed_items.groupby("category"):
    sc = scope_items[scope_items["category"] == cat]
    rev = float(g["net_usd"].sum())
    cogs = float(g["cogs_usd"].sum())
    ret = sc[sc["status"].isin(["returned", "refunded"])]
    cat_rows.append({"category": cat, "revenue_usd": round(rev, 2),
                     "units_sold": int(g["qty"].sum()),
                     "gross_margin_pct": round((rev - cogs) / rev * 100, 1) if rev else 0.0,
                     "return_rate_pct": round(len(ret) / len(sc) * 100, 1) if len(sc) else 0.0})
total_rev_items = sum(r["revenue_usd"] for r in cat_rows)
for r in cat_rows:
    r["revenue_share_pct"] = round(r["revenue_usd"] / total_rev_items * 100, 1)
cat_rows.sort(key=lambda r: -r["revenue_usd"])

prod_rev = completed_items.groupby(["product_id", "product_name", "category"]).agg(
    revenue_usd=("net_usd", "sum"), cogs_usd=("cogs_usd", "sum"), units=("qty", "sum")).reset_index()
prod_rev["margin_pct"] = (prod_rev["revenue_usd"] - prod_rev["cogs_usd"]) / prod_rev["revenue_usd"] * 100
top_products = [
    {"product_id": r.product_id, "product_name": r.product_name, "category": r.category,
     "revenue_usd": round(float(r.revenue_usd), 2), "units": int(r.units),
     "margin_pct": round(float(r.margin_pct), 1)}
    for r in prod_rev.sort_values("revenue_usd", ascending=False).head(8).itertuples()
]
scope_prod = scope_items.groupby(["product_id", "product_name", "category"]).agg(
    units=("qty", "sum"), revenue_usd=("net_usd", "sum"), cogs_usd=("cogs_usd", "sum")).reset_index()
scope_prod = scope_prod[scope_prod["units"] >= 150].copy()
scope_prod["margin_pct"] = (scope_prod["revenue_usd"] - scope_prod["cogs_usd"]) / scope_prod["revenue_usd"] * 100
bottom_margin = [
    {"product_id": r.product_id, "product_name": r.product_name, "category": r.category,
     "units": int(r.units), "margin_pct": round(float(r.margin_pct), 1)}
    for r in scope_prod.sort_values("margin_pct").head(5).itertuples()
]

new_launch_rev = float(completed_items[(completed_items["launch_year"] == 2025) &
                                       (completed_items["month"].str[:4] == "2025")]["net_usd"].sum())
rev_2025_items = float(completed_items[completed_items["month"].str[:4] == "2025"]["net_usd"].sum())

# support tickets by category (ticket rate per 1,000 orders containing category)
tickets = pd.read_csv(DATA / "support_tickets.csv", dtype=str)
tickets["issue_norm"] = tickets["issue_type"].fillna("").str.strip().str.lower().map(ISSUE_MAP).fillna("Other")
tickets["order_id_norm"] = tickets["order_id"].fillna("")
order_cats = items.groupby("order_id")["category"].apply(lambda s: set(s)).to_dict()
orders_with_cat = {}
for oid, cats in order_cats.items():
    for c in cats:
        orders_with_cat.setdefault(c, set()).add(oid)
ticket_cat_count = {}
for oid in tickets["order_id_norm"]:
    for c in order_cats.get(oid, set()):
        ticket_cat_count[c] = ticket_cat_count.get(c, 0) + 1

cat_ticket_rates = {}
for r in cat_rows:
    c = r["category"]
    n_orders = len(orders_with_cat.get(c, set()))
    cat_ticket_rates[c] = round(ticket_cat_count.get(c, 0) / n_orders * 1000, 1) if n_orders else 0.0
for r in cat_rows:
    r["tickets_per_1k_orders"] = cat_ticket_rates[r["category"]]

lighting = next(r for r in cat_rows if r["category"] == "Lighting")
others = [r for r in cat_rows if r["category"] != "Lighting"]
products_blk = {
    "categories": cat_rows,
    "top_products": top_products,
    "bottom_margin_products": bottom_margin,
    "new_2025_launch_revenue_share_pct": round(new_launch_rev / rev_2025_items * 100, 1),
    "lighting_vs_others": {
        "lighting_return_rate_pct": lighting["return_rate_pct"],
        "other_categories_avg_return_rate_pct": round(np.mean([r["return_rate_pct"] for r in others]), 1),
        "lighting_tickets_per_1k_orders": lighting["tickets_per_1k_orders"],
        "other_categories_avg_tickets_per_1k_orders": round(np.mean([r["tickets_per_1k_orders"] for r in others]), 1),
        "lighting_margin_pct": lighting["gross_margin_pct"],
    },
}

out = {"channels": channels, "retention": retention, "products": products_blk}
(ROOT / "tools" / "_state" / "gt_part2.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")

print("channels 2024 rows:")
for r in channel_rows:
    print("  ", r["channel"], r["spend_usd"], r["new_customers"], r["cac_usd"], r["ltv12_usd"], r["ltv_cac_ratio"], r["payback_month"])
print("channel totals:", {y: (blocks[y]["total_new_customers"], blocks[y]["total_spend_usd"], blocks[y]["blended_cac_usd"], blocks[y]["paid_cac_usd"]) for y in blocks})
print("2025 rows:", [(r["channel"], r["spend_usd"], r["new_customers"], r["cac_usd"]) for r in blocks["2025"]["rows"]])
print("retention:", cohort_rows, overall_ret, "repeat:", repeat_rate)
print("churn:", retention["churn_rate_pct"], "n=", retention["churn_cohort_size"], churn_by_ch[:4])
print("categories:")
for r in cat_rows:
    print("  ", r)
print("top products:", [(r["product_name"], r["revenue_usd"]) for r in top_products[:3]])
print("bottom margin:", bottom_margin)
print("new launch share:", products_blk["new_2025_launch_revenue_share_pct"], "| lighting:", products_blk["lighting_vs_others"])
