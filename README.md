# Flightbook

Flightbook is a social flight diary built with Python, Flask, and SQLite for the University of Helsinki’s *Tietokannat ja web-ohjelmointi* course. Browse public flights and traveller profiles, or create an account to log, rate, and discuss flights.

![Traveller profile showing flight statistics, most-used airports, and flight history](https://github.com/user-attachments/assets/a11e9285-63dc-4dbc-b6be-2f823abc2353)

## Run locally

You’ll need Git and Python 3.12. Clone the repository and enter the project directory.

```sh
git clone https://github.com/kuosmark/flightbook.git
cd flightbook
```

Create and activate a virtual environment. On macOS or Linux, run:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
```

On Windows, use PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

With the environment active, install Flask, initialize the database, and start the local development server.

```sh
python -m pip install -r requirements.txt
python -m flask --app app init-db
python -m flask --app app run --debug
```

Open [Flightbook on localhost](http://127.0.0.1:5000). Your diary starts empty. Create an account and choose **Add flight**. Enter the route and departure date, then continue to add optional details or save the entry.

**Find airport** searches the bundled airport list offline by city, airport name, or three-letter IATA code. You can type `Malaga` to find Málaga or `Dusseldorf` to find Düsseldorf.

Press Ctrl+C to stop the server. Next time, activate the virtual environment and run the last command again. If port 5000 is busy, append `--port 5001` and open [localhost on port 5001](http://127.0.0.1:5001).

## Using Flightbook

- **Flight diary.** Record the airline, flight number, aircraft, seat, cabin class, and journey purpose. Add an overall rating, a written review of up to 5,000 characters, or expand **Rate individual aspects** to rate seat comfort, cabin service, food and drinks, entertainment, and Wi-Fi. Ratings use a 1–5 scale. Only the owner can edit or delete a flight.
- **Explore and profiles.** Search by departure airport, arrival airport, airline, flight number, or year. Profile histories are ordered by departure date. Flightbook keeps your filters and page when you return from a flight, log in, or create an account.
- **Statistics.** Once you log a flight, your profile shows total flights, distinct airports, flights this year, and up to three of your most-used airports. Select an airport’s count to see arrivals and departures there. The **Flights this year** count links to this year’s flights when it’s above zero.
- **Comments.** Anyone can read a discussion. Sign in to post up to 2,000 characters. Authors can edit and delete their comments. Flight owners can also delete comments on their entries. Deleting a flight removes its discussion.

Statistics cover the full diary regardless of the history filters. Each airport counts once per flight, with ties ordered by airport code. **Average rating** uses only flights with an overall rating and shows how many are included. The current year follows the server’s calendar date.

## Local data and upgrades

Flightbook stores your diary in `flightbook.db` and its private session key in `instance/session.key`. If you set `FLIGHTBOOK_SECRET_KEY`, Flightbook uses that key instead.

After updating Flightbook, activate your virtual environment and run `python -m flask --app app init-db`. This updates the database tables and reference data while preserving your accounts, diary, session key, and existing flight and comment links. Once upgraded, the database retires each flight or comment ID when its entry is deleted. IDs deleted before the upgrade may be reused because older versions kept no record of them.

Older entries with unlisted airports remain readable. To edit one, choose airports from the [bundled airport list](data/README.md).

## Profile performance

With Flask installed, run the benchmark from the project directory.

```sh
python benchmark.py
```

The [benchmark](benchmark.py) creates two temporary databases with the same 1,000 travellers, 100,000 flights and 50,000 ratings. A fixed random seed mixes travellers, dates and routes. The benchmark uses 1 December 2026 as today’s date so the “Flights this year” count stays the same on future runs.

Only one copy has the `flights_user_date` index. The script checks that both copies render identical profiles and show the correct first two pages of Traveller1’s history (20 flights per page, 100 in total).

On 13 December 2026, the median time to generate the first page of `/travellers/Traveller1` fell by **84%** with the index (macOS on Apple silicon, Python 3.12.16, SQLite 3.55.0).

| Flight history | Median | Middle 50% of requests |
| --- | ---: | ---: |
| Without `flights_user_date` | 16.74 ms | 16.64–17.05 ms |
| With `flights_user_date` | 2.72 ms | 2.61–2.85 ms |

After three warm-up requests per database, Flask’s test client made 20 timed requests to each, alternating which went first. Timings cover the flight list, profile statistics and HTML generation. They exclude data setup, network transfer and browser rendering.

SQLite’s query plan showed a full scan of the flights table and a separate sort for the history query without the index. With the index, SQLite could look up the traveller’s flights in departure date order.

## Development checks

With the virtual environment active, run:

```sh
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pylint --rcfile=pyproject.toml *.py tests
python -m unittest discover -s tests -v
```

Pylint 4.1.3 checks the application and tests. We suppress `too-many-public-methods` only for [`FlightsTest`](tests/test_flights.py#L38-L40) so each flight behavior can have its own test method.

Tests use temporary databases and leave your diary intact.

On 13 December 2026, all 115 tests passed and Pylint reported no issues (10.00/10) with the repository settings.
