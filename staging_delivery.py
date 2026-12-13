"""Single-process staging notification preferences. Empty on every restart."""
from collections import defaultdict, deque
from datetime import timedelta

from demo_messages import messages_for


class Delivery:
    # Keep test spend bounded even if someone repeatedly proposes and cancels.
    MAX_PER_HOUR = 20

    def __init__(self, transport, executor=None):
        self.transport = transport
        self.executor = executor
        self.latest = {}
        self.subscriptions = {}
        self.attempted = set()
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
        self.subscriptions[address] = {k: previous.get(k, now) for k in choices if choices[k]}
        return self.preferences(address)

    def pending(self, row, user, now, describe, deadline=None):
        """Build from server state only. Never accept a destination or text from a request."""
        address = user.email.lower()
        channels = self.subscriptions.get(address)
        if not channels or not self.preferences(address):
            return
        if deadline is not None:
            if not deadline <= now < deadline + timedelta(hours=1) or row.status != "accepted" or not row.price:
                return
            if describe(row, now)["reason"] not in ("no_show", "unconfirmed"):
                return
        message, = messages_for([row], user.id, now, describe)
        for channel, since in channels.items():
            if deadline is not None and since >= deadline:
                continue
            key = (address, channel, message["id"])
            if key not in self.attempted:
                yield key, message

    def send(self, row, user, now, describe, deadline=None):
        for key, message in self.pending(row, user, now, describe, deadline):
            address, channel, _ = key
            # Mark before I/O. A timeout can still mean the provider accepted it.
            self.attempted.add(key)
            window = self.recent[address, channel]
            while window and window[0] <= now - timedelta(hours=1):
                window.popleft()
            if len(window) >= self.MAX_PER_HOUR:
                continue
            window.append(now)
            # Never pass database objects, the session or the request to a
            # worker. Recheck consent and superseded messages before dispatch.
            slot = (row.id, address, channel)
            self.latest[slot] = key
            args = slot, key, message, self.subscriptions[address]
            if self.executor:
                self.executor.submit(self._dispatch, *args)
            else:
                self._dispatch(*args)

    def cancel_for(self, row):
        for user in (row.owner, row.requester):
            for channel in ("email", "sms"):
                self.latest.pop((row.id, user.email.lower(), channel), None)

    def _dispatch(self, slot, key, message, consent):
        address, channel, _ = key
        if (self.subscriptions.get(address) is consent and channel in consent
                and self.latest.get(slot) == key):
            self.transport.send(address, channel, message)
