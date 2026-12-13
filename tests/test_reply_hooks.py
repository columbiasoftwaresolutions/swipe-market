"""Exercise signed synthetic callbacks and the Apps Script relay without providers."""
import base64
import hmac
import json
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import Mock

from flask import Flask
from werkzeug.datastructures import MultiDict

from reply_hooks import register_hooks


BASE = "https://demo.example.org"
ADA = "ada@columbia.edu"
INBOX = "replies@example.org"
SMS = "/hooks/meetups/sms"
MAIL = "/hooks/meetups/email"
ENV = dict(STAGING_REPLY_ORIGIN=BASE, STAGING_DELIVERY="both", STAGING_SMS_REPLIES="1",
           STAGING_EMAIL_REPLIES="1", STAGING_REPLY_EMAIL=INBOX, STAGING_REPLY_SECRET="f" * 48,
           STAGING_TWILIO_ACCOUNT_SID="AC" + "1" * 32, STAGING_TWILIO_AUTH_TOKEN="a" * 32,
           STAGING_SMS_FROM="+12025550123")
FIELDS = dict(AccountSid=ENV["STAGING_TWILIO_ACCOUNT_SID"], From="+12025550124",
              To=ENV["STAGING_SMS_FROM"], Body="here ABC123DE", MessageSid="SM" + "1" * 32,
              SmsStatus="received", NumMedia="0", ExtraProviderField="still signed")


def sign(key, data, algorithm):
    return base64.b64encode(hmac.digest(key.encode(), data.encode(), algorithm)).decode()


class ReplyIngressTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(STAGING=True, STAGING_TESTERS={ADA}, MEETUPS_ENABLED=True, STAGING_DELIVERY=True)
        self.receive = Mock()
        self.transport = Mock()
        self.transport.available.return_value = dict(email_available=True, sms_available=True)
        self.transport.address_for_phone.side_effect = {FIELDS["From"]: ADA}.get
        self.assertEqual(register_hooks(self.app, ENV, self.transport, self.receive), {"sms", "email"})
        self.client = self.app.test_client()
        self.mail = dict(sender=ADA, to=INBOX, id="a1234567890abcdef", received=int(time.time()), command="START")

    def sms(self, fields=FIELDS, path=SMS, signed=None):
        params = signed or fields
        signature = sign(ENV["STAGING_TWILIO_AUTH_TOKEN"],
                         BASE + SMS + "".join(k + params[k] for k in sorted(params)), "sha1")
        return self.client.post(path, data=fields, headers={"X-Twilio-Signature": signature})

    def email(self, data=None, signed=None):
        body = data if isinstance(data, str) else json.dumps(data or self.mail)
        signature = sign(ENV["STAGING_REPLY_SECRET"], BASE + MAIL + "\n" + (signed or body), "sha256")
        return self.client.post(MAIL, data=body, content_type="application/json",
                                headers={"X-Swipe-Signature": signature})

    def test_default_off_no_registration_outside_staging(self):
        app = Flask(__name__)
        self.assertFalse(register_hooks(app, {}, self.transport, self.receive))
        self.assertEqual(app.test_client().post(SMS).status_code, 404)
        with self.assertRaises(RuntimeError):
            register_hooks(app, ENV, self.transport, self.receive)
        for key, value in (("STAGING_REPLY_ORIGIN", "http://demo.example.org"),
                           ("STAGING_REPLY_ORIGIN", BASE + "/foo"),
                           ("STAGING_REPLY_SECRET", "too-short"),
                           ("STAGING_REPLY_EMAIL", "trades@swipemarketcu.com"),
                           ("STAGING_REPLY_EMAIL", ADA), ("STAGING_TWILIO_AUTH_TOKEN", "")):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                register_hooks(self.app, {**ENV, key: value}, self.transport, self.receive)
        self.app.config["STAGING_DELIVERY"] = False
        self.assertEqual(self.sms().status_code, 403)
        self.assertEqual(self.email().status_code, 403)
        self.receive.assert_not_called()

    def test_sms_exact_form_signature_and_provider_retries(self):
        self.assertEqual(self.client.post(SMS, data=FIELDS).status_code, 403)
        self.assertEqual(self.sms(dict(FIELDS, Body="START"), signed=FIELDS).status_code, 403)
        self.assertEqual(self.sms(path=SMS + "?extra=true").status_code, 403)
        doubled = MultiDict(list(FIELDS.items()) + [("Body", "START")])
        self.assertEqual(self.sms(doubled, signed=FIELDS).status_code, 403)
        self.receive.assert_not_called()
        self.assertEqual(self.sms().text, "<Response/>")
        self.sms(dict(FIELDS, Body="DONE ABC123DE"))
        self.receive.assert_called_once_with(ADA, "sms", "HERE ABC123DE")

    def test_ambiguous_unregistered_wrong_account_or_other_channel(self):
        for changes in (dict(From="+12025550000"), dict(To="+12025550100"), dict(NumMedia="1"),
                        dict(AccountSid="AC" + "2" * 32), dict(Body="start\nSTOP"), dict(Body="> START"),
                        dict(Forwarded="true"), dict(SmsStatus="sent"), dict(MessageSid="invalid")):
            self.sms(dict(FIELDS, **changes))
        self.transport.available.return_value["sms_available"] = False
        self.sms()
        self.receive.assert_not_called()

    def test_twilio_optout_and_inbound_enrollment(self):
        for i, (data, command) in enumerate(((dict(Body="unsubscribe"), "STOP"),
                                            (dict(OptOutType="STOP", Body="translated"), "STOP"),
                                            (dict(Body="unstop"), "START"))):
            self.sms(dict(FIELDS, **data, MessageSid=f"SM{i:032x}"))
            self.receive.assert_called_once_with(ADA, "sms", command)
            self.receive.reset_mock()

    def test_failed_processing_cannot_return_private_details_or_retry(self):
        self.receive.side_effect = RuntimeError("private transaction details")
        with self.assertLogs(self.app.logger, level="WARNING") as logs:
            self.assertEqual(self.sms().text, "<Response/>")
            self.assertEqual(self.sms().text, "<Response/>")
        self.receive.assert_called_once()
        self.assertNotIn("private transaction details", str(logs.output))
        self.assertNotIn(ADA, str(logs.output))

    def test_independent_channels_are_disabled_at_the_route(self):
        for mode, route in (("email", SMS), ("sms", MAIL)):
            app = Flask(__name__)
            app.config.update(self.app.config)
            env = dict(ENV, STAGING_DELIVERY=mode, STAGING_SMS_REPLIES=str(int(mode == "sms")),
                       STAGING_EMAIL_REPLIES=str(int(mode == "email")))
            self.assertEqual(register_hooks(app, env, self.transport, self.receive), {mode})
            self.assertEqual(app.test_client().post(route).status_code, 404)
        self.receive.assert_not_called()

    def test_email_private_signed_envelope_not_a_browser_endpoint(self):
        self.assertEqual(self.client.post(MAIL, json=self.mail).status_code, 403)
        self.assertEqual(self.email(signed="wrong").status_code, 403)
        self.assertEqual(self.email('{"sender":"x","sender":"y"}').status_code, 400)
        self.assertEqual(self.email("[" * 1500).status_code, 400)
        for changes in (dict(sender="other@barnard.edu"), dict(command="> START"),
                        dict(command="START\nSTOP"), dict(command="hello!"), dict(to=ADA),
                        dict(received=self.mail["received"] - 301), dict(received=self.mail["received"] + 61),
                        dict(received=[]), dict(id="bad"), dict(id={}), dict(sender=[])):
            self.email(dict(self.mail, **changes))
        self.receive.assert_not_called()
        self.assertEqual(self.email().status_code, 204)
        self.email(dict(self.mail, command="STOP"))
        self.receive.assert_called_once_with(ADA, "email", "START")

    def test_relay_command_and_authenticated_header_filters(self):
        source = (Path(__file__).resolve().parents[1] / "scripts/MeetupReplies.gs").read_text()
        # Verify Google-side filtering and signature bytes with local mocks only.
        script = r"""
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const Utilities = {
  newBlob: b=>({getDataAsString: ()=>b.toString()}),
  base64DecodeWebSafe: s=>Buffer.from(s, 'base64url'),
  base64Encode: b=>b.toString('base64'), Charset:{UTF_8:'UTF-8'},
  computeHmacSha256Signature:(data,key)=>crypto.createHmac('sha256',key).update(data).digest()
};
const info = JSON.parse(process.argv[1]);
const me = info.STAGING_REPLY_EMAIL, sender=info.STAGING_REPLY_SENDERS;
const verdict='mx.google.com; dkim=pass header.i=@columbia.edu; spf=pass (allowed) smtp.mailfrom='+sender+
              '; dmarc=pass (p=REJECT) header.from=columbia.edu';
const input={'From':'Ada <'+sender+'>','To':me,'Delivered-To':me,'Authentication-Results':verdict,
             'Subject':'Re: Swipe Market [Test] Accepted'};
const headers = obj=>Object.entries(obj).map(([name,value])=>({name,value}));
assert.equal(authenticatedSender(headers(input),me),sender);
assert.equal(authenticatedSender(headers({...input,From:'"Demo, Ada" <'+sender+'>'}),me),sender);
for (const diff of [{'Subject':'FWD: Swipe Market'}, {'Auto-Submitted':'auto-replied'}, {'Cc':sender},
                    {'Reply-To':'other@example.com'}, {'From':'wrong@columbia.edu'}, {'Delivered-To':sender},
                    ...['','attacker; '+verdict,verdict.replace('pass','fail'),verdict.replace('spf=pass','spf=none'),
                        verdict.replace('dmarc=pass','dmarc=fail')].map(v=>({'Authentication-Results':v}))]){
  assert.equal(authenticatedSender(headers({...input,...diff}),me),'');
}
assert.equal(authenticatedSender(headers(input).concat(headers(input)),me),'');
const plain=text=>({mimeType:'text/plain',body:{size:text.length,data:Buffer.from(text).toString('base64url')}});
for (const text of ['> STOP','START\nSTOP','Fwd: START','START\n\nNot just one command','DONE\u200b']){
  assert.equal(plainCommand(plain(text)),'');
}
const reply=plain('start\n\nOn Tue, someone wrote:\n> previous message');
assert.equal(plainCommand(reply),'START');
assert.equal(plainCommand({mimeType:'multipart/alternative',parts:[reply,reply]}),'');
const mail={id:'123456789abcdef',internalDate:Date.now(),labelIds:['INBOX'],payload:{...reply,headers:headers(input)}};
const Gmail={Users:{getProfile:()=>({emailAddress:me}),Messages:{list:()=>({messages:[mail]}), get:()=>mail}}};
const LockService={getScriptLock:()=>({tryLock:()=>true,releaseLock:()=>{}})};
const PropertiesService={getScriptProperties:()=>({getProperties:()=>info,setProperty:(k,v)=>{info[k]=v}})};
const events=[];
const UrlFetchApp={fetch:(url,options)=>events.push(options)};
pollMeetupReplies();
pollMeetupReplies();
assert.equal(events.length,1);
assert.equal(events[0].followRedirects,false);
console.log(JSON.stringify(events[0]));
"""
        result = subprocess.run(["node", "-e", source + script, json.dumps(dict(ENV, STAGING_REPLY_SENDERS=ADA))],
                                text=True, capture_output=True, timeout=10, check=True)
        event = json.loads(result.stdout)
        self.assertEqual(self.client.post(MAIL, data=event["payload"], headers=event["headers"],
                                          content_type="application/json").status_code, 204)
        self.receive.assert_called_once_with(ADA, "email", "START")
