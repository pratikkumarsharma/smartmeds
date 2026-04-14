"""
stats_routes.py — Dashboard statistics from SQLite
"""
import datetime
from flask import Blueprint, jsonify
from db import get_conn

stats_bp = Blueprint("stats", __name__)


@stats_bp.route("/stats")
def stats():
    conn = get_conn()
    cur = conn.cursor()

    med_count = cur.execute("SELECT COUNT(*) FROM medicines").fetchone()[0]
    pharm_count = 0  # Pharmacies are dynamic via Overpass now
    rev_count = cur.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]

    # Try to count Overpass pharmacies as a rough estimate, or use fallback
    try:
        from services.pharmacy_service import get_nearby_pharmacies
        pharm_count = len(get_nearby_pharmacies())
    except Exception:
        pharm_count = 10

    # ── Category breakdown ──
    all_meds = cur.execute(
        "SELECT id, brand_name, category, price, manufacturer FROM medicines"
    ).fetchall()

    cat_map = {}
    for m in all_meds:
        cat = m["category"] or "General"
        if cat not in cat_map:
            cat_map[cat] = {"count": 0, "total_price": 0}
        cat_map[cat]["count"] += 1
        cat_map[cat]["total_price"] += float(m["price"] or 0)

    categories = [
        {
            "name": name[:12],
            "count": info["count"],
            "avg_price": round(info["total_price"] / info["count"], 0) if info["count"] else 0,
        }
        for name, info in sorted(cat_map.items(), key=lambda x: -x[1]["count"])[:7]
    ]

    # ── Top savings ──
    top_savings = []
    try:
        # Build medicine → salts map
        comp_rows = cur.execute("""
            SELECT mc.medicine_id, s.salt_name
            FROM medicine_composition mc
            JOIN salts s ON s.id = mc.salt_id
        """).fetchall()

        med_salt_map = {}
        for c in comp_rows:
            mid = c["medicine_id"]
            if mid not in med_salt_map:
                med_salt_map[mid] = []
            med_salt_map[mid].append(c["salt_name"])

        # Group medicines by salt composition
        salt_groups = {}
        for m in all_meds:
            mid = m["id"]
            salts = med_salt_map.get(mid, [])
            salt_key = ", ".join(sorted(salts)).lower() if salts else ""
            if not salt_key:
                continue
            price = float(m["price"] or 0)
            if price <= 0:
                continue
            if salt_key not in salt_groups:
                salt_groups[salt_key] = []
            salt_groups[salt_key].append(dict(m))

        for salt_key, meds in salt_groups.items():
            if len(meds) < 2:
                continue
            sorted_meds = sorted(meds, key=lambda x: float(x.get("price", 0)))
            cheapest = sorted_meds[0]
            expensive = sorted_meds[-1]
            cheap_price = float(cheapest.get("price", 0))
            exp_price = float(expensive.get("price", 0))
            if exp_price > cheap_price and exp_price > 0:
                saving_pct = round((1 - cheap_price / exp_price) * 100)
                if saving_pct >= 10:
                    top_savings.append({
                        "expensive_brand": expensive.get("brand_name", ""),
                        "cheapest_brand": cheapest.get("brand_name", ""),
                        "savings_percent": saving_pct,
                        "savings_amount": round(exp_price - cheap_price),
                        "salt_composition": ", ".join(med_salt_map.get(expensive["id"], [])),
                    })
        top_savings.sort(key=lambda x: -x["savings_percent"])
        top_savings = top_savings[:5]
    except Exception:
        top_savings = []

    # ── Recent searches (from search_log table) ──
    recent_rows = cur.execute("""
        SELECT query, results_count, created_at
        FROM search_log
        ORDER BY created_at DESC
        LIMIT 8
    """).fetchall()

    recent_searches = []
    for r in recent_rows:
        recent_searches.append({
            "query": r["query"],
            "timestamp": r["created_at"],
            "results_count": r["results_count"],
        })

    # If no search log entries yet, show placeholder
    if not recent_searches:
        now = datetime.datetime.now()
        recent_searches = [
            {"query": "paracetamol", "timestamp": (now - datetime.timedelta(hours=1)).isoformat(), "results_count": 3},
            {"query": "azithromycin", "timestamp": (now - datetime.timedelta(hours=3)).isoformat(), "results_count": 2},
            {"query": "metformin", "timestamp": (now - datetime.timedelta(hours=6)).isoformat(), "results_count": 2},
        ]

    conn.close()

    return jsonify({
        "total_medicines": med_count,
        "total_pharmacies": pharm_count,
        "total_reviews": rev_count,
        "average_savings": top_savings[0]["savings_percent"] if top_savings else 40,
        "categories": categories,
        "top_savings": top_savings,
        "recent_searches": recent_searches,
    })