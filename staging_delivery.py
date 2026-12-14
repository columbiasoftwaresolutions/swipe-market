"""Single-process staging notification preferences. Empty on every restart."""
from collections import defaultdict, deque
from datetime import timedelta

from demo_messages import messages_for

OPENING_WINDOW = timedelta(minutes=5)
DEADLINE_WINDOW = timedelta(hours=1)


class Delivery:
    # Keep test spend bounded even if someone repeatedly proposes and cancels.
    MAX_PER_HOUR = 20

    def __init__(self, transport, executor=None):
        self.transport = transport
        self.executor = executor
        self.latest = {}
        self.decorate = None
        self.versions = defaultdict(int)
        self.subscriptions = {}
        self.attempted = set()
        self.openings = set()
        self.recent = defaultdict(deque)

    def preferences(self, address):
        available = self.transport.available(address)
        if not available:
            return None
        channels = self.subscriptions.get(address, {})
        return dict(**available, phone_suffix=self.transport.phone_suffix(address),
                    sms="sms" in channels, email="email" in channels)

    def update(self, address, choices, now):
        available = self.preferences(address)
        if (not available or set(choices) != {"sms", "email"}
                or not all(type(v) is bool for v in choices.values())
                or any(v and not available[k + "_available"] for k, v in choices.items())):
            return None
        previous = self.subscriptions.get(address, {})
        for channel, selected in choices.items():
            if (channel in previous) != selected:
                self.versions[address, channel] += 1
        self.subscriptions[address] = {k: previous.get(k, now) for k in choices if choices[k]}
        return self.preferences(address)

    def pending(self, row, user, now, deadline=None, opening=None):
        """Build from server state only. Never accept a destination or text from a request."""
        address = user.email.lower()
        channels = self.subscriptions.get(address)
        if not channels or not self.preferences(address):
            return
        if deadline is not None:
            if not deadline <= now < deadline + DEADLINE_WINDOW or row.status != "accepted" or not row.price:
                return
            if row.flagged or (row.owner_completed and row.requester_completed):
                return
        message, = messages_for([row], user.id, now)
        if opening is not None:
            message["id"] = f"{row.id}-check-in-open"
            for field in ("subject", "sms", "email"):
                message[field] = message[field].replace("Meetup accepted", "Check-in is open", 1)
        if self.decorate:
            message = self.decorate(row, user, now, message)
        for channel, since in channels.items():
            boundary = deadline if deadline is not None else opening
            if boundary is not None and since >= boundary:
                continue
            key = (address, channel, message["id"])
            if key not in self.attempted:
                yield key, message

    def open_checkin(self, row, now):
        from meetups import EARLY
        opening = row.at_utc - EARLY
        if row.id not in self.openings or now < opening:
            return
        self.openings.discard(row.id)
        if (now >= opening + OPENING_WINDOW or row.status != "accepted"
                or not row.price or row.flagged or row.owner_arrived or row.requester_arrived):
            return
        for user in (row.owner, row.requester):
            self.send(row, user, now, opening=opening)

    def send(self, row, user, now, deadline=None, exclude=None, *, opening=None):
        from meetups import EARLY
        # Only remind students whose reservation predates the check-in window.
        # Acceptances during the window already include the current commands.
        if row.status == "accepted" and row.price and not row.flagged and now < row.at_utc - EARLY:
            self.openings.add(row.id)
        else:
            self.openings.discard(row.id)
        # A late clock tick and a busy worker share the same reminder window.
        cutoff = None
        if opening is not None:
            cutoff = opening + OPENING_WINDOW
        elif deadline is not None:
            cutoff = deadline + DEADLINE_WINDOW
        for key, message in self.pending(row, user, now, deadline, opening):
            address, channel, _ = key
            if (address, channel) == exclude:
                continue
            # Mark before I/O. A timeout can still mean the provider accepted it.
            self.attempted.add(key)
            self.queue(row, key, message, now, cutoff=cutoff)

    def queue(self, row, key, message, now, *, cutoff=None):
        from meetups import GRACE
        # Never let a backed-up worker send an expired invitation or reveal a
        # contact after the exchange closes. Keep late deadline notices intact.
        expires = now + timedelta(minutes=5)
        if cutoff is not None:
            expires = min(expires, cutoff)
        if row and row.status in ("accepted", "pending"):
            last = row.at_utc + (GRACE if row.status == "accepted" else timedelta())
            if now <= last:
                expires = min(expires, last + timedelta(minutes=1))
        address, channel, _ = key
        # Supersede a queued message even if the replacement is rate limited.
        slot = (row.id if row else None, address, channel)
        self.latest.pop(slot, None)
        window = self.recent[address, channel]
        while window and window[0] <= now - timedelta(hours=1):
            window.popleft()
        if len(window) >= self.MAX_PER_HOUR:
            return
        window.append(now)
        # Worker threads receive no database objects, session or request.
        self.latest[slot] = key
        args = slot, key, message, self.versions[address, channel], expires
        if self.executor:
            self.executor.submit(self._dispatch, *args)
        else:
            self._dispatch(*args)

    def respond(self, address, channel, reply, now, row=None, enrollment=False, commands=()):
        from secrets import token_hex
        if not enrollment and channel not in self.subscriptions.get(address, {}):
            return
        kind = "invite" if enrollment else "reply"
        key = (address, channel, kind + "-" + token_hex(8))
        text = reply if reply.startswith("[Test] ") else "[Test] " + reply
        message = {"subject": "[Test] Meetup update", channel: text, "commands": {channel: commands}}
        if row:
            message["meeting_id"] = row.id
        self.queue(row, key, message, now)

    def cancel_for(self, row, *, keep_opening=False):
        if not keep_opening:
            self.openings.discard(row.id)
        for user in (row.owner, row.requester):
            for channel in ("email", "sms"):
                self.latest.pop((row.id, user.email.lower(), channel), None)

    def _dispatch(self, slot, key, message, version, expires):
        from meetups import utc_minute
        address, channel, _ = key
        if (utc_minute() < expires and self.versions[address, channel] == version and self.latest.get(slot) == key
                and (key[2].startswith("invite-") or channel in self.subscriptions.get(address, {}))):
            self.transport.send(address, channel, message)
