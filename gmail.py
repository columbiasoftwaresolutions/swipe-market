import os
import base64
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google.auth.transport.requests import Request
from email.mime.text import MIMEText

TOKEN_URI     = "https://oauth2.googleapis.com/token"

def get_gmail_service(*, client_id=None, client_secret=None, refresh_token=None):
  if client_id is None and client_secret is None and refresh_token is None:
    client_id = os.environ["GOOGLE_CLIENT_ID"]
    client_secret = os.environ["GOOGLE_CLIENT_SECRET"]
    refresh_token = os.environ["GMAIL_REFRESH_TOKEN"]
  if not all((client_id, client_secret, refresh_token)):
    raise ValueError("Incomplete Gmail authorization.")

  creds = Credentials(
      token=None,  # we don’t have a live access token yet
      refresh_token=refresh_token,
      token_uri=TOKEN_URI,
      client_id=client_id,
      client_secret=client_secret,
      scopes=["https://www.googleapis.com/auth/gmail.send"],
  )
  # automatically does the first refresh for you
  creds.refresh(Request())
  return build("gmail", "v1", credentials=creds)

def create_message(sender, to, subject, html_content, reply_to=None):
  msg = MIMEText(html_content, "html")
  msg["from"] = sender
  msg["to"]   = to
  msg["subject"] = subject
  if reply_to:
    msg["Reply-To"] = reply_to
  raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
  return {"raw": raw}

def send_message_raw(service, message_body):
  return service.users().messages().send(userId="me", body=message_body).execute()

