"use strict";
// A second, independent reading of contract/v3/README.md. It exists to prove
// the shared cases do not depend on Python. It is not shipped to any frame.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const CASES = path.join(__dirname, "..", "contract", "v3", "cases");

// ---- formats
const int = (v, low = 0) => Number.isSafeInteger(v) && v >= low;
const text = (v) => typeof v === "string" && v !== "";
const id = (v) => typeof v === "string" && /^[a-z0-9_-]{1,64}$/.test(v);
const obj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const list = (v, ok) => Array.isArray(v) && v.every((x) => obj(x) && ok(x));
const unique = (v) => new Set(v).size === v.length;

function valid_channel_file({ doc }) {
  return obj(doc) && doc.schema === 3 && doc.kind === "channel" && id(doc.channel)
    && int(doc.version, 1) && int(doc.effective_at) && int(doc.start_at, -Number.MAX_SAFE_INTEGER)
    && int(doc.slide_seconds, 1)
    && list(doc.photos, (p) => typeof p.id === "string" && /^[0-9a-f]{64}$/.test(p.id) && int(p.bytes, 1))
    && doc.photos.length > 0 && unique(doc.photos.map((p) => p.id));
}

function valid_frame_file({ doc }) {
  if (!(obj(doc) && doc.schema === 3 && doc.kind === "frame" && id(doc.frame) && text(doc.name)
    && int(doc.revision, 1) && int(doc.check_in_seconds, 60)
    && list(doc.channels, (c) => id(c.id) && text(c.name)
      && list(c.versions, (v) => int(v.version, 1) && int(v.effective_at))
      && c.versions.every((v, i, all) => i === 0
        || (all[i - 1].version < v.version && all[i - 1].effective_at < v.effective_at)))
    && obj(doc.access) && typeof doc.access.base_url === "string"
    && /^https:\/\/[^\s?#]+\/$/.test(doc.access.base_url)
    && typeof doc.access.query === "string" && /^[^\s?#]+$/.test(doc.access.query)
    && int(doc.access.expires_at))) return false;
  const channels = doc.channels.map((c) => c.id);
  return unique(channels) && (doc.playing === null || channels.includes(doc.playing));
}

function valid_check_in({ doc }) {
  if (!(obj(doc) && doc.schema === 3 && (doc.revision === null || int(doc.revision, 1)))) return false;
  const { change, status } = doc;
  if (change !== null && !(obj(change) && int(change.seq, 1) && int(change.base_revision, 1) && id(change.playing))) return false;
  return obj(status) && text(status.client) && text(status.client_version)
    && (status.on_now === null || (obj(status.on_now) && id(status.on_now.channel) && int(status.on_now.version, 1)))
    && (status.last_error === null || (obj(status.last_error) && int(status.last_error.at) && text(status.last_error.message)))
    && int(status.photos_stored) && int(status.photos_missing) && int(status.free_bytes)
    && int(status.clock_offset_ms, -Number.MAX_SAFE_INTEGER);
}

const valid_response = ({ doc }) => obj(doc) && doc.schema === 3 && int(doc.server_time_ms)
  && int(doc.handled_seq) && valid_frame_file({ doc: doc.frame });

// ---- timing
const mod = (a, n) => ((a % n) + n) % n;
const step = (f, t) => Math.floor((t - f.start_at) / f.slide_seconds);

function slide_at({ start_at, slide_seconds, count, now }) {
  const s = Math.floor((now - start_at) / slide_seconds);
  return { index: mod(s, count), next_change_at: start_at + (s + 1) * slide_seconds };
}

function inEffect(versions, now) {
  let best = null;
  for (const v of versions) if (v.effective_at <= now && (!best || v.version > best.version)) best = v;
  if (best) return best;
  for (const v of versions) if (!best || v.version < best.version) best = v;
  return best;
}

function on_now({ frame, pending, last_channel, files, stored, now }) {
  const wanted = pending ? pending.playing : frame.playing;
  for (const channel of [wanted, last_channel, ...frame.channels.map((c) => c.id)]) {
    const held = files.filter((f) => f.channel === channel);
    const file = inEffect(held.filter((f) => f.photos.some((p) => stored.includes(p.id))), now);
    if (!file) continue;
    const n = file.photos.length;
    const index = mod(step(file, now), n);
    let show = index;
    for (let k = 0; !stored.includes(file.photos[show].id); k++) show = (index + Math.floor(n / 2) + k) % n;
    let next = file.start_at + (step(file, now) + 1) * file.slide_seconds;
    for (const f of held) if (f.version > file.version && f.effective_at > now) next = Math.min(next, f.effective_at);
    return { channel, version: file.version, index, due: file.photos[index].id, photo: file.photos[show].id, next_change_at: next };
  }
  return null;
}

// ---- downloads
function plan(input) {
  const { frame, pending, files, stored, capacity_bytes, now } = input;
  const ids = frame.channels.map((c) => c.id);
  const wanted = pending && ids.includes(pending.playing) ? pending.playing : frame.playing;
  const channels = [...frame.channels.filter((c) => c.id === wanted), ...frame.channels.filter((c) => c.id !== wanted)];
  const find = (c, v) => files.find((f) => f.channel === c && f.version === v);
  const listed = channels.flatMap((c) => c.versions.map((v) => [c.id, v.version]));
  const missing = listed.filter(([c, v]) => !find(c, v));
  const showing = on_now({ ...input, stored: Object.keys(stored) });
  const old = showing ? find(showing.channel, showing.version).photos : [];

  const groups = []; // { want: fetch and keep, hold: keep if stored }
  for (const { id: channel } of channels) {
    const have = listed.filter(([c, v]) => c === channel && find(c, v)).map(([c, v]) => find(c, v));
    if (!have.length) continue;
    const current = inEffect(have, now);
    const live = have.filter((f) => f.version >= current.version).sort((a, b) => a.version - b.version);
    const ahead = [];
    live.forEach((f, i) => {
      let t = i === 0 ? now : Math.max(now, f.effective_at);
      const end = i + 1 < live.length ? live[i + 1].effective_at : Infinity;
      for (let k = 0; k < f.photos.length && t < end; k++) {
        ahead.push(f.photos[mod(step(f, t), f.photos.length)]);
        t = f.start_at + (step(f, t) + 1) * f.slide_seconds;
      }
    });
    if (channel === wanted && showing && !(showing.channel === wanted && showing.version === current.version)) {
      groups.push({ want: ahead.slice(0, 1) }, { hold: old });
    }
    groups.push({ want: ahead }, { hold: live.flatMap((f) => f.photos) });
  }
  groups.push({ hold: old });

  const keep = new Set(missing.length ? Object.keys(stored) : []);
  let used = [...keep].reduce((sum, p) => sum + stored[p], 0);
  const download = [];
  let full = false;
  for (const { want = [], hold = [] } of groups) {
    for (const p of [...want, ...hold]) {
      if (p.id in stored && !keep.has(p.id) && used + stored[p.id] <= capacity_bytes) {
        keep.add(p.id);
        used += stored[p.id];
      }
    }
    for (const p of want) {
      if (full || p.id in stored || download.includes(p.id)) continue;
      if (used + p.bytes > capacity_bytes) { full = true; continue; }
      download.push(p.id);
      used += p.bytes;
    }
  }
  const forget = missing.length ? [] : files
    .filter((f) => !listed.some(([c, v]) => c === f.channel && v === f.version)
      && !(showing && showing.channel === f.channel && showing.version === f.version))
    .map((f) => [f.channel, f.version]).sort();
  return { files: missing, download, delete: Object.keys(stored).filter((p) => !keep.has(p)).sort(), forget };
}

// ---- publishing
function publish({ versions, photos, slide_seconds, restart, published_at }) {
  if (!versions.length) return { version: 1, effective_at: published_at, start_at: published_at };
  const before = inEffect(versions, published_at + 1800);
  let effective_at = before.start_at + step(before, published_at + 1800) * before.slide_seconds;
  if (effective_at < published_at + 1800) effective_at += before.slide_seconds;
  let place = 0;
  if (!restart) {
    const base = inEffect(versions, effective_at);
    const n = base.photos.length;
    for (let k = 0; k < n; k++) {
      const due = base.photos[mod(step(base, effective_at) + k, n)].id;
      const at = photos.findIndex((p) => p.id === due);
      if (at >= 0) { place = at; break; }
    }
  }
  return { version: Math.max(...versions.map((v) => v.version)) + 1, effective_at, start_at: effective_at - place * slide_seconds };
}

function live_versions({ versions, now }) {
  const current = inEffect(versions, now);
  return versions
    .filter((v) => v.version >= current.version
      && !versions.some((w) => w.version > v.version && w.effective_at <= v.effective_at))
    .sort((a, b) => a.version - b.version)
    .map(({ version, effective_at }) => ({ version, effective_at }));
}

// ---- changes made on the frame
function decide_change({ record, change }) {
  if (!change || change.seq <= record.handled_seq) return record;
  const handled = { ...record, handled_seq: change.seq };
  const allowed = change.base_revision >= record.dashboard_revision && record.channels.includes(change.playing);
  if (!allowed || change.playing === record.playing) return handled;
  return { ...handled, playing: change.playing, revision: record.revision + 1 };
}

function choose_channel({ state, channel }) {
  const { frame, pending, last_seq } = state;
  if (!frame.channels.some((c) => c.id === channel)) return state;
  if (channel === (pending ? pending.playing : frame.playing)) return state;
  return { ...state, last_seq: last_seq + 1,
    pending: { seq: last_seq + 1, base_revision: frame.revision, playing: channel } };
}

function take_response({ state, response }) {
  if (!valid_response({ doc: response }) || (state.frame && state.frame.frame !== response.frame.frame)) return state;
  const done = state.pending && state.pending.seq <= response.handled_seq;
  return { frame: response.frame, pending: done ? null : state.pending,
    last_seq: Math.max(state.last_seq, response.handled_seq) };
}

function clock_offset({ sent_ms, received_ms, server_ms }) {
  const trip = received_ms - sent_ms;
  if (trip < 0 || trip > 10000) return null;
  const offset = server_ms - Math.floor((sent_ms + received_ms) / 2);
  return Math.abs(offset) <= 2000 ? 0 : offset;
}

const calls = { valid_channel_file, valid_frame_file, valid_check_in, valid_response, slide_at, on_now, plan,
  publish, live_versions, decide_change, choose_channel, take_response, clock_offset };

for (const name of fs.readdirSync(CASES).filter((f) => f.endsWith(".json")).sort()) {
  for (const c of JSON.parse(fs.readFileSync(path.join(CASES, name), "utf8"))) {
    test(`${name}: ${c.name}`, () => assert.deepEqual(calls[c.call](c.input), c.expect));
  }
}
