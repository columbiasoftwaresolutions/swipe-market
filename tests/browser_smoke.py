"""Run the Flask UI in headless Chromium against synthetic data and mocked email.

The server only binds a random loopback port. Each browser context has its
own session. Chromium handles the app's redirects and cookies directly.
"""
import base64
import os
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from email import message_from_bytes
from email.policy import default
from pathlib import Path
from threading import Thread
from unittest.mock import ANY, Mock, patch

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import inspect
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")
# Verify the deploy defaults themselves, independent of any inherited flags.
os.environ.pop("MEETUPS_ENABLED", None)
os.environ.pop("ALERTS_ENABLED", None)

from app import app, db, User, SellerListing, BuyerListing, ContactRecord, BlockedUser, Meetup

BASE_TABLES = [model.__table__ for model in (User, SellerListing, BuyerListing, ContactRecord, BlockedUser)]
INTRO_EMAIL = "first@barnard.edu"

# Stand in for the identity provider, but exercise the site's callback, session
# cookie, profile creation and redirects. No provider scripts or tokens are used.
FAKE_SIGN_IN = """
const signIn = document.createElement('button');
signIn.type = 'button';
signIn.textContent = 'Test sign-in';
signIn.onclick = () => {
  const callback = document.getElementById('g_id_onload').dataset.callback;
  window[callback]({credential: 'local-fixture'});
};
document.getElementById('g_id_signin').append(signIn);
"""


@contextmanager
def serve():
    assert app.testing and app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def open_page(browser, base, email, width, errors, *, mock_sign_in=False):
    page = browser.new_page(viewport={"width": width, "height": 844}, service_workers="block")
    if email:
        client = app.test_client()
        with client.session_transaction(base_url=base) as s:
            s.update(user_id="fixture", user_email=email, verified_email=email)
        cookie = client.get_cookie(app.config["SESSION_COOKIE_NAME"], domain="127.0.0.1")
        page.context.add_cookies([dict(name=cookie.key, value=cookie.value, url=base + "/",
                                       httpOnly=True, sameSite="Lax")])

    def check_response(response):
        if response.status >= 400 and response.url != base + "/favicon.ico":
            errors.append((response.url, response.status))

    def local_only(route):
        if route.request.url.startswith(base + "/"):
            route.continue_()
        elif mock_sign_in and route.request.url == "https://accounts.google.com/gsi/client":
            route.fulfill(content_type="application/javascript", body=FAKE_SIGN_IN)
        else:
            route.abort()

    page.context.route("**/*", local_only)
    page.on("response", check_response)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base + "/", wait_until="networkidle")
    return page


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), page.url


def email_flow(browser, base, errors, owner_email, gmail):
    """Exercise the default release before either optional table exists."""
    assert not app.config["MEETUPS_ENABLED"] and not app.config["ALERTS_ENABLED"]
    page = open_page(browser, base, None, 390, errors, mock_sign_in=True)
    endpoint = base + "/send_connection_email"
    submissions = []
    page.on("request", lambda req: submissions.append(req.method) if req.url == endpoint else None)
    contact = page.locator(".contact-button")
    page.locator("#market-hall").select_option(label="John Jay")
    page.locator("#market-payment").select_option("Free")
    expect(contact).to_have_text("Contact seller")
    contact.click()
    expect(page.locator("#account-notice")).to_contain_text("Sign in")
    page.get_by_role("button", name="Test sign-in").click()
    expect(page.locator("#display-name")).to_have_value("New student")
    page.locator("#welcome-save").click()

    # The pending action must reopen for review, never auto-send on login.
    expect(page.locator("#myForm")).to_be_visible()
    expect(page.locator("#contact-details")).to_contain_text("Free")
    expect(page.locator("#contact-details")).to_contain_text("John Jay")
    expect(page.locator("#my-meetups, #match-alert")).to_have_count(0)
    fits(page)
    page.locator("#myForm .cancel").click()
    expect(page.locator("#myForm")).to_be_hidden()
    expect(page.locator("#market-hall")).to_have_value("John Jay")
    expect(page.locator("#market-payment")).to_have_value("Free")
    expect(page.locator("#market-remember")).not_to_be_checked()
    gmail.assert_not_called()
    assert not submissions

    contact.click()
    with page.expect_response(endpoint) as response:
        page.locator("#contact-submit").click()
    assert response.value.status == 302
    expect(page).to_have_url(base + "/?type=seller")
    expect(page.locator(".market-message.success")).to_contain_text("Introduction sent")
    expect(contact).to_be_disabled()
    page.reload(wait_until="networkidle")
    expect(contact).to_be_disabled()
    expect(contact).to_have_text("Contacted")
    expect(page.locator("#myForm")).to_be_hidden()
    page.close()
    assert submissions == ["POST"]

    # Decode the actual MIME payload at the last boundary before the fake API.
    send = gmail.return_value.users.return_value.messages.return_value.send
    send.assert_called_once_with(userId="me", body=ANY)
    send.return_value.execute.assert_called_once_with()
    raw = send.call_args.kwargs["body"]["raw"]
    message = message_from_bytes(base64.urlsafe_b64decode(raw), policy=default)
    for header in ("To", "Reply-To"):
        assert sorted(a.addr_spec for a in message[header].addresses) == sorted([owner_email, INTRO_EMAIL])
    assert message["From"] == "trades@swipemarketcu.com"
    assert not message["Cc"] and not message["Bcc"]
    assert "555-0000" not in message.get_content()
    with app.app_context():
        record = ContactRecord.query.one()
        assert (record.user_email, record.listing_type, record.listing_id) == (
            INTRO_EMAIL, "seller", SellerListing.query.one().id)
        assert set(inspect(db.engine).get_table_names()) == {table.name for table in BASE_TABLES}
    print("Default schema, sign-in, review, cancel, single introduction and reload checks passed.")


def paid_completion(buyer, seller, buyer_email, owner_email, mail):
    """Rebook the canceled listing and confirm in two independent sessions."""
    def button(page, label):
        return page.locator("#mu-active").get_by_role("button", name=label, exact=True)

    buyer.locator("#market-hall").select_option(label="Ferris")
    buyer.locator("#market-payment").select_option(label="Cash")
    buyer.locator(".contact-button").click()
    expect(buyer.locator("#mu-summary")).to_contain_text("$8.00")
    buyer.locator("#mu-form button[type=submit]").click()
    expect(buyer.locator("#mu-active")).to_contain_text("Waiting for a reply")
    seller.bring_to_front()
    seller.reload(wait_until="networkidle")
    button(seller, "Accept").click()
    expect(seller.locator("#mu-active")).to_contain_text("Confirmed")
    expect(seller.locator("#mu-active")).to_contain_text("12:30 PM")
    expect(seller.locator("#mu-active")).to_contain_text("neither can cancel")
    expect(seller.locator("#mu-active")).not_to_contain_text(buyer_email)
    expect(button(seller, "Mark complete")).to_have_count(0)
    expect(button(seller, "Cancel meetup")).to_be_visible()
    button(seller, "I’m here").click()
    expect(button(seller, "I’m here")).to_have_count(0)
    expect(button(seller, "Cancel meetup")).to_have_count(0)
    expect(button(seller, "Report a problem")).to_be_visible()
    expect(seller.locator("#mu-active")).not_to_contain_text(buyer_email)
    expect(button(seller, "Mark complete")).to_have_count(0)

    buyer.bring_to_front()
    buyer.reload(wait_until="networkidle")
    expect(button(buyer, "I’m here")).to_be_visible()
    expect(button(buyer, "Cancel meetup")).to_have_count(0)
    expect(buyer.locator("#mu-active")).not_to_contain_text(owner_email)
    expect(button(buyer, "Mark complete")).to_have_count(0)
    button(buyer, "I’m here").click()
    expect(buyer.locator("#mu-active")).to_contain_text(owner_email)
    button(buyer, "Mark complete").click()
    expect(buyer.locator("#mu-active")).to_contain_text("Did you get in and pay $8.00?")
    expect(button(buyer, "Confirm swipe")).to_be_visible()
    fits(buyer)
    calls = mail.call_count
    button(buyer, "Go back").click()
    expect(button(buyer, "Mark complete")).to_be_visible()
    assert mail.call_count == calls
    button(buyer, "Mark complete").click()
    button(buyer, "Confirm swipe").click()
    expect(buyer.locator("#mu-active")).to_contain_text("Waiting for the other student")
    expect(button(buyer, "Mark complete")).to_have_count(0)

    seller.bring_to_front()
    seller.reload(wait_until="networkidle")
    expect(seller.locator("#mu-active")).to_contain_text(buyer_email)
    expect(seller.locator("#mu-active")).to_contain_text("Your confirmation needed")
    button(seller, "Mark complete").click()
    expect(seller.locator("#mu-active")).to_contain_text("Did you swipe them in and receive $8.00?")
    button(seller, "Confirm swipe").click()
    expect(seller.locator("#mu-status")).to_contain_text("Swipe complete. Both students confirmed.")
    expect(seller.locator("#mu-history ul")).to_be_visible()
    expect(seller.locator("#mu-history ul")).to_contain_text("Completed")
    expect(seller.locator("#mu-active li")).to_have_count(0)
    fits(seller)
    buyer.bring_to_front()
    buyer.locator("#mu-refresh").click()
    expect(buyer.locator("#mu-history ul")).to_be_visible()
    expect(buyer.locator("#mu-history ul")).to_contain_text("Completed")
    expect(buyer.locator("#mu-active li")).to_have_count(0)
    fits(buyer)


def weekly_donations(page, base, errors):
    """Turn an unsuccessful mobile search into an editable offer for the same hall."""
    page.locator("#have-tab").click()
    page.locator("#market-hall").select_option(label="Ferris")
    page.locator("#market-free-now").click()
    expect(page.locator("#market-date")).to_have_value("now")
    expect(page.locator("#market-payment")).to_have_value("Free")
    page.locator("#market-date").select_option("tomorrow")
    expect(page.locator("#market-empty")).to_be_visible()
    fits(page)

    page.locator("#postListingsButton").click()
    expect(page.locator("#profile-icon")).to_be_visible()
    expect(page.locator("input[value=seller]")).to_be_checked()
    expect(page.locator("#dining-hall-group input[value=Ferris]")).to_be_checked()
    today = date.fromisoformat(page.locator("#date").get_attribute("min"))
    expect(page.locator("#date")).to_have_value((today + timedelta(days=1)).isoformat())
    expect(page.locator("#free-swipe")).to_be_checked()
    expect(page.locator("#post-listing-submit")).to_have_text("Post donation")
    expect(page.locator("#payment-method-group")).to_be_hidden()
    page.locator("#free-swipe").uncheck()
    expect(page.locator("#price")).to_be_visible()
    expect(page.locator("#payment-method-group")).to_be_visible()
    page.locator("#free-swipe").check()
    expect(page.locator("#payment-method-group")).to_be_hidden()
    page.locator("#date").fill("2099-02-01")
    page.locator("#start_time").fill("12:00")
    page.locator("#end_time").fill("13:00")
    page.locator("#repeat-listing summary").click()
    page.locator("#weeks").select_option("2")
    fits(page)
    expect(page.locator("#price")).to_have_value("0")
    assert page.locator("#listingForm").evaluate("f => f.checkValidity()")
    with page.expect_response(base + "/submit_listing") as response:
        page.locator("#post-listing-submit").click()
    assert response.value.status == 302, (response.value.status, errors)
    expect(page).to_have_url(base + "/?type=seller")
    expect(page.locator(".market-message.success")).to_contain_text("Posted 2 weekly listings")
    expect(page.locator("#market-count")).to_have_text("0 swipe offers")
    expect(page.locator(".market-yours:visible")).to_have_text(["Yours", "Yours"])
    expect(page.locator(".edit-button:visible")).to_have_count(2)
    page.locator("#market-own-link").click()
    expect(page.locator(".edit-button").first).to_be_focused()
    fits(page)


def staging_flow():
    """Simulate replies and a direct, in-person exchange in two isolated sessions."""
    from staging_replies import Replies, install_contacts
    from staging_venmo import install_preferences

    seller_email, buyer_email = "demo@columbia.edu", "tester@barnard.edu"
    username = "sample_seller-42"
    errors, delivery = [], Mock()
    app.config.update(STAGING=True, STAGING_TESTERS=frozenset([seller_email, buyer_email]),
                      MEETUP_NOTIFY=delivery, ALERT_NOTIFY=delivery)
    with app.app_context():
        # The previous server and browser have stopped. Close the in-memory
        # connection and start with an empty database, without issuing DROP.
        if not app.testing or str(db.engine.url) != "sqlite:///:memory:":
            raise RuntimeError("The staging rehearsal requires in-memory SQLite")
        db.session.remove()
        db.engine.dispose()
        contacts = install_contacts(db, Meetup)
        app.extensions["venmo_profile"] = install_preferences(db, User)
        app.extensions["staging_replies"] = Replies(None, app.config["STAGING_TESTERS"], contacts, {})
        db.create_all()
        owner = User(email=seller_email, name="Demo")
        db.session.add_all([User(email=buyer_email, name="Tester"), SellerListing(
            user=owner, date="2099-01-01", start_time="12:00", end_time="13:00",
            price=7, payment_methods="Any", dining_hall="Ferris")])
        db.session.commit()

    def button(page, label):
        return page.locator("#mu-active").get_by_role("button", name=label, exact=True)

    with (
        patch("app.get_gmail_service") as gmail,
        patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")) as http,
        patch("meetups.utc_minute", return_value=datetime(2099, 1, 1, 17, 0)),
        serve() as base,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(args=[
            "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        guest = open_page(browser, base, None, 320, errors)
        expect(guest.locator("#market-guest")).to_be_visible()
        expect(guest.locator("#market-results")).to_be_hidden()
        expect(guest.locator(".market-card")).to_have_count(0)
        fits(guest)
        guest.close()
        buyer = open_page(browser, base, buyer_email, 390, errors)
        expect(buyer.locator("#mu-wallet, .mu-hold")).to_have_count(0)
        expect(buyer.locator("#mu-sms")).not_to_be_checked()
        buyer.locator("#mu-email").check()
        buyer.locator("#mu-save-delivery").click()
        expect(buyer.locator("#mu-stop-delivery")).to_be_visible()
        fits(buyer)
        buyer.locator(".contact-button").click()
        expect(buyer.locator("#mu-summary")).to_contain_text("$7.00")
        expect(buyer.locator("#mu-pay")).to_be_visible()
        buyer.locator("#mu-form select[name=payment]").select_option(label="Venmo")
        buyer.locator("#mu-propose").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Waiting for a reply")
        expect(buyer.locator("#mu-active")).to_contain_text("Venmo in person")
        seller = open_page(browser, base, seller_email, 1280, errors)
        seller.locator("#mu-inbox summary").click()
        messages = seller.locator("#mu-messages")
        expect(messages.locator("li")).to_have_count(1)
        expect(messages.locator("p")).to_have_count(2)
        expect(messages).to_contain_text("SMS")
        expect(messages).to_contain_text("Email")
        expect(messages).not_to_contain_text(buyer_email)
        seller.locator("#mu-reply-channel").select_option("sms")
        seller.locator("#mu-start").click()
        seller.locator('#mu-suggestions button[data-channel="sms"][data-command^="YES "]').click()
        expect(seller.locator("#mu-sms")).to_be_checked()
        expect(seller.locator("#mu-email")).not_to_be_checked()
        messages.locator('button[data-channel="sms"][data-command^="ACCEPT "]').click()
        expect(seller.locator("#mu-active")).to_contain_text("Confirmed")
        expect(seller.locator("#mu-active")).to_contain_text("Venmo in person")
        expect(button(seller, "Mark complete")).to_have_count(0)
        expect(seller.locator("#mu-active")).not_to_contain_text(buyer_email)
        button(seller, "Share email").click()
        expect(button(seller, "Confirm sharing")).to_be_visible()
        buyer.bring_to_front()
        buyer.reload(wait_until="networkidle")
        expect(buyer.locator("#mu-email")).to_be_checked()
        expect(buyer.locator("#mu-active .mu-contact")).not_to_contain_text(seller_email)
        seller.bring_to_front()
        button(seller, "Confirm sharing").click()
        expect(button(seller, "Stop sharing")).to_be_visible()
        buyer.bring_to_front()
        buyer.locator("#mu-refresh").click()
        expect(buyer.locator("#mu-active .mu-contact")).to_contain_text(seller_email)
        expect(buyer.locator("#mu-messages")).to_contain_text(seller_email)
        expect(buyer.locator("#mu-active .mu-contact a")).to_have_count(0)
        fits(buyer)
        seller.bring_to_front()
        button(seller, "Stop sharing").click()
        expect(button(seller, "Share email")).to_be_visible()

        # Only the seller can opt in, and one arrival must not reveal their
        # username to the buyer or put it into any notification preview.
        seller.locator(".mu-venmo-settings summary").click()
        seller.locator(".mu-venmo-settings input").fill("@" + username)
        with seller.expect_response("**/api/meetups/*/venmo") as saved:
            button(seller, "Save and share").click()
        assert saved.value.ok
        expect(messages).not_to_contain_text(username)
        button(seller, "I’m here").click()
        expect(button(seller, "I’m here")).to_have_count(0)
        expect(button(seller, "Mark complete")).to_have_count(0)
        expect(button(seller, "Check Venmo receipt")).to_have_count(0)

        buyer.bring_to_front()
        buyer.reload(wait_until="networkidle")
        expect(buyer.locator("#mu-active")).to_contain_text("The other student checked in")
        expect(button(buyer, "Mark complete")).to_have_count(0)
        expect(buyer.locator("#mu-active .mu-contact")).not_to_contain_text(seller_email)
        expect(buyer.locator("#mu-messages")).not_to_contain_text(seller_email)
        expect(buyer.locator("#my-meetups")).not_to_contain_text(username)
        expect(buyer.locator(".mu-venmo-settings")).to_have_count(0)
        review = button(buyer, "Review $7.00 Venmo payment")
        expect(review).to_have_count(0)
        button(buyer, "I’m here").click()
        with buyer.expect_response("**/api/meetups/*/review") as checked:
            review.click()
        assert checked.value.ok
        expect(buyer.locator(".mu-venmo-review")).to_contain_text("Simulation only")
        expect(buyer.locator(".mu-venmo-review")).to_contain_text("$7.00")
        expect(buyer.locator(".mu-venmo-review")).to_contain_text("@" + username)
        expect(buyer.locator('#my-meetups a[href*="venmo" i]')).to_have_count(0)
        expect(buyer.locator("#mu-messages")).not_to_contain_text(username)
        expect(button(buyer, "Check Venmo receipt")).to_have_count(0)
        expect(button(buyer, "Mark complete")).to_have_count(0)
        fits(buyer)
        button(buyer, "Close review").click()
        expect(buyer.locator(".mu-venmo-review")).to_be_hidden()

        # Reviewing the simulated handoff cannot acknowledge receipt. The
        # seller must do that separately before either side can finish.
        seller.bring_to_front()
        seller.reload(wait_until="networkidle")
        expect(messages).not_to_contain_text(username)
        expect(button(seller, "Review $7.00 Venmo payment")).to_have_count(0)
        expect(button(seller, "Mark complete")).to_have_count(0)
        button(seller, "Check Venmo receipt").click()
        expect(seller.locator("#mu-active")).to_contain_text("pending")
        expect(seller.locator("#mu-active")).to_contain_text("screenshot")
        expect(button(seller, "Mark complete")).to_have_count(0)
        with seller.expect_response("**/api/meetups/*/received") as acknowledged:
            button(seller, "I received $7.00").click()
        assert acknowledged.value.ok
        expect(button(seller, "Mark complete")).to_be_visible()
        expect(button(seller, "Check Venmo receipt")).to_have_count(0)
        expect(button(seller, "Report a problem")).to_be_visible()
        expect(messages).not_to_contain_text(username)

        buyer.bring_to_front()
        buyer.reload(wait_until="networkidle")
        expect(review).to_have_count(0)
        expect(buyer.locator("#my-meetups")).not_to_contain_text(username)
        expect(button(buyer, "Report a problem")).to_be_visible()
        button(buyer, "Mark complete").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Did you get in and pay $7.00?")
        expect(buyer.locator("#mu-active")).not_to_contain_text(seller_email)
        button(buyer, "Confirm swipe").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Waiting for the other student")
        expect(button(buyer, "Mark complete")).to_have_count(0)
        expect(buyer.locator("#mu-history li")).to_have_count(0)
        fits(buyer)

        seller.bring_to_front()
        seller.reload(wait_until="networkidle")
        expect(seller.locator("#mu-active")).to_contain_text("Your confirmation needed")
        expect(seller.locator("#mu-active")).not_to_contain_text(buyer_email)
        button(seller, "Mark complete").click()
        expect(seller.locator("#mu-active")).to_contain_text("Did you swipe them in and receive $7.00?")
        button(seller, "Confirm swipe").click()
        expect(seller.locator("#mu-history ul")).to_contain_text("Completed")
        expect(seller.locator("#mu-active li")).to_have_count(0)
        expect(seller.locator("#mu-wallet, .mu-hold")).to_have_count(0)
        # Removing a saved username must not require another booking.
        remove = seller.get_by_role("button", name="Remove saved Venmo username", exact=True)
        with seller.expect_response(base + "/api/meetups/venmo") as removed:
            remove.click()
        assert removed.value.ok
        expect(remove).to_have_count(0)
        buyer.bring_to_front()
        buyer.reload(wait_until="networkidle")
        expect(buyer.locator("#mu-history ul")).to_contain_text("Completed")
        expect(buyer.locator("#mu-active li")).to_have_count(0)
        buyer.locator("#mu-inbox summary").click()
        expect(buyer.locator("#mu-messages li")).to_have_count(1)
        expect(buyer.locator("#mu-messages")).to_contain_text("Swipe complete")
        expect(buyer.locator("#mu-messages")).not_to_contain_text(seller_email)
        expect(buyer.locator("#my-meetups")).not_to_contain_text(username)
        fits(buyer)
        browser.close()
        delivery.assert_not_called()
        gmail.assert_not_called()
        http.assert_not_called()
    assert not errors, errors
    with app.app_context():
        meetup = Meetup.query.one()
        assert meetup.status == "completed" and meetup.payment == "Venmo" and meetup.price == 7
        assert meetup.owner_arrived and meetup.requester_arrived
        assert meetup.contact_choice.received_at is not None
        assert app.extensions["venmo_profile"].read(meetup.owner_id)["username"] is None
        assert meetup.owner_completed and meetup.requester_completed
    print("Staging opt-ins, SMS acceptance, contact privacy, manual Venmo receipt and dual confirmation passed.")


def run():
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
    mail = Mock()
    # HTTP only on the disposable local server. Production still requires HTTPS.
    app.config.update(TESTING=True, MEETUP_NOTIFY=mail, SESSION_COOKIE_SECURE=False, ALERT_NOTIFY=mail)
    owner_email, buyer_email = "owner@columbia.edu", "buyer@barnard.edu"
    with app.app_context():
        db.metadata.create_all(db.engine, tables=BASE_TABLES)
        owner = User(email=owner_email, name="Owner", phone="555-0000")
        buyer = User(email=buyer_email, name="Buyer")
        db.session.add_all([owner, buyer, SellerListing(user=owner, date="2099-01-01",
            start_time="12:00", end_time="13:00", price=0, payment_methods="None",
            dining_hall="John Jay, Ferris, JJ's, Chef Mike's, Faculty House")])
        db.session.commit()
    errors = []
    claims = {"sub": "fixture", "email": INTRO_EMAIL, "email_verified": True, "given_name": "New student"}
    with (
        patch("app.id_token.verify_oauth2_token", return_value=claims) as verify,
        patch("app.get_gmail_service") as gmail,
        patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")) as http,
        # January in New York is UTC-5. Both proposals default to 12:00 ET.
        patch("meetups.utc_minute", return_value=datetime(2099, 1, 1, 17, 0)),
        serve() as base,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(args=[
            "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        email_flow(browser, base, errors, owner_email, gmail)
        mail.assert_not_called()
        with app.app_context():
            db.create_all()
            listing = SellerListing.query.one()
            listing.price, listing.payment_methods = 8, "Cash"
            db.session.commit()
        app.config.update(MEETUPS_ENABLED=True, ALERTS_ENABLED=True)
        guest = open_page(browser, base, None, 320, errors)
        fits(guest)
        guest.locator(".contact-button").click()
        expect(guest.locator("#account-notice")).to_contain_text("Sign in")
        # The provider script was blocked locally. Recovery stays on this page.
        expect(guest.get_by_role("button", name="Try again", exact=True)).to_be_visible()
        guest.close()

        buyer = open_page(browser, base, buyer_email, 390, errors)
        expect(buyer.locator("#profile-icon")).to_be_visible()
        buyer.locator("#market-hall").select_option(label="Ferris")
        buyer.locator("#market-payment").select_option(label="Cash")
        buyer.locator(".contact-button").click()
        expect(buyer.locator("#mu-form select[name=hall]")).to_have_value("Ferris")
        expect(buyer.locator("#mu-form select[name=payment]")).to_have_value("Cash")
        fits(buyer)
        buyer.locator("#mu-form button[type=submit]").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Waiting for a reply")
        # A pending listing should lead back to this request, even after a
        # reload. Opening it must not send a second proposal.
        expect(buyer.locator(".contact-button")).to_have_text("View request")
        buyer.reload(wait_until="networkidle")
        buyer.get_by_role("button", name="View request", exact=True).click()
        expect(buyer.locator("#mu-active li")).to_be_focused()
        expect(buyer.locator("#meetup-dialog")).to_be_hidden()
        assert mail.call_count == 1
        seller = open_page(browser, base, owner_email, 1280, errors)
        expect(seller.locator("#mu-active")).to_contain_text("Reply by 12:00 PM ET")
        expect(seller.locator("#market-count")).to_have_text("0 swipe offers")
        expect(seller.locator(".market-yours")).to_have_text("Yours")
        seller.get_by_role("button", name="Accept", exact=True).click()
        expect(seller.locator("#mu-active")).to_contain_text("Confirmed")
        expect(seller.locator("#mu-active")).not_to_contain_text(buyer_email)
        fits(seller)
        buyer.bring_to_front()
        buyer.wait_for_load_state("networkidle")
        buyer.locator("#mu-refresh").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Confirmed")
        expect(buyer.locator("#mu-active")).not_to_contain_text(owner_email)
        expect(buyer.locator("#market-empty")).to_be_visible()
        buyer.get_by_role("button", name="Cancel meetup", exact=True).click()
        buyer.get_by_role("button", name="Yes, cancel meetup", exact=True).click()
        expect(buyer.locator("#mu-history")).to_contain_text("Canceled")
        # Rechecking availability should restore the prior choices for review
        # without committing the students to a new appointment.
        buyer.locator("#mu-history").get_by_role("button", name="Choose another time").click()
        expect(buyer.locator("#meetup-dialog")).to_be_visible()
        expect(buyer.locator("#mu-form select[name=hall]")).to_have_value("Ferris")
        expect(buyer.locator("#mu-form select[name=payment]")).to_have_value("Cash")
        buyer.locator("#mu-close").click()
        expect(buyer.locator("#mu-active li")).to_have_count(0)
        assert mail.call_count == 3
        expect(buyer.locator("#mu-reload")).to_be_visible()
        # Refreshing meetups alone cannot restore inventory. Keep a way back
        # to the reopened listing until a full reload.
        buyer.wait_for_load_state("networkidle")
        with buyer.expect_response(base + "/api/meetups"):
            buyer.locator("#mu-refresh").click()
        buyer.locator("#mu-reload").click()
        buyer.wait_for_load_state("networkidle")
        expect(buyer.locator(".contact-button")).to_be_visible()
        paid_completion(buyer, seller, buyer_email, owner_email, mail)
        weekly_donations(buyer, base, errors)
        browser.close()
        verify.assert_called_once_with("local-fixture", ANY, "test")
        gmail.assert_called_once_with()
        http.assert_not_called()
    assert not errors, errors
    with app.app_context():
        assert SellerListing.query.filter_by(is_active=True).count() == 2
        donations = SellerListing.query.filter_by(price=0).order_by(SellerListing.date).all()
        assert [(d.date, d.dining_hall, d.payment_methods) for d in donations] == [
            ("2099-02-01", "Ferris", "None"), ("2099-02-08", "Ferris", "None")]
        assert [m.status for m in Meetup.query.order_by(Meetup.id)] == ["canceled", "completed"]
        assert not SellerListing.query.filter_by(price=8).one().is_active
    assert mail.call_count == 9, mail.call_count
    print("Chromium mobile, desktop, cancellation, paid check-in, dual completion and donation checks passed.")
    staging_flow()


if __name__ == "__main__":
    run()
