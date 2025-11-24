import requests
from datetime import datetime, timedelta, time
import pytz
from utils.state_timezones import get_timezone_for_state
import azure.functions as func
import json


def format_datetime(dt):
    # Offset in minutes
    offset_minutes = int(dt.utcoffset().total_seconds() / 60)

    # Map offsets to full names
    tz_full_names = {
        -480: "Pacific Standard Time",   # UTC-8
        -420: "Pacific Daylight Time",   # UTC-7
    }

    full_name = tz_full_names.get(offset_minutes, dt.tzinfo.tzname(dt))

    # Build final string
    return dt.strftime(f"%A %B %#d, %Y at %#I:%M %p {full_name}")



def parse_requested_datetime(dt_str, customer_tz):
    """
    Input format example: '2025-11-19 3:30 PM'
    Output: timezone-aware datetime in customer's timezone
    """
    try:
        naive = datetime.strptime(dt_str, "%Y-%m-%d %I:%M %p")
        return customer_tz.localize(naive)
    except Exception:
        raise ValueError("requested_date_time must be in format YYYY-MM-DD HH:MM AM/PM")


def is_in_business_hours(dt):
    """Return True if dt (timezone aware) is between 8AM–5PM inclusive."""
    start = time(8, 0)
    end = time(17, 0)
    return start <= dt.time() <= end


def handle_leadconnector_request(req):
    orgid = req.params.get("orgid")
    mode = req.params.get("mode")
    requested_dt_str = req.params.get("requested_date_time")
    state_code = req.params.get("state_code")
    calendar_id = req.params.get("calendar_id")

    if not orgid or not state_code:
        return func.HttpResponse(
            "Missing parameters: orgid, state_code",
            status_code=400
        )

    # 1️⃣ Determine customer timezone from state_code
    customer_tz = pytz.timezone(get_timezone_for_state(state_code))

    # 2️⃣ Get token
    auth_token = req.params.get("token") or req.headers.get("Authorization")
    if not auth_token:
        return func.HttpResponse("Missing API token", status_code=400)

    # 3️⃣ Build request to LeadConnector
    now_utc = datetime.now(pytz.utc)
    start_ms = int(now_utc.timestamp() * 1000)
    end_ms = int((now_utc + timedelta(days=7)).timestamp() * 1000)

    url = f"https://services.leadconnectorhq.com/calendars/{calendar_id}/free-slots"
    headers = {"Authorization": f"Bearer {auth_token}"}
    params = {"startDate": start_ms, "endDate": end_ms}

    api_res = requests.get(url, headers=headers, params=params)

    if api_res.status_code != 200:
        return func.HttpResponse(f"API Error: {api_res.text}", status_code=500)

    data = api_res.json()

    # 4️⃣ Flatten provider slots (tz-aware)
    provider_slots = []
    for _, obj in data.items():
        if isinstance(obj, dict) and "slots" in obj:
            for slot_str in obj["slots"]:
                dt_provider = datetime.fromisoformat(slot_str)
                provider_slots.append(dt_provider)

    if not provider_slots:
        return func.HttpResponse(json.dumps([]), mimetype="application/json")

    provider_tz = provider_slots[0].tzinfo

    # --------------------------------------------------
    # NEW LOGIC: REQUESTED DATETIME CASE
    # --------------------------------------------------
    if requested_dt_str:
        # Parse requested time in customer timezone
        requested_customer = parse_requested_datetime(requested_dt_str, customer_tz)

        # Convert to provider timezone
        requested_provider = requested_customer.astimezone(provider_tz)

        # Start-of-day in provider timezone
        start_day_provider = requested_provider.replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        # Filter all slots on or after start of requested day
        eligible_slots = [slot for slot in provider_slots if slot >= start_day_provider]

        # Convert eligible times → customer's timezone
        times_customer = [slot.astimezone(customer_tz) for slot in eligible_slots]

        # Filter business hours (8am–5pm)
        times_customer = [dt for dt in times_customer if is_in_business_hours(dt)]

        # ⭐ SORT BY CLOSENESS TO REQUESTED TIME
        times_customer = sorted(
            times_customer,
            key=lambda dt: abs(dt - requested_customer)
        )

    else:
        # ---------------------------------------
        # NO REQUESTED TIME → FUTURE ONLY
        # ---------------------------------------
        now_provider = datetime.now(provider_tz)
        eligible_slots = [slot for slot in provider_slots if slot >= now_provider]

        # Convert → customer timezone
        times_customer = [slot.astimezone(customer_tz) for slot in eligible_slots]

        # Filter business hours (8am–5pm)
        times_customer = [dt for dt in times_customer if is_in_business_hours(dt)]

    # 7️⃣ Format final output
    formatted = [format_datetime(dt) for dt in times_customer]

    return func.HttpResponse(
        json.dumps(formatted),
        mimetype="application/json",
        status_code=200
    )
