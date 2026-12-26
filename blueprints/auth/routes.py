import re
import secrets
from datetime import datetime

from flask import current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from flask_mail import Message
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from werkzeug.security import check_password_hash, generate_password_hash

import config
import models
from models import utcnow
from extensions import mail
from services import rate_limited, safe_next

from . import auth_bp

GUEST_NAME = "__foundit_guest__"
ROLES = {"student", "faculty", "staff"}
serializer = URLSafeTimedSerializer(config.SECRET_KEY)


def email_input(value):
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise ValueError("Enter a valid email address.")
    return value


def username_input(value):
    value = value.strip()
    if not 3 <= len(value) <= 60 or value.casefold() in {GUEST_NAME, "temp"}:
        raise ValueError("Choose a username of 3–60 characters (not a reserved name).")
    return value


def password_input(password, confirmation):
    if password != confirmation or not 8 <= len(password) <= 256:
        raise ValueError("Passwords must match and be 8–256 characters long.")


def send_confirmation(email, token, endpoint="auth.confirm_email"):
    if not current_app.config["MAIL_USERNAME"] or not current_app.config["MAIL_PASSWORD"]:
        raise RuntimeError("Mail is not configured")
    url = config.PUBLIC_BASE_URL + url_for(endpoint, token=token)
    msg = Message("Confirm your FoundIt email", sender=current_app.config["MAIL_USERNAME"], recipients=[email])
    msg.body = f"Confirm your email within one hour: {url}"
    mail.send(msg)


def confirmation_token(user):
    return serializer.dumps({"id": user.id, "email": user.email}, salt="email-confirm-v2")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("lost_and_found.dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if rate_limited("login", username, limit=10, seconds=300):
            flash("Too many login attempts. Please wait five minutes.", "warning")
            return redirect(url_for("auth.login"))
        with models.SessionLocal.begin() as db:
            user = db.query(models.User).filter_by(username=username).first()
            if user and user.role != "guest" and user.status == "active" and len(password) <= 256 and check_password_hash(user.password, password):
                if not user.is_confirmed:
                    flash("Confirm your email first, or request a new confirmation link.", "warning")
                    return redirect(url_for("auth.login"))
                user.last_login = utcnow()
                session.clear()
                login_user(user, remember=request.form.get("remember") == "on")
                return redirect(safe_next(request.args.get("next")) or url_for("lost_and_found.dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("auth/login.html")


@auth_bp.route("/continue_without_login", methods=["POST"])
def continue_without_login():
    if current_user.is_authenticated:
        return redirect(url_for("lost_and_found.dashboard"))
    try:
        with models.SessionLocal.begin() as db:
            user = db.query(models.User).filter_by(username=GUEST_NAME).first()
            if not user:
                user = models.User(username=GUEST_NAME, email=None, role="guest", is_admin=False,
                                   password=generate_password_hash(secrets.token_hex(32)), is_confirmed=True)
                db.add(user)
                db.flush()
            if user.role != "guest" or user.is_admin or user.status != "active":
                flash("Guest access is unavailable.", "warning")
                return redirect(url_for("auth.login"))
            session.clear()
            login_user(user)
    except IntegrityError:
        flash("Guest access is initializing. Please try again.", "warning")
        return redirect(url_for("auth.login"))
    return redirect(url_for("lost_and_found.dashboard"))


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("lost_and_found.dashboard"))
    if request.method == "POST":
        try:
            username = username_input(request.form.get("username", ""))
            email = email_input(request.form.get("email", ""))
            password = request.form.get("password", "")
            password_input(password, request.form.get("confirm_password", ""))
            role = request.form.get("role", "student")
            if role not in ROLES:
                raise ValueError("Select a valid campus role.")
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("auth.register"))
        if rate_limited("register", email, limit=4, seconds=600):
            flash("Too many registration attempts. Please try again later.", "warning")
            return redirect(url_for("auth.register"))
        try:
            with models.SessionLocal.begin() as db:
                if db.query(models.User).filter(or_(models.User.username == username, models.User.email == email)).first():
                    flash("Username or email already exists. If unverified, request a new link.", "danger")
                    return redirect(url_for("auth.register"))
                # Roles are self-declared labels, not administrative permissions.
                user = models.User(username=username, email=email, role=role,
                                   password=generate_password_hash(password), is_admin=False)
                db.add(user)
                db.flush()
                token = confirmation_token(user)
        except IntegrityError:
            flash("Username or email already exists.", "danger")
            return redirect(url_for("auth.register"))
        try:
            send_confirmation(email, token)
            flash("Registration successful! Check your email to confirm your account.", "success")
        except Exception:
            current_app.logger.warning("Registration confirmation mail could not be sent")
            flash("Your account was created, but email delivery failed. Request a new confirmation link.", "warning")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html")


@auth_bp.route("/resend_confirmation", methods=["POST"])
def resend_confirmation():
    try:
        email = email_input(request.form.get("email", ""))
    except ValueError:
        flash("Enter a valid email address.", "warning")
        return redirect(url_for("auth.login"))
    if not rate_limited("resend", email, limit=3, seconds=600):
        with models.SessionLocal() as db:
            user = db.query(models.User).filter_by(email=email, is_confirmed=False, status="active").first()
            if user:
                try:
                    send_confirmation(email, confirmation_token(user))
                except Exception:
                    current_app.logger.warning("Confirmation resend failed")
    # Avoid revealing whether an address is registered.
    flash("If the email is registered and unverified, a confirmation link will be sent.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/confirm/<token>")
def confirm_email(token):
    try:
        payload = serializer.loads(token, salt="email-confirm-v2", max_age=3600)
        with models.SessionLocal.begin() as db:
            user = db.get(models.User, payload["id"])
            if not user or user.email != payload["email"] or user.status != "active":
                raise ValueError
            user.is_confirmed = True
        flash("Email confirmed! You can now log in.", "success")
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        flash("Invalid or expired confirmation link. Request a new link.", "danger")
    return redirect(url_for("auth.login"))


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    session["_remember"] = "clear"
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/profile")
@login_required
def profile():
    with models.SessionLocal() as db:
        user = db.get(models.User, current_user.id)
        lost_found_items = db.query(models.LostFoundItem).options(
            selectinload(models.LostFoundItem.images)).filter_by(user_id=user.id, is_deleted=False
            ).order_by(models.LostFoundItem.date.desc()).all()
        marketplace_items = db.query(models.MarketplaceItem).options(
            selectinload(models.MarketplaceItem.images)).filter_by(user_id=user.id, is_deleted=False
            ).order_by(models.MarketplaceItem.date.desc()).all()
        for item in lost_found_items:
            item.type = "lost_found"
        for item in marketplace_items:
            item.type = "marketplace"
        recent_items = sorted(lost_found_items[:5] + marketplace_items[:5],
                              key=lambda x: x.date or datetime.min, reverse=True)
        return render_template("auth/profile.html", user=user, lost_found_items=lost_found_items,
                               marketplace_items=marketplace_items, recent_items=recent_items)


@auth_bp.route("/update_profile", methods=["POST"])
@login_required
def update_profile():
    email_change = None
    try:
        with models.SessionLocal.begin() as db:
            user = db.get(models.User, current_user.id)
            username = username_input(request.form.get("username", user.username))
            email = email_input(request.form.get("email", user.email))
            new_password = request.form.get("new_password", "")
            if (new_password or email != user.email) and not check_password_hash(user.password, request.form.get("current_password", "")):
                raise ValueError("Current password is required to change your password or email.")
            if db.query(models.User).filter(models.User.username == username, models.User.id != user.id).first():
                raise ValueError("Username already taken.")
            if email != user.email and db.query(models.User).filter_by(email=email).first():
                raise ValueError("Email already taken.")
            user.username = username
            # Role and admin privilege cannot be changed through a profile request.
            if new_password:
                password_input(new_password, request.form.get("confirm_password", ""))
                user.password = generate_password_hash(new_password)
            if email != user.email:
                import hashlib
                email_change = (email, serializer.dumps({
                    "id": user.id, "old_email": user.email, "email": email,
                    "password_version": hashlib.sha256(user.password.encode()).hexdigest(),
                }, salt="email-change-v1"))
        if email_change:
            try:
                send_confirmation(*email_change, endpoint="auth.confirm_email_change")
                flash("Profile saved. Confirm the new address before it replaces your email.", "success")
            except Exception:
                flash("Profile saved, but the new email could not be sent a verification link. Your old email is unchanged.", "warning")
        else:
            flash("Profile updated successfully.", "success")
    except (ValueError, IntegrityError) as exc:
        flash(str(exc) if isinstance(exc, ValueError) else "Username or email already taken.", "danger")
    return redirect(url_for("auth.profile"))


@auth_bp.route("/confirm_email_change/<token>")
@login_required
def confirm_email_change(token):
    import hashlib
    try:
        payload = serializer.loads(token, salt="email-change-v1", max_age=3600)
        with models.SessionLocal.begin() as db:
            user = db.get(models.User, current_user.id)
            if (payload["id"] != user.id or payload["old_email"] != user.email or
                    payload["password_version"] != hashlib.sha256(user.password.encode()).hexdigest()):
                raise ValueError
            if db.query(models.User).filter_by(email=payload["email"]).first():
                raise ValueError
            user.email = payload["email"]
            user.is_confirmed = True
        flash("Your new email is verified.", "success")
    except (BadSignature, SignatureExpired, ValueError, KeyError, TypeError, IntegrityError):
        flash("Invalid or expired link, or the new email is already taken.", "danger")
    return redirect(url_for("auth.profile"))
