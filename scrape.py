import argparse
import requests
import json
import random
import re
import os
import time
from tqdm.cli import tqdm
import logging
import os

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.WARNING)

## Create the tmp directory if it doesn't exist
if not os.path.exists('tmp'):
    os.makedirs('tmp')

## Create the logs directory if it doesn't exist
if not os.path.exists('logs'):
    os.makedirs('logs')

CACHE_FILE = "tmp/good_list_cache.json"

def fetch_locations():
    url = 'https://services3.arcgis.com/b9WvedVPoizGfvfD/arcgis/rest/services/V_Swim_Locations_2022/FeatureServer/0/query?f=json&where=Show_On_Map%20=%20%27Yes%27&returnGeometry=true&spatialRel=esriSpatialRelIntersects&outFields=*&outSR=102100&resultOffset=0&resultRecordCount=5000'
    response = requests.get(url)
    response.raise_for_status()
    return response.json()['features']

def fetch_locations_with_retries(max_retries=3, backoff_factor=2):
    retries = 0
    delay = 1  # Initial delay in seconds

    while retries < max_retries:
        try:
            return fetch_locations()  # Attempt to fetch locations
        except Exception as e:
            retries += 1
            logger.info(f"Attempt {retries} failed: {e}")
            if retries < max_retries:
                logger.info(f"Retrying in {delay} seconds...")
                time.sleep(delay)
                delay *= backoff_factor  # Exponential backoff
            else:
                logger.warning("All retries failed.")
                raise

def process_locations(locations):
    # Return all locations - we'll filter based on actual schedule data later
    location_list = []
    for location in locations:
        location_list.append(location['attributes'])

    logger.info(f"Total locations to process: {len(location_list)}")
    return location_list

def load_good_list_from_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, 'r') as file:
            return json.load(file)
    return None

def save_good_list_to_cache(good_list):
    with open(CACHE_FILE, 'w') as file:
        json.dump(good_list, file)

def fetch_with_retries(url, max_retries=3, backoff_factor=2):
    retries = 0
    delay = 1  # Initial delay in seconds

    while retries < max_retries:
        try:
            response = requests.get(url)
            if response.status_code == 404:
                logger.info(f"404 returned for URL {url}.")
                return response
            response.raise_for_status()
            return response
        except Exception as e:
            retries += 1
            logger.info(f"Attempt {retries} failed for URL {url}: {e}")
            if retries < max_retries:
                logger.info(f"Retrying in {delay} seconds...")
                time.sleep(delay)
                delay *= backoff_factor
            else:
                logger.warning(f"All retries failed for URL {url}.")
                raise

from datetime import datetime, timedelta


def now_toronto():
    """Current date/time in Toronto. The pools and users are all in Toronto, so
    the "current week" must be anchored to Toronto's calendar, not the server's
    UTC clock — otherwise, when the server (UTC) crosses midnight into a new week
    before Toronto does (e.g. Sunday ~8pm-midnight ET), the scraper drops the day
    users still consider "today" and the site shows no pools for it.

    Uses the stdlib zoneinfo (Python 3.9+), or the backports.zoneinfo shim on the
    VM's Python 3.8. The tzdata pip package is pinned in requirements.txt so the
    IANA database is guaranteed present regardless of the OS.

    Deliberately does NOT fall back to naive UTC on error: silently using the
    wrong timezone reintroduces that exact bug with no signal. A missing tz
    database therefore raises loudly (ZoneInfoNotFoundError) instead."""
    try:
        from zoneinfo import ZoneInfo          # Python 3.9+
    except ImportError:                          # Python 3.8 (production VM)
        from backports.zoneinfo import ZoneInfo  # provided by backports.zoneinfo
    return datetime.now(ZoneInfo("America/Toronto"))


def convert_to_new_format(obj, week_offset=0, swim_type_title=None):
    """
    Converts the input dictionary into the specified format.

    Args:
        obj (dict): Input dictionary with fields like id, day, title, status, etc.
        week_offset (int): 0 for current week, 1 for next week
        swim_type_title (str): The swim type title (e.g., "Lane Swim: Long Course (50m)")

    Returns:
        dict: Reformatted dictionary with datetime objects and structured fields.
    """
    # Map days of the week to integers (Monday=0, Sunday=6)
    days_of_week = {
        "monday": 0,
        "tuesday": 1,
        "wednesday": 2,
        "thursday": 3,
        "friday": 4,
        "saturday": 5,
        "sunday": 6
    }

    # Get the current date (Toronto time) and calculate the start of the week (Monday)
    today = now_toronto()
    start_of_week = today - timedelta(days=today.weekday())  # Monday of the current week

    # Add week offset for next week data
    start_of_week = start_of_week + timedelta(weeks=week_offset)

    # Determine the date for the given day
    day_name = obj.get("day", "").lower()
    day_offset = days_of_week.get(day_name, 0)
    day_date = start_of_week + timedelta(days=day_offset)

    # Extract start and end times from the "title" field
    time_range = obj.get("title", "").split(" - ")
    start_time_str = time_range[0] if len(time_range) > 0 else None
    end_time_str = time_range[1] if len(time_range) > 1 else None

    # Combine the date and times into datetime objects
    start_datetime = datetime.strptime(f"{day_date.date()} {start_time_str}", "%Y-%m-%d %I:%M %p") if start_time_str else None
    end_datetime = datetime.strptime(f"{day_date.date()} {end_time_str}", "%Y-%m-%d %I:%M %p") if end_time_str else None

    # Extract pool length from swim type title. Toronto encodes it as a
    # parenthetical like "(50m)" or "(25m)" (and occasionally yards, e.g.
    # "(25y)"). Most plain "Lane Swim" titles carry no length -> "Unknown".
    pool_length = "Unknown"
    if swim_type_title:
        length_match = re.search(r'\((\d+)\s*([my])\)', swim_type_title, re.IGNORECASE)
        if length_match:
            pool_length = f"{length_match.group(1)}{length_match.group(2).lower()}"

    # Return the reformatted dictionary
    return {
        "status": obj.get("status", "").lower(),
        "start_time": start_datetime.strftime("%Y-%m-%dT%H:%M:%S") if start_datetime else None,
        "end_time": end_datetime.strftime("%Y-%m-%dT%H:%M:%S") if end_datetime else None,
        "id": int(obj.get("id", 0)),
        "pool_length": pool_length
    }


# Lane-swim titles that are demographic/age-restricted and intentionally NOT
# counted as general lane swims (matches the app's existing scope: no women's-only,
# men's-only, or 65+ sessions).
EXCLUDED_LANE_SWIM_QUALIFIERS = ('(women)', '(men)', 'older adult', 'adapted')

def is_general_lane_swim(title: str) -> bool:
    """True for open lane-swim sessions. Accepts plain "Lane Swim", course
    variants ("... Long Course (50m)"), venue-named variants
    ("Lane Swim (Giovanni Caboto)") and "Quiet (No Music)"; excludes the
    demographic/age-restricted variants above."""
    if not title or not title.startswith('Lane Swim'):
        return False
    lowered = title.lower()
    return not any(q in lowered for q in EXCLUDED_LANE_SWIM_QUALIFIERS)

def process_swim_data(raw_swim_data: dict, week_offset=0) -> dict:
    swim_data_objs = [program["days"] for program in raw_swim_data['programs'] if program['program'] == 'Swim - Drop-In']
    if len(swim_data_objs) == 0:
        return []
    elif len(swim_data_objs) > 1:
        logger.warning(f"Warning: Found {len(swim_data_objs)} swim data objects. Using the first one.")
    swim_data_objs = swim_data_objs[0]
    flattened_swim_sessions = []
    for swim_data_obj in swim_data_objs:
        if is_general_lane_swim(swim_data_obj['title']) and swim_data_obj['status'] == 'active':
            filtered_sessions = [session for session in swim_data_obj['times'] if session['status'] == 'active']
            swim_type_title = swim_data_obj['title']
            flattened_swim_sessions.extend([convert_to_new_format(session, week_offset, swim_type_title) for session in filtered_sessions])
    logger.info(f"Found {len(flattened_swim_sessions)} active lane swim sessions for week offset {week_offset}.")
    return flattened_swim_sessions

    

def decode_schedule_body(content: bytes) -> str:
    """The City has served these feeds as UTF-16 (with BOM) and, since ~Oct 2026,
    as plain UTF-8. Detect by BOM / null bytes rather than assuming one."""
    if content.startswith((b'\xff\xfe', b'\xfe\xff')):
        return content.decode('utf-16', errors='replace')
    if b'\x00' in content[:64]:
        return content.decode('utf-16-le', errors='replace')
    return content.decode('utf-8-sig', errors='replace')


def process_locations_with_data(locations, good_list_file):
    updated_good_list = []

    for location in tqdm(locations):
        location_id = location['locationid']
        logger.info(f"Processing location: {location_id}")

        all_swim_data = []

        # Fetch both current week and next week (reverting to simple assumption for now)
        for week_num, week_offset in [(1, 0), (2, 1)]:
            url = f"https://www.toronto.ca/data/parks/live/locations/{location_id}/swim/week{week_num}.json"

            try:
                response = fetch_with_retries(url)
                raw_response = decode_schedule_body(response.content)

                # Remove invalid characters at the start of the response
                cleaned_response = re.sub(r'^[^\{]*', '', raw_response)

                if cleaned_response == "":
                    logger.info(f"Empty response for location {location_id} week {week_num}.")
                    continue

                # Parse the cleaned JSON
                data = json.loads(cleaned_response)

                # Process the swim data for this week
                week_swim_data = process_swim_data(data, week_offset)
                all_swim_data.extend(week_swim_data)

            except json.JSONDecodeError as e:
                logger.warning(f"JSON decoding failed for location {location_id} week {week_num}: {e}")
            except Exception as e:
                logger.error(f"Failed to fetch data for location {location_id} week {week_num}: {e}")

            # Wait between requests
            time.sleep(0.25 + random.uniform(0, 0.25))

        # Only include locations that have actual lane swim data
        if all_swim_data:
            location['swim_data'] = all_swim_data
            updated_good_list.append(location)
        else:
            logger.info(f"No lane swim data found for location {location_id}, skipping.")

        # Wait between locations
        time.sleep(0.25 + random.uniform(0, 0.25))

    # Save the updated good list to the file
    with open(good_list_file, 'w', encoding='utf-8') as f:
        json.dump(updated_good_list, f, ensure_ascii=False, indent=4)
    logger.info(f"Updated good list saved to {good_list_file}")

def tag_pool_type(pools):
    """Tag each pool as Indoor or Outdoor (case insensitive) instead of dropping
    outdoor pools. Outdoor lane swims are kept so the frontend can display and
    filter by them."""
    outdoor_count = 0

    for pool in pools:
        pool_name = pool.get('complexname', '').lower()
        location_type = pool.get('location_type', '').lower()

        if 'outdoor' in pool_name or 'outdoor' in location_type:
            pool['pool_type'] = 'Outdoor'
            outdoor_count += 1
        else:
            pool['pool_type'] = 'Indoor'

    logger.info(f"Tagged {outdoor_count} outdoor and {len(pools) - outdoor_count} indoor pools.")
    return pools

def deduplicate_pools(pools):
    """Deduplicate pools by name while preserving all swim times"""
    pool_map = {}
    duplicate_count = 0

    for pool in pools:
        pool_name = pool.get('complexname', '')

        if pool_name in pool_map:
            # Merge swim data from duplicate pool
            existing_pool = pool_map[pool_name]
            if 'swim_data' in pool and 'swim_data' in existing_pool:
                existing_pool['swim_data'].extend(pool['swim_data'])
            elif 'swim_data' in pool:
                existing_pool['swim_data'] = pool['swim_data']
            duplicate_count += 1
            logger.info(f"Merged duplicate pool: {pool_name}")
        else:
            pool_map[pool_name] = pool

    logger.info(f"Deduplicated {duplicate_count} pools. {len(pool_map)} unique pools remaining.")
    return list(pool_map.values())

def log_scrape_completion():
    """Log the completion timestamp to logs/scrape_timestamp.log"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_file = "logs/scrape_timestamp.log"

    with open(log_file, 'a', encoding='utf-8') as f:
        f.write(f"Scrape completed at: {timestamp}\n")

    logger.info(f"Scrape completion logged to {log_file}")

def sanity_check_current_day(pool_data):
    """Guard against the wrong-week bug: the cache must cover today (Toronto).
    Returns (ok, message). ok=False means the current week was likely dropped
    (earliest session is in the future), which is exactly the "no pools today"
    failure — something a plain success/heartbeat cannot detect."""
    today = now_toronto().date().isoformat()
    dates = [s.get("start_time", "")[:10]
             for p in pool_data for s in p.get("swim_data", [])
             if s.get("start_time")]
    if not dates:
        return False, "cache contains zero sessions"
    earliest, latest = min(dates), max(dates)
    today_count = dates.count(today)
    ok = earliest <= today
    return ok, (f"today={today} sessions_today={today_count} "
                f"earliest={earliest} latest={latest} covers_today={ok}")

POOL_LENGTHS_FILE = "pool_lengths.json"


def apply_pool_lengths(pool_data, lengths_file=POOL_LENGTHS_FILE):
    """Set a stable pool-level pool['pool_length'] identifier. There is no length
    in the ArcGIS layer or (usually) the schedule feed, so a curated map fills the
    gap. Precedence:
      (1) length encoded in the City's own schedule title (authoritative, rare),
      (2) curated pool_lengths.json keyed by locationid,
      (3) "Unknown".
    Never fatal — a missing/broken map just leaves lengths Unknown."""
    curated = {}
    try:
        with open(lengths_file, "r", encoding="utf-8") as f:
            curated = json.load(f)
    except FileNotFoundError:
        logger.warning(f"{lengths_file} not found; pool lengths will be title-derived only.")
    except Exception as e:
        logger.error(f"Failed to load {lengths_file} (non-fatal): {e}")

    known = 0
    for pool in pool_data:
        # (1) title-derived: prefer the largest length seen in this pool's sessions
        seen = {s.get("pool_length") for s in pool.get("swim_data", [])} - {"Unknown", None}
        title_len = "50m" if "50m" in seen else ("25m" if "25m" in seen else (sorted(seen)[0] if seen else None))
        # (2) curated by locationid (stringified key)
        entry = curated.get(str(pool.get("locationid"))) or {}
        curated_len = entry.get("length") if entry.get("length") not in (None, "unknown") else None
        pool["pool_length"] = title_len or curated_len or "Unknown"
        if pool["pool_length"] != "Unknown":
            known += 1
    logger.info(f"Pool length known for {known}/{len(pool_data)} pools.")
    return pool_data


def main():
    logger.info("Fetching fresh data from Toronto API...")

    # Always fetch fresh location data
    locations = fetch_locations_with_retries()
    location_list = process_locations(locations)

    # Tag pools as Indoor/Outdoor (previously outdoor pools were dropped here)
    location_list = tag_pool_type(location_list)

    # Process all locations with detailed data and filter by actual schedule content
    process_locations_with_data(location_list, CACHE_FILE)

    # Load the data back and apply deduplication
    with open(CACHE_FILE, 'r', encoding='utf-8') as f:
        pool_data = json.load(f)

    # Deduplicate pools by name while preserving all swim times
    pool_data = deduplicate_pools(pool_data)

    # Tag each pool with a stable length identifier (curated + title-derived)
    pool_data = apply_pool_lengths(pool_data)

    # Save the cleaned data back to the file
    with open(CACHE_FILE, 'w', encoding='utf-8') as f:
        json.dump(pool_data, f, ensure_ascii=False, indent=4)

    logger.info(f"Data cleanup completed. Final pool count: {len(pool_data)}")

    # Regenerate the static, crawlable pool-schedule page for SEO (see prerender.py).
    # Non-fatal: a prerender failure must not fail the scrape.
    try:
        import prerender
        prerender.build()
        prerender.stamp_sitemap()  # keep sitemap lastmod fresh for SEO
    except Exception as e:
        logger.error(f"Prerender failed (non-fatal): {e}")

    # Refresh Toronto beach water-quality advisories (see beaches.py).
    # Non-fatal: a beaches failure must not fail the pool scrape.
    try:
        import beaches
        beaches.build()
        import prerender
        prerender.build_beaches()  # static crawlable snapshot into beaches.html
    except Exception as e:
        logger.error(f"Beaches refresh failed (non-fatal): {e}")

    # Log completion timestamp
    log_scrape_completion()

    # Content sanity check: the cache must cover today (Toronto). Catches the
    # wrong-week bug that a plain heartbeat would miss (scrape "succeeds" but
    # drops the current week).
    ok, msg = sanity_check_current_day(pool_data)
    if ok:
        logger.info(f"Sanity check passed: {msg}")
    else:
        logger.error(f"Sanity check FAILED: {msg}")
    return ok

if __name__ == "__main__":
    import sys
    import obs
    obs.load_dotenv()
    obs.init_sentry(environment="production")
    try:
        scrape_ok = main()
    except Exception as e:
        obs.capture_exception(e)
        obs.ping_healthchecks(success=False)
        raise
    obs.ping_healthchecks(success=bool(scrape_ok))
    if not scrape_ok:
        obs.capture_message(
            "Scrape sanity check failed: cache does not cover today (Toronto)",
            level="error",
        )
        sys.exit(1)