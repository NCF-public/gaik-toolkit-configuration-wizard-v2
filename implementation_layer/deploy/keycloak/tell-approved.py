"""Tells a user that their account was approved (deploy.sh approve).

Reads three lines from stdin: the mail server as JSON, the user's address and the
app's address. The password is in the first, so none of them is an argument.
"""

import json
import smtplib
import ssl
import sys
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

server, to, app = (line.strip() for line in sys.stdin.read().splitlines()[:3])
server = json.loads(server)
message = EmailMessage()
message["Subject"] = "GAIK: tilisi on hyväksytty / your account is approved"
message["From"] = formataddr((server["fromDisplayName"], server["from"]))
message["To"] = to
message["Date"] = formatdate()
message["Message-ID"] = make_msgid(domain=server["from"].split("@")[-1])
message.set_content(
    f"""Hei,

tilisi on hyväksytty. Kirjaudu sisään sähköpostiosoitteellasi:
{app}

----- In English -----

Hello,

your account has been approved. Sign in with your email address:
{app}
"""
)
with smtplib.SMTP(server["host"], int(server["port"]), timeout=30) as smtp:
    if server["starttls"] == "true":
        smtp.starttls(context=ssl.create_default_context())
    if server["auth"] == "true":
        smtp.login(server["user"], server["password"])
    smtp.send_message(message)
