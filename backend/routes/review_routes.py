"""
review_routes.py — SQLite-backed reviews
"""
from flask import Blueprint, request, jsonify
from db import get_conn

review_bp = Blueprint("review", __name__)


@review_bp.route("/")
def all_reviews():
    """Return the most recent reviews across all medicines."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT r.*, m.brand_name as medicine_brand
        FROM reviews r
        LEFT JOIN medicines m ON m.id = r.medicine_id
        ORDER BY r.created_at DESC
        LIMIT 20
    """).fetchall()
    conn.close()

    reviews = []
    for r in rows:
        d = dict(r)
        if not d.get("medicine_name"):
            d["medicine_name"] = d.get("medicine_brand", "Unknown")
        reviews.append(d)

    return jsonify({"reviews": reviews, "total": len(reviews)})


@review_bp.route("/<medicine_id>")
def reviews(medicine_id):
    """Get reviews for a specific medicine."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM reviews WHERE medicine_id = ? ORDER BY created_at DESC",
        (medicine_id,)
    ).fetchall()
    conn.close()
    return jsonify({"reviews": [dict(r) for r in rows]})


@review_bp.route("", methods=["POST"])
def add():
    """Add a new review."""
    data = request.json or {}
    conn = get_conn()
    conn.execute("""
        INSERT INTO reviews (medicine_id, medicine_name, user_name, rating, comment)
        VALUES (?, ?, ?, ?, ?)
    """, (
        data.get("medicine_id"),
        data.get("medicine_name", ""),
        data.get("user_name", "Anonymous"),
        data.get("rating", 5),
        data.get("comment", ""),
    ))
    conn.commit()
    conn.close()
    return jsonify({"message": "Review added", "success": True})