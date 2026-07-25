"""
Google Places API (New) — Text Search integration.

We use searchText, which returns phone + website directly in one call, so no
separate Place Details request is needed. Billing is per request (each returns
up to 20 results); the FieldMask below stays within the Enterprise SKU tier.
"""

import os
import time

import requests

import util

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"

# Enterprise-tier fields: name, address, phone, website, hours, location.
# NOTE: adding places.rating / places.userRatingCount would bump every request
# to the pricier "Enterprise + Atmosphere" SKU, so we deliberately leave them out.
PLACE_FIELDS = [
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.internationalPhoneNumber",
    "places.websiteUri",
    "places.regularOpeningHours.weekdayDescriptions",
    "places.location",
]
FIELD_MASK = ",".join(PLACE_FIELDS + ["nextPageToken"])

# Category -> list of Google text-search keywords. Multi-keyword categories run
# one search per keyword and merge/dedup, so a broad category like "Stays" pulls
# homestays + hostels + hotels + guest houses + resorts in one go.
KEYWORDS = {
    "Restaurants":       ["restaurants"],
    "Cafes":             ["cafes", "coffee shops"],
    "Bars & Pubs":       ["bars", "pubs"],
    "Fast Food":         ["fast food restaurants"],
    "Gyms":              ["gyms", "fitness centers"],
    "Hotels":            ["hotels"],
    "Homestays":         ["homestays"],
    "Hostels":           ["hostels"],
    "Guest Houses":      ["guest houses"],
    "Resorts":           ["resorts"],
    "Stays (all types)": ["hotels", "homestays", "hostels", "guest houses",
                          "resorts", "lodges", "serviced apartments"],
    "Hospitals":         ["hospitals"],
    "Clinics":           ["clinics"],
    "Pharmacies":        ["pharmacies", "medical stores"],
    "Banks":             ["banks"],
    "ATMs":              ["atms"],
    "Schools":           ["schools"],
    "Colleges":          ["colleges"],
    "Supermarkets":      ["supermarkets", "grocery stores"],
    "Salons / Beauty":   ["salons", "beauty parlours", "spas"],
    "Clothing Stores":   ["clothing stores", "boutiques"],
    "Car Repair":        ["car repair", "car service centers"],
    "Real Estate":       ["real estate agents", "property dealers"],
}

# Google Text Search caps a single query at 3 pages (~60 results). Keeping this
# explicit also bounds how many billable requests one scrape can fire.
MAX_PAGES = 3


class GooglePlacesError(Exception):
    pass


def _api_key():
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        raise GooglePlacesError(
            "Google Maps API key not configured. Add GOOGLE_MAPS_API_KEY to your .env file."
        )
    return key


def _run_search(query, max_pages):
    """Run a single text query with pagination; return parsed places."""
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": _api_key(),
        "X-Goog-FieldMask": FIELD_MASK,
    }
    results = []
    page_token = None
    for _ in range(max_pages):
        body = {"textQuery": query, "pageSize": 20}
        if page_token:
            body["pageToken"] = page_token
        resp = requests.post(PLACES_URL, json=body, headers=headers, timeout=30)
        if resp.status_code != 200:
            raise GooglePlacesError(_error_message(resp))
        data = resp.json()
        for place in data.get("places", []):
            results.append(_parse_place(place))
        page_token = data.get("nextPageToken")
        if not page_token:
            break
        time.sleep(2)  # a fresh nextPageToken needs a moment before it is valid
    return results


def _merge_keywords(keywords, city, max_pages):
    """Search each keyword in the city and merge, deduped by place id."""
    results, seen = [], set()
    for kw in keywords:
        query = f"{kw} in {city}" if city else kw
        for place in _run_search(query, max_pages):
            pid = place.get("osm_id")
            if pid and pid in seen:
                continue
            seen.add(pid)
            results.append(place)
    return results


def search(city, category, max_pages=MAX_PAGES):
    """Scrape a predefined category (may expand to several keywords)."""
    keywords = KEYWORDS.get(category, [category])
    return _merge_keywords(keywords, city, max_pages)


def search_term(term, city, max_pages=MAX_PAGES):
    """Scrape a single custom keyword/phrase."""
    return _merge_keywords([term], city, max_pages)


def _parse_place(p):
    hours = ""
    weekday = (p.get("regularOpeningHours") or {}).get("weekdayDescriptions")
    if weekday:
        hours = "; ".join(weekday)
    loc = p.get("location") or {}
    return {
        # Stored in the osm_type/osm_id columns as a generic source id so
        # dedup works the same way it does for OSM rows.
        "osm_type": "google",
        "osm_id": p.get("id"),
        "name": (p.get("displayName") or {}).get("text", ""),
        "address": p.get("formattedAddress", ""),
        "phone": util.normalize_phone(p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber", "")),
        "website": p.get("websiteUri", ""),
        "email": "",
        "opening_hours": hours,
        "lat": loc.get("latitude"),
        "lon": loc.get("longitude"),
    }


def _error_message(resp):
    try:
        err = resp.json().get("error", {})
        msg = err.get("message", resp.text[:200])
        return f"Google Places error ({resp.status_code}): {msg}"
    except ValueError:
        return f"Google Places error ({resp.status_code}): {resp.text[:200]}"
