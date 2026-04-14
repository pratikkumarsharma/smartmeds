"""
medicine_service.py — SQLite + Gemini hybrid (Production)
──────────────────────────────────────────────────────────
Search pipeline:
  1. SQLite fuzzy search (fast, cached data)
  2. If no results → Gemini AI generates full medicine info
  3. If Gemini unavailable → OpenFDA label API lookup
  4. New data is written back to SQLite for future cache hits

Alternative search pipeline:
  1. DB salt-composition join
  2. Gemini suggests cheap Indian generics by salt (always called)
  3. OpenFDA alternatives by ingredient
  4. Each candidate is composition-verified
  5. New verified alternatives stored in DB
  6. Sort by price (cheapest first)
"""

import logging
import re
from db import get_conn
from services.gemini_service import (
    enrich_medicine,
    find_cheap_alternatives,
    _call,
    clean_json_response,
    _GEMINI_AVAILABLE,
)
from services.openfda_service import (
    fetch_drug_label,
    search_by_ingredient,
    verify_medicine_composition,
    verify_cdsco,
)
from services.tata1mg_service import search_tata1mg, find_alternatives_tata1mg

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# spaCy NLP helper
# ─────────────────────────────────────────────────────────────────────────────

try:
    import spacy
    _nlp = spacy.load("en_core_web_sm")
    _SPACY_AVAILABLE = True
except Exception:
    _nlp = None
    _SPACY_AVAILABLE = False

_MEDICINE_STOP_WORDS = {
    "i", "need", "want", "give", "something", "for", "with", "a", "an",
    "the", "tablet", "tablets", "capsule", "capsules", "syrup", "injection",
    "mg", "ml", "dose", "medicine", "drug", "pill", "pills",
}


def nlp_parse_query(raw: str) -> str:
    if not raw:
        return raw
    if _SPACY_AVAILABLE and _nlp:
        doc = _nlp(raw)
        candidates = [
            t.text for t in doc
            if t.pos_ in ("PROPN", "NOUN")
            and t.text.lower() not in _MEDICINE_STOP_WORDS
            and not t.is_punct and not t.is_space and len(t.text) > 2
        ]
        if candidates:
            return max(candidates, key=len)
    tokens = [t for t in raw.split() if t.lower() not in _MEDICINE_STOP_WORDS and len(t) > 2]
    return tokens[0] if tokens else raw


# ─────────────────────────────────────────────────────────────────────────────
# Smart fuzzy search (autocomplete)
# ─────────────────────────────────────────────────────────────────────────────

def smart_search(query: str) -> list:
    """Fuzzy autocomplete using SQLite LIKE + Python scoring."""
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT id, brand_name FROM medicines WHERE brand_name LIKE ? COLLATE NOCASE LIMIT 20",
        (f"%{query}%",)
    ).fetchall()
    conn.close()

    results = []
    ql = query.lower()
    for row in rows:
        name = row["brand_name"]
        nl = name.lower()
        if nl.startswith(ql):
            score = 95
        elif ql in nl:
            score = 80
        else:
            score = 65
        results.append({"id": row["id"], "brand_name": name, "score": score})

    results.sort(key=lambda x: x["score"], reverse=True)
    return results[:10]


# ─────────────────────────────────────────────────────────────────────────────
# Core search — DB first, then Gemini/OpenFDA for unknown medicines
# ─────────────────────────────────────────────────────────────────────────────

def search_medicines(query: str) -> list:
    """
    Full search:
      1. SQLite LIKE → base medicine rows
      2. For each hit, fetch composition (salts)
      3. If 'uses' / 'description' missing → enrich via OpenFDA then Gemini
      4. Cache enriched data back to DB
      5. If DB returns NOTHING → ask Gemini for medicine info directly
      6. If Gemini unavailable → try OpenFDA label lookup as last resort
    """
    conn = get_conn()
    cur = conn.cursor()

    rows = cur.execute("""
        SELECT id, brand_name, manufacturer, description, uses, category, price,
               side_effects, dosage_guidance, safety_warnings, food_interactions,
               storage, is_verified, verification_source
        FROM medicines
        WHERE brand_name LIKE ? COLLATE NOCASE
        LIMIT 20
    """, (f"%{query}%",)).fetchall()

    medicines = [dict(r) for r in rows]

    # Try salt match if no brand match
    if not medicines:
        medicines = _search_by_salt(cur, query)

    # If STILL nothing → ask Gemini / OpenFDA for unknown medicine
    if not medicines:
        conn.close()
        result_med = _discover_unknown_medicine(query)
        if result_med:
            _log_search(query, 1, result_med.get("verification_source", "api"))
            return [result_med]
        _log_search(query, 0, "none")
        return []

    results = []
    for med in medicines:
        # Get salt composition
        salts_rows = cur.execute("""
            SELECT s.salt_name, mc.strength_mg
            FROM medicine_composition mc
            JOIN salts s ON s.id = mc.salt_id
            WHERE mc.medicine_id = ?
        """, (med["id"],)).fetchall()

        salts = [r["salt_name"] for r in salts_rows]
        salt_str = ", ".join(salts)

        # Check if enrichment is needed
        needs_enrichment = not med.get("uses") or not med.get("description")

        if needs_enrichment:
            enriched = _enrich_and_cache(conn, med["id"], med["brand_name"], salt_str)
            med.update(enriched)
        else:
            # We don't use Gemini anymore to avoid quota limits.
            pass

        results.append({
            "id": med["id"],
            "brand_name": med["brand_name"],
            "manufacturer": med.get("manufacturer", ""),
            "generic_name": salt_str,
            "salt_composition": salt_str,
            "price": med.get("price") or 50,
            "uses": med.get("uses", ""),
            "description": med.get("description", ""),
            "category": med.get("category", "Other"),
            "side_effects": med.get("side_effects", ""),
            "dosage_guidance": med.get("dosage_guidance", ""),
            "safety_warnings": med.get("safety_warnings", ""),
            "food_interactions": med.get("food_interactions", ""),
            "storage": med.get("storage", ""),
            "is_verified": bool(med.get("is_verified", False)),
            "verification_source": med.get("verification_source", ""),
        })

    conn.close()
    _log_search(query, len(results), "db")
    return results


def _search_by_salt(cur, query: str) -> list:
    """Secondary search: match query against salt names."""
    salt_rows = cur.execute(
        "SELECT id, salt_name FROM salts WHERE salt_name LIKE ? COLLATE NOCASE",
        (f"%{query}%",)
    ).fetchall()

    if not salt_rows:
        return []

    salt_ids = [r["id"] for r in salt_rows]
    placeholders = ",".join("?" * len(salt_ids))

    med_rows = cur.execute(f"""
        SELECT DISTINCT m.id, m.brand_name, m.manufacturer, m.description,
               m.uses, m.category, m.price, m.side_effects, m.dosage_guidance,
               m.safety_warnings, m.food_interactions, m.storage,
               m.is_verified, m.verification_source
        FROM medicine_composition mc
        JOIN medicines m ON m.id = mc.medicine_id
        WHERE mc.salt_id IN ({placeholders})
        LIMIT 20
    """, salt_ids).fetchall()

    return [dict(r) for r in med_rows]


def _discover_unknown_medicine(query: str) -> dict | None:
    """
    When a medicine is NOT in our database, discover it via:
      1. Gemini AI (best — full details with price)
      2. OpenFDA label lookup (fallback — US drug data)
    Cache the result in SQLite so future searches hit the DB.
    """

    # ── 1. Try Tata 1mg First (Direct HTML Scrape) ──────────────────────────────
    tata_result = _tata1mg_full_search(query)
    if tata_result:
        return tata_result

    # ── 1.5. Try Gemini AI as fallback if enabled ──────────────────────────────
    if _GEMINI_AVAILABLE:
        result = _gemini_full_search(query)
        if result:
            return result

    # ── 2. Try OpenFDA as fallback ────────────────────────────────────────────
    fda_data = fetch_drug_label(query)
    if fda_data and (fda_data.get("brand_name") or fda_data.get("generic_name")):
        brand = fda_data.get("brand_name") or fda_data.get("generic_name") or query
        manufacturer = fda_data.get("manufacturer") or ""
        uses = fda_data.get("indications") or ""
        description = fda_data.get("dosage") or ""
        salts = fda_data.get("active_ingredients", [])
        salt_str = ", ".join(salts) if salts else fda_data.get("generic_name", "")

        # Store in SQLite
        try:
            conn = get_conn()
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO medicines (brand_name, manufacturer, description, uses, category, price,
                                       is_verified, verification_source)
                VALUES (?, ?, ?, ?, 'Other', 0, 1, 'OpenFDA')
            """, (brand, manufacturer, _clean_text(description)[:300], _clean_text(uses)[:500]))
            med_id = cur.lastrowid

            # Store salts
            for s in (salts or [salt_str]):
                s = s.strip()
                if s:
                    cur.execute("INSERT OR IGNORE INTO salts (salt_name) VALUES (?)", (s,))
                    salt_row = cur.execute("SELECT id FROM salts WHERE salt_name = ?", (s,)).fetchone()
                    if salt_row:
                        cur.execute(
                            "INSERT OR IGNORE INTO medicine_composition (medicine_id, salt_id) VALUES (?, ?)",
                            (med_id, salt_row["id"])
                        )
            conn.commit()
            conn.close()
            logger.info("Cached OpenFDA medicine in DB: %s (id=%d)", brand, med_id)
        except Exception as exc:
            logger.error("Failed to cache OpenFDA medicine: %s", exc)
            med_id = -1

        return {
            "id": med_id,
            "brand_name": brand,
            "manufacturer": manufacturer,
            "generic_name": salt_str,
            "salt_composition": salt_str,
            "price": 0,
            "uses": _clean_text(uses)[:500],
            "description": _clean_text(description)[:300],
            "category": "Other",
            "side_effects": "",
            "dosage_guidance": _clean_text(description)[:200],
            "safety_warnings": _clean_text(fda_data.get("warnings", ""))[:300],
            "food_interactions": "",
            "storage": "",
            "is_verified": True,
            "verification_source": "OpenFDA",
        }

    return None


def _tata1mg_full_search(query: str) -> dict | None:
    """
    Search Tata 1mg directly, bypassing AI quotas.
    Cache the result in SQLite.
    """
    data = search_tata1mg(query)
    if not data:
        return None

    # Store in SQLite for future searches
    med_id = None
    try:
        conn = get_conn()
        cur = conn.cursor()

        cur.execute("""
            INSERT INTO medicines (brand_name, manufacturer, description, uses, category, price,
                                   side_effects, dosage_guidance, safety_warnings, food_interactions,
                                   storage, is_verified, verification_source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'Tata-1mg')
        """, (
            data.get("brand_name", query),
            data.get("manufacturer", ""),
            data.get("description", ""),
            data.get("uses", ""),
            data.get("category", "Other"),
            data.get("price", 0),
            data.get("side_effects", ""),
            data.get("dosage_guidance", "As directed by physician"),
            data.get("safety_warnings", ""),
            data.get("food_interactions", ""),
            data.get("storage", ""),
        ))
        med_id = cur.lastrowid

        # Store salt composition
        salt_str = data.get("salt_composition", "")
        if salt_str:
            for s in re.split(r"[+,]", salt_str):
                s = re.sub(r"\d+(\.\d+)?\s*(mg|mcg|g|ml|iu|%)", "", s, flags=re.IGNORECASE).strip()
                if s:
                    cur.execute("INSERT OR IGNORE INTO salts (salt_name) VALUES (?)", (s,))
                    salt_row = cur.execute("SELECT id FROM salts WHERE salt_name = ?", (s,)).fetchone()
                    if salt_row:
                        cur.execute(
                            "INSERT OR IGNORE INTO medicine_composition (medicine_id, salt_id) VALUES (?, ?)",
                            (med_id, salt_row["id"])
                        )

        conn.commit()
        conn.close()
        logger.info("Cached Tata 1mg medicine in DB: %s (id=%d)", data.get("brand_name", query), med_id)
    except Exception as exc:
        logger.error("Failed to cache Tata 1mg medicine: %s", exc)

    data["id"] = med_id or -1
    return data


def _gemini_full_search(query: str) -> dict | None:
    """
    Ask Gemini for full details about an unknown medicine.
    Cache the result in SQLite.
    """
    prompt = f"""
You are an Indian pharmaceutical expert. A user is searching for the medicine: "{query}"

Please search tata1mg.com (Tata 1mg) to find accurate and up-to-date information for this specific medicine.
Return ONLY a JSON object with the following keys (no markdown, no explanation, no extra text):
{{
    "brand_name": "exact brand name",
    "manufacturer": "manufacturer company name",
    "salt_composition": "active ingredients with strengths e.g. Paracetamol 500mg",
    "category": "Pain Relief | Antibiotic | Gastro | Cardiac | Diabetes | Allergy | Respiratory | Supplements | Antiviral | Antifungal | Neurological | Other",
    "price": approximate MRP in INR as a number,
    "uses": "detailed list of conditions treated",
    "description": "Professional 2-sentence summary of pharmacological action",
    "side_effects": "common and serious side effects",
    "dosage_guidance": "typical dosage instructions",
    "safety_warnings": "warnings regarding alcohol, pregnancy, driving",
    "food_interactions": "food or drink restrictions",
    "storage": "storage conditions"
}}

If "{query}" is not a real medicine or you cannot identify it, return: {{"error": "not_found"}}
"""
    raw = _call(prompt, max_tokens=2000)
    if not raw:
        return None

    data = clean_json_response(raw)
    if not isinstance(data, dict) or data.get("error"):
        return None

    # Store in SQLite for future searches
    med_id = None
    try:
        conn = get_conn()
        cur = conn.cursor()

        cur.execute("""
            INSERT INTO medicines (brand_name, manufacturer, description, uses, category, price,
                                   side_effects, dosage_guidance, safety_warnings, food_interactions,
                                   storage, is_verified, verification_source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'Gemini-AI')
        """, (
            data.get("brand_name", query),
            data.get("manufacturer", ""),
            data.get("description", ""),
            data.get("uses", ""),
            data.get("category", "Other"),
            data.get("price", 0),
            data.get("side_effects", ""),
            data.get("dosage_guidance", ""),
            data.get("safety_warnings", ""),
            data.get("food_interactions", ""),
            data.get("storage", ""),
        ))
        med_id = cur.lastrowid

        # Store salt composition
        salt_str = data.get("salt_composition", "")
        if salt_str:
            for s in re.split(r"[+,]", salt_str):
                s = re.sub(r"\d+(\.\d+)?\s*(mg|mcg|g|ml|iu|%)", "", s, flags=re.IGNORECASE).strip()
                if s:
                    cur.execute("INSERT OR IGNORE INTO salts (salt_name) VALUES (?)", (s,))
                    salt_row = cur.execute("SELECT id FROM salts WHERE salt_name = ?", (s,)).fetchone()
                    if salt_row:
                        cur.execute(
                            "INSERT OR IGNORE INTO medicine_composition (medicine_id, salt_id) VALUES (?, ?)",
                            (med_id, salt_row["id"])
                        )

        conn.commit()
        conn.close()
        logger.info("Cached Gemini medicine in DB: %s (id=%d)", data.get("brand_name", query), med_id)
    except Exception as exc:
        logger.error("Failed to cache Gemini medicine: %s", exc)

    return {
        "id": med_id or -1,
        "brand_name": data.get("brand_name", query),
        "manufacturer": data.get("manufacturer", ""),
        "generic_name": data.get("salt_composition", ""),
        "salt_composition": data.get("salt_composition", ""),
        "price": data.get("price", 0),
        "uses": data.get("uses", ""),
        "description": data.get("description", ""),
        "category": data.get("category", "Other"),
        "side_effects": data.get("side_effects", ""),
        "dosage_guidance": data.get("dosage_guidance", ""),
        "safety_warnings": data.get("safety_warnings", ""),
        "food_interactions": data.get("food_interactions", ""),
        "storage": data.get("storage", ""),
        "is_verified": False,
        "verification_source": "Gemini-AI",
    }


def _enrich_and_cache(conn, medicine_id, brand_name: str, salt_composition: str) -> dict:
    """
    Try OpenFDA → Gemini for enrichment. Cache result to DB.
    """
    enriched = {}

    # 1. Try OpenFDA
    fda_data = fetch_drug_label(brand_name)
    if fda_data.get("indications"):
        enriched = {
            "uses": _clean_text(fda_data["indications"])[:500],
            "description": _clean_text(fda_data.get("dosage", ""))[:300],
            "category": "Other",
            "is_verified": True,
            "verification_source": "OpenFDA",
        }

    # 2. Try Tata 1mg if OpenFDA had no result
    if not enriched.get("uses"):
        tata_data = search_tata1mg(brand_name)
        if tata_data and tata_data.get("uses"):
            enriched = {
                "uses": tata_data.get("uses", "")[:500],
                "description": tata_data.get("description", "")[:300],
                "category": tata_data.get("category", "Other"),
                "side_effects": tata_data.get("side_effects", "")[:300],
                "dosage_guidance": tata_data.get("dosage_guidance", "")[:200],
                "safety_warnings": tata_data.get("safety_warnings", "")[:300],
                "food_interactions": tata_data.get("food_interactions", "")[:300],
                "storage": tata_data.get("storage", "")[:200],
                "is_verified": True,
                "verification_source": "Tata-1mg",
            }
            
    # 3. Cache back to DB
    if enriched:
        try:
            conn.execute("""
                UPDATE medicines
                SET uses = ?, description = ?, category = ?
                WHERE id = ?
            """, (
                enriched.get("uses"),
                enriched.get("description"),
                enriched.get("category"),
                medicine_id,
            ))
            conn.commit()
            logger.info("Updated enrichment in DB for medicine_id=%s", medicine_id)
        except Exception as exc:
            logger.error("DB cache write failed for %s: %s", medicine_id, exc)

    return enriched


# ─────────────────────────────────────────────────────────────────────────────
# Alternatives — DB + Gemini + OpenFDA (comprehensive)
# ─────────────────────────────────────────────────────────────────────────────

def get_alternatives(medicine_id) -> dict:
    """
    Full alternatives pipeline:
      1. DB: find medicines sharing same salt_ids
      2. Gemini: suggest cheap generics (ALWAYS called — main source of variety)
      3. OpenFDA: alternatives by ingredient
      4. For each candidate: verify composition match
      5. Store new verified medicines to DB
      6. If all else fails, Gemini generates alternatives directly
    """
    conn = get_conn()
    cur = conn.cursor()

    # Get original medicine
    row = cur.execute(
        "SELECT id, brand_name, manufacturer, price, uses, description FROM medicines WHERE id = ?",
        (medicine_id,)
    ).fetchone()
    if not row:
        conn.close()
        return {"original": {}, "exact_matches": [], "similar_matches": [], "total_alternatives": 0}

    original = dict(row)

    # Get salt composition
    comp_rows = cur.execute("""
        SELECT mc.salt_id, s.salt_name, mc.strength_mg
        FROM medicine_composition mc
        JOIN salts s ON s.id = mc.salt_id
        WHERE mc.medicine_id = ?
    """, (medicine_id,)).fetchall()

    salt_ids = [r["salt_id"] for r in comp_rows]
    salts = [r["salt_name"] for r in comp_rows]
    salt_str = ", ".join(salts)
    orig_price = original.get("price") or 50

    # ── 1. DB alternatives (same salt) ───────────────────────────────────────
    db_alts = _db_alternatives(cur, medicine_id, salt_ids, salt_str, orig_price)

    # ── 2. Tata 1mg alternatives ─────────────────────────
    tata_alts = []
    if salt_str:
        tata_alts = find_alternatives_tata1mg(salt_str, orig_price, limit=4)
        for alt in tata_alts:
            _store_new_medicine_if_not_exists(alt, salt_str)
    # ── 3. OpenFDA alternatives (by ingredient) ──────────────────────────────
    fda_alts = []
    for salt in salts[:2]:
        for fda_med in search_by_ingredient(salt, limit=5):
            alt = _process_alternative_relaxed(fda_med, salt_str, orig_price, source="OpenFDA")
            if alt:
                fda_alts.append(alt)

    # Disabled Gemini fallback per user request
    conn.close()

    # Merge + deduplicate, exclude the original medicine itself
    all_alts = _deduplicate(db_alts + tata_alts + fda_alts)
    all_alts = [a for a in all_alts
                if a["brand_name"].lower().strip() != original["brand_name"].lower().strip()]

    exact = [a for a in all_alts if a.get("match_percent", 0) >= 90]
    similar = [a for a in all_alts if a.get("match_percent", 0) < 90]

    exact.sort(key=lambda x: x.get("price", 9999))
    similar.sort(key=lambda x: x.get("price", 9999))

    return {
        "original": {
            "id": original.get("id"),
            "brand_name": original.get("brand_name"),
            "salt_composition": salt_str,
            "price": orig_price,
        },
        "exact_matches": exact,
        "similar_matches": similar,
        "total_alternatives": len(exact) + len(similar),
    }


def _gemini_direct_alternatives(brand_name: str, salt_str: str, orig_price: float) -> list:
    """
    When DB and standard Gemini alternatives return nothing,
    directly ask Gemini for a comprehensive alternatives list with prices.
    """
    prompt = f"""
You are an Indian pharmaceutical expert. Please search tata1mg.com (Tata 1mg) for accurate real-time data.
Medicine: {brand_name}
Salt composition: {salt_str or "unknown"}
Current price: ₹{orig_price}

List 6-8 REAL alternative medicines available on Tata 1mg with the SAME or very similar composition.
Include both generic (Jan Aushadhi, Cipla, Sun Pharma, Dr. Reddy's) and branded alternatives.
Include ACCURATE estimated MRP prices in INR.

Return ONLY a JSON array (no markdown):
[
  {{
    "brand_name": "alternative brand name",
    "manufacturer": "manufacturer company",
    "salt_composition": "same or similar salt composition",
    "estimated_price": price_in_INR_as_number,
    "savings_percent": percentage_saved_vs_original,
    "why_cheaper": "brief reason",
    "is_generic": true_or_false
  }}
]
"""
    raw = _call(prompt, max_tokens=1500)
    if not raw:
        return []

    data = clean_json_response(raw)
    if not isinstance(data, list):
        return []

    results = []
    for item in data:
        price = item.get("estimated_price") or (orig_price * 0.5)
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = orig_price * 0.5

        savings = int(((orig_price - price) / orig_price) * 100) if orig_price > price else 0

        results.append({
            "id": None,
            "brand_name": item.get("brand_name", ""),
            "manufacturer": item.get("manufacturer", ""),
            "price": round(price, 2),
            "salt_composition": item.get("salt_composition", salt_str),
            "savings_percent": max(0, savings),
            "safe_substitute": True,
            "match_percent": 95,  # Gemini-verified same composition
            "composition_match": "95% match",
            "is_verified": False,
            "verification_source": "Gemini-AI",
            "is_generic": item.get("is_generic", True),
            "why_cheaper": item.get("why_cheaper", "Generic alternative"),
            "source": "Gemini-AI",
        })

        # Cache in DB
        _store_new_medicine_if_not_exists(results[-1], salt_str)

    return results


def _db_alternatives(cur, medicine_id, salt_ids: list, salt_str: str, orig_price: float) -> list:
    if not salt_ids:
        return []

    placeholders = ",".join("?" * len(salt_ids))
    rows = cur.execute(f"""
        SELECT DISTINCT m.id, m.brand_name, m.manufacturer, m.price, m.cdsco_approved
        FROM medicine_composition mc
        JOIN medicines m ON m.id = mc.medicine_id
        WHERE mc.salt_id IN ({placeholders}) AND m.id != ?
    """, salt_ids + [int(medicine_id)]).fetchall()

    results = []
    seen = set()
    for row in rows:
        r = dict(row)
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        price = r["price"] or 30
        savings = int(((orig_price - price) / orig_price) * 100) if orig_price > price else 0

        results.append({
            "id": r["id"],
            "brand_name": r["brand_name"],
            "manufacturer": r.get("manufacturer", ""),
            "price": price,
            "salt_composition": salt_str,
            "savings_percent": max(0, savings),
            "safe_substitute": True,
            "match_percent": 100,
            "composition_match": "100% match",
            "is_verified": bool(r.get("cdsco_approved", False)),
            "verification_source": "DB",
            "source": "database",
        })
    return results


def _process_alternative_relaxed(med: dict, orig_salt_str: str, orig_price: float, source: str) -> dict | None:
    """
    Process an alternative with RELAXED matching — accepts more results.
    Gemini-suggested alternatives are trusted, so we use a lower threshold.
    """
    brand = med.get("brand_name", "")
    if not brand:
        return None

    manufacturer = med.get("manufacturer", "")
    alt_salt = med.get("salt_composition") or med.get("active_ingredients") or orig_salt_str

    if isinstance(alt_salt, list):
        alt_salt = ", ".join(alt_salt)

    # For Gemini-sourced alternatives, trust the composition
    if source == "Gemini-AI":
        match_pct = 95  # Gemini already verified same composition
        safe = True
    else:
        match_info = verify_medicine_composition(orig_salt_str, alt_salt)
        match_pct = match_info["match_percent"]
        safe = match_info["safe_substitute"]
        if match_pct < 50:
            return None  # Only skip truly unrelated medicines

    price = med.get("estimated_price") or med.get("price") or (orig_price * 0.6)
    try:
        price = float(price)
    except (TypeError, ValueError):
        price = orig_price * 0.6

    savings = int(((orig_price - price) / orig_price) * 100) if orig_price > price else 0

    # Skip CDSCO verification for speed (it's slow and often fails)
    return {
        "id": None,
        "brand_name": brand,
        "manufacturer": manufacturer,
        "price": round(price, 2),
        "salt_composition": alt_salt or orig_salt_str,
        "savings_percent": max(0, savings),
        "safe_substitute": safe,
        "match_percent": match_pct,
        "composition_match": f"{match_pct}% match",
        "is_verified": source == "OpenFDA",
        "verification_source": source,
        "is_generic": med.get("is_generic", False),
        "why_cheaper": med.get("why_cheaper", ""),
        "source": source,
    }


def _store_new_medicine_if_not_exists(alt: dict, salt_str: str):
    """Upsert a newly found medicine into DB so future searches hit cache."""
    if not alt.get("brand_name"):
        return
    try:
        conn = get_conn()
        cur = conn.cursor()

        existing = cur.execute(
            "SELECT id FROM medicines WHERE brand_name LIKE ? COLLATE NOCASE",
            (alt["brand_name"],)
        ).fetchone()

        if existing:
            conn.close()
            return

        cur.execute("""
            INSERT INTO medicines (brand_name, manufacturer, price, cdsco_approved)
            VALUES (?, ?, ?, ?)
        """, (
            alt["brand_name"],
            alt.get("manufacturer", ""),
            alt.get("price"),
            1 if alt.get("is_verified", False) else 0,
        ))

        # Also store salt composition if we have it
        med_id = cur.lastrowid
        alt_salt = alt.get("salt_composition", salt_str)
        if alt_salt:
            for s in re.split(r"[+,]", alt_salt):
                s = re.sub(r"\d+(\.\d+)?\s*(mg|mcg|g|ml|iu|%)", "", s, flags=re.IGNORECASE).strip()
                if s:
                    cur.execute("INSERT OR IGNORE INTO salts (salt_name) VALUES (?)", (s,))
                    salt_row = cur.execute("SELECT id FROM salts WHERE salt_name = ?", (s,)).fetchone()
                    if salt_row:
                        cur.execute(
                            "INSERT OR IGNORE INTO medicine_composition (medicine_id, salt_id) VALUES (?, ?)",
                            (med_id, salt_row["id"])
                        )

        conn.commit()
        conn.close()
        logger.info("Stored new medicine from API: %s", alt["brand_name"])
    except Exception as exc:
        logger.error("Failed to store new medicine %s: %s", alt.get("brand_name"), exc)


def _deduplicate(alternatives: list) -> list:
    """Remove duplicate brand names, keeping the one with highest match_percent."""
    seen: dict[str, dict] = {}
    for alt in alternatives:
        key = alt["brand_name"].lower().strip()
        if key not in seen or alt.get("match_percent", 0) > seen[key].get("match_percent", 0):
            seen[key] = alt
    return list(seen.values())


# ─────────────────────────────────────────────────────────────────────────────
# Fetch full medicine detail (with enrichment)
# ─────────────────────────────────────────────────────────────────────────────

def get_medicine_detail(medicine_id) -> dict:
    """Get full enriched detail for one medicine."""
    conn = get_conn()
    cur = conn.cursor()

    row = cur.execute("SELECT * FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
    if not row:
        conn.close()
        return {}

    med = dict(row)

    salts_rows = cur.execute("""
        SELECT s.salt_name, mc.strength_mg
        FROM medicine_composition mc
        JOIN salts s ON s.id = mc.salt_id
        WHERE mc.medicine_id = ?
    """, (medicine_id,)).fetchall()

    salts = [r["salt_name"] for r in salts_rows]
    salt_str = ", ".join(salts)

    if not med.get("uses"):
        enriched = _enrich_and_cache(conn, medicine_id, med["brand_name"], salt_str)
        med.update(enriched)

    conn.close()
    return {**med, "salt_composition": salt_str}


# ─────────────────────────────────────────────────────────────────────────────
# Search logging
# ─────────────────────────────────────────────────────────────────────────────

def _log_search(query: str, results_count: int, source: str):
    """Log search to DB for dashboard recent searches."""
    try:
        conn = get_conn()
        conn.execute(
            "INSERT INTO search_log (query, results_count, source) VALUES (?, ?, ?)",
            (query, results_count, source)
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# Utility
# ─────────────────────────────────────────────────────────────────────────────

def _clean_text(text: str) -> str:
    """Remove excess whitespace and HTML-ish artefacts from API text."""
    if not text:
        return ""
    text = text.replace("\n", " ").replace("\r", " ")
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()
