from datetime import datetime
import re

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from config import SUPABASE_LOSTFOUND_BUCKET as BUCKET
from models import (utcnow, SessionLocal, LostFoundItem, ItemImage, User, Category,
                    ImageValidationError, ImageUploadError, upload_image_to_supabase,
                    remove_uploaded_image)
from services import (coordinate, enum_value, feedback_for, required_text,
                      save_feedback, valid_category)
from . import lost_and_found_bp


def item_fields(db, form, editing=False):
    contact = required_text(form, "contact_info", 20)
    if not re.fullmatch(r"\d{10}", contact):
        raise ValueError("Contact info must be a 10-digit phone number.")
    try:
        date = datetime.fromisoformat(required_text(form, "date", 40))
    except ValueError:
        raise ValueError("Enter a valid date and time.") from None
    return {
        "name": required_text(form, "name", 150),
        "description": required_text(form, "description", 5000),
        "category": valid_category(db, form, "lost_found"),
        "priority": int(enum_value(form, "priority", {"1", "2", "3"})),
        "status": enum_value(form, "status", {"lost", "found", "claimed"} if editing else {"lost", "found"}),
        "date": date,
        "location": required_text(form, "location"),
        "contact_info": contact,
    }


def load_item(db, item_id, lock=False):
    query = db.query(LostFoundItem).filter_by(id=item_id, is_deleted=False)
    if lock:
        return query.with_for_update().first()
    return query.options(selectinload(LostFoundItem.images), selectinload(LostFoundItem.user)).first()


def authorized(item):
    return item.user_id == current_user.id or current_user.is_admin


def categories_for(db):
    return db.query(Category).filter_by(type="lost_found").order_by(Category.name).all()


@lost_and_found_bp.route("/")
@login_required
def dashboard():
    with SessionLocal() as db:
        items = (db.query(LostFoundItem).options(selectinload(LostFoundItem.images))
                 .filter_by(is_deleted=False).order_by(LostFoundItem.date.desc()).all())
        related_ids = {uid for item in items for uid in (item.found_by, item.claimed_by) if uid}
        names = {user.id: user.username for user in db.query(User).filter(User.id.in_(related_ids)).all()} if related_ids else {}
        for item in items:
            item.found_by_user = names.get(item.found_by)
            item.claimed_by_user = names.get(item.claimed_by)
        recent = sorted(items, key=lambda i: i.priority or 1, reverse=True)[:10]
        return render_template("lost_and_found/dashboard.html", user=current_user, items=items,
                               total_items=len(items), total_lost=sum(i.status == "lost" for i in items),
                               total_found=sum(i.status == "found" for i in items),
                               recent_items=recent, categories=categories_for(db))


@lost_and_found_bp.route("/item/<int:item_id>")
@login_required
def item_detail(item_id):
    with SessionLocal() as db:
        item = load_item(db, item_id)
        if not item:
            flash("Item not found.", "danger")
            return redirect(url_for("lost_and_found.dashboard"))
        finder = db.get(User, item.found_by) if item.found_by else None
        claimer = db.get(User, item.claimed_by) if item.claimed_by else None
        return render_template("lost_and_found/detail.html", item=item, user=current_user,
                               feedback=feedback_for(db, "lost_found", item.id),
                               found_by_user=finder.username if finder else None,
                               claimed_by_user=claimer.username if claimer else None)


@lost_and_found_bp.route("/new", methods=["GET", "POST"])
@login_required
def report():
    if request.method == "POST":
        image_url = None
        try:
            with SessionLocal.begin() as db:
                fields = item_fields(db, request.form)
                fields["latitude"] = coordinate(request.form, "latitude", 90)
                fields["longitude"] = coordinate(request.form, "longitude", 180)
                file = request.files.get("image")
                if not file or not file.filename:
                    raise ValueError("Choose an item image.")
                image_url = upload_image_to_supabase(file, secure_filename(file.filename), BUCKET)
                item = LostFoundItem(**fields, user_id=current_user.id)
                db.add(item)
                db.flush()
                db.add(ItemImage(item_type="lost_found", item_id=item.id, image_url=image_url))
            flash("Report submitted successfully!", "success")
            return redirect(url_for("lost_and_found.dashboard"))
        except (ValueError, ImageValidationError, ImageUploadError, SQLAlchemyError) as exc:
            remove_uploaded_image(image_url, BUCKET)
            flash("Could not save report. Please try again." if isinstance(exc, SQLAlchemyError) else str(exc), "danger")
    with SessionLocal() as db:
        return render_template("lost_and_found/report.html", categories=categories_for(db))


@lost_and_found_bp.route("/edit/<int:item_id>", methods=["GET", "POST"])
@login_required
def edit_item(item_id):
    image_url = None
    if request.method == "POST":
        try:
            with SessionLocal.begin() as db:
                item = load_item(db, item_id, lock=True)
                if not item or not authorized(item):
                    flash("Item not found or not authorized.", "danger")
                    return redirect(url_for("lost_and_found.dashboard"))
                fields = item_fields(db, request.form, editing=True)
                if fields["status"] == "claimed" and item.status != "claimed":
                    raise ValueError("Claims must use the claim workflow.")
                # Retain an existing claimed status unless explicitly reset by its owner.
                if fields["status"] == "lost":
                    item.found_by = None
                if fields["status"] != "claimed":
                    item.claimed_by = None
                for name in ("latitude", "longitude"):
                    if name in request.form:
                        fields[name] = coordinate(request.form, name, 90 if name == "latitude" else 180)
                file = request.files.get("image_path")
                if file and file.filename:
                    image_url = upload_image_to_supabase(file, secure_filename(file.filename), BUCKET)
                    db.add(ItemImage(item_type="lost_found", item_id=item.id, image_url=image_url))
                for name, value in fields.items():
                    setattr(item, name, value)
                item.updated_at = utcnow()
            flash("Item updated successfully!", "success")
            return redirect(url_for("lost_and_found.item_detail", item_id=item_id))
        except (ValueError, ImageValidationError, ImageUploadError, SQLAlchemyError) as exc:
            remove_uploaded_image(image_url, BUCKET)
            flash("Could not save item. Please try again." if isinstance(exc, SQLAlchemyError) else str(exc), "danger")
    with SessionLocal() as db:
        item = load_item(db, item_id)
        if not item or not authorized(item):
            flash("Item not found or not authorized.", "danger")
            return redirect(url_for("lost_and_found.dashboard"))
        return render_template("lost_and_found/edit.html", item=item, categories=categories_for(db))


@lost_and_found_bp.route("/delete/<int:item_id>", methods=["POST"])
@login_required
def delete_item(item_id):
    with SessionLocal.begin() as db:
        item = load_item(db, item_id, lock=True)
        if not item or not authorized(item):
            flash("Item not found or not authorized.", "danger")
        else:
            item.is_deleted = True
            flash("Item deleted successfully!", "success")
    return redirect(url_for("lost_and_found.dashboard"))


def transition(item_id, original, target, field, success):
    with SessionLocal.begin() as db:
        updated = db.query(LostFoundItem).filter(
            LostFoundItem.id == item_id, LostFoundItem.is_deleted.is_(False),
            LostFoundItem.status == original, LostFoundItem.user_id != current_user.id
        ).update({"status": target, field: current_user.id, "updated_at": utcnow()},
                 synchronize_session=False)
    flash(success if updated == 1 else "Item status has changed or the operation is not allowed.",
          "success" if updated == 1 else "warning")
    return redirect(url_for("lost_and_found.item_detail", item_id=item_id))


@lost_and_found_bp.route("/item/<int:item_id>/claim", methods=["POST"])
@login_required
def claim_item(item_id):
    return transition(item_id, "found", "claimed", "claimed_by", "Item claimed successfully!")


@lost_and_found_bp.route("/item/<int:item_id>/found_user", methods=["POST"])
@login_required
def found_user(item_id):
    return transition(item_id, "lost", "found", "found_by", "Item marked as found!")


@lost_and_found_bp.route("/item/<int:item_id>/remove_claim", methods=["POST"])
@login_required
def remove_claim(item_id):
    with SessionLocal.begin() as db:
        item = load_item(db, item_id, lock=True)
        if not item or not authorized(item) or item.status != "claimed":
            flash("Not authorized or item is not claimed.", "warning")
        else:
            item.status = "found"
            item.claimed_by = None
            flash("Claim removed; item status set back to Found.", "success")
    return redirect(url_for("lost_and_found.item_detail", item_id=item_id))


@lost_and_found_bp.route("/item/<int:item_id>/remove_found", methods=["POST"])
@login_required
def remove_found(item_id):
    with SessionLocal.begin() as db:
        item = load_item(db, item_id, lock=True)
        if not item or not authorized(item) or not item.found_by:
            flash("Not authorized or no finder is recorded.", "warning")
        else:
            item.found_by = None
            flash("Found tag removed.", "success")
    return redirect(url_for("lost_and_found.item_detail", item_id=item_id))


@lost_and_found_bp.route("/item/<int:item_id>/feedback", methods=["POST"])
@login_required
def add_feedback(item_id):
    try:
        with SessionLocal.begin() as db:
            if not load_item(db, item_id, lock=True):
                raise ValueError("Item not found.")
            save_feedback(db, "lost_found", item_id, current_user.id, request.form)
        flash("Feedback saved.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("lost_and_found.item_detail", item_id=item_id))
