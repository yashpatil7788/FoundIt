"""Former SQLite reset utility, disabled to prevent accidental data loss."""

if __name__ == "__main__":
    raise SystemExit("Database resets are disabled. Use init_db.py to create missing tables and categories; back up PostgreSQL before any migration.")
