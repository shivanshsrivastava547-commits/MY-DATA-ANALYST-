"""Step 1: generate products.csv and customers.csv and save internal state."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from common import (
    CHANNELS_2023, CHANNELS_2024, CHANNELS_2025, COUNTRY_W, COUNTRIES, DATA,
    END, SIGNUP_MONTHS, START, STATE, TIERS, TIER_W, channel_variant,
    country_variant, fmt_date, rng, save_state, weighted_choice,
)

# --------------------------------------------------------------- products
CATEGORY_SPECS = {
    "Home Fragrance": (0.24, {
        "Candles": (18, 52), "Diffusers": (24, 68), "Room Sprays": (12, 30),
    }),
    "Kitchen & Dining": (0.22, {
        "Drinkware": (14, 38), "Dinnerware": (28, 120), "Serveware": (35, 150),
    }),
    "Textiles": (0.19, {
        "Throws": (45, 140), "Cushions": (25, 75), "Bedding": (80, 260),
    }),
    "Lighting": (0.16, {
        "Table Lamps": (60, 240), "String Lights": (18, 45), "Floor Lamps": (120, 320),
    }),
    "Decor": (0.19, {
        "Vases": (20, 90), "Frames": (15, 60), "Mirrors": (70, 280),
    }),
}
CATEGORY_COUNTS = {"Home Fragrance": 39, "Kitchen & Dining": 35, "Textiles": 31,
                   "Lighting": 26, "Decor": 29}
NOUNS = {
    "Candles": ["Candle", "Votive", "Pillar Candle"],
    "Diffusers": ["Diffuser", "Reed Diffuser"],
    "Room Sprays": ["Room Spray", "Linen Spray"],
    "Drinkware": ["Mug", "Tumbler", "Carafe", "Glass Set"],
    "Dinnerware": ["Dinner Plate", "Bowl", "Serving Bowl", "Plate Set"],
    "Serveware": ["Platter", "Tray", "Utensil Set"],
    "Throws": ["Throw Blanket", "Wool Throw"],
    "Cushions": ["Cushion Cover", "Cushion"],
    "Bedding": ["Duvet Cover", "Sheet Set", "Pillowcase Set"],
    "Table Lamps": ["Table Lamp", "Desk Lamp"],
    "String Lights": ["String Lights", "Fairy Lights"],
    "Floor Lamps": ["Floor Lamp", "Arc Lamp"],
    "Vases": ["Vase", "Bud Vase"],
    "Frames": ["Picture Frame", "Photo Frame"],
    "Mirrors": ["Wall Mirror", "Round Mirror"],
}
ADJECTIVES = ["Amber", "Cedar", "Linen", "Sage", "Ivory", "Charcoal", "Terracotta",
              "Copper", "Oak", "Marble", "Woven", "Frosted", "Matte", "Ribbed",
              "Handmade", "Vintage", "Nordic", "Coastal", "Rustic", "Minimal",
              "Stone", "Willow", "Dune", "Slate", "Honey"]
MATERIALS = ["Glass", "Ceramic", "Cotton", "Linen", "Oak", "Metal", "Stoneware",
             "Bamboo", "Velvet", "Clay", "Brass", "Rattan"]

products = []
used_names = set()
pid = 1001
for category, count in CATEGORY_COUNTS.items():
    _, subcats = CATEGORY_SPECS[category]
    sub_names = list(subcats)
    for _ in range(count):
        sub = weighted_choice(sub_names, [1.0] * len(sub_names))
        lo, hi = subcats[sub]
        list_price = round(float(rng.uniform(lo, hi)) + 0.99 - (rng.uniform(0, 1) < 0.5) * 0.5, 2)
        if list_price < lo:
            list_price = round(lo + 0.99, 2)
        cost = round(list_price * float(rng.uniform(0.32, 0.52)), 2)
        if rng.random() < 0.35:
            launch = date(2024, 1, 1) + timedelta(days=int(rng.integers(0, 729)))
        else:
            launch = date(2022, 1, 1) + timedelta(days=int(rng.integers(0, 730)))
        if launch > END:
            launch = date(2025, 1, 1)
        active = rng.random() < 0.88
        for _try in range(20):
            name = f"{weighted_choice(ADJECTIVES, [1] * len(ADJECTIVES))} " \
                   f"{weighted_choice(MATERIALS, [1] * len(MATERIALS))} " \
                   f"{weighted_choice(NOUNS[sub], [1] * len(NOUNS[sub]))}"
            if name not in used_names:
                break
        suffix = 2
        base_name = name
        while name in used_names:
            name = f"{base_name} {suffix}"
            suffix += 1
        used_names.add(name)
        products.append({
            "product_id": f"P-{pid}", "product_name": name, "category": category,
            "subcategory": sub, "unit_cost": cost, "list_price": list_price,
            "launch_date": launch, "active": active,
        })
        pid += 1

prod_df = pd.DataFrame([{
    "product_id": p["product_id"], "product_name": p["product_name"],
    "category": p["category"], "subcategory": p["subcategory"],
    "unit_cost": p["unit_cost"], "list_price": p["list_price"],
    "launch_date": p["launch_date"].isoformat(), "active": "True" if p["active"] else "False",
} for p in products])
prod_df.to_csv(DATA / "products.csv", index=False)
save_state("products", products)

# --------------------------------------------------------------- customers
FIRST = ["Alex", "Jordan", "Taylor", "Morgan", "Jamie", "Casey", "Riley", "Avery",
         "Quinn", "Rowan", "Sasha", "Devon", "Emery", "Finley", "Harper", "Kai",
         "Logan", "Marlow", "Noor", "Ocean", "Parker", "Reese", "Sage", "Tatum",
         "Uma", "Vale", "Wren", "Yuki", "Zion", "Ari", "Bea", "Cruz", "Drew",
         "Eden", "Flynn", "Grey", "Hayden", "Indie", "Jules", "Kit"]
LAST = ["Smith", "Johnson", "Brown", "Garcia", "Miller", "Davis", "Wilson", "Moore",
        "Anderson", "Thomas", "Jackson", "White", "Harris", "Martin", "Thompson",
        "Robinson", "Clark", "Lewis", "Walker", "Young", "Allen", "King", "Wright",
        "Scott", "Green", "Baker", "Adams", "Nelson", "Hill", "Carter", "Mitchell",
        "Perez", "Roberts", "Turner", "Phillips", "Campbell", "Parker", "Evans",
        "Edwards", "Collins", "Stewart", "Morris", "Murphy", "Cook", "Rogers",
        "Morgan", "Peterson", "Cooper", "Reed", "Bailey", "Bell", "Gomez", "Kelly",
        "Howard", "Ward", "Cox", "Diaz", "Richardson", "Wood", "Watson"]
DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "icloud.com", "proton.me"]

customers = []
cust_seq = 10001
for year, month, n in SIGNUP_MONTHS:
    mix = {2023: CHANNELS_2023, 2024: CHANNELS_2024, 2025: CHANNELS_2025}[year]
    for _ in range(n):
        day = int(rng.integers(1, 29))
        signup = date(year, month, day)
        country = weighted_choice(COUNTRIES, COUNTRY_W)
        channel = weighted_choice(list(mix), list(mix.values()))
        tier = weighted_choice(TIERS, TIER_W)
        age = int(max(18, min(78, round(rng.normal(39, 12)))))
        if rng.random() < 0.05:
            age_str = ""
        elif rng.random() < 0.004:
            age_str = "999"
        elif rng.random() < 0.002:
            age_str = "0"
        else:
            age_str = str(age)
        if rng.random() < 0.05:
            opt = ""
        else:
            opt = str(weighted_choice(["True", "true", "Yes", "Y", "1", "False", "false", "No", "N", "0"],
                                      [0.25, 0.10, 0.15, 0.05, 0.03, 0.20, 0.07, 0.10, 0.03, 0.02]))
        email = f"{weighted_choice(FIRST, [1]*len(FIRST)).lower()}." \
                f"{weighted_choice(LAST, [1]*len(LAST)).lower()}{int(rng.integers(1, 999))}@" \
                f"{weighted_choice(DOMAINS, [0.45, 0.22, 0.18, 0.10, 0.05])}"
        if rng.random() < 0.04:
            email = email.upper() if rng.random() < 0.3 else email.title()
        if rng.random() < 0.02:
            email = email + " "
        customers.append({
            "customer_id": f"CUST-{cust_seq}", "email": email, "signup_date": signup,
            "country": country, "channel": channel, "tier": tier, "age": age_str,
            "opt_in": opt, "is_dup": False, "dup_of": None, "dup_id": None,
        })
        cust_seq += 1

# invalid signup dates on customers that will NOT be duplicated
invalid_signup = [c for c in customers if c["signup_date"].year >= 2024]
invalid_idx = set(rng.choice(len(customers), size=45, replace=False).tolist())
# remap to customers from 2024+ to keep 2023 baseline clean
cand_idx = [i for i, c in enumerate(customers) if c["signup_date"].year >= 2024]
invalid_idx = set(rng.choice(cand_idx, size=45, replace=False).tolist())

rows_out = []
for i, c in enumerate(customers):
    signup_str = fmt_date(c["signup_date"])
    if i in invalid_idx:
        signup_str = str(weighted_choice(["N/A", "2025-02-30", "", "unknown"], [0.3, 0.3, 0.2, 0.2]))
    rows_out.append({
        "customer_id": c["customer_id"], "email": c["email"], "signup_date": signup_str,
        "country": country_variant(c["country"]), "acquisition_channel": channel_variant(c["channel"]),
        "loyalty_tier": "" if rng.random() < 0.06 else (
            "N/A" if rng.random() < 0.015 else
            (c["tier"] if rng.random() < 0.8 else c["tier"].lower())),
        "age": c["age"], "marketing_opt_in": c["opt_in"],
    })

# duplicates: 800 re-created CRM records sharing the normalized email
dup_candidates = [i for i, c in enumerate(customers) if i not in invalid_idx]
dup_bases = rng.choice(dup_candidates, size=800, replace=False)
dup_seq = 30001
for bi in dup_bases:
    base = customers[int(bi)]
    dup_signup = base["signup_date"] + timedelta(days=int(rng.integers(30, 400)))
    if dup_signup > END:
        dup_signup = END - timedelta(days=int(rng.integers(1, 20)))
    email = base["email"]
    if rng.random() < 0.5:
        email = email.upper() if rng.random() < 0.4 else email.title()
    if rng.random() < 0.5:
        email = " " + email if rng.random() < 0.3 else email + " "
    rows_out.append({
        "customer_id": f"CUST-{dup_seq}", "email": email, "signup_date": fmt_date(dup_signup),
        "country": country_variant(base["country"]),
        "acquisition_channel": channel_variant(base["channel"]),
        "loyalty_tier": base["tier"] if rng.random() < 0.7 else TIERS[min(2, TIERS.index(base["tier"]) + 1)],
        "age": base["age"],
        "marketing_opt_in": str(weighted_choice(["True", "False", "Yes", "No"], [0.5, 0.3, 0.1, 0.1])),
    })
    base["dup_id"] = f"CUST-{dup_seq}"
    base["dup_signup"] = dup_signup
    dup_seq += 1

pd.DataFrame(rows_out).to_csv(DATA / "customers.csv", index=False)
save_state("customers", customers)
save_state("invalid_signup_ids", [customers[i]["customer_id"] for i in invalid_idx])
print(f"products={len(products)} customers_rows={len(rows_out)} unique={len(customers)} dupes=800")
