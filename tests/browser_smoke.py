"""Run the Flask UI in headless Chromium against synthetic data and mocked email.

The server only binds a random loopback port. Each browser context has its
own session. Chromium handles the app's redirects and cookies directly.
"""
import base64
import os
import sys
from contextlib import contextmanager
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
    expect(contact).to_have_text("Contact seller")
    contact.click()
    expect(page.locator("#account-notice")).to_contain_text("Sign in")
    page.get_by_role("button", name="Test sign-in").click()
    expect(page.locator("#display-name")).to_have_value("New student")
    page.locator("#welcome-save").click()

    # The pending action must reopen for review, never auto-send on login.
    expect(page.locator("#myForm")).to_be_visible()
    expect(page.locator("#contact-details")).to_contain_text("$8.00")
    expect(page.locator("#contact-details")).to_contain_text("John Jay")
    expect(page.locator("#my-meetups, #match-alert")).to_have_count(0)
    fits(page)
    page.locator("#myForm .cancel").click()
    expect(page.locator("#myForm")).to_be_hidden()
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
            start_time="12:00", end_time="13:00", price=8, payment_methods="Cash",
            dining_hall="John Jay, Ferris, JJ's, Chef Mike's, Faculty House")])
        db.session.commit()
    errors = []
    claims = {"sub": "fixture", "email": INTRO_EMAIL, "email_verified": True, "given_name": "New student"}
    with (
        patch("app.id_token.verify_oauth2_token", return_value=claims) as verify,
        patch("app.get_gmail_service") as gmail,
        patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")) as http,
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
        app.config.update(MEETUPS_ENABLED=True, ALERTS_ENABLED=True)
        guest = open_page(browser, base, None, 320, errors)
        fits(guest)
        guest.locator(".contact-button").click()
        expect(guest.locator("#account-notice")).to_contain_text("Sign in")
        guest.close()

        buyer = open_page(browser, base, buyer_email, 390, errors)
        expect(buyer.locator("#profile-icon")).to_be_visible()
        buyer.locator("#market-hall").select_option(label="Ferris")
        buyer.locator("#market-payment").select_option(label="Cash")
        buyer.locator(".contact-button").click()
        expect(buyer.locator("#mu-form select[name=hall]")).to_have_value("Ferris")
        fits(buyer)
        buyer.locator("#mu-form button[type=submit]").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Waiting for a reply")
        seller = open_page(browser, base, owner_email, 1280, errors)
        seller.get_by_role("button", name="Accept", exact=True).click()
        expect(seller.locator("#mu-active")).to_contain_text(buyer_email)
        fits(seller)
        buyer.bring_to_front()
        buyer.wait_for_load_state("networkidle")
        buyer.locator("#mu-refresh").click()
        expect(buyer.locator("#mu-active")).to_contain_text(owner_email)
        expect(buyer.locator("#market-empty")).to_be_visible()
        buyer.once("dialog", lambda dialog: dialog.accept())
        buyer.get_by_role("button", name="Cancel meetup", exact=True).click()
        expect(buyer.locator("#mu-history")).to_contain_text("Canceled")
        buyer.reload()
        expect(buyer.locator(".contact-button")).to_be_visible()
        buyer.locator("#postListingsButton").click()
        expect(buyer.locator("#profile-icon")).to_be_visible()
        buyer.locator("input[value=seller]").check()
        buyer.locator("#dining-hall-group input[value=Any]").check()
        buyer.locator("#free-swipe").check()
        expect(buyer.locator("#payment-method-group")).to_be_hidden()
        buyer.locator("#date").fill("2099-02-01")
        buyer.locator("#start_time").fill("12:00")
        buyer.locator("#end_time").fill("13:00")
        buyer.locator("#weeks").select_option("2")
        fits(buyer)
        expect(buyer.locator("#price")).to_have_value("0")
        assert buyer.locator("#listingForm").evaluate("f => f.checkValidity()")
        with buyer.expect_response(base + "/submit_listing") as response:
            buyer.locator("#post-listing-submit").click()
        assert response.value.status == 302, (response.value.status, errors)
        expect(buyer).to_have_url(base + "/?type=seller")
        expect(buyer.locator(".market-message.success")).to_contain_text("Posted 2 weekly listings")
        expect(buyer.locator(".edit-button")).to_have_count(2)
        fits(buyer)
        browser.close()
        verify.assert_called_once_with("local-fixture", ANY, "test")
        gmail.assert_called_once_with()
        http.assert_not_called()
    assert not errors, errors
    with app.app_context():
        assert SellerListing.query.filter_by(is_active=True).count() == 3
        donations = SellerListing.query.filter_by(price=0).order_by(SellerListing.date).all()
        assert [(d.date, d.payment_methods) for d in donations] == [
            ("2099-02-01", "None"), ("2099-02-08", "None")]
        assert Meetup.query.one().status == "canceled"
    assert mail.call_count == 3, mail.call_count
    print("Chromium mobile, desktop, proposal, acceptance, cancellation and donation checks passed.")


if __name__ == "__main__":
    run()
