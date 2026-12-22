"""Shared helpers for the Harbor & Hearth benchmark data generator."""
from __future__ import annotations

import pickle
from datetime import date
from pathlib import Path

import numpy as np

SEED = 20260214
rng = np.random.default_rng(SEED)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = ROOT / "tools" / "_state"
DATA.mkdir(parents=True, exist_ok=True)
STATE.mkdir(parents=True, exist_ok=True)

START = date(2023, 1, 1)
END = date(2025, 12, 31)

COUNTRIES = ["US", "UK", "DE", "CA", "FR"]
COUNTRY_W = [0.55, 0.18, 0.12, 0.10, 0.05]
CURRENCY = {"US": "USD", "UK": "GBP", "DE": "EUR", "CA": "CAD", "FR": "EUR"}

CHANNELS_2023 = {
    "Google Ads": 0.26, "Meta": 0.20, "Organic": 0.20, "Email": 0.11,
    "TikTok": 0.08, "Affiliate": 0.08, "Referral": 0.04, "Influencer": 0.03,
}
CHANNELS_2024 = {
    "Google Ads": 0.26, "Meta": 0.21, "Organic": 0.19, "Email": 0.11,
    "TikTok": 0.08, "Affiliate": 0.08, "Referral": 0.04, "Influencer": 0.03,
}
CHANNELS_2025 = {
    "Google Ads": 0.22, "Meta": 0.23, "Organic": 0.16, "Email": 0.10,
    "TikTok": 0.13, "Affiliate": 0.07, "Referral": 0.03, "Influencer": 0.06,
}

TIERS = ["Bronze", "Silver", "Gold"]
TIER_W = [0.55, 0.30, 0.15]

SIGNUP_MONTHS = [
    (2023, 1, 300), (2023, 2, 320), (2023, 3, 350), (2023, 4, 380),
    (2023, 5, 400), (2023, 6, 420), (2023, 7, 450), (2023, 8, 470),
    (2023, 9, 500), (2023, 10, 520), (2023, 11, 540), (2023, 12, 550),
    (2024, 1, 520), (2024, 2, 540), (2024, 3, 600), (2024, 4, 620),
    (2024, 5, 650), (2024, 6, 680), (2024, 7, 700), (2024, 8, 720),
    (2024, 9, 750), (2024, 10, 780), (2024, 11, 900), (2024, 12, 950),
    (2025, 1, 900), (2025, 2, 850), (2025, 3, 880), (2025, 4, 900),
    (2025, 5, 920), (2025, 6, 900), (2025, 7, 850), (2025, 8, 800),
    (2025, 9, 760), (2025, 10, 720), (2025, 11, 700), (2025, 12, 680),
]


def save_state(name: str, obj) -> None:
    with open(STATE / f"{name}.pkl", "wb") as fh:
        pickle.dump(obj, fh)


def load_state(name: str):
    with open(STATE / f"{name}.pkl", "rb") as fh:
        return pickle.load(fh)


def weighted_choice(options, weights):
    w = np.asarray(weights, dtype=float)
    return options[int(rng.choice(len(options), p=w / w.sum()))]


def country_variant(code: str) -> str:
    variants = {
        "US": [("US", 0.60), ("USA", 0.15), ("United States", 0.15), ("U.S.", 0.10)],
        "UK": [("UK", 0.50), ("United Kingdom", 0.30), ("uk", 0.10), ("GB", 0.10)],
        "DE": [("DE", 0.50), ("Germany", 0.30), ("Deutschland", 0.20)],
        "CA": [("CA", 0.60), ("Canada", 0.40)],
        "FR": [("FR", 0.60), ("France", 0.40)],
    }[code]
    return weighted_choice([v for v, _ in variants], [w for _, w in variants])


def channel_variant(name: str) -> str:
    variants = {
        "Google Ads": [("Google Ads", 0.60), ("google ads", 0.15), ("Google", 0.15), ("GOOGLE ADS", 0.10)],
        "Meta": [("Meta", 0.50), ("Meta Ads", 0.25), ("Facebook", 0.15), ("facebook ads", 0.10)],
        "TikTok": [("TikTok", 0.50), ("TikTok Ads", 0.30), ("tiktok", 0.20)],
        "Email": [("Email", 0.60), ("Email Marketing", 0.25), ("email", 0.15)],
        "Affiliate": [("Affiliate", 0.60), ("Affiliates", 0.25), ("affiliate", 0.15)],
        "Organic": [("Organic", 0.50), ("Organic Search", 0.30), ("SEO", 0.20)],
        "Referral": [("Referral", 0.60), ("Referrals", 0.30), ("referral", 0.10)],
        "Influencer": [("Influencer", 0.60), ("Influencer Marketing", 0.25), ("influencer", 0.15)],
    }[name]
    return weighted_choice([v for v, _ in variants], [w for _, w in variants])


def fmt_date(d: date) -> str:
    style = rng.choice(["iso", "dmy", "mdy", "slash"], p=[0.70, 0.10, 0.10, 0.10])
    if style == "iso":
        return d.strftime("%Y-%m-%d")
    if style == "dmy":
        return d.strftime("%d %b %Y")
    if style == "mdy":
        return d.strftime("%b %d, %Y")
    return d.strftime("%Y/%m/%d")


def fmt_datetime(dt) -> str:
    style = rng.choice(["iso", "dmy", "slash"], p=[0.60, 0.20, 0.20])
    if style == "iso":
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    if style == "dmy":
        return dt.strftime("%d %b %Y %H:%M")
    return dt.strftime("%Y/%m/%d %H:%M")


def daterange_months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1
