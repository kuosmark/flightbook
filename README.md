# Flightbook

Flightbook is a social flight diary for the University of Helsinki’s *Tietokannat ja web-ohjelmointi* course.
Anyone can browse and search flight entries. Sign in to log a flight. Only you can edit or delete your own entries.

## Features

- Log, edit, and delete flights with their route, departure date, and optional details like airline, flight number, and cabin class.
- Add optional 1–5 star ratings for the overall experience, seat comfort, cabin service, food and drinks, entertainment, and Wi-Fi, plus a written review of up to 5,000 characters.
- Explore recent flight entries from all travellers, or open My profile for your statistics and flight history.
- Filter Explore and profile histories by departure airport, arrival airport, airline, flight number, or departure year.
- Add a flight from the shared navigation. Existing My flights bookmarks redirect to your profile.
- Browse public traveller profiles with searchable flight histories, ordered by departure date.
- See each traveller's total flights, distinct airports, flights this year, three most-used airports,
  and average overall rating with the number of rated flights.

On a profile, select an airport’s flight count to see departures and arrivals there, or select
the current-year flight count to see that year’s history.

Profile statistics cover the full diary regardless of search filters. Airports count once per flight,
including departures and arrivals. Ties in the top three are ordered by airport code. Average ratings
exclude unrated flights. The current year follows the server's calendar date.

Filtering or changing pages on a profile takes you to its flight history. After editing an entry
or commenting, the back link on the flight returns to the original list, filters, and page.
Cancelling Add flight or deleting an entry also returns you to that list. If deletion empties
the last page, Flightbook opens the nearest remaining page with the same filters.

Anyone can read comments. Sign in to post up to 2,000 characters. Signing in or creating an
account from a discussion returns you to that flight's comments. Authors can edit and delete
their comments, and flight owners can delete comments on their entries. Deleting a flight
also removes its comments. A message confirms each deletion.

If a form expires, Flightbook offers a link to reopen it. Missing pages and permission errors
include a link back to Explore.

Built with Python 3.12, Flask, SQLite, raw SQL, Jinja, HTML, and CSS. The airport finder searches
a [bundled snapshot](data/README.md) by city, airport name, or three-letter IATA code and works
offline. Flight entries must use airports from this list. Existing entries with unlisted codes
remain readable, but their airports must be corrected before edits can be saved.

On the flight details step, you can enter an overall rating and a written review. Expand
**Rate individual aspects** to add category ratings. The section opens automatically when it
contains ratings or a field needs correction. A summary links to invalid fields on the form.

## Run locally

### First-time setup

Install Git and Python 3.12, then clone the repository:

```sh
git clone https://github.com/kuosmark/flightbook.git
cd flightbook
```

Create and activate the virtual environment:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
```

On Windows PowerShell, use `py -3.12 -m venv .venv` and `.venv\Scripts\Activate.ps1` instead.

Install the dependencies and initialize Flightbook:

```sh
python -m pip install -r requirements.txt
python -m flask --app app init-db
```

This creates the database, imports airport and category data, and generates a private
session key in `instance/session.key`. You can run `init-db` again without replacing
the key or losing accounts and flights.

When updating an existing installation to use ratings, reviews, or comments, run
`python -m flask --app app init-db` again to add any missing tables before starting the app.

### Start the app

From the project directory with the virtual environment active, run:

```sh
python -m flask --app app run --debug
```

Open [localhost:5000](http://127.0.0.1:5000). The diary starts empty. Create an account and add your first flight.

If the port is busy, append `--port 5001` to the run command and open [localhost:5001](http://127.0.0.1:5001). Stop the local server with Ctrl+C.

On later starts, activate the environment and run the same Flask command.
If you already set `FLIGHTBOOK_SECRET_KEY`, Flightbook uses it instead of the local key.

## Development checks

With the virtual environment active, install and run the development tools:

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pylint --rcfile=pyproject.toml *.py tests
python -m unittest discover -s tests -v
```

Tests use a temporary database and won’t change your diary.

On 28 November 2026, all 91 tests passed and Pylint scored 10.00/10 with the repository settings.
