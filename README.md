# bizscraper

A clean, minimal dashboard for scraping local businesses by **city + category** and working them as leads.

## Features

- **Two data sources**
  - **Google Places (New)** — rich data: phone, website, address, hours (needs an API key)
  - **OpenStreetMap** — free, no key (Nominatim + Overpass, with mirror failover)
- **Scrape** by city (type-ahead city autocomplete via Photon) and category, or a **custom multi-keyword query** (e.g. `homestays, hostels, hotels`)
- **Dashboard** with search + filters (query, status, city, category, phone, website) and CSV export
- **Analytics** — totals, coverage (phone / no-website leads), status breakdown, top cities/categories
- **Lead workflow** — every record gets a unique `BIZ` id and an editable status: `Unattended → Initiated → FollowUp → Dead`
- **Query tracking** — each search is tagged with a `CID` QueryId and name
- Collapsible sidebar, fully responsive

## Stack

Python **Flask** + **SQLite** (no ORM) on the backend; vanilla HTML/CSS/JS single-page frontend.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env         # then add your GOOGLE_MAPS_API_KEY
python app.py                # http://127.0.0.1:5000
```

Set `FLASK_DEBUG=0` to run with the debugger disabled (e.g. when exposing publicly).

## API

| Method | Endpoint | Purpose |
|--------|----------|---------|
| `POST` | `/api/scrape` | Run a scrape (`{city, category, source, mode, query}`) |
| `GET`  | `/api/businesses` | List/filter businesses |
| `GET`  | `/api/leads/<query_id>/<count>` | Records with a phone but **no website** |
| `POST` | `/api/status` | Update status by `{biz_id, status}` (JSON, form, or query params) |
| `GET`  | `/api/analytics` | Aggregate stats |
| `GET`  | `/api/filters` | Distinct cities / categories / queries / statuses |
| `GET`  | `/api/cities?q=` | City autocomplete |
| `GET`  | `/api/export` | CSV of the current filter |
| `POST` | `/api/clear` | Delete all records |

Statuses are case-sensitive: `Unattended`, `Initiated`, `FollowUp`, `Dead`.
