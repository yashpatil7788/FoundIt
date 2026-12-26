import re

from flask import flash, make_response, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from config import SUPABASE_MARKETPLACE_BUCKET as BUCKET
from models import (utcnow, SessionLocal, MarketplaceItem, ItemImage, User, Category, Transaction,
                    ImageValidationError, ImageUploadError, upload_image_to_supabase,
                    remove_uploaded_image)
from services import (enum_value, feedback_for, price_value, required_text,
                      save_feedback, valid_category)
from . import marketplace_bp


def item_fields(db, form):
    contact = required_text(form, "contact_info", 60)
    if not re.fullmatch(r"\d{10}", contact):
        raise ValueError("Contact information must be a 10-digit phone number.")
    return {
        "name": required_text(form, "name", 150),
        "description": required_text(form, "description", 5000),
        "price": price_value(form),
        "category": valid_category(db, form, "marketplace"),
        "condition": enum_value(form, "condition", {"new", "like-new", "good", "fair", "poor"}),
        "location": required_text(form, "location"),
        "contact_info": contact,
    }


def load_item(db, item_id, lock=False):
    query = db.query(MarketplaceItem).filter_by(id=item_id, is_deleted=False)
    if lock:
        return query.with_for_update().first()
    return query.options(selectinload(MarketplaceItem.images), selectinload(MarketplaceItem.user)).first()


def authorized(item):
    return item.user_id == current_user.id or current_user.is_admin


def categories_for(db):
    return db.query(Category).filter_by(type="marketplace").order_by(Category.name).all()


@marketplace_bp.route("/")
@login_required
def dashboard():
    with SessionLocal() as db:
        items = (db.query(MarketplaceItem).options(selectinload(MarketplaceItem.images))
                 .filter_by(is_deleted=False).order_by(MarketplaceItem.date.desc()).all())
        for item in items:
            item.primary_image_url = item.images[0].image_url if item.images else None
        return render_template("marketplace/dashboard.html", user=current_user, items=items,
                               total_items=len(items), total_available=sum(i.status == "available" for i in items),
                               total_sold=sum(i.status == "sold" for i in items),
                               recent_items=items[:10], categories=categories_for(db))


@marketplace_bp.route("/item/<int:item_id>")
@login_required
def item_detail(item_id):
    with SessionLocal() as db:
        item = load_item(db, item_id)
        if not item:
            flash("Item not found.", "danger")
            return redirect(url_for("marketplace.dashboard"))
        item.image_urls = [image.image_url for image in item.images]
        return render_template("marketplace/detail.html", item=item, user=current_user,
                               feedback=feedback_for(db, "marketplace", item.id))


@marketplace_bp.route("/new", methods=["GET", "POST"])
@login_required
def create():
    if request.method == "POST":
        image_url = None
        try:
            with SessionLocal.begin() as db:
                fields = item_fields(db, request.form)
                file = request.files.get("image")
                if not file or not file.filename:
                    raise ValueError("Choose an item image.")
                image_url = upload_image_to_supabase(file, secure_filename(file.filename), BUCKET)
                item = MarketplaceItem(**fields, user_id=current_user.id, status="available")
                db.add(item)
                db.flush()
                db.add(ItemImage(item_type="marketplace", item_id=item.id, image_url=image_url))
            flash("Item listed successfully!", "success")
            return redirect(url_for("marketplace.dashboard"))
        except (ValueError, ImageValidationError, ImageUploadError, SQLAlchemyError) as exc:
            remove_uploaded_image(image_url, BUCKET)
            flash("Could not save item. Please try again." if isinstance(exc, SQLAlchemyError) else str(exc), "danger")
    with SessionLocal() as db:
        return render_template("marketplace/create.html", categories=categories_for(db))


@marketplace_bp.route("/edit/<int:item_id>", methods=["GET", "POST"])
@login_required
def edit_item(item_id):
    image_url = None
    if request.method == "POST":
        try:
            with SessionLocal.begin() as db:
                item = load_item(db, item_id, lock=True)
                if not item or not authorized(item):
                    flash("Item not found or not authorized.", "danger")
                    return redirect(url_for("marketplace.dashboard"))
                fields = item_fields(db, request.form)
                fields["status"] = enum_value(request.form, "status", {"available", "sold"})
                # A completed purchase cannot be silently undone through an old edit form.
                if item.status == "sold" and fields["status"] == "available" and db.query(Transaction).filter_by(item_id=item.id, status="completed").first():
                    raise ValueError("This item has already been purchased. Create a new listing to sell another item.")
                file = request.files.get("image_path")
                if file and file.filename:
                    image_url = upload_image_to_supabase(file, secure_filename(file.filename), BUCKET)
                    db.add(ItemImage(item_type="marketplace", item_id=item.id, image_url=image_url))
                for key, value in fields.items():
                    setattr(item, key, value)
                item.updated_at = utcnow()
            flash("Item updated successfully!", "success")
            return redirect(url_for("marketplace.item_detail", item_id=item_id))
        except (ValueError, ImageValidationError, ImageUploadError, SQLAlchemyError) as exc:
            remove_uploaded_image(image_url, BUCKET)
            flash("Could not save item. Please try again." if isinstance(exc, SQLAlchemyError) else str(exc), "danger")
    with SessionLocal() as db:
        item = load_item(db, item_id)
        if not item or not authorized(item):
            flash("Item not found or not authorized.", "danger")
            return redirect(url_for("marketplace.dashboard"))
        return render_template("marketplace/edit.html", item=item, categories=categories_for(db))


@marketplace_bp.route("/delete/<int:item_id>", methods=["POST"])
@login_required
def delete_item(item_id):
    with SessionLocal.begin() as db:
        item = load_item(db, item_id, lock=True)
        if not item or not authorized(item):
            flash("Item not found or not authorized.", "danger")
        else:
            item.is_deleted = True
            flash("Item deleted successfully!", "success")
    return redirect(url_for("marketplace.dashboard"))


@marketplace_bp.route("/buy/<int:item_id>", methods=["POST"])
@login_required
def buy_item(item_id):
    # The status update and purchase record commit together. The conditional
    # UPDATE is atomic even when two requests race for the same listing.
    with SessionLocal.begin() as db:
        count = db.query(MarketplaceItem).filter(
            MarketplaceItem.id == item_id, MarketplaceItem.is_deleted.is_(False),
            MarketplaceItem.status == "available", MarketplaceItem.user_id != current_user.id
        ).update({"status": "sold", "updated_at": utcnow()}, synchronize_session=False)
        if count != 1:
            flash("This listing is unavailable or belongs to you.", "warning")
            return redirect(url_for("marketplace.item_detail", item_id=item_id))
        item = db.get(MarketplaceItem, item_id)
        seller = db.get(User, item.user_id)
        db.add(Transaction(buyer_id=current_user.id, seller_id=item.user_id,
                           item_id=item.id, status="completed"))
        content = "\n".join([
            f"Seller Details for Item: {item.name}",
            f"Username: {seller.username if seller else 'N/A'}",
            f"Email: {seller.email if seller else 'N/A'}",
            f"Contact: {item.contact_info}",
        ])
    response = make_response(content)
    response.headers["Content-Disposition"] = f"attachment; filename=seller_{item_id}.txt"
    response.mimetype = "text/plain"
    return response


@marketplace_bp.route("/item/<int:item_id>/feedback", methods=["POST"])
@login_required
def add_feedback(item_id):
    try:
        with SessionLocal.begin() as db:
            if not load_item(db, item_id, lock=True):
                raise ValueError("Item not found.")
            save_feedback(db, "marketplace", item_id, current_user.id, request.form)
        flash("Feedback saved.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("marketplace.item_detail", item_id=item_id))
