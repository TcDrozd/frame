# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

V2 monorepo for the Shared Photo Frame ecosystem. Everything exists to produce and consume one artifact: `manifest.json` in the photo S3 bucket, which the display clients poll. The manifest is the contract between publisher and clients — see `apps/client/README.md`.

**Manifest schema:** the live publisher emits **`schema: 2`** (verified 2026-08-11), where each photo is `{id, key, url, name, bytes, etag}` — `id` is the basename, `key` the full S3 key. Schema 1 (`photos: [{id, url}]`) is the older shape; consumers must keep reading it. **Cache/identify photos by `key || id`, never `id` alone** — basenames can collide across folders, which is exactly why `key` was added (`apps/client` `normalizeManifest()` does this; `apps/pi-zero-client` does it in `frame_cache.local_name()`).

**The one publisher — `apps/frame-dash` (serverless):** AWS SAM stack (see `apps/frame-dash/README.md` for the full architecture). Vanilla-JS SPA on S3+CloudFront → Cognito Hosted UI → API Gateway (JWT authorizer) → API Lambda (`src/api`) with playlists in DynamoDB (ordered key list = playback order). Publishing renders a playlist to the manifest with presigned URLs; a scheduled Lambda (`src/scheduled`) refreshes the URLs while reusing the frozen `resolved_start_epoch` so frames keep lockstep playback — only an explicit publish restarts the show. With `AutoPublishMode=window` that Lambda also auto-publishes a daily-rotating window of photos (`src/shared/auto_select.py`) whenever no curated playlist is active. Shared logic lives in `src/shared` (both Lambdas import it). The photo bucket pre-exists and is not managed by the stack.

**Uploads/metadata — `apps/portal`** (FastAPI + Jinja2/HTMX, SQLite via SQLAlchemy/Alembic): issues pre-signed S3 POSTs so browsers upload directly to S3, records photo metadata in SQLite, manages pins/bumps/hides. Its publish path was removed (publishing is frame-dash's job); the portal is slated for retirement once frame-dash gains an upload view.

**Consumer:** **`apps/client`** (static `index.html` + `app.js`, no build/deps) — **frozen/production** kiosk slideshow. Fetch manifest → cache locally → play offline-first. Intentionally dumb; changes here are rare.

**Second consumer — `apps/pi-zero-client`:** the native client actually deployed on the Pi Zero W `frame-zero`. Python + Pillow writing straight to `/dev/fb0`, no browser or GUI stack: `viewer.py` (always-running slideshow, reads only the local manifest) plus `frame_sync.py` (oneshot syncer on a systemd timer). Obeys the same ordered `photos[]` and sync clock as `apps/client`, and keeps playing from its local cache when offline. Recovered from the live device on 2026-08-11 — the source is now in the repo, and `provision.sh` there sets up a freshly flashed Pi from your Mac. See its README, especially the sync-timer failure mode that silently froze photos for six months.

**Consumer host — `apps/pi-client`:** Raspberry Pi appliance that displays `apps/client` in a browser (X + Openbox + fullscreen Chromium on boot, systemd units, token-auth Flask webhook writing `/var/lib/kiosk/url.txt`, watched by a `.path` unit that restarts the browser). It runs the client unmodified and knows nothing about manifests — a *host*, not a client. **Not what runs on `frame-zero`** (that is `apps/pi-zero-client`); the browser stack was too heavy for a Pi Zero, so this is kept for provenance and stronger hardware — never install it over the live Pi Zero. Vendored from the separate private repo `TcDrozd/pi-dash` @ `00c69ad`; four upstream bugs were fixed on the way in and `install.sh` has not been re-run on hardware (see its README). Vendored as plain files, not a submodule.

**Next generation — `contract/v3`:** the file formats, check-in and rules for v3 (channels), with shared JSON test cases that every v3 server and client must pass. Nothing in production uses it yet. Change a rule by changing its case first; `tests/test_contract_v3.*` run the cases.

`legacy/` is archived v1 source — reference only, never deploy from it. Vendored as plain files (`legacy/v1/shared-photo-frame` was a broken gitlink until 2026-08-10; see `legacy/README.md` — never `git add` a directory containing a `.git/`). Note the naming trap: the commit under `legacy/v1/` is tagged `client-v2.0.0` upstream. `tools/publish_manifest.py` is the retired v1 publisher CLI (its `--inject-placement random` path has a known `NameError`). It is an **unconditional writer**: once the fenced publisher is live it must not be run — it bypasses publication fencing and can overwrite a newer show. The v1 `apps/publisher-api` was deleted (it exposed an unauthenticated publish endpoint); see git history.

## Commands

### Portal (run from `apps/portal/`)
```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                                  # edit bucket/region/secrets

python scripts/portalctl.py db init                   # ensure alembic versions dir
python scripts/portalctl.py db upgrade                # alembic upgrade head
python scripts/portalctl.py db revision -m "msg"      # autogenerate migration
python scripts/portalctl.py seed-admin --username admin --password '...'

uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Docker alternative: `docker compose up` (maps host 8002 → container 8000). Dev DB is `./data/portal.db` (gitignored).

### frame-dash (run from repo root; deploys are gated)
```bash
# Isolated staging only after prerequisites in docs/milestone-a-staging.md:
FRAME_ENV=staging bash apps/frame-dash/scripts/deploy_stack.sh --apply
# Production: separate approval, live-state snapshot and change-set review required.
FRAME_ENV=prod FRAME_PRODUCTION_INTENT=frame-dash bash apps/frame-dash/scripts/deploy_stack.sh --apply
FRAME_ENV=prod FRAME_PRODUCTION_INTENT=frame-dash bash apps/frame-dash/scripts/deploy_web.sh --apply
```
Never use bare `sam deploy` or `sam sync` to bypass the gates. Never repoint the production stack at `manifest.dev.json` as a test: it shares production's table and schedule and stops live refreshes. Use the isolated staging stack or non-mutating `dry_run` preview. Generate staging web config in a scratch tree as described in the staging runbook.

### Pi Zero client (`frame-zero`, reached with `ssh pi`)
```bash
systemctl list-timers frame-sync.timer   # NEXT must not be "-" (see app README)
cat /opt/frame/.sync_state.json          # last_sync should be recent
journalctl -u frame-sync.service -n 20   # "Sync done" / "Manifest unchanged (304)"
sudo systemctl start frame-sync.service  # force a sync now
```
Set up or update it with `apps/pi-zero-client/provision.sh user@host` (needs the owner's go-ahead: it reboots the frame), not `tools/deploy/`. It installs to `/opt/frame`, owned by the service user. Remote access needs the home network or a subnet router advertising the device's VLAN; Tailscale is not installed on it.

### Tests (repo root; offline, no live AWS)
Use Python 3.12 with `boto3`, `Pillow`, and `apps/frame-dash/src/requirements.txt`; Node 24 LTS. The safety runner blocks non-loopback sockets and rejects zero or skipped tests.
```bash
python3 tools/safety/run_unittests.py tests
python3 tools/safety/run_unittests.py apps/frame-dash/tests
python3 tools/safety/run_unittests.py tools/safety/tests
npm ci --ignore-scripts --prefix apps/frame-dash && npm run test:web --prefix apps/frame-dash
node --test tests/test_browser_cache.js
python3 tests/browser-native/run.py  # requires Playwright and Chromium
```
See `docs/milestone-a-ci.md` for the five credential-free CI jobs.

## Deployment model (matters when editing paths/scripts)

### Server apps (portal, client)
- Source of truth is this repo (checked out as `~/frame` on the server); runtime is `/opt/frame`.
- `tools/deploy/deploy_*.sh` rsync `apps/<app>` → `/opt/frame/apps/<app>` with `--delete`, excluding `.env`, `data/`, venvs. They require `FRAME_PRODUCTION_INTENT=frame-runtime` and `--apply`.
- **Key rule:** deploy may freely replace `/opt/frame/apps/*` but must never touch `/opt/frame/var/*` (prod DB, selections, uploads) or `/opt/frame/venv/*`.
- Prod paths: portal DB at `/opt/frame/var/portal/portal.db`.

### frame-dash (AWS, account 084683516815)
- `samconfig.toml` pins `profile = "frame-dash-deploy"`, a least-privilege IAM user (policy versioned at `deploy-policy.json`) that can only manage `frame-dash-*` resources. Admin operations (policy updates, Cognito user creation) use the `sunflower-dev` profile. Region is `us-east-1`.
- **Key rule: the live manifest address is a secret and this repo is public.** Anyone who has it can see the photos. The key (`m/<random>/manifest.json`) lives only on the stack, in `~/.frame-manifest/` on Trevor's Mac and on each frame. Never write it in code, docs, commits, PRs or logs. The old `manifest.json` address is closed.
- `[default]`/`[prod]` set no stack parameters; `frame-dash` is production. `[staging]` targets the separate `frame-dash-staging` stack. Deploy only through the gated wrappers and `docs/milestone-a-staging.md`, never by switching the production manifest key.
- **Milestone A cutover is not done.** The fenced publisher requires draining legacy/unconditional writers, resolving `LegacyManifestKey`, an approved first-publish bootstrap plan, and retaining `.publications/*` objects and receipts. See `apps/frame-dash/src/SAFETY.md`.
- **The repo is not the source of truth for stack parameters.** samconfig pins only the profile and region; `ManifestKey`, `PhotoUrlMode`, `AutoPublishMode`, `AutoWindowSize`, `ScheduleExpression`, `CloudFrontPublicKeyPem` and `LegacyManifestKey` are whatever the last deploy left, since `sam deploy` carries unspecified parameters forward from the existing stack. Read the live values before assuming: `aws cloudformation describe-stacks --stack-name frame-dash --query 'Stacks[0].Parameters'`.
- Bucket policy allows public `s3:GetObject` on the secret manifest key only; photos stay private behind presigned URLs.

## Conventions

- No secrets in the repo: `.env` files are gitignored and excluded from deploy; AWS credentials come from standard SDK resolution (env/`~/.aws`/IAM role), never code.
- No SQLite DBs in the repo — prod state lives under `/opt/frame/var/`.
- Portal UI/API links use **named routes** (`request.url_for(...)` / `name=` on route decorators), not hardcoded paths.
- Portal auth uses argon2 via passlib (`app/auth.py`); sessions are signed with `itsdangerous`.
- frame-dash SPA is deliberately buildless vanilla JS (like the client) — no frameworks or bundlers.
