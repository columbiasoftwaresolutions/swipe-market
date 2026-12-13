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


def _reply_drafts(inbox, message):
    """Only prepare a draft in the student's mail app. Opening it does nothing."""
    actions = []
    for command in message.get("commands", {}).get("email", []):
        if not isinstance(command, str) or not re.fullmatch(r"[A-Z0-9. ]{1,80}", command):
            continue
        link = "mailto:" + quote(inbox, safe="@") + "?subject=Swipe%20Market&body=" + quote(command)
        actions.append(f'<a href="{escape(link)}">{escape(command)}</a>')
    options = ("<p>Choose a reply, then send the draft from your own university address.</p><p>"
               + "<br>".join(actions) + "</p>") if actions else ""
    return options + "<p>Or reply with one command on its own line. Reply STOP to turn off email updates.</p>"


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
            mime = create_message("trades@swipemarketcu.com", address,
                                  "Swipe Market " + message["subject"], body, reply_to=self.reply_to)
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
