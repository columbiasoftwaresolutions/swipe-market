"""Private, current status for each test meetup. No delivery or contact lookup."""

from datetime import timezone

from listing_forms import DINING_HALLS, NEW_YORK, PAYMENT_METHODS


def _when(utc):
    at = utc.replace(tzinfo=timezone.utc).astimezone(NEW_YORK)
    return f"{at:%b} {at.day} at {at.hour % 12 or 12}:{at:%M %p} ET"


def needs_receipt(row):
    """Only staging's paid Venmo flow has a separate seller receipt step."""
    return row.price > 0 and row.payment == "Venmo" and (
        not row.contact_choice or row.contact_choice.received_at is None)


def _notice(row, owner, now):
    from meetups import EARLY, GRACE, REPORT_WINDOW

    buyer = owner == (row.listing_type == "buyer")
    paid = row.price > 0
    method = row.payment if row.payment in PAYMENT_METHODS and row.payment != "Any" else "In person"
    role = "You get a swipe." if buyer else "You give a swipe."
    terms = f"${row.price:.2f} via {method} at the door. Test only, never send money." if paid else "Free swipe."
    if row.flagged:
        return "Meetup paused", "Do not proceed. This exchange is paused for review."
    if row.status == "pending" and now <= row.at_utc:
        title = "New meetup request" if owner else "Request sent"
        action = "Accept or pass in My meetups." if owner else "Waiting for a reply."
        return title, f"{role} {terms} {action}"
    if row.status == "declined":
        return "Request declined", "No meetup is scheduled."
    if row.status == "canceled":
        return "Meetup canceled", "No meetup is scheduled."
    if row.status == "completed":
        return "Swipe complete", "Both students confirmed this exchange."
    if row.status != "accepted":
        return "Meetup expired", "The meetup window has closed."
    if now > row.at_utc + GRACE:
        if paid:
            title = "Missing confirmation" if row.owner_arrived and row.requester_arrived else "Check-in window closed"
            detail = "This exchange was not completed."
            if now <= row.at_utc + REPORT_WINDOW:
                detail += f" Report a problem by {_when(row.at_utc + REPORT_WINDOW)}."
            return title, detail
        return "Meetup expired", "The meetup window has closed."
    if now < row.at_utc - EARLY:
        opens = _when(row.at_utc - EARLY)
        return "Meetup accepted", f"{role} {terms} Check-in opens {opens}, 15 minutes before you meet."
    arrived = row.owner_arrived if owner else row.requester_arrived
    other_arrived = row.requester_arrived if owner else row.owner_arrived
    confirmed = row.owner_completed if owner else row.requester_completed
    other_confirmed = row.requester_completed if owner else row.owner_completed
    if confirmed:
        return "You confirmed", "Waiting for the other confirmation."
    if not paid:
        return ("One confirmation left" if other_confirmed else "Meetup accepted",
                "Free swipe. Confirm only if you got in." if buyer else "Free swipe. Confirm only if they got in.")
    if arrived and other_arrived:
        if needs_receipt(row):
            action = ("Check the recipient with the seller's QR code in person. Tag as a purchase for personal profiles or stop. Match the note to the meetup number. "
                      "Wait for the seller to check. Never pay twice." if buyer else
                      "Before swiping, check your own Venmo activity for the right payer and amount. Match a new payment to this meetup number. "
                      "A screenshot, request or pending payment is not a receipt.")
            return "Both checked in", f"{terms} {action}"
        action = "Confirm only if you got in and paid." if buyer else "Confirm only if they got in and you received payment."
        title = "Both checked in"
        if row.payment == "Venmo":
            title = "Seller reported payment"
            action = "Self-reported only. Do not pay again. " + action
        return "One confirmation left" if other_confirmed else title, f"{terms} {action}"
    if arrived:
        return "You checked in", f"{terms} Waiting for the other check-in."
    title = "Your match checked in" if other_arrived else "Meetup accepted"
    return title, (f"{role} {terms} Check in when you meet at the entrance. "
                   "The first check-in locks cancellation for both of you.")


def messages_for(rows, user_id, now):
    """Return the latest preview per visible meetup, newest requests first.

    The caller excludes blocked and report-only meetups.
    """
    if type(user_id) is not int or user_id <= 0:
        return []
    visible = {row.id: row for row in rows if user_id in (row.owner_id, row.requester_id)}
    previews = []
    for key in sorted(visible, reverse=True)[:30]:
        row = visible[key]
        title, detail = _notice(row, row.owner_id == user_id, now)
        hall = row.hall if row.hall in DINING_HALLS and row.hall != "Any" else "Dining hall"
        when = _when(row.at_utc)
        previews.append({
            "id": f"{key}-{title.lower().replace(' ', '-')}",
            "subject": f"[Test] {title}",
            "sms": f"[Test] {title}. {hall}, {when}. {detail}",
            "email": f"[Test] {title}. {hall} entrance, {when}. {detail}",
        })
    return previews
