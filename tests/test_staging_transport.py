"""Intercept provider calls. No real credentials, contacts or sends."""
import base64
import json
import os
import re
import unittest
from email import message_from_bytes, policy
from html import unescape
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

with patch.dict(os.environ, GOOGLE_CLIENT_ID="disabled", GOOGLE_CLIENT_SECRET="disabled",
                GMAIL_REFRESH_TOKEN="disabled"):
    from staging_transport import configured_transport


STUDENT = "tester@columbia.edu"
SECOND = "other@barnard.edu"
TESTERS = {STUDENT, SECOND, "excluded@columbia.edu"}
NUMBER = "+12025550123"
SMS = {
    "STAGING_SMS_FROM": "+12025550125",
    "STAGING_TWILIO_ACCOUNT_SID": "AC" + "a" * 32,
    "STAGING_TWILIO_KEY_SID": "SK" + "b" * 32,
    "STAGING_TWILIO_KEY_SECRET": "x" * 32,
}
GMAIL = {
    "STAGING_GMAIL_CLIENT_ID": "mock-test.apps.googleusercontent.com",
    "STAGING_GMAIL_CLIENT_SECRET": "fake-secret-value-for-test",
    "STAGING_GMAIL_REFRESH_TOKEN": "fake-refresh-token-for-test",
}
ENV = {
    "STAGING_DELIVERY": "both",
    "STAGING_DELIVERY_RECIPIENTS": json.dumps({STUDENT: NUMBER, SECOND: None}),
    **SMS, **GMAIL,
}
MSG = {"subject": "[Test] Meetup accepted", "sms": "[Test] $7.05 in person.",
       "email": "[Test] Meetup accepted. This is a simulation.", "id": "1-meetup-accepted"}


class StagingTransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Network")))
        self.enterContext(patch("requests.adapters.HTTPAdapter.send", side_effect=AssertionError("Network")))
        self.send = self.enterContext(patch("requests.Session.send", autospec=True))
        self.gmail = self.enterContext(patch("staging_transport.get_gmail_service", return_value=Mock()))
        self.outbox = self.gmail.return_value.users.return_value.messages.return_value.send
        self.outbox.return_value.execute.return_value = {"id": "fake-id"}
        self.transport = configured_transport(ENV, TESTERS)

    def test_disabled_unless_explicit_mode(self):
        self.assertIsNone(configured_transport({}, TESTERS))
        for flag in (None, True, 1, "1", "true", "email ", "0", "invalid"):
            self.assertIsNone(configured_transport(dict(ENV, STAGING_DELIVERY=flag), TESTERS))
        self.send.assert_not_called()
        self.gmail.assert_not_called()

    def test_invalid_config_fails_closed_and_redacts_errors(self):
        invalid = {
            "STAGING_SMS_FROM": [NUMBER, "+0012025550123", "202-555-0123"],
            "STAGING_TWILIO_ACCOUNT_SID": ["AC../../other"],
            "STAGING_TWILIO_KEY_SID": ["AC" + "3" * 32],
            "STAGING_TWILIO_KEY_SECRET": ["wrong\nsecret-value"],
            "STAGING_GMAIL_CLIENT_ID": ["fake.apps.googleusercontent.com.invalid", "not-an-id"],
            "STAGING_GMAIL_CLIENT_SECRET": ["short", "fake-secret-value\ninvalid"],
            "STAGING_GMAIL_REFRESH_TOKEN": ["short", "fake-refresh-token\ninvalid"],
            "STAGING_DELIVERY_RECIPIENTS": [
                "invalid JSON", "null", "[]", "{}", json.dumps({STUDENT: NUMBER, SECOND: NUMBER}),
                json.dumps({STUDENT: NUMBER, "third@columbia.edu": None}),
                json.dumps({STUDENT: NUMBER, STUDENT.upper(): None}),
                '{"tester@columbia.edu":"+12025550123","tester@columbia.edu":"+12025550128"}',
                *(json.dumps({STUDENT: n}) for n in (123, "+12025550123 ", "+1234567890123456",
                                                     "+١٢٠٢٥٥٥٠١٢٣", "202-555-0123")),
            ],
        }
        for key, options in invalid.items():
            for value in options + ["", None]:
                with self.subTest(key=key):
                    env = dict(ENV)
                    if value is None:
                        env.pop(key)
                    else:
                        env[key] = value
                    with self.assertRaises(RuntimeError) as error:
                        configured_transport(env, TESTERS)
                    for secret in (STUDENT, NUMBER, "fake-secret", "fake-refresh", SMS["STAGING_TWILIO_KEY_SECRET"]):
                        self.assertNotIn(secret, str(error.exception))
        self.send.assert_not_called()
        self.gmail.assert_not_called()

    def test_email_only_requires_no_sms_secrets_or_number(self):
        transport = configured_transport(dict(GMAIL, STAGING_DELIVERY="email",
            STAGING_DELIVERY_RECIPIENTS=json.dumps({STUDENT: None, SECOND: None})), TESTERS)
        self.assertEqual(transport.available(STUDENT), {"sms_available": False, "email_available": True})
        self.assertIsNone(transport.phone_suffix(STUDENT))
        self.assertFalse(transport.send(STUDENT, "sms", dict(MSG, phone=NUMBER)))
        self.assertTrue(transport.send(STUDENT, "email", MSG))
        self.outbox.assert_called_once()
        self.send.assert_not_called()

    def test_sms_only_requires_preconfigured_phone_and_no_gmail(self):
        for numbers in ({STUDENT: None}, {STUDENT: NUMBER, SECOND: None}):
            with self.assertRaises(RuntimeError):
                configured_transport(dict(SMS, STAGING_DELIVERY="sms",
                    STAGING_DELIVERY_RECIPIENTS=json.dumps(numbers)), TESTERS)
        transport = configured_transport(dict(SMS, STAGING_DELIVERY="sms",
            STAGING_DELIVERY_RECIPIENTS=json.dumps({STUDENT: NUMBER})), TESTERS)
        self.assertEqual(transport.available(STUDENT), {"sms_available": True, "email_available": False})
        self.assertFalse(transport.send(STUDENT, "email", MSG))
        self.send.return_value = Mock(status_code=201)
        self.assertTrue(transport.send(STUDENT, "sms", MSG))
        self.send.assert_called_once()
        self.gmail.assert_not_called()

    def test_reject_unknown_recipients_channels_and_unmarked_messages(self):
        self.assertEqual(self.transport.available(STUDENT.upper()), {"sms_available": True, "email_available": True})
        self.assertEqual(self.transport.phone_suffix(STUDENT.upper()), "0123")
        self.assertEqual(self.transport.available(SECOND), {"sms_available": False, "email_available": True})
        self.assertIsNone(self.transport.phone_suffix(SECOND))
        self.assertFalse(self.transport.send(SECOND, "sms", dict(MSG, phone=NUMBER)))
        for address in ("outside@example.org", "excluded@columbia.edu", STUDENT + " ", None, []):
            self.assertIsNone(self.transport.available(address))
            self.assertIsNone(self.transport.phone_suffix(address))
            for channel in ("sms", "email"):
                self.assertFalse(self.transport.send(address, channel, MSG))
        for channel in ("push", "EMAIL", [], None):
            self.assertFalse(self.transport.send(STUDENT, channel, MSG))
        for channel in ("sms", "email"):
            for msg in (None, {}, {channel: "unmarked"}, {**MSG, channel: "[Test] x\nnew line"}):
                self.assertFalse(self.transport.send(STUDENT, channel, msg))
        self.assertFalse(self.transport.send(STUDENT, "email", dict(MSG, subject="[Test] x\r\nBcc: y")))
        self.send.assert_not_called()
        self.gmail.assert_not_called()

    def test_twilio_request(self):
        self.send.return_value = Mock(status_code=201)
        self.assertTrue(self.transport.send(STUDENT.upper(), "sms", dict(MSG, to=SECOND, phone="other")))
        self.send.assert_called_once()
        self.gmail.assert_not_called()
        session, request = self.send.call_args.args
        self.assertFalse(session.trust_env)
        self.assertEqual(session.get_adapter(request.url).max_retries.total, 0)
        self.assertFalse(self.send.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.send.call_args.kwargs["timeout"], (2, 3))
        self.assertTrue(self.send.call_args.kwargs["verify"])
        self.assertEqual(request.method, "POST")
        self.send.return_value.close.assert_called_once()
        self.assertEqual(request.url, "https://api.twilio.com/2010-04-01/Accounts/"
                         + ENV["STAGING_TWILIO_ACCOUNT_SID"] + "/Messages.json")
        key = ENV["STAGING_TWILIO_KEY_SID"] + ":" + ENV["STAGING_TWILIO_KEY_SECRET"]
        self.assertEqual(request.headers["Authorization"], "Basic " + base64.b64encode(key.encode()).decode())
        self.assertEqual(parse_qs(request.body), {
            "To": [NUMBER], "From": [ENV["STAGING_SMS_FROM"]],
            "Body": ["Swipe Market " + MSG["sms"] + " Reply STOP to unsubscribe."],
        })

    def test_gmail_uses_staging_credentials_and_private_html(self):
        msg = dict(MSG, to=STUDENT, phone=NUMBER, email="[Test] <b>Simulation</b> & meetup details.")
        self.assertTrue(self.transport.send(SECOND.upper(), "email", msg))
        self.gmail.assert_called_once_with(client_id=GMAIL["STAGING_GMAIL_CLIENT_ID"],
                                           client_secret=GMAIL["STAGING_GMAIL_CLIENT_SECRET"],
                                           refresh_token=GMAIL["STAGING_GMAIL_REFRESH_TOKEN"])
        self.send.assert_not_called()
        self.outbox.assert_called_once()
        self.outbox.return_value.execute.assert_called_once()
        self.assertEqual(self.outbox.call_args.kwargs["userId"], "me")
        raw = self.outbox.call_args.kwargs["body"]["raw"]
        mail = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
        self.assertEqual(mail["From"], "trades@swipemarketcu.com")
        self.assertEqual(mail.get_all("To"), [SECOND])
        self.assertNotIn("Cc", mail)
        self.assertNotIn("Bcc", mail)
        self.assertIn(MSG["subject"], mail["Subject"])
        self.assertEqual(mail.get_content_type(), "text/html")
        body = mail.get_content()
        self.assertIn("&lt;b&gt;Simulation&lt;/b&gt; &amp; meetup details.", body)
        self.assertNotIn("<b>Simulation", body)
        self.assertIn("My meetups", body)
        self.assertNotIn(NUMBER, body)
        self.assertNotIn(STUDENT, body)

    def test_reply_drafts_target_only_the_dedicated_inbox(self):
        self.transport.reply_to = "replies+test@example.org"
        message = dict(MSG, commands={"email": ["SHARE EMAIL AG342SET", "HERE FAKE\nCc: other@example.org"],
                                      "sms": ["HERE 3456JHHJ"]})
        self.assertTrue(self.transport.send(STUDENT, "email", message))
        raw = self.outbox.call_args.kwargs["body"]["raw"]
        mail = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
        self.assertEqual(mail["Reply-To"], self.transport.reply_to)
        self.assertEqual(mail["To"], STUDENT)
        html = mail.get_content()
        self.assertIn("mailto:replies%2Btest@example.org?subject=Swipe%20Market&amp;body=SHARE%20EMAIL%20AG342SET", html)
        self.assertIn(">Review sharing my email</a>", html)
        self.assertIn(">SHARE EMAIL AG342SET</code>", html)
        self.assertNotIn("3456JHHJ", html)
        self.assertNotIn("other@example.org", html)
        self.assertNotIn("https:", html)

    def draft_mail(self, commands, **changes):
        self.transport.reply_to = "replies+test@example.org"
        message = {**MSG, "commands": {"email": commands}, **changes}
        self.assertTrue(self.transport.send(STUDENT, "email", message))
        raw = self.outbox.call_args.kwargs["body"]["raw"]
        return message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)

    def test_human_labels_keep_the_original_reply_and_copyable_command(self):
        verbs = ["ACCEPT", "PASS", "LEAVE", "HERE", "DONE", "CONFIRM", "YES", "PROBLEM", "NOSHOW",
                 "SHARE EMAIL", "SHARE PHONE", "HIDE", "RECEIVED"]
        choices = [verb + " AG342SET" for verb in verbs] + ["START", "STOP", "STATUS", "HELP", "HIDE ALL"]
        mail = self.draft_mail(choices, meeting_id=42)
        self.assertEqual(mail["Subject"], "Swipe Market [Test] #42 Meetup accepted")
        html = mail.get_content()
        self.assertIn("open a draft", html)
        self.assertIn("Remove your email signature", html)
        links = re.findall(r'<a href="([^"]+)" [^>]*>([^<]+)</a>', html)
        self.assertEqual(len(links), len(choices))
        self.assertEqual(re.findall(r"<code[^>]*>([^<]+)</code>", html), choices)
        for command, (target, label) in zip(choices, links):
            link = urlsplit(unescape(target))
            self.assertEqual(link.scheme, "mailto")
            self.assertEqual(link.path, "replies%2Btest@example.org")
            self.assertEqual(parse_qs(link.query), {"subject": ["Swipe Market"], "body": [command]})
            self.assertNotIn("AG342SET", label)
            self.assertNotEqual(label, command)
        self.assertIn(">Accept meetup</a>", html)
        self.assertIn(">Check in</a>", html)
        self.assertIn(">Check Venmo receipt</a>", html)
        self.assertIn(">Report a no-show</a>", html)
        self.assertIn(">Cancel meetup</a>", html)
        self.assertIn(">Turn off email updates</a>", html)

    def test_status_choices_follow_their_meetup_numbers_and_page(self):
        text = ("[Test] Choose a meetup. #38 Ferris 01/02 12:00 PM ET - Seller $7.00 - Needs reply - STATUS WA284ABN"
                " / #2 Ferris 01/02 12:00 PM ET - Buyer $7.00 - Check in - STATUS SUN223XY"
                " / More meetups with STATUS 2")
        mail = self.draft_mail(["STATUS SUN223XY", "STATUS WA284ABN", "STATUS 2"], email=text)
        self.assertEqual(mail["Subject"], "Swipe Market [Test] Meetup accepted")
        self.assertEqual(re.findall(r"<a [^>]*>([^<]+)</a>", mail.get_content()),
                         ["View meetup #2", "View meetup #38", "View page 2"])
        html = self.draft_mail(["STATUS SUN223XY", "STATUS WA284ABN"]).get_content()
        self.assertIn(">View option 1</a>", html)
        self.assertIn(">View option 2</a>", html)

    def test_only_issued_command_shapes_and_positive_meetup_ids_are_rendered(self):
        invalid = ["HERE", "START AG342SET", "CANCEL", "CONFIRM 12345678", "SHARE PHONE AG342SET extra",
                   "SHARE SOMETHING AG342SET", "ACCEPT 7.00 AG342SET", "PAY AG342SET", "STATUS 0",
                   "STATUS 123456", "STATUS AIO1234L", "HERE BAD", "STOP\nBcc:x", "PASS <b>AA</b>", None, 7]
        for key in (True, -1, 0, "22", "5\r\nCc: bad"):
            mail = self.draft_mail(invalid, meeting_id=key, email="[Test] <b>Privacy</b> & details.")
            self.assertEqual(mail["Subject"], "Swipe Market [Test] Meetup accepted")
            self.assertNotIn("Cc", mail)
            self.assertNotIn("mailto:", mail.get_content())
            self.assertNotIn("<code", mail.get_content())
            self.assertIn("&lt;b&gt;Privacy&lt;/b&gt; &amp; details.", mail.get_content())
        long = self.draft_mail([], meeting_id=999, subject="[Test] " + "x" * 120)
        self.assertRegex(str(long["Subject"]), r"^Swipe Market \[Test\] #999 x{95}$")

    def test_confirmation_drafts_name_what_the_student_confirms(self):
        for prompt, label in (("Share your university email?", "Confirm sharing"),
                              ("Check your own Venmo activity. Did you receive $7.25?", "Confirm receipt"),
                              ("Confirm only if you got in and paid.", "Confirm swipe")):
            message = self.draft_mail(["CONFIRM AG342SET"], email="[Test] #6 Ferris. " + prompt)
            self.assertIn(f">{label}</a>", message.get_content())
        withdrawal = self.draft_mail(["LEAVE AG342SET"], email="[Test] #6 Request sent. Ferris.")
        self.assertIn(">Withdraw request</a>", withdrawal.get_content())

    def test_gmail_failures_and_missing_message_id_never_retry(self):
        execute = self.outbox.return_value.execute
        for result in (None, {}, {"id": ""}, RuntimeError("private API error")):
            execute.reset_mock()
            execute.side_effect = [result]
            with self.assertNoLogs():
                self.assertIs(self.transport.send(STUDENT, "email", MSG), False)
            execute.assert_called_once()
        self.gmail.side_effect = RuntimeError("private credentials error")
        execute.reset_mock()
        with self.assertNoLogs():
            self.assertIs(self.transport.send(STUDENT, "email", MSG), False)
        execute.assert_not_called()
        self.send.assert_not_called()

    def test_sms_rejections_redirects_and_timeouts_are_never_retried(self):
        for result in (202, 301, 401, 429, 503, requests.Timeout("private"), requests.ConnectionError("private")):
            self.send.reset_mock()
            self.send.side_effect = [Mock(status_code=result) if isinstance(result, int) else result]
            with self.assertNoLogs():
                self.assertFalse(self.transport.send(STUDENT, "sms", MSG))
            self.send.assert_called_once()
        self.gmail.assert_not_called()
