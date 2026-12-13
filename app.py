"""Flightbook's server-rendered web application."""

from datetime import date, timedelta
import os
import re
import secrets
import sqlite3

import click
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

import db
import comments
from session_key import load_key
import users
import flights
import reviews

# SQLite stores integers as signed 64-bit values.
SQLITE_MAX_INTEGER = 2**63 - 1
MAX_LIST_PAGE = 1_000_000

app = Flask(__name__)
app.config.update(
    SECRET_KEY=load_key(app.instance_path),
    DATABASE=os.path.join(app.root_path, "flightbook.db"),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("FLIGHTBOOK_COOKIE_SECURE") == "1",
    MAX_CONTENT_LENGTH=128 * 1024,
)
app.teardown_appcontext(db.close_connection)


@app.cli.command("init-db")
def init_db_command():
    """Prepare local session signing and initialize the database."""
    if not app.secret_key:
        app.secret_key = load_key(app.instance_path, create=True)
    db.init_db()
    click.echo("Database initialized.")


@app.before_request
def load_session():
    """Load the current account and protect state-changing requests."""
    if not app.secret_key:
        raise RuntimeError("Run init-db or set FLIGHTBOOK_SECRET_KEY before starting Flightbook.")
    g.user = None
    if "user_id" in session:
        g.user = users.get_user(session["user_id"])
        if g.user is None:
            session.clear()
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        supplied = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(
            expected.encode("utf-8"), supplied.encode("utf-8")
        ):
            return render_template("error.html", status=403, expired=True,
                                   form_url=reopen_form_url()), 403
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return None


def safe_return_url():
    """Accept Flightbook's simple local paths with optional query and fragment."""
    target = request.args.get("next", "")
    if re.fullmatch(r"/(?:[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)?(?:[?#][^\x00-\x1f\x7f]*)?", target):
        return target
    return None


def reopen_form_url():
    """Reopen the GET page for a rejected submission without repeating the action."""
    if request.endpoint == "add_comment":
        path = url_for("flight_detail", flight_id=request.view_args["flight_id"])
        query = request.query_string.decode("ascii", errors="replace")
        return path + ("?" + query if query else "") + "#comments"
    if request.url_rule and "GET" in request.url_rule.methods:
        return request.full_path if request.query_string else request.path
    return url_for("index")


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def error_page(error):
    """Send guests to sign in for protected pages and render recovery for rejected requests."""
    if error.code == 401:
        login_url = url_for("login", next=reopen_form_url())
        if request.method in ("GET", "HEAD"):
            return redirect(login_url)
        return render_template("error.html", status=401, login_url=login_url), 401
    if error.code == 413:
        return render_template("error.html", status=413, form_url=reopen_form_url()), 413
    return render_template("error.html", status=error.code), error.code


def start_session(user_id):
    """Replace the anonymous session with a seven-day renewable login."""
    session.clear()
    session["user_id"] = user_id
    session.permanent = True
    session["csrf_token"] = secrets.token_hex(32)


def registration_errors(username, password, confirmation):
    """Validate the agreed account rules on the server."""
    errors = {}
    if not re.fullmatch(r"[A-Za-z0-9_]{3,30}", username):
        errors["username"] = "Use 3–30 letters (A–Z), numbers, or underscores for your username."
    if not 15 <= len(password) <= 128:
        errors["password"] = "Use 15–128 characters for your password."
    if password != confirmation:
        errors["confirmation"] = "The passwords do not match."
    return errors


@app.route("/")
def index():
    """Show the public flight diary homepage."""
    return flight_listing()


@app.route("/register", methods=["GET", "POST"])
def register():
    """Create an account and sign in immediately."""
    next_url = safe_return_url()
    if g.user is not None:
        return redirect(next_url or url_for("index"))
    username = ""
    errors = {}
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirmation = request.form.get("confirmation", "")
        errors = registration_errors(username, password, confirmation)
        if not errors:
            try:
                user_id = users.create_user(username, password)
            except sqlite3.IntegrityError:
                errors["username"] = "That username is already taken."
            else:
                start_session(user_id)
                flash("Account created. You’re logged in.", "registration")
                return redirect(next_url or url_for("index"))
    return render_template("register.html", username=username, errors=errors, next_url=next_url), (
        400 if errors else 200)


@app.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate without requiring the username's original capitalization."""
    next_url = safe_return_url()
    if g.user is not None:
        return redirect(next_url or url_for("index"))
    username = ""
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user_id = None
        if re.fullmatch(r"[A-Za-z0-9_]{3,30}", username) and 15 <= len(password) <= 128:
            user_id = users.authenticate(username, password)
        if user_id is not None:
            start_session(user_id)
            return redirect(next_url or url_for("index"))
        error = "Incorrect username or password."
    return render_template("login.html", username=username, error=error, next_url=next_url), (
        400 if error else 200)


@app.post("/logout")
def logout():
    """Clear the browser's login session."""
    session.clear()
    return redirect(url_for("index"))


def airport_picker(data, values, field_labels, context=None, *, show_route_names=False):
    """Resolve an explicit picker action without writing the draft or changing its scope."""
    field = data.get("find")
    if field not in field_labels:
        abort(400)
    if "cancel_find" in data or "pick" in data:
        selecting = "pick" in data and "cancel_find" not in data
        if selecting:
            values[field] = data["pick"]
        if show_route_names or selecting:
            names = flights.airport_names(tuple(values.get(key) for key in field_labels))
            if selecting and values[field] not in names:
                abort(400)
            fields = field_labels if show_route_names else (field,)
            return None, {key: names[values[key]] for key in fields if values.get(key) in names}
        return None, {}
    query = data.get("q", "").strip()
    matches = flights.find_airports(query) if 2 <= len(query) <= 100 else []
    return render_template("airport_picker.html", field=field, label=field_labels[field],
                           values=values | (context or {}), query=query, searched="q" in data,
                           matches=matches[:flights.AIRPORT_RESULT_LIMIT],
                           more=len(matches) > flights.AIRPORT_RESULT_LIMIT), {}


@app.template_filter("flight_date")
def flight_date(value):
    """Display an ISO departure date without a leading zero on the day."""
    day = date.fromisoformat(value)
    return f"{day.day} {day:%b %Y}"


def return_to_search(previous, draft, picked):
    """Redirect to the applied list; carry unfinished fields for this return only."""
    filters, _ = flights.search_filters(previous)
    if previous.get("page", "1") != "1":
        filters["page"] = previous["page"]
    target = flight_list_url(_anchor=None, **(filters or {"filter": "1"}))
    field = request.args["find"]
    # Keep oversized search drafts out of the session cookie.
    if sum(map(len, draft.values())) > 256:
        abort(400)
    session["airport_return"] = {"target": target, "draft": draft, "picked": picked,
                                 "field": field}
    return redirect(target + "#" + field, code=303)


def applied_filter_labels(filters):
    """Describe the submitted filters in form order, resolving airport codes together."""
    endpoints = (filters.get("from"), filters.get("to"))
    names = flights.airport_names(endpoints) if any(endpoints) else {}
    labels = []
    for key, label in (("from", "From"), ("to", "To"), ("airline", "Airline"),
                       ("flight_number", "Flight number"), ("airport", "Departing or arriving at"),
                       ("year", "Year")):
        if key in filters:
            value = filters[key]
            if key in ("from", "to"):
                value = f"{names.get(value, 'Unlisted airport')} ({value})"
            labels.append((label, value))
    return labels


@app.template_global()
def flight_list_url(**params):
    """Keep profile list navigation at the history below the traveller's statistics."""
    if request.endpoint == "traveller_profile":
        params.setdefault("_anchor", "history-heading")
    return url_for(request.endpoint, **(request.view_args or {}), **params)


def find_filter_airport(draft):
    """Keep the applied search separate while choosing an airport for its draft."""
    previous = {key.removeprefix("applied_"): value for key, value in request.args.items()
                if key.startswith("applied_")}
    filters, _ = flights.search_filters(previous)
    context = {"applied_" + key: value for key, value in filters.items()}
    context["applied_page"] = previous.get("page", "1")
    picker, picked = airport_picker(
        request.args, draft, {"from": "departure", "to": "arrival"}, context)
    if picker:
        return picker
    return return_to_search(previous, draft, picked)


def restore_filter_draft(filters):
    """Use the airport picker's draft once, on the list it came from."""
    pending = session.get("airport_return")
    if pending and pending["target"] == request.full_path.rstrip("?"):
        session.pop("airport_return")
        return pending["draft"], pending["picked"], pending["field"]
    return filters.copy(), {}, None


def flight_listing(profile=None):
    """Render Explore or a traveller's flight history."""
    user_id = profile["id"] if profile is not None else None
    applied_filters, errors = flights.search_filters(request.args)
    if "find" in request.args:
        return find_filter_airport(applied_filters)
    if "applied_page" in request.args:
        # Keep submitted searches bookmarkable without the finder's hidden fields.
        if errors:
            return redirect(flight_list_url(_anchor="filter-errors", **applied_filters))
        return redirect(flight_list_url(**(applied_filters or {"filter": "1"})))
    draft, picked, focus = restore_filter_draft(applied_filters)
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        abort(404)
    if not 1 <= page <= MAX_LIST_PAGE:
        abort(404)
    filters_open = bool(applied_filters or draft or focus
                        or request.args.get("filter") == "1")
    entries, total = ([], 0) if errors else flights.list_flights(page, applied_filters, user_id)
    if page > 1 and not entries and not errors:
        abort(404)
    statistics = {}
    if profile is not None:
        diary_total = None if applied_filters or errors else total
        statistics = flights.profile_statistics(user_id, date.today().year, diary_total)
    back_url = flight_list_url(page=page if page > 1 else None, **applied_filters)
    labels = applied_filter_labels(applied_filters) if not errors else []
    return render_template("profile.html" if profile is not None else "index.html",
                           entries=entries, page=page, profile=profile, statistics=statistics,
                           pagination=flight_pagination(page, total),
                           back_url=back_url,
                           return_params=list_return_params(page, applied_filters, profile),
                           filters=applied_filters, draft=draft, errors=errors,
                           filters_open=filters_open, picked=picked, focus=focus,
                           applied_filters=labels), (
                               400 if errors else 200)


def list_return_params(page, filters, profile):
    """Carry the list scope, page and filters when a traveller opens an entry."""
    params = {"traveller": profile["username"]} if profile is not None else {"scope": "explore"}
    if page > 1:
        params["page"] = page
    return params | filters


def flight_pagination(page, total):
    """Build a small window of links regardless of the size of the diary."""
    size = flights.PAGE_SIZE
    last = (total + size - 1) // size
    numbers = sorted({1, last, *range(max(1, page - 1), min(last, page + 1) + 1)})
    pages = []
    for number in numbers:
        if pages and number > pages[-1] + 1:
            pages.append(number - 1 if number == pages[-1] + 2 else None)
        pages.append(number)
    return {"start": (page - 1) * size + 1, "end": min(page * size, total),
            "total": total, "last": last, "pages": pages}


def require_login():
    """Require an account for personal pages and changes."""
    if g.user is None:
        abort(401, description="Log in to continue.")


def find_flight(flight_id, owner=False):
    """Look up a flight and optionally require its owner."""
    if owner:
        require_login()
    if not 1 <= flight_id <= SQLITE_MAX_INTEGER:
        abort(404)
    entry = flights.get_flight(flight_id)
    if entry is None:
        abort(404)
    if owner and entry["user_id"] != g.user["id"]:
        abort(403)
    return entry


@app.get("/my-flights")
def my_flights():
    """Keep old personal-history bookmarks pointing to the traveller's profile."""
    require_login()
    target = url_for("traveller_profile", username=g.user["username"])
    if request.query_string:
        target += "?" + request.query_string.decode("utf-8", errors="replace")
    return redirect(target)


@app.get("/travellers/<username>")
def traveller_profile(username):
    """Show a traveller's public diary and statistics."""
    if not re.fullmatch(r"[A-Za-z0-9_]{3,30}", username):
        abort(404)
    profile = users.find_by_username(username)
    if profile is None:
        abort(404)
    return flight_listing(profile)


@app.get("/flights/<int:flight_id>")
def flight_detail(flight_id):
    """Show a flight to any visitor, preserving the originating history."""
    return render_flight_detail(find_flight(flight_id))


def flight_return_params(owner):
    """Carry only valid list parameters belonging to this flight's public or personal history."""
    params = {}
    if request.args.get("traveller", "").casefold() == owner.casefold() or (
            request.args.get("scope") == "mine" and g.user and g.user["username"] == owner):
        params["traveller"] = owner
    elif request.args.get("scope") == "explore":
        params["scope"] = "explore"
    page = request.args.get("page", 1, type=int)
    if 1 < page <= MAX_LIST_PAGE:
        params["page"] = page
    if request.args.get("back") == "list":
        params["back"] = "list"
    filters, errors = flights.search_filters(request.args)
    return params | {key: value for key, value in filters.items() if key not in errors}


def clamp_return_page(params, filters, owner_id):
    """Keep a paginated return within the remaining matches after a flight changes."""
    total = flights.count_flights(filters, owner_id)
    last = (total + flights.PAGE_SIZE - 1) // flights.PAGE_SIZE
    if last <= 1:
        params.pop("page", None)
    else:
        params["page"] = min(params["page"], last)


def origin_list_url(params, flight_id=None):
    """Build a return to Explore or a profile, optionally pointing to a surviving row."""
    args = params.copy()
    traveller = args.pop("traveller", None)
    args.pop("scope", None)
    list_only = args.pop("back", None)
    anchor = f"flight-{flight_id}" if flight_id and not list_only else None
    if traveller:
        return url_for("traveller_profile", username=traveller,
                       _anchor=anchor or "history-heading", **args)
    return url_for("index", _anchor=anchor, **args)


def saved_flight_url(flight_id, return_params):
    """Keep the originating list reachable when a changed flight moves off its page."""
    if return_params:
        filters, _ = flights.search_filters(return_params)
        owner_id = g.user["id"] if "traveller" in return_params else None
        page = return_params.get("page", 1)
        entries, _ = flights.list_flights(page, filters, owner_id)
        if not entries and page > 1:
            clamp_return_page(return_params, filters, owner_id)
        return_params.pop("back", None)
        if not any(entry["id"] == flight_id for entry in entries):
            return_params["back"] = "list"
    return url_for("flight_detail", flight_id=flight_id, **return_params)


def render_flight_detail(entry, comment_body="", comment_error=None):
    """Keep the flight and its discussion visible after invalid comment submissions."""
    flight_id = entry["id"]
    return_params = flight_return_params(entry["username"])
    traveller = return_params.get("traveller")
    back_label = traveller + "’s flight history" if traveller else "Explore flights"
    return render_template("flight.html", flight=entry, rating_fields=reviews.RATING_FIELDS,
                           back_url=origin_list_url(return_params, flight_id),
                           back_label=back_label, return_params=return_params,
                           comments=comments.list_comments(flight_id),
                           comment_body=comment_body, comment_error=comment_error)


@app.post("/flights/<int:flight_id>/comments")
def add_comment(flight_id):
    """Post a validated comment on an existing public flight."""
    require_login()
    entry = find_flight(flight_id)
    submitted = request.form.get("body", "")
    body = comments.form_body(submitted)
    error = comments.body_error(body)
    if error:
        return render_flight_detail(entry, submitted, error), 400
    comment_id = comments.create(flight_id, g.user["id"], body)
    if comment_id is None:
        abort(404)
    return redirect(url_for("flight_detail", flight_id=flight_id, _anchor=f"comment-{comment_id}",
                            **flight_return_params(entry["username"])))


def find_comment(comment_id, deleting=False):
    """Authenticate before looking up a comment and checking the required permission."""
    require_login()
    if not 1 <= comment_id <= SQLITE_MAX_INTEGER:
        abort(404)
    comment = comments.get_comment(comment_id)
    if comment is None:
        abort(404)
    if comment["user_id"] != g.user["id"] and not (
            deleting and comment["flight_owner_id"] == g.user["id"]):
        abort(403)
    return comment


@app.route("/comments/<int:comment_id>/edit", methods=["GET", "POST"])
def edit_comment(comment_id):
    """Let the author edit a comment without changing its original timestamp."""
    comment = find_comment(comment_id)
    detail_url = url_for("flight_detail", flight_id=comment["flight_id"],
                         _anchor=f"comment-{comment_id}", **flight_return_params(comment["owner"]))
    body = comment["body"]
    error = None
    if request.method == "POST":
        body = request.form.get("body", "")
        normalized = comments.form_body(body)
        error = comments.body_error(normalized)
        if error is None:
            comments.update(comment_id, g.user["id"], normalized)
            return redirect(detail_url)
    return render_template("comment_edit.html", detail_url=detail_url, body=body, error=error), (
        400 if error else 200)


@app.route("/comments/<int:comment_id>/delete", methods=["GET", "POST"])
def delete_comment(comment_id):
    """Confirm deletion by the comment author or flight owner."""
    comment = find_comment(comment_id, deleting=True)
    return_params = flight_return_params(comment["owner"])
    if request.method == "POST":
        comments.delete(comment_id, g.user["id"])
        flash("Comment deleted.")
        return redirect(url_for("flight_detail", flight_id=comment["flight_id"],
                                _anchor="comments", **return_params))
    detail_url = url_for("flight_detail", flight_id=comment["flight_id"],
                         _anchor=f"comment-{comment_id}", **return_params)
    return render_template("comment_delete.html", comment=comment, detail_url=detail_url)


def flight_form(entry=None):
    """Open the route step or validate the route before continuing to details."""
    require_login()
    return_params = flight_return_params(entry["username"]) if entry else {}
    if request.method == "POST":
        values = flights.form_values(request.form)
    else:
        values = {field: str(entry[field] or "") if entry else "" for field in flights.FIELDS}

    picked = {}
    if "find" in request.form:
        picker, picked = airport_picker(
            request.form, values, {"departure_code": "departure", "arrival_code": "arrival"},
            show_route_names=True)
        if picker:
            return picker
        action = "route"
    else:
        default_action = "details" if entry is not None and request.method == "GET" else "route"
        action = request.form.get("action", default_action)

    if action == "route":
        return render_flight_form(entry, return_params, values, {}, details=False, picked=picked)
    if action not in ("continue", "details", "save"):
        abort(400)

    names = flights.airport_names((values["departure_code"], values["arrival_code"]))
    errors = flights.route_errors(values, names)
    if errors:
        return render_flight_form(entry, return_params, values, errors,
                                  details=False, picked=picked)
    return flight_details_step(entry, return_params, values, names, save=action == "save")


def flight_details_step(entry, return_params, values, names, *, save):
    """Show details for a validated route, or validate the details and save."""
    cabins = flights.choices("cabin")
    purposes = flights.choices("purpose")
    errors = {}
    if save:
        errors = flights.detail_errors(values, cabins, purposes) | reviews.errors(values)
        if not errors:
            flight_id = flights.save(values, g.user["id"], entry["id"] if entry else None)
            if flight_id is None:
                abort(404)
            return redirect(saved_flight_url(flight_id, return_params))
    return render_flight_form(entry, return_params, values, errors, details=True,
                              names=names, cabins=cabins, purposes=purposes)


def render_flight_form(entry, return_params, values, errors, *, details, **field_context):
    """Render the current editor step with its cancel link and the other step's values."""
    hidden_keys = flights.ROUTE_FIELDS if details else flights.DETAIL_FIELDS
    hidden_fields = {key: values[key] for key in hidden_keys}
    if entry:
        cancel_url = url_for("flight_detail", flight_id=entry["id"], **return_params)
    else:
        cancel_url = safe_return_url() or url_for("traveller_profile", username=g.user["username"])
    page = render_template(
        "flight_form.html", values=values, errors=errors, details=details,
        hidden_fields=hidden_fields, cancel_url=cancel_url, back_url=cancel_url,
        editing=entry is not None, rating_fields=reviews.RATING_FIELDS,
        detail_fields=flights.DETAIL_FIELDS,
        show_rating_details=any(values[key] or key in errors for key in reviews.RATING_FIELDS[1:]),
        earliest_departure=flights.EARLIEST_DEPARTURE, today=date.today().isoformat(),
        **field_context,
    )
    return page, 400 if errors else 200


@app.route("/flights/new", methods=["GET", "POST"])
def new_flight():
    """Create a public diary entry."""
    return flight_form()


@app.route("/flights/<int:flight_id>/edit", methods=["GET", "POST"])
def edit_flight(flight_id):
    """Edit an owned flight."""
    return flight_form(find_flight(flight_id, owner=True))


@app.route("/flights/<int:flight_id>/delete", methods=["GET", "POST"])
def delete_flight(flight_id):
    """Confirm deletion before accepting the protected POST."""
    entry = find_flight(flight_id, owner=True)
    params = flight_return_params(entry["username"])
    if request.method == "POST":
        flights.delete(flight_id, g.user["id"])
        flash("Flight deleted.")
        if not params:
            params["traveller"] = entry["username"]
        if "page" in params:
            filters, _ = flights.search_filters(params)
            owner_id = entry["user_id"] if "traveller" in params else None
            clamp_return_page(params, filters, owner_id)
        return redirect(origin_list_url(params))
    return render_template("delete_flight.html", flight=entry, return_params=params)
