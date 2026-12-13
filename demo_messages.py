"""Private staging previews. No delivery, contact lookup or persistent outbox."""

from listing_forms import DINING_HALLS


def _notice(row, owner, now, hold):
    # Import here because the meetup blueprint also uses this module.
    from meetups import EARLY, GRACE

    buyer = owner == (row.listing_type == "buyer")
    state = hold["state"] if hold else None
    if hold:
        dollars, cents = divmod(hold["amount_cents"], 100)
        credit = f"${dollars}.{cents:02d} test credit"
        reviewed = hold.get("reason") == "review"
        if state == "disputed":
            return "Meetup paused", f"{credit} is frozen for review. Do not proceed."
        if state == "released":
            title = "Review complete" if reviewed else "Swipe complete"
            return title, f"{credit} released to {'the seller' if buyer else 'you'}."
        if state == "refunded":
            title = {"review": "Review complete", "no_show": "Check-in window closed"}.get(
                hold.get("reason"), "Meetup canceled")
            return title, f"{credit} refunded to {'you' if buyer else 'the buyer'}."

    if row.status == "pending" and now <= row.at_utc:
        title = "New meetup request" if owner else "Request sent"
        action = "Accept or pass in My meetups." if owner else "Waiting for a reply."
        return title, action + (f" Acceptance holds {credit}." if hold else " Free swipe.")
    if row.status == "declined":
        return "Request declined", "No meetup is scheduled."
    if row.status == "canceled":
        return "Meetup canceled", "No meetup is scheduled."
    if row.status == "completed":
        return "Swipe complete", "Both students confirmed this free swipe."
    if row.status != "accepted" or now > row.at_utc + GRACE:
        return "Meetup expired", "The meetup window has closed."

    balance = f"{credit} held." if hold else "Free swipe."
    arrived = row.owner_arrived if owner else row.requester_arrived
    other_arrived = row.requester_arrived if owner else row.owner_arrived
    confirmed = row.owner_completed if owner else row.requester_completed
    other_confirmed = row.requester_completed if owner else row.owner_completed
    if now < row.at_utc - EARLY:
        return "Meetup accepted", f"{balance} Check-in opens 15 minutes before."
    if confirmed:
        return "You confirmed", f"{balance} Waiting for the other confirmation."
    action = "Confirm only if you got in." if buyer else "Confirm only if they got in."
    if (arrived and other_arrived) or (not hold and other_confirmed):
        title = "One confirmation left" if other_confirmed else "Both checked in"
        return title, f"{balance} {action}"
    if arrived:
        return "You checked in", f"{balance} Waiting for the other check-in." if hold else action
    title = "Your match checked in" if other_arrived else "Meetup accepted"
    return title, f"{balance} Check in when you meet at the entrance."


def messages_for(rows, user_id, now, hold_for):
    """Return one current preview per visible meetup, newest requests first.

    Previews replace old prompts on refresh, including when time alone changes
    the next step. The caller excludes blocked and report-only meetups.
    """
    if type(user_id) is not int or user_id <= 0:
        return []
    visible = {row.id: row for row in rows if user_id in (row.owner_id, row.requester_id)}
    previews = []
    for key in sorted(visible, reverse=True)[:30]:
        row = visible[key]
        hold = hold_for(row, now)
        title, detail = _notice(row, row.owner_id == user_id, now, hold)
        hall = row.hall if row.hall in DINING_HALLS and row.hall != "Any" else "Dining hall"
        at = row.local()
        when = f"{at:%b} {at.day} at {at.hour % 12 or 12}:{at:%M %p} ET"
        previews.append({
            "id": f"{key}-{title.lower().replace(' ', '-')}",
            "subject": f"[Test] {title}",
            "sms": f"[Test] {title}. {hall}, {when}. {detail}",
            "email": (f"[Test] {title}. {hall} entrance, {when}. {detail} "
                      "This is a Swipe Market simulation. Never send money."),
        })
    return previews
