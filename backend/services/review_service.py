"""
review_service.py — SQLite-backed review service
"""
from db import get_conn


def get_reviews(medicine_id):
    """Get reviews for a medicine from SQLite."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM reviews WHERE medicine_id = ? ORDER BY created_at DESC",
        (medicine_id,)
    ).fetchall()
    conn.close()
    return {"reviews": [dict(r) for r in rows]}


def add_review(data: dict):
    """Add a review to SQLite."""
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