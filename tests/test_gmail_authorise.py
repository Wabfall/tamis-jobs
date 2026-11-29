"""The consent script, tested without ever talking to Google.

The plan does not provide for a test here: `scripts/gmail_authorise.py` opens
a browser and talks to a real OAuth server. Still, everything that is not the
browser can be checked: the address built, the code exchange, and the three
ways consent can go wrong. Those paths are the ones nobody will ever go
through again by hand.

No test here opens a socket or an outgoing connection: the local server, the
browser and `urlopen` are replaced.
"""
import ast
import importlib.util
import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

SCRIPT = Path("scripts/gmail_authorise.py")


def load():
    """A fresh module per test: `received` is global state."""
    spec = importlib.util.spec_from_file_location("gmail_authorise", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(monkeypatch):
    module = load()
    monkeypatch.setattr("builtins.input", lambda *a: "")
    monkeypatch.setattr(module.getpass, "getpass", lambda *a: "")
    monkeypatch.setenv("GMAIL_CLIENT_ID", "client-123.apps.googleusercontent.com")
    monkeypatch.setenv("GMAIL_CLIENT_SECRET", "secret-abc")
    return module


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self, *args):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def http_refusal(code, payload):
    """What `urlopen` raises when Google answers 4xx: the detail is in the
    body, which nobody reads unless it is read."""
    return urllib.error.HTTPError(
        "https://oauth2.googleapis.com/token", code, "Refused", {},
        io.BytesIO(json.dumps(payload).encode("utf-8")))


def wire(monkeypatch, script, redirect, response=None, failure=None,
         error=None):
    """Replaces the browser, the local server and the network call.

    `redirect` receives the state the script really drew and returns what
    Google would have set on the listening port; `None` simulates a wait that
    expires. `failure` is raised when the port opens, `error` at the code
    exchange.
    """
    trace = {"calls": 0}

    def open_url(url):
        trace["url"] = url
        return True

    monkeypatch.setattr(script.webbrowser, "open", open_url)

    class FakeServer:
        expired = False

        def __init__(self, address, handler):
            trace["bind"] = address
            trace["handler"] = handler
            if failure is not None:
                raise failure

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def handle_request(self):
            query = urllib.parse.urlparse(trace["url"]).query
            state = urllib.parse.parse_qs(query)["state"][0]
            answer = redirect(state)
            if answer is None:
                self.expired = True
            else:
                script.received.update(answer)

    monkeypatch.setattr(script, "Server", FakeServer)

    def fake_urlopen(url, data=None):
        trace["calls"] += 1
        trace["token_url"] = url
        trace["body"] = urllib.parse.parse_qs(data.decode("utf-8"))
        if error is not None:
            raise error
        return FakeResponse(response or {})

    monkeypatch.setattr(script.urllib.request, "urlopen", fake_urlopen)
    return trace


def granted(state):
    return {"code": ["4/consent-code"], "state": [state]}


class TestTheConsentAddress:
    def test_it_only_asks_for_reading(self, monkeypatch, script):
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        script.main()
        params = urllib.parse.parse_qs(
            urllib.parse.urlparse(trace["url"]).query)
        assert params["scope"] == [
            "https://www.googleapis.com/auth/gmail.readonly"]

    def test_it_asks_for_a_refresh_token(self, monkeypatch, script):
        """Without `offline` and `consent`, one leaves with an hour of access."""
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        script.main()
        params = urllib.parse.parse_qs(
            urllib.parse.urlparse(trace["url"]).query)
        assert params["access_type"] == ["offline"]
        assert params["prompt"] == ["consent"]

    def test_it_redirects_to_the_listening_port(self, monkeypatch, script):
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        script.main()
        params = urllib.parse.parse_qs(
            urllib.parse.urlparse(trace["url"]).query)
        assert params["redirect_uri"] == [f"http://127.0.0.1:{script.PORT}/"]
        assert trace["bind"] == ("127.0.0.1", script.PORT)

    def test_the_secret_does_not_go_into_the_address_bar(
            self, monkeypatch, script):
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        script.main()
        assert "secret-abc" not in trace["url"]

    def test_the_state_is_unpredictable(self, monkeypatch, script):
        """Two runs do not share the same state."""
        states = []
        for _ in range(2):
            module = load()
            monkeypatch.setattr("builtins.input", lambda *a: "")
            trace = wire(monkeypatch, module, granted,
                         {"refresh_token": "1//token"})
            module.main()
            query = urllib.parse.urlparse(trace["url"]).query
            states.append(urllib.parse.parse_qs(query)["state"][0])
        assert states[0] != states[1]
        assert len(states[0]) >= 16


class TestTheCodeExchange:
    def test_it_posts_the_code_and_the_credentials(self, monkeypatch, script):
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        assert trace["token_url"] == "https://oauth2.googleapis.com/token"
        assert trace["body"]["code"] == ["4/consent-code"]
        assert trace["body"]["client_secret"] == ["secret-abc"]
        assert trace["body"]["grant_type"] == ["authorization_code"]
        assert trace["body"]["redirect_uri"] == [
            f"http://127.0.0.1:{script.PORT}/"]

    def test_it_prints_the_id_and_the_token(self, monkeypatch, script, capsys):
        wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        out = capsys.readouterr().out
        assert "GMAIL_CLIENT_ID=client-123.apps.googleusercontent.com" in out
        assert "GMAIL_REFRESH_TOKEN=1//token" in out

    def test_it_does_not_print_the_secret_again(self, monkeypatch, script,
                                                capsys):
        """`getpass` kept it quiet when typed: showing it again would leave it
        in the terminal history. The user already has it."""
        wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        output = capsys.readouterr()
        assert "secret-abc" not in output.out + output.err
        assert "GMAIL_CLIENT_SECRET" in output.out   # named, but without value

    def test_a_refused_secret_says_what_to_check(self, monkeypatch, script,
                                                 capsys):
        """A mistyped secret: Google answers 401 `invalid_client`, and the
        detail is only in the response body."""
        wire(monkeypatch, script, granted, error=http_refusal(
            401, {"error": "invalid_client",
                  "error_description": "The OAuth client was not found."}))
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "invalid_client" in err
        assert "The OAuth client was not found." in err
        assert "secret" in err
        assert "run the script again" in err
        assert "Traceback" not in err

    def test_an_expired_code_says_to_run_again(self, monkeypatch, script,
                                               capsys):
        wire(monkeypatch, script, granted, error=http_refusal(
            400, {"error": "invalid_grant",
                  "error_description": "Bad Request"}))
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "invalid_grant" in err
        assert "Bad Request" in err
        assert "run the script again" in err

    def test_an_unreadable_body_makes_no_traceback(self, monkeypatch, script,
                                                   capsys):
        error = urllib.error.HTTPError(
            "https://oauth2.googleapis.com/token", 502, "Bad Gateway", {},
            io.BytesIO(b"<html>not json</html>"))
        wire(monkeypatch, script, granted, error=error)
        assert script.main() == 1
        assert "502" in capsys.readouterr().err

    def test_a_network_failure_makes_no_traceback(self, monkeypatch, script,
                                                  capsys):
        wire(monkeypatch, script, granted, error=urllib.error.URLError(
            "getaddrinfo failed"))
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "getaddrinfo failed" in err
        assert "run the script again" in err


class TestWhenItGoesWrong:
    def test_a_refusal_does_not_become_a_success(self, monkeypatch, script,
                                                 capsys):
        """The user clicks "Cancel": Google sends back an error."""
        trace = wire(
            monkeypatch, script,
            lambda state: {"error": ["access_denied"], "state": [state]})
        assert script.main() == 1
        assert trace["calls"] == 0
        err = capsys.readouterr().err
        assert "Consent was refused" in err
        assert "run the script again" in err
        assert "{" not in err                  # a sentence, not a dict

    def test_a_state_that_does_not_match_stops_everything(self, monkeypatch,
                                                          script):
        """A third-party page could target the port: its state will be wrong."""
        trace = wire(
            monkeypatch, script,
            lambda state: {"code": ["4/forged-code"], "state": ["other"]})
        assert script.main() == 1
        assert trace["calls"] == 0

    def test_an_answer_without_refresh_token_says_what_to_do(self, monkeypatch,
                                                             script, capsys):
        wire(monkeypatch, script, granted, {"access_token": "ya29.short"})
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "refresh token" in err
        assert "Desktop app" in err
        assert "run the script again" in err

    def test_an_answer_without_refresh_token_keeps_the_access_token_quiet(
            self, monkeypatch, script, capsys):
        """The answer carries a live `access_token`: an hour of reading the
        mailbox. Printing it exposes it to the first copy-paste."""
        wire(monkeypatch, script, granted,
             {"access_token": "ya29.short", "expires_in": 3599})
        assert script.main() == 1
        output = capsys.readouterr()
        assert "ya29.short" not in output.out + output.err
        assert "never into a chat" in output.err

    def test_an_answer_without_refresh_token_does_not_send_to_revoke(
            self, monkeypatch, script, capsys):
        """With `prompt=consent`, Google gives a refresh token again even to
        an already authorised application: revoking would cure nothing."""
        wire(monkeypatch, script, granted, {"access_token": "ya29.short"})
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "myaccount.google.com/permissions" not in err
        assert "revoke" not in err

    def test_without_credentials_it_stops_before_the_browser(
            self, monkeypatch, script):
        monkeypatch.delenv("GMAIL_CLIENT_ID")
        monkeypatch.delenv("GMAIL_CLIENT_SECRET")
        trace = wire(monkeypatch, script, granted)
        assert script.main() == 1
        assert "url" not in trace


class TestWhatIsOnlySeenOnce:
    """The four rough edges of a script run by hand, once."""

    def test_the_secret_is_typed_without_showing(self, monkeypatch, script):
        """Through `getpass`, never through `input`: nothing on screen,
        nothing in the shell history."""
        monkeypatch.delenv("GMAIL_CLIENT_SECRET")

        def forbidden(*args):
            raise AssertionError("the secret went through input()")

        monkeypatch.setattr("builtins.input", forbidden)
        monkeypatch.setattr(script.getpass, "getpass",
                            lambda *a: "secret-typed-on-the-keyboard")
        trace = wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        assert trace["body"]["client_secret"] == ["secret-typed-on-the-keyboard"]

    def test_the_wait_has_an_end(self, script):
        """Without a timeout, a closed tab makes the script hang until
        Ctrl+C."""
        assert script.Server.timeout == script.TIMEOUT
        assert 60 <= script.TIMEOUT <= 900

    def test_an_expired_wait_says_so_instead_of_hanging(self, monkeypatch,
                                                        script, capsys):
        trace = wire(monkeypatch, script, lambda state: None)
        assert script.main() == 1
        assert trace["calls"] == 0
        assert "Nothing received" in capsys.readouterr().err

    def test_an_expired_wait_names_the_wrongly_typed_client(
            self, monkeypatch, script, capsys):
        """The most frequent cause of a silent port: a "Web application"
        client, refused by Google in the browser before any redirect."""
        wire(monkeypatch, script, lambda state: None)
        assert script.main() == 1
        err = capsys.readouterr().err
        assert "redirect_uri_mismatch" in err
        assert "Desktop app" in err

    def test_the_real_server_records_the_expiry(self, script):
        """`socketserver` calls `handle_timeout` when nothing arrives; it,
        and it alone, raises the flag `main` reads. An instance built
        without `__init__`: no socket opened."""
        server = script.Server.__new__(script.Server)
        assert server.expired is False
        server.handle_timeout()
        assert server.expired is True

    def test_main_reports_the_real_server_expiring(
            self, monkeypatch, script, capsys):
        """The end-to-end wiring: the real `Server`, with only the socket's
        opening and closing removed, and a wait that ends as `socketserver`
        ends it."""
        monkeypatch.setattr(script.webbrowser, "open", lambda url: True)

        def forbidden(*args, **kwargs):
            raise AssertionError("no exchange must go out")

        monkeypatch.setattr(script.urllib.request, "urlopen", forbidden)

        class NoSocket(script.Server):
            def __init__(self, address, handler):
                pass                           # no socket, no bind

            def server_close(self):
                pass

            def handle_request(self):
                # What `BaseServer.handle_request` does when select returns
                # without a request.
                self.handle_timeout()

        monkeypatch.setattr(script, "Server", NoSocket)
        assert script.main() == 1
        assert "Nothing received" in capsys.readouterr().err

    def test_a_busy_port_is_said_before_opening_the_browser(
            self, monkeypatch, script, capsys):
        """Consenting for a redirect that will lead nowhere, then getting a
        traceback: that is what taking the port first avoids."""
        trace = wire(monkeypatch, script, granted,
                     failure=OSError("Address already in use"))
        assert script.main() == 1
        assert "url" not in trace
        assert str(script.PORT) in capsys.readouterr().err

    def test_a_second_attempt_does_not_bump_into_the_previous_port(self, script):
        assert script.Server.allow_reuse_address is True

    def test_the_output_says_where_the_token_goes_and_where_not(
            self, monkeypatch, script, capsys):
        wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        out = capsys.readouterr().out
        assert ".env" in out
        assert "never into a commit" in out
        assert "myaccount.google.com/permissions" in out

    def test_the_output_points_to_github_secrets_not_to_the_server(
            self, monkeypatch, script, capsys):
        """Deployment rewrites the server's `.env` from the GitHub secrets on
        every push: a token pasted there lasts until the next deployment,
        then the mail task goes silent without a word."""
        wire(monkeypatch, script, granted, {"refresh_token": "1//token"})
        assert script.main() == 0
        out = capsys.readouterr().out
        assert "the server's" not in out
        assert "GitHub" in out
        for name in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET",
                     "GMAIL_REFRESH_TOKEN"):
            assert name in out

    def test_the_script_doc_no_longer_points_to_the_server_env(self):
        doc = ast.get_docstring(ast.parse(SCRIPT.read_text(encoding="utf-8")))
        assert "the server's .env" not in doc
        assert "GitHub" in doc


class TestNoNewDependency:
    def test_the_script_only_imports_the_standard_library(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        assert roots <= set(sys.stdlib_module_names)

    def test_google_auth_oauthlib_stays_out_of_the_project(self):
        for path in ("requirements.txt", "requirements-dev.txt"):
            text = Path(path).read_text(encoding="utf-8")
            assert "google-auth-oauthlib" not in text
