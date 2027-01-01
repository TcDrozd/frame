"""Reference implementation of the Frame v3 contract.

README.md beside this file is the specification; cases/*.json are the shared
tests. Everything here is a pure function of its arguments: no clock, disk or
network, and nothing outside the standard library.

Times are whole seconds since 1970 UTC unless the name ends in `_ms`.
"""
from __future__ import annotations

import re

SCHEMA = 3
LEAD_SECONDS = 30 * 60        # shortest notice before a published change shows
CLOCK_IGNORE_MS = 2_000       # smaller clock differences are network noise
CLOCK_MAX_ROUND_TRIP_MS = 10_000
MAX_INT = 2**53 - 1           # largest integer every JSON reader keeps exact

_ID = re.compile(r"[a-z0-9_-]{1,64}")
_PHOTO_ID = re.compile(r"[0-9a-f]{64}")


# --- file formats ----------------------------------------------------------

def _int(value, low=0):
    return type(value) is int and low <= value <= MAX_INT


def _text(value):
    return isinstance(value, str) and value != ""


def _id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _list_of(value, valid):
    return isinstance(value, list) and all(isinstance(v, dict) and valid(v) for v in value)


def _unique(values):
    return len(set(values)) == len(values)


def valid_channel_file(doc) -> bool:
    return (
        isinstance(doc, dict)
        and type(doc.get("schema")) is int and doc["schema"] == SCHEMA
        and doc.get("kind") == "channel"
        and _id(doc.get("channel"))
        and _int(doc.get("version"), 1)
        and _int(doc.get("effective_at"))
        and _int(doc.get("start_at"), -MAX_INT)
        and _int(doc.get("slide_seconds"), 1)
        and _list_of(doc.get("photos"), lambda p: isinstance(p.get("id"), str)
                     and _PHOTO_ID.fullmatch(p["id"]) is not None and _int(p.get("bytes"), 1))
        and doc["photos"] != []
        and _unique([p["id"] for p in doc["photos"]])
    )


def _valid_listed_channel(entry) -> bool:
    if not (_id(entry.get("id")) and _text(entry.get("name"))
            and _list_of(entry.get("versions"),
                         lambda v: _int(v.get("version"), 1) and _int(v.get("effective_at")))):
        return False
    versions = entry["versions"]
    return all(a["version"] < b["version"] and a["effective_at"] < b["effective_at"]
               for a, b in zip(versions, versions[1:]))


def _valid_access(access) -> bool:
    return (
        isinstance(access, dict)
        and isinstance(access.get("base_url"), str)
        and re.fullmatch(r"https://[^\s?#]+/", access["base_url"]) is not None
        and isinstance(access.get("query"), str)
        and re.fullmatch(r"[^\s?#]+", access["query"]) is not None
        and _int(access.get("expires_at"))
    )


def valid_frame_file(doc) -> bool:
    if not (
        isinstance(doc, dict)
        and type(doc.get("schema")) is int and doc["schema"] == SCHEMA
        and doc.get("kind") == "frame"
        and _id(doc.get("frame"))
        and _text(doc.get("name"))
        and _int(doc.get("revision"), 1)
        and "playing" in doc
        and _list_of(doc.get("channels"), _valid_listed_channel)
        and _int(doc.get("check_in_seconds"), 60)
        and _valid_access(doc.get("access"))
    ):
        return False
    channels = [c["id"] for c in doc["channels"]]
    return _unique(channels) and (doc["playing"] is None or doc["playing"] in channels)


def _valid_change(change) -> bool:
    return (isinstance(change, dict) and _int(change.get("seq"), 1)
            and _int(change.get("base_revision"), 1) and _id(change.get("playing")))


def _valid_status(status) -> bool:
    if not isinstance(status, dict):
        return False
    on, error = status.get("on_now"), status.get("last_error")
    return (
        _text(status.get("client")) and _text(status.get("client_version"))
        and "on_now" in status and "last_error" in status
        and (on is None or (isinstance(on, dict) and _id(on.get("channel"))
                            and _int(on.get("version"), 1)))
        and (error is None or (isinstance(error, dict) and _int(error.get("at"))
                               and _text(error.get("message"))))
        and all(_int(status.get(k)) for k in ("photos_stored", "photos_missing", "free_bytes"))
        and _int(status.get("clock_offset_ms"), -MAX_INT)
    )


def valid_check_in(doc) -> bool:
    return (
        isinstance(doc, dict)
        and type(doc.get("schema")) is int and doc["schema"] == SCHEMA
        and "revision" in doc and (doc["revision"] is None or _int(doc["revision"], 1))
        and "change" in doc and (doc["change"] is None or _valid_change(doc["change"]))
        and _valid_status(doc.get("status"))
    )


def valid_response(doc) -> bool:
    return (
        isinstance(doc, dict)
        and type(doc.get("schema")) is int and doc["schema"] == SCHEMA
        and _int(doc.get("server_time_ms"))
        and _int(doc.get("handled_seq"))
        and valid_frame_file(doc.get("frame"))
    )


# --- timing ----------------------------------------------------------------

def slide_at(start_at: int, slide_seconds: int, count: int, now: int) -> dict:
    """Which slide is due, and when the next one starts."""
    steps = (now - start_at) // slide_seconds  # rounds down, also below zero
    return {"index": steps % count,
            "next_change_at": start_at + (steps + 1) * slide_seconds}


def _current(versions: list, now: int):
    """The highest version in effect; the lowest one if none is yet."""
    if not versions:
        return None
    ordered = sorted(versions, key=lambda v: v["version"])
    started = [v for v in ordered if v["effective_at"] <= now]
    return started[-1] if started else ordered[0]


def _files_of(files: list, channel) -> list:
    return [f for f in files if f["channel"] == channel]


def _wanted(frame: dict, pending):
    return pending["playing"] if pending else frame["playing"]


def _shown_photo(photos: list, index: int, stored):
    """The due photo, or a stand-in from the far side of the channel."""
    count = len(photos)
    for i in [index] + [(index + count // 2 + k) % count for k in range(count)]:
        if photos[i]["id"] in stored:
            return photos[i]["id"]
    return None


def on_now(frame: dict, pending, last_channel, files: list, stored, now: int):
    """What the screen shows, or None when nothing can be shown."""
    order = [_wanted(frame, pending), last_channel] + [c["id"] for c in frame["channels"]]
    for channel in order:
        held = _files_of(files, channel)
        playable = [f for f in held if any(p["id"] in stored for p in f["photos"])]
        file = _current(playable, now)
        if file is None:
            continue
        slide = slide_at(file["start_at"], file["slide_seconds"], len(file["photos"]), now)
        later = [f["effective_at"] for f in held
                 if f["version"] > file["version"] and f["effective_at"] > now]
        return {
            "channel": channel,
            "version": file["version"],
            "index": slide["index"],
            "due": file["photos"][slide["index"]]["id"],
            "photo": _shown_photo(file["photos"], slide["index"], stored),
            "next_change_at": min([slide["next_change_at"]] + later),
        }
    return None


# --- downloads -------------------------------------------------------------

def _still_to_show(live: list, now: int) -> list:
    """Photos that will be shown from now on, soonest first."""
    photos, begin = {}, now
    for file, following in zip(live, live[1:] + [None]):
        count, seconds = len(file["photos"]), file["slide_seconds"]
        first = (begin - file["start_at"]) // seconds
        slots = count
        if following is not None:
            last = (following["effective_at"] - 1 - file["start_at"]) // seconds
            slots = min(count, last - first + 1)
        for k in range(slots):
            photo = file["photos"][(first + k) % count]
            photos.setdefault(photo["id"], photo["bytes"])
        if following is not None:
            begin = max(begin, following["effective_at"])
    return list(photos.items())


def plan(frame: dict, pending, last_channel, files: list, stored: dict,
         capacity_bytes: int, now: int) -> dict:
    """What to fetch and delete. `stored` maps photo id to size."""
    wanted = _wanted(frame, pending)
    if wanted not in [c["id"] for c in frame["channels"]]:
        wanted = frame["playing"]  # the dashboard has just removed the choice
    channels = sorted(frame["channels"], key=lambda c: c["id"] != wanted)
    held = {(f["channel"], f["version"]) for f in files}
    listed = [(c["id"], v["version"]) for c in channels for v in c["versions"]]
    missing_files = [[c, v] for c, v in listed if (c, v) not in held]
    showing = on_now(frame, pending, last_channel, files, stored, now)

    # Groups of (photo, size, may be downloaded), most important first.
    groups = []
    for channel in channels:
        have = sorted((f for f in _files_of(files, channel["id"])
                       if (f["channel"], f["version"]) in listed), key=lambda f: f["version"])
        if not have:
            continue
        current = _current(have, now)
        live = [f for f in have if f["version"] >= current["version"]]
        to_show = [(i, size, True) for i, size in _still_to_show(live, now)]
        rest = [(p["id"], p["bytes"], False) for f in live for p in f["photos"]]
        if channel["id"] == wanted and showing and (
                showing["channel"], showing["version"]) != (wanted, current["version"]):
            # Changing over: one new photo, then whatever keeps the old show up.
            old = next(f for f in files if (f["channel"], f["version"])
                       == (showing["channel"], showing["version"]))
            groups += [to_show[:1], [(p["id"], p["bytes"], False) for p in old["photos"]]]
        groups += [to_show, rest]
    if showing:  # covers a wanted channel whose file has not arrived
        old = next(f for f in files if (f["channel"], f["version"])
                   == (showing["channel"], showing["version"]))
        groups.append([(p["id"], p["bytes"], False) for p in old["photos"]])

    # With a file missing we cannot tell which photos it uses, so delete nothing.
    keep = dict(stored) if missing_files else {}
    used, download, full = sum(keep.values()), {}, False  # dict: ordered, quick lookups
    for group in groups:
        for photo, _, _ in group:
            if photo in stored and photo not in keep and used + stored[photo] <= capacity_bytes:
                keep[photo] = stored[photo]
                used += stored[photo]
        for photo, size, fetch in group:
            if full or not fetch or photo in stored or photo in download:
                continue
            if used + size > capacity_bytes:
                full = True
                continue
            download[photo] = size
            used += size

    forget = []
    if not missing_files:
        on_screen = (showing["channel"], showing["version"]) if showing else None
        forget = sorted([c, v] for c, v in held if (c, v) not in listed and (c, v) != on_screen)
    return {"files": missing_files, "download": list(download),
            "delete": sorted(set(stored) - set(keep)), "forget": forget}


# --- publishing (server) ---------------------------------------------------

def publish(versions: list, photos: list, slide_seconds: int, restart: bool,
            published_at: int) -> dict:
    """Timing for a new channel version. `versions` are the earlier ones."""
    if not versions:
        return {"version": 1, "effective_at": published_at, "start_at": published_at}
    number = max(v["version"] for v in versions) + 1
    earliest = published_at + LEAD_SECONDS
    base = _current(versions, earliest)
    passed = (earliest - base["start_at"] + base["slide_seconds"] - 1) // base["slide_seconds"]
    effective_at = base["start_at"] + passed * base["slide_seconds"]
    place = 0
    if not restart:
        base = _current(versions, effective_at)
        old = [p["id"] for p in base["photos"]]
        new = {p["id"]: i for i, p in enumerate(photos)}
        due = slide_at(base["start_at"], base["slide_seconds"], len(old), effective_at)["index"]
        place = next((new[i] for i in old[due:] + old[:due] if i in new), 0)
    return {"version": number, "effective_at": effective_at,
            "start_at": effective_at - place * slide_seconds}


def live_versions(versions: list, now: int) -> list:
    """The versions a frame file lists: the current one and any still to come."""
    current = _current(versions, now)
    if current is None:
        return []
    live = sorted((v for v in versions if v["version"] >= current["version"]),
                  key=lambda v: v["version"])
    return [{"version": a["version"], "effective_at": a["effective_at"]}
            for a, b in zip(live, live[1:] + [None])
            if b is None or b["effective_at"] > a["effective_at"]]


# --- changes made on the frame ---------------------------------------------

def decide_change(record: dict, change) -> dict:
    """Server side: the frame's record after a check-in carrying `change`."""
    record = dict(record)
    if change is None or change["seq"] <= record["handled_seq"]:
        return record
    record["handled_seq"] = change["seq"]
    if (change["base_revision"] < record["dashboard_revision"]
            or change["playing"] not in record["channels"]
            or change["playing"] == record["playing"]):
        return record
    return {**record, "playing": change["playing"], "revision": record["revision"] + 1}


def choose_channel(state: dict, channel: str) -> dict:
    """Frame side: someone confirmed a switch to `channel` on the setup screen."""
    frame, pending = state["frame"], state["pending"]
    if channel not in [c["id"] for c in frame["channels"]] or channel == _wanted(frame, pending):
        return state
    seq = state["last_seq"] + 1
    return {**state, "last_seq": seq,
            "pending": {"seq": seq, "base_revision": frame["revision"], "playing": channel}}


def take_response(state: dict, response) -> dict:
    """Frame side: the saved state after a check-in answer."""
    if not valid_response(response) or (
            state["frame"] is not None and response["frame"]["frame"] != state["frame"]["frame"]):
        return state
    pending = state["pending"]
    if pending and pending["seq"] <= response["handled_seq"]:
        pending = None
    return {"frame": response["frame"], "pending": pending,
            "last_seq": max(state["last_seq"], response["handled_seq"])}


def clock_offset(sent_ms: int, received_ms: int, server_ms: int):
    """Milliseconds to add to the frame's clock; None means keep the last value."""
    if not 0 <= received_ms - sent_ms <= CLOCK_MAX_ROUND_TRIP_MS:
        return None
    offset = server_ms - (sent_ms + received_ms) // 2
    return 0 if abs(offset) <= CLOCK_IGNORE_MS else offset
