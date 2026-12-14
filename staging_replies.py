"""Conversation state for the single-worker test site. No production routes or credentials."""
from collections import defaultdict, deque
from datetime import timedelta
import re
import secrets

from demo_messages import messages_for, needs_receipt
from staging_delivery import Delivery

CHANNELS = ("sms", "email")
STALE = "That reply is unavailable or expired. Send STATUS for current options."
MENU_TTL = timedelta(minutes=30)
CHALLENGE_TTL = timedelta(minutes=5)


def answer(text, commands=()):
    return dict(reply=text, commands=list(commands))


def acknowledge(result, text):
    # A browser refresh replaces the status with the latest copy, including
    # any revocation. Only this contact-free receipt may survive that refresh.
    result["acknowledgment"] = text
    result["reply"] = "[Test] " + text + " " + result["reply"].removeprefix("[Test] ")
    return result


def code():
    return "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))


def shared_venmo_revision(row):
    # A change in another meetup can revoke this share without writing to
    # this row. No usernames belong in reply codes, challenges or messages.
    if not row.contact_choice or row.contact_choice.venmo_revision is None:
        return None
    from flask import current_app
    profile = current_app.extensions.get("venmo_profile")
    if profile is not None:
        saved = profile.read(profile.seller(row))
        if saved["username"] and saved["revision"] == row.contact_choice.venmo_revision:
            return saved["revision"]
    return None


def reply_hint(options, nonce):
    if "ACCEPT" in options:
        return f"Reply ACCEPT {nonce} or PASS {nonce}."
    if options == ["LEAVE"]:
        return f"To withdraw, send LEAVE {nonce}. STOP and CANCEL turn off updates."
    primary = options[0] in ("HERE", "RECEIVED", "DONE")
    if primary:
        hint = f"Reply {options[0]} {nonce}. Same code for " + ", ".join(options[1:]) + "."
    else:
        hint = "" if set(options) <= {"PROBLEM", "NOSHOW"} else "No reply needed. "
        hint += f"Use {nonce} after " + ", ".join(options) + "."
    if "LEAVE" in options:
        hint += " LEAVE cancels the meetup. STOP and CANCEL turn off updates."
    if "PROBLEM" in options:
        hint += " Reports pause the exchange."
    return hint


def status_label(row, user, now, actions):
    from meetups import GRACE
    owner = row.owner_id == user.id
    if row.flagged:
        return "Paused"
    if row.status == "pending":
        return "Needs reply" if owner else "Request sent"
    if now > row.at_utc + GRACE:
        return "Window closed"
    if "DONE" in actions:
        return "Confirm swipe"
    if "HERE" in actions:
        return "Check in"
    if "RECEIVED" in actions:
        return "Check Venmo receipt"
    if row.both_here and needs_receipt(row):
        return "Awaiting seller check"
    if (row.owner_completed if owner else row.requester_completed):
        return "You confirmed"
    if (row.owner_arrived if owner else row.requester_arrived):
        return "Checked in"
    return "Accepted"


class PreviewDirectory:
    """Fictional phone numbers, separate from profile inputs. No provider method."""
    def __init__(self, testers):
        self.numbers = {address: f"+120255501{i:02}" for i, address in enumerate(sorted(testers)[:100])}

    def phone_for(self, address):
        return self.numbers.get(address)

    def phone_suffix(self, address):
        return (self.phone_for(address) or "")[-4:] or None

    def available(self, address):
        return dict(sms_available=bool(self.phone_for(address)), email_available=True)


def install_contacts(db, Meetup):
    class ContactChoice(db.Model):
        __tablename__ = "demo_contact_choice"
        meetup_id = db.Column(db.Integer, db.ForeignKey("swipe_meetup.id"), primary_key=True)
        meetup = db.relationship(Meetup, backref=db.backref("contact_choice", uselist=False))
        revision = db.Column(db.Integer, nullable=False, default=0)
        venmo_revision = db.Column(db.Integer, nullable=True)
        received_at = db.Column(db.DateTime, nullable=True)
        owner_email = db.Column(db.Boolean, nullable=False, default=False)
        owner_phone = db.Column(db.Boolean, nullable=False, default=False)
        requester_email = db.Column(db.Boolean, nullable=False, default=False)
        requester_phone = db.Column(db.Boolean, nullable=False, default=False)

    return ContactChoice


class Replies:
    def __init__(self, service, testers, contact_model, destinations):
        self.simulated = service is None
        self.service = service or Delivery(PreviewDirectory(testers))
        self.directory = self.service.transport
        self.destinations = destinations
        self.contact_model = contact_model
        self.menus = {}
        self.challenges = {}
        self.attempts = defaultdict(deque)
        self.preference_revision = defaultdict(int)
        # Only real delivery passes through the transport, never the simulator.
        if service:
            service.decorate = self.decorate

    def settings(self, address):
        data = self.service.preferences(address)
        if not data:
            return None
        data["simulated"] = self.simulated
        data["revision"] = self.preference_revision[address]
        for channel in CHANNELS:
            available = data[channel + "_available"]
            data[channel + "_replies"] = available and (self.simulated or channel in self.destinations)
            data[channel + "_to"] = self.destinations.get(channel) if available else None
        return data

    def clear_channel(self, address, channel):
        self.challenges.pop((address, channel), None)
        self.menus.pop((address, channel), None)
        self.service.latest.pop((None, address, channel), None)

    def update(self, address, choices, now, *, target=None):
        before = self.settings(address)
        if target is None:
            choices = dict(choices)
            seen = choices.pop("revision", 0)
            # A form opened before a STOP must not restore the old opt-in.
            if type(seen) is not int or (any(choices.values()) and seen != self.preference_revision[address]):
                return None
        if not before or self.service.update(address, choices, now) is None:
            return None
        self.preference_revision[address] += 1
        for channel in CHANNELS:
            if before[channel] != choices[channel] or (not choices[channel] and target in (None, channel)):
                self.clear_channel(address, channel)
        return self.settings(address)

    def choices(self, row, user):
        own = "owner_" if user.id == row.owner_id else "requester_"
        record = row.contact_choice
        return dict(revision=record.revision if record else 0,
                    email=bool(record and getattr(record, own + "email")),
                    phone=bool(record and getattr(record, own + "phone")),
                    phone_available=bool(self.directory.phone_for(user.email.lower())))

    def contact(self, row, user):
        other = row.requester if user.id == row.owner_id else row.owner
        consent = self.choices(row, other)
        return dict(contact_email=other.email if consent["email"] else None,
                    contact_phone=self.directory.phone_for(other.email.lower()) if consent["phone"] else None)

    def change(self, row, user, data, *, hide=False):
        fields = {k: v for k, v in data.items() if k != "revision"}
        if (set(fields) != {"email", "phone"} or not all(type(v) is bool for v in fields.values())
                or data["phone"] and not self.directory.phone_for(user.email.lower())):
            return False
        record = row.contact_choice
        # A stale browser tab must never undo HIDE. Revocation always wins.
        seen = data.get("revision", 0)
        if type(seen) is not int or (any(fields.values()) and seen != (record.revision if record else 0)):
            return False
        if record is None:
            record = self.contact_model(revision=0)
            row.contact_choice = record
        prefix = "owner_" if user.id == row.owner_id else "requester_"
        for key, value in fields.items():
            setattr(record, prefix + key, value)
        if hide and (user.id == row.owner_id) == (row.listing_type == "seller"):
            record.venmo_revision = None
        record.revision += 1
        return True

    def revoke(self, row):
        if row.contact_choice:
            for field in ("owner_email", "owner_phone", "requester_email", "requester_phone"):
                setattr(row.contact_choice, field, False)
            row.contact_choice.venmo_revision = None
            row.contact_choice.revision += 1
        for user in (row.owner, row.requester):
            for channel in CHANNELS:
                slot = (user.email.lower(), channel)
                self.menus.get(slot, {}).pop(row.id, None)
                if self.challenges.get(slot, {}).get("meeting") == row.id:
                    self.challenges.pop(slot)

    @staticmethod
    def version(row, user, now):
        from meetups import EARLY, GRACE
        # Each student can use the HERE and DONE they received even when
        # their match acts first. Recheck the live options on every action.
        # The first student to check in still needs a fresh paid DONE menu
        # when both are present. Changes on one's own other channel count.
        owner = row.owner_id == user.id
        return (row.id, row.owner_id, row.requester_id, row.listing_type, row.listing_id,
                row.price, row.payment, row.hall, row.at_utc, row.status, row.flagged,
                row.owner_arrived if owner else row.requester_arrived,
                row.owner_completed if owner else row.requester_completed,
                bool(row.price and row.both_here),
                row.status == "accepted" and row.at_utc - EARLY <= now <= row.at_utc + GRACE,
                row.contact_choice.revision if row.contact_choice else 0,
                shared_venmo_revision(row),
                row.contact_choice.received_at if row.contact_choice else None)

    def options(self, row, user, now):
        from meetups import EARLY, GRACE, REPORT_WINDOW
        owner = user.id == row.owner_id
        if row.status == "pending" and now <= row.at_utc:
            if not owner:
                return ["LEAVE"]
            return ["ACCEPT", "PASS"]
        if row.status != "accepted":
            return []
        if row.flagged or now > row.at_utc + GRACE:
            mine = row.owner_issue if owner else row.requester_issue
            if not row.price or mine or now > row.at_utc + REPORT_WINDOW:
                return []
            return ["PROBLEM", "NOSHOW"] if now >= row.at_utc else ["PROBLEM"]
        options = []
        seller = owner == (row.listing_type == "seller")
        arrived = row.owner_arrived if owner else row.requester_arrived
        confirmed = row.owner_completed if owner else row.requester_completed
        if now >= row.at_utc - EARLY and not confirmed:
            if row.both_here and needs_receipt(row):
                if seller:
                    options.append("RECEIVED")
            elif not row.price or row.both_here:
                options.append("DONE")
            if not arrived:
                options.append("HERE")
        if not row.locked:
            options.append("LEAVE")
        if row.price:
            options.append("PROBLEM")
            if now >= row.at_utc:
                options.append("NOSHOW")
        mine = self.choices(row, user)
        if not mine["email"]:
            options.append("SHARE EMAIL")
        if not mine["phone"] and mine["phone_available"]:
            options.append("SHARE PHONE")
        if mine["email"] or mine["phone"] or (seller and shared_venmo_revision(row) is not None):
            options.append("HIDE")
        return options

    def menu(self, row, user, channel, now):
        slot = (user.email.lower(), channel)
        settings = self.settings(slot[0])
        if not settings or not settings[channel] or not settings[channel + "_replies"]:
            return None, []
        options = self.options(row, user, now)
        if not options:
            return None, []
        menus = self.menus.setdefault(slot, {})
        version = self.version(row, user, now)
        item = menus.get(row.id)
        if not item or item[1] <= now or item[2] != version:
            for key, entry in list(menus.items()):
                if entry[1] <= now:
                    menus.pop(key)
            nonce = code()
            while any(m[0] == nonce for m in menus.values()):
                nonce = code()
            menus[row.id] = (nonce, now + MENU_TTL, version)
        return menus[row.id][0], options

    def decorate(self, row, user, now, message):
        from meetups import GRACE
        message = dict(message, meeting_id=row.id, commands={}, codes={})
        for channel in CHANNELS:
            message[channel] = message[channel].replace("[Test] ", f"[Test] #{row.id} ", 1)
            nonce, options = self.menu(row, user, channel, now)
            if options and row.status == "accepted" and not row.flagged and now <= row.at_utc + GRACE:
                contact = " ".join(s for s in self.contact(row, user).values() if s)
                if contact:
                    message[channel] += " Shared contact: " + contact
            if not nonce:
                continue
            message["codes"][channel] = nonce
            commands = [f"{opt} {nonce}" for opt in options]
            message["commands"][channel] = commands
            text = message[channel].replace(" Accept or pass in My meetups.", "")
            message[channel] = text + " " + reply_hint(options, nonce)
        # Sharing may change without changing the reservation status.
        if row.contact_choice and row.status == "accepted" and not row.flagged:
            message["id"] += f"-contact-{row.contact_choice.revision}"
        return message

    def challenge(self, slot, now, title, action, row=None, user=None):
        token = code()
        key = "YES" if row is None else "CONFIRM"
        self.challenges[slot] = dict(meeting=row.id if row else None, action=action,
                                     version=self.version(row, user, now) if row else None,
                                     expected=f"{key} {token}", expires=now + CHALLENGE_TTL)
        result = answer(f"{title} Reply {key} {token} within 5 minutes.", [f"{key} {token}"])
        if row:
            result["confirmation_for"] = row.id
        return result

    def handle(self, user, channel, text, now, find, active, perform, hide_all):
        address = user.email.lower()
        slot = (address, channel)
        settings = self.settings(address)
        if (not settings or channel not in CHANNELS or not settings[channel + "_replies"]
                or not isinstance(text, str) or len(text) > 80 or not text.isascii()
                or not re.fullmatch(r"[a-zA-Z0-9. ]+", text)):
            return answer(STALE)
        command = " ".join(text.upper().split())
        choices = {ch: settings[ch] for ch in CHANNELS}
        # Mobile keyboards can append a period. Keep enrollment, sharing,
        # confirmations and meetup commands strict even on the same channel.
        if command.removesuffix(".") in ("STOP", "UNSUBSCRIBE", "END", "QUIT", "CANCEL", "STOPALL", "REVOKE", "OPTOUT"):
            self.update(address, {**choices, channel: False}, now, target=channel)
            return answer("Updates are off for this channel. Your meetups are unchanged. "
                          "To cancel, use LEAVE on another enabled channel or open My meetups. "
                          "Send HIDE ALL to hide your contacts and remove your saved Venmo username.",
                          ["START", "HIDE ALL"])
        if command == "HIDE ALL":
            hide_all()
            return answer("Your contact details are hidden for all current meetups. "
                          "Saved Venmo username removed. Existing copies may remain.")
        window = self.attempts[slot]
        while window and window[0] <= now - timedelta(minutes=1):
            window.popleft()
        if len(window) >= 20:
            return answer("Too many replies. Try again in a minute.")
        window.append(now)
        if command in ("START", "JOIN"):
            if settings[channel]:
                return answer("Updates are already on. Send STATUS for your meetups.", ["STATUS", "STOP"])
            terms = "Message and data rates may apply. " if channel == "sms" else ""
            return self.challenge(slot, now, "Enable Swipe Market test meetup updates by " + channel.upper() +
                                  "? Frequency varies. " + terms + "Reply STOP to opt out.", "start")
        challenge = self.challenges.get(slot)
        if command.startswith(("YES ", "CONFIRM ")):
            if not challenge or now >= challenge["expires"] or command != challenge["expected"]:
                return answer(STALE)
            self.challenges.pop(slot)
            if challenge["action"] == "start":
                self.update(address, {**choices, channel: True}, now, target=channel)
                rows = active()
                if not rows:
                    return answer("Updates enabled. No active meetups. Send STATUS for updates or STOP to opt out.",
                                  ["STATUS", "STOP"])
                return acknowledge(self.status(user, channel, now, rows), "Updates enabled. Reply STOP to opt out.")
        if not settings[channel]:
            return answer("Updates are off. Send START to opt in.", ["START"])
        if re.fullmatch(r"STATUS( [1-9][0-9]{0,4})?", command):
            page = int(command.split()[1]) if " " in command else 1
            return self.status(user, channel, now, active(), page)
        if command == "HELP":
            return answer("Send STATUS for current codes. HERE checks in. RECEIVED asks the seller to "
                          "confirm a Venmo receipt. DONE asks for swipe confirmation. "
                          "LEAVE with a code cancels a meetup. STOP or CANCEL turns off updates for this channel. "
                          "PROBLEM or NOSHOW immediately pauses the exchange and saves your report. "
                          "SHARE EMAIL or SHARE PHONE asks to share. HIDE stops sharing for one match. "
                          "HIDE ALL stops sharing for every match and removes your saved Venmo username.",
                          ["STATUS", "STOP"])
        confirmed = command.startswith("CONFIRM ")
        if confirmed:
            key, version, action = challenge["meeting"], challenge["version"], challenge["action"]
        else:
            action, _, token = command.rpartition(" ")
            entry = next(((i, item) for i, item in self.menus.get(slot, {}).items()
                          if item[0] == token and now < item[1]), None)
            if not entry:
                return answer(STALE)
            key, version = entry[0], entry[1][2]
        row = find(key)
        if not row or self.version(row, user, now) != version:
            return answer(STALE)
        if action == "STATUS":
            return self.status(user, channel, now, [row])
        if action not in self.options(row, user, now):
            return answer(STALE)
        self.menus[slot].pop(row.id, None)
        if action in ("RECEIVED", "DONE", "SHARE EMAIL", "SHARE PHONE") and not confirmed:
            if action == "RECEIVED":
                prompt = (f"Check your own Venmo activity. Did you receive ${row.price:.2f} from this buyer? Match a new payment to this meetup number. "
                          "Ignore screenshots, requests and pending payments. Test only. Never send money.")
            elif action == "DONE":
                buyer = (user.id == row.owner_id) == (row.listing_type == "buyer")
                prompt = "Confirm only if you got in." if buyer else "Confirm only if you swiped them in."
                if row.price:
                    prompt = ("Confirm only if you got in and paid." if buyer else
                              "Confirm only if they got in and you received payment.")
                    prompt += f" ${row.price:.2f} via {row.payment}. Test only. Never send money."
            else:
                prompt = ("Share your " + ("university email" if action == "SHARE EMAIL" else "phone number") +
                          " with this match? They may keep a copy. HIDE stops future sharing.")
            when = f"#{row.id} {row.hall}, {row.local():%m/%d %I:%M %p} ET."
            return self.challenge(slot, now, when + " " + prompt, action, row, user)
        payload = {}
        if action == "ACCEPT":
            verb = "accept"
        elif action.startswith("SHARE "):
            mine = self.choices(row, user)
            payload = dict(revision=mine["revision"],
                           email=action == "SHARE EMAIL" or mine["email"],
                           phone=action == "SHARE PHONE" or mine["phone"])
            verb = "share"
        elif action in ("PROBLEM", "NOSHOW"):
            verb = "report"
            payload = dict(reason="no_show" if action == "NOSHOW" else "no_exchange")
        else:
            verb = {"PASS": "pass", "LEAVE": "cancel", "HERE": "arrive", "HIDE": "hide",
                    "RECEIVED": "received", "DONE": "complete"}[action]
        result = perform(row.id, verb, payload)
        if isinstance(result, tuple) or not result.get_json().get("success"):
            return answer("No change saved. Send STATUS for the current options.")
        result = self.status(user, channel, now, [row])
        if action == "HIDE":
            return acknowledge(result, "Sharing stopped for this meetup. Previous copies may remain.")
        if action == "RECEIVED":
            return acknowledge(result, "You reported receiving payment. Both students still need to confirm the swipe.")
        if action.startswith("SHARE "):
            detail = "email" if action == "SHARE EMAIL" else "phone number"
            return acknowledge(result, f"You shared your {detail} for this meetup.")
        return result

    def status(self, user, channel, now, rows, page=1):
        if not rows:
            return answer("No active meetups. Reply STOP to turn off updates.", ["STOP"])
        if len(rows) == 1:
            row = rows[0]
            msg, = messages_for([row], user.id, now)
            view = self.decorate(row, user, now, msg)
            return dict(answer(view[channel], view["commands"].get(channel, [])), meeting_id=row.id)
        parts, options = [], []
        for row in rows:
            nonce, actions = self.menu(row, user, channel, now)
            if nonce:
                buyer = (user.id == row.owner_id) == (row.listing_type == "buyer")
                role = "Buyer" if buyer else "Seller"
                terms = f"{role} ${row.price:.2f}" if row.price else ("Get free swipe" if buyer else "Give free swipe")
                state = status_label(row, user, now, actions)
                parts.append(f"#{row.id} {row.hall} {row.local():%m/%d %I:%M %p} ET "
                             f"- {terms} - {state} - STATUS {nonce}")
                options.append("STATUS " + nonce)
        start = (page - 1) * 6
        lines, commands = parts[start:start+6], options[start:start+6]
        if not lines:
            return answer("No more active meetups. Send STATUS to refresh.", ["STATUS"])
        if len(parts) > start + 6:
            commands.append(f"STATUS {page + 1}")
            lines.append("More meetups with " + commands[-1])
        return answer("Choose a meetup. " + " / ".join(lines), commands)
