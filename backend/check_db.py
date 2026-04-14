import sqlite3

conn = sqlite3.connect('smartmeds.db')
cur = conn.cursor()

print("Total medicines:", cur.execute('SELECT COUNT(*) FROM medicines').fetchone()[0])
print()

print("Sample medicines:")
rows = cur.execute('SELECT id, brand_name FROM medicines LIMIT 20').fetchall()
for r in rows:
    print(f"  {r[0]}: {r[1]}")
print()

print("Search for 'zedex':")
rows = cur.execute("SELECT id, brand_name FROM medicines WHERE brand_name LIKE '%zedex%' COLLATE NOCASE").fetchall()
print(f"  Found: {len(rows)}", rows)
print()

print("Search for 'retinox':")
rows = cur.execute("SELECT id, brand_name FROM medicines WHERE brand_name LIKE '%retinox%' COLLATE NOCASE").fetchall()
print(f"  Found: {len(rows)}", rows)
print()

print("Tables:")
tables = cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
for t in tables:
    count = cur.execute(f"SELECT COUNT(*) FROM [{t[0]}]").fetchone()[0]
    print(f"  {t[0]}: {count} rows")

conn.close()
