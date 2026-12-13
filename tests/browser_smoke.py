"""Run the Flask UI in headless Chromium against synthetic data and mocked email.

The server only binds a random loopback port. Each browser context has its
own session. Chromium handles the app's redirects and cookies directly.
"""
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from unittest.mock import Mock

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import app, db, User, SellerListing, Meetup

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


def open_page(browser, base, email, width, errors):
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

    page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
    page.on("response", check_response)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base + "/", wait_until="networkidle")
    return page


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), page.url


def run():
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
    mail = Mock()
    # HTTP only on the disposable local server. Production still requires HTTPS.
    app.config.update(TESTING=True, MEETUPS_ENABLED=True, ALERTS_ENABLED=True, MEETUP_NOTIFY=mail,
                      SESSION_COOKIE_SECURE=False, ALERT_NOTIFY=mail)
    owner_email, buyer_email = "owner@columbia.edu", "buyer@barnard.edu"
    with app.app_context():
        db.create_all()
        owner = User(email=owner_email, name="Owner")
        buyer = User(email=buyer_email, name="Buyer")
        db.session.add_all([owner, buyer, SellerListing(user=owner, date="2099-01-01",
            start_time="12:00", end_time="13:00", price=8, payment_methods="Cash",
            dining_hall="John Jay, Ferris, JJ's, Chef Mike's, Faculty House")])
        db.session.commit()
    errors = []
    with serve() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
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
