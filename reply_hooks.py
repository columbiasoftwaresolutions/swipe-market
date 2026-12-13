"""Signed ingress for an isolated, single-worker rehearsal. No contact lookup from profile fields."""
import base64
import hashlib
import hmac
import json
import re
import time
from threading import Lock

from flask import Response, request

from staging_transport import EMAIL, LABEL, PHONE


SMS_PATH = "/hooks/meetups/sms"
EMAIL_PATH = "/hooks/meetups/email"
STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "OPTOUT", "CANCEL", "END", "REVOKE", "QUIT"}


def _signed(value, secret, data, digest):
    expected = base64.b64encode(hmac.digest(secret.encode(), data, digest))
    return hmac.compare_digest(value.encode(), expected)


def _command(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9 .]{1,80}", value):
        return value.strip().upper()
    return ""


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def register_hooks(app, env, transport, receive):
    """Only the private staging entry point calls this. The sender still needs a valid action code."""
    channels = frozenset(c for c in ("sms", "email") if env.get(f"STAGING_{c.upper()}_REPLIES") == "1")
    if not channels:
        return channels

    def active():
        return all(app.config.get(k) is True for k in ("STAGING", "STAGING_DELIVERY", "MEETUPS_ENABLED"))

    origin = env.get("STAGING_REPLY_ORIGIN", "")
    mode = env.get("STAGING_DELIVERY")
    token = env.get("STAGING_TWILIO_AUTH_TOKEN", "")
    account = env.get("STAGING_TWILIO_ACCOUNT_SID", "")
    phone = env.get("STAGING_SMS_FROM", "")
    secret = env.get("STAGING_REPLY_SECRET", "")
    inbox = env.get("STAGING_REPLY_EMAIL", "").lower()
    if not (active() and transport and re.fullmatch(rf"https://{LABEL}(?:[.]{LABEL})+", origin)
            and all(mode in (channel, "both") for channel in channels)):
        raise RuntimeError("Invalid test reply configuration.")
    if "sms" in channels and not (re.fullmatch(r"[!-~]{32,128}", token)
                                  and re.fullmatch(r"AC[0-9a-fA-F]{32}", account)
                                  and re.fullmatch(PHONE, phone)):
        raise RuntimeError("Invalid test SMS reply configuration.")
    if "email" in channels and not (re.fullmatch(r"[!-~]{32,256}", secret)
                                    and re.fullmatch(EMAIL, inbox)
                                    and not re.fullmatch(r"trades(?:[+].*)?@swipemarketcu[.]com", inbox)
                                    and inbox not in app.config["STAGING_TESTERS"]):
        raise RuntimeError("Use a dedicated test reply mailbox and signing key.")

    # Provider IDs last as long as the corresponding in-memory accounts and
    # action codes. Twilio's standard form callback has no signed timestamp.
    seen = set()
    lock = Lock()

    def process(channel, event_id, address, command):
        if not command or not address or address not in app.config["STAGING_TESTERS"]:
            return
        if not (transport.available(address) or {}).get(channel + "_available"):
            return
        with lock:
            event = (channel, event_id)
            if event in seen:
                return
            seen.add(event)
        # Do not let an exception include message data in an HTTP error or
        # trigger a second attempt after an uncertain reservation outcome.
        try:
            receive(address, channel, command)
        except Exception:
            app.logger.warning("Test reply processing failed")

    def valid_request(kind, limit):
        return (active() and not request.query_string and request.mimetype == kind
                and 0 < (request.content_length or 0) <= limit)

    if "sms" in channels:
        @app.post(SMS_PATH)
        def meetup_sms_hook():
            if not valid_request("application/x-www-form-urlencoded", 16384):
                return "", 403
            fields = request.form
            if any(len(fields.getlist(k)) != 1 or not re.fullmatch("[a-zA-Z0-9_]+", k) for k in fields):
                return "", 403
            # Sign *all* form fields using the configured public URL, never
            # request.host / forwarding headers under the caller's control.
            data = origin + SMS_PATH + "".join(k + fields[k] for k in sorted(fields))
            if not _signed(request.headers.get("X-Twilio-Signature", ""), token, data.encode(), hashlib.sha1):
                return "", 403
            sid = fields.get("MessageSid", "")
            number = fields.get("From", "")
            opt = fields.get("OptOutType")
            command = _command(fields.get("Body"))
            if opt == "STOP" or command in STOP_WORDS:
                command = "STOP"
            elif opt == "START" or command in ("START", "UNSTOP"):
                command = "START"
            elif opt is not None:
                command = ""  # Twilio has already handled HELP.
            if (fields.get("AccountSid") == account and fields.get("To") == phone
                    and re.fullmatch(r"SM[0-9a-fA-F]{32}", sid) and re.fullmatch(PHONE, number)
                    and fields.get("SmsStatus", "received") == "received"
                    and fields.get("NumMedia", "0") == "0" and "Forwarded" not in fields):
                process("sms", sid, transport.address_for_phone(number), command)
            return Response("<Response/>", mimetype="application/xml")

    if "email" in channels:
        @app.post(EMAIL_PATH)
        def meetup_email_hook():
            if not valid_request("application/json", 2048):
                return "", 403
            raw = request.get_data()
            data = (origin + EMAIL_PATH + "\n").encode() + raw
            if not _signed(request.headers.get("X-Swipe-Signature", ""), secret, data, hashlib.sha256):
                return "", 403
            try:
                item = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            except (ValueError, RecursionError):
                return "", 400
            if not isinstance(item, dict) or set(item) != {"id", "received", "to", "sender", "command"}:
                return "", 400
            # The dedicated relay validates Gmail's authenticated envelope
            # before signing. Only its receipt time is trusted, never Date.
            if (item["to"] == inbox and type(item["received"]) is int
                    and -30 <= time.time() - item["received"] <= 300
                    and isinstance(item["id"], str) and re.fullmatch(r"[a-f0-9]{8,64}", item["id"])
                    and isinstance(item["sender"], str) and re.fullmatch(EMAIL, item["sender"])):
                process("email", item["id"], item["sender"].lower(), _command(item["command"]))
            return "", 204

    return channels
