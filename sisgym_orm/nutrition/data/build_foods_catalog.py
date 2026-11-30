"""Genera c:\\sisgym\\nutrition\\data\\foods_catalog.json combinando Open Food Facts, USDA FoodData Central y básicos en español."""

import csv
import io
import json
from pathlib import Path
import re
import sys
import urllib.request
import zlib

csv.field_size_limit(min(sys.maxsize, 10_000_000))

OUTPUT_PATH = Path(__file__).resolve().parent / "foods_catalog.json"
OFF_CSV_GZ_URL = "https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz"
USDA_BRANDED_URL = "https://api.nal.usda.gov/fdc/v1/foods/list?dataType=Branded&pageSize=200&pageNumber={page}&api_key=DEMO_KEY"

HISPANIC_COUNTRY_TOKENS = (
    "chile",
    "spain",
    "españa",
    "mexico",
    "méxico",
    "argentina",
    "colombia",
    "peru",
    "perú",
    "uruguay",
    "ecuador",
    "latin",
    "en:es",
)

LIQUID_HINTS = (
    "leche",
    "bebida",
    "jugo",
    "zumo",
    "aceite",
    "yogur bebible",
    "milk",
    "juice",
    "drink",
    "beverage",
    "oil",
    "soda",
    "water",
    "refresco",
)

CURATED_BASIC_FOODS = [
    {"name": "Pechuga de pollo cruda", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "120.00", "protein_g": "22.500", "carbohydrate_g": "0.000", "fat_g": "2.600", "fiber_g": "0.000"},
    {"name": "Pechuga de pollo cocida a la plancha", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "165.00", "protein_g": "31.000", "carbohydrate_g": "0.000", "fat_g": "3.600", "fiber_g": "0.000"},
    {"name": "Trutro de pollo sin piel", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "144.00", "protein_g": "19.500", "carbohydrate_g": "0.000", "fat_g": "7.000", "fiber_g": "0.000"},
    {"name": "Huevo entero de gallina", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "143.00", "protein_g": "12.600", "carbohydrate_g": "0.700", "fat_g": "9.500", "fiber_g": "0.000"},
    {"name": "Clara de huevo líquida", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100ml", "calories_kcal": "52.00", "protein_g": "10.900", "carbohydrate_g": "0.700", "fat_g": "0.200", "fiber_g": "0.000"},
    {"name": "Arroz blanco cocido", "barcode": None, "brand": "Fresco", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "130.00", "protein_g": "2.700", "carbohydrate_g": "28.200", "fat_g": "0.300", "fiber_g": "0.400"},
    {"name": "Arroz grado 1 crudo", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "358.00", "protein_g": "7.100", "carbohydrate_g": "79.900", "fat_g": "0.700", "fiber_g": "1.300"},
    {"name": "Fideos / Tallarines cocidos", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "131.00", "protein_g": "5.000", "carbohydrate_g": "25.000", "fat_g": "1.100", "fiber_g": "1.200"},
    {"name": "Avena tradicional en hojuelas", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "389.00", "protein_g": "16.900", "carbohydrate_g": "66.300", "fat_g": "6.900", "fiber_g": "10.600"},
    {"name": "Quínoa cocida", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "120.00", "protein_g": "4.400", "carbohydrate_g": "21.300", "fat_g": "1.900", "fiber_g": "2.800"},
    {"name": "Salmón fresco", "barcode": None, "brand": "Pescadería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "208.00", "protein_g": "20.400", "carbohydrate_g": "0.000", "fat_g": "13.400", "fiber_g": "0.000"},
    {"name": "Reineta fresca", "barcode": None, "brand": "Pescadería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "105.00", "protein_g": "21.000", "carbohydrate_g": "0.000", "fat_g": "2.100", "fiber_g": "0.000"},
    {"name": "Merluza austral fresca", "barcode": None, "brand": "Pescadería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "86.00", "protein_g": "18.000", "carbohydrate_g": "0.000", "fat_g": "1.300", "fiber_g": "0.000"},
    {"name": "Palta Hass fresca", "barcode": None, "brand": "Verdulería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "160.00", "protein_g": "2.000", "carbohydrate_g": "8.500", "fat_g": "14.700", "fiber_g": "6.700"},
    {"name": "Plátano maduro", "barcode": None, "brand": "Frutería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "89.00", "protein_g": "1.100", "carbohydrate_g": "22.800", "fat_g": "0.300", "fiber_g": "2.600"},
    {"name": "Manzana roja fresca", "barcode": None, "brand": "Frutería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "52.00", "protein_g": "0.300", "carbohydrate_g": "13.800", "fat_g": "0.200", "fiber_g": "2.400"},
    {"name": "Tomate fresco", "barcode": None, "brand": "Verdulería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "18.00", "protein_g": "0.900", "carbohydrate_g": "3.900", "fat_g": "0.200", "fiber_g": "1.200"},
    {"name": "Papa cocida", "barcode": None, "brand": "Verdulería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "87.00", "protein_g": "1.900", "carbohydrate_g": "20.100", "fat_g": "0.100", "fiber_g": "1.800"},
    {"name": "Choclo / Maíz cocido", "barcode": None, "brand": "Verdulería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "96.00", "protein_g": "3.400", "carbohydrate_g": "21.000", "fat_g": "1.500", "fiber_g": "2.400"},
    {"name": "Zapallo camote cocido", "barcode": None, "brand": "Verdulería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "26.00", "protein_g": "1.000", "carbohydrate_g": "6.500", "fat_g": "0.100", "fiber_g": "0.500"},
    {"name": "Carne molida magra 5% grasa", "barcode": None, "brand": "Carnicería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "137.00", "protein_g": "21.400", "carbohydrate_g": "0.000", "fat_g": "5.000", "fiber_g": "0.000"},
    {"name": "Posta rosada / negra de vacuno", "barcode": None, "brand": "Carnicería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "143.00", "protein_g": "22.000", "carbohydrate_g": "0.000", "fat_g": "5.500", "fiber_g": "0.000"},
    {"name": "Lentejas cocidas", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "116.00", "protein_g": "9.000", "carbohydrate_g": "20.100", "fat_g": "0.400", "fiber_g": "7.900"},
    {"name": "Porotos cocidos", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "127.00", "protein_g": "8.700", "carbohydrate_g": "22.800", "fat_g": "0.500", "fiber_g": "6.400"},
    {"name": "Garbanzos cocidos", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "164.00", "protein_g": "8.900", "carbohydrate_g": "27.400", "fat_g": "2.600", "fiber_g": "7.600"},
    {"name": "Aceite de oliva extra virgen", "barcode": None, "brand": "Despensa", "reference_quantity": "100.00", "reference_unit": "per_100ml", "calories_kcal": "884.00", "protein_g": "0.000", "carbohydrate_g": "0.000", "fat_g": "100.000", "fiber_g": "0.000"},
    {"name": "Pan marraqueta / francés", "barcode": None, "brand": "Panadería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "268.00", "protein_g": "8.500", "carbohydrate_g": "55.000", "fat_g": "1.200", "fiber_g": "2.400"},
    {"name": "Pan hallulla tradicional", "barcode": None, "brand": "Panadería", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "322.00", "protein_g": "8.200", "carbohydrate_g": "56.000", "fat_g": "7.000", "fiber_g": "2.200"},
    {"name": "Quesillo fresco tradicional", "barcode": None, "brand": "Lácteos", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "110.00", "protein_g": "13.000", "carbohydrate_g": "3.500", "fat_g": "4.800", "fiber_g": "0.000"},
    {"name": "Queso Chanco / Mantecoso", "barcode": None, "brand": "Lácteos", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "353.00", "protein_g": "22.000", "carbohydrate_g": "1.500", "fat_g": "29.000", "fiber_g": "0.000"},
    {"name": "Leche descremada líquida", "barcode": None, "brand": "Lácteos", "reference_quantity": "100.00", "reference_unit": "per_100ml", "calories_kcal": "34.00", "protein_g": "3.400", "carbohydrate_g": "4.900", "fat_g": "0.100", "fiber_g": "0.000"},
    {"name": "Almendras tostadas", "barcode": None, "brand": "Frutos secos", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "579.00", "protein_g": "21.200", "carbohydrate_g": "21.600", "fat_g": "49.900", "fiber_g": "12.500"},
    {"name": "Nueces sin cáscara", "barcode": None, "brand": "Frutos secos", "reference_quantity": "100.00", "reference_unit": "per_100g", "calories_kcal": "654.00", "protein_g": "15.200", "carbohydrate_g": "13.700", "fat_g": "65.200", "fiber_g": "6.700"},
]


def _clean_barcode(raw):
    digits = re.sub(r"\D", "", str(raw or "").strip())
    if 8 <= len(digits) <= 14:
        return digits
    return None


def _parse_float(raw):
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = float(str(raw).strip().replace(",", "."))
        return val if val >= 0 else None
    except ValueError:
        return None


def _valid_macros(kcal, prot, carb, fat):
    if None in (kcal, prot, carb, fat):
        return False
    if kcal > 950 or prot > 100 or carb > 100 or fat > 100:
        return False
    if prot + carb + fat > 105:
        return False
    return True


def _format_entry(*, name, barcode, brand, unit, kcal, prot, carb, fat, fiber=None):
    clean_name = re.sub(r"\s+", " ", str(name or "")).strip()[:160]
    clean_brand = re.sub(r"\s+", " ", str(brand or "")).strip()[:120]
    if not clean_name:
        return None
    if clean_brand and clean_brand.lower() not in clean_name.lower() and len(clean_name) + len(clean_brand) + 3 <= 160:
        display_name = f"{clean_name} · {clean_brand}"
    else:
        display_name = clean_name
    return {
        "name": display_name[:160],
        "barcode": barcode,
        "brand": clean_brand,
        "reference_quantity": "100.00",
        "reference_unit": unit,
        "calories_kcal": f"{kcal:.2f}",
        "protein_g": f"{prot:.3f}",
        "carbohydrate_g": f"{carb:.3f}",
        "fat_g": f"{fat:.3f}",
        "fiber_g": f"{fiber:.3f}" if fiber is not None and 0 <= fiber <= 100 else None,
    }


def _guess_unit(name, serving_size=""):
    combined = f"{name} {serving_size}".lower()
    if any(tok in combined for tok in LIQUID_HINTS) or " ml" in combined:
        return "per_100ml"
    return "per_100g"


def fetch_open_food_facts_stream(max_chile=2500, max_hispanic=2500, max_global=500, max_rows_scan=1200000):
    """Extrae productos reales con código de barras desde el dump CSV.GZ oficial de Open Food Facts, priorizando Chile."""
    chile_items = []
    hispanic_items = []
    global_items = []
    req = urllib.request.Request(OFF_CSV_GZ_URL, headers={"User-Agent": "SisGym/1.0 (nutrition catalog)"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        leftover = ""
        header = None
        col_idx = {}
        rows_scanned = 0

        while rows_scanned < max_rows_scan and len(chile_items) < max_chile:
            chunk = resp.read(262144)
            if not chunk:
                break
            text = leftover + dec.decompress(chunk).decode("utf-8", errors="replace")
            lines = text.split("\n")
            leftover = lines.pop()

            for line in lines:
                if not line:
                    continue
                if header is None:
                    header = line.split("\t")
                    for key in (
                        "code",
                        "product_name",
                        "brands",
                        "countries_tags",
                        "serving_size",
                        "energy-kcal_100g",
                        "proteins_100g",
                        "carbohydrates_100g",
                        "fat_100g",
                        "fiber_100g",
                    ):
                        if key in header:
                            col_idx[key] = header.index(key)
                    continue

                rows_scanned += 1
                cols = line.split("\t")
                if len(cols) <= max(col_idx.values()):
                    continue

                barcode = _clean_barcode(cols[col_idx["code"]])
                if not barcode:
                    continue
                name = cols[col_idx["product_name"]].strip()
                if len(name) < 3:
                    continue

                kcal = _parse_float(cols[col_idx["energy-kcal_100g"]])
                prot = _parse_float(cols[col_idx["proteins_100g"]])
                carb = _parse_float(cols[col_idx["carbohydrates_100g"]])
                fat = _parse_float(cols[col_idx["fat_100g"]])
                if not _valid_macros(kcal, prot, carb, fat):
                    continue

                fiber = _parse_float(cols[col_idx["fiber_100g"]]) if "fiber_100g" in col_idx else None
                brand = cols[col_idx["brands"]].split(",")[0].strip() if "brands" in col_idx else ""
                countries = cols[col_idx["countries_tags"]].lower() if "countries_tags" in col_idx else ""
                serving = cols[col_idx["serving_size"]] if "serving_size" in col_idx else ""

                entry = _format_entry(
                    name=name,
                    barcode=barcode,
                    brand=brand,
                    unit=_guess_unit(name, serving),
                    kcal=kcal,
                    prot=prot,
                    carb=carb,
                    fat=fat,
                    fiber=fiber,
                )
                if entry is None:
                    continue

                if barcode.startswith("780") or "chile" in countries:
                    if len(chile_items) < max_chile:
                        chile_items.append(entry)
                elif any(tok in countries for tok in HISPANIC_COUNTRY_TOKENS):
                    if len(hispanic_items) < max_hispanic:
                        hispanic_items.append(entry)
                elif len(global_items) < max_global:
                    global_items.append(entry)

    return chile_items + hispanic_items + global_items


def fetch_usda_branded_foods(pages=10):
    """Obtiene alimentos comerciales con GTIN/UPC desde USDA FoodData Central."""
    items = []
    for page in range(1, pages + 1):
        url = USDA_BRANDED_URL.format(page=page)
        req = urllib.request.Request(url, headers={"User-Agent": "SisGym/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            print(f"USDA page {page} warning: {exc}")
            break
        if not isinstance(rows, list) or not rows:
            break

        for row in rows:
            barcode = _clean_barcode(row.get("gtinUpc"))
            name = (row.get("description") or "").strip()
            if not barcode or len(name) < 3:
                continue
            nutrients = {}
            for fn in row.get("foodNutrients") or []:
                num = str(fn.get("number") or fn.get("nutrientNumber") or "")
                val = fn.get("amount")
                if num and val is not None:
                    nutrients[num] = float(val)
            kcal = nutrients.get("208")
            prot = nutrients.get("203")
            carb = nutrients.get("205")
            fat = nutrients.get("204")
            fiber = nutrients.get("291")
            if not _valid_macros(kcal, prot, carb, fat):
                continue

            brand = (row.get("brandOwner") or row.get("brandName") or "").strip()
            entry = _format_entry(
                name=name.title(),
                barcode=barcode,
                brand=brand.title() if brand.isupper() else brand,
                unit=_guess_unit(name),
                kcal=kcal,
                prot=prot,
                carb=carb,
                fat=fat,
                fiber=fiber,
            )
            if entry:
                items.append(entry)
    return items


def build_catalog():
    merged = []
    seen_barcodes = set()
    seen_names = set()

    def _add(item):
        bc = item.get("barcode")
        if bc:
            if bc in seen_barcodes:
                return
            seen_barcodes.add(bc)
        name = item["name"]
        if name.lower() in seen_names:
            if not bc:
                return
            suffix = f" ({bc})"
            name = f"{name[: max(1, 160 - len(suffix))]}{suffix}"
            if name.lower() in seen_names:
                return
            item["name"] = name
        seen_names.add(name.lower())
        merged.append(item)

    for basic in CURATED_BASIC_FOODS:
        _add(dict(basic))

    print("Descargando productos con código de barras desde Open Food Facts (priorizando Chile y español)...")
    off_items = fetch_open_food_facts_stream(max_chile=2500, max_hispanic=2500, max_global=500, max_rows_scan=1200000)
    print(f"Open Food Facts extraídos: {len(off_items)}")
    for item in off_items:
        _add(item)

    print("Descargando productos con GTIN/UPC desde USDA FoodData Central...")
    usda_items = fetch_usda_branded_foods(pages=5)
    print(f"USDA Branded extraídos: {len(usda_items)}")
    for item in usda_items:
        _add(item)

    OUTPUT_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    with_barcode = sum(1 for x in merged if x.get("barcode"))
    print(f"Guardado {OUTPUT_PATH}: {len(merged)} alimentos totales ({with_barcode} con código de barras).")


if __name__ == "__main__":
    build_catalog()
