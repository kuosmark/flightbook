"""Public flight comments, validation, and author/moderator authorization."""

from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from html_helpers import Page, csrf_token
from database_helpers import temporary_database
from app import app
import comments
import db
import flights
import users


class CommentCase(unittest.TestCase):
    """Exercise comment requests against a real isolated SQLite diary."""

    def setUp(self):
        self.enterContext(temporary_database())
        with app.app_context():
            self.owner = users.create_user("FlightOwner", "a long test password")
            self.author = users.create_user("CommentAuthor", "a long test password")
            self.other = users.create_user("OtherTraveller", "a long test password")
            values = dict.fromkeys(flights.FIELDS, "") | {
                "departure_date": "2025-01-01", "departure_code": "HEL", "arrival_code": "AMS"}
            self.flight_id = flights.save(values, self.owner)
            self.other_flight_id = flights.save(values, self.other)
        self.client = app.test_client()
        self.path = f"/flights/{self.flight_id}"
        self.sign_in(self.author)

    def sign_in(self, user_id):
        """Switch the actor while retaining a valid token for authorization tests."""
        with self.client.session_transaction() as session:
            session.clear()
            identity = {"user_id": user_id} if user_id is not None else {}
            session.update(csrf_token="token", **identity)

    def post(self, path, **values):
        """Submit a request with a valid CSRF token unless explicitly overridden."""
        return self.client.post(path, data={"csrf_token": "token"} | values)

    def add(self, body="An original comment.", flight_id=None):
        """Create through the public endpoint and return the stored comment ID."""
        target = flight_id or self.flight_id
        response = self.post(f"/flights/{target}/comments", body=body)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, f"/flights/{target}")
        with app.app_context():
            return db.query("SELECT id FROM comments ORDER BY id DESC LIMIT 1")[0]["id"]

    def rows(self):
        """Read persisted values independently of the comment implementation."""
        with app.app_context():
            return [dict(row) for row in db.query(
                "SELECT id, flight_id, user_id, body, created_at FROM comments ORDER BY id")]


class CommentsTest(CommentCase):
    """Public comments and author or flight-owner permissions."""

    def test_public_read_links_timestamp_and_oldest_first(self):
        """Guests see author attribution and chronological comments for this flight only."""
        first = self.add("Posted first, dated later.")
        second = self.add("Posted second, dated earlier.")
        third = self.add("Same timestamp, later ID.")
        self.add("Another flight's private fixture marker.", self.other_flight_id)
        with app.app_context():
            db.execute("UPDATE comments SET created_at = ? WHERE id = ?",
                       ["2025-01-03 12:34:56", first])
            for comment_id in (second, third):
                db.execute("UPDATE comments SET created_at = ? WHERE id = ?",
                           ["2025-01-02 12:34:56", comment_id])
        self.sign_in(None)
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertLess(page.index("Posted second"), page.index("Same timestamp"))
        self.assertLess(page.index("Same timestamp"), page.index("Posted first"))
        self.assertIn("/travellers/CommentAuthor", Page(response).links)
        self.assertIn("2025-01-02", page)
        self.assertIn("12:34", page)
        self.assertIn("UTC", page)
        self.assertNotIn("Another flight's private fixture marker.", page)
        self.assertNotIn("body", Page(response).values)

    def test_create_uses_session_author_and_current_utc_time(self):
        """Forged ownership fields cannot impersonate another commenter."""
        before = datetime.now(timezone.utc).replace(microsecond=0)
        response = self.post(self.path + "/comments", body="Hello", user_id=self.owner,
                             flight_id=self.other_flight_id)
        self.assertEqual(response.status_code, 302)
        row = self.rows()[0]
        self.assertEqual((row["user_id"], row["flight_id"], row["body"]),
                         (self.author, self.flight_id, "Hello"))
        created = datetime.fromisoformat(row["created_at"]).replace(tzinfo=timezone.utc)
        self.assertLessEqual(before, created)
        self.assertLessEqual(created, datetime.now(timezone.utc))

    def test_flight_deleted_while_posting_returns_not_found(self):
        """Deletion between lookup and insertion leaves no comment behind."""
        create = comments.create

        def delete_then_create(flight_id, user_id, body):
            flights.delete(flight_id, self.owner)
            return create(flight_id, user_id, body)

        with patch.object(comments, "create", side_effect=delete_then_create):
            response = self.post(self.path + "/comments", body="Great flight.")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.rows(), [])

    def test_create_validation_preserves_draft(self):
        """Blank and oversized submissions do not insert comments or discard text."""
        for body in ("", " \t\n ", "界" * 2001):
            with self.subTest(body_length=len(body)):
                response = self.post(self.path + "/comments", body=body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(Page(response).values["body"], body)
                self.assertEqual(self.rows(), [])
        self.assertEqual(self.post(self.path + "/comments").status_code, 400)

    def test_character_boundary_and_browser_newlines(self):
        """Unicode characters and normalized textarea line breaks count once each."""
        self.add("界" * 2000)
        body = "x" * 999 + "\r\n" + "y" * 1000
        self.add(body)
        self.assertEqual(self.rows()[-1]["body"], body.replace("\r\n", "\n"))

    def test_null_characters_return_validation_errors(self):
        """Malformed text cannot trigger SQLite errors or change an existing comment."""
        comment_id = self.add()
        before = self.rows()
        for path in (self.path + "/comments", f"/comments/{comment_id}/edit"):
            for body in ("\x00Hello", "Hello\x00world"):
                with self.subTest(path=path, body=body):
                    response = self.post(path, body=body)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("Remove null characters", response.get_data(as_text=True))
                    self.assertRegex(response.data, rb"<textarea[^>]* autofocus")
                    self.assertEqual(Page(response).values["body"], body)
                    self.assertEqual(self.rows(), before)

    def test_comment_html_is_escaped_and_line_breaks_retained(self):
        """Comment markup remains inert both on the flight and in edit controls."""
        body = '<script>alert("hello")</script>\nSecond line & more'
        comment_id = self.add(body)
        response = self.client.get(self.path)
        page = response.get_data(as_text=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertIn("\nSecond line &amp; more", page)
        edit = self.client.get(f"/comments/{comment_id}/edit")
        self.assertEqual(Page(edit).values["body"], body)
        self.assertNotIn("<script>", edit.get_data(as_text=True))

    def test_author_can_edit_without_changing_attribution(self):
        """Editing changes only the body and returns to its flight."""
        comment_id = self.add()
        before = self.rows()[0]
        path = f"/comments/{comment_id}/edit"
        form = self.client.get(path)
        self.assertEqual(form.status_code, 200)
        self.assertEqual(Page(form).values["body"], before["body"])
        response = self.post(path, body="Updated\ncomment", user_id=self.other,
                             flight_id=self.other_flight_id)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response.location).path, self.path)
        self.assertEqual(self.rows(), [before | {"body": "Updated\ncomment"}])

    def test_comment_deleted_during_edit_returns_not_found(self):
        """The flight owner can remove a comment after the author starts saving it."""
        comment_id = self.add()
        update = comments.update

        def delete_then_update(comment_id, user_id, body):
            comments.delete(comment_id, self.owner)
            return update(comment_id, user_id, body)

        with patch.object(comments, "update", side_effect=delete_then_update):
            response = self.post(f"/comments/{comment_id}/edit", body="Updated")
        self.assertEqual(response.status_code, 404)
        self.assertIn(b"Page not found", response.data)
        self.assertEqual(self.rows(), [])

    def test_discussion_actions_keep_history_and_page(self):
        """Rendered comment actions retain the traveller, filter and page on every return."""
        with app.app_context():
            values = dict(flights.get_flight(self.flight_id))
            for _ in range(flights.PAGE_SIZE):
                flights.save(values, self.owner)
        history = "/travellers/FlightOwner?page=2&from=HEL"
        detail = next(link for link in Page(self.client.get(history)).links
                      if urlsplit(link).path == self.path)
        page = Page(self.client.get(detail))
        create = next(action for action in page.csrf_tokens if action.startswith(self.path))
        error = self.post(create, body=" ")
        self.assertEqual(error.status_code, 400)
        back = next(link for link in page.links if urlsplit(link).fragment.startswith("flight-"))
        self.assertIn(back, Page(error).links)
        created = self.post(create, body="On the way home.")
        comment_id = self.rows()[0]["id"]
        comment_url = f"{detail}#comment-{comment_id}"
        self.assertEqual(created.location, comment_url)
        page = Page(self.client.get(created.location))
        for action in ("edit", "delete"):
            path = next(link for link in page.links
                        if urlsplit(link).path == f"/comments/{comment_id}/{action}")
            self.assertIn(comment_url, Page(self.client.get(path)).links)
            if action == "edit":
                invalid = self.post(path, body=" ")
                self.assertIn(comment_url, Page(invalid).links)
                self.assertEqual(self.post(path, body="Edited").location, comment_url)
            else:
                deleted = self.post(path)
                self.assertEqual(deleted.location, detail + "#comments")
                self.assertIn(back, Page(self.client.get(deleted.location)).links)

    def test_edit_validation_preserves_stored_value_and_draft(self):
        """An invalid edit keeps the submitted draft while leaving the database unchanged."""
        comment_id = self.add()
        before = self.rows()
        for body in ("", " \n\t ", "x" * 2001):
            with self.subTest(body_length=len(body)):
                response = self.post(f"/comments/{comment_id}/edit", body=body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(Page(response).values["body"], body)
                self.assertEqual(self.rows(), before)

    def test_ownership_controls_match_server_permissions(self):
        """Only the author edits; the author and flight owner can delete."""
        comment_id = self.add()
        before = self.rows()
        edit_path = f"/comments/{comment_id}/edit"
        delete_path = f"/comments/{comment_id}/delete"
        for actor, can_edit, can_delete in ((self.author, True, True),
                                           (self.owner, False, True),
                                           (self.other, False, False), (None, False, False)):
            with self.subTest(actor=actor):
                self.sign_in(actor)
                page = Page(self.client.get(self.path))
                self.assertEqual(edit_path in page.links, can_edit)
                self.assertEqual(delete_path in page.links, can_delete)
                denied_get = 302 if actor is None else 403
                denied = 401 if actor is None else 403
                self.assertEqual(self.client.get(edit_path).status_code,
                                 200 if can_edit else denied_get)
                self.assertEqual(self.client.get(delete_path).status_code,
                                 200 if can_delete else denied_get)
                if not can_edit:
                    self.assertEqual(self.post(edit_path, body="Forged").status_code, denied)
                if not can_delete:
                    self.assertEqual(self.post(delete_path).status_code, denied)
                self.assertEqual(self.rows(), before)

    def test_author_and_flight_owner_can_confirm_deletion(self):
        """Confirmation GET is harmless and either authorized actor can POST removal."""
        for actor in (self.author, self.owner):
            with self.subTest(actor=actor):
                self.sign_in(self.author)
                comment_id = self.add()
                self.sign_in(actor)
                path = f"/comments/{comment_id}/delete"
                form = self.client.get(path)
                self.assertEqual(form.status_code, 200)
                self.assertIn(b"An original comment.", form.data)
                self.assertEqual(len(self.rows()), 1)
                response = self.post(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response.location).path, self.path)
                self.assertEqual(self.rows(), [])
                self.assertIn(b"Comment deleted.", self.client.get(response.location).data)
                self.assertNotIn(b"Comment deleted.", self.client.get(self.path).data)

    def test_every_mutating_form_has_csrf_protection(self):
        """Missing or wrong tokens cannot create, edit, or delete persisted comments."""
        comment_id = self.add()
        before = self.rows()
        create_path = self.path + "/comments"
        self.assertEqual(csrf_token(self.client.get(self.path), create_path), "token")
        for action in ("edit", "delete"):
            form = self.client.get(f"/comments/{comment_id}/{action}")
            self.assertEqual(csrf_token(form), "token")
        for path in (create_path, f"/comments/{comment_id}/edit",
                     f"/comments/{comment_id}/delete"):
            for token in (None, "wrong"):
                with self.subTest(path=path, token=token):
                    data = {"body": "Forged"}
                    if token is not None:
                        data["csrf_token"] = token
                    self.assertEqual(self.client.post(path, data=data).status_code, 403)
                    self.assertEqual(self.rows(), before)

    def test_guests_cannot_post_and_missing_ids_are_safe(self):
        """Authentication precedes lookup and oversized integer IDs never reach SQLite."""
        for actor, expected in ((self.author, 404), (None, 401)):
            self.sign_in(actor)
            for missing_id in (999999, 2**100):
                with self.subTest(actor=actor, missing_id=missing_id):
                    self.assertEqual(self.post(f"/flights/{missing_id}/comments",
                                               body="Hello").status_code, expected)
                    for action in ("edit", "delete"):
                        path = f"/comments/{missing_id}/{action}"
                        self.assertEqual(self.client.get(path).status_code,
                                         302 if actor is None else expected)
                        self.assertEqual(self.post(path, body="Hello").status_code, expected)
        self.assertEqual(self.post(self.path + "/comments", body="Hello").status_code, 401)

    def test_flight_deletion_cascades_only_its_comments(self):
        """Deleting a flight removes its comments but keeps another flight's discussion."""
        self.add()
        other_id = self.add("Keep this comment.", self.other_flight_id)
        self.sign_in(self.owner)
        response = self.post(self.path + "/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"Flight deleted.", self.client.get(response.location).data)
        rows = self.rows()
        self.assertEqual([row["id"] for row in rows], [other_id])
        self.assertEqual(rows[0]["body"], "Keep this comment.")

    def test_deleted_comment_links_stay_deleted(self):
        """A new comment cannot take over a deleted comment's edit or delete URL."""
        deleted = self.add()
        self.assertEqual(self.post(f"/comments/{deleted}/delete").status_code, 302)
        self.assertNotEqual(self.add(), deleted)
        for action in ("edit", "delete"):
            self.assertEqual(self.client.get(f"/comments/{deleted}/{action}").status_code, 404)

    def test_schema_upgrade_is_repeatable(self):
        """Existing installations gain comments without losing accounts or flights."""
        with app.app_context():
            db.execute("DROP TABLE IF EXISTS comments")
            db.init_db()
            db.init_db()
            self.assertEqual(len(db.query("SELECT id FROM users")), 3)
            self.assertEqual(len(db.query("SELECT id FROM flights")), 2)
        self.add("Comment after upgrade.")


class CommentRecoveryTest(CommentCase):
    """Return readers to the discussion after sign-in or an expired submission."""

    def test_login_to_comment_returns_to_the_discussion(self):
        """Only Log in to comment targets the comment field, even after a retry."""
        self.sign_in(None)
        target = self.path + "?page=2&airline=A%26B"
        page = Page(self.client.get(target))
        header, discussion = [link for link in page.links if link.startswith("/login?")]
        self.assertEqual(parse_qs(urlsplit(header).query), {"next": [target]})
        self.assertIn(header.replace("/login?", "/register?", 1), page.links)
        form = Page(self.client.get(discussion))
        action = next(iter(form.csrf_tokens))
        retry = self.client.post(action, data=form.values | {"username": "CommentAuthor"})
        self.assertEqual(retry.status_code, 400)
        form = Page(retry)
        action = next(iter(form.csrf_tokens))
        response = self.client.post(action, data=form.values | {"password": "a long test password"})
        destination = urlsplit(response.location)
        self.assertEqual(destination.path, self.path)
        self.assertEqual(parse_qs(destination.query), {"airline": ["A&B"], "page": ["2"]})
        self.assertEqual(destination.fragment, "comment-body")
        self.assertIn(b'id="comment-body"', self.client.get(response.location).data)
        self.assertEqual(self.rows(), [])

    def register_from_discussion(self):
        """Create an account from the comment prompt and return the redirect target."""
        self.sign_in(None)
        page = Page(self.client.get(self.path))
        login = [link for link in page.links if link.startswith("/login?")][-1]
        links = Page(self.client.get(login)).links
        register = next(link for link in links if link.startswith("/register?"))
        form = Page(self.client.get(register))
        password = "a long test password"
        response = self.client.post(next(iter(form.csrf_tokens)), data=form.values | {
            "username": "NewReader", "password": password, "confirmation": password})
        self.assertEqual(response.location, self.path + "#comment-body")
        return response.location

    def test_registration_to_comment_shows_notice_by_form(self):
        """A reader creating an account sees the confirmation at the comment form."""
        target = self.register_from_discussion()
        html = self.client.get(target).get_data(as_text=True)
        self.assertEqual(html.count("Account created."), 1)
        self.assertLess(html.index('id="comments"'), html.index("Account created."))
        self.assertLess(html.index("Account created."), html.index('id="comment-body"'))
        self.assertNotIn(b"Account created.", self.client.get(self.path).data)

    def test_registration_notice_survives_a_deleted_destination(self):
        """A missing flight must not hide a successful registration."""
        target = self.register_from_discussion()
        with app.app_context():
            flights.delete(self.flight_id, self.owner)
        response = self.client.get(target)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data.count(b"Account created."), 1)
        self.assertNotIn(b"Account created.", self.client.get("/").data)

    def test_expired_comment_links_back_to_discussion(self):
        """Expired or unsigned comment submissions have a safe path back."""
        expired = self.client.post(self.path + "/comments", data={"body": "Draft"})
        self.assertEqual(expired.status_code, 403)
        self.assertIn(self.path + "#comments", Page(expired).links)
        self.sign_in(None)
        response = self.post(self.path + "/comments", body="Draft")
        self.assertEqual(response.status_code, 401)
        self.assertIn(b"Flightbook", response.data)
        self.assertEqual(self.rows(), [])
