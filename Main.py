import logging
import os
from datetime import timedelta

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect

import config
import models
from extensions import mail

app = Flask(__name__)
app.config.update(
    SECRET_KEY=config.SECRET_KEY,
    MAIL_SERVER=config.MAIL_SERVER,
    MAIL_PORT=config.MAIL_PORT,
    MAIL_USERNAME=config.MAIL_USERNAME,
    MAIL_PASSWORD=config.MAIL_PASSWORD,
    MAIL_USE_TLS=config.MAIL_USE_TLS,
    MAIL_USE_SSL=config.MAIL_USE_SSL,
    SESSION_COOKIE_SECURE=config.COOKIE_SECURE,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    REMEMBER_COOKIE_SECURE=config.COOKIE_SECURE,
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SAMESITE="Lax",
    REMEMBER_COOKIE_DURATION=timedelta(days=7),
    MAX_CONTENT_LENGTH=config.MAX_UPLOAD_BYTES + 256 * 1024,
)
logging.basicConfig(level=logging.INFO)
mail.init_app(app)
csrf = CSRFProtect(app)
login_manager = LoginManager(app)
login_manager.login_view = "auth.login"


@login_manager.user_loader
def load_user(user_id):
    try:
        with models.SessionLocal() as db:
            user = db.get(models.User, int(user_id))
            if user and user.status == "active" and user.is_confirmed:
                return user
    except (TypeError, ValueError):
        return None
    return None


from blueprints.auth import auth_bp
from blueprints.lost_and_found import lost_and_found_bp
from blueprints.marketplace import marketplace_bp

app.register_blueprint(auth_bp)
app.register_blueprint(lost_and_found_bp)
app.register_blueprint(marketplace_bp)


@app.before_request
def restrict_guest():
    # Guests can browse but never mutate or update the shared guest account.
    if current_user.is_authenticated and current_user.role == "guest":
        if request.endpoint == "auth.logout":
            return None
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.endpoint in {
            "auth.profile", "lost_and_found.report", "lost_and_found.edit_item",
            "marketplace.create", "marketplace.edit_item",
        }:
            flash("Sign out and create a personal account to continue.", "warning")
            return redirect(url_for("lost_and_found.dashboard"))
    return None


@app.route("/")
def index():
    return redirect(url_for("lost_and_found.dashboard" if current_user.is_authenticated else "auth.login"))


@app.context_processor
def inject_user_info():
    return {"get_user_info": lambda: current_user if current_user.is_authenticated else None}


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.errorhandler(CSRFError)
def csrf_error(error):
    flash("Your session or form has expired. Please try again.", "warning")
    return render_template("400.html"), 400


@app.errorhandler(400)
@app.errorhandler(413)
def bad_request(error):
    return render_template("400.html"), error.code


@app.errorhandler(404)
def page_not_found(error):
    return render_template("404.html"), 404


@app.errorhandler(500)
def server_error(error):
    return render_template("500.html"), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
