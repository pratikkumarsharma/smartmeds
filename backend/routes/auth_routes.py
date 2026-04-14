"""
auth_routes.py — SQLite-backed authentication
───────────────────────────────────────────────
Simple email/password auth backed by SQLite users table.
Passwords are hashed with SHA-256.

Endpoints:
  POST /api/auth/register  → create user
  POST /api/auth/login     → authenticate, return user object
  GET  /api/auth/user/:id  → fetch user profile
  PUT  /api/auth/user/:id  → update user profile
"""

import hashlib
from flask import Blueprint, request, jsonify
from db import get_conn

auth_bp = Blueprint("auth", __name__)


def _hash_pw(password: str) -> str:
    """Simple SHA-256 hash (swap for bcrypt in production)."""
    return hashlib.sha256(password.encode()).hexdigest()


# ── Register ─────────────────────────────────────────────────────────────────

@auth_bp.route("/register", methods=["POST"])
def register():
    body = request.json or {}
    name = body.get("name", "").strip()
    email = body.get("email", "").strip().lower()
    password = body.get("password", "")
    role = body.get("role", "customer")
    if role not in ("customer", "vendor"):
        role = "customer"

    if not name or not email or not password:
        return jsonify({"error": "Name, email, and password are required"}), 400

    conn = get_conn()
    cur = conn.cursor()

    # Check if email exists
    existing = cur.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        conn.close()
        return jsonify({"error": "An account with this email already exists"}), 409

    cur.execute("""
        INSERT INTO users (name, email, password_hash, role)
        VALUES (?, ?, ?, ?)
    """, (name, email, _hash_pw(password), role))
    conn.commit()

    user_id = cur.lastrowid
    conn.close()

    return jsonify({
        "success": True,
        "user": {
            "id": user_id,
            "name": name,
            "email": email,
            "role": role,
        },
    }), 201


# ── Login ─────────────────────────────────────────────────────────────────────

@auth_bp.route("/login", methods=["POST"])
def login():
    body = request.json or {}
    email = body.get("email", "").strip().lower()
    password = body.get("password", "")

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    conn = get_conn()
    cur = conn.cursor()

    row = cur.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "No account found with this email"}), 404

    user = dict(row)

    # Check password
    pw_hash = user.get("password_hash", "")
    if pw_hash and pw_hash != _hash_pw(password):
        conn.close()
        return jsonify({"error": "Incorrect password"}), 401

    # If no password stored yet (legacy), accept and store
    if not pw_hash:
        cur.execute("UPDATE users SET password_hash = ? WHERE id = ?", (_hash_pw(password), user["id"]))
        conn.commit()

    conn.close()

    return jsonify({
        "success": True,
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "role": user.get("role", "customer"),
            "phone": user.get("phone", ""),
            "location": user.get("location", ""),
            "allergies": user.get("allergies", ""),
            "blood_group": user.get("blood_group", ""),
        },
    })


# ── Get user profile ─────────────────────────────────────────────────────────

@auth_bp.route("/user/<user_id>", methods=["GET"])
def get_user(user_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()

    if not row:
        return jsonify({"error": "User not found"}), 404

    user = dict(row)
    return jsonify({
        "id": user["id"],
        "name": user["name"],
        "email": user["email"],
        "role": user.get("role", "customer"),
        "phone": user.get("phone", ""),
        "location": user.get("location", ""),
        "allergies": user.get("allergies", ""),
        "blood_group": user.get("blood_group", ""),
        "created_at": user.get("created_at", ""),
    })


# ── Update profile ───────────────────────────────────────────────────────────

@auth_bp.route("/user/<user_id>", methods=["PUT"])
def update_user(user_id):
    body = request.json or {}
    allowed = ("name", "email", "phone", "location", "allergies", "blood_group")
    updates = {k: v for k, v in body.items() if k in allowed}

    if not updates:
        return jsonify({"error": "No fields to update"}), 400

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [user_id]

    conn = get_conn()
    conn.execute(f"UPDATE users SET {set_clause} WHERE id = ?", values)
    conn.commit()
    conn.close()

    return jsonify({"success": True})
