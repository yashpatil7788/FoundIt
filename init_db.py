"""Create missing tables and seed categories; does not drop existing data."""
from init_categories import add_categories
from models import Base, engine

if __name__ == "__main__":
    Base.metadata.create_all(engine)
    add_categories()
    print("Database tables and categories are ready.")
