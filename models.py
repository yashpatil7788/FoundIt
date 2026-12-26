from datetime import datetime, timezone
from flask_login import UserMixin
from config import POSTGRES_URI, SUPABASE_URL, SUPABASE_KEY
from sqlalchemy import create_engine, Column, Integer, String, DateTime, Float, Boolean, ForeignKey, Text, Numeric, and_
from sqlalchemy.orm import declarative_base, sessionmaker, relationship, foreign
from supabase import create_client
import uuid
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from config import MAX_IMAGE_SIZE, MAX_UPLOAD_BYTES
from sqlalchemy.pool import NullPool
import os

def utcnow():
    """Naive UTC for compatibility with existing timestamp columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# SQLAlchemy setup
Base = declarative_base()
engine_options = {"pool_pre_ping": True, "hide_parameters": True}
if POSTGRES_URI.startswith("postgresql") and os.getenv("VERCEL"):
    engine_options["poolclass"] = NullPool
engine = create_engine(POSTGRES_URI, **engine_options)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

# Supabase client
supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

class User(Base, UserMixin):
    __tablename__ = 'user'
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, nullable=False)
    password = Column(String, nullable=False)
    email = Column(String, unique=True)
    role = Column(String, default='student')
    profile_image = Column(String)
    status = Column(String, default='active')
    last_login = Column(DateTime)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)
    is_admin = Column(Boolean, default=False)
    is_confirmed = Column(Boolean, default=False)
    lost_found_items = relationship('LostFoundItem', back_populates='user', foreign_keys='LostFoundItem.user_id')
    marketplace_items = relationship('MarketplaceItem', back_populates='user', foreign_keys='MarketplaceItem.user_id')

class Category(Base):
    __tablename__ = 'category'
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    type = Column(String, nullable=False)
    description = Column(Text)
    parent_id = Column(Integer, ForeignKey('category.id'))

class LostFoundItem(Base):
    __tablename__ = 'lost_found_item'
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text)
    category = Column(String)
    status = Column(String, nullable=False)
    priority = Column(Integer, default=1)
    date = Column(DateTime, default=utcnow)
    location = Column(String)
    contact_info = Column(String)
    latitude = Column(Float)
    longitude = Column(Float)
    user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    found_by = Column(Integer, ForeignKey('user.id'))
    claimed_by = Column(Integer, ForeignKey('user.id'))
    views = Column(Integer, default=0)
    is_deleted = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)
    user = relationship('User', back_populates='lost_found_items', foreign_keys=[user_id])
    images = relationship(
        'ItemImage',
        back_populates='lost_found_item',
        viewonly=True,
        primaryjoin=lambda: and_(
            LostFoundItem.id == foreign(ItemImage.item_id),
            ItemImage.item_type == 'lost_found'
        )
    )

class MarketplaceItem(Base):
    __tablename__ = 'marketplace_item'
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text)
    price = Column(Numeric, nullable=False)
    category = Column(String)
    condition = Column(String)
    status = Column(String, nullable=False)
    date = Column(DateTime, default=utcnow)
    location = Column(String)
    contact_info = Column(String)
    user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    views = Column(Integer, default=0)
    is_deleted = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)
    user = relationship('User', back_populates='marketplace_items', foreign_keys=[user_id])
    images = relationship(
        'ItemImage',
        back_populates='marketplace_item',
        viewonly=True,
        primaryjoin=lambda: and_(
            MarketplaceItem.id == foreign(ItemImage.item_id),
            ItemImage.item_type == 'marketplace'
        )
    )

class ItemImage(Base):
    __tablename__ = 'item_image'
    id = Column(Integer, primary_key=True)
    item_type = Column(String, nullable=False)  # 'lost_found' or 'marketplace'
    item_id = Column(Integer, nullable=False)
    image_url = Column(String, nullable=False)
    uploaded_at = Column(DateTime, default=utcnow)
    lost_found_item = relationship(
        'LostFoundItem',
        back_populates='images',
        viewonly=True,
        primaryjoin=lambda: and_(
            foreign(ItemImage.item_id) == LostFoundItem.id,
            ItemImage.item_type == 'lost_found'
        )
    )
    marketplace_item = relationship(
        'MarketplaceItem',
        back_populates='images',
        viewonly=True,
        primaryjoin=lambda: and_(
            foreign(ItemImage.item_id) == MarketplaceItem.id,
            ItemImage.item_type == 'marketplace'
        )
    )

class Feedback(Base):
    __tablename__ = 'feedback'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    item_type = Column(String, nullable=False)  # 'lost_found' or 'marketplace'
    item_id = Column(Integer, nullable=False)
    comment = Column(Text)
    rating = Column(Integer)
    date = Column(DateTime, default=utcnow)

class Notification(Base):
    __tablename__ = 'notification'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)

class Transaction(Base):
    __tablename__ = 'transaction'
    id = Column(Integer, primary_key=True)
    buyer_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    seller_id = Column(Integer, ForeignKey('user.id'), nullable=False)
    item_id = Column(Integer, ForeignKey('marketplace_item.id'), nullable=False)
    status = Column(String, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)

class Log(Base):
    __tablename__ = 'log'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('user.id'))
    action = Column(String, nullable=False)
    details = Column(Text)
    created_at = Column(DateTime, default=utcnow)

# DB session helper
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class ImageValidationError(ValueError):
    pass


class ImageUploadError(RuntimeError):
    pass


def upload_image_to_supabase(file, filename, bucket):
    """Decode, resize and re-encode actual image data before public upload."""
    if not filename or "." not in filename or filename.rsplit(".", 1)[1].lower() not in {"png", "jpg", "jpeg", "webp"}:
        raise ImageValidationError("Choose a PNG, JPEG or WEBP image.")
    data = file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImageValidationError("Images must be no larger than 4 MB.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"} or image.width * image.height > 20_000_000:
                raise ImageValidationError("Unsupported or oversized image.")
            image.load()
            image = ImageOps.exif_transpose(image)
            image.thumbnail(MAX_IMAGE_SIZE)
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=85)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageValidationError("The uploaded file is not a valid image.") from exc
    path = f"{uuid.uuid4().hex}.jpg"
    try:
        supabase.storage.from_(bucket).upload(
            path=path, file=buffer.getvalue(), file_options={"content-type": "image/jpeg"}
        )
        return f"{SUPABASE_URL.rstrip('/')}/storage/v1/object/public/{bucket}/{path}"
    except Exception as exc:
        raise ImageUploadError("Image storage is unavailable. Please try again.") from exc


def remove_uploaded_image(url, bucket):
    """Best-effort compensation if the database transaction fails after upload."""
    if url:
        try:
            supabase.storage.from_(bucket).remove([url.rsplit("/", 1)[-1]])
        except Exception:
            import logging
            logging.exception("Could not remove an orphaned uploaded image")
