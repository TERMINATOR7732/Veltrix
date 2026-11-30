import sqlite3

conn = sqlite3.connect("data/veltrix.db")
c = conn.cursor()
tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
counts = {
    t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
    for t in tables
    if not t.startswith("sqlite")
}
for t, count in counts.items():
    if count > 0:
        print(f"{t}: {count}")
