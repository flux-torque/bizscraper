"""
Business Scraper — backend.

Data source: OpenStreetMap (free, no API key).
  - Nominatim  -> turn a city name into a bounding box
  - Overpass   -> fetch businesses (POIs) of a category inside that box

Scraped results are persisted to SQLite (see db.py) so the Dashboard
can filter/search/export the full history.
"""

import csv
import io
import json
import os
import re
import sqlite3
import time

import requests
from dotenv import load_dotenv
from flask import (Flask, jsonify, redirect, render_template, request,
                   Response, session, url_for)

import db
import google_places
import util

load_dotenv()  # read GOOGLE_MAPS_API_KEY from .env

app = Flask(__name__)
db.init_db()

# Secret key (sessions) and API key both live in the DB, generated once and
# persisted — never hardcoded. API key protects the /api/* endpoints.
app.secret_key = db.ensure_secret("secret_key")
API_KEY = db.ensure_secret("api_key", nbytes=24)

# Paths reachable without a logged-in session.
PUBLIC_PATHS = {"/login", "/logout", "/favicon.ico"}


@app.before_request
def guard():
    """Gate the whole app: dashboard pages need a login; /api/* needs either a
    logged-in session or a valid X-API-Key (so external clients can call it)."""
    path = request.path
    if path.startswith("/static/") or path in PUBLIC_PATHS:
        return
    if path.startswith("/api/"):
        if session.get("admin"):
            return
        key = request.headers.get("X-API-Key") or request.values.get("api_key")
        if key and key == db.get_setting("api_key"):
            return
        return jsonify({"error": "Unauthorized. Provide a valid session or X-API-Key."}), 401
    # everything else = dashboard pages
    if not session.get("admin"):
        return redirect(url_for("login"))

# Be a good API citizen — both services require a descriptive User-Agent.
HEADERS = {"User-Agent": "BusinessScraperPrototype/0.2 (contact: dev.aryangangwar@gmail.com)"}

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

# Multiple Overpass mirrors — some IPs/regions get blocked by one server's WAF,
# so we try them in order until one answers with usable data.
OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.ru/api/interpreter",
]

# Category -> OpenStreetMap tag filters. Keys match google_places.KEYWORDS so
# both sources share the same dropdown. Each category may map to several tags.
CATEGORIES = {
    "Restaurants":       [("amenity", "restaurant")],
    "Cafes":             [("amenity", "cafe")],
    "Bars & Pubs":       [("amenity", "bar"), ("amenity", "pub")],
    "Fast Food":         [("amenity", "fast_food")],
    "Gyms":              [("leisure", "fitness_centre"), ("leisure", "sports_centre")],
    "Hotels":            [("tourism", "hotel")],
    "Homestays":         [("tourism", "guest_house"), ("tourism", "chalet")],
    "Hostels":           [("tourism", "hostel")],
    "Guest Houses":      [("tourism", "guest_house")],
    "Resorts":           [("tourism", "hotel"), ("leisure", "resort")],
    "Stays (all types)": [("tourism", "hotel"), ("tourism", "guest_house"),
                          ("tourism", "hostel"), ("tourism", "motel"),
                          ("tourism", "apartment"), ("tourism", "chalet")],
    "Hospitals":         [("amenity", "hospital")],
    "Clinics":           [("amenity", "clinic"), ("amenity", "doctors")],
    "Pharmacies":        [("amenity", "pharmacy")],
    "Banks":             [("amenity", "bank")],
    "ATMs":              [("amenity", "atm")],
    "Schools":           [("amenity", "school")],
    "Colleges":          [("amenity", "college")],
    "Supermarkets":      [("shop", "supermarket")],
    "Salons / Beauty":   [("shop", "hairdresser"), ("shop", "beauty")],
    "Clothing Stores":   [("shop", "clothes")],
    "Car Repair":        [("shop", "car_repair")],
    "Real Estate":       [("office", "estate_agent"), ("shop", "estate_agent")],
}


def geocode_city(city):
    """Return ((south, north, west, east), display_name) for a city, or None."""
    resp = requests.get(
        NOMINATIM_URL,
        params={"q": city, "format": "json", "limit": 1},
        headers=HEADERS,
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if not data:
        return None
    s, n, w, e = data[0]["boundingbox"]  # [south, north, west, east] as strings
    display = data[0].get("display_name", city)
    return (float(s), float(n), float(w), float(e)), display


def build_overpass_query(filters, bbox):
    s, n, w, e = bbox
    box = f"({s},{w},{n},{e})"
    parts = []
    for key, value in filters:
        for element in ("node", "way", "relation"):
            parts.append(f'{element}["{key}"="{value}"]{box};')
    body = "\n".join(parts)
    return f"[out:json][timeout:60];\n(\n{body}\n);\nout center tags;"


def query_overpass(query):
    """POST the query to each mirror until one returns valid JSON."""
    last_error = None
    for url in OVERPASS_MIRRORS:
        try:
            resp = requests.post(url, data={"data": query}, headers=HEADERS, timeout=90)
            resp.raise_for_status()
            return resp.json().get("elements", [])
        except (requests.RequestException, ValueError) as e:
            last_error = e
            time.sleep(0.5)
            continue
    raise requests.RequestException(f"All Overpass mirrors failed. Last error: {last_error}")


def parse_elements(elements):
    results = []
    seen = set()
    for el in elements:
        tags = el.get("tags", {})
        name = tags.get("name")
        if not name:
            continue  # skip unnamed POIs — not useful as "businesses"

        addr_parts = [
            tags.get("addr:housenumber"),
            tags.get("addr:street"),
            tags.get("addr:suburb"),
            tags.get("addr:city"),
            tags.get("addr:postcode"),
        ]
        address = ", ".join(p for p in addr_parts if p)

        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")

        dedup_key = (name, address, lat, lon)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        results.append({
            "osm_type": el.get("type"),
            "osm_id": el.get("id"),
            "name": name,
            "address": address,
            "phone": util.normalize_phone(tags.get("phone") or tags.get("contact:phone", "")),
            "website": tags.get("website") or tags.get("contact:website", ""),
            "email": tags.get("email") or tags.get("contact:email", ""),
            "opening_hours": tags.get("opening_hours", ""),
            "lat": lat,
            "lon": lon,
        })
    return results


def scrape(city, category):
    filters = CATEGORIES.get(category)
    if not filters:
        raise ValueError(f"Unknown category: {category}")
    geo = geocode_city(city)
    if not geo:
        raise ValueError(f"Could not find city: {city}")
    bbox, display = geo
    query = build_overpass_query(filters, bbox)
    elements = query_overpass(query)
    short_city = display.split(",")[0].strip()
    return parse_elements(elements), short_city


# ---------------------------------------------------------------- routes

@app.route("/")
def index():
    return render_template("index.html", categories=sorted(CATEGORIES.keys()))


# ---------------------------------------------------------------- auth

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        admin = db.verify_admin(request.form.get("username", ""),
                                request.form.get("password", ""))
        if admin:
            session["admin"] = admin["username"]
            session["role"] = admin["role"]
            return redirect(url_for("index"))
        return render_template("login.html", error="Invalid username or password.")
    if session.get("admin"):
        return redirect(url_for("index"))
    return render_template("login.html", error=None)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/api/me")
def api_me():
    return jsonify({"username": session.get("admin"), "role": session.get("role")})


def _master_only():
    return session.get("role") == db.ROLE_MASTER


@app.route("/api/admins", methods=["GET"])
def api_list_admins():
    if not _master_only():
        return jsonify({"error": "Master admin only."}), 403
    return jsonify({"admins": db.list_admins(), "api_key": db.get_setting("api_key")})


@app.route("/api/admins", methods=["POST"])
def api_add_admin():
    if not _master_only():
        return jsonify({"error": "Master admin only."}), 403
    data = request.get_json(silent=True) or request.form
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify({"error": "username and password are required."}), 400
    try:
        db.create_admin(username, password, role=db.ROLE_COADMIN, created_by=session.get("admin"))
    except sqlite3.IntegrityError:
        return jsonify({"error": "That username already exists."}), 400
    return jsonify({"ok": True})


@app.route("/api/admins/<int:admin_id>/delete", methods=["POST"])
def api_delete_admin(admin_id):
    if not _master_only():
        return jsonify({"error": "Master admin only."}), 403
    if not db.delete_admin(admin_id):
        return jsonify({"error": "Cannot delete this admin (master or not found)."}), 400
    return jsonify({"ok": True})


@app.route("/api/scrape", methods=["POST"])
def api_scrape():
    payload = request.get_json(silent=True) or {}
    city = (payload.get("city") or "").strip()
    category = (payload.get("category") or "").strip()
    source = (payload.get("source") or "osm").strip()
    mode = (payload.get("mode") or "category").strip()
    custom_query = (payload.get("query") or "").strip()

    if not city:
        return jsonify({"error": "City is required."}), 400

    try:
        if mode == "custom":
            return _scrape_custom(city, custom_query, source)
        if not category:
            return jsonify({"error": "Category is required."}), 400
        if source == "google":
            results = google_places.search(city, category)
            short_city, source_label = city.split(",")[0].strip(), "Google Places"
        else:
            results, short_city = scrape(city, category)
            source_label = "OpenStreetMap"
    except google_places.GooglePlacesError as e:
        return jsonify({"error": str(e)}), 400
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except requests.RequestException as e:
        return jsonify({"error": f"Upstream request failed: {e}"}), 502

    query_name = f"{category} in {short_city}"
    query_id = db.create_query(query_name, source_label, short_city)
    added, dupes = db.save_businesses(
        results, category, short_city, source=source_label,
        query_id=query_id, query_name=query_name,
    )
    return jsonify({
        "city": short_city,
        "category": category,
        "source": source_label,
        "query_id": query_id,
        "query_name": query_name,
        "found": len(results),
        "added": added,
        "duplicates": dupes,
        "results": results,
    })


def _scrape_custom(city, custom_query, source):
    """Run one or more custom keyword searches (comma/newline separated).

    Each keyword is stored as its own category so the dashboard groups them
    (e.g. "homestays, hostels, hotels" -> three categories).
    """
    if source != "google":
        return jsonify({"error": "Custom queries require the Google Places source."}), 400
    terms = [t.strip() for t in re.split(r"[,\n]+", custom_query) if t.strip()]
    if not terms:
        return jsonify({"error": "Enter at least one keyword for a custom query."}), 400

    short_city = city.split(",")[0].strip()
    union, seen, total_added, query_ids = [], set(), 0, []
    for term in terms:
        results = google_places.search_term(term, city)
        label = term.title()
        query_name = f"{label} in {short_city}"
        query_id = db.create_query(query_name, "Google Places", short_city)
        query_ids.append(query_id)
        added, _ = db.save_businesses(
            results, label, short_city, source="Google Places",
            query_id=query_id, query_name=query_name,
        )
        total_added += added
        for r in results:
            pid = r.get("osm_id")
            if pid and pid in seen:
                continue
            seen.add(pid)
            union.append(r)

    return jsonify({
        "city": short_city,
        "category": ", ".join(t.title() for t in terms),
        "source": "Google Places",
        "query_id": ", ".join(query_ids),
        "found": len(union),
        "added": total_added,
        "duplicates": len(union) - total_added,
        "results": union,
    })


@app.route("/api/businesses")
def api_businesses():
    filters = {
        "q": request.args.get("q", "").strip(),
        "city": request.args.get("city", "").strip(),
        "category": request.args.get("category", "").strip(),
        "has_phone": request.args.get("has_phone", ""),
        "has_website": request.args.get("has_website", ""),
        "query_id": request.args.get("query_id", "").strip(),
        "status": request.args.get("status", "").strip(),
    }
    rows = db.query_businesses(filters)
    return jsonify({"count": len(rows), "results": rows})


@app.route("/api/stats")
def api_stats():
    return jsonify(db.get_stats())


@app.route("/api/cities")
def api_cities():
    """City autocomplete via Photon (OSM-based, built for type-ahead)."""
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify({"results": []})
    try:
        resp = requests.get(
            "https://photon.komoot.io/api/",
            params={"q": q, "limit": 8, "layer": "city"},
            headers=HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        features = resp.json().get("features", [])
    except (requests.RequestException, ValueError):
        return jsonify({"results": []})

    results, seen = [], set()
    for f in features:
        p = f.get("properties", {})
        label = ", ".join(x for x in [p.get("name"), p.get("state"), p.get("country")] if x)
        if label and label not in seen:
            seen.add(label)
            results.append(label)
    return jsonify({"results": results})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    removed = db.clear_all()
    return jsonify({"removed": removed})


@app.route("/api/status", methods=["POST"])
def api_update_status():
    """Update a business status by its BIZ id. Body: {biz_id, status}.

    Accepts JSON, form-encoded, or query params so it works from anything
    (iOS Shortcuts, curl, browser) regardless of the Content-Type sent.
    """
    payload = request.get_json(silent=True) or {}
    biz_id = (payload.get("biz_id") or request.values.get("biz_id") or "").strip()
    status = (payload.get("status") or request.values.get("status") or "").strip()
    if not biz_id or not status:
        return jsonify({"error": "biz_id and status are required."}), 400
    if not db.update_status(biz_id, status):
        return jsonify({"error": "Invalid status or BIZ id not found."}), 400
    return jsonify({"ok": True, "biz_id": biz_id, "status": status})


@app.route("/api/echo", methods=["GET", "POST"])
def api_echo():
    """Debug helper: returns exactly what the request carried, so you can see
    whether a client (e.g. iOS Shortcuts) is actually sending biz_id/status."""
    body = request.get_json(silent=True) or {}
    return jsonify({
        "method": request.method,
        "content_type": request.content_type,
        "parsed_json": body,
        "form_fields": request.form.to_dict(),
        "query_args": request.args.to_dict(),
        "raw_body": request.get_data(as_text=True)[:1000],
        "biz_id_seen": (body.get("biz_id") or request.values.get("biz_id") or ""),
        "status_seen": (body.get("status") or request.values.get("status") or ""),
    })


@app.route("/api/manual", methods=["POST"])
def api_manual():
    """Manually add records from pasted JSON or CSV. Assigns BIZ ids + a QueryId."""
    payload = request.get_json(silent=True) or {}
    fmt = (payload.get("format") or "json").strip().lower()
    raw = payload.get("data") or ""
    default_city = (payload.get("city") or "").strip()
    default_category = (payload.get("category") or "Manual").strip() or "Manual"
    if not raw.strip():
        return jsonify({"error": "No data provided."}), 400

    # Parse into a list of lowercase-keyed dicts.
    try:
        if fmt == "csv":
            reader = csv.DictReader(io.StringIO(raw))
            rows = [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                    for row in reader]
        else:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if not isinstance(parsed, list):
                raise ValueError("JSON must be an object or an array of objects.")
            rows = [{str(k).strip().lower(): ("" if v is None else str(v).strip())
                     for k, v in rec.items()} for rec in parsed]
    except (ValueError, csv.Error) as e:
        return jsonify({"error": f"Could not parse {fmt.upper()}: {e}"}), 400

    # Map common column aliases -> our fields.
    records = []
    for r in rows:
        name = (r.get("name") or r.get("business") or r.get("business_name") or "").strip()
        if not name:
            continue
        records.append({
            "name": name,
            "phone": util.normalize_phone(r.get("phone") or r.get("mobile") or r.get("contact") or ""),
            "website": r.get("website") or r.get("url") or "",
            "address": r.get("address") or "",
            "email": r.get("email") or "",
            "opening_hours": r.get("opening_hours") or r.get("hours") or "",
            "city": r.get("city") or "",
            "category": r.get("category") or "",
        })
    if not records:
        return jsonify({"error": "No valid records found — each row needs at least a 'name'."}), 400

    short_city = default_city.split(",")[0].strip() if default_city else "Manual"
    query_name = f"Manual import in {short_city}" if default_city else "Manual import"
    query_id = db.create_query(query_name, "Manual", short_city)
    added = db.add_manual_records(records, query_id, query_name,
                                  default_city=short_city, default_category=default_category)
    return jsonify({"ok": True, "added": added, "query_id": query_id, "query_name": query_name})


@app.route("/api/leads/<query_id>/<int:count>")
def api_leads(query_id, count):
    """Return up to `count` records from a query that have a phone but no website."""
    leads = db.get_leads(query_id, count)
    return jsonify({"query_id": query_id, "count": len(leads), "results": leads})


@app.route("/api/analytics")
def api_analytics():
    return jsonify(db.get_analytics())


@app.route("/api/filters")
def api_filters():
    return jsonify(db.get_filter_options())


@app.route("/api/export")
def api_export():
    filters = {
        "q": request.args.get("q", "").strip(),
        "city": request.args.get("city", "").strip(),
        "category": request.args.get("category", "").strip(),
        "has_phone": request.args.get("has_phone", ""),
        "has_website": request.args.get("has_website", ""),
        "query_id": request.args.get("query_id", "").strip(),
        "status": request.args.get("status", "").strip(),
    }
    rows = db.query_businesses(filters)

    buf = io.StringIO()
    fields = ["biz_id", "query_id", "query_name", "name", "category", "city",
              "address", "phone", "website", "email", "opening_hours", "status",
              "lat", "lon", "source", "scraped_at"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)

    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=businesses.csv"},
    )


if __name__ == "__main__":
    # Debug on by default for local dev; set FLASK_DEBUG=0 when exposing the
    # server publicly (e.g. via ngrok) so the interactive debugger is disabled.
    debug = os.environ.get("FLASK_DEBUG", "1") != "0"
    app.run(debug=debug, port=5000)
