"""A made-up catalog for a made-up outdoor-gear retailer. All names are invented."""

from __future__ import annotations

# (sku, name, category, (lowest, highest) price paid in cents)
PRODUCTS: list[tuple[str, str, str, tuple[int, int]]] = [
    ("TS-T101", "Ledgeline 2-Person Tent", "shelter", (18000, 32000)),
    ("TS-T102", "Summit Ridge 3-Season Tent", "shelter", (28000, 52000)),
    ("TS-T103", "Pinecone Bivy Sack", "shelter", (9000, 16000)),
    ("TS-S201", "Nightfall 20F Down Sleeping Bag", "sleep", (22000, 39000)),
    ("TS-S202", "Creekside Synthetic Sleeping Bag", "sleep", (9000, 18000)),
    ("TS-S203", "Cloudrest Insulated Sleeping Pad", "sleep", (3500, 14000)),
    ("TS-J301", "Aspen Trail Rain Jacket", "apparel", (9000, 21000)),
    ("TS-J302", "Granite Peak Insulated Parka", "apparel", (19000, 31000)),
    ("TS-J303", "Meadow Fleece Pullover", "apparel", (5500, 9500)),
    ("TS-J304", "Ridgeline Hiking Pants", "apparel", (6000, 11000)),
    ("TS-J305", "Merino Base Layer Top", "apparel", (4500, 8500)),
    ("TS-J306", "Merino Base Layer Bottoms", "apparel", (4000, 7500)),
    ("TS-B401", "Talus Waterproof Hiking Boots", "footwear", (12000, 21000)),
    ("TS-B402", "Fernpath Trail Runners", "footwear", (8500, 14000)),
    ("TS-B403", "Cedar Camp Slip-on Shoes", "footwear", (5500, 9000)),
    ("TS-P501", "Waypoint 45L Backpack", "packs", (14000, 26000)),
    ("TS-P502", "Daybreak 22L Daypack", "packs", (5500, 10000)),
    ("TS-P503", "Hollow Creek Dry Bag Set", "packs", (2000, 4500)),
    ("TS-C601", "Ember Single-Burner Stove", "cook", (3500, 7500)),
    ("TS-C602", "Basecamp Two-Burner Stove", "cook", (9000, 18000)),
    ("TS-C603", "Kettle and Pot Cook Set", "cook", (3000, 8000)),
    ("TS-C604", "Flint Fire Starter Kit", "cook", (1500, 2800)),
    ("TS-W701", "Clearwater Gravity Filter", "water", (3500, 9000)),
    ("TS-W702", "Steel Trail Bottle 32oz", "water", (1800, 3500)),
    ("TS-W703", "Hydration Bladder 3L", "water", (2800, 5500)),
    ("TS-L801", "Lumen 400 Headlamp", "light", (2800, 6500)),
    ("TS-L802", "Camp Lantern Rechargeable", "light", (3200, 6500)),
    ("TS-A901", "Carbon Trekking Poles (pair)", "accessories", (7000, 24000)),
    ("TS-A902", "Compass and Map Case", "accessories", (1500, 2800)),
    ("TS-A903", "Wool Hiking Socks (3-pack)", "accessories", (2400, 4800)),
    ("TS-A904", "Sun Hat with Neck Cover", "accessories", (2000, 4000)),
    ("TS-A905", "Insulated Gloves", "accessories", (3200, 7500)),
    ("TS-A906", "Trail First Aid Kit", "accessories", (2200, 4800)),
    ("TS-A907", "Camp Chair Folding", "accessories", (4500, 9500)),
]

FIRST_NAMES = [
    "Maren", "Devon", "Priya", "Tomas", "Ingrid", "Caleb", "Noor", "Harlan", "Yuki", "Beatriz",
    "Osei", "Linnea", "Rafael", "Greta", "Idris", "Wren", "Dmitri", "Salma", "Jonah", "Odalys",
    "Anders", "Tamsin", "Kofi", "Marisol", "Ezra", "Halima", "Bram", "Citlali", "Soren", "Ayana",
]
LAST_NAMES = [
    "Aldous", "Brannigan", "Castellan", "Dunmore", "Eastlake", "Farrow", "Galloway", "Hartwell",
    "Ibarra", "Jessup", "Kowalczyk", "Lindqvist", "Marlowe", "Nakamura", "Okonkwo", "Pemberton",
    "Quillen", "Rasmussen", "Sandoval", "Thackeray", "Underhill", "Vasquez", "Whitcombe", "Yarborough",
    "Zielinski", "Abernathy", "Bellweather", "Crispin", "Delacroix", "Everhart",
]
