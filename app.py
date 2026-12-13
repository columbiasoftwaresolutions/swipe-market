import math
import re
import os
from datetime import date, datetime, timedelta
from functools import wraps
from html import escape

import pytz
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload

from alerts import register_alerts
from gmail import create_message, get_gmail_service, send_message_raw
from listing_forms import (DINING_HALLS, PAYMENT_METHODS, listing_defaults, parse_listing,
                           validate_window)
from meetups import register_meetups

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ["SECRET_KEY"],
    GOOGLE_CLIENT_ID=os.environ["GOOGLE_CLIENT_ID"],
    MAX_CONTENT_LENGTH=128 * 1024,
    SQLALCHEMY_DATABASE_URI=os.environ["DATABASE_URL"],
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    MEETUPS_ENABLED=os.getenv("MEETUPS_ENABLED") == "1",
    ALERTS_ENABLED=os.getenv("ALERTS_ENABLED") == "1",
)
if not app.secret_key.strip() or app.secret_key == "fallback-secret-key":
    raise RuntimeError("Configure a private SECRET_KEY before starting Swipe Market.")
if not app.config["GOOGLE_CLIENT_ID"].strip():
    raise RuntimeError("A Google client ID is required.")
app.jinja_env.globals.update(DINING_HALLS=DINING_HALLS, PAYMENT_METHODS=PAYMENT_METHODS,
                             listing_defaults=listing_defaults)
db = SQLAlchemy(app)
migrate = Migrate(app, db)
ny_tz = pytz.timezone('America/New_York')


@app.after_request
def keep_account_private(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if app.config.get("STAGING"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.before_request
def check_origin():
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)


#VALIDATION FUNCTIONS

@app.route("/healthz")
def healthz():
    return "ok", 200
    
def validate_email_domain(email):
    """Validate that the email is from columbia.edu or barnard.edu domain."""
    if not isinstance(email, str) or email.count("@") != 1 or any(c.isspace() for c in email):
        return False
    name, domain = email.lower().split("@")
    return bool(name) and any(domain == school or domain.endswith("." + school)
                              for school in ("columbia.edu", "barnard.edu"))


def is_uni_banned(uni):
    """Check if a UNI is banned."""
    if not uni:
        return False
    # Get banned UNIs from environment variable
    banned_unis_str = os.environ.get('BANNED_UNIS', '')
    banned_unis = [u.strip().lower() for u in banned_unis_str.split(',')] if banned_unis_str else []
    return uni.lower() in banned_unis

# Extract UNI from an email address
def extract_uni(email):
    if not email:
        return None
    
    # Columbia/Barnard emails are in format uni@columbia.edu or uni@barnard.edu
    if validate_email_domain(email):
        return email.split('@')[0].lower()
    
    return None


def is_authenticated_session():
    user_email = session.get('user_email')
    return bool(session.get('user_id') and user_email and
                session.get('verified_email') == user_email and
                validate_email_domain(user_email) and not is_uni_banned(extract_uni(user_email)) and
                (not app.config.get("STAGING") or user_email.lower() in app.config["STAGING_TESTERS"]))


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_authenticated_session():
            if request.endpoint == 'submit_listing' and request.method == 'POST':
                flash('Sign in again to post. Your choices are still here.', 'error')
                return render_template('post-listings.html'), 401
            flash('Please sign in to continue', 'error')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated

#DB MODEL CLASSES

#class for seller listings
class SellerListing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    # Store multiple dining halls as a comma-separated string.
    dining_hall = db.Column(db.String(200), nullable=False)
    date = db.Column(db.String(100), nullable=False)
    start_time = db.Column(db.String(100), nullable=False)
    end_time = db.Column(db.String(100), nullable=False)
    price = db.Column(db.Float, nullable=False)
    payment_methods = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    user = db.relationship('User', backref='seller_listings')
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(ny_tz))
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    def __repr__(self):
        return f'<SellerListing {self.id} - {self.user.name}>'

#class for buyer listings
class BuyerListing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    # Store multiple dining halls as a comma-separated string.
    dining_hall = db.Column(db.String(200), nullable=False)
    date = db.Column(db.String(100), nullable=False)
    start_time = db.Column(db.String(100), nullable=False)
    end_time = db.Column(db.String(100), nullable=False)
    price = db.Column(db.Float, nullable=False)
    payment_methods = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    user = db.relationship('User', backref='buyer_listings')
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(ny_tz))
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    def __repr__(self):
        return f'<BuyerListing {self.id} - {self.user.name}>'

# model to store user information
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), nullable=False, unique=True)
    phone = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(ny_tz))
    
    def __repr__(self):
        return f'<User {self.id} - {self.name}>'

# model to store contact records
class ContactRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, nullable=False)
    listing_type = db.Column(db.String(10), nullable=False)  # "seller" or "buyer"
    user_email = db.Column(db.String(100), nullable=False)
    contact_time = db.Column(db.DateTime, default=lambda: datetime.now(ny_tz))

    def __repr__(self):
        return f'<ContactRecord {self.id} - {self.user_email} contacted {self.listing_type} {self.listing_id}>'

# model to store blocked users
class BlockedUser(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    blocker_uni = db.Column(db.String(20), nullable=False)
    blocked_uni = db.Column(db.String(20), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(ny_tz))
    
    # Ensure a user can't block the same UNI twice
    __table_args__ = (
        db.UniqueConstraint('blocker_uni', 'blocked_uni', name='unique_block'),
    )
    
    def __repr__(self):
        return f'<BlockedUser {self.id} - {self.blocker_uni} blocked {self.blocked_uni}>'




LISTINGS = {"seller": SellerListing, "buyer": BuyerListing}


def deliver(message):
    if app.config.get("STAGING"):
        # Never contact the provider or log addresses, subjects or message bodies.
        app.logger.info("Staging suppressed a notification")
        return
    send_message_raw(get_gmail_service(), message)


def notify(email, subject, text):
    """Send to a single account. Notification text never becomes HTML markup."""
    lines = text.splitlines()
    link = "https://swipemarketcu.com/"
    for line in lines:
        if re.fullmatch(r"https://swipemarketcu[.]com/[?]type=(buyer|seller)#listing-\1-[0-9]+", line):
            link = line
            break
    body = "<p>" + "<br>".join(escape(line) for line in lines if line != link) + "</p>"
    body += f'<p><a href="{escape(link)}">Open Swipe Market</a></p>'
    message = create_message("trades@swipemarketcu.com", email, subject, body)
    deliver(message)


Meetup = register_meetups(app, db, User, SellerListing, BuyerListing, BlockedUser,
                          is_authenticated_session, is_uni_banned, notify=notify)
ListingAlert = register_alerts(app, db, User, SellerListing, BuyerListing, BlockedUser,
                               is_authenticated_session, is_uni_banned, Meetup, notify=notify)


def check_tables():
    """Verify that all columns used by enabled features are readable, without loading rows."""
    tables = [User, SellerListing, BuyerListing, ContactRecord, BlockedUser]
    if app.config["MEETUPS_ENABLED"]:
        tables.append(Meetup)
        if app.config.get("STAGING"):
            tables.append(app.extensions["staging_replies"].contact_model)
    if app.config["ALERTS_ENABLED"]:
        tables.append(ListingAlert)
    with db.engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '3s'")
        for model in tables:
            conn.execute(model.__table__.select().limit(0)).close()


@app.get("/readyz")
def ready():
    try:
        check_tables()
    except SQLAlchemyError:
        return "unavailable", 503
    return "ok", 200


def available(listing, now):
    if not listing or not listing.is_active or not listing.user:
        return False
    try:
        validate_window(listing.date, listing.start_time, listing.end_time, now)
        return math.isfinite(listing.price) and listing.price >= 0
    except (ValueError, TypeError, OverflowError):
        # A malformed legacy row must not break the feed or be rewritten on view.
        return False


def blocked_unis(email):
    if not email:
        return set()
    uni = extract_uni(email)
    rows = BlockedUser.query.filter(db.or_(BlockedUser.blocker_uni == uni,
                                          BlockedUser.blocked_uni == uni)).all()
    return {b.blocked_uni if b.blocker_uni == uni else b.blocker_uni for b in rows}


def listing_for_change(kind, key):
    if kind not in LISTINGS or not 0 < key <= 2147483647:
        abort(400)
    query = LISTINGS[kind].query.filter_by(id=key)
    if request.method == "POST":
        query = query.with_for_update()
    listing = query.first_or_404()
    if listing.user.email.lower() != session["user_email"].lower():
        abort(403)
    if not available(listing, datetime.now(ny_tz)) or (
            app.config["MEETUPS_ENABLED"] and Meetup.is_reserved(kind, key)):
        abort(409, "This listing is no longer available.")
    return listing


# PAGE ROUTES
@app.route('/api/auth/google', methods=['POST'])
def google_auth():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('id_token'), str):
        return jsonify(success=False, error="Sign in with Google."), 400
    token = data["id_token"]
    try:
        # Verify the token's integrity & claims
        idinfo = id_token.verify_oauth2_token(
            token,
            Request(),
            app.config["GOOGLE_CLIENT_ID"]
        )
        # Ensure it's from a Columbia/Barnard account
        email = idinfo['email']
        if (not validate_email_domain(email) or idinfo.get("email_verified") is not True
                or not isinstance(idinfo.get("sub"), str) or not idinfo["sub"].strip()):
            raise ValueError("Use a verified Columbia or Barnard email.")
        if app.config.get("STAGING") and email.lower() not in app.config["STAGING_TESTERS"]:
            return jsonify(success=False, error="This test site is invite only."), 403
        if is_uni_banned(extract_uni(email)):
            return jsonify(success=False, error="This account is unavailable."), 403
        session.clear()
        session['first_name'] = (idinfo.get('given_name') or '')[:100]
        session['user_id'] = idinfo['sub']
        session['user_email'] = email
        session['verified_email'] = email
        session.permanent = True
        return auth_status()
    except (ValueError, KeyError, TypeError):
        # Invalid token or wrong audience/domain
        return jsonify(success=False, error='Sign in with a Columbia or Barnard account.'), 401

@app.route('/api/auth/logout', methods=['POST'])
def google_logout():
    session.clear()
    return jsonify(success=True)

@app.route('/api/auth/status')
def auth_status():
    if not is_authenticated_session():
        return jsonify(success=True, authenticated=False)
    email = session["user_email"]
    user = User.query.filter_by(email=email).first()
    return jsonify(success=True, authenticated=True, email=email, has_profile=user is not None,
                   name=user.name if user else session.get("first_name", ""))


@app.route('/')
def index():
    now = datetime.now(ny_tz)
    email = session['user_email'] if is_authenticated_session() else None
    blocked = blocked_unis(email)
    meetups = app.config['MEETUPS_ENABLED']

    def visible(model):
        if app.config.get("STAGING") and not email:
            return []
        # Keep history intact. Browsing never writes formatted dates or expires rows.
        rows = (model.query.options(joinedload(model.user))
                .filter(model.is_active.is_(True), model.date >= now.date().isoformat())
                .order_by(model.date, model.start_time, model.id).all())
        return [row for row in rows if available(row, now)
                and extract_uni(row.user.email) not in blocked
                and not is_uni_banned(extract_uni(row.user.email))]

    return render_template('index.html', seller_listings=visible(SellerListing),
                           buyer_listings=visible(BuyerListing), current_user_email=email,
                           meetups_enabled=meetups, alerts_enabled=app.config['ALERTS_ENABLED'],
                           completed_counts=Meetup.completed_counts() if meetups and (
                               email or not app.config.get("STAGING")) else {})


@app.route('/edit_listing/<int:listing_id>', methods=['GET', 'POST'])
@login_required
def edit_listing(listing_id):
    kind = (request.form if request.method == "POST" else request.args).get("listing_type")
    listing = listing_for_change(kind, listing_id)

    def form():
        return render_template('edit_listing.html', listing=listing, listing_type=kind)

    if request.method == 'GET':
        return form()
    try:
        values = parse_listing(request.form, datetime.now(ny_tz), kind)
        if values["price"] and not app.config["MEETUPS_ENABLED"]:
            raise ValueError("Paid swipes require in-person meetups. Your listing hasn’t changed.")
    except ValueError as error:
        flash(str(error), "error")
        return form(), 400
    try:
        if any(getattr(listing, field) != value for field, value in values.items()):
            if app.config['MEETUPS_ENABLED']:
                Meetup.withdraw_pending(kind, listing_id)
            for field, value in values.items():
                setattr(listing, field, value)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash("Could not save your changes. Try again.", "error")
        return form(), 503
    flash("Listing updated.", "success")
    return redirect(url_for('index', type=kind))


@app.route('/profile')
@login_required
def profile():
    return render_template('profile.html')


@app.route('/send_connection_email', methods=['POST'])
@login_required
def send_connection_email():
    # Existing email-only mode remains available without any new database tables.
    if app.config["MEETUPS_ENABLED"]:
        abort(409, "Refresh the page to propose a meetup.")
    kind = request.form.get("listing_type")
    key = request.form.get("listing_id", type=int)
    if kind not in LISTINGS or not key or not 0 < key <= 2147483647:
        abort(400)
    sender = User.query.filter_by(email=session['user_email']).first()
    if not sender:
        abort(403)
    listing = LISTINGS[kind].query.filter_by(id=key).with_for_update().first()
    if not available(listing, datetime.now(ny_tz)):
        abort(409, "This listing is no longer available.")
    owner = listing.user
    uni = extract_uni(owner.email)
    if not uni or uni == extract_uni(sender.email) or is_uni_banned(uni) or uni in blocked_unis(sender.email):
        abort(403)
    # Do not let the email-only endpoint bypass the paid meetup flow. The
    # locked listing is authoritative, including for stale tabs and edited prices.
    if listing.price != 0:
        abort(409, "Paid swipes require in-person meetups.")
    contact = dict(listing_id=key, listing_type=kind, user_email=sender.email)
    if ContactRecord.query.filter_by(**contact).first():
        flash("Already introduced. Check your inbox.", "success")
        return redirect(url_for("index", type=kind))

    buyer, seller = (sender, owner) if kind == "seller" else (owner, sender)
    body = (f"<p>{escape(buyer.name)} needs a swipe and {escape(seller.name)} can offer one.</p>"
            f"<p>{escape(listing.dining_hall)} · {escape(listing.date)} · "
            f"{escape(listing.start_time)}–{escape(listing.end_time)} Eastern · Free</p>"
            "<p>This swipe is free. Don’t send money or accept a request for a deposit.</p>"
            "<p>Reply to agree on the exact time and dining hall entrance. "
            "Once you agree, please remove the listing if no more swipes are available.</p>")
    recipients = ",".join([buyer.email, seller.email])
    try:
        db.session.add(ContactRecord(**contact))
        db.session.flush()
        message = create_message("trades@swipemarketcu.com", recipients,
                                 "[Swipe Market] Meal swipe introduction", body,
                                 reply_to=recipients)
        deliver(message)
    except Exception:
        db.session.rollback()
        flash("Could not confirm the email. Check your inbox before trying again.", "error")
    else:
        try:
            db.session.commit()
            flash("Test introduction recorded. No email was sent." if app.config.get("STAGING")
                  else "Introduction sent. Check your inbox.", "success")
        except SQLAlchemyError:
            db.session.rollback()
            flash("Email sent, but we could not save its status. Check your inbox.", "error")
    return redirect(url_for("index", type=kind))


@app.route('/delete_listing/<int:listing_id>', methods=['POST'])
@login_required
def delete_listing(listing_id):
    kind = request.form.get("listing_type")
    listing = listing_for_change(kind, listing_id)
    try:
        if app.config["MEETUPS_ENABLED"]:
            Meetup.withdraw_pending(kind, listing_id)
        listing.is_active = False
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return "Could not remove the listing.", 503
    return redirect(url_for("index", type=kind))


# Routes for user profile management
@app.route('/api/check_user', methods=['POST'])
@login_required
def check_user():
    data = request.get_json(silent=True)
    email = data.get('email') if isinstance(data, dict) else None
    if not isinstance(email, str) or not email:
        return jsonify({"exists": False, "error": "Email is required"}), 400
    if email.lower() != session['user_email'].lower():
        return jsonify({"exists": False, "error": "Unauthorized"}), 403
    
    user = User.query.filter_by(email=session['user_email']).first()
    if user:
        return jsonify({
            "exists": True, 
            "name": user.name, 
            "email": user.email, 
            "phone": user.phone
        })
    else:
        return jsonify({"exists": False})

@app.route('/api/save_user', methods=['POST'])
@login_required
def save_user():
    return save_profile(onboarding=True)


def save_profile(*, onboarding):
    data = request.get_json(silent=True)
    email = session["user_email"]
    if not isinstance(data, dict) or data.get("email") != email:
        return jsonify(success=False, error="Account changed. Refresh the page."), 403
    name = data.get("name")
    phone = data.get("phone", "")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        return jsonify(success=False, error="Enter a display name of up to 100 characters."), 400
    if not isinstance(phone, str) or not re.fullmatch(r"[0-9()+ .-]{0,50}", phone):
        return jsonify(success=False, error="Check your phone number."), 400

    try:
        user = User.query.filter_by(email=email).with_for_update().first()
        if not user:
            user = User(name=name.strip(), email=email, phone=phone.strip())
            db.session.add(user)
        elif not onboarding:
            user.name = name.strip()
            if "phone" in data:
                user.phone = phone.strip()
        # Another tab may have already finished onboarding. Do not overwrite it.
        result = dict(success=True, name=user.name, email=user.email, phone=user.phone)
        db.session.commit()
        return jsonify(result)
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(success=False, error="Could not save your profile. Refresh and retry."), 503


@app.route('/api/get_contacted_listings', methods=['POST'])
@login_required
def get_contacted_listings():
    email = session['user_email']
    
    if not email:
        return jsonify({"success": False, "error": "Email is required"}), 400
    
    # Query the database for all contacts by this user
    contacts = ContactRecord.query.filter_by(user_email=email).all()
    
    # Format the result as a list of listing IDs with types
    contacted_listings = [{
        "id": contact.listing_id, 
        "type": contact.listing_type
    } for contact in contacts]
    
    return jsonify({
        "success": True,
        "contacted_listings": contacted_listings
    })

# Routes for blocked users
@app.route('/api/block_user', methods=['POST'])
@login_required
def block_user():
    # Get the user's email from the Authorization header
    blocker_email = session.get('user_email')
    if not blocker_email:
        return jsonify({"success": False, "error": "Not authenticated"}), 401
    
    # Check if blocker's UNI is banned
    blocker_uni = extract_uni(blocker_email)
    if blocker_uni and is_uni_banned(blocker_uni):
        return jsonify({"success": False, "error": "Your account has been banned"}), 403
    
    # Get data from request
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("blocked_uni"), str):
        return jsonify(success=False, error="Enter a UNI."), 400
    blocked_uni = data["blocked_uni"].strip().lower()
    if not re.fullmatch(r"[a-z0-9._+-]{1,20}", blocked_uni):
        return jsonify(success=False, error="Enter a UNI without the email domain."), 400

    # Extract blocker's UNI
    blocker_uni = extract_uni(blocker_email)
    if not blocker_uni:
        return jsonify({"success": False, "error": "Could not extract your UNI"}), 400
    
    # Don't allow self-blocking
    if blocker_uni == blocked_uni:
        return jsonify({"success": False, "error": "You cannot block yourself"}), 400
    
    try:
        if app.config["MEETUPS_ENABLED"]:
            Meetup.block_pair(blocker_uni, blocked_uni)
        elif not BlockedUser.query.filter_by(blocker_uni=blocker_uni, blocked_uni=blocked_uni).first():
            db.session.add(BlockedUser(blocker_uni=blocker_uni, blocked_uni=blocked_uni))
            db.session.commit()
        return jsonify(success=True, message="User blocked successfully")
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(success=False, error="Could not update your settings."), 503


@app.post('/api/unblock_user')
@login_required
def unblock_user():
    # Resolve the block in the caller's own list, without requiring a match's UNI.
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(success=False, error="Choose a blocked student."), 400
    blocked = BlockedUser.query.filter_by(blocker_uni=extract_uni(session['user_email']))
    key = data.get("block_id")
    uni = data.get("blocked_uni")
    if set(data) == {"block_id"} and type(key) is int and 0 < key <= 2147483647:
        block = blocked.filter_by(id=key).first()
    elif (set(data) == {"blocked_uni"} and isinstance(uni, str)
          and re.fullmatch(r"[a-z0-9._+-]{1,20}", uni.strip().lower())):
        block = blocked.filter_by(blocked_uni=uni.strip().lower()).first()
    else:
        return jsonify(success=False, error="Choose a blocked student."), 400
    try:
        if block:
            db.session.delete(block)
            db.session.commit()
        return jsonify(success=True, message="User unblocked successfully")
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(success=False, error="Could not update your settings."), 503


@app.get('/api/get_blocked_users')
@login_required
def get_blocked_users():
    # Never reveal a new contact identifier via the profile after a private block.
    email = session["user_email"]
    blocks = BlockedUser.query.filter_by(blocker_uni=extract_uni(email)).order_by(BlockedUser.id.desc()).all()
    labels = {}
    if blocks and app.config["MEETUPS_ENABLED"]:
        me = User.query.filter_by(email=email).first()
        if me:
            matches = (Meetup.query.with_entities(Meetup.id, User.email)
                       .join(User, db.or_(
                           db.and_(Meetup.owner_id == me.id, Meetup.requester_id == User.id),
                           db.and_(Meetup.requester_id == me.id, Meetup.owner_id == User.id)))
                       .order_by(Meetup.id.desc()))
            for meeting_id, other in matches:
                labels.setdefault(extract_uni(other), f"Match from meetup #{meeting_id}")
    elif blocks and inspect(db.session.connection()).has_table(Meetup.__tablename__):
        # During a feature rollback the optional table may not be readable.
        labels = {block.blocked_uni: f"Blocked student #{block.id}" for block in blocks}
    return jsonify(success=True, blocked_users=[
        dict(id=block.id, label=labels.get(block.blocked_uni, block.blocked_uni)) for block in blocks
    ])


@app.route('/api/get_profile', methods=['GET'])
@login_required
def get_profile():
    # Get the user's email from the session
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({"success": False, "error": "Not authenticated"}), 401
    
    # Get user from database
    user = User.query.filter_by(email=user_email).first()
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404
    
    return jsonify({
        "success": True,
        "name": user.name,
        "email": user.email,
        "phone": user.phone
    })

@app.route('/api/update_profile', methods=['POST'])
@login_required
def update_profile():
    return save_profile(onboarding=False)


@app.route('/post_listings')
def post_listings():
    return render_template('post-listings.html')

@app.route('/submit_listing', methods=['POST'])
@login_required
def submit_listing():
    kind = request.form.get("listing_type")
    now = datetime.now(ny_tz)
    try:
        values = parse_listing(request.form, now, kind)
        if values["price"] and not app.config["MEETUPS_ENABLED"]:
            raise ValueError("Paid swipes require in-person meetups. Only free swipes are available right now.")
        weeks = request.form.getlist("weeks") or ["1"]
        if len(weeks) != 1 or weeks[0] not in ("1", "2", "3", "4"):
            raise ValueError("Choose between one and four weeks.")
        first_day = date.fromisoformat(values["date"])
        dates = [(first_day + timedelta(weeks=i)).isoformat() for i in range(int(weeks[0]))]
        for day in dates[1:]:
            validate_window(day, values["start_time"], values["end_time"], now)
    except (ValueError, OverflowError) as error:
        flash(str(error) if isinstance(error, ValueError) else "Choose an earlier date.", "error")
        return render_template("post-listings.html"), 400

    user = User.query.filter_by(email=session["user_email"]).first()
    if not user:
        flash("Complete your profile before posting.", "error")
        return render_template("post-listings.html"), 403
    try:
        # One transaction for the whole series. Each occurrence remains individually editable.
        for day in dates:
            db.session.add(LISTINGS[kind](user_id=user.id, **{**values, "date": day}))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash("Could not save the listing. Check your listings before trying again.", "error")
        return render_template("post-listings.html"), 503
    price = f"${values['price']:.2f}" if values["price"] else "free"
    kind_label = "offer" if kind == "seller" else "request"
    location = "any hall" if values["dining_hall"] == "Any" else values["dining_hall"]
    flash(f"Your {price} {kind_label} for {location} is live." if len(dates) == 1
          else f"Posted {len(dates)} weekly listings.", "success")
    return redirect(url_for('index', type=kind))


if __name__ == '__main__':
   app.run(host='0.0.0.0',port=5000)
