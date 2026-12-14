"""Optional outbound notifications for individually opted-in staging testers.

The operator must verify each phone's owner before adding it to the map.
The caller checks consent and rate limits. Only this map supplies destinations.
"""
import json
import re
from html import escape
from urllib.parse import quote

import requests

from gmail import create_message, get_gmail_service, send_message_raw


PHONE = r"\+[1-9][0-9]{7,14}"
LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
EMAIL = rf"[a-zA-Z0-9_+-]+(?:\.[a-zA-Z0-9_+-]+)*@{LABEL}(?:\.{LABEL})+"
SMS = {
    "STAGING_TWILIO_ACCOUNT_SID": r"AC[0-9A-Fa-f]{32}",
    "STAGING_TWILIO_KEY_SID": r"SK[0-9A-Fa-f]{32}",
    "STAGING_TWILIO_KEY_SECRET": r"[!-~]{16,128}",
    "STAGING_SMS_FROM": PHONE,
}
GMAIL = {
    "STAGING_GMAIL_CLIENT_ID": r"[a-z0-9-]+[.]apps[.]googleusercontent[.]com",
    "STAGING_GMAIL_CLIENT_SECRET": r"[!-~]{16,512}",
    "STAGING_GMAIL_REFRESH_TOKEN": r"[!-~]{16,2048}",
}


def _recipient_map(pairs):
    # Reject duplicate JSON keys, including case variants, before dict conversion.
    recipients = {}
    for address, phone in pairs:
        address = address.lower()
        if (address in recipients or not re.fullmatch(EMAIL, address)
                or (phone is not None and (not isinstance(phone, str) or not re.fullmatch(PHONE, phone)))):
            raise ValueError
        recipients[address] = phone
    return recipients


def configured_transport(env, testers):
    mode = env.get("STAGING_DELIVERY")
    if mode not in ("sms", "email", "both"):
        return None
    try:
        required = {}
        if mode in ("sms", "both"):
            required.update(SMS)
        if mode in ("email", "both"):
            required.update(GMAIL)
        settings = {key: env[key] for key in required}
        if any(not re.fullmatch(pattern, settings[key]) for key, pattern in required.items()):
            raise ValueError
        recipients = json.loads(env["STAGING_DELIVERY_RECIPIENTS"], object_pairs_hook=_recipient_map)
        if not isinstance(recipients, dict) or not recipients:
            raise ValueError
        allowed = {email.lower() for email in testers}
        phones = [n for n in recipients.values() if n is not None]
        if (not recipients.keys() <= allowed or len(phones) != len(set(phones))
                or (mode == "sms" and len(phones) != len(recipients))
                or settings.get("STAGING_SMS_FROM") in phones):
            raise ValueError
    except (KeyError, ValueError, TypeError, RecursionError):
        raise RuntimeError("Invalid staging delivery settings or tester directory.") from None
    return _Transport(settings, recipients)


def _preview(text):
    return (isinstance(text, str) and text.startswith("[Test] ") and text.isprintable()
            and 7 < len(text) <= 720)


# Only offer commands issued by the meetup reply service. Aliases such as
# CANCEL can stop email updates and must never label a reservation action.
_GLOBAL_ACTIONS = {
    "START": "Request email updates", "STOP": "Turn off email updates",
    "STATUS": "View my meetups", "HELP": "Get help", "HIDE ALL": "Stop sharing with everyone",
}
_MEETUP_ACTIONS = {
    "ACCEPT": "Accept meetup", "PASS": "Pass on request", "LEAVE": "Cancel meetup",
    "HERE": "Check in", "DONE": "Review swipe completion", "CONFIRM": "Confirm",
    "RECEIVED": "Check Venmo receipt",
    "YES": "Turn on email updates", "PROBLEM": "Report a problem", "NOSHOW": "Report a no-show",
    "SHARE EMAIL": "Review sharing my email", "SHARE PHONE": "Review sharing my phone",
    "HIDE": "Stop sharing with this match",
}
_CODE = r"[A-HJ-NP-Z2-9]{8}"


def _action_label(command, text, index):
    if not isinstance(command, str) or len(command) > 80:
        return None
    if command in _GLOBAL_ACTIONS:
        return _GLOBAL_ACTIONS[command]
    verb, _, token = command.rpartition(" ")
    if verb == "STATUS" and re.fullmatch(r"[1-9][0-9]{0,4}", token):
        return f"View page {token}"
    if not re.fullmatch(_CODE, token):
        return None
    if verb == "STATUS":
        # Use only a numeric reference from the same menu row as the code.
        row = re.search(rf"#([1-9][0-9]{{0,9}}) [^#]*? - STATUS {token}\b", text)
        return f"View meetup #{row[1]}" if row else f"View option {index}"
    if verb == "LEAVE" and "Request sent." in text:
        return "Withdraw request"
    if verb == "CONFIRM":
        if "Check your own Venmo activity" in text:
            return "Confirm receipt"
        if "Share your " in text:
            return "Confirm sharing"
        if "Confirm only if " in text:
            return "Confirm swipe"
    return _MEETUP_ACTIONS.get(verb)


def _reply_drafts(inbox, message):
    """Only prepare a draft in the student's mail app. Opening it does nothing."""
    actions = []
    commands = message.get("commands")
    choices = commands.get("email") if isinstance(commands, dict) else None
    for command in choices if isinstance(choices, (list, tuple)) else ():
        label = _action_label(command, message["email"], len(actions) + 1)
        if not label:
            continue
        link = "mailto:" + quote(inbox, safe="@") + "?subject=Swipe%20Market&body=" + quote(command)
        actions.append(
            '<p style="margin:12px 0">'
            f'<a href="{escape(link)}" style="display:inline-block;padding:10px 14px;'
            'border:1px solid #175d53;border-radius:6px;color:#124a42;background:#eff8f5;'
            f'text-decoration:none;font-weight:bold">{escape(label)}</a> '
            f'<code style="white-space:nowrap">{escape(command)}</code></p>'
        )
    intro = ("<p>Choose an action to open a draft. Send it from your university email to finish. "
             "You can also reply with just the command beside the button. Remove your email signature.</p>"
             if actions else "")
    return intro + "".join(actions) + "<p>Reply STOP to turn off email updates.</p>"


class _Transport:
    def __init__(self, settings, recipients):
        self._settings = settings
        self._recipients = recipients
        self.reply_to = None

    def phone_for(self, address):
        return self._recipients.get(address.lower()) if self.phone_suffix(address) else None

    def address_for_phone(self, number):
        return next((a for a, n in self._recipients.items() if n and n == number), None)

    def available(self, address):
        if not isinstance(address, str) or address.lower() not in self._recipients:
            return None
        return dict(sms_available=bool(self.phone_suffix(address)),
                    email_available="STAGING_GMAIL_REFRESH_TOKEN" in self._settings)

    def phone_suffix(self, address):
        if "STAGING_SMS_FROM" not in self._settings:
            return None
        phone = self._recipients.get(address.lower()) if isinstance(address, str) else None
        return phone[-4:] if phone else None

    def send(self, address, channel, message):
        """Return True only on provider acceptance. Never retry ambiguous failures."""
        allowed = self.available(address)
        if (not allowed or channel not in ("sms", "email") or not allowed[channel + "_available"]
                or not isinstance(message, dict) or not _preview(message.get(channel))):
            return False
        address = address.lower()
        cfg = self._settings
        if channel == "sms":
            sid = cfg["STAGING_TWILIO_ACCOUNT_SID"]
            url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
            accepted = 201
            options = {
                "auth": (cfg["STAGING_TWILIO_KEY_SID"], cfg["STAGING_TWILIO_KEY_SECRET"]),
                "data": {
                    "From": cfg["STAGING_SMS_FROM"], "To": self._recipients[address],
                    "Body": f"Swipe Market {message['sms']} Reply STOP to unsubscribe.",
                },
            }
        else:
            if not _preview(message.get("subject")):
                return False
            # The same Gmail send-only path as introductions. Never fall
            # back to production environment credentials in this process.
            body = ("<p>" + escape(message["email"]) + "</p>" +
                    (_reply_drafts(self.reply_to, message) if self.reply_to
                     else "<p>Turn off test email updates in My meetups.</p>"))
            # The reply relay accepts up to 100 characters after "[Test] ".
            title = message["subject"].removeprefix("[Test] ")
            meeting_id = message.get("meeting_id")
            if type(meeting_id) is int and 0 < meeting_id <= 2147483647:
                title = f"#{meeting_id} {title}"
            mime = create_message("trades@swipemarketcu.com", address,
                                  "Swipe Market [Test] " + title[:100], body, reply_to=self.reply_to)
            try:
                service = get_gmail_service(
                    client_id=cfg["STAGING_GMAIL_CLIENT_ID"],
                    client_secret=cfg["STAGING_GMAIL_CLIENT_SECRET"],
                    refresh_token=cfg["STAGING_GMAIL_REFRESH_TOKEN"],
                )
                return bool(send_message_raw(service, mime).get("id"))
            except Exception:
                # Provider responses can contain private headers and addresses.
                return False
        try:
            # A fresh default adapter has no retries. Ignore proxy and netrc
            # settings, do not follow redirects and discard provider bodies.
            with requests.Session() as session:
                session.trust_env = False
                response = session.post(url, allow_redirects=False, timeout=(2, 3), stream=True, **options)
                try:
                    return response.status_code == accepted
                finally:
                    response.close()
        except requests.RequestException:
            return False
