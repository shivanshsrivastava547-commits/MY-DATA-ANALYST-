"""Render EXPECTED_ANALYSIS.md part B: products, discounts, support, anomalies, forecast."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GT = json.loads((ROOT / "ground_truth.json").read_text(encoding="utf-8"))
OUT = ROOT / "tools" / "_state" / "expected_b.md"


def money(v):
    return f"${v:,.0f}"


def pct(v, d=1):
    return f"{v:.{d}f}%"


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(lines)


prod = GT["products"]
disc = GT["discounts"]
sup = GT["support"]
an = GT["anomalies"]
fc = GT["forecast"]

L = []

# --- Section 5: Products
L.append("## 5. Products")
L.append("")
L.append("### 5.1 Top products")
L.append(table(
    ["Product", "Category", "Revenue (USD)", "Units", "Margin %"],
    [[f"{p['product_id']} — {p['product_name']}", p["category"], money(p["revenue_usd"]), p["units"], pct(p["margin_pct"])] for p in prod["top_products"]],
))
L.append("")
L.append("### 5.2 Category performance")
L.append(table(
    ["Category", "Units Sold", "Revenue (USD)", "Revenue Share %", "Gross Margin %", "Return Rate %", "Tickets per 1k Orders"],
    [[c["category"], c["units_sold"], money(c["revenue_usd"]), pct(c["revenue_share_pct"]), pct(c["gross_margin_pct"]), pct(c["return_rate_pct"]), pct(c["tickets_per_1k_orders"])] for c in prod["categories"]],
))
L.append("")
L.append("### 5.3 Lighting vs others")
lv = prod["lighting_vs_others"]
L.append(f"- **Lighting** gross margin: {pct(lv['lighting_margin_pct'])}; return rate: {pct(lv['lighting_return_rate_pct'])}; tickets per 1k orders: {pct(lv['lighting_tickets_per_1k_orders'])}")
L.append(f"- Other categories average return rate: {pct(lv['other_categories_avg_return_rate_pct'])}; average tickets per 1k orders: {pct(lv['other_categories_avg_tickets_per_1k_orders'])}")
L.append("")
L.append("### 5.4 Bottom margin products")
L.append(table(
    ["Product", "Category", "Margin %", "Units"],
    [[f"{p['product_id']} — {p['product_name']}", p["category"], pct(p["margin_pct"]), p["units"]] for p in prod["bottom_margin_products"]],
))
L.append("")
L.append(f"- **{pct(prod['new_2025_launch_revenue_share_pct'])}** of total product revenue came from 2025 launches.")

# --- Section 6: Discounts
L.append("")
L.append("## 6. Discounts")
L.append("")
L.append("### 6.1 Summary")
L.append(f"- **{pct(disc['effective_discount_pct'])}** effective discount across completed items")
L.append(f"- **{pct(disc['discounted_item_share_pct'])}** of items are discounted")
L.append(f"- **{pct(disc['discounted_revenue_share_pct'])}** of discounted-item revenue")
L.append(f"- **{pct(disc['promo_order_share_pct'])}** of orders carry a promo")
L.append(f"- Promo orders AOV: ${disc['promo_orders_aov_usd']:,.2f} ({disc['promo_aov_basis']})")
L.append(f"- Non-promo orders AOV: ${disc['nonpromo_orders_aov_usd']:,.2f}")
L.append(f"- Promo margin: {pct(disc['promo_margin_pct'])} vs non-promo margin: {pct(disc['nonpromo_margin_pct'])}")
L.append("")
L.append("### 6.2 Discount buckets")
L.append(table(
    ["Bucket", "Items", "Revenue (USD)", "Revenue Share %", "Gross Margin %"],
    [[b["bucket"], b["items"], money(b["revenue_usd"]), pct(b["revenue_share_pct"]), pct(b["gross_margin_pct"])] for b in disc["buckets"]],
))
L.append("")
L.append("### 6.3 Top promo codes")
L.append(table(["Code", "Orders"], [[c["code"], c["orders"]] for c in disc["top_promo_codes"]]))

# --- Section 7: Support tickets
L.append("")
L.append("## 7. Support tickets")
L.append("")
L.append("### 7.1 Summary")
L.append(f"- {sup['tickets']} tickets ({sup['valid_created_at']} with valid created_at)")
L.append(f"- {sup['tickets_per_1k_orders']} tickets per 1,000 orders")
L.append(f"- Avg first response: {sup['avg_first_response_h']} hours; avg resolution: {sup['avg_resolution_h']} hours")
L.append(f"- CSAT avg: {sup['csat_avg']}; CSAT response rate: {pct(sup['csat_response_rate_pct'])}")
L.append(f"- Open ticket share: {pct(sup['open_ticket_share_pct'])}; SLA breach rate: {pct(sup['sla_breach_rate_pct'])}")
L.append("")
L.append("### 7.2 Issue mix")
L.append(table(["Issue", "Count", "Share %"], [[i["issue"], i["count"], pct(i["share_pct"])] for i in sup["issue_mix"]]))
L.append("")
L.append("### 7.3 Priority mix")
L.append(table(["Priority", "Share %"], [[k, pct(v)] for k, v in sup["priority_mix"].items()]))

# --- Section 8: Anomalies
L.append("")
L.append("## 8. Anomalies")
L.append("")
L.append("### 8.1 TikTok spend anomaly")
L.append(f"- TikTok Nov 2025 spend: {money(an['tiktok_nov_2025_spend_usd'])}")
L.append(f"- May–Oct 2025 median: {money(an['tiktok_may_oct_2025_median_usd'])}")
L.append(f"- Nov / median: {an['tiktok_nov_ratio_vs_median']}")
L.append(f"- TikTok 2025 total spend: {money(an['tiktok_2025_total_spend_usd'])}")
L.append(f"- Excess over normal: {money(an['tiktok_2025_excess_if_nov_normal'])}")
L.append(f"- TikTok share of 2025 spend: {pct(an['tiktok_share_of_2025_spend_pct'])}")
L.append("")
L.append("### 8.2 Bulk orders")
L.append(f"- {an['bulk_orders_completed']} bulk orders; bulk revenue {money(an['bulk_revenue_usd'])} = {pct(an['bulk_revenue_share_pct'])} of revenue")
L.append(f"- Bulk AOV: {money(an['bulk_aov_usd'])}; non-bulk AOV: {money(an['nonbulk_aov_usd'])}")
L.append("")
L.append("### 8.3 Return/refund by year")
L.append(table(["Year", "Return/Refund Rate %"], [[y, pct(v)] for y, v in an["return_refund_rate_by_year_pct"].items()]))
L.append("")
L.append("### 8.4 Marketing efficiency")
L.append(table(
    ["Year", "Spend (USD)", "Revenue (USD)", "Spend % of Revenue", "Revenue per $1 Spend"],
    [[y, money(e["spend_usd"]), money(e["revenue_usd"]), pct(e["spend_pct_of_revenue"]), f"${e['revenue_per_spend_dollar']:.2f}"] for y, e in an["marketing_efficiency"].items() if y in ("2023", "2024", "2025")],
))
me = an["marketing_efficiency"]
L.append(f"- H2 2025 marketing spend grew {pct(me['h2_spend_growth_2025_vs_2024_pct'])} YoY while H2 revenue grew {pct(me['h2_revenue_growth_2025_vs_2024_pct'])}")
L.append(f"- Adjusted 2025 blended CAC: {money(an['adjusted_2025_blended_cac_usd'])}")

# --- Section 9: Forecast
L.append("")
L.append("## 9. Forecast")
L.append("")
L.append("### 9.1 Forecast values")
L.append(f"- Q1 2025 actual: {money(fc['q1_2025_actual_usd'])}")
L.append(f"- Q4 2024 actual: {money(fc['q4_2024_actual_usd'])}")
L.append(f"- Q4 2025 actual: {money(fc['q4_2025_actual_usd'])}")
L.append(f"- Q1 2026 reference: {money(fc['q1_2026_reference_usd'])}")
L.append(f"- Q1 2026 simple YoY: {money(fc['q1_2026_simple_yoy_usd'])}")
L.append(f"- Acceptance range: {money(fc['acceptance_range_usd'][0])} – {money(fc['acceptance_range_usd'][1])} ({fc['method']})")

OUT.write_text("\n".join(L), encoding="utf-8")
print("part B lines:", len("\n".join(L).splitlines()), "chars:", len("\n".join(L)))
