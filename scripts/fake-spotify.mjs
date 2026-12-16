// A stand-in for Spotify (its sign-in service and the parts of its Web API
// that Hearth uses), for tests and for looking at the music screens without a
// real account. It keeps one account, a few speakers and a small catalog in
// memory, and records every request so a test can check what Hearth sent.
//
//   import { startFakeSpotify } from "./fake-spotify.mjs";
//   const fake = await startFakeSpotify(3991);   // fake.state, fake.log, fake.close()
//
//   node scripts/fake-spotify.mjs 3991           # on its own, for `next dev`:
//     SPOTIFY_CLIENT_ID=test-client SPOTIFY_CLIENT_SECRET=test-secret
//     SPOTIFY_ACCOUNTS_URL=http://127.0.0.1:3991 SPOTIFY_API_URL=http://127.0.0.1:3991/v1
//
// Hearth only honors those two address variables outside production.

import { createServer } from "node:http";
import { pathToFileURL } from "node:url";

export const FAKE_CLIENT = { id: "test-client", secret: "test-secret" };

const cover = (seed) => [
  { url: `https://i.scdn.co/image/${seed}-640`, width: 640, height: 640 },
  { url: `https://i.scdn.co/image/${seed}-300`, width: 300, height: 300 },
  { url: `https://i.scdn.co/image/${seed}-64`, width: 64, height: 64 },
];
const track = (id, name, artist, album, explicit = false) => ({
  type: "track",
  id,
  uri: `spotify:track:${id}`,
  name,
  explicit,
  artists: [{ name: artist }],
  album: { name: album, images: cover(id) },
  external_urls: { spotify: `https://open.spotify.com/track/${id}` },
});

/** What a search answers, by kind. The words in `q` pick special cases (see `find`). */
function find(q, kind, offset) {
  const text = q.toLowerCase();
  if (text.includes("nothing")) return [];
  if (kind === "track") {
    // More by one artist (Hearth's songs after a requested song): 10 a page, two pages.
    const byArtist = text.match(/^artist:"(.+)"$/);
    if (byArtist) {
      const who = byArtist[1] === "queen" ? "Queen" : byArtist[1];
      const start = Number(offset ?? 0);
      const page = [];
      for (let i = start; i < Math.min(start + 10, 14); i++) page.push(track(`q${i}`, `${who} Song ${i}`, who, "Greatest Hits"));
      // The requested song again, and someone else's song that mentions them: neither belongs after it.
      if (start === 0) page.unshift(track("bohemian-live", "Bohemian Rhapsody", who, "Live"), track("cover1", `A ${who} Tribute`, "Cover Band", "Covers"));
      return page.slice(0, 10);
    }
    // A song marked explicit whose album shares its name: the first clean result is another song.
    if (text.includes("american idiot")) {
      return [
        track("ai1", "American Idiot", "Green Day", "American Idiot", true),
        track("ai2", "Holiday", "Green Day", "American Idiot"),
        track("ai3", "Boulevard of Broken Dreams", "Green Day", "American Idiot"),
      ];
    }
    // A clean version that only an exact-title search finds.
    if (text.includes("late clean")) {
      return text.startsWith("track:")
        ? [track("lc2", "Late Clean - Radio Edit", "Loud Band", "Singles")]
        : [track("lc1", "Late Clean", "Loud Band", "Loud", true), track("lc3", "Other Tune", "Loud Band", "Loud")];
    }
    // A title heard a little wrong: no result has that name, Spotify's first answer is the song.
    if (text.includes("misheard")) return [track("mh1", "Right Song", "Some Band", "Hits"), track("mh2", "Wrong Song", "Some Band", "Hits")];
    if (text.includes("only explicit")) return [track("x1", "Only Explicit", "Loud Band", "Loud", true)];
    if (text.includes("explicit")) {
      return [track("x2", "Explicit Song", "Loud Band", "Loud", true), track("c2", "Explicit Song (Clean)", "Loud Band", "Loud")];
    }
    if (text.includes("bohemian")) return [track("bohemian", "Bohemian Rhapsody", "Queen", "A Night at the Opera")];
    return [track("t1", q, "Some Artist", "Some Album")];
  }
  if (kind === "album") {
    return [{ type: "album", uri: "spotify:album:a1", name: q, artists: [{ name: "Some Artist" }], images: cover("a1") }];
  }
  if (kind === "artist") return [{ type: "artist", uri: "spotify:artist:r1", name: q, images: cover("r1") }];
  // A playlist the account can't see comes back as null: Hearth must step over it.
  return [null, { type: "playlist", uri: "spotify:playlist:p1", name: `${q} mix`, owner: { display_name: "A Listener" }, images: cover("p1") }];
}

function freshState() {
  return {
    account: { id: "household", display_name: "The Test Family" },
    devices: [
      { id: "dev-kitchen", name: "Kitchen", type: "Speaker", is_active: false, is_restricted: false, is_private_session: false, volume_percent: 40, supports_volume: true },
      { id: "dev-tv", name: "Living Room TV", type: "TV", is_active: false, is_restricted: false, is_private_session: false, volume_percent: 55, supports_volume: true },
      { id: "dev-locked", name: "Locked Speaker", type: "Speaker", is_active: false, is_restricted: true, is_private_session: false, volume_percent: null, supports_volume: false },
    ],
    /** What is on: `item` is a track object; `context` a uri or null. */
    player: { is_playing: false, item: null, context: null, shuffle: false, queue: [] },
    /** Codes handed out by /authorize that haven't been used. */
    codes: new Set(),
    refreshToken: null,
    accessTokens: new Set(),
    counters: { code: 0, access: 0, refresh: 0, refreshes: 0 },
    /** Hand out a new refresh token on the next refresh (the old one then stops working). */
    rotateNext: false,
    /** Answer the next profile read with a 500 (a sign-in that fails after its code was traded). */
    failProfile: false,
    /** Answer the next N Web API calls with 429 and this Retry-After. */
    slowDown: { calls: 0, retryAfter: 1 },
  };
}

const active = (state) => state.devices.find((d) => d.is_active) ?? null;

function activate(state, id) {
  for (const d of state.devices) d.is_active = d.id === id;
}

export async function startFakeSpotify(port) {
  const state = freshState();
  /** Every request received: { method, path, query, body, token }. */
  const log = [];

  const json = (res, status, body) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };
  const empty = (res, status = 204) => {
    res.writeHead(status);
    res.end();
  };
  const apiError = (res, status, message, reason) => json(res, status, { error: { status, message, ...(reason ? { reason } : {}) } });

  const server = createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host}`);
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const raw = Buffer.concat(chunks).toString("utf8");
    const query = Object.fromEntries(url.searchParams);
    let body = null;
    if (raw) {
      try {
        body = (req.headers["content-type"] ?? "").includes("json") ? JSON.parse(raw) : Object.fromEntries(new URLSearchParams(raw));
      } catch {
        body = raw;
      }
    }
    // `token` is the stand-in's own made-up bearer ("access-3"), kept so a test can tell which was used.
    log.push({ method: req.method, path: url.pathname, query, body, token: (req.headers.authorization ?? "").replace(/^Bearer /, "") });

    // ── Sign-in ──
    if (req.method === "GET" && url.pathname === "/authorize") {
      // A person would sign in here. The stand-in says yes at once.
      const code = `code-${++state.counters.code}`;
      state.codes.add(code);
      const back = new URL(query.redirect_uri);
      back.searchParams.set("code", code);
      back.searchParams.set("state", query.state ?? "");
      res.writeHead(302, { location: back.toString() });
      return res.end();
    }
    if (req.method === "POST" && url.pathname === "/api/token") {
      const expected = `Basic ${Buffer.from(`${FAKE_CLIENT.id}:${FAKE_CLIENT.secret}`).toString("base64")}`;
      if (req.headers.authorization !== expected) return json(res, 400, { error: "invalid_client" });
      const issue = (refresh) => {
        const access = `access-${++state.counters.access}`;
        state.accessTokens.add(access);
        return json(res, 200, { access_token: access, token_type: "Bearer", expires_in: 3600, scope: "", ...(refresh ? { refresh_token: refresh } : {}) });
      };
      if (body?.grant_type === "authorization_code") {
        if (!state.codes.delete(body.code)) return json(res, 400, { error: "invalid_grant", error_description: "Invalid authorization code" });
        state.refreshToken = `refresh-${++state.counters.refresh}`;
        return issue(state.refreshToken);
      }
      if (body?.grant_type === "refresh_token") {
        if (!state.refreshToken || body.refresh_token !== state.refreshToken) {
          return json(res, 400, { error: "invalid_grant", error_description: "Refresh token revoked" });
        }
        state.counters.refreshes++;
        if (state.rotateNext) {
          state.rotateNext = false;
          state.refreshToken = `refresh-${++state.counters.refresh}`;
          return issue(state.refreshToken);
        }
        return issue(null);
      }
      return json(res, 400, { error: "unsupported_grant_type" });
    }

    // ── For a test driving the screens: a Hearth screen that registered as a speaker ──
    // (Spotify's in-page player would do this itself; a browser test fakes the player.)
    if (req.method === "POST" && url.pathname === "/__test/device") {
      state.devices = state.devices.filter((d) => d.id !== body?.id);
      state.devices.push({ id: body.id, name: body.name, type: "Computer", is_active: false, is_restricted: false, is_private_session: false, volume_percent: 80, supports_volume: true });
      return empty(res);
    }

    // ── Web API ──
    if (!url.pathname.startsWith("/v1/")) return apiError(res, 404, "Not found");
    const token = (req.headers.authorization ?? "").replace(/^Bearer /, "");
    if (!state.accessTokens.has(token)) return apiError(res, 401, "Missing/invalid/expired access token");
    if (state.slowDown.calls > 0) {
      state.slowDown.calls--;
      res.writeHead(429, { "content-type": "application/json", "retry-after": String(state.slowDown.retryAfter) });
      return res.end(JSON.stringify({ error: { status: 429, message: "Too many requests" } }));
    }
    const path = url.pathname.slice(3);
    const route = `${req.method} ${path}`;
    /** The speaker a command is for: the one named, else the active one. Answers the error itself when there is none. */
    const target = () => {
      if (query.device_id) {
        const named = state.devices.find((d) => d.id === query.device_id);
        if (!named) return apiError(res, 404, "Device not found"), null;
        if (named.is_restricted) return apiError(res, 403, "Player command failed: Restricted device", "UNKNOWN"), null;
        return named;
      }
      const current = active(state);
      if (!current) return apiError(res, 404, "Player command failed: No active device found", "NO_ACTIVE_DEVICE"), null;
      return current;
    };

    switch (route) {
      case "GET /me":
        if (state.failProfile) {
          state.failProfile = false;
          return apiError(res, 500, "Server error");
        }
        return json(res, 200, state.account);
      case "GET /me/player/devices":
        return json(res, 200, { devices: state.devices });
      case "GET /me/player": {
        const device = active(state);
        if (!device) return empty(res, 204);
        return json(res, 200, {
          device,
          is_playing: state.player.is_playing,
          shuffle_state: state.player.shuffle,
          repeat_state: "off",
          progress_ms: 1000,
          currently_playing_type: "track",
          context: state.player.context ? { uri: state.player.context } : null,
          item: state.player.item,
        });
      }
      case "GET /search": {
        const kind = query.type;
        if (!query.q || !kind) return apiError(res, 400, "No search query");
        if (Number(query.limit ?? 5) > 10) return apiError(res, 400, "Invalid limit");
        return json(res, 200, { [`${kind}s`]: { items: find(query.q, kind, query.offset) } });
      }
      case "PUT /me/player/play": {
        const device = target();
        if (!device) return;
        if (body?.uris?.length) {
          const id = body.uris[0].split(":").pop();
          state.player.item = id === "bohemian" ? track("bohemian", "Bohemian Rhapsody", "Queen", "A Night at the Opera") : track(id, `Track ${id}`, "Some Artist", "Some Album");
          state.player.context = null;
        } else if (body?.context_uri) {
          state.player.context = body.context_uri;
          state.player.item = track("ctx1", "First Song", "Some Artist", "Some Album");
        } else if (!state.player.item) {
          return apiError(res, 404, "Player command failed: No active device found", "NO_ACTIVE_DEVICE");
        } else if (state.player.is_playing) {
          // As Spotify does: a resume with nothing to resume is refused, not ignored.
          return apiError(res, 403, "Player command failed: Restriction violated", "UNKNOWN");
        }
        activate(state, device.id);
        state.player.is_playing = true;
        return empty(res);
      }
      case "PUT /me/player/pause": {
        if (!target()) return;
        if (!state.player.is_playing) return apiError(res, 403, "Player command failed: Restriction violated", "UNKNOWN");
        state.player.is_playing = false;
        return empty(res);
      }
      case "POST /me/player/next":
      case "POST /me/player/previous": {
        if (!target()) return;
        state.player.item = track(path.endsWith("next") ? "next1" : "prev1", path.endsWith("next") ? "Next Song" : "Previous Song", "Some Artist", "Some Album");
        return empty(res);
      }
      case "PUT /me/player/volume": {
        const device = target();
        if (!device) return;
        const percent = Number(query.volume_percent);
        if (!(percent >= 0 && percent <= 100)) return apiError(res, 400, "Invalid volume");
        device.volume_percent = percent;
        return empty(res);
      }
      case "PUT /me/player/shuffle": {
        if (!target()) return;
        state.player.shuffle = query.state === "true";
        return empty(res);
      }
      case "POST /me/player/queue": {
        if (!target()) return;
        state.player.queue.push(query.uri);
        return empty(res);
      }
      case "PUT /me/player": {
        const ids = body?.device_ids ?? [];
        if (ids.length !== 1) return apiError(res, 400, "Exactly one device");
        const device = state.devices.find((d) => d.id === ids[0]);
        if (!device) return apiError(res, 404, "Device not found");
        activate(state, device.id);
        if (body.play) {
          state.player.is_playing = true;
          state.player.item ??= track("resume1", "Where We Left Off", "Some Artist", "Some Album");
        }
        return empty(res);
      }
      default:
        return apiError(res, 404, `No such endpoint: ${route}`);
    }
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", resolve);
  });

  return {
    state,
    log,
    /** Every access token stops working (as after an hour): Hearth must renew. */
    expireAccess: () => state.accessTokens.clear(),
    /** The person removed Hearth from their Spotify account. */
    revoke: () => {
      state.refreshToken = null;
      state.accessTokens.clear();
    },
    /** The requests since `from` (an index into `log`) matching a method and path. */
    seen: (method, path, from = 0) => log.slice(from).filter((r) => r.method === method && r.path === path),
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

// Run on its own: `node scripts/fake-spotify.mjs [port]`.
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const port = Number(process.argv[2] ?? 3991);
  const fake = await startFakeSpotify(port);
  // Something is already playing, so the screens have a song to show.
  fake.state.devices[0].is_active = true;
  fake.state.player.is_playing = true;
  fake.state.player.item = track("bohemian", "Bohemian Rhapsody", "Queen", "A Night at the Opera");
  console.log(`fake Spotify on http://127.0.0.1:${port} (client ${FAKE_CLIENT.id} / ${FAKE_CLIENT.secret})`);
}
