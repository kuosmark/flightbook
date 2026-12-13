"""Account flows against an isolated SQLite database."""

from datetime import timedelta
import sqlite3
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from werkzeug.security import check_password_hash

from html_helpers import Page, csrf_token

from database_helpers import temporary_database
from app import app
import db
import flights
import users


REGISTRATION_NOTICE = "Account created. You’re logged in."


class AccountCase(unittest.TestCase):
    """Exercise real routes, sessions, queries, and password hashes."""

    password = "a long test passphrase"

    def setUp(self):
        self.enterContext(temporary_database())
        self.client = app.test_client()

    def post_form(self, path, data=None):
        """Send a form with the token issued to this browser."""
        response = self.client.get("/" if path == "/logout" else path)
        token = csrf_token(response, action=path)
        return self.client.post(path, data={"csrf_token": token, **(data or {})})

    def register(self, username="Markus", password=None, confirmation=None):
        """Register with valid defaults unless a test overrides them."""
        password = self.password if password is None else password
        confirmation = password if confirmation is None else confirmation
        return self.post_form("/register", {
            "username": username,
            "password": password,
            "confirmation": confirmation,
        })


class AccountsTest(AccountCase):
    """Exercise credentials, account creation and session lifetime."""

    def test_registration_hashes_password_and_signs_in(self):
        """Store the chosen spelling and a verifiable hash, never plaintext."""
        response = self.register(" Markus ")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/")
        with app.app_context():
            account = db.query("SELECT id, username, password_hash FROM users")[0]
        self.assertEqual(account["username"], "Markus")
        self.assertNotEqual(account["password_hash"], self.password)
        self.assertTrue(check_password_hash(account["password_hash"], self.password))
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["user_id"], account["id"])
            self.assertTrue(browser_session.permanent)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn('/travellers/Markus', page)
        self.assertIn("Log out", page)
        self.assertLess(page.index("</nav>"), page.index(REGISTRATION_NOTICE))
        self.assertLess(page.index(REGISTRATION_NOTICE), page.index("Explore flights</h1>"))
        self.assertEqual(page.count(REGISTRATION_NOTICE), 1)
        self.assertNotIn(REGISTRATION_NOTICE, self.client.get("/").get_data(as_text=True))

    def test_case_insensitive_uniqueness_is_enforced_by_database(self):
        """Both direct inserts and registration reject a case-only duplicate."""
        self.register()
        with app.app_context():
            with self.assertRaises(sqlite3.IntegrityError):
                users.create_user("markus", self.password)
        self.post_form("/logout")
        response = self.register("MARKUS")
        self.assertEqual(response.status_code, 400)
        self.assertIn('id="error-username">That username is already taken.',
                      response.get_data(as_text=True))
        self.assertNotIn(REGISTRATION_NOTICE, response.get_data(as_text=True))
        with app.app_context():
            self.assertEqual(db.query("SELECT COUNT(*) AS count FROM users")[0]["count"], 1)

    def test_login_accepts_other_capitalization_and_logout_clears_session(self):
        """A user can return using another capitalization, then sign out."""
        self.register()
        self.post_form("/logout")
        response = self.post_form("/login", {
            "username": " mARKUS ", "password": self.password,
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn("Markus", self.client.get("/").get_data(as_text=True))
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.assertEqual(self.post_form("/logout").status_code, 302)
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("user_id", browser_session)
        self.assertNotIn("Log out", self.client.get("/").get_data(as_text=True))

    def test_invalid_registration_does_not_create_accounts(self):
        """Check missing fields, boundaries, character rules, and confirmation."""
        cases = [
            ("", self.password, self.password),
            ("ab", self.password, self.password),
            ("a" * 31, self.password, self.password),
            ("Mäki", self.password, self.password),
            ("two names", self.password, self.password),
            ("<script>alert(1)</script>", self.password, self.password),
            ("Markus", "", ""),
            ("Markus", "a" * 14, "a" * 14),
            ("Markus", "a" * 129, "a" * 129),
            ("Markus", "🌍" * 129, "🌍" * 129),
            ("Markus", self.password, "different password"),
        ]
        for username, password, confirmation in cases:
            with self.subTest(username=username, password_length=len(password)):
                response = self.register(username, password, confirmation)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("<script>", response.get_data(as_text=True))
                self.assertEqual(Page(response).passwords, {"password": "", "confirmation": ""})
        with app.app_context():
            self.assertEqual(db.query("SELECT COUNT(*) AS count FROM users")[0]["count"], 0)
        response = self.post_form("/register")
        self.assertEqual(response.status_code, 400)

    def test_registration_errors_describe_fields_and_focus_first(self):
        """Connect each error to its input and focus only the earliest invalid field."""
        for username, password, fields in (
            ("!", "short", ("username", "password", "confirmation")),
            ("Traveller", "short", ("password", "confirmation")),
            ("Traveller", self.password, ("confirmation",)),
        ):
            with self.subTest(fields=fields):
                html = self.register(username, password, "different").get_data(as_text=True)
                self.assertEqual(html.count("autofocus"), 1)
                self.assertRegex(html, f'<input id="register-{fields[0]}"[^>]*autofocus')
                for field in fields:
                    self.assertRegex(html, f'<input id="register-{field}"[^>]*aria-invalid="true"'
                                           f'[^>]*aria-describedby="[^"]*error-{field}"')
                    self.assertIn(f'id="error-{field}"', html)

    def test_registration_accepts_boundaries(self):
        """Accept both ends of the documented lengths, including spaces in passwords."""
        for username, password in [("Ab_", "a " + "b" * 13), ("Z" * 30, "p" * 128)]:
            with self.subTest(username=username):
                self.assertEqual(self.register(username, password).status_code, 302)
                self.post_form("/logout")

    def test_unicode_password_is_preserved_in_full(self):
        """Count Unicode code points and verify the entire password at login."""
        password = "🌍" * 128
        self.assertEqual(self.register(password=password).status_code, 302)
        self.post_form("/logout")
        truncated = self.post_form("/login", {"username": "Markus", "password": password[:64]})
        self.assertEqual(truncated.status_code, 400)
        complete = self.post_form("/login", {"username": "Markus", "password": password})
        self.assertEqual(complete.status_code, 302)

    def test_failed_login_uses_same_message_and_preserves_username(self):
        """Invalid credentials cannot authenticate or reveal which field failed."""
        self.register()
        self.post_form("/logout")
        for username, password in [
            ("Markus", self.password.upper()),
            ("Unknown", self.password),
            ("' OR 1=1 --", self.password),
            ("Markus", "p" * 129),
            ("", ""),
        ]:
            with self.subTest(username=username):
                response = self.post_form("/login", {"username": username, "password": password})
                self.assertEqual(response.status_code, 400)
                self.assertIn("Incorrect username or password.", response.get_data(as_text=True))
                self.assertEqual(Page(response).passwords, {"password": ""})
                with self.client.session_transaction() as browser_session:
                    self.assertNotIn("user_id", browser_session)
        response = self.post_form("/login", {"username": "Markus", "password": "wrong"})
        self.assertIn('value="Markus"', response.get_data(as_text=True))

    def test_all_forms_reject_invalid_csrf(self):
        """Registration, login, and logout require the browser's own token."""
        for path in ("/register", "/login", "/logout"):
            for token in (None, "wrong", "ä"):
                with self.subTest(path=path, token=token):
                    self.client.get("/login")
                    data = {} if token is None else {"csrf_token": token}
                    self.assertEqual(self.client.post(path, data=data).status_code, 403)
        self.register()
        self.assertEqual(self.client.post("/logout").status_code, 403)
        with self.client.session_transaction() as browser_session:
            self.assertIn("user_id", browser_session)

    def test_registration_replaces_old_session_and_token(self):
        """Registration rotates CSRF and discards anonymous session data."""
        self.client.get("/login")
        with self.client.session_transaction() as browser_session:
            old_token = browser_session["csrf_token"]
            browser_session["unrelated"] = "old data"
        self.register()
        with self.client.session_transaction() as browser_session:
            self.assertNotEqual(browser_session["csrf_token"], old_token)
            self.assertNotIn("unrelated", browser_session)
        response = self.client.post("/logout", data={"csrf_token": old_token})
        self.assertEqual(response.status_code, 403)

    def test_session_renews_and_expires_after_seven_inactive_days(self):
        """Active browsing renews the cookie; seven idle days invalidate it."""
        now = int(time.time())
        day = 24 * 60 * 60
        self.assertEqual(app.permanent_session_lifetime, timedelta(days=7))
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=now):
            self.register()
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=now + 6 * day):
            response = self.client.get("/")
            self.assertIn("Log out", response.get_data(as_text=True))
            cookie = response.headers["Set-Cookie"]
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)
            self.assertIn("Expires=", cookie)
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=now + 12 * day):
            self.assertIn("Log out", self.client.get("/").get_data(as_text=True))
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=now + 20 * day):
            self.assertNotIn("Log out", self.client.get("/").get_data(as_text=True))

    def test_tampered_cookie_is_rejected(self):
        """Changing a signed cookie cannot create an authenticated session."""
        self.register()
        cookie_name = app.config["SESSION_COOKIE_NAME"]
        cookie = self.client.get_cookie(cookie_name).value
        payload, timestamp, signature = cookie.rsplit(".", 2)
        changed = ("A" if signature[0] != "A" else "B") + signature[1:]
        self.client.set_cookie(cookie_name, f"{payload}.{timestamp}.{changed}")
        self.assertNotIn("Log out", self.client.get("/").get_data(as_text=True))

    def test_signed_in_users_skip_account_forms(self):
        """Existing sessions return to the homepage instead of creating another account."""
        self.register()
        for path in ("/login", "/register"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, "/")

    def test_initialization_preserves_existing_accounts(self):
        """Repeating setup is safe for an existing database."""
        self.register()
        result = app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0)
        with app.app_context():
            self.assertEqual(db.query("SELECT username FROM users")[0]["username"], "Markus")

    def test_missing_secret_has_clear_error(self):
        """Do not silently run account forms without a signing key."""
        with patch.dict(app.config, SECRET_KEY=None):
            with self.assertRaisesRegex(RuntimeError, "Run init-db"):
                self.client.get("/login")


class AccountRecoveryTest(AccountCase):
    """Account return destinations and branded error recovery."""

    @patch.object(flights, "PAGE_SIZE", 1)
    def test_explore_header_preserves_filtered_page(self):
        """Both account links retain the applied search, including after a login retry."""
        with app.app_context():
            owner = users.create_user("Markus", self.password)
            values = dict.fromkeys(flights.FIELDS, "") | {
                "departure_date": "2025-01-01", "departure_code": "HEL", "arrival_code": "AMS",
                "airline": "A&B"}
            first = flights.save(values, owner)
            flights.save(values, owner)
        target = "/?page=2&airline=A%26B"
        links = Page(self.client.get(target)).links
        for path in ("/login", "/register"):
            link = next(urlsplit(link) for link in links if urlsplit(link).path == path)
            self.assertEqual(parse_qs(link.query), {"next": [target]})
        form = Page(self.client.get(next(link for link in links if link.startswith("/login?"))))
        retry = self.client.post(next(iter(form.csrf_tokens)), data=form.values | {
            "username": "Markus"})
        self.assertEqual(retry.status_code, 400)
        form = Page(retry)
        response = self.client.post(next(iter(form.csrf_tokens)), data=form.values | {
            "password": self.password})
        self.assertEqual(response.location, target)
        html = self.client.get(response.location).get_data(as_text=True)
        self.assertIn(f'id="flight-{first}"', html)

    def test_protected_page_returns_after_registration(self):
        """Follow a personal diary bookmark through login and registration."""
        target = "/my-flights?airline=A%26B&page=2"
        response = self.client.get(target)
        self.assertEqual(response.status_code, 302)
        login_url = urlsplit(response.location)
        self.assertEqual(login_url.path, "/login")
        self.assertEqual(parse_qs(login_url.query), {"next": [target]})
        login_page = Page(self.client.get(response.location))
        register_url = next(link for link in login_page.links if link.startswith("/register?"))
        form = Page(self.client.get(register_url))
        action = next(iter(form.csrf_tokens))
        response = self.client.post(action, data=form.values | {
            "username": "Markus", "password": self.password, "confirmation": self.password})
        self.assertEqual(response.location, target)

    def test_registration_notice_on_new_flight(self):
        """Show confirmation once when registration resumes the Add flight flow."""
        login_page = Page(self.client.get("/flights/new", follow_redirects=True))
        register_url = next(link for link in login_page.links if link.startswith("/register?"))
        form = Page(self.client.get(register_url))
        response = self.client.post(next(iter(form.csrf_tokens)), data=form.values | {
            "username": "Traveller", "password": self.password, "confirmation": self.password},
            follow_redirects=True)
        self.assertEqual(response.request.path, "/flights/new")
        page = response.get_data(as_text=True)
        self.assertLess(page.index("</nav>"), page.index(REGISTRATION_NOTICE))
        self.assertLess(page.index(REGISTRATION_NOTICE), page.index("Route and date</h1>"))
        self.assertEqual(page.count(REGISTRATION_NOTICE), 1)
        refreshed = self.client.get("/flights/new")
        self.assertNotIn(REGISTRATION_NOTICE, refreshed.get_data(as_text=True))

    def test_external_return_uses_homepage(self):
        """Account forms only redirect within Flightbook."""
        self.register()
        for target in ("https://example.org", "//example.org", "/\\example.org", "/%2fexample.org"):
            with self.subTest(target=target):
                response = self.client.get("/login", query_string={"next": target})
                self.assertEqual(response.location, "/")

    def test_branded_missing_page_and_expired_form_recovery(self):
        """A missing page links home and a stale registration can be reopened safely."""
        missing = self.client.get("/missing")
        self.assertEqual(missing.status_code, 404)
        self.assertIn(b"Flightbook", missing.data)
        self.assertIn("/", Page(missing).links)
        expired = self.client.post("/register", data={"username": "Traveller"})
        self.assertEqual(expired.status_code, 403)
        self.assertIn(b"Form expired", expired.data)
        self.assertIn("/register", Page(expired).links)

    def test_malformed_request_and_large_form_recovery(self):
        """Invalid search requests link home, and oversized forms can be reopened."""
        malformed = self.client.get("/?find=invalid")
        self.assertEqual(malformed.status_code, 400)
        self.assertIn(b"Flightbook", malformed.data)
        self.assertIn("/", Page(malformed).links)
        oversized = self.client.post("/register", data={"username": "x" * (128 * 1024)})
        self.assertEqual(oversized.status_code, 413)
        self.assertIn(b"Form too large", oversized.data)
        self.assertIn("/register", Page(oversized).links)
