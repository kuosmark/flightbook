"""Flight CRUD, ownership, reference data, and pagination integration tests."""

from datetime import date, timedelta
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from html_helpers import Page, csrf_token

from database_helpers import temporary_database
from app import app
import db
import flights
import users


def flight_paths(links):
    """Read entry paths independently of their return context."""
    paths = [urlsplit(link).path for link in links]
    return [path for path in paths
            if path.startswith("/flights/") and path.removeprefix("/flights/").isdigit()]


def check_return_link(test, links, route, filters, page_number):
    """Follow a result and its back link as rendered in a filtered list."""
    detail = next(link for link in links if flight_paths([link]))
    target = urlsplit(detail).path.rsplit("/", 1)[1]
    back = next(urlsplit(link) for link in Page(test.client.get(detail)).links
                if urlsplit(link).fragment == f"flight-{target}")
    test.assertEqual(back.path, route)
    params = {key: [value] for key, value in filters.items()}
    if page_number != 1:
        params["page"] = [str(page_number)]
    test.assertEqual(parse_qs(back.query), params)
    test.assertIn(f'id="flight-{target}"', test.client.get(back.geturl()).get_data(as_text=True))


# Each public test method exercises a separate flight behavior.
# pylint: disable-next=too-many-public-methods
class FlightsTest(unittest.TestCase):
    """Exercise flight requests against an isolated database."""

    def setUp(self):
        self.enterContext(temporary_database())
        with app.app_context():
            self.owner = users.create_user("Traveller", "a long test password")
            self.other = users.create_user("Another", "a long test password")
        self.client = app.test_client()
        self.sign_in(self.owner)
        self.values = dict.fromkeys(flights.FIELDS, "")
        self.values.update(departure_date="2025-01-15", departure_code="HEL", arrival_code="AMS")

    def sign_in(self, user_id):
        """Choose a test account without bypassing request authorization."""
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
            if user_id is not None:
                browser_session["user_id"] = user_id
            browser_session["csrf_token"] = "test-token"

    def post(self, path, values=None):
        """Submit a CSRF-protected form."""
        return self.client.post(path, data={"csrf_token": "test-token", **(values or {})})

    def _submit_rendered_form(self, path, values=None):
        """Submit the token actually rendered in an accessible flight form."""
        response = self.client.get(path)
        token = csrf_token(response)
        return self.client.post(path, data={"csrf_token": token, **(values or {})})

    def create(self, **changes):
        """Create an entry and return its detail URL."""
        values = self.values | changes
        preview = self._submit_rendered_form("/flights/new", values | {"action": "continue"})
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Change route or date", preview.data)
        response = self.client.post("/flights/new", data=values | {
            "action": "save", "csrf_token": csrf_token(preview)})
        self.assertEqual(response.status_code, 302)
        return response.location

    def test_filters_hidden_for_empty_lists_but_available_for_searches(self):
        """Hide unused search controls without trapping an empty or invalid search."""
        for route in ("/", "/travellers/Traveller"):
            for query in ("", "?filter=1"):
                page = self.client.get(route + query)
                heading = b"No flights shared yet" if route == "/" else b"No flights yet"
                self.assertIn(heading, page.data)
                self.assertNotIn(b"Filter flights", page.data)
        self.sign_in(self.other)
        self.create(airline="Finnair")
        self.sign_in(self.owner)
        self.assertNotIn(b"Filter flights", self.client.get("/travellers/Traveller").data)
        self.assertIn(b"Filter flights", self.client.get("/").data)
        self.create(airline="Finnair")
        for route in ("/", "/travellers/Traveller"):
            page = self.client.get(route + "?airline=Missing")
            self.assertIn(b"No flights match these filters.", page.data)
            self.assertIn(b'<details class="flight-filters" open>', page.data)
            self.assertIn("Clear", page.get_data(as_text=True))
            invalid = self.client.get(route + "?from=INVALID")
            self.assertEqual(invalid.status_code, 400)
            self.assertIn(b'<details class="flight-filters" open>', invalid.data)
            opened = self.client.get(route + "?filter=1")
            self.assertIn(b'<details class="flight-filters" open>', opened.data)

    def test_route_link_names_distinguish_repeated_flights(self):
        """Include dates on both lists and identify travellers on Explore."""
        self.create()
        with app.app_context():
            flights.save(self.values | {"departure_date": "2025-01-16"}, self.other)
        explore = self.client.get("/").get_data(as_text=True)
        self.assertIn('aria-label="HEL → AMS, 15 Jan 2025, by Traveller"', explore)
        self.assertIn('aria-label="HEL → AMS, 16 Jan 2025, by Another"', explore)
        profile = self.client.get("/travellers/Traveller").get_data(as_text=True)
        self.assertIn('aria-label="HEL → AMS, 15 Jan 2025"', profile)

    def test_flight_deleted_during_edit_returns_not_found(self):
        """An edit cannot redirect to a flight removed after the ownership check."""
        path = self.create()
        save = flights.save

        def delete_then_save(values, user_id, flight_id):
            flights.delete(flight_id, user_id)
            return save(values, user_id, flight_id)

        with patch.object(flights, "save", side_effect=delete_then_save):
            response = self.post(path + "/edit", self.values | {"action": "save"})
        self.assertEqual(response.status_code, 404)

    def test_create_edit_delete_and_public_visibility(self):
        """Round-trip all fields, preserve ownership, and confirm before deletion."""
        path = self.create(departure_code=" hel ", arrival_code="ams", airline="Finnair",
                           flight_number="ay123", aircraft="Airbus A350", seat="12a",
                           cabin_id="3", purpose_id="7", user_id=str(self.other))
        page = self.client.get(path).get_data(as_text=True)
        for text in ("Helsinki Vantaa Airport", "Amsterdam Airport Schiphol", "AY123", "12A",
                     "Finnair", "Business", "Other", "Traveller", "Airbus A350", "2025-01-15"):
            self.assertIn(text, page)
        edit_values = Page(self.client.get(path + "/edit")).values
        expected = self.values | {"airline": "Finnair", "flight_number": "AY123",
                                  "aircraft": "Airbus A350", "seat": "12A",
                                  "cabin_id": "3", "purpose_id": "7"}
        self.assertEqual({field: edit_values.get(field) for field in flights.FIELDS}, expected)
        for route, public in (("/", True), ("/travellers/Traveller", False)):
            listing = self.client.get(route)
            self.assertIn(b">15 Jan 2025</time>", listing.data)
            self.assertIn(b"Finnair AY123", listing.data)
            self.assertEqual(b"by " in listing.data, public)
        guest = app.test_client()
        self.assertEqual(guest.get(path).status_code, 200)
        self.assertIn(path, guest.get("/").get_data(as_text=True))
        self.assertNotIn("Edit flight", guest.get(path).get_data(as_text=True))
        response = self._submit_rendered_form(
            path + "/edit", self.values | {"airline": "Updated airline", "action": "save"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("Updated airline", self.client.get(path).get_data(as_text=True))
        self.assertEqual(self.client.get(path + "/delete").status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self._submit_rendered_form(path + "/delete").status_code, 302)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_deleted_flight_link_stays_deleted(self):
        """A bookmarked flight URL cannot become a link to a new entry."""
        deleted = self.create()
        self.assertEqual(self.post(deleted + "/delete").status_code, 302)
        replacement = self.create()
        self.assertNotEqual(deleted, replacement)
        self.assertEqual(self.client.get(deleted).status_code, 404)
        self.assertEqual(self.client.get(replacement).status_code, 200)

    def test_edit_preserves_originating_list(self):
        """Cancel and save return to the same flight and keep its history back link."""
        path = self.create(airline="A&B")
        for source in ("/", "/travellers/Traveller"):
            listing = Page(self.client.get(source, query_string={"from": "HEL", "airline": "&"}))
            detail = next(link for link in listing.links if urlsplit(link).path == path)
            page = Page(self.client.get(detail))
            back = next(link for link in page.links
                        if urlsplit(link).fragment.startswith("flight-"))
            edit = next(link for link in page.links if urlsplit(link).path == path + "/edit")
            delete = next(link for link in page.links if urlsplit(link).path == path + "/delete")
            self.assertIn(detail, Page(self.client.get(delete)).links)
            form = Page(self.client.get(edit))
            self.assertIn(detail, form.links)
            invalid = self.post(edit, form.values | {"departure_code": "?", "action": "save"})
            self.assertEqual(invalid.status_code, 400)
            self.assertIn(detail, Page(invalid).links)
            saved = self.post(edit, form.values | {"seat": "21A", "action": "save"})
            self.assertEqual(saved.location, detail)
            self.assertIn(back, Page(self.client.get(saved.location)).links)

    @patch.object(flights, "PAGE_SIZE", 2)
    def test_cancel_add_from_each_list_and_form_step(self):
        """Cancel returns to the same filtered page from either step of Add flight."""
        filters = {"from": "HEL", "to": "AMS", "airline": "A&B", "flight_number": "AY123"}
        with app.app_context():
            for _ in range(3):
                flights.save(self.values | {"airline": "A&B", "flight_number": "AY123"}, self.other)
        for source in ("/", "/travellers/Another"):
            query = filters | {"page": "2"}
            listing = Page(self.client.get(source, query_string=query))
            add = next(link for link in listing.links if urlsplit(link).path == "/flights/new")
            route = self.client.get(add)
            details = self._submit_rendered_form(add, self.values | {"action": "continue"})
            for name, step in (("route", route), ("details", details)):
                with self.subTest(source=source, step=name):
                    cancel = urlsplit(Page(step).links[-1])
                    self.assertEqual(cancel.path, source)
                    self.assertEqual(parse_qs(cancel.query), {k: [v] for k, v in query.items()})
                    self.assertEqual(cancel.fragment, "history-heading" if source != "/" else "")
                    self.assertEqual(flight_paths(Page(self.client.get(cancel.geturl())).links),
                                     flight_paths(listing.links))

    @patch.object(flights, "PAGE_SIZE", 2)
    def test_delete_returns_to_remaining_filtered_page(self):
        """Stay on page two until its final match is deleted, in Explore and a profile."""
        for source, airline in (("/", "A&B"), ("/travellers/Traveller", "Finnair")):
            with app.app_context():
                for _ in range(4):
                    flights.save(self.values | {"airline": airline}, self.owner)
                if source != "/":
                    flights.save(self.values | {"airline": airline}, self.other)
            for count in (3, 2):
                with self.subTest(source=source, remaining=count):
                    query = {"from": "HEL", "airline": airline, "page": "2"}
                    listing = Page(self.client.get(source, query_string=query))
                    detail = next(link for link in listing.links if flight_paths([link]))
                    delete = next(link for link in Page(self.client.get(detail)).links
                                  if urlsplit(link).path.endswith("/delete"))
                    result = self._submit_rendered_form(delete)
                    self.assertEqual(result.status_code, 302)
                    target = urlsplit(result.location)
                    self.assertEqual(target.path, source)
                    if count <= 2:
                        del query["page"]
                    self.assertEqual(parse_qs(target.query), {k: [v] for k, v in query.items()})
                    returned = self.client.get(result.location)
                    self.assertEqual(returned.status_code, 200)
                    self.assertIn(b"Flight deleted.", returned.data)
                    self.assertNotIn(urlsplit(detail).path, flight_paths(Page(returned).links))

    @patch.object(flights, "PAGE_SIZE", 1)
    def test_delete_on_unfiltered_explore_stays_in_explore(self):
        """Dropping the page parameter must still lead back to Explore, even when empty."""
        self.create()
        self.create()
        for source in ("/?page=2", "/"):
            listing = Page(self.client.get(source))
            detail = next(link for link in listing.links if flight_paths([link]))
            delete = next(link for link in Page(self.client.get(detail)).links
                          if urlsplit(link).path.endswith("/delete"))
            result = self._submit_rendered_form(delete)
            self.assertEqual(result.location, "/")
            returned = self.client.get(result.location)
            self.assertIn(b"Flight deleted.", returned.data)
        self.assertIn(b"No flights shared yet", returned.data)

    def test_delete_newly_saved_flight_returns_to_own_profile(self):
        """A detail page opened after creation has no originating list."""
        detail = self.create()
        delete = next(link for link in Page(self.client.get(detail)).links
                      if urlsplit(link).path.endswith("/delete"))
        result = self._submit_rendered_form(delete)
        self.assertEqual(urlsplit(result.location).path, "/travellers/Traveller")

    def test_detail_drops_invalid_history_parameters(self):
        """Keep valid filters while discarding a mismatched traveller or unsupported values."""
        path = self.create()
        page = Page(self.client.get(path, query_string={
            "traveller": "Another", "page": "1000001", "from": "invalid",
            "airline": "A&B", "unrelated": "ignore"}))
        self.assertIn(path + "/edit?airline=A%26B", page.links)
        self.assertIn("/?airline=A%26B#flight-" + path.split("/")[-1], page.links)

    def test_edit_removing_last_match_keeps_history_reachable(self):
        """If an edit empties the last page, return to the remaining filtered history."""
        path = self.create(airline="Finnair")
        with app.app_context():
            for _ in range(flights.PAGE_SIZE):
                flights.save(self.values | {"airline": "Finnair"}, self.owner)
        history = "/travellers/Traveller?airline=Finnair&page=2"
        detail = next(link for link in Page(self.client.get(history)).links
                      if urlsplit(link).path == path)
        edit = next(link for link in Page(self.client.get(detail)).links
                    if urlsplit(link).path == path + "/edit")
        form = Page(self.client.get(edit))
        saved = self.post(edit, form.values | {"airline": "Other", "action": "save"})
        back = next(link for link in Page(self.client.get(saved.location)).links
                    if urlsplit(link).path == "/travellers/Traveller" and urlsplit(link).query)
        self.assertEqual(urlsplit(back).path, "/travellers/Traveller")
        self.assertEqual(parse_qs(urlsplit(back).query), {"airline": ["Finnair"]})
        self.assertEqual(urlsplit(back).fragment, "history-heading")
        history = self.client.get(back)
        self.assertEqual(history.status_code, 200)
        self.assertIn(b'id="history-heading"', history.data)

    def test_other_users_and_guests_cannot_modify_entries(self):
        """Reject direct URLs and forged POSTs, not just hide controls."""
        path = self.create(review="Original review", overall_rating="4")
        flight_id = int(path.rsplit("/", 1)[1])
        with app.app_context():
            original = dict(flights.get_flight(flight_id))
        forged = self.values | {"action": "save", "airline": "Forged airline",
                                "review": "Forged review", "overall_rating": "1",
                                "user_id": str(self.other)}
        for user_id, status in ((self.other, 403), (None, 401)):
            self.sign_in(user_id)
            for action in ("edit", "delete"):
                self.assertEqual(self.client.get(path + "/" + action).status_code,
                                 302 if user_id is None else status)
                self.assertEqual(self.post(path + "/" + action, forged).status_code, status)
                with app.app_context():
                    self.assertEqual(dict(flights.get_flight(flight_id)), original)
        self.assertEqual(self.post("/flights/new", self.values).status_code, 401)
        self.assertEqual(self.client.get("/my-flights").status_code, 302)
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_write_requests_require_csrf(self):
        """No flight mutation accepts missing or incorrect tokens."""
        path = self.create()
        for target in ("/flights/new", path + "/edit", path + "/delete"):
            for token in ("", "wrong"):
                response = self.client.post(target, data=self.values | {"csrf_token": token})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_departure_date_and_year_filter_boundaries(self):
        """Both ends of the diary's date range can be saved and found by year."""
        today = date.today()
        for departure in ("1900-01-01", today.isoformat()):
            with self.subTest(departure=departure):
                path = self.create(departure_date=departure)
                response = self.client.get("/", query_string={"year": departure[:4]})
                self.assertEqual(response.status_code, 200)
                self.assertIn(path, flight_paths(Page(response).links))
        for year in (1899, today.year + 1):
            with self.subTest(year=year):
                response = self.client.get("/", query_string={"year": str(year)})
                self.assertEqual(response.status_code, 400)
                self.assertIn(f"Enter a year between 1900 and {today.year}.",
                              response.get_data(as_text=True))

    def test_invalid_fields_do_not_create_flights(self):
        """Validate real dates, strict codes, lengths, and category types."""
        cases = [
            ("departure_date", "2025-02-30"), ("departure_date", "20250115"),
            ("departure_date", "1899-12-31"),
            ("departure_date", (date.today() + timedelta(days=1)).isoformat()),
            ("departure_code", "HÉL"), ("arrival_code", "AM"), ("departure_code", ""),
            ("flight_number", "ay 1 23"), ("flight_number", "AY 123"),
            ("flight_number", "1234"), ("flight_number", "AY12345"),
            ("seat", "0A"), ("seat", "12 AB"), ("seat", "1000A"),
            ("airline", "a" * 101), ("aircraft", "a" * 101),
            ("cabin_id", "5"), ("purpose_id", "1"), ("purpose_id", "999"),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                response = self.post("/flights/new", self.values | {field: value, "action": "save"})
                self.assertEqual(response.status_code, 400)
                self.assertIn('role="alert"', response.get_data(as_text=True))
        with app.app_context():
            self.assertEqual(db.query("SELECT COUNT(*) AS count FROM flights")[0]["count"], 0)

    def test_invalid_create_and_edit_preserve_values(self):
        """Errors retain entered text and choices without inserting or updating a flight."""
        path = self.create(airline="Original airline")
        with app.app_context():
            original = dict(flights.get_flight(int(path.rsplit("/", 1)[1])))
        values = self.values | {"departure_date": "2024-03-12", "departure_code": "LHR",
                                "airline": "Unsaved & airline", "aircraft": "Airbus A321",
                                "flight_number": "AY 123", "seat": "14C",
                                "cabin_id": "3", "purpose_id": "7"}
        for target in ("/flights/new", path + "/edit"):
            with self.subTest(target=target):
                response = self._submit_rendered_form(target, values | {"action": "save"})
                self.assertEqual(response.status_code, 400)
                self.assertIn('role="alert"', response.get_data(as_text=True))
                rendered = Page(response).values
                self.assertEqual({field: rendered.get(field) for field in flights.FIELDS}, values)
                with app.app_context():
                    self.assertEqual(dict(flights.get_flight(original["id"])), original)
                    count = db.query("SELECT COUNT(*) AS count FROM flights")[0]["count"]
                    self.assertEqual(count, 1)

    def test_escaped_text(self):
        """Free-text details are escaped when displayed."""
        path = self.create(airline="<script>alert(1)</script>",
                           flight_number="U2123A", seat="999Z")
        page = self.client.get(path).get_data(as_text=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)

    def test_import_is_repeatable_and_preserves_flights(self):
        """Real snapshot imports safely without overwriting accounts or flights."""
        path = self.create()
        with app.app_context():
            db.init_db()
            count = db.query("SELECT COUNT(*) AS count FROM airports")[0]["count"]
            self.assertEqual(count, 9052)
            self.assertEqual(len(flights.choices("cabin")), 4)
            self.assertEqual(len(flights.choices("purpose")), 3)
        self.assertEqual(self.client.get(path).status_code, 200)
        page = self.client.get("/flights/new").get_data(as_text=True)
        self.assertIn("Find airport", page)
        self.assertNotIn("<datalist", page)

    def test_pagination_and_personal_order(self):
        """Public feed orders additions; personal history orders flight dates."""
        with app.app_context():
            ids = [flights.save(self.values | {"airline": f"Carrier-{number:02d}"}, self.owner)
                   for number in range(21)]
            older = flights.save(self.values | {"departure_date": "2020-01-01"}, self.owner)
            other = flights.save(self.values, self.other)
        histories = {
            "/": [other, older, *reversed(ids)],
            "/travellers/Traveller": [*reversed(ids), older],
        }
        for route, expected in histories.items():
            seen = []
            anchor = "" if route == "/" else "#history-heading"
            for page_number, expected_ids in ((1, expected[:20]), (2, expected[20:])):
                with self.subTest(route=route, page=page_number):
                    response = self.client.get(f"{route}?page={page_number}")
                    self.assertEqual(response.status_code, 200)
                    links = Page(response).links
                    entries = flight_paths(links)
                    self.assertEqual(entries, [f"/flights/{entry}" for entry in expected_ids])
                    seen.extend(entries)
                    if page_number == 1:
                        self.assertIn(f"{route}?page=2{anchor}", links)
                        self.assertNotIn(f"{route}?page=1{anchor}", links)
                    else:
                        self.assertIn(f"{route}?page=1{anchor}", links)
                        self.assertNotIn(f"{route}?page=3{anchor}", links)
            self.assertEqual(seen, [f"/flights/{entry}" for entry in expected])
        for page in ("0", "-1", "abc", "100000000000000000", "3"):
            self.assertEqual(self.client.get("/?page=" + page).status_code, 404)

    def test_finder_prioritizes_an_exact_airport_code(self):
        """Find codes absent from airport names and rank them above other text matches."""
        for query, code in (("lHr", "LHR"), ("hel", "HEL")):
            with self.subTest(query=query):
                response = self.post("/flights/new", {"find": "departure_code", "q": query})
                self.assertEqual(response.status_code, 200)
                buttons = response.get_data(as_text=True).split('name="pick"')
                self.assertGreater(len(buttons), 1)
                self.assertTrue(buttons[1].startswith(f' value="{code}"'))

    def test_finder_ignores_accents_in_cities_and_airport_names(self):
        """Find either spelling and keep the original airport name in the results."""
        for plain, accented, result in (
            ("Malaga", "Málaga", "Málaga-Costa del Sol Airport (AGP)"),
            ("Dusseldorf", "Düsseldorf", "Düsseldorf Airport (DUS)"),
            ("Koln", "Köln", "Cologne Bonn Airport (CGN)"),
            ("Vaclav", "Václav", "Václav Havel Airport Prague (PRG)"),
        ):
            for query in (plain, accented):
                with self.subTest(query=query):
                    response = self.post("/flights/new", {"find": "departure_code", "q": query})
                    self.assertIn(result, response.get_data(as_text=True))

    def test_picker_return_shows_current_airport_names(self):
        """Show recognized endpoints after a pick or cancellation, even with a partial route."""
        for action in ({"pick": "AMS"}, {"cancel_find": "1"}):
            for departure in ("HEL", "ZZZ"):
                with self.subTest(action=action, departure=departure):
                    values = self.values | {"departure_code": departure, "find": "arrival_code"}
                    page = self.post("/flights/new", values | action)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn("AMS — Amsterdam Airport Schiphol".encode(), page.data)
                    self.assertEqual("HEL — Helsinki".encode() in page.data, departure == "HEL")
                    self.assertNotIn("ZZZ —".encode(), page.data)

    def test_route_errors_focus_first_invalid_field(self):
        """Use visible form order when several route fields need attention."""
        for field, changes in (
            ("departure_code", dict.fromkeys(flights.ROUTE_FIELDS, "")),
            ("arrival_code", {"arrival_code": "ZZZ", "departure_date": ""}),
            ("departure_date", {"departure_date": ""}),
        ):
            with self.subTest(field=field):
                response = self.post("/flights/new", self.values | changes | {"action": "continue"})
                html = response.get_data(as_text=True)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(html.count("autofocus"), 1)
                self.assertRegex(html, f'<input id="{field}"[^>]*autofocus')

    def test_invalid_flight_number_and_seat_show_examples(self):
        """Give usable examples while preserving the submitted details."""
        values = self.values | {"flight_number": "123", "seat": "ABC", "action": "save"}
        response = self.post("/flights/new", values)
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"for example AY123.", response.data)
        self.assertIn(b"for example 12A.", response.data)
        self.assertEqual(Page(response).values["seat"], "ABC")

    def test_route_review_keeps_draft_without_writing(self):
        """Find, choose, continue, and change route never write or discard entered details."""
        path = "/flights/new"
        draft = self.values | {"departure_date": "", "airline": "Unsaved & Co"}
        lookup = draft | {"find": "departure_code", "q": "London"}
        cancelled = self.post(path, lookup | {"cancel_find": "1"})
        self.assertEqual(Page(cancelled).values["departure_code"], "HEL")
        self.assertIn(b"Helsinki Vantaa Airport", cancelled.data)
        options = self.post(path, lookup)
        self.assertIn(b"London Heathrow Airport (LHR)", options.data)
        self.assertIn(b"London Gatwick Airport (LGW)", options.data)
        selection = self.post(path, lookup | {"pick": "LHR"})
        self.assertIn("LHR — London Heathrow Airport", selection.get_data(as_text=True))
        values = Page(selection).values
        self.assertEqual(values["departure_code"], "LHR")
        self.assertEqual(values["airline"], "Unsaved & Co")
        values.update(departure_date="2025-04-03", action="continue")
        preview = self.post(path, values)
        self.assertIn(b"London Heathrow Airport (LHR)", preview.data)
        self.assertIn(b"Amsterdam Airport Schiphol (AMS)", preview.data)
        self.assertIn(b'<time datetime="2025-04-03">3 Apr 2025</time>', preview.data)
        back = self.post(path, values | {"action": "route", "seat": "12A"})
        self.assertEqual(Page(back).values["seat"], "12A")
        changed = self.post(path, Page(back).values | {"arrival_code": "HEL", "action": "continue"})
        self.assertIn(b"Helsinki Vantaa Airport (HEL)", changed.data)
        self.assertIn(b"London Heathrow Airport (LHR)", changed.data)
        with app.app_context():
            self.assertEqual(db.query("SELECT COUNT(*) AS n FROM flights")[0]["n"], 0)

    def test_unknown_airports_rejected_on_create_and_edit(self):
        """Unknown codes cannot bypass route validation or alter stored flights."""
        path = self.create(review="Keep this review", overall_rating="4")
        flight_id = int(path.rsplit("/", 1)[1])
        with app.app_context():
            original = dict(flights.get_flight(flight_id))
        for target in ("/flights/new", path + "/edit"):
            for field in ("departure_code", "arrival_code"):
                for action in ("continue", "save"):
                    with self.subTest(target=target, field=field, action=action):
                        response = self.post(target, self.values | {
                            field: "ZZZ", "action": action, "confirm_" + field: "ZZZ",
                            "review": "Unsaved draft"})
                        self.assertEqual(response.status_code, 400)
                        self.assertIn(b"Airport not found", response.data)
                        self.assertNotIn(b"Use ZZZ as entered", response.data)
                        self.assertEqual(Page(response).values[field], "ZZZ")
                        self.assertEqual(Page(response).values["review"], "Unsaved draft")
                        with app.app_context():
                            self.assertEqual(dict(flights.get_flight(flight_id)), original)
                            self.assertEqual(len(db.query("SELECT id FROM flights")), 1)

    def test_legacy_unknown_airport_can_be_corrected(self):
        """Old entries stay readable, but editing requires a listed airport."""
        with app.app_context():
            flight_id = flights.save(self.values | {"departure_code": "ZZZ"}, self.owner)
        path = f"/flights/{flight_id}"
        self.assertEqual(self.client.get(path).status_code, 200)
        edit = self.client.get(path + "/edit")
        self.assertEqual(edit.status_code, 400)
        self.assertIn(b"Airport not found", edit.data)
        corrected = self.post(path + "/edit", self.values | {
            "departure_code": " hel ", "arrival_code": "ams", "action": "save"})
        self.assertEqual(corrected.status_code, 302)
        with app.app_context():
            self.assertEqual(flights.get_flight(flight_id)["departure_code"], "HEL")

    def test_search_matches_fields_and_combines_them(self):
        """Routes have direction, numbers match in full, and airline text is literal."""
        with app.app_context():
            def add(**changes):
                entry = flights.save(self.values | changes, self.owner)
                return f"/flights/{entry}"

            target = add(airline="AÉRO%_Air", flight_number="AY123")
            reverse = add(departure_code="AMS", arrival_code="HEL", airline="AÉRO%_Air")
            longer = add(airline="AÉROxxAir", flight_number="AY1234")
            unknown = add(departure_code="ZZZ")
            elsewhere = add(arrival_code="LHR", flight_number="AY123")
        guest = app.test_client()
        for query, expected in [
            ({"from": " hel "}, [elsewhere, longer, target]),
            ({"to": "ams"}, [unknown, longer, target]),
            ({"from": "zzz"}, [unknown]),
            ({"flight_number": " ay123 "}, [elsewhere, target]),
            ({"airline": " éro%_ "}, [reverse, target]),
            ({"airline": "ero%_"}, []),
            ({"airline": "' OR 1=1 --"}, []),
            ({"from": "hel", "to": "ams", "airline": "air", "flight_number": "ay123"}, [target]),
        ]:
            with self.subTest(query=query):
                response = guest.get("/", query_string=query)
                self.assertEqual(response.status_code, 200)
                links = Page(response).links
                self.assertEqual(flight_paths(links), expected)
                if not expected:
                    self.assertIn(b"No flights match these filters.", response.data)

    def test_search_validation_preserves_filters(self):
        """Invalid input shows field errors; clearing the search restores the ordinary list."""
        path = self.create()
        for route in ("/", "/travellers/Traveller"):
            for key, value in (("from", "H"), ("to", "12A"), ("flight_number", "AY 123"),
                               ("airline", "x" * 101), ("year", "20"), ("airport", "XX")):
                with self.subTest(route=route, key=key):
                    filters = {"from": "HEL", "airline": "Finnair", key: value}
                    response = self.client.get(route, query_string=filters)
                    self.assertEqual(response.status_code, 400)
                    page = Page(response)
                    self.assertEqual({k: page.values[k] for k in filters}, filters)
                    html = response.get_data(as_text=True)
                    target = key if key in ("from", "to") else f"filter-{key}"
                    self.assertIn("#" + target, page.links)
                    self.assertIn(f'id="{target}"', html)
                    self.assertIn(f'aria-describedby="error-{key}"', html)
                    self.assertIn(route, page.links)
                    self.assertNotIn(path, page.links)
            submitted = self.client.get(route, query_string={"applied_page": "1", "year": "20",
                                                             "from": "XX"})
            self.assertEqual(urlsplit(submitted.location).fragment, "filter-errors")
            invalid = self.client.get(submitted.location)
            self.assertIn(b'id="filter-errors" tabindex="-1" autofocus', invalid.data)
            self.assertIn("#from", Page(invalid).links)
            self.assertIn("#filter-year", Page(invalid).links)
            blank = self.client.get(route, query_string={"from": " "})
            self.assertNotIn(b'id="filter-errors"', blank.data)
            self.assertIn(path, flight_paths(Page(blank).links))

    def test_filtered_pagination_preserves_scope_and_filters(self):
        """Following rendered links keeps the search, list order, and personal ownership."""
        values = self.values | {"airline": "A&B", "flight_number": "AY123"}
        with app.app_context():
            ids = [flights.save(values, self.owner) for _ in range(20)]
            older = flights.save(values | {"departure_date": "2020-01-01"}, self.owner)
            other = flights.save(values, self.other)
            flights.save(values | {"arrival_code": "LHR"}, self.owner)
        filters = {"from": "HEL", "to": "AMS", "airline": "&", "flight_number": "AY123"}
        for route, expected in (("/", [other, older, *reversed(ids)]),
                                ("/travellers/Traveller", [*reversed(ids), older])):
            response = self.client.get(route, query_string=filters)
            for page_number, batch in ((1, expected[:20]), (2, expected[20:])):
                with self.subTest(route=route, page=page_number):
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(b'<details class="flight-filters">', response.data)
                    summary = response.data.split(b"</details>", 1)[1]
                    self.assertIn(b"Flight number: AY123", summary)
                    self.assertIn(b">Clear</a>", summary)
                    self.assertEqual(response.data.count(b">Clear</a>"), 1)
                    links = Page(response).links
                    self.assertEqual(flight_paths(links),
                                     [f"/flights/{entry}" for entry in batch])
                    check_return_link(self, links, route, filters, page_number)
                    paging = {link for link in links
                              if urlsplit(link).path == route and "page=" in link}
                    paging = [urlsplit(link) for link in paging]
                    self.assertEqual(len(paging), 1)
                    self.assertEqual(paging[0].path, route)
                    params = {key: [value] for key, value in filters.items()}
                    params["page"] = [str(3 - page_number)]
                    self.assertEqual(parse_qs(paging[0].query), params)
                    if page_number == 1:
                        response = self.client.get(paging[0].geturl())
        self.assertEqual(
            app.test_client().get("/my-flights", query_string=filters).status_code, 302)

    def test_finder_edits_only_the_draft_until_search(self):
        """Changing airports must not apply any draft fields, even the airline."""
        old = self.create(arrival_code="LHR", airline="Old airline")
        new = self.create(arrival_code="AMS", airline="A&B")
        for route in ("/", "/travellers/Traveller"):
            initial = self.client.get(route, query_string={"to": "LHR", "airline": "Old"})
            inputs = Page(initial).values
            inputs.pop("csrf_token", None)  # Belongs to the separate logout form.
            inputs.update(airline="A&B", find="to")
            finder = self.client.get(route, query_string=inputs)
            query = Page(finder).values | {"q": "schiphol"}
            query.pop("csrf_token", None)
            matches = self.client.get(route, query_string=query)
            self.assertIn(b"Amsterdam Airport Schiphol (AMS)", matches.data)
            for button, code in (({"cancel_find": "1"}, "LHR"), ({"pick": "AMS"}, "AMS")):
                returned = self.client.get(route, query_string=query | button)
                self.assertEqual(returned.status_code, 303)
                self.assertEqual(urlsplit(returned.location).fragment, "to")
                self.assertEqual(parse_qs(urlsplit(returned.location).query),
                                 {"to": ["LHR"], "airline": ["Old"]})
                page = self.client.get(returned.location)
                form = Page(page)
                self.assertEqual(form.values["to"], code)
                self.assertEqual("AMS — Amsterdam Airport Schiphol".encode() in page.data,
                                 "pick" in button)
                self.assertEqual(form.values["airline"], "A&B")
                self.assertIn(b"London Heathrow Airport (LHR)", page.data)
                self.assertIn(b"Airline: Old", page.data)
                self.assertIn(old, flight_paths(form.links))
                self.assertNotIn(new, flight_paths(form.links))
            form.values.pop("csrf_token", None)
            submitted = self.client.get(route, query_string=form.values, follow_redirects=True)
            self.assertEqual(submitted.request.path, route)
            self.assertEqual(dict(submitted.request.args), {"to": "AMS", "airline": "A&B"})
            self.assertIn(new, flight_paths(Page(submitted).links))
            self.assertNotIn(old, flight_paths(Page(submitted).links))
            self.assertEqual(self.client.get(route + "?find=other").status_code, 400)
        self.assertEqual(app.test_client().get("/my-flights?find=from&q=London").status_code, 302)

    def test_filter_picker_keeps_both_airport_names(self):
        """Show recognized draft airports without applying them to the list."""
        original = self.create(arrival_code="LHR")
        for route in ("/", "/travellers/Traveller"):
            first = self.client.get(route, query_string={"find": "from", "pick": "HEL"},
                                    follow_redirects=True)
            draft = Page(first).values | {"find": "to"}
            for action in ({"pick": "AMS"}, {"to": "AMS", "cancel_find": "1"}):
                result = self.client.get(route, query_string=draft | action, follow_redirects=True)
                self.assertIn(b'<details class="flight-filters" open>', result.data)
                self.assertIn("HEL — Helsinki".encode(), result.data)
                self.assertIn("AMS — Amsterdam".encode(), result.data)
                self.assertIn(original, flight_paths(Page(result).links))
            partial = self.client.get(route, query_string=draft | {"from": "H", "pick": "AMS"},
                                      follow_redirects=True)
            self.assertNotIn("HEL — Helsinki".encode(), partial.data)
            self.assertIn("AMS — Amsterdam".encode(), partial.data)

    def test_filter_draft_only_appears_once(self):
        """Reloading the list restores its applied airport after a picker return."""
        self.create(arrival_code="LHR")
        for route in ("/", "/travellers/Traveller"):
            with self.subTest(route=route):
                source = self.client.get(route, query_string={"to": "LHR"})
                query = Page(source).values | {"find": "to", "pick": "AMS"}
                returned = self.client.get(route, query_string=query)
                self.assertEqual(returned.status_code, 303)
                first = self.client.get(returned.location)
                self.assertEqual(Page(first).values["to"], "AMS")
                reloaded = self.client.get(returned.location)
                self.assertEqual(Page(reloaded).values["to"], "LHR")

    def test_picker_draft_matches_path_and_decoded_filters(self):
        """Only the intended list consumes a draft, even if a browser encodes punctuation."""
        for airline in ("Finnair?", "L'Avion"):
            with self.subTest(airline=airline):
                returned = self.client.get("/", query_string={
                    "applied_airline": airline, "airline": airline, "find": "to", "pick": "AMS"})
                self.assertEqual(returned.status_code, 303)
                target = returned.location.replace("'", "%27")
                profile = self.client.get("/travellers/Traveller" + target[1:])
                self.assertEqual(Page(profile).values["to"], "")
                other = self.client.get("/?airline=Other")
                self.assertEqual(Page(other).values["to"], "")
                self.assertEqual(Page(self.client.get(target)).values["to"], "AMS")
                self.assertEqual(Page(self.client.get(target)).values["to"], "")

    def test_finder_preserves_unfiltered_page_with_an_incomplete_draft(self):
        """Page two remains visible while picking an airport with another field unfinished."""
        with app.app_context():
            ids = [flights.save(self.values, self.owner) for _ in range(21)]
        source = Page(self.client.get("/?page=2"))
        query = source.values | {"from": "H", "find": "to", "pick": "LHR"}
        response = self.client.get("/", query_string=query, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        page = Page(response)
        self.assertEqual(page.values["from"], "H")
        self.assertEqual(page.values["to"], "LHR")
        self.assertIn(b"Showing all public flights.", response.data)
        self.assertIn("21–21 of 21 flights".encode(), response.data)
        self.assertIn(f"/flights/{ids[0]}", flight_paths(page.links))
        self.assertNotIn(f"/flights/{ids[-1]}", flight_paths(page.links))

    def test_missing_flight_returns_not_found(self):
        """Missing entries have consistent status on view, edit, and delete."""
        for suffix in ("", "/edit", "/delete"):
            self.assertEqual(self.client.get("/flights/999" + suffix).status_code, 404)

    def test_out_of_range_flight_ids_return_not_found(self):
        """Invalid IDs never overflow SQLite on public or protected routes."""
        for flight_id in (0, 9223372036854775808, 10 ** 100):
            for suffix in ("", "/edit", "/delete"):
                with self.subTest(flight_id=flight_id, suffix=suffix):
                    path = f"/flights/{flight_id}{suffix}"
                    self.assertEqual(self.client.get(path).status_code, 404)
                    if suffix:
                        self.assertEqual(self.post(path, self.values).status_code, 404)

    def test_protected_flight_routes_require_login_before_lookup(self):
        """Guests must sign in even for missing or oversized flight IDs."""
        self.sign_in(None)
        for flight_id in (999, 9223372036854775808):
            for suffix in ("/edit", "/delete"):
                with self.subTest(flight_id=flight_id, suffix=suffix):
                    path = f"/flights/{flight_id}{suffix}"
                    self.assertEqual(self.client.get(path).status_code, 302)
                    self.assertEqual(self.post(path, self.values).status_code, 401)

    def test_largest_sqlite_flight_id_is_accessible(self):
        """The upper valid boundary remains viewable and editable by its owner."""
        path = self.create()
        flight_id = int(path.rsplit("/", 1)[1])
        maximum = 9223372036854775807
        with app.app_context():
            db.execute("UPDATE flights SET id = ? WHERE id = ?", [maximum, flight_id])
        for suffix in ("", "/edit", "/delete"):
            self.assertEqual(self.client.get(f"/flights/{maximum}{suffix}").status_code, 200)
