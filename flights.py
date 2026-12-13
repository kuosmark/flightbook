"""Flight entries, airport lookups, and form validation."""

from datetime import date
import re

import db
import reviews

EARLIEST_DEPARTURE = date(1900, 1, 1)
PAGE_SIZE = 20
AIRPORT_RESULT_LIMIT = 20
FLIGHT_NUMBER = re.compile(r"(?=[A-Z0-9]{0,1}[A-Z])[A-Z0-9]{2}[0-9]{1,4}[A-Z]?")
ROUTE_FIELDS = ("departure_date", "departure_code", "arrival_code")
FLIGHT_DETAILS = ("airline", "flight_number", "aircraft", "seat", "cabin_id", "purpose_id")
DETAIL_FIELDS = FLIGHT_DETAILS + reviews.FIELDS
FIELDS = ROUTE_FIELDS + DETAIL_FIELDS


def choices(kind):
    """Return the database-defined options for one classification."""
    return db.query("SELECT id, name FROM categories WHERE kind = ? ORDER BY id", [kind])


def find_airports(query):
    """Find airports by exact code or by literal city and name matches."""
    query = query.strip()
    text = db.airport_search_text(query)
    if not text:
        return []
    return db.query("""SELECT iata_code, name, municipality, iso_country FROM airports
        WHERE iata_code = upper(:query) OR instr(airport_search_text(name), :text)
            OR instr(airport_search_text(coalesce(municipality, '')), :text)
        ORDER BY (iata_code = upper(:query)) DESC,
            (airport_search_text(coalesce(municipality, '')) = :text) DESC, name, iata_code
        LIMIT :limit""", {"query": query, "text": text, "limit": AIRPORT_RESULT_LIMIT + 1})


def airport_names(codes):
    """Resolve the two endpoints from their current codes in one query."""
    rows = db.query("SELECT iata_code, name FROM airports WHERE iata_code IN (?, ?)", codes)
    return {row["iata_code"]: row["name"] for row in rows}


def form_values(form):
    """Trim submitted fields and normalize codes without removing internal spaces."""
    values = {field: form.get(field, "").strip() for field in FIELDS}
    values["review"] = values["review"].replace("\r\n", "\n").replace("\r", "\n")
    for field in ("departure_code", "arrival_code", "flight_number", "seat"):
        if values[field].isascii():
            values[field] = values[field].upper()
    return values


def airport_code_error(code):
    """Validate the format of a normalized airport code."""
    return None if re.fullmatch(r"[A-Z]{3}", code) else "Enter a three-letter airport code."


def route_errors(values, names):
    """Identify the individual route fields that need correcting."""
    errors = {}
    try:
        departure = date.fromisoformat(values["departure_date"])
    except ValueError:
        departure = None
    if (not departure or departure.isoformat() != values["departure_date"]
            or not EARLIEST_DEPARTURE <= departure <= date.today()):
        errors["departure_date"] = (
            f"Enter a departure date between 1 January {EARLIEST_DEPARTURE.year} and today."
        )
    for field in ("departure_code", "arrival_code"):
        if error := airport_code_error(values[field]):
            errors[field] = error
        elif values[field] not in names:
            errors[field] = "Airport not found. Use Find airport to search."
    return errors


def detail_errors(values, cabins, purposes):
    """Validate optional details against the same category options shown in the form."""
    errors = {}
    for field in ("airline", "aircraft"):
        if len(values[field]) > 100:
            errors[field] = "Use 100 characters or fewer."
    if values["flight_number"] and not FLIGHT_NUMBER.fullmatch(values["flight_number"]):
        errors["flight_number"] = "Include the airline code and number, for example AY123."
    if values["seat"] and not re.fullmatch(r"[1-9][0-9]{0,2}[A-Z]", values["seat"]):
        errors["seat"] = "Enter a row and seat letter, for example 12A."
    for field, options in (("cabin_id", cabins), ("purpose_id", purposes)):
        if values[field] and values[field] not in {str(row["id"]) for row in options}:
            errors[field] = "Select one of the listed options."
    return errors


def save(values, user_id, flight_id=None):
    """Insert a flight or update only an entry belonging to its owner."""
    parameters = {field: values[field] or None for field in ROUTE_FIELDS + FLIGHT_DETAILS}
    parameters.update(user_id=user_id, flight_id=flight_id)
    connection = db.get_connection()
    with connection:
        if flight_id is None:
            cursor = connection.execute("""INSERT INTO flights
                (departure_date, departure_code, arrival_code, airline, flight_number,
                 aircraft, seat, cabin_id, purpose_id, user_id)
                VALUES (:departure_date, :departure_code, :arrival_code, :airline, :flight_number,
                        :aircraft, :seat, :cabin_id, :purpose_id, :user_id)""", parameters)
            flight_id = cursor.lastrowid
        else:
            cursor = connection.execute("""UPDATE flights SET departure_date = :departure_date,
                departure_code = :departure_code, arrival_code = :arrival_code, airline = :airline,
                flight_number = :flight_number, aircraft = :aircraft, seat = :seat,
                cabin_id = :cabin_id, purpose_id = :purpose_id
                WHERE id = :flight_id AND user_id = :user_id""", parameters)
            if not cursor.rowcount:
                return None
        reviews.save(connection, flight_id, values)
    return flight_id


FLIGHT_SELECT = """SELECT f.id, f.user_id, f.departure_date, f.departure_code, f.arrival_code,
    f.airline, f.flight_number, f.aircraft, f.seat, f.cabin_id, f.purpose_id, u.username,
    d.name AS departure_name, a.name AS arrival_name,
    c.name AS cabin_name, p.name AS purpose_name,
    r.flight_id AS review_id, r.overall_rating, r.seat_rating, r.service_rating, r.food_rating,
    r.entertainment_rating, r.wifi_rating, r.review
    FROM flights f JOIN users u ON u.id = f.user_id
    LEFT JOIN airports d ON d.iata_code = f.departure_code
    LEFT JOIN airports a ON a.iata_code = f.arrival_code
    LEFT JOIN categories c ON c.id = f.cabin_id
    LEFT JOIN categories p ON p.id = f.purpose_id
    LEFT JOIN flight_reviews r ON r.flight_id = f.id"""


def get_flight(flight_id):
    """Find a public flight and its optional reference names."""
    rows = db.query(FLIGHT_SELECT + " WHERE f.id = ?", [flight_id])
    return rows[0] if rows else None


def year_filter_error(value):
    """Check the year format before applying the diary's date bounds."""
    current_year = date.today().year
    if not re.fullmatch(r"[0-9]{4}", value):
        return f"Enter a four-digit year, such as {current_year}."
    if not EARLIEST_DEPARTURE.year <= int(value) <= current_year:
        return f"Enter a year between {EARLIEST_DEPARTURE.year} and {current_year}."
    return None


def search_filters(args):
    """Read only supported, nonempty filters and report errors next to their fields."""
    filters = {}
    errors = {}
    for key in ("from", "to", "airport", "airline", "flight_number", "year"):
        value = args.get(key, "").strip()
        if not value:
            continue
        if key != "airline" and value.isascii():
            value = value.upper()
        filters[key] = value
        if key in ("from", "to", "airport"):
            if error := airport_code_error(value):
                errors[key] = error
        elif key == "year":
            if error := year_filter_error(value):
                errors[key] = error
        elif key == "flight_number" and not FLIGHT_NUMBER.fullmatch(value):
            errors[key] = "Enter a full flight number, such as AY123."
        elif key == "airline" and len(value) > 100:
            errors[key] = "Use 100 characters or fewer."
    return filters, errors


def listing_conditions(filters, user_id):
    """Use identical predicates for fetching entries and counting matches."""
    conditions = []
    parameters = []
    if user_id is not None:
        conditions.append("f.user_id = ?")
        parameters.append(user_id)
    for key, column in (("from", "departure_code"), ("to", "arrival_code"),
                        ("flight_number", "flight_number")):
        if key in filters:
            conditions.append(f"f.{column} = ?")
            parameters.append(filters[key])
    if "airport" in filters:
        conditions.append("(f.departure_code = ? OR f.arrival_code = ?)")
        parameters.extend([filters["airport"], filters["airport"]])
    if "year" in filters:
        conditions.append("f.departure_date BETWEEN ? AND ?")
        parameters.extend([f"{filters['year']}-01-01", f"{filters['year']}-12-31"])
    if "airline" in filters:
        conditions.append("instr(casefold(coalesce(f.airline, '')), ?) > 0")
        parameters.append(filters["airline"].casefold())
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    return where, parameters


def count_flights(filters, user_id=None):
    """Count matching flights without joining display-only tables."""
    where, parameters = listing_conditions(filters, user_id)
    return db.query("SELECT COUNT(*) AS total FROM flights f" + where, parameters)[0]["total"]


def list_flights(page, filters, user_id=None):
    """Return one page and its exact total in the original list order."""
    where, parameters = listing_conditions(filters, user_id)
    order = (" ORDER BY f.departure_date DESC, f.id DESC"
             if user_id is not None else " ORDER BY f.id DESC")
    offset = (page - 1) * PAGE_SIZE
    rows = db.query(FLIGHT_SELECT + where + order + " LIMIT ? OFFSET ?",
                    parameters + [PAGE_SIZE + 1, offset])
    if not rows:
        return [], 0
    total = count_flights(filters, user_id) if len(rows) > PAGE_SIZE else offset + len(rows)
    return rows[:PAGE_SIZE], total


def delete(flight_id, user_id):
    """Delete only the owner's entry."""
    db.execute("DELETE FROM flights WHERE id = ? AND user_id = ?", [flight_id, user_id])


def profile_statistics(user_id, year, diary_total=None):
    """Reuse the full diary total when the history already provides it."""
    if diary_total is None:
        diary_total = count_flights({}, user_id)
    return {
        "total": diary_total,
        "year": year,
        "this_year": flights_in_year(user_id, year),
        "airports": airport_count(user_id),
        "top_airports": top_airports(user_id),
        "ratings": rating_statistics(user_id),
    }


def flights_in_year(user_id, year):
    """Count the traveller's flights departing within the selected calendar year."""
    return count_flights({"year": f"{year:04d}"}, user_id)


def rating_statistics(user_id):
    """Return the average and sample count, both excluding missing overall ratings."""
    return db.query("""SELECT AVG(r.overall_rating) AS average_rating,
        COUNT(r.overall_rating) AS rated_flights
        FROM flights f JOIN flight_reviews r ON r.flight_id = f.id
        WHERE f.user_id = ?""", [user_id])[0]


# UNION counts an airport once per flight, even when departure and arrival are the same.
AIRPORT_VISITS = """WITH visits AS (
    SELECT id, departure_code AS code FROM flights WHERE user_id = ?
    UNION
    SELECT id, arrival_code AS code FROM flights WHERE user_id = ?
) """


def airport_count(user_id):
    """Count distinct departure and arrival codes across the traveller's diary."""
    return db.query(AIRPORT_VISITS + "SELECT COUNT(DISTINCT code) AS total FROM visits",
                    [user_id, user_id])[0]["total"]


def top_airports(user_id):
    """Return the three most-used airports, breaking equal counts by airport code."""
    return db.query(AIRPORT_VISITS + """SELECT v.code, a.name, COUNT(*) AS total
        FROM visits v LEFT JOIN airports a ON a.iata_code = v.code
        GROUP BY v.code, a.name ORDER BY total DESC, v.code LIMIT 3""", [user_id, user_id])
