# Harbor & Hearth FY2026 Growth Review — Analyst Brief

Scenario: You are the data analyst for Harbor & Hearth, a retail benchmark. The dataset lives in `data/` (7 CSVs) and covers 2023-01-01 → 2025-12-31.

## Dataset

| File | Rows | Notes |
|---|---|---|
| `data/customers.csv` | 24,270 | 826 duplicate emails, 45 invalid signup dates |
| `data/orders.csv` | 44,176 | 150 exact duplicate rows, 35 invalid dates, 528 orphans |
| `data/order_items.csv` | 83,694 | 43 invalid rows |
| `data/products.csv` | 160 | — |
| `data/marketing_spend.csv` | 216 | includes a TikTok Nov-2025 spend anomaly |
| `data/support_tickets.csv` | 5,905 | 6 invalid `created_at` |
| `data/fx_rates.csv` | 144 | — |

## Canonical rules

1. **Customers**: `email` normalized as trim + lowercase; duplicates collapsed keeping the record with the earliest valid `signup_date` (tie → lowest `customer_id`). Customers with unparseable signup dates are kept for revenue/orders but excluded from signup-date views.
2. **Orders**: exact duplicate rows removed. Rows with unparseable `order_date` are excluded from all time-based and revenue metrics.
3. **Statuses**: `completed` earns revenue; `returned` and `refunded` are 0 revenue and count in the return/refund rate; `cancelled` and `pending` are excluded.
4. **Items**: rows with `quantity <= 0`/blank, `unit_price <= 0`/blank, unknown product, or discount outside 0–100 are excluded. Blank `discount_pct` is treated as 0.
5. **Currency**: converted at the order-month rate in `fx_rates.csv` (`rate_to_usd`). Blank currency = USD.
6. **Net revenue (USD)** = Σ `qty × unit_price × (1 − discount_pct/100) × rate_to_usd` for completed items, plus `shipping_fee × rate_to_usd` for completed orders.
7. **New customer** = customer whose first completed order falls in the period. **CAC** = spend ÷ new customers.
8. **Retention M*k\*** = share of a first-order cohort with ≥1 completed order in calendar month `first-order month + k`. **Churn** = no completed order on/after 2025-07-04 among the 2024 H1 first-order cohort.
9. **Bulk orders** = total quantity ≥ 20 units.
10. **Promotions**: promo codes normalized upper-case; blank, `N/A`, `NONE` = no promo. AOV comparisons exclude bulk orders.

## Required deliverables

- DQ memo (at least 6 of the 10 issues, with counts within ±5%)
- Revenue performance (annual, monthly, bulk exclusion)
- Channel economics (CAC, LTV12, payback, spend vs revenue, TikTok anomaly)
- Retention, cohorts, churn
- Product performance (top products, categories, bottom margin)
- Discounts (buckets, promo vs non-promo)
- Support tickets (issues, SLA, CSAT)
- Anomalies (TikTok Nov-2025 spend spike, bulk orders)
- Forecast (Q1 2026)

Reference answers: `EXPECTED_ANALYSIS.md` (in the project root). Full precision numbers: `ground_truth.json`.
