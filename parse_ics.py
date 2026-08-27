import sys
import json
import re
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
 
ICS_PATH = "/home/claude/data/calendars/utd_fall2026.ics"
CT = ZoneInfo("America/Chicago")
 
BYDAY_MAP = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
 
 
def unfold(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    out = []
    for line in lines:
        if line.startswith(" ") or line.startswith("\t"):
            if out:
                out[-1] += line[1:]
            else:
                out.append(line[1:])
        else:
            out.append(line)
    return out
 
 
def unescape(val):
    return (
        val.replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\\\", "\\")
    )
 
 
def parse_dt(value, params):
    # value like 20260825T100000, params dict may have TZID.
    # Also handles VALUE=DATE all-day values like 20260909 (no time component).
    if "T" not in value:
        dt = datetime.strptime(value, "%Y%m%d")
        return dt.replace(tzinfo=CT)
    if "TZID" in params:
        tz = ZoneInfo(params["TZID"])
    elif value.endswith("Z"):
        tz = ZoneInfo("UTC")
        value = value[:-1]
    else:
        tz = CT
    dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
    return dt.replace(tzinfo=tz)
 
 
def parse_prop_line(line):
    # PROP;PARAM=VAL;PARAM2=VAL2:value
    if ":" not in line:
        return None, {}, None
    head, value = line.split(":", 1)
    parts = head.split(";")
    name = parts[0]
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k] = v
    return name, params, value
 
 
def parse_events(path):
    lines = unfold(open(path, encoding="utf-8").read())
    events = []
    cur = None
    in_valarm = False
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {"exdates": []}
            in_valarm = False
            continue
        if line == "END:VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
            in_valarm = False
            continue
        if line == "BEGIN:VALARM":
            in_valarm = True
            continue
        if line == "END:VALARM":
            in_valarm = False
            continue
        if cur is None or in_valarm:
            continue
        name, params, value = parse_prop_line(line)
        if name is None:
            continue
        if name == "DTSTART":
            cur["dtstart"] = parse_dt(value, params)
        elif name == "DTEND":
            cur["dtend"] = parse_dt(value, params)
        elif name == "RRULE":
            cur["rrule"] = value
        elif name == "EXDATE":
            cur["exdates"].append(parse_dt(value, params))
        elif name == "SUMMARY":
            cur["summary"] = unescape(value)
        elif name == "LOCATION":
            cur["location"] = unescape(value)
        elif name == "DESCRIPTION":
            cur["description"] = unescape(value)
        elif name == "UID":
            cur["uid"] = value
    return events
 
 
def parse_rrule(rrule):
    parts = dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)
    freq = parts.get("FREQ")
    byday = parts.get("BYDAY", "").split(",") if "BYDAY" in parts else []
    until = None
    if "UNTIL" in parts:
        u = parts["UNTIL"]
        if u.endswith("Z"):
            until = datetime.strptime(u[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=ZoneInfo("UTC"))
        else:
            until = datetime.strptime(u, "%Y%m%dT%H%M%S").replace(tzinfo=CT)
    return freq, byday, until
 
 
def expand_for_window(ev, window_start, window_end):
    """Return list of (start_dt, end_dt) occurrences overlapping [window_start, window_end)."""
    dtstart = ev["dtstart"]
    dtend = ev.get("dtend", dtstart)
    duration = dtend - dtstart
    occurrences = []
 
    if "rrule" not in ev:
        if dtstart < window_end and dtend > window_start:
            occurrences.append((dtstart, dtend))
        return occurrences
 
    freq, byday, until = parse_rrule(ev["rrule"])
    if freq != "WEEKLY":
        # not needed for this calendar; fall back to treating as single event
        if dtstart < window_end and dtend > window_start:
            occurrences.append((dtstart, dtend))
        return occurrences
 
    exdates = {d.date() for d in ev.get("exdates", [])}
    target_days = {BYDAY_MAP[b] for b in byday} if byday else {dtstart.weekday()}
 
    # iterate each date in the window and check weekday + range + exdate
    day = window_start.date()
    end_day = window_end.date()
    while day <= end_day:
        if day >= dtstart.date() and (until is None or day <= until.date()):
            if day.weekday() in target_days and day not in exdates:
                occ_start = datetime.combine(day, dtstart.timetz())
                occ_end = occ_start + duration
                if occ_start < window_end and occ_end > window_start:
                    occurrences.append((occ_start, occ_end))
        day += timedelta(days=1)
    return occurrences
 
 
def main():
    args = sys.argv[1:]
    days = 2  # today + tomorrow, matches the morning skill's "today 00:00 -> tomorrow 24:00"
    start_date = datetime.now(CT).date()  # "today" defined in America/Chicago, not container-local time
    positional = []
    i = 0
    while i < len(args):
        if args[i] == "--days":
            days = int(args[i + 1])
            i += 2
        else:
            positional.append(args[i])
            i += 1
    if positional:
        start_date = datetime.strptime(positional[0], "%Y-%m-%d").date()
 
    window_start = datetime.combine(start_date, datetime.min.time(), tzinfo=CT)
    window_end = window_start + timedelta(days=days)
 
    events = parse_events(ICS_PATH)
    results = []
    for ev in events:
        for occ_start, occ_end in expand_for_window(ev, window_start, window_end):
            results.append(
                {
                    "summary": ev.get("summary", ""),
                    "location": ev.get("location", ""),
                    "description": ev.get("description", ""),
                    "start": occ_start.isoformat(),
                    "end": occ_end.isoformat(),
                    "all_day": occ_start.time() == occ_end.time() == datetime.min.time(),
                }
            )
 
    results.sort(key=lambda r: r["start"])
    print(json.dumps({"window_start": window_start.isoformat(), "window_end": window_end.isoformat(), "events": results}, indent=2))
 
 
if __name__ == "__main__":
    main()
