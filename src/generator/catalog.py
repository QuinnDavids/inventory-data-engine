"""Made-up businesses and product catalogues for the messy company generator.

Businesses, suppliers, addresses and phone numbers are invented. Product names use
common Nigerian brands so name matching is tested on realistic text. Prices are
synthetic early-2024 naira levels, not market data.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ItemSpec:
    key: str
    name: str
    category: str
    base_unit: str
    pack_unit: str
    pack_size: int
    cost: float
    price: float
    daily_rate: float
    supplier: str
    shelf_life_days: tuple[int, int] | None = None


@dataclass(frozen=True)
class SupplierSpec:
    key: str
    name: str
    phone: str


@dataclass(frozen=True)
class BusinessSpec:
    kind: str
    name: str
    folder: str
    address: str
    locations: tuple[tuple[str, str], ...]
    suppliers: tuple[SupplierSpec, ...]
    items: tuple[ItemSpec, ...] = field(default_factory=tuple)


SHOP_SUPPLIERS = (
    SupplierSpec("S1", "Okafor Brothers Ventures", "0800 555 0101"),
    SupplierSpec("S2", "Alhaji Musa Trading Co.", "0800 555 0102"),
    SupplierSpec("S3", "Bright Star Distribution Ltd", "0800 555 0103"),
)

SHOP_ITEMS = (
    ItemSpec("peak_evap_160", "Peak Evaporated Milk 160g", "Dairy", "tin", "carton", 48, 330, 400, 8, "S3"),
    ItemSpec("peak_powder_400", "Peak Milk Powder 400g", "Dairy", "tin", "carton", 24, 2600, 3000, 2, "S3"),
    ItemSpec("peak_powder_900", "Peak Milk Powder 900g", "Dairy", "tin", "carton", 12, 5600, 6400, 0.8, "S3"),
    ItemSpec("milo_400", "Milo 400g", "Beverages", "piece", "carton", 24, 2800, 3200, 2, "S3"),
    ItemSpec("milo_900", "Milo 900g", "Beverages", "piece", "carton", 12, 5900, 6700, 0.7, "S3"),
    ItemSpec("bournvita_500", "Bournvita 500g", "Beverages", "piece", "carton", 24, 2900, 3300, 1.5, "S3"),
    ItemSpec(
        "lipton_50",
        "Lipton Yellow Label Tea 50 Bags",
        "Beverages",
        "pack",
        "carton",
        36,
        1100,
        1300,
        1.5,
        "S2",
    ),
    ItemSpec(
        "indomie_chk_70", "Indomie Chicken 70g", "Noodles & Pasta", "piece", "carton", 40, 180, 230, 15, "S1"
    ),
    ItemSpec(
        "indomie_onion_120",
        "Indomie Onion Chicken 120g",
        "Noodles & Pasta",
        "piece",
        "carton",
        40,
        300,
        370,
        6,
        "S1",
    ),
    ItemSpec(
        "gp_spag_500",
        "Golden Penny Spaghetti 500g",
        "Noodles & Pasta",
        "piece",
        "carton",
        20,
        850,
        1000,
        6,
        "S1",
    ),
    ItemSpec(
        "gp_semo_1kg", "Golden Penny Semovita 1kg", "Flour & Grains", "piece", "bale", 10, 1500, 1750, 3, "S1"
    ),
    ItemSpec(
        "honeywell_flour_2kg",
        "Honeywell Flour 2kg",
        "Flour & Grains",
        "piece",
        "bale",
        10,
        2600,
        3000,
        1.5,
        "S1",
    ),
    ItemSpec(
        "dangote_sugar_500",
        "Dangote Sugar 500g",
        "Sugar & Sweeteners",
        "piece",
        "carton",
        20,
        900,
        1100,
        4,
        "S2",
    ),
    ItemSpec(
        "stlouis_cubes_500",
        "St Louis Sugar Cubes 500g",
        "Sugar & Sweeteners",
        "piece",
        "carton",
        24,
        1600,
        1900,
        1.5,
        "S2",
    ),
    ItemSpec(
        "kings_oil_1l", "Kings Vegetable Oil 1L", "Cooking Oil", "bottle", "carton", 12, 2700, 3100, 2, "S2"
    ),
    ItemSpec("power_oil_3l", "Power Oil 3L", "Cooking Oil", "bottle", "carton", 6, 7600, 8500, 0.8, "S2"),
    ItemSpec("maggi_star", "Maggi Star Cube 50 Pack", "Seasoning", "pack", "carton", 24, 1000, 1200, 3, "S2"),
    ItemSpec("coke_50cl", "Coca-Cola 50cl PET", "Drinks", "bottle", "pack", 12, 280, 350, 12, "S3"),
    ItemSpec("eva_water_75cl", "Eva Water 75cl", "Drinks", "bottle", "pack", 12, 180, 250, 10, "S3"),
    ItemSpec("hollandia_1l", "Hollandia Yoghurt 1L", "Dairy", "piece", "carton", 12, 1700, 2000, 2, "S3"),
    ItemSpec("titus_125", "Titus Sardine 125g", "Canned Food", "tin", "carton", 50, 850, 1000, 3, "S1"),
    ItemSpec("geisha_155", "Geisha Mackerel 155g", "Canned Food", "tin", "carton", 50, 750, 900, 3, "S1"),
    ItemSpec(
        "nasco_cf_350", "Nasco Cornflakes 350g", "Breakfast", "piece", "carton", 12, 1900, 2200, 1, "S2"
    ),
    ItemSpec(
        "closeup_140", "Close Up Toothpaste 140g", "Toiletries", "piece", "carton", 36, 1000, 1200, 2, "S2"
    ),
    ItemSpec(
        "morning_fresh_450",
        "Morning Fresh Dishwashing Liquid 450ml",
        "Household",
        "bottle",
        "carton",
        24,
        1100,
        1300,
        1.5,
        "S2",
    ),
    ItemSpec("ariel_900", "Ariel Detergent 900g", "Household", "piece", "carton", 12, 2300, 2700, 1.5, "S2"),
    ItemSpec("dettol_soap_70", "Dettol Soap 70g", "Toiletries", "piece", "carton", 72, 550, 650, 3, "S2"),
)

PHARMACY_SUPPLIERS = (
    SupplierSpec("P1", "Unity Pharma Distribution Ltd", "0800 555 0201"),
    SupplierSpec("P2", "Kanu Medical Supplies", "0800 555 0202"),
    SupplierSpec("P3", "Royal Crest Pharmaceuticals", "0800 555 0203"),
)

_SHELF = (150, 900)
PHARMACY_ITEMS = (
    ItemSpec(
        "pcm_500", "Paracetamol 500mg Tablets", "Analgesics", "pack", "box", 20, 350, 500, 6, "P1", _SHELF
    ),
    ItemSpec(
        "pcm_syr_60", "Paracetamol Syrup 60ml", "Analgesics", "bottle", "box", 12, 400, 600, 3, "P1", _SHELF
    ),
    ItemSpec(
        "ibu_400", "Ibuprofen 400mg Tablets", "Analgesics", "pack", "box", 20, 500, 800, 3, "P1", _SHELF
    ),
    ItemSpec(
        "amox_250", "Amoxicillin 250mg Capsules", "Antibiotics", "pack", "box", 10, 900, 1300, 2, "P2", _SHELF
    ),
    ItemSpec(
        "amox_500",
        "Amoxicillin 500mg Capsules",
        "Antibiotics",
        "pack",
        "box",
        10,
        1500,
        2100,
        2,
        "P2",
        _SHELF,
    ),
    ItemSpec(
        "cipro_500",
        "Ciprofloxacin 500mg Tablets",
        "Antibiotics",
        "pack",
        "box",
        10,
        1200,
        1800,
        1.5,
        "P2",
        _SHELF,
    ),
    ItemSpec(
        "metro_200",
        "Metronidazole 200mg Tablets",
        "Antibiotics",
        "pack",
        "box",
        20,
        400,
        600,
        2,
        "P2",
        _SHELF,
    ),
    ItemSpec(
        "al_80",
        "Artemether/Lumefantrine 80/480mg",
        "Antimalarials",
        "pack",
        "box",
        10,
        1800,
        2500,
        3,
        "P3",
        _SHELF,
    ),
    ItemSpec(
        "al_20",
        "Artemether/Lumefantrine 20/120mg",
        "Antimalarials",
        "pack",
        "box",
        10,
        1000,
        1500,
        2,
        "P3",
        _SHELF,
    ),
    ItemSpec(
        "metf_500", "Metformin 500mg Tablets", "Diabetes", "pack", "box", 10, 900, 1300, 1.5, "P3", _SHELF
    ),
    ItemSpec(
        "amlo_5", "Amlodipine 5mg Tablets", "Cardiovascular", "pack", "box", 10, 800, 1200, 1.5, "P3", _SHELF
    ),
    ItemSpec(
        "amlo_10", "Amlodipine 10mg Tablets", "Cardiovascular", "pack", "box", 10, 1100, 1600, 1, "P3", _SHELF
    ),
    ItemSpec(
        "lisi_10", "Lisinopril 10mg Tablets", "Cardiovascular", "pack", "box", 10, 1000, 1500, 1, "P3", _SHELF
    ),
    ItemSpec(
        "vitc_100", "Vitamin C 100mg Tablets", "Supplements", "pack", "box", 20, 300, 500, 3, "P1", _SHELF
    ),
    ItemSpec(
        "folic_5", "Folic Acid 5mg Tablets", "Supplements", "pack", "box", 20, 250, 400, 2, "P1", _SHELF
    ),
    ItemSpec("ors", "ORS Sachets", "Rehydration", "sachet", "box", 50, 150, 250, 4, "P1", _SHELF),
    ItemSpec(
        "cough_100", "Dry Cough Syrup 100ml", "Cough & Cold", "bottle", "box", 12, 1200, 1700, 2, "P2", _SHELF
    ),
    ItemSpec(
        "sanitizer_500",
        "Hand Sanitizer 500ml",
        "Consumables",
        "bottle",
        "box",
        12,
        1500,
        2200,
        1,
        "P2",
        _SHELF,
    ),
    ItemSpec("cotton_100", "Cotton Wool 100g", "Consumables", "roll", "box", 24, 500, 800, 1.5, "P2", _SHELF),
    ItemSpec(
        "spirit_200", "Methylated Spirit 200ml", "Consumables", "bottle", "box", 24, 400, 650, 1, "P2", _SHELF
    ),
    ItemSpec(
        "gauze_75", "Gauze Bandage 7.5cm", "Consumables", "roll", "box", 12, 300, 500, 1.5, "P2", _SHELF
    ),
)

SHOP = BusinessSpec(
    kind="shop",
    name="Chidinma Provisions Store",
    folder="Chidinma Provisions",
    address="Shop 14, Main Market Road",
    locations=(("floor", "Shop floor"), ("store", "Store room")),
    suppliers=SHOP_SUPPLIERS,
    items=SHOP_ITEMS,
)

PHARMACY = BusinessSpec(
    kind="pharmacy",
    name="Ade-Grace Pharmacy",
    folder="Ade-Grace Pharmacy",
    address="22 Hospital Road",
    locations=(("dispensary", "Dispensary"),),
    suppliers=PHARMACY_SUPPLIERS,
    items=PHARMACY_ITEMS,
)

BUSINESSES = {"shop": SHOP, "pharmacy": PHARMACY}
