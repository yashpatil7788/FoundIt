"""Shared validation, feedback and durable request throttling."""
import hashlib
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote, urlsplit

from flask import request
from sqlalchemy import text

import models
from models import utcnow


def safe_next(value):
    # Only local absolute paths; reject protocol-relative, backslash and control characters.
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    decoded = unquote(value)
    if decoded.startswith("//") or "\\" in decoded or any(ord(c) < 32 for c in decoded):
        return None
    parsed = urlsplit(value)
    return value if not parsed.scheme and not parsed.netloc else None


def rate_limited(action, identity="", limit=8, seconds=60):
    """Store throttles in the existing log table, shared by all server instances."""
    ip = request.remote_addr or "unknown"
    keys = [hashlib.sha256(f"{action}:ip:{ip}".encode()).hexdigest()]
    if identity:
        keys.append(hashlib.sha256(f"{action}:identity:{identity.casefold()}".encode()).hexdigest())
    now = utcnow()
    start = now - timedelta(seconds=seconds)
    with models.SessionLocal.begin() as db:
        # Stable lock order prevents simultaneous requests racing on PostgreSQL.
        if db.bind.dialect.name == "postgresql":
            for key in sorted(keys):
                lock = int.from_bytes(bytes.fromhex(key[:16]), "big", signed=True)
                db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
        if any(db.query(models.Log).filter_by(action="rate:" + action, details=key)
               .filter(models.Log.created_at >= start).count() >= limit for key in keys):
            return True
        for key in keys:
            db.add(models.Log(action="rate:" + action, details=key, created_at=now))
        # Old throttle records are not audit data.
        db.query(models.Log).filter(models.Log.action.like("rate:%"),
                                    models.Log.created_at < now - timedelta(days=1)).delete(synchronize_session=False)
    return False


def required_text(form, name, max_length=255):
    value = form.get(name, "").strip()
    if not value or len(value) > max_length:
        raise ValueError(f"Enter a valid {name.replace('_', ' ')} (up to {max_length} characters).")
    return value


def enum_value(form, name, choices):
    value = form.get(name)
    if value not in choices:
        raise ValueError(f"Select a valid {name}.")
    return value


def valid_category(db, form, kind):
    category = required_text(form, "category")
    if not db.query(models.Category).filter_by(type=kind, name=category).first():
        raise ValueError("Select an existing category.")
    return category


def price_value(form):
    try:
        value = Decimal(form.get("price", ""))
        if not value.is_finite() or not 0 <= value <= Decimal("100000000") or value != value.quantize(Decimal("0.01")):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid non-negative price with up to two decimal places.") from None
    return value


def coordinate(form, name, bound):
    value = form.get(name, "")
    if not value:
        return None
    try:
        result = float(value)
    except ValueError:
        raise ValueError(f"Invalid {name}.") from None
    if not -bound <= result <= bound:
        raise ValueError(f"Invalid {name}.")
    return result


def feedback_for(db, kind, item_id):
    return db.query(models.Feedback, models.User.username).join(
        models.User, models.Feedback.user_id == models.User.id
    ).filter(models.Feedback.item_type == kind, models.Feedback.item_id == item_id
             ).order_by(models.Feedback.date.desc()).all()


def save_feedback(db, kind, item_id, user_id, form):
    comment = required_text(form, "comment", 1000)
    rating = int(enum_value(form, "rating", {"1", "2", "3", "4", "5"}))
    entry = db.query(models.Feedback).filter_by(item_type=kind, item_id=item_id, user_id=user_id).first()
    if not entry:
        entry = models.Feedback(item_type=kind, item_id=item_id, user_id=user_id)
        db.add(entry)
    entry.comment = comment
    entry.rating = rating
    entry.date = utcnow()
