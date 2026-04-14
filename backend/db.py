"""
db.py — SQLite database layer
─────────────────────────────
Replaces Supabase with a local SQLite database.
All tables are created on first import.
"""

import sqlite3
import os
import logging

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), "smartmeds.db")


def get_conn():
    """Get a new SQLite connection with row_factory."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """Create all tables if they don't exist."""
    conn = get_conn()
    cur = conn.cursor()

    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT DEFAULT '',
        role TEXT DEFAULT 'customer',
        phone TEXT DEFAULT '',
        location TEXT DEFAULT '',
        allergies TEXT DEFAULT '',
        blood_group TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS medicines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        brand_name TEXT NOT NULL,
        manufacturer TEXT DEFAULT '',
        description TEXT DEFAULT '',
        uses TEXT DEFAULT '',
        category TEXT DEFAULT 'General',
        price REAL DEFAULT 0,
        side_effects TEXT DEFAULT '',
        dosage_guidance TEXT DEFAULT '',
        safety_warnings TEXT DEFAULT '',
        food_interactions TEXT DEFAULT '',
        storage TEXT DEFAULT '',
        is_verified INTEGER DEFAULT 0,
        verification_source TEXT DEFAULT '',
        cdsco_approved INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS salts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        salt_name TEXT UNIQUE NOT NULL
    );

    CREATE TABLE IF NOT EXISTS medicine_composition (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        medicine_id INTEGER NOT NULL,
        salt_id INTEGER NOT NULL,
        strength_mg REAL DEFAULT 0,
        FOREIGN KEY (medicine_id) REFERENCES medicines(id),
        FOREIGN KEY (salt_id) REFERENCES salts(id),
        UNIQUE(medicine_id, salt_id)
    );

    CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        medicine_id INTEGER,
        medicine_name TEXT DEFAULT '',
        user_name TEXT DEFAULT 'Anonymous',
        rating INTEGER DEFAULT 5,
        comment TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS search_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query TEXT NOT NULL,
        results_count INTEGER DEFAULT 0,
        source TEXT DEFAULT 'db',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_medicines_brand ON medicines(brand_name COLLATE NOCASE);
    CREATE INDEX IF NOT EXISTS idx_salts_name ON salts(salt_name COLLATE NOCASE);
    CREATE INDEX IF NOT EXISTS idx_composition_med ON medicine_composition(medicine_id);
    CREATE INDEX IF NOT EXISTS idx_composition_salt ON medicine_composition(salt_id);
    """)

    conn.commit()
    conn.close()
    logger.info("SQLite database initialized at %s", DB_PATH)


def seed_initial_data():
    """Seed some common Indian medicines if DB is empty."""
    conn = get_conn()
    cur = conn.cursor()

    count = cur.execute("SELECT COUNT(*) FROM medicines").fetchone()[0]
    if count > 0:
        conn.close()
        return

    logger.info("Seeding initial medicine data...")

    medicines_data = [
        ("Dolo 650", "Micro Labs", "Paracetamol 650mg tablet for pain and fever relief", "Fever, headache, body pain, toothache, cold and flu",
         "Pain Relief", 30, "Paracetamol", 650),
        ("Crocin 500", "GSK", "Paracetamol 500mg tablet", "Fever, mild to moderate pain, headache",
         "Pain Relief", 25, "Paracetamol", 500),
        ("Calpol 500", "GSK", "Paracetamol 500mg tablet for children and adults", "Fever, pain relief",
         "Pain Relief", 22, "Paracetamol", 500),
        ("Azithral 500", "Alembic Pharma", "Azithromycin 500mg antibiotic tablet", "Bacterial infections, respiratory infections, skin infections",
         "Antibiotic", 95, "Azithromycin", 500),
        ("Zithromax", "Pfizer", "Azithromycin 500mg", "Bacterial infections, pneumonia, bronchitis",
         "Antibiotic", 180, "Azithromycin", 500),
        ("Pan 40", "Alkem", "Pantoprazole 40mg gastro-resistant tablet", "Acid reflux, GERD, stomach ulcers",
         "Gastro", 65, "Pantoprazole", 40),
        ("Pantocid 40", "Sun Pharma", "Pantoprazole 40mg tablet", "Acidity, peptic ulcer, GERD",
         "Gastro", 85, "Pantoprazole", 40),
        ("Cetrizine", "Various", "Cetirizine 10mg antihistamine tablet", "Allergic rhinitis, urticaria, hay fever",
         "Allergy", 15, "Cetirizine", 10),
        ("Zyrtec", "Johnson & Johnson", "Cetirizine 10mg", "Allergies, sneezing, runny nose",
         "Allergy", 55, "Cetirizine", 10),
        ("Glycomet 500", "USV", "Metformin 500mg for diabetes management", "Type 2 diabetes, blood sugar control",
         "Diabetes", 25, "Metformin", 500),
        ("Glucophage", "Merck", "Metformin 500mg", "Type 2 diabetes mellitus",
         "Diabetes", 80, "Metformin", 500),
        ("Amoxyclav 625", "Alkem", "Amoxicillin + Clavulanic Acid", "Bacterial infections, UTI, respiratory infections",
         "Antibiotic", 120, "Amoxicillin+Clavulanic Acid", 625),
        ("Augmentin 625", "GSK", "Amoxicillin + Clavulanic Acid 625mg", "Bacterial infections, sinusitis, pneumonia",
         "Antibiotic", 210, "Amoxicillin+Clavulanic Acid", 625),
        ("Ecosprin 75", "USV", "Aspirin 75mg for cardiac protection", "Blood thinning, heart attack prevention",
         "Cardiac", 18, "Aspirin", 75),
        ("Telma 40", "Glenmark", "Telmisartan 40mg", "Hypertension, high blood pressure",
         "Cardiac", 75, "Telmisartan", 40),
        ("Montair LC", "Cipla", "Montelukast + Levocetirizine", "Allergic rhinitis, asthma, seasonal allergies",
         "Respiratory", 120, "Montelukast+Levocetirizine", 10),
        ("Shelcal 500", "Torrent", "Calcium + Vitamin D3 supplement", "Calcium deficiency, bone health, osteoporosis prevention",
         "Supplements", 130, "Calcium+Vitamin D3", 500),
        ("Becosules", "Pfizer", "Multivitamin B-complex capsules", "Vitamin B deficiency, mouth ulcers, general weakness",
         "Supplements", 35, "Vitamin B Complex", 0),
        ("Combiflam", "Sanofi", "Ibuprofen 400mg + Paracetamol 325mg", "Pain, inflammation, headache, toothache, body pain",
         "Pain Relief", 35, "Ibuprofen+Paracetamol", 400),
        ("Allegra 120", "Sanofi", "Fexofenadine 120mg", "Seasonal allergies, chronic urticaria",
         "Allergy", 150, "Fexofenadine", 120),
        ("Omez 20", "Dr Reddy's", "Omeprazole 20mg", "Acidity, GERD, peptic ulcers",
         "Gastro", 55, "Omeprazole", 20),
        ("Atorva 10", "Zydus", "Atorvastatin 10mg", "High cholesterol, cardiovascular prevention",
         "Cardiac", 60, "Atorvastatin", 10),
        ("Lipitor", "Pfizer", "Atorvastatin 10mg", "High cholesterol, heart disease prevention",
         "Cardiac", 180, "Atorvastatin", 10),
    ]

    for (brand, mfg, desc, uses, cat, price, salt, strength) in medicines_data:
        cur.execute("""
            INSERT INTO medicines (brand_name, manufacturer, description, uses, category, price)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (brand, mfg, desc, uses, cat, price))
        med_id = cur.lastrowid

        # Handle compound salts (e.g. "Amoxicillin+Clavulanic Acid")
        for s in salt.split("+"):
            s = s.strip()
            cur.execute("INSERT OR IGNORE INTO salts (salt_name) VALUES (?)", (s,))
            salt_id = cur.execute("SELECT id FROM salts WHERE salt_name = ?", (s,)).fetchone()[0]
            cur.execute("""
                INSERT OR IGNORE INTO medicine_composition (medicine_id, salt_id, strength_mg)
                VALUES (?, ?, ?)
            """, (med_id, salt_id, strength))

    # Seed some reviews
    reviews_data = [
        (1, "Dolo 650", "Rahul S.", 5, "Very effective for fever. Works within 30 minutes."),
        (1, "Dolo 650", "Priya M.", 4, "Good medicine but causes slight drowsiness."),
        (4, "Azithral 500", "Amit K.", 5, "Completed the full course. Infection cleared completely."),
        (6, "Pan 40", "Sneha R.", 4, "Really helps with my acid reflux issues."),
        (10, "Glycomet 500", "Vijay P.", 5, "Been using for 2 years. Blood sugar well controlled."),
    ]
    for (med_id, med_name, user, rating, comment) in reviews_data:
        cur.execute("""
            INSERT INTO reviews (medicine_id, medicine_name, user_name, rating, comment)
            VALUES (?, ?, ?, ?, ?)
        """, (med_id, med_name, user, rating, comment))

    conn.commit()
    conn.close()
    logger.info("Seeded %d medicines into database", len(medicines_data))


# Initialize on import
init_db()
seed_initial_data()