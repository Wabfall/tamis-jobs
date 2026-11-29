"""Get a Gmail refresh token, once, from the user's workstation.

This script NEVER runs on the VPS: the server has no browser, and Google's
consent requires one. It runs here, prints a refresh token, and that token is
copied by hand into the local .env and into the repository's three GitHub
secrets (GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN). Not into
the VPS's .env: deployment rewrites it from the GitHub secrets on every push,
and a token pasted there would last until the next deployment — then the mail
task would go silent without a word.

The scope asked for is `gmail.readonly`, and that alone. Nothing in this
repository can send, delete or label an email, and the token would not allow
it.

    python scripts/gmail_authorise.py

Two prerequisites in the Google console, and they are the batch's two traps:

1. The OAuth application must be in "In production" status. In "Testing",
   the refresh token of a restricted scope expires after 7 days — the feature
   would die every week, silently.
2. The OAuth client must be of the "Desktop app" type. A "Web application"
   client does not know this script's redirect URI: Google then refuses right
   at authorisation, with a `redirect_uri_mismatch` shown in the browser, and
   nothing ever reaches the listening port.
"""
import getpass
import http.server
import json
import os
import secrets
import socketserver
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
PORT = 8765
# The literal address, and not `localhost`: the server only listens on
# 127.0.0.1, and under Windows `localhost` resolves to ::1 first. It is also
# the form Google recommends for the "loopback" flow.
REDIRECT = f"http://127.0.0.1:{PORT}/"
TIMEOUT = 300          # seconds of waiting before giving up

received = {}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        query = urllib.parse.urlparse(self.path).query
        received.update(urllib.parse.parse_qs(query))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            "<h1>All good.</h1><p>Go back to the terminal.</p>".encode("utf-8")
        )

    def log_message(self, *args):
        pass                                   # no noise on the console


class Server(socketserver.TCPServer):
    # Two settings, two disappointments avoided. Without
    # `allow_reuse_address`, a second attempt launched right after bumps into
    # the port the first one left in TIME_WAIT. Without `timeout`, a closed
    # tab makes the script hang until Ctrl+C, teaching nobody anything.
    allow_reuse_address = True
    timeout = TIMEOUT
    expired = False

    def handle_timeout(self):
        self.expired = True


def explain_refusal(refusal: urllib.error.HTTPError) -> str:
    """A readable sentence from a refusal of the code exchange."""
    try:
        detail = json.loads(refusal.read().decode("utf-8"))
    except (ValueError, OSError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    error = detail.get("error", "")
    description = detail.get("error_description", "")
    reason = " — ".join(x for x in (error, description) if x) or "no detail"
    start = f"Google refused the code exchange (HTTP {refusal.code}: {reason})."
    if error == "invalid_client":
        advice = ("The client's secret or id does not match: check the secret "
                  "in the Google console (it is not shown while typing, a "
                  "typo goes unnoticed), then run the script again.")
    elif error == "invalid_grant":
        advice = ("The consent code has expired or was already used: run the "
                  "script again.")
    else:
        advice = ("The consent code is used up; fix what is reported, then "
                  "run the script again.")
    return f"{start} {advice}"


def main() -> int:
    client_id = os.getenv("GMAIL_CLIENT_ID") or input("GMAIL_CLIENT_ID: ").strip()
    # `getpass` and not `input`: the secret is not shown. Passing it as a
    # command prefix would write it into the shell history; typing it is the
    # lesser evil, as long as it stays silent.
    client_secret = (os.getenv("GMAIL_CLIENT_SECRET")
                     or getpass.getpass("GMAIL_CLIENT_SECRET: ").strip())
    if not client_id or not client_secret:
        print("Both OAuth credentials are needed.", file=sys.stderr)
        return 1

    # No PKCE here, and it is a choice, not an oversight: this flow can only
    # be tried with a real Google consent on a real account, and hardening
    # the one step that cannot be tried risks locking the user out without a
    # safety net. The authorisation code is single-use, short-lived, and the
    # workstation is personal.
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "scope": SCOPE,
        # `offline` and `consent`: without them Google does not give a
        # refresh token again to an application it has already seen, and one
        # leaves with a mere access token valid for an hour.
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"

    # Take the port first: opening the browser on an address whose redirect
    # will lead nowhere makes the user consent for nothing, and shows them a
    # traceback at the end.
    try:
        httpd = Server(("127.0.0.1", PORT), Handler)
    except OSError as error:
        print(f"Port {PORT} is already taken ({error}): close the program "
              "using it — often a previous run of this script left open — "
              "and start again.", file=sys.stderr)
        return 1

    print("\nOpen this address if the browser does not:\n", url, "\n")
    print("The \"Google hasn't verified this app\" screen is expected: "
          "Advanced → Go to … (unsafe).\n")
    webbrowser.open(url)

    with httpd:
        httpd.handle_request()

    if httpd.expired:
        print(f"Nothing received in {TIMEOUT} seconds. Most frequent cause: "
              "Google refused the redirect before even trying it — look at "
              "the tab: if it shows `redirect_uri_mismatch`, the OAuth client "
              "is not of the \"Desktop app\" type; create one of that type in "
              "the Google console. Otherwise, the tab was closed or consent "
              "was not given all the way. Nothing was obtained; run the "
              "script again.", file=sys.stderr)
        return 1

    if received.get("state", [None])[0] != state:
        print("Unexpected answer: the state does not match.", file=sys.stderr)
        return 1
    code = received.get("code", [None])[0]
    if not code:
        reason = received.get("error", ["unknown"])[0]
        if reason == "access_denied":
            print("Consent was refused in the browser: no access was "
                  "granted. If it was unintended, run the script again and "
                  "accept read access.", file=sys.stderr)
        else:
            print(f"Google returned no authorisation code (reason: "
                  f"{reason}). Nothing was obtained; run the script again.",
                  file=sys.stderr)
        return 1

    body = urllib.parse.urlencode({
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": REDIRECT,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    # Consent is given and the code used up: an error here must say what is
    # wrong, not drop a Python traceback. Google puts the detail in the
    # response body, which `HTTPError` does not show by itself.
    try:
        with urllib.request.urlopen(TOKEN_URL, data=body) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as refusal:
        print(explain_refusal(refusal), file=sys.stderr)
        return 1
    except urllib.error.URLError as failure:
        print(f"Google unreachable for the code exchange ({failure.reason}). "
              "Check the connection, then run the script again: the code "
              "received is only valid for a few minutes.", file=sys.stderr)
        return 1

    token = payload.get("refresh_token")
    if not token:
        # The response is not printed: it carries a live `access_token`, an
        # hour of reading the mailbox.
        print("Google answered without a refresh token, which it does not "
              "normally do with `access_type=offline` and `prompt=consent`. "
              "Check that the OAuth client is of the \"Desktop app\" type, "
              "then run the script again. On a Google Workspace account, the "
              "administrator may also restrict offline access. The response "
              "received is not shown: it contains an access token valid for "
              "an hour, never to be pasted into a ticket, never into a "
              "chat.", file=sys.stderr)
        return 1

    # Not the VPS's .env: deployment rewrites it from the GitHub secrets on
    # every push. A token pasted there would last until the next deployment,
    # then the mail task would go silent without a word.
    print("\nTo copy into your local .env, and into the repository's three "
          "GitHub secrets (Settings > Secrets and variables > Actions): "
          "GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN. "
          "The next deployment writes them into the production .env; "
          "pasting them there directly would only last until it.\n")
    print(f"GMAIL_CLIENT_ID={client_id}")
    print(f"GMAIL_REFRESH_TOKEN={token}")
    # The secret is not printed again: `getpass` kept it quiet when typed,
    # it is not to be left in the terminal history now.
    print("GMAIL_CLIENT_SECRET: the one you just typed "
          "(deliberately not shown again).\n")
    print("This token is worth read access to the mailbox, and does not "
          "expire: it goes into the local .env and the GitHub secrets — "
          "never into a commit, never into a ticket, never into a chat. To "
          "revoke it, if in doubt: "
          "https://myaccount.google.com/permissions\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
