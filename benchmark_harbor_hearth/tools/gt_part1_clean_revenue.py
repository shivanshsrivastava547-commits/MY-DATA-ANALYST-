"""Ground truth part 1: clean all tables, data-quality audit, revenue metrics."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = ROOT / "tools" / "_state"

COUNTRY_MAP = {
    "US": "US", "USA": "US", "UNITED STATES": "US", "U.S.": "US",
    "UK": "UK", "UNITED KINGDOM": "UK", "GB": "UK",
    "DE": "DE", "GERMANY": "DE", "DEUTSCHLAND": "DE",
    "CA": "CA", "CANADA": "CA", "FR": "FR", "FRANCE": "FR",
}
CHANNEL_MAP = {
    "google ads": "Google Ads", "google": "Google Ads",
    "meta": "Meta", "meta ads": "Meta", "facebook": "Meta", "facebook ads": "Meta",
    "tiktok": "TikTok", "tiktok ads": "TikTok",
    "email": "Email", "email marketing": "Email",
    "affiliate": "Affiliate", "affiliates": "Affiliate",
    "organic": "Organic", "organic search": "Organic", "seo": "Organic",
    "referral": "Referral", "referrals": "Referral",
    "influencer": "Influencer", "influencer marketing": "Influencer",
}
TIER_MAP = {"bronze": "Bronze", "silver": "Silver", "gold": "Gold"}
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


def pdate(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format="mixed", errors="coerce")


def num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


# ------------------------------------------------------------------ products
products = pd.read_csv(DATA / "products.csv", dtype=str)
products["list_price"] = num(products["list_price"])
products["unit_cost"] = num(products["unit_cost"])
products["launch_dt"] = pdate(products["launch_date"])
products["launch_year"] = products["launch_dt"].dt.year
products["active_flag"] = products["active"].str.strip().str.lower().eq("true")

# ----------------------------------------------------------------- customers
cust_raw = pd.read_csv(DATA / "customers.csv", dtype=str)
cust_raw["email_norm"] = cust_raw["email"].fillna("").str.strip().str.lower()
cust_raw["signup_dt"] = pdate(cust_raw["signup_date"])
cust_raw["invalid_signup"] = cust_raw["signup_dt"].isna()
cust_raw["country_norm"] = cust_raw["country"].fillna("").str.strip().str.upper().map(COUNTRY_MAP)
cust_raw["channel_norm"] = cust_raw["acquisition_channel"].fillna("").str.strip().str.lower().map(CHANNEL_MAP)
tier_raw = cust_raw["loyalty_tier"].fillna("").str.strip()
cust_raw["tier_norm"] = tier_raw.str.lower().map(TIER_MAP).fillna("Unknown")

cust_sorted = cust_raw.sort_values(["email_norm", "invalid_signup", "signup_dt", "customer_id"],
                                   na_position="last")
dedup = cust_sorted.drop_duplicates("email_norm", keep="first").copy()
email_to_kept = dict(zip(dedup["email_norm"], dedup["customer_id"]))
id_map = dict(zip(cust_raw["customer_id"], cust_raw["email_norm"].map(email_to_kept)))
valid_ids = set(dedup["customer_id"])

# -------------------------------------------------------------------- orders
orders_raw = pd.read_csv(DATA / "orders.csv", dtype=str)
orders = orders_raw.drop_duplicates().copy()
orders["order_dt"] = pdate(orders["order_date"])
orders = orders[orders["order_dt"].notna()].copy()
orders["month"] = orders["order_dt"].dt.strftime("%Y-%m")
orders["currency_norm"] = orders["currency"].fillna("USD").str.strip().str.upper()
orders["shipping_num"] = num(orders["shipping_fee"]).fillna(0.0)
orders["customer_mapped"] = orders["customer_id"].map(id_map).fillna(orders["customer_id"])
orders["is_orphan"] = ~orders["customer_mapped"].isin(valid_ids)
orders["sales_channel_norm"] = orders["sales_channel"].fillna("").str.strip().str.title()
promo = orders["promo_code"].fillna("").str.strip()
orders["promo_norm"] = promo.where(~promo.str.upper().isin(["", "N/A", "NONE"]), "").str.upper()

# --------------------------------------------------------------------- items
items_raw = pd.read_csv(DATA / "order_items.csv", dtype=str)
items_raw["qty"] = num(items_raw["quantity"])
items_raw["price"] = num(items_raw["unit_price"])
items_raw["discount"] = num(items_raw["discount_pct"])
items_raw["discount_missing"] = items_raw["discount"].isna()
items_raw["discount"] = items_raw["discount"].fillna(0.0)
bad = (
    items_raw["qty"].isna() | (items_raw["qty"] <= 0)
    | items_raw["price"].isna() | (items_raw["price"] <= 0)
    | ~items_raw["product_id"].isin(products["product_id"])
    | (items_raw["discount"] < 0) | (items_raw["discount"] > 100)
)
dq_items = {
    "rows": int(len(items_raw)),
    "invalid_rows": int(bad.sum()),
    "nonpositive_or_blank_qty": int((items_raw["qty"].isna() | (items_raw["qty"] <= 0)).sum()),
    "zero_or_blank_price": int((items_raw["price"].isna() | (items_raw["price"] <= 0)).sum()),
    "unknown_product": int((~items_raw["product_id"].isin(products["product_id"])).sum()),
    "blank_discount": int(items_raw["discount_missing"].sum()),
}
items = items_raw[~bad].copy()

fx = pd.read_csv(DATA / "fx_rates.csv", dtype=str)
fx["currency_norm"] = fx["currency"].str.upper()
fx["rate"] = num(fx["rate_to_usd"])
fxmap = fx.set_index(["month", "currency_norm"])["rate"]

order_cols = ["order_id", "customer_mapped", "order_dt", "month", "status", "currency_norm",
              "shipping_num", "sales_channel_norm", "promo_norm", "is_orphan"]
items = items.merge(orders[order_cols], on="order_id", how="inner")
items = items.merge(products[["product_id", "product_name", "category", "subcategory",
                              "unit_cost", "launch_year"]], on="product_id", how="left")
items["rate"] = [fxmap.get((m, c), np.nan) for m, c in zip(items["month"], items["currency_norm"])]
items["gross_local"] = items["qty"] * items["price"]
items["net_local"] = items["gross_local"] * (1 - items["discount"] / 100)
items["net_usd"] = items["net_local"] * items["rate"]
items["gross_usd"] = items["gross_local"] * items["rate"]
items["cogs_usd"] = items["qty"] * items["unit_cost"] * items["rate"]
items["is_completed"] = items["status"] == "completed"
items["is_returned"] = items["status"] == "returned"
items["is_refunded"] = items["status"] == "refunded"
items["is_in_scope"] = items["status"].isin(["completed", "returned", "refunded"])

orders["rate"] = [fxmap.get((m, c), np.nan) for m, c in zip(orders["month"], orders["currency_norm"])]
item_rev = items.groupby("order_id")["net_usd"].sum()
orders["item_rev_usd"] = orders["order_id"].map(item_rev).fillna(0.0)
orders["shipping_usd"] = orders["shipping_num"] * orders["rate"]
orders["revenue_usd"] = np.where(orders["status"] == "completed",
                                 orders["item_rev_usd"] + orders["shipping_usd"], 0.0)
order_qty = items.groupby("order_id")["qty"].sum()
orders["total_qty"] = orders["order_id"].map(order_qty).fillna(0)
orders["is_bulk"] = orders["total_qty"] >= 20

# --------------------------------------------------------------- data quality
dq_customers = {
    "rows": int(len(cust_raw)),
    "duplicate_rows": int(len(cust_raw) - len(dedup)),
    "unique_customers": int(len(dedup)),
    "duplicate_share_pct": round((len(cust_raw) - len(dedup)) / len(cust_raw) * 100, 2),
    "invalid_signup_dates": int(cust_raw["invalid_signup"].sum()),
    "raw_country_values": int(cust_raw["country"].nunique()),
    "canonical_countries": 5,
    "raw_channel_values": int(cust_raw["acquisition_channel"].nunique()),
    "canonical_channels": 8,
    "raw_tier_values": int(cust_raw["loyalty_tier"].nunique(dropna=True)),
    "missing_tier": int(cust_raw["loyalty_tier"].isna().sum()),
    "missing_age": int(cust_raw["age"].isna().sum()),
    "sentinel_age_999": int((cust_raw["age"] == "999").sum()),
    "sentinel_age_0": int((cust_raw["age"] == "0").sum()),
}
tickets_raw = pd.read_csv(DATA / "support_tickets.csv", dtype=str)
dq_orders = {
    "rows": int(len(orders_raw)),
    "exact_duplicate_rows": int(orders_raw.duplicated().sum()),
    "unique_orders": int(len(orders)),
    "invalid_order_dates": int(len(orders_raw.drop_duplicates()) - len(orders)),
    "orphan_orders": int(orders["is_orphan"].sum()),
    "orphan_share_pct": round(orders["is_orphan"].mean() * 100, 2),
    "blank_currency": int(orders_raw["currency"].isna().sum()),
    "blank_shipping_fee": int(orders_raw["shipping_fee"].isna().sum()),
    "currency_mix": orders["currency_norm"].value_counts().to_dict(),
    "status_mix": orders["status"].value_counts().to_dict(),
}
dq = {
    "customers": dq_customers, "orders": dq_orders, "items": dq_items,
    "tickets": {"rows": int(len(tickets_raw)),
                "invalid_created_at": int(pdate(tickets_raw["created_at"]).isna().sum()),
                "missing_resolution_hours": int(tickets_raw["resolution_hours"].isna().sum()),
                "missing_csat": int(tickets_raw["csat"].isna().sum())},
    "products": {"rows": int(len(products)), "inactive": int((~products["active_flag"]).sum())},
    "fx_rows": int(len(fx)), "spend_rows": int(len(pd.read_csv(DATA / "marketing_spend.csv"))) ,
}

# -------------------------------------------------------------------- revenue
completed = orders[orders["status"] == "completed"].copy()
monthly = []
all_months = [f"{y}-{m:02d}" for y in (2023, 2024, 2025) for m in range(1, 13)]
mrev = completed.groupby("month")["revenue_usd"].sum()
mord = completed.groupby("month")["order_id"].count()
for mth in all_months:
    rev = float(mrev.get(mth, 0.0))
    n = int(mord.get(mth, 0))
    monthly.append({"month": mth, "revenue_usd": round(rev, 2), "orders": n,
                    "aov": round(rev / n, 2) if n else 0.0})

annual = {}
for y in (2023, 2024, 2025):
    sub = completed[completed["month"].str.startswith(str(y))]
    annual[str(y)] = {"revenue_usd": round(float(sub["revenue_usd"].sum()), 2),
                      "orders": int(len(sub)),
                      "aov": round(float(sub["revenue_usd"].sum()) / max(1, len(sub)), 2)}
annual["yoy_2024_pct"] = round((annual["2024"]["revenue_usd"] / annual["2023"]["revenue_usd"] - 1) * 100, 1)
annual["yoy_2025_pct"] = round((annual["2025"]["revenue_usd"] / annual["2024"]["revenue_usd"] - 1) * 100, 1)

halves = {}
for y in (2024, 2025):
    for h, months in (("H1", [1, 2, 3, 4, 5, 6]), ("H2", [7, 8, 9, 10, 11, 12])):
        sub = completed[completed["order_dt"].dt.year.eq(y) & completed["order_dt"].dt.month.isin(months)]
        halves[f"{y}_{h}"] = round(float(sub["revenue_usd"].sum()), 2)
halves["h2_2025_vs_h2_2024_pct"] = round((halves["2025_H2"] / halves["2024_H2"] - 1) * 100, 1)
halves["h1_2025_vs_h1_2024_pct"] = round((halves["2025_H1"] / halves["2024_H1"] - 1) * 100, 1)
for y in (2024, 2025):
    q4 = completed[completed["order_dt"].dt.year.eq(y) & completed["order_dt"].dt.month.isin([10, 11, 12])]
    halves[f"q4_share_{y}_pct"] = round(float(q4["revenue_usd"].sum()) / annual[str(y)]["revenue_usd"] * 100, 1)

returns = orders[orders["status"].isin(["completed", "returned", "refunded"])]
ret_orders = returns[returns["status"].isin(["returned", "refunded"])]
bulk = completed[completed["is_bulk"]]
revenue = {
    "monthly": monthly,
    "annual": annual,
    "halves": halves,
    "completed_orders": int(len(completed)),
    "aov_usd": round(float(completed["revenue_usd"].sum()) / len(completed), 2),
    "return_refund_rate_pct": round(len(ret_orders) / len(returns) * 100, 1),
    "returned_orders": int((returns["status"] == "returned").sum()),
    "refunded_orders": int((returns["status"] == "refunded").sum()),
    "cancelled_orders": int((orders["status"] == "cancelled").sum()),
    "pending_orders": int((orders["status"] == "pending").sum()),
    "bulk_orders": int(len(bulk)),
    "bulk_revenue_usd": round(float(bulk["revenue_usd"].sum()), 2),
    "bulk_revenue_share_pct": round(float(bulk["revenue_usd"].sum()) / float(completed["revenue_usd"].sum()) * 100, 1),
    "bulk_avg_order_value": round(float(bulk["revenue_usd"].mean()), 2),
    "top_months": sorted(
        [{"month": m["month"], "revenue_usd": m["revenue_usd"]} for m in monthly],
        key=lambda x: -x["revenue_usd"])[:3],
}

out = {"dq": dq, "revenue": revenue}
(ROOT / "tools" / "_state" / "gt_part1.json").write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
state = {"dedup": dedup, "orders": orders, "items": items, "products": products, "fx": fx}
import pickle
with open(STATE / "clean.pkl", "wb") as fh:
    pickle.dump(state, fh)

print("DQ customers:", {k: dq_customers[k] for k in ("rows", "duplicate_rows", "unique_customers", "invalid_signup_dates")})
print("DQ orders:", {k: dq_orders[k] for k in ("rows", "exact_duplicate_rows", "unique_orders", "invalid_order_dates", "orphan_orders", "orphan_share_pct")})
print("DQ items:", dq_items)
print("annual:", annual)
print("halves:", halves)
print("bulk:", revenue["bulk_orders"], revenue["bulk_revenue_usd"], revenue["bulk_revenue_share_pct"])
print("return/refund rate:", revenue["return_refund_rate_pct"], "AOV:", revenue["aov_usd"])
