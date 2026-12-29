"""Deterministic synthetic sales generator. DEMO/TEST DATA ONLY: never used by production code paths."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd


def generate_sales(
    n_products: int = 5,
    days: int = 180,
    end: date = date(2025, 6, 30),
    seed: int = 7,
    intermittent: bool = True,
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    start = end - timedelta(days=days - 1)
    dates = pd.date_range(start, end, freq="D")
    rows = []
    categories = ["Beverages", "Snacks", "Household", "Personal Care"]
    for i in range(n_products):
        sku = f"SKU-{i + 1:03d}"
        base = rng.uniform(8, 60)
        trend = rng.uniform(-0.02, 0.05)
        weekly = rng.uniform(0.1, 0.4)
        t = np.arange(days)
        dow = dates.dayofweek.values
        season = 1 + weekly * np.where(dow >= 5, 1.0, -0.4)
        mean = np.maximum(base * season + trend * t, 0.5)
        qty = rng.poisson(mean).astype(float)
        if intermittent and i == n_products - 1:
            # last product: intermittent, low-volume demand
            qty = rng.poisson(0.6, days).astype(float) * rng.integers(0, 2, days)
        for d, q in zip(dates, qty, strict=True):
            rows.append(
                {
                    "date": d.date().isoformat(),
                    "sku": sku,
                    "units_sold": int(q),
                    "product_name": f"Demo product {i + 1}",
                    "category": categories[i % len(categories)],
                }
            )
    return pd.DataFrame(rows)


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode()


# Demo catalogue of everyday Indian supermarket items: (sku, name, category, units/day, unit cost INR, summer swing).
# The names are real retail products; every sales figure generated from them is synthetic. The first 20 are a
# balanced set across categories (the hosted demo uses those, so training fits a 5-minute request).
SUPERMARKET_PRODUCTS: list[tuple[str, str, str, float, float, float]] = [
    ("BEV-001", "Tata Tea Gold 500 g", "Beverages", 18, 285, -0.15),
    ("BEV-002", "Bru Instant Coffee 100 g", "Beverages", 12, 260, -0.10),
    ("BEV-003", "Bisleri Mineral Water 1 L", "Beverages", 55, 18, 0.45),
    ("BEV-004", "Coca-Cola 750 ml", "Beverages", 30, 38, 0.40),
    ("DAI-001", "Amul Taaza Toned Milk 1 L", "Dairy", 70, 54, 0.0),
    ("DAI-002", "Amul Butter 100 g", "Dairy", 22, 56, 0.0),
    ("STA-001", "India Gate Basmati Rice 5 kg", "Staples", 6, 640, 0.0),
    ("STA-002", "Aashirvaad Whole Wheat Atta 5 kg", "Staples", 9, 245, 0.0),
    ("STA-003", "Tata Salt 1 kg", "Staples", 20, 26, 0.0),
    ("STA-004", "Fortune Sunflower Oil 1 L", "Staples", 14, 150, 0.0),
    ("SNK-001", "Parle-G Biscuits 250 g", "Snacks", 40, 22, 0.0),
    ("SNK-002", "Lay's Classic Salted 52 g", "Snacks", 28, 18, 0.10),
    ("SNK-003", "Haldiram's Aloo Bhujia 200 g", "Snacks", 15, 52, 0.0),
    ("SNK-005", "Maggi 2-Minute Noodles 280 g", "Snacks", 26, 50, -0.15),
    ("HOU-001", "Surf Excel Easy Wash 1 kg", "Household", 14, 130, 0.0),
    ("HOU-002", "Vim Dishwash Bar 300 g", "Household", 30, 28, 0.0),
    ("HOU-003", "Harpic Toilet Cleaner 500 ml", "Household", 12, 95, 0.0),
    ("PER-001", "Colgate Strong Teeth 200 g", "Personal Care", 15, 105, 0.0),
    ("PER-002", "Lifebuoy Total 10 Soap 125 g", "Personal Care", 35, 32, 0.10),
    ("PER-005", "Gillette Mach3 Razor", "Personal Care", 0.6, 280, 0.0),
    ("BEV-005", "Real Mixed Fruit Juice 1 L", "Beverages", 10, 110, 0.30),
    ("DAI-003", "Mother Dairy Curd 400 g", "Dairy", 25, 45, 0.25),
    ("STA-005", "Toor Dal 1 kg", "Staples", 11, 160, 0.0),
    ("STA-006", "Madhur Sugar 1 kg", "Staples", 16, 50, 0.0),
    ("SNK-004", "Cadbury Dairy Milk 50 g", "Snacks", 24, 42, -0.10),
    ("HOU-004", "Good Knight Gold Flash Refill", "Household", 9, 80, 0.60),
    ("PER-003", "Dove Shampoo 340 ml", "Personal Care", 7, 290, 0.0),
    ("PER-004", "Nivea Body Lotion 400 ml", "Personal Care", 5, 360, -0.50),
]

# Indian festivals in the demo window, with the demand lift on the day itself (ramping up over the week before).
FESTIVALS: dict[date, float] = {
    date(2025, 3, 14): 1.5,
    date(2025, 8, 27): 1.4,
    date(2025, 10, 20): 2.0,
    date(2026, 3, 4): 1.5,
    date(2026, 9, 14): 1.4,
    date(2026, 11, 8): 2.0,
    date(2027, 3, 22): 1.5,
}
DEMO_FILENAME = "Aurora Supermarket Demand Dataset - simulated.csv"
_FESTIVE = {"Snacks", "Staples", "Dairy", "Beverages"}
_DOW = np.array([0.92, 0.90, 0.93, 0.97, 1.05, 1.20, 1.15])


def generate_supermarket_sales(days: int = 730, end: date = date(2026, 12, 27), seed: int = 29) -> pd.DataFrame:
    """Two years of daily sales for SUPERMARKET_PRODUCTS: weekend and salary-day peaks, summer swings, festival
    spikes, a gentle trend per item and one slow, intermittent item. DEMO DATA ONLY."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range(end - timedelta(days=days - 1), end, freq="D")
    doy = dates.dayofyear.values
    dow = _DOW[dates.dayofweek.values]
    salary = np.where(dates.day.values <= 5, 1.12, 1.0)
    fest = np.ones(days)
    for fd, lift in FESTIVALS.items():
        gap = np.array([(fd - d).days for d in dates.date])
        ramp = np.where((gap >= 0) & (gap <= 6), 1 + (lift - 1) * (1 - gap / 7), 1.0)
        fest = np.maximum(fest, ramp)
    t = np.arange(days) / days
    frames = []
    for sku, name, cat, base, _cost, swing in SUPERMARKET_PRODUCTS:
        trend = 1 + rng.uniform(-0.1, 0.25) * t
        season = 1 + swing * np.sin(2 * np.pi * (doy - 80) / 365)
        mean = base * trend * dow * season * salary * (fest if cat in _FESTIVE else 1.0)
        qty = rng.poisson(np.maximum(mean, 0.0))
        frames.append(
            pd.DataFrame(
                {"date": dates.date.astype(str), "sku": sku, "units_sold": qty, "product_name": name, "category": cat}
            )
        )
    return pd.concat(frames, ignore_index=True)
