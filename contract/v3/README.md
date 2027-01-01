# Frame v3 contract

What the server, the Pi client and the Android app agree on: two files, one call,
and the rules for timing, downloads and changes. Nothing uses it in production yet.

- This page is the specification.
- [`cases/`](cases) holds the shared tests as plain JSON, for any language.
- [`frame_contract.py`](frame_contract.py) is the reference implementation: standard
  library only, no clock, disk or network. The server and the Pi client can use it as is.

## General rules

- JSON in UTF-8. Times are whole seconds since 1970 UTC, except names ending in `_ms`.
- Every number is a whole number below 2^53. Writers never send `60.0` or `"60"`.
- Readers ignore fields they do not know. Adding a field does not change `schema`.
- A file that fails validation is discarded whole. The frame keeps what it had.
- Frame and channel ids match `[a-z0-9_-]{1,64}`, so they are safe as file names.
- A photo id is the SHA-256 of the display copy's bytes, in lower-case hex.

## Frame file

One per frame. The server builds it for each check-in.

```json
{
  "schema": 3,
  "kind": "frame",
  "frame": "kitchen",
  "name": "Kitchen",
  "revision": 12,
  "playing": "family",
  "channels": [
    {
      "id": "family",
      "name": "Family",
      "versions": [
        {"version": 7, "effective_at": 1798000000},
        {"version": 8, "effective_at": 1798002760}
      ]
    },
    {
      "id": "travel",
      "name": "Travel",
      "versions": [
        {"version": 3, "effective_at": 1797000000}
      ]
    }
  ],
  "check_in_seconds": 900,
  "access": {
    "base_url": "https://photos.example.com/",
    "query": "Policy=p&Signature=s&Key-Pair-Id=k",
    "expires_at": 1798604800
  }
}
```

| Field | Meaning |
| --- | --- |
| `frame`, `name` | The frame's id and its name on the dashboard |
| `revision` | Goes up by one whenever the channel list or `playing` changes, or someone edits the frame on the dashboard. Renewed access and new channel versions do **not** change it |
| `playing` | The channel to play. Always one of `channels`, or `null` before one is chosen |
| `channels` | The channels this frame stores and can switch between, in download order. Set on the dashboard only |
| `versions` | The version in effect and any still to come, oldest first. Empty if nothing is published |
| `check_in_seconds` | Time between check-ins, at least 60 |
| `access` | How to fetch files, until `expires_at`. Treat `query` as a secret: never log it |

Two addresses are built from `access`:

- Channel file: `base_url` + `channels/<channel>/<version>.json` + `?` + `query`
- Photo: `base_url` + `photos/<photo id>.jpg` + `?` + `query`

One signature can cover every file because CloudFront custom policies accept a wildcard
([AWS documentation](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-creating-signed-url-custom-policy.html)).

## Channel file

One per published version, and never changed afterwards. Going back to an old playlist is a new version.

```json
{
  "schema": 3,
  "kind": "channel",
  "channel": "family",
  "version": 7,
  "effective_at": 1798000000,
  "start_at": 1797990340,
  "slide_seconds": 1380,
  "photos": [
    {"id": "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1", "bytes": 612345},
    {"id": "b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2", "bytes": 587001}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `version` | Starts at 1 and goes up with each publish |
| `effective_at` | When frames start using this version. Never earlier than the version before it |
| `start_at` | The moment slide 0 is counted from. Usually before `effective_at`, because an edit keeps the show's place |
| `slide_seconds` | Seconds per slide, at least 1 |
| `photos` | In playing order, at least one, none repeated. `bytes` is the size of the display copy |

A downloaded photo counts as stored only after its size and SHA-256 match. Write it to a
temporary name and rename it. A stored photo that cannot be drawn counts as missing.

## Check-in

`POST /v3/check-in` with `Authorization: Bearer <the frame's token>`. The token says which
frame it is, so the body does not. Setting up a frame and getting its token is phase 3.

```json
{
  "schema": 3,
  "revision": 12,
  "change": {
    "seq": 4,
    "base_revision": 12,
    "playing": "travel"
  },
  "status": {
    "client": "pi",
    "client_version": "3.0.0",
    "on_now": {
      "channel": "family",
      "version": 7
    },
    "photos_stored": 180,
    "photos_missing": 20,
    "free_bytes": 9000000000,
    "clock_offset_ms": 0,
    "last_error": {
      "at": 1797999000,
      "message": "photo download timed out"
    }
  }
}
```

| Field | Meaning |
| --- | --- |
| `revision` | The revision of the frame file it holds, or `null` if none |
| `change` | A switch made on the frame and not yet answered, or `null` |
| `status` | For the dashboard. `on_now` is the channel really on the screen, which the dashboard shows as of the last check-in. `on_now` and `last_error` may be `null` |

The answer:

```json
{
  "schema": 3,
  "server_time_ms": 1798000123456,
  "handled_seq": 4,
  "frame": {
    "schema": 3,
    "kind": "frame",
    "frame": "kitchen",
    "name": "Kitchen",
    "revision": 12,
    "playing": "family",
    "channels": [
      {
        "id": "family",
        "name": "Family",
        "versions": [
          {"version": 7, "effective_at": 1798000000},
          {"version": 8, "effective_at": 1798002760}
        ]
      },
      {
        "id": "travel",
        "name": "Travel",
        "versions": [
          {"version": 3, "effective_at": 1797000000}
        ]
      }
    ],
    "check_in_seconds": 900,
    "access": {
      "base_url": "https://photos.example.com/",
      "query": "Policy=p&Signature=s&Key-Pair-Id=k",
      "expires_at": 1798604800
    }
  }
}
```

`handled_seq` is the highest change number the server has decided on, or 0.

| Answer | The frame |
| --- | --- |
| 200 and valid | Saves the frame file, then fetches what it lacks |
| 401 | Keeps playing what it stores, and shows on its setup screen that it was removed |
| Anything else, or none | Keeps playing, and tries again later |

No answer ever stops the show or erases photos. A frame makes one check-in at a time and
ignores an answer to a call it has given up on. If a photo is refused, it checks in once for
new access before trying again.

## Timing

`slide_at`: the slide due is `floor((now - start_at) / slide_seconds) mod count`. Round **down**
and keep the result positive, also when `now` is before `start_at`. In Kotlin that is
`Math.floorDiv` and `Math.floorMod`. Whole seconds are enough, because every slide starts on one.

`on_now` decides what is on the screen:

1. Try the wanted channel, then the one shown last, then each stored channel in order.
   The wanted channel is the one in an unanswered change, or else `playing`.
2. In that channel, look only at held versions with at least one stored photo. Use the highest
   version whose `effective_at` has passed. If none has, the clock is probably behind, so use the lowest.
3. If the due photo is missing, start half the channel further on and take the first stored
   photo from there, wrapping round.
4. Look again at `next_change_at`, and also whenever a photo, file or setting arrives.

So a switch happens at once when the channel is stored. Otherwise the old channel stays up
until the first new photo arrives. A frame saves which channel it showed last.

`clock_offset`: the server's time minus the middle of the call. Differences up to 2 seconds
are ignored, and a call longer than 10 seconds proves nothing. Measure against the frame's
own clock, before any correction. After a reboot, reuse a saved offset only on a device with a battery-backed clock.

## Downloads

`plan` gives the channel files to fetch, the photos to fetch in order, and what to delete.

1. Channel files come first.
2. Then photos of the wanted channel, starting at the slide due now and following the show
   forwards, including into a version still to come. Slides that will never show are skipped.
3. Then the other stored channels, in the same way.
4. During a switch, the first new photo comes before everything, and the old channel's photos are
   kept until it arrives.
5. A photo is deleted when no held version that is current or still to come uses it. While a
   listed channel file is missing, nothing is deleted.
6. `capacity_bytes` is the room for photos: free space plus stored photos, minus a reserve.
   When it runs out, lower groups give way to higher ones. Photos already stored in the playing channel are
   never swapped for others of the same version.

Delete first, then download in order. Plan again after a check-in, a new file, a slide change or the first photo of a switch.

## Publishing

`publish` gives a new version its times:

- The first version starts at once.
- Later ones take effect at the first slide change at least 30 minutes after publishing. Two
  check-ins fit in that time, so frames that are online switch together.
- An edit keeps its place: the photo due next is still next. If that photo was removed, the one
  after it is. With nothing in common, or for a new playlist (`restart`), it starts at the first photo.
- Publishing again before the change shows replaces it.

`live_versions` gives the list for the frame file. With long slides the wait is longer: with one-day
slides, an edit can take a day to show.

## Switching channels on a frame

The dashboard sets which channels a frame has. On the frame, someone can only switch between them,
behind a confirmation screen, because a switch takes the frame out of step with the others.

- `choose_channel`: the frame numbers the switch, notes the revision it was based on, and keeps it
  until it is answered. A second switch replaces the first. It applies at once if the channel is stored.
- `decide_change`: the server ignores a number it has already handled. It refuses the switch if the
  dashboard changed the playing channel after `base_revision`, or if the channel is no longer on the
  frame's list. Other dashboard changes, such as a new name, do not block it.
- `take_response`: the frame takes the frame file as the record and drops the switch if it was
  handled. If a newer switch is still waiting, it checks in again straight away.

The server's record holds `dashboard_revision`, the revision at which the dashboard last changed the
playing channel. `handled_seq` goes back to 0 when a frame is set up again.

## The shared cases

Each file in `cases/` is a list of objects with `name`, `call`, `input` and `expect`. `call` names a
function above and `input` holds its arguments. A test runner loops over the files, makes the call and
compares the result exactly. A call name it does not know must fail, not be skipped; a client may list
the server calls it leaves out (`publish`, `live_versions`, `decide_change`, `valid_check_in`).

Cases outside `formats.json` use one-letter photo ids to stay readable.

`tests/test_contract_v3.py` runs the cases against the reference, and `tests/test_contract_v3.js` against a
separate JavaScript version. Change the rules by changing the case first.
