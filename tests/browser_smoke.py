"""Run the Flask UI in headless Chromium against synthetic data and mocked email.

No HTTP server or external network is needed. Each browser has an independent
Flask test client. Requests outside the test origin are blocked.
"""
import os
import sys
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import app, db, User, SellerListing, Meetup

BASE = "https://swipe.test"


def open_page(browser, email, width, errors):
    client = app.test_client()
    if email:
        with client.session_transaction(base_url=BASE) as s:
            s.update(user_id="fixture", user_email=email, verified_email=email)

    def respond(route):
        req = route.request
        parsed = urlsplit(req.url)
        if parsed.hostname != "swipe.test":
            return route.abort()
        response = client.open(parsed.path + "?" + parsed.query, base_url=BASE, method=req.method,
                               content_type=req.headers.get("content-type"), data=req.post_data_buffer)
        headers = {"Content-Type": response.content_type}
        if response.location:
            headers["Location"] = response.location
        if response.status_code >= 400 and parsed.path != "/favicon.ico":
            errors.append((req.url, response.status_code))
        route.fulfill(status=response.status_code, headers=headers, body=response.get_data())

    page = browser.new_page(viewport={"width": width, "height": 844})
    page.route("**/*", respond)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(BASE + "/", wait_until="networkidle")
    return page


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), page.url


def run():
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
    mail = Mock()
    app.config.update(TESTING=True, MEETUPS_ENABLED=True, ALERTS_ENABLED=True, MEETUP_NOTIFY=mail)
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
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        guest = open_page(browser, None, 320, errors)
        fits(guest)
        guest.locator(".contact-button").click()
        expect(guest.locator("#account-notice")).to_contain_text("Sign in")
        guest.close()

        buyer = open_page(browser, buyer_email, 390, errors)
        expect(buyer.locator("#profile-icon")).to_be_visible()
        buyer.locator("#market-hall").select_option(label="Ferris")
        buyer.locator("#market-payment").select_option(label="Cash")
        buyer.locator(".contact-button").click()
        expect(buyer.locator("#mu-form select[name=hall]")).to_have_value("Ferris")
        fits(buyer)
        buyer.locator("#mu-form button[type=submit]").click()
        expect(buyer.locator("#mu-active")).to_contain_text("Waiting for a reply")
        seller = open_page(browser, owner_email, 1280, errors)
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
        buyer.locator("#post-listing-submit").click()
        expect(buyer.locator(".market-message.success")).to_contain_text("Posted 2 weekly listings")
        expect(buyer.locator(".edit-button")).to_have_count(2)
        fits(buyer)
        browser.close()
    assert not errors, errors
    with app.app_context():
        assert SellerListing.query.filter_by(is_active=True).count() == 3
        assert Meetup.query.one().status == "canceled"
    assert mail.call_count == 3, mail.call_count
    print("Chromium mobile, desktop, proposal, acceptance, cancellation and donation checks passed.")


if __name__ == "__main__":
    run()
