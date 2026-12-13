"""Navigation between flight lists, airport searches and individual entries."""

from urllib.parse import parse_qs, urlsplit

from flask import abort, g, redirect, request, session, url_for

import flights

MAX_LIST_PAGE = 1_000_000


def flight_list_url(**params):
    """Keep profile list navigation at the history below the traveller's statistics."""
    if request.endpoint == "traveller_profile":
        params.setdefault("_anchor", "history-heading")
    return url_for(request.endpoint, **(request.view_args or {}), **params)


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


def restore_filter_draft(filters):
    """Use the airport picker's draft once, on the list it came from."""
    pending = session.get("airport_return")
    if pending:
        target = urlsplit(pending["target"])
        params = parse_qs(target.query, keep_blank_values=True)
        if target.path == request.path and params == request.args.to_dict(flat=False):
            session.pop("airport_return")
            return pending["draft"], pending["picked"], pending["field"]
    return filters.copy(), {}, None


def list_return_params(page, filters, profile):
    """Carry the list scope, page and filters when a traveller opens an entry."""
    params = {"traveller": profile["username"]} if profile is not None else {"scope": "explore"}
    if page > 1:
        params["page"] = page
    return params | filters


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


def clamp_return_page(params, filters, owner_id):
    """Keep a paginated return within the remaining matches after a flight changes."""
    total = flights.count_flights(filters, owner_id)
    last = (total + flights.PAGE_SIZE - 1) // flights.PAGE_SIZE
    if last <= 1:
        params.pop("page", None)
    else:
        params["page"] = min(params["page"], last)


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
