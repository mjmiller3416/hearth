// End-to-end test of the ChatGPT connector: the OAuth 2.1 server and the MCP
// endpoint, against a real `next dev` with every upstream mocked.
//
//   npm run test:mcp                  # starts next dev on a spare port, runs, stops it
//   node scripts/test-mcp.mjs --base http://localhost:3000
//                                     # against a server you started yourself with the
//                                     # env below (TEST_ENV) — mocks on, same secrets
//
// Covers: discovery documents, DCR (public + confidential, bad redirect), the
// consent page (password form and device-cookie path, CSRF token, cancel, wrong
// password, rate limit), token exchange (PKCE failure, wrong redirect_uri,
// reused code revoking its tokens), MCP initialize / ping / tools/list /
// tools/call (read, write, delete, error), refresh rotation, an expired token,
// revocation, and that the wall's own routes still refuse a bearer token.
// Needs no dependencies (Node 20+: fetch, node:crypto, node:test-free asserts).

import { spawn, execFileSync } from "node:child_process";
import { createHash, createHmac, randomBytes } from "node:crypto";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const args = process.argv.slice(2);
const baseArg = args.includes("--base") ? args[args.indexOf("--base") + 1] : null;
const PORT = 3917;
const BASE = baseArg ?? `http://localhost:${PORT}`;

const SECRET = "test-secret-0123456789-abcdefghijklmnopqrstuvwxyz";
const PASSWORD = "Maple Otter-lantern 42"; // checks the case/space normalization too
const DEVICE = "test-device-token";
// Hearth's own files (colors, allowance) go to a throwaway directory, so the
// suite never touches a developer's local .hearth-data.
const DATA_DIR = baseArg ? null : mkdtempSync(join(tmpdir(), "hearth-test-"));
const PHOTOS_TOKEN = "test-photos-import-token";
const OFFICE_TOKEN = "test-office-feed-token";
const PACKAGES_TOKEN = "test-packages-feed-token";
const TEST_ENV = {
  HEARTH_PHOTOS_TOKEN_SHA256: createHash("sha256").update(PHOTOS_TOKEN, "utf8").digest("hex"),
  HEARTH_OFFICE_TOKEN_SHA256: createHash("sha256").update(OFFICE_TOKEN, "utf8").digest("hex"),
  HEARTH_PACKAGES_TOKEN_SHA256: createHash("sha256").update(PACKAGES_TOKEN, "utf8").digest("hex"),
  ...(DATA_DIR ? { HEARTH_DATA_DIR: DATA_DIR } : {}),
  HEARTH_PUBLIC_URL: BASE,
  HEARTH_MCP_SECRET: SECRET,
  HEARTH_MCP_PASSWORD: "maple-otter-lantern-42",
  HEARTH_MCP_ENABLED: "1",
  HEARTH_DEVICE_TOKEN: DEVICE,
  HEARTH_CALENDAR_MOCK: "1",
  HEARTH_TASKS_MOCK: "1",
  HEARTH_MEALS_MOCK: "1",
  HEARTH_SCHEDULE_MOCK: "1",
  HEARTH_WEATHER_MOCK: "1",
  HEARTH_LIGHTS_MOCK: "1",
  HOUSEHOLD_TIMEZONE: "America/New_York",
};

const RESOURCE = `${BASE}/api/mcp`;
const CHATGPT_REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect";
const LOCAL_REDIRECT = "http://localhost:9/callback";

// ── Tiny test harness ──
let passed = 0;
const failures = [];
function check(name, cond, detail = "") {
  if (cond) {
    passed++;
    console.log(`  ✓ ${name}`);
  } else {
    failures.push(name);
    console.log(`  ✗ ${name}${detail ? ` — ${detail}` : ""}`);
  }
}

/** "YYYY-MM-DD" plus whole days. */
const addDays = (iso, n) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
};

const b64url = (buf) => Buffer.from(buf).toString("base64url");
const pkce = () => {
  const verifier = b64url(randomBytes(32));
  return { verifier, challenge: b64url(createHash("sha256").update(verifier).digest()) };
};

async function req(path, opts = {}) {
  return fetch(`${BASE}${path}`, { redirect: "manual", ...opts });
}
const form = (obj) => ({
  method: "POST",
  headers: { "content-type": "application/x-www-form-urlencoded", ...(obj.__headers ?? {}) },
  body: new URLSearchParams(Object.fromEntries(Object.entries(obj).filter(([k]) => k !== "__headers"))),
});

let rpcId = 0;
async function rpc(token, method, params) {
  const body = { jsonrpc: "2.0", method, ...(params ? { params } : {}) };
  if (!method.startsWith("notifications/")) body.id = ++rpcId;
  const res = await req("/api/mcp", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "application/json, text/event-stream",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
  });
  const text = await res.text();
  return { res, json: text ? JSON.parse(text) : null };
}
const call = (token, name, args = {}) => rpc(token, "tools/call", { name, arguments: args });

// ── The consent page ──
function authorizeQuery(clientId, redirectUri, challenge, extra = {}) {
  return new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    code_challenge: challenge,
    code_challenge_method: "S256",
    state: "st-123",
    scope: "mcp",
    resource: RESOURCE,
    ...extra,
  });
}

/** Load the consent page; return its hidden fields and the nonce cookie. */
async function openConsent(query, cookie = "") {
  const res = await req(`/api/oauth/authorize?${query}`, { headers: cookie ? { cookie } : {} });
  const html = await res.text();
  const hidden = {};
  for (const m of html.matchAll(/<input type="hidden" name="([^"]+)" value="([^"]*)">/g)) {
    hidden[m[1]] = m[2].replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'")
      .replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  }
  const nonce = (res.headers.getSetCookie?.() ?? [])
    .map((c) => c.split(";")[0])
    .find((c) => c.startsWith("hearth_oauth_nonce="));
  return { res, html, hidden, cookie: [cookie, nonce].filter(Boolean).join("; ") };
}

async function submitConsent(page, fields) {
  return req("/api/oauth/authorize", { ...form({ ...page.hidden, ...fields }), headers: {
    "content-type": "application/x-www-form-urlencoded", cookie: page.cookie } });
}

/** Run the whole browser half: consent with the password, return the code. */
async function getCode(clientId, redirectUri, challenge) {
  const page = await openConsent(authorizeQuery(clientId, redirectUri, challenge));
  const res = await submitConsent(page, { decision: "allow", password: PASSWORD });
  return new URL(res.headers.get("location")).searchParams.get("code");
}

async function exchange(fields, headers = {}) {
  const res = await req("/api/oauth/token", form({ ...fields, __headers: headers }));
  return { res, json: await res.json().catch(() => null) };
}

/** Sign a token exactly like src/lib/mcp/tokens.ts does (the test knows the secret). */
function forge(kind, prefix, payload) {
  const key = createHmac("sha256", SECRET).update(`hearth-mcp/${kind}`).digest();
  const head = `${prefix}.${b64url(JSON.stringify(payload))}`;
  return `${head}.${createHmac("sha256", key).update(head).digest("base64url")}`;
}

// ── Server lifecycle ──
let server = null;
async function startServer() {
  const nextBin = join("node_modules", "next", "dist", "bin", "next");
  server = spawn(process.execPath, [nextBin, "dev", "-p", String(PORT)], {
    env: { ...process.env, ...TEST_ENV, NODE_ENV: "development" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let log = "";
  server.stdout.on("data", (d) => (log += d));
  server.stderr.on("data", (d) => (log += d));
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${BASE}/health`);
      if (res.ok) return;
    } catch {
      // not up yet
    }
    if (server.exitCode !== null) throw new Error(`next dev exited:\n${log}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`next dev didn't come up:\n${log}`);
}
function stopServer() {
  if (!server || server.exitCode !== null) return;
  if (process.platform === "win32") {
    try {
      execFileSync("taskkill", ["/pid", String(server.pid), "/T", "/F"], { stdio: "ignore" });
    } catch {
      // already gone
    }
  } else server.kill("SIGTERM");
}

// ── The tests ──
async function run() {
  console.log("Discovery");
  {
    const { res, json } = await rpc(null, "initialize", {});
    const www = res.headers.get("www-authenticate") ?? "";
    check("POST /api/mcp without a token → 401", res.status === 401, `got ${res.status}`);
    check(
      "401 carries resource_metadata and scope",
      www.includes(`resource_metadata="${BASE}/.well-known/oauth-protected-resource"`) &&
        www.includes('scope="mcp"'),
      www,
    );
    check("401 without a token has no invalid_token error", !www.includes("invalid_token") && json?.error === "unauthorized");

    for (const path of ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/api/mcp"]) {
      const r = await req(path);
      const m = await r.json();
      check(`${path} is RFC 9728 metadata`, r.ok && m.resource === RESOURCE && m.authorization_servers?.[0] === BASE);
    }
    const as = await (await req("/.well-known/oauth-authorization-server")).json();
    check("AS metadata: issuer is the origin", as.issuer === BASE);
    check("AS metadata: S256 + iss parameter", as.code_challenge_methods_supported?.includes("S256") &&
      as.authorization_response_iss_parameter_supported === true);
    check("AS metadata: endpoints", as.token_endpoint === `${BASE}/api/oauth/token` &&
      as.registration_endpoint === `${BASE}/api/oauth/register` && as.authorization_endpoint === `${BASE}/api/oauth/authorize`);
    const oidc = await req("/.well-known/openid-configuration");
    check("no openid-configuration", oidc.status === 404, `got ${oidc.status}`);
  }

  console.log("Dynamic client registration");
  const reg = async (body) => {
    const r = await req("/api/oauth/register", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    return { res: r, json: await r.json() };
  };
  const bad = await reg({ redirect_uris: ["https://evil.example/cb"] });
  check("foreign redirect URI refused", bad.res.status === 400 && bad.json.error === "invalid_redirect_uri");
  const pub = await reg({ redirect_uris: [LOCAL_REDIRECT], token_endpoint_auth_method: "none", client_name: "test" });
  check("public client registered (201, no secret)", pub.res.status === 201 && pub.json.client_id && !pub.json.client_secret);
  const conf = await reg({ redirect_uris: [CHATGPT_REDIRECT], client_name: "ChatGPT" });
  check("confidential client registered with a secret", conf.res.status === 201 && conf.json.client_secret &&
    conf.json.token_endpoint_auth_method === "client_secret_basic");
  const clientId = pub.json.client_id;

  console.log("Authorize");
  {
    const { challenge } = pkce();
    const unknown = await req(`/api/oauth/authorize?${authorizeQuery("hcl.bogus.sig", LOCAL_REDIRECT, challenge)}`);
    check("unknown client → error page, no redirect", unknown.status === 400 && !unknown.headers.get("location"));
    const wrongUri = await req(`/api/oauth/authorize?${authorizeQuery(clientId, "http://localhost:9/other", challenge)}`);
    check("unregistered redirect_uri → error page, no redirect", wrongUri.status === 400 && !wrongUri.headers.get("location"));
    const noPkce = await req(`/api/oauth/authorize?${authorizeQuery(clientId, LOCAL_REDIRECT, "", { code_challenge_method: "" })}`);
    const loc = new URL(noPkce.headers.get("location") ?? "http://x/");
    check("missing PKCE → redirect with error, state and iss",
      noPkce.status === 302 && loc.searchParams.get("error") === "invalid_request" &&
        loc.searchParams.get("state") === "st-123" && loc.searchParams.get("iss") === BASE);

    const page = await openConsent(authorizeQuery(clientId, LOCAL_REDIRECT, challenge));
    check("consent page asks for the password", page.res.status === 200 && page.html.includes('type="password"') &&
      page.html.includes("see and change everything you can"));
    check("consent page sets the CSRF nonce cookie", page.cookie.includes("hearth_oauth_nonce="));

    const wrong = await submitConsent(page, { decision: "allow", password: "nope" });
    check("wrong password → page again with a message", wrong.status === 400 && (await wrong.text()).includes("That password isn&#39;t right"));

    const forged = await submitConsent({ ...page, hidden: { ...page.hidden, form_token: "hfm.x.y" } }, { decision: "allow", password: PASSWORD });
    check("bad form token → expired page, no code", forged.status === 400 && !forged.headers.get("location"));

    const noCookie = await submitConsent({ ...page, cookie: "" }, { decision: "allow", password: PASSWORD });
    check("form without its nonce cookie → refused", noCookie.status === 400 && !noCookie.headers.get("location"));

    const cancel = await submitConsent(page, { decision: "cancel" });
    const cl = new URL(cancel.headers.get("location") ?? "http://x/");
    check("cancel → access_denied with state and iss", cl.searchParams.get("error") === "access_denied" &&
      cl.searchParams.get("state") === "st-123" && cl.searchParams.get("iss") === BASE);

    const device = await openConsent(authorizeQuery(clientId, LOCAL_REDIRECT, challenge), `hearth_device=${DEVICE}`);
    check("wall browser (device cookie) skips the password", device.res.status === 200 && !device.html.includes('type="password"'));
    const deviceAllow = await submitConsent(device, { decision: "allow" });
    const dl = new URL(deviceAllow.headers.get("location") ?? "http://x/");
    check("device-cookie consent issues a code", dl.searchParams.get("code")?.startsWith("hco.") && dl.searchParams.get("iss") === BASE);
  }

  console.log("Token exchange");
  const { verifier, challenge } = pkce();
  const code = await getCode(clientId, LOCAL_REDIRECT, challenge);
  check("password consent issues a code", Boolean(code));
  {
    const wrongUri = await exchange({ grant_type: "authorization_code", client_id: clientId, code,
      redirect_uri: "http://localhost:9/other", code_verifier: verifier });
    check("wrong redirect_uri → invalid_grant", wrongUri.res.status === 400 && wrongUri.json.error === "invalid_grant");
    const badPkce = await exchange({ grant_type: "authorization_code", client_id: clientId, code,
      redirect_uri: LOCAL_REDIRECT, code_verifier: pkce().verifier });
    check("PKCE mismatch → invalid_grant", badPkce.json?.error === "invalid_grant");
  }
  const good = await exchange({ grant_type: "authorization_code", client_id: clientId, code,
    redirect_uri: LOCAL_REDIRECT, code_verifier: verifier, resource: RESOURCE });
  check("code + verifier → tokens", good.res.status === 200 && good.json.token_type === "Bearer" &&
    good.json.expires_in === 3600 && good.json.scope === "mcp" && good.json.refresh_token);
  check("token response is no-store", good.res.headers.get("cache-control") === "no-store");
  let access = good.json.access_token;
  let refresh = good.json.refresh_token;

  {
    // A second connection, to show that reusing its code revokes its tokens.
    const p2 = pkce();
    const code2 = await getCode(clientId, LOCAL_REDIRECT, p2.challenge);
    const first = await exchange({ grant_type: "authorization_code", client_id: clientId, code: code2,
      redirect_uri: LOCAL_REDIRECT, code_verifier: p2.verifier });
    const again = await exchange({ grant_type: "authorization_code", client_id: clientId, code: code2,
      redirect_uri: LOCAL_REDIRECT, code_verifier: p2.verifier });
    check("reused code → invalid_grant", again.json?.error === "invalid_grant");
    const after = await rpc(first.json.access_token, "ping");
    check("reusing a code revokes the tokens it issued", after.res.status === 401);
  }
  {
    const p3 = pkce();
    const code3 = await getCode(conf.json.client_id, CHATGPT_REDIRECT, p3.challenge);
    const basic = (secret) => ({ authorization: `Basic ${Buffer.from(`${encodeURIComponent(conf.json.client_id)}:${encodeURIComponent(secret)}`).toString("base64")}` });
    const wrong = await exchange({ grant_type: "authorization_code", code: code3, redirect_uri: CHATGPT_REDIRECT,
      code_verifier: p3.verifier }, basic("wrong-secret"));
    check("confidential client with a wrong secret → 401 invalid_client", wrong.res.status === 401 && wrong.json.error === "invalid_client");
    const right = await exchange({ grant_type: "authorization_code", code: code3, redirect_uri: CHATGPT_REDIRECT,
      code_verifier: p3.verifier }, basic(conf.json.client_secret));
    check("confidential client with client_secret_basic → tokens", right.res.status === 200 && right.json.access_token);
  }

  console.log("MCP");
  {
    const init = await rpc(access, "initialize", {
      protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" },
    });
    check("initialize", init.json?.result?.serverInfo?.name === "hearth" &&
      init.json.result.protocolVersion === "2025-06-18" && init.json.result.capabilities?.tools);
    const note = await rpc(access, "notifications/initialized");
    check("notifications/initialized → 202", note.res.status === 202);
    const ping = await rpc(access, "ping");
    check("ping", ping.json?.result && Object.keys(ping.json.result).length === 0);
    const list = await rpc(access, "tools/list");
    const tools = list.json?.result?.tools ?? [];
    check("tools/list returns 27 tools", tools.length === 27, `got ${tools.length}`);
    check("music is Ember's alone: the connector has no music tools",
      !tools.some((t) => ["play_music", "control_music", "get_now_playing", "list_speakers"].includes(t.name)));
    check("every tool has a schema and annotations", tools.every((t) =>
      t.inputSchema?.type === "object" && typeof t.annotations?.readOnlyHint === "boolean" &&
      t.annotations.openWorldHint === false && t.description));
    const del = tools.find((t) => t.name === "delete_event");
    check("delete_event is marked destructive", del?.annotations?.destructiveHint === true);

    const hh = await call(access, "get_household");
    const household = hh.json?.result?.structuredContent;
    check("get_household (read)", household?.timezone === "America/New_York" && household.members?.length > 0);
    const today = household?.today;

    // Fifteen days on, worked out: it used to be "the 28th of this month", which
    // is before today from the 29th on, and the suite then failed three days a month.
    const daysOn = (ymd, n) => new Date(Date.parse(`${ymd}T12:00:00Z`) + n * 86_400_000).toISOString().slice(0, 10);
    const events = await call(access, "list_events", { start_date: today, end_date: daysOn(today, 15) });
    const evs = events.json?.result?.structuredContent?.events;
    check("list_events (read)", Array.isArray(evs) && events.json.result.content?.[0]?.type === "text", JSON.stringify(events.json).slice(0, 300));

    check("list_events gives each event's Google copies", Array.isArray(evs) && evs.length > 0 &&
      evs.every((e) => Array.isArray(e.copies) && e.copies.length > 0 && e.copies.every((c) => c.calendar_id && c.event_id)));

    // ── Reminders (Maryann's own; mock store) ──
    const month = await call(access, "list_events", { start_date: today, end_date: addDays(today, 27) });
    const all = month.json?.result?.structuredContent?.events ?? [];
    const timed = all.find((e) => !e.all_day && Number(e.start.slice(11, 13)) >= 10);
    const allDay = all.find((e) => e.all_day);
    check("reminder fixtures: a timed event after 10 a.m. and an all-day event", Boolean(timed && allDay));
    if (timed) {
      const got = await call(access, "get_event_reminders", { target: timed.target });
      const info = got.json?.result?.structuredContent;
      check("get_event_reminders lists copies with refs, access, time zone",
        info?.copies?.length > 0 && info.copies.every((c) => c.calendar_id && c.event_id && c.access_role && c.time_zone) &&
        info.suggested_copy?.event_id, JSON.stringify(got.json).slice(0, 300));
      const ref = info?.suggested_copy ?? {};
      const dry = await call(access, "update_event_reminders", { ...ref, preset: "appointment", dry_run: true });
      const plan = dry.json?.result?.structuredContent;
      check("dry run plans five pop-ups without saving", plan?.saved === false && plan.would_set?.length === 5,
        JSON.stringify(dry.json).slice(0, 300));
      const saved = await call(access, "update_event_reminders", { ...ref, preset: "appointment" });
      const res = saved.json?.result?.structuredContent;
      const morning = res?.after?.popups?.find((p) => p.label === "8:00 AM the morning of");
      check("appointment preset saves, reads back verified and preserved",
        res?.saved === true && res.verified === true && res.preserved === true && res.after.popups.length === 5,
        JSON.stringify(saved.json).slice(0, 400));
      check("the 8 a.m. reminder fires at 8:00 on the event's day",
        morning?.fires_at === `${timed.start.slice(0, 10)}T08:00`, JSON.stringify(morning));
      check("1 week / 3 days / 1 day / 1 hour are in the set",
        [10080, 4320, 1440, 60].every((m) => res?.after?.popups?.some((p) => p.minutes === m)));
      const again = await call(access, "get_event_reminders", { target: timed.target });
      const copy = again.json?.result?.structuredContent?.copies?.find((c) => c.event_id === ref.event_id);
      check("get_event_reminders then reports appointment_set", copy?.appointment_check?.status === "appointment_set");
      const checked = await call(access, "check_appointment_reminders", { start_date: today, end_date: addDays(today, 27) });
      check("check_appointment_reminders sees it up to date",
        (checked.json?.result?.structuredContent?.up_to_date ?? []).some((c) => c.event_id === ref.event_id),
        JSON.stringify(checked.json).slice(0, 300));
      const custom = await call(access, "update_event_reminders", { ...ref, minutes: [30, 30, 120] });
      check("custom minutes save (deduped)", custom.json?.result?.structuredContent?.after?.popups?.length === 2);
      const tooFar = await call(access, "update_event_reminders", { ...ref, minutes: [50000] });
      check("minutes past 4 weeks are refused", tooFar.json?.result?.isError === true);
      const both = await call(access, "update_event_reminders", { ...ref, minutes: [30], preset: "appointment" });
      check("preset and minutes together are refused", both.json?.result?.isError === true);
    }
    if (allDay) {
      const got = await call(access, "get_event_reminders", { target: allDay.target });
      const ref = got.json?.result?.structuredContent?.suggested_copy ?? {};
      const flagged = await call(access, "update_event_reminders", { ...ref, preset: "appointment" });
      check("all-day events are flagged, not guessed",
        flagged.json?.result?.isError === true && /all-day/.test(flagged.json.result.content[0].text));
    }
    // Edge times, when the mock happens to have them: 8:00 (flagged) and 9:00 (four, not five).
    for (const [hour, expect] of [["08", "flag"], ["09", 4]]) {
      const e = all.find((x) => !x.all_day && x.start.slice(11, 16) === `${hour}:00`);
      if (!e) continue;
      const got = await call(access, "get_event_reminders", { target: e.target });
      const ref = got.json?.result?.structuredContent?.suggested_copy ?? {};
      const dry = await call(access, "update_event_reminders", { ...ref, preset: "appointment", dry_run: true });
      if (expect === "flag") {
        check("an 8:00 start is flagged, not guessed",
          dry.json?.result?.isError === true && /8 a\.m\./.test(dry.json.result.content[0].text));
      } else {
        const plan = dry.json?.result?.structuredContent;
        check("a 9:00 start gets four reminders and says why", plan?.would_set?.length === 4 && plan.notes?.length === 1);
      }
    }
    const outside = await call(access, "update_event_reminders", { calendar_id: "evil@example.com", event_id: "x", minutes: [30] });
    check("update_event_reminders refuses a calendar Hearth doesn't read", outside.json?.result?.isError === true);

    const member = household.members[0].key;
    const created = await call(access, "create_event", {
      title: "MCP test dentist", start: `${today}T15:00`, members: [member], reminder_minutes: 30,
    });
    const ev = created.json?.result?.structuredContent?.event;
    check("create_event (write)", !created.json?.result?.isError && ev?.title === "MCP test dentist",
      JSON.stringify(created.json).slice(0, 300));

    check("a one-person event also gets a copy on the family calendar",
      (ev?.copies ?? []).some((c) => c.calendarId === "family@example.com") && ev.copies.length === 2,
      JSON.stringify(ev?.copies));
    const everyone = await call(access, "create_event", { title: "MCP test family dinner", start: `${today}T18:00` });
    const fam = everyone.json?.result?.structuredContent?.event;
    check("a whole-family event is one event on the family calendar",
      fam?.copies?.length === 1 && fam.copies[0].calendarId === "family@example.com", JSON.stringify(fam?.copies));
    if (fam?.hearthGroupId) await call(access, "delete_event", { target: { hearth_group_id: fam.hearthGroupId } });

    const badMember = await call(access, "create_event", { title: "x", start: `${today}T15:00`, members: ["nobody"] });
    check("a refused write comes back as isError with a sentence",
      badMember.json?.result?.isError === true && /Unknown member/.test(badMember.json.result.content[0].text));

    const target = ev?.hearthGroupId ? { hearth_group_id: ev.hearthGroupId } : { calendar_id: ev?.calendarId, event_id: ev?.id };
    const removed = await call(access, "delete_event", { target });
    check("delete_event (delete)", removed.json?.result?.structuredContent?.ok === true, JSON.stringify(removed.json).slice(0, 300));
    const synthetic = await call(access, "delete_event", { target: { calendar_id: "evil@example.com", event_id: "x" } });
    check("delete_event refuses a calendar Hearth doesn't read", synthetic.json?.result?.isError === true);

    // One copy's real ids (list_events gives them in `copies`) stand for the whole
    // Hearth event: an edit keeps its group and every copy, a delete takes them all.
    const errorText = (r) => (r.json?.result?.isError === true ? r.json.result.content?.[0]?.text ?? "" : "");
    const grouped = all.find((e) => e !== timed && !e.all_day && e.target?.hearth_group_id && e.copies.length >= 2);
    check("copy fixture: a timed Hearth event with more than one copy", Boolean(grouped));
    if (grouped) {
      const byCopy = { calendar_id: grouped.copies[0].calendar_id, event_id: grouped.copies[0].event_id };
      const edited = await call(access, "update_event", {
        target: byCopy, title: grouped.title, all_day: false, start: grouped.start, end: grouped.end,
        members: grouped.members, countdown: grouped.countdown,
      });
      const after = edited.json?.result?.structuredContent?.event;
      check("update_event by one copy's ids edits the whole event (same group, every copy)",
        after?.hearthGroupId === grouped.target.hearth_group_id && after.copies?.length === grouped.copies.length,
        JSON.stringify(edited.json).slice(0, 300));
      const gone = await call(access, "delete_event", { target: byCopy });
      const goneBody = gone.json?.result?.structuredContent;
      check("delete_event by one copy's ids deletes every copy of the event",
        goneBody?.ok === true && goneBody.deleted === grouped.copies.length, JSON.stringify(gone.json).slice(0, 300));
    }

    // A repeating event and a calendar that doesn't answer: the mock keeps two ids for them (google/mock.ts).
    const series = { calendar_id: "family@example.com", event_id: "mock-series" };
    const seriesRefused = await call(access, "delete_event", { target: series });
    check("delete_event refuses a repeating event without whole_series",
      /whole_series: true/.test(errorText(seriesRefused)) && /Nothing was deleted/.test(errorText(seriesRefused)),
      JSON.stringify(seriesRefused.json).slice(0, 300));
    const seriesEdit = await call(access, "update_event", {
      target: series, title: "x", all_day: false, start: `${today}T10:00`, end: `${today}T11:00`, members: [member],
    });
    check("update_event refuses a repeating event", /repeating events on your phone/.test(errorText(seriesEdit)),
      JSON.stringify(seriesEdit.json).slice(0, 300));
    const seriesGone = await call(access, "delete_event", { target: series, whole_series: true });
    check("delete_event with whole_series deletes the series", seriesGone.json?.result?.structuredContent?.ok === true,
      JSON.stringify(seriesGone.json).slice(0, 300));
    const unchecked = await call(access, "delete_event", { target: { calendar_id: "family@example.com", event_id: "mock-unreachable" } });
    check("delete_event deletes nothing when it can't check whether the event repeats",
      /couldn't check whether this event repeats/.test(errorText(unchecked)) && /nothing was deleted/.test(errorText(unchecked)),
      JSON.stringify(unchecked.json).slice(0, 300));

    // Dates that match the pattern but aren't on the calendar, and ranges nobody needs.
    const noSuchDay = await call(access, "create_event", { title: "MCP test no such day", start: "2026-02-31T10:00", members: [member] });
    check("create_event refuses a date that doesn't exist", /real dates and times/.test(errorText(noSuchDay)),
      JSON.stringify(noSuchDay.json).slice(0, 300));
    const noSuchTime = await call(access, "create_event", { title: "MCP test no such time", start: `${today}T25:00`, members: [member] });
    check("create_event refuses a time that doesn't exist", /real dates and times/.test(errorText(noSuchTime)),
      JSON.stringify(noSuchTime.json).slice(0, 300));
    const noSuchUntil = await call(access, "create_event", {
      title: "MCP test no such until", start: `${today}T10:00`, members: [member],
      repeat: { frequency: "weekly", ends: "on", until: "2027-02-30" },
    });
    check("create_event refuses a repeat that ends on a date that doesn't exist", /until-date is invalid/.test(errorText(noSuchUntil)),
      JSON.stringify(noSuchUntil.json).slice(0, 300));
    const tooWide = await call(access, "list_events", { start_date: today, end_date: addDays(today, 400) });
    check("list_events refuses more than a year", /at most a year/.test(errorText(tooWide)), JSON.stringify(tooWide.json).slice(0, 300));

    const next = await call(access, "get_next_cleaning_task");
    const task = next.json?.result?.structuredContent?.task;
    check("get_next_cleaning_task", next.json?.result && !next.json.result.isError);
    if (task) {
      const done = await call(access, "complete_task", { task_id: task.id });
      const completionId = done.json?.result?.structuredContent?.completionId;
      check("complete_task", Boolean(completionId), JSON.stringify(done.json).slice(0, 300));
      const undone = await call(access, "undo_task_completion", { completion_id: completionId });
      check("undo_task_completion", undone.json?.result?.structuredContent?.ok === true);
    }
    const outsider = await call(access, "complete_task", { task_id: "t1", member_id: "u-stranger" });
    check("complete_task refuses a member off the allowlist", outsider.json?.result?.isError === true);

    const added = await call(access, "add_shopping_item", { name: "mcp test milk" });
    check("add_shopping_item", ["added", "reactivated", "already_listed"].includes(added.json?.result?.structuredContent?.status));
    const listed = await call(access, "get_shopping_list");
    check("get_shopping_list sees it", (listed.json?.result?.structuredContent?.items ?? []).some((i) => /mcp test milk/i.test(i.name)));
    // Allowance: parent-entered balances (nothing is synced from Greenlight).
    const setBal = await call(access, "set_allowance_balance", { member: "Lincoln", amount: "$12.50", note: "mcp test" });
    const setRow = (setBal.json?.result?.structuredContent?.balances ?? []).find((b) => b.memberKey === "lincoln");
    check("set_allowance_balance stores cents and labels the source", setRow?.cents === 1250 && setRow.source === "manual" && setRow.note === "mcp test");
    const getBal = await call(access, "get_allowance");
    const getRows = getBal.json?.result?.structuredContent?.balances ?? [];
    check("get_allowance lists every kid, unset ones as null", getRows.length === 2 && getRows.find((b) => b.memberKey === "ollie")?.cents === null);
    const wx = await call(access, "get_weather");
    const wxBody = wx.json?.result?.structuredContent ?? JSON.parse(wx.json?.result?.content?.[0]?.text ?? "{}");
    check("get_weather returns now, hours and days", wxBody?.configured === true && typeof wxBody.now?.temp === "number" && wxBody.hours?.length === 12 && wxBody.days?.length === 4);
    const badKid = await call(access, "set_allowance_balance", { member: "mitchell", amount: "5" });
    check("set_allowance_balance refuses someone who isn't a kid", badKid.json?.result?.isError === true);
    const badAmt = await call(access, "set_allowance_balance", { member: "lincoln", amount: "a lot" });
    check("set_allowance_balance refuses a non-amount", badAmt.json?.result?.isError === true);

    const plan = await call(access, "list_meal_plan");
    check("list_meal_plan", Array.isArray(plan.json?.result?.structuredContent?.meals));
    const planIds = () => call(access, "list_meal_plan").then((r) => r.json?.result?.structuredContent?.meals?.map((m) => m.entryId) ?? []);
    const before = await planIds();
    const swapped = await call(access, "reorder_meals", { entry_ids: [before[1], before[0]] });
    const afterSwap = await planIds();
    check("reorder_meals swaps two meals and leaves the rest in place",
      swapped.json?.result?.isError !== true && afterSwap[0] === before[1] && afterSwap[1] === before[0] &&
        afterSwap.slice(2).join() === before.slice(2).join(), JSON.stringify(afterSwap));
    const gone = await call(access, "reorder_meals", { entry_ids: ["e-999", before[0]] });
    check("reorder_meals refuses an entry that isn't on the plan, and moves nothing",
      gone.json?.result?.isError === true && (await planIds()).join() === afterSwap.join());
    const twice = await call(access, "reorder_meals", { entry_ids: [before[0], before[0]] });
    check("reorder_meals refuses an entry listed twice", twice.json?.result?.isError === true);
    await call(access, "reorder_meals", { entry_ids: before });
    check("reorder_meals puts the whole plan back", (await planIds()).join() === before.join());
    const sched = await call(access, "get_kids_schedule");
    check("get_kids_schedule", Array.isArray(sched.json?.result?.structuredContent?.activities));

    const unknown = await call(access, "no_such_tool");
    check("unknown tool → JSON-RPC error", unknown.json?.error?.code === -32602);
    const get = await req("/api/mcp", { headers: { authorization: `Bearer ${access}` } });
    check("GET /api/mcp → 405", get.status === 405);
  }

  console.log("Wall routes stay device-only");
  {
    const anon = await req("/api/calendar?start=2026-01-01&end=2026-01-02");
    check("GET /api/calendar without the device cookie → 401", anon.status === 401);
    const bearer = await req("/api/calendar?start=2026-01-01&end=2026-01-02", { headers: { authorization: `Bearer ${access}` } });
    check("an MCP access token doesn't open wall routes", bearer.status === 401);

    // The wall's routes now run the shared actions; make sure they still answer as before.
    const cookie = { cookie: `hearth_device=${DEVICE}` };
    const cal = await req("/api/calendar?start=2026-01-01&end=2026-02-01", { headers: cookie });
    const calJson = await cal.json();
    check("wall: GET /api/calendar with the device cookie → events", cal.status === 200 && Array.isArray(calJson.events) && calJson.configured === true);
    const notJson = await req("/api/calendar/events", { method: "POST", headers: { ...cookie, "content-type": "application/json" }, body: "{" });
    check("wall: bad JSON → 400 with the wall's message", notJson.status === 400 && (await notJson.json()).error === "Request body must be JSON.");
    const noTitle = await req("/api/calendar/events", { method: "POST", headers: { ...cookie, "content-type": "application/json" },
      body: JSON.stringify({ title: "", allDay: true, start: "2026-01-01", end: "2026-01-01", memberKeys: [] }) });
    check("wall: create validation unchanged", noTitle.status === 400 && (await noTitle.json()).error === "Give the event a title.");
    const noSuchDay = await req("/api/calendar/events", { method: "POST", headers: { ...cookie, "content-type": "application/json" },
      body: JSON.stringify({ title: "wall test no such day", allDay: true, start: "2026-02-31", end: "2026-02-31", memberKeys: [] }) });
    check("wall: a date that doesn't exist → 400", noSuchDay.status === 400 && /real dates and times/.test((await noSuchDay.json()).error));
    const wholeYear = await req("/api/calendar?start=2026-01-01&end=2027-01-01", { headers: cookie });
    check("wall: a year of calendar is still answered", wholeYear.status === 200);
    const tooWide = await req("/api/calendar?start=2026-01-01&end=2027-06-01", { headers: cookie });
    check("wall: a calendar range past 400 days → 400 that says so", tooWide.status === 400 && /at most 400 days/.test((await tooWide.json()).error));
    const shop = await req("/api/shopping/items", { method: "POST", headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify({ name: "wall test eggs" }) });
    check("wall: POST /api/shopping/items → 200", shop.status === 200 && (await shop.json()).status);
    const rooms = await req("/api/tasks/rooms", { headers: cookie });
    check("wall: GET /api/tasks/rooms → 200", rooms.status === 200 && Array.isArray((await rooms.json()).rooms));
    const undoBad = await req("/api/tasks/undo", { method: "POST", headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify({ completionId: "c", memberId: "u-stranger" }) });
    check("wall: undo as a stranger → 403", undoBad.status === 403);
    // Allowance on the wall: who can read what, and the parent PIN.
    const jsonPost = (path, method, body) => req(path, { method, headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify(body) });
    const putPlace = await req("/api/weather/place", { method: "PUT", headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify({ name: "Testville", latitude: 35.6, longitude: -82.55 }) });
    const gotPlace = await (await req("/api/weather/place", { headers: cookie })).json();
    check("weather place saves and reads back", putPlace.status === 200 && gotPlace.place?.name === "Testville" && gotPlace.fromEnv === false);
    const badPlace = await req("/api/weather/place", { method: "PUT", headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify({ name: "Nowhere", latitude: 400, longitude: 0 }) });
    check("weather place refuses impossible coordinates", badPlace.status === 400);
    const colorsAfter = await req("/api/settings", { method: "PUT", headers: { ...cookie, "content-type": "application/json" }, body: JSON.stringify({ slug: "everyone", swatchId: "orange" }) });
    const placeKept = await (await req("/api/weather/place", { headers: cookie })).json();
    check("changing a color keeps the weather place", colorsAfter.status === 200 && placeKept.place?.name === "Testville");
    const wxNoCookie = await req("/api/weather");
    check("weather needs a paired device", wxNoCookie.status === 401 || wxNoCookie.status === 403);
    // Family photos: a paired device adds, sees and removes; the importer has its own token.
    const jpeg = (fill) => new Uint8Array([0xff, 0xd8, 0xff, 0xe0, ...new Array(64).fill(fill)]);
    const addPhoto = await req("/api/photos", { method: "POST", headers: { ...cookie, "content-type": "image/jpeg", "x-photo-taken": "2024-02-25T15:51:56Z" }, body: jpeg(1) });
    const addedPhoto = await addPhoto.json();
    check("a paired device can add a photo", addPhoto.status === 201 && /^[0-9a-f]{32}$/.test(addedPhoto.id ?? ""));
    const listed = await (await req("/api/photos", { headers: cookie })).json();
    check("the photo is listed with when it was taken", listed.photos?.length === 1 && listed.photos[0].takenAt === "2024-02-25T15:51:56.000Z");
    const img = await req(`/api/photos/${addedPhoto.id}`, { headers: cookie });
    check("the picture is served as a JPEG", img.status === 200 && img.headers.get("content-type") === "image/jpeg");
    check("a photo needs a paired device", (await req(`/api/photos/${addedPhoto.id}`)).status === 401 && (await req("/api/photos")).status === 401);
    const notJpeg = await req("/api/photos", { method: "POST", headers: cookie, body: new Uint8Array([1, 2, 3, 4, 5]) });
    check("a non-JPEG upload is refused", notJpeg.status === 415);
    const huge = await req("/api/photos", { method: "POST", headers: { ...cookie, "content-type": "image/jpeg" }, body: new Uint8Array(4 * 1024 * 1024 + 1) });
    check("a photo over the size limit → 413", huge.status === 413, String(huge.status));
    const dropped = await req(`/api/photos/${addedPhoto.id}`, { method: "DELETE", headers: cookie });
    const afterDrop = await (await req("/api/photos", { headers: cookie })).json();
    check("removing a photo takes it off the list", dropped.status === 204 && afterDrop.photos?.length === 0);
    const importAuth = { authorization: `Bearer ${PHOTOS_TOKEN}` };
    check("the importer needs its own token (the device cookie isn't one)", (await req("/api/photos/import", { headers: cookie })).status === 401);
    const impState = await (await req("/api/photos/import", { headers: importAuth })).json();
    check("the importer is told which photos were removed", impState.removed?.includes(addedPhoto.id) && impState.have?.length === 0);
    const reimport = await (await req(`/api/photos/import/${addedPhoto.id}`, { method: "PUT", headers: importAuth, body: jpeg(1) })).json();
    check("the importer can't put a removed photo back", reimport.status === "removed");
    const newId = "ab".repeat(16);
    const imported = await req(`/api/photos/import/${newId}`, { method: "PUT", headers: importAuth, body: jpeg(2) });
    const again = await (await req(`/api/photos/import/${newId}`, { method: "PUT", headers: importAuth, body: jpeg(2) })).json();
    check("the importer adds a photo once", imported.status === 201 && again.status === "exists");
    check("the import token opens nothing else", (await req("/api/photos", { headers: importAuth })).status === 401);
    // Mission Control's notifications: its token posts the list, a paired device reads it.
    const officeAuth = { authorization: `Bearer ${OFFICE_TOKEN}`, "content-type": "application/json" };
    const longTitle = "T".repeat(200);
    const sent = await req("/api/office/notifications", {
      method: "POST",
      headers: officeAuth,
      body: JSON.stringify({
        schema: 1,
        generated_at: new Date().toISOString(),
        notifications: [
          { id: "a", title: "Older", level: "info", at: "2026-12-14T10:00:00Z", secret: "MARKER-EXTRA" },
          { id: "b", title: longTitle, body: "line\nbreak", level: "urgent", at: "2026-12-14T11:00:00Z" },
          { id: "c", title: "Unknown level", level: "loud", at: "2026-12-14T12:00:00Z" },
          ...Array.from({ length: 30 }, (_, i) => ({ id: `n${i}`, title: `n${i}`, level: "info", at: "2026-12-13T00:00:00Z" })),
        ],
      }),
    });
    check("Mission Control's token posts its notifications", sent.status === 204, String(sent.status));
    const noteRead = await req("/api/office/notifications", { headers: cookie });
    const notes = await noteRead.json();
    check(
      "notifications: newest first, at most 20, title cut to 80, one line, unknown fields and levels dropped",
      noteRead.status === 200 && notes.configured === true && notes.notifications.length === 20 &&
        notes.notifications[0].id === "b" && notes.notifications[0].title.length <= 80 &&
        notes.notifications[0].body === "line break" && !JSON.stringify(notes).includes("MARKER-EXTRA") &&
        !notes.notifications.some((n) => n.id === "c"),
      JSON.stringify(notes).slice(0, 300),
    );
    check("notifications need a paired device to read", (await req("/api/office/notifications")).status === 401);
    check(
      "the device cookie can't post notifications",
      (await req("/api/office/notifications", { method: "POST", headers: { ...cookie, "content-type": "application/json" }, body: "{}" })).status === 401,
    );
    check(
      "the Office token can't read them back",
      (await req("/api/office/notifications", { headers: { authorization: `Bearer ${OFFICE_TOKEN}` } })).status === 401,
    );
    const wrongSchema = await req("/api/office/notifications", { method: "POST", headers: officeAuth, body: JSON.stringify({ schema: 2, generated_at: new Date().toISOString(), notifications: [] }) });
    check("a notification list of an unknown schema is refused", wrongSchema.status === 400);
    // Packages (spec D19): the home server's token posts the list, a paired device reads it.
    const parcelAuth = { authorization: `Bearer ${PACKAGES_TOKEN}`, "content-type": "application/json" };
    const parcelEmpty = await (await req("/api/packages", { headers: cookie })).json();
    check("packages: configured, nothing held before the first push", parcelEmpty.configured === true && parcelEmpty.packages.length === 0 && parcelEmpty.receivedAt === null);
    const parcelSent = await req("/api/packages", {
      method: "POST",
      headers: parcelAuth,
      body: JSON.stringify({
        schema: 1,
        generated_at: new Date().toISOString(),
        packages: [
          { id: "p1", carrier: "ups", status: "out_for_delivery", expected: "2026-12-15", expected_end: null, delivered_at: null, store: null, item: "MARKER-ITEM" },
          { id: "p2", carrier: "usps", status: "shipped", expected: "2026-12-16", expected_end: "2026-12-18", delivered_at: null, store: "S".repeat(90) },
          { id: "p3", carrier: "pigeon", status: "shipped" },
          { id: "p4", carrier: "fedex", status: "lost" },
          { id: "bad id!", carrier: "ups", status: "shipped" },
          { id: "p5", carrier: "amazon", status: "delivered", expected: "Tuesday", delivered_at: "2026-12-14T15:00:00Z" },
          ...Array.from({ length: 30 }, (_, i) => ({ id: `x${i}`, carrier: "other", status: "ordered" })),
        ],
      }),
    });
    check("the packages token posts the list", parcelSent.status === 204, String(parcelSent.status));
    const parcels = await (await req("/api/packages", { headers: cookie })).json();
    const p2 = parcels.packages?.find((p) => p.id === "p2");
    const p5 = parcels.packages?.find((p) => p.id === "p5");
    check(
      "packages: known fields only, unknown carriers/statuses/ids dropped, at most 20, store cut to 40",
      parcels.packages.length === 20 && !JSON.stringify(parcels).includes("MARKER-ITEM") &&
        !parcels.packages.some((p) => ["p3", "p4"].includes(p.id)) && p2?.expectedEnd === "2026-12-18" &&
        p2.store.length <= 40 && p5?.expected === null && p5.deliveredAt === "2026-12-14T15:00:00.000Z",
      JSON.stringify(parcels).slice(0, 300),
    );
    check("packages need a paired device to read", (await req("/api/packages")).status === 401);
    check(
      "the device cookie can't post packages",
      (await req("/api/packages", { method: "POST", headers: { ...cookie, "content-type": "application/json" }, body: "{}" })).status === 401,
    );
    check("the packages token can't read them back", (await req("/api/packages", { headers: { authorization: `Bearer ${PACKAGES_TOKEN}` } })).status === 401);
    check("the Office token can't post packages", (await req("/api/packages", { method: "POST", headers: officeAuth, body: "{}" })).status === 401);
    const parcelSchema = await req("/api/packages", { method: "POST", headers: parcelAuth, body: JSON.stringify({ schema: 2, generated_at: new Date().toISOString(), packages: [] }) });
    check("a packages summary of an unknown schema is refused", parcelSchema.status === 400);
    const own = await (await req("/api/allowance?viewer=lincoln", { headers: cookie })).json();
    check("wall: a kid's lens reads their own balance", own.balance?.cents === 1250 && own.balance.source === "manual");
    const sibling = await (await req("/api/allowance?viewer=ollie", { headers: cookie })).json();
    check("wall: a sibling's lens never gets the other kid's", sibling.balance?.memberKey === "ollie" && sibling.balance.cents === null);
    const adultView = await (await req("/api/allowance?viewer=maryann", { headers: cookie })).json();
    check("wall: an adult's lens gets no amounts without the PIN", adultView.balance === null);
    const status0 = await (await req("/api/allowance", { headers: cookie })).json();
    check("wall: no PIN yet, and no amounts without a viewer", status0.pinSet === false && status0.balance === null);
    const noPin = await jsonPost("/api/allowance/unlock", "POST", { pin: "1234" });
    check("wall: unlock before a PIN exists → 409", noPin.status === 409);
    const shortPin = await jsonPost("/api/allowance/pin", "POST", { next: "12" });
    check("wall: a too-short PIN → 400", shortPin.status === 400);
    const madePin = await jsonPost("/api/allowance/pin", "POST", { next: "4821" });
    check("wall: first PIN is created", madePin.status === 200);
    const rePin = await jsonPost("/api/allowance/pin", "POST", { next: "9999" });
    check("wall: changing the PIN needs the current one", rePin.status === 403);
    const wrong = await jsonPost("/api/allowance/unlock", "POST", { pin: "0000" });
    check("wall: wrong PIN → 403", wrong.status === 403);
    const wrongPut = await jsonPost("/api/allowance", "PUT", { pin: "0000", memberKey: "ollie", amount: "100" });
    check("wall: wrong PIN can't set a balance", wrongPut.status === 403);
    const unlocked = await jsonPost("/api/allowance/unlock", "POST", { pin: "4821" });
    check("wall: right PIN lists both kids", unlocked.status === 200 && (await unlocked.json()).balances.length === 2);
    const put = await jsonPost("/api/allowance", "PUT", { pin: "4821", memberKey: "ollie", amount: "7" });
    check("wall: right PIN sets a balance", put.status === 200 && (await put.json()).balances.find((b) => b.memberKey === "ollie").cents === 700);
    const cleared = await jsonPost("/api/allowance", "PUT", { pin: "4821", memberKey: "ollie", amount: "" });
    check("wall: an empty amount clears it", cleared.status === 200 && (await cleared.json()).balances.find((b) => b.memberKey === "ollie").cents === null);
    const noCookie = await req("/api/allowance?viewer=lincoln");
    check("wall: allowance without the device cookie → 401", noCookie.status === 401);
    // Four more wrong PINs (two above) trip the limit; then even the right one waits.
    for (let i = 0; i < 4; i++) await jsonPost("/api/allowance/unlock", "POST", { pin: "0000" });
    const lockedOut = await jsonPost("/api/allowance/unlock", "POST", { pin: "4821" });
    check("wall: too many wrong PINs → 429", lockedOut.status === 429);

    const sched = await req("/api/schedule?week=2026-11-16", { headers: cookie });
    check("wall: GET /api/schedule → 200", sched.status === 200 && (await sched.json()).weekStart === "2026-11-16");
    const card = await req("/api/meals/nope", { headers: cookie });
    check("wall: GET /api/meals/[id] → 200", card.status === 200);
    const wallPlan = (await (await req("/api/meals", { headers: cookie })).json()).meals.map((m) => m.entryId);
    const moved = await jsonPost("/api/meals/order", "PUT", { entryIds: [wallPlan[2], wallPlan[0], wallPlan[1]] });
    const wallAfter = (await (await req("/api/meals", { headers: cookie })).json()).meals.map((m) => m.entryId);
    check("wall: PUT /api/meals/order → 204 and the plan reads back in the new order",
      moved.status === 204 && wallAfter.slice(0, 3).join() === [wallPlan[2], wallPlan[0], wallPlan[1]].join(), JSON.stringify(wallAfter));
    const stale = await jsonPost("/api/meals/order", "PUT", { entryIds: ["e-999"] });
    check("wall: reordering an entry that left the plan → 409", stale.status === 409);
    const noIds = await jsonPost("/api/meals/order", "PUT", { entryIds: [] });
    check("wall: an empty order → 400", noIds.status === 400);
    const anonOrder = await req("/api/meals/order", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ entryIds: wallPlan }) });
    check("wall: reordering without the device cookie → 401", anonOrder.status === 401);
    await jsonPost("/api/meals/order", "PUT", { entryIds: wallPlan });

    // The Lights page (mock lights keep their changes in memory).
    const lightsRes = await req("/api/lights", { headers: cookie });
    const lightsBody = await lightsRes.json();
    const all = lightsBody.lights ?? [];
    check("wall: GET /api/lights lists the mock lights", lightsRes.status === 200 && lightsBody.configured === true && all.length === 12);
    const tree = all.find((l) => l.name === "Christmas Lights");
    check("wall: a plug named as a light is a light that only switches",
      tree && tree.model === "H5083" && tree.on === true && tree.brightness === null &&
      tree.can.brightness === false && tree.can.color === false && tree.can.kelvin === null);
    check("wall: a plug that isn't named as a light is left out", !all.some((l) => l.name === "Fish Tank"));
    check("wall: the Christmas lights are in the living room, with the light named for it",
      tree?.room === "Living room" && all.filter((l) => l.room === "Living room").map((l) => l.name).join() === "Living room light,Christmas Lights");
    const treeOff = await (await jsonPost("/api/lights", "POST", { lights: [tree.id], power: false })).json();
    check("wall: the Christmas lights switch off on their own",
      treeOff.failed.length === 0 && treeOff.lights.find((l) => l.id === tree.id).on === false &&
      treeOff.lights.find((l) => l.name === "Living room light").on === true);
    const treeDim = await jsonPost("/api/lights", "POST", { lights: [tree.id], brightness: 50 });
    check("wall: lights on a plug can't be dimmed → 400", treeDim.status === 400 && /can't do that/.test((await treeDim.json()).error));
    const roomDim = await (await jsonPost("/api/lights", "POST", { lights: all.filter((l) => l.room === "Living room").map((l) => l.id), brightness: 60 })).json();
    check("wall: dimming their room dims the light that can and names the one that can't",
      roomDim.lights.find((l) => l.name === "Living room light").brightness === 60 &&
      roomDim.failed.length === 1 && roomDim.failed[0].name === "Christmas Lights" &&
      roomDim.lights.find((l) => l.id === tree.id).on === false);
    const bedroom = all.filter((l) => l.room === "Master Bedroom");
    check("wall: lights are grouped into rooms by name", bedroom.length === 3);
    const hall = all.find((l) => l.name === "Hallway");
    check("wall: an unreachable light is offline", hall && hall.online === false);
    const offRes = await jsonPost("/api/lights", "POST", { lights: bedroom.map((l) => l.id), power: false });
    const offBody = await offRes.json();
    check("wall: switching a room off", offRes.status === 200 &&
      offBody.lights.filter((l) => l.room === "Master Bedroom").every((l) => l.on === false) && offBody.failed.length === 0);
    const dim = await (await jsonPost("/api/lights", "POST", { lights: [bedroom[0].id], brightness: 35 })).json();
    const dimmed = dim.lights.find((l) => l.id === bedroom[0].id);
    check("wall: brightness sets the level and turns the light on", dimmed.brightness === 35 && dimmed.on === true);
    const warm = await (await jsonPost("/api/lights", "POST", { lights: [bedroom[0].id], kelvin: 1500 })).json();
    const warmed = warm.lights.find((l) => l.id === bedroom[0].id);
    check("wall: a white is kept inside the light's range", warmed.kelvin === 2000 && warmed.rgb === null);
    const red = await (await jsonPost("/api/lights", "POST", { lights: [bedroom[0].id], rgb: [255, 0, 0] })).json();
    const reddened = red.lights.find((l) => l.id === bedroom[0].id);
    check("wall: a color replaces the white", reddened.rgb?.join(",") === "255,0,0" && reddened.kelvin === null);
    const withHall = await (await jsonPost("/api/lights", "POST", { lights: "all", power: true })).json();
    check("wall: all on reports the offline light as failed",
      withHall.failed.length === 1 && withHall.failed[0].name === "Hallway" &&
      withHall.lights.filter((l) => l.online).every((l) => l.on));
    const twoChanges = await jsonPost("/api/lights", "POST", { lights: "all", power: true, brightness: 50 });
    check("wall: two changes at once → 400", twoChanges.status === 400);
    const badLevel = await jsonPost("/api/lights", "POST", { lights: "all", brightness: 0 });
    check("wall: brightness 0 → 400", badLevel.status === 400);
    const badColor = await jsonPost("/api/lights", "POST", { lights: "all", rgb: [300, 0, 0] });
    check("wall: a color out of range → 400", badColor.status === 400);
    const unknown = await jsonPost("/api/lights", "POST", { lights: ["nope"], power: true });
    check("wall: an unknown light → 404", unknown.status === 404);
    const lightsNoCookie = await req("/api/lights");
    check("wall: lights without the device cookie → 401", lightsNoCookie.status === 401);

    // Modes, the bar's whole-house switch and the schedules.
    const relax = await (await jsonPost("/api/lights/mode", "POST", { action: "relax" })).json();
    const relaxed = relax.lights.filter((l) => l.online && l.can.brightness);
    check("wall: relax mode dims every light to a warm white",
      relax.done === "relax" && relax.mode?.mode === "relax" && relax.failed.length === 0 &&
      relaxed.every((l) => l.on && l.brightness === 35 && l.kelvin === Math.max(2700, l.can.kelvin[0])));
    check("wall: a mode leaves the offline light out", relax.lights.find((l) => l.name === "Hallway").online === false);
    const bedtime = await (await jsonPost("/api/lights/mode", "POST", { action: "bedtime" })).json();
    check("wall: bedtime mode dims every light to 30% warm white",
      bedtime.done === "bedtime" && bedtime.mode?.mode === "bedtime" && bedtime.failed.length === 0 &&
      bedtime.lights.filter((l) => l.online && l.can.brightness).every((l) => l.on && l.brightness === 30 && l.kelvin === Math.max(2700, l.can.kelvin[0])));
    const party = await (await jsonPost("/api/lights/mode", "POST", { action: "party", rooms: ["Master Bedroom"] })).json();
    check("wall: a dance party in one room uses the lights' own scene",
      party.failed.length === 0 && party.lights.filter((l) => l.room === "Master Bedroom").every((l) => l.on && l.rgb === null && l.kelvin === null));
    const cached = await (await req("/api/lights?cached=1", { headers: cookie })).json();
    check("wall: the cached read answers like the full one", cached.configured === true && cached.lights.length === 12);
    const toggledOff = await (await jsonPost("/api/lights/mode", "POST", { action: "toggle" })).json();
    check("wall: the switch with lights on turns everything off",
      toggledOff.done === "off" && toggledOff.lights.filter((l) => l.online).every((l) => !l.on) && toggledOff.mode === null);
    const toggledOn = await (await jsonPost("/api/lights/mode", "POST", { action: "toggle" })).json();
    check("wall: the switch with everything off turns it all on", toggledOn.done === "on" && toggledOn.lights.filter((l) => l.online).every((l) => l.on));
    check("wall: an unknown mode → 400", (await jsonPost("/api/lights/mode", "POST", { action: "disco" })).status === 400);
    check("wall: a room with no lights → 404", (await jsonPost("/api/lights/mode", "POST", { action: "on", rooms: ["Attic"] })).status === 404);
    check("wall: modes without the device cookie → 401", (await req("/api/lights/mode", { method: "POST", body: "{}" })).status === 401);

    // What a mode does, changed by the family (2026-12-30).
    const usual = (await (await req("/api/lights/modes", { headers: cookie })).json()).modes;
    check("wall: the usual modes until someone changes them", usual?.relax?.everywhere?.brightness === 35 && usual.relax.plugs === "on" && usual.work.everywhere.kelvin === 5000);
    const byName = (name) => all.find((l) => l.name === name).id;
    const mine = {
      everywhere: { power: "on", brightness: 60, kelvin: 3500, rgb: null },
      plugs: "off",
      lights: {
        [byName("Dining Room 1")]: { power: "off", brightness: 60, kelvin: 3500, rgb: null },
        [byName("Living room light")]: { power: "on", brightness: 15, kelvin: null, rgb: [255, 0, 0] },
        [byName("Bathroom")]: { power: "leave", brightness: 60, kelvin: 3500, rgb: null },
      },
    };
    await jsonPost("/api/lights/mode", "POST", { action: "relax" });
    const savedMode = await jsonPost("/api/lights/modes", "PUT", { mode: "relax", setup: mine });
    check("wall: a mode's setup is saved, the others stay", savedMode.status === 200 &&
      JSON.stringify((await savedMode.json()).modes) === JSON.stringify({ ...usual, relax: mine }));
    const unmoved = await (await req("/api/lights", { headers: cookie })).json();
    check("wall: saving a mode moves no light, and the house isn't in it any more",
      unmoved.mode === null && unmoved.lights.find((l) => l.name === "Dining Room 1").on);
    const ours = await (await jsonPost("/api/lights/mode", "POST", { action: "relax" })).json();
    const lamp = (name) => ours.lights.find((l) => l.name === name);
    check("wall: the mode then does what was set, light by light",
      !lamp("Dining Room 1").on && !lamp("Christmas Lights").on &&
      lamp("Dining Room 2").on && lamp("Dining Room 2").brightness === 60 && lamp("Dining Room 2").kelvin === 3500 &&
      lamp("Living room light").brightness === 15 && lamp("Living room light").rgb?.join() === "255,0,0" &&
      lamp("Bathroom").on && lamp("Bathroom").brightness === 35, JSON.stringify(ours.lights));
    for (const [what, body] of [
      ["an unknown mode", { mode: "disco", setup: mine }],
      ["a brightness of 0", { mode: "work", setup: { ...mine, everywhere: { ...mine.everywhere, brightness: 0 } } }],
      ["both a white and a color", { mode: "work", setup: { ...mine, everywhere: { ...mine.everywhere, rgb: [1, 2, 3] } } }],
      ["no setup at all", { mode: "work" }],
    ]) check(`wall: ${what} → 400`, (await jsonPost("/api/lights/modes", "PUT", body)).status === 400);
    check("wall: changing a mode without the device cookie → 401", (await req("/api/lights/modes", { method: "PUT", body: "{}" })).status === 401);
    const back = await (await jsonPost("/api/lights/modes", "PUT", { mode: "relax", setup: null })).json();
    check("wall: a mode goes back to the usual", JSON.stringify(back.modes) === JSON.stringify(usual));
    await jsonPost("/api/lights/mode", "POST", { action: "on" });

    const badSchedule = await jsonPost("/api/lights/schedules", "PUT", { schedules: [{ at: "25:00", days: [1], action: "on", rooms: "all" }] });
    check("wall: a schedule at 25:00 → 400", badSchedule.status === 400);
    const noDays = await jsonPost("/api/lights/schedules", "PUT", { schedules: [{ at: "07:00", days: [], action: "on", rooms: "all" }] });
    check("wall: a schedule with no days → 400", noDays.status === 400);
    // One due this very minute, household time: the server runs it on its own within ~20 s.
    // (Not saved in a minute's last seconds: saved after its minute has passed, it waits for tomorrow.)
    if (new Date().getSeconds() > 52) await new Promise((r) => setTimeout(r, 9000));
    const clockAt = (when) => {
      const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: TEST_ENV.HOUSEHOLD_TIMEZONE, hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
        .formatToParts(when).map((x) => [x.type, x.value]));
      return `${parts.hour}:${parts.minute}`;
    };
    const at = clockAt(new Date());
    const everyDay = [0, 1, 2, 3, 4, 5, 6];
    const savedSchedules = await (await jsonPost("/api/lights/schedules", "PUT", { schedules: [
      { at, days: everyDay, action: "off", rooms: ["Dining Room"], enabled: true },
      // Saved, not due today: bedtime is a schedule's action too.
      { at: clockAt(new Date(Date.now() - 2 * 60_000)), days: everyDay, action: "bedtime", rooms: "all", enabled: false },
      // Two minutes ago: inside the window a restart catches up on, but a save is not a restart.
      { at: clockAt(new Date(Date.now() - 2 * 60_000)), days: everyDay, action: "off", rooms: ["Master Bedroom"], enabled: true },
    ] })).json();
    check("wall: a schedule is saved with an id", savedSchedules.schedules?.length === 3 && typeof savedSchedules.schedules[0].id === "string");
    const listedSchedules = await (await req("/api/lights/schedules", { headers: cookie })).json();
    check("wall: GET /api/lights/schedules lists it", listedSchedules.schedules?.[0]?.at === at);
    let ranOff = false;
    for (let i = 0; i < 30 && !ranOff; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      const now = await (await req("/api/lights", { headers: cookie })).json();
      ranOff = now.lights.filter((l) => l.room === "Dining Room").every((l) => !l.on) && now.lights.find((l) => l.name === "Living room light").on;
    }
    check("wall: the server runs a due schedule by itself, only in its rooms", ranOff);
    const afterRun = await (await req("/api/lights", { headers: cookie })).json();
    check("wall: a schedule saved after its minute has passed waits for tomorrow",
      afterRun.lights.filter((l) => l.room === "Master Bedroom" && l.online).every((l) => l.on));
    await jsonPost("/api/lights/schedules", "PUT", { schedules: [] });
  }

  console.log("Refresh, expiry, revocation");
  {
    const r1 = await exchange({ grant_type: "refresh_token", client_id: clientId, refresh_token: refresh });
    check("refresh → new pair", r1.res.status === 200 && r1.json.refresh_token && r1.json.refresh_token !== refresh);
    const r2 = await exchange({ grant_type: "refresh_token", client_id: clientId, refresh_token: refresh });
    check("the old refresh token is refused after rotation", r2.json?.error === "invalid_grant");
    const otherClient = await exchange({ grant_type: "refresh_token", client_id: conf.json.client_id,
      client_secret: conf.json.client_secret, refresh_token: r1.json.refresh_token });
    check("another client can't use the refresh token", otherClient.json?.error === "invalid_grant");
    access = r1.json.access_token;
    refresh = r1.json.refresh_token;
    check("the new access token works", (await rpc(access, "ping")).res.status === 200);

    const cid = createHash("sha256").update(clientId).digest("base64url").slice(0, 22);
    const expired = forge("access", "hat", { cid, fam: "x", sc: "mcp", aud: RESOURCE, exp: Math.floor(Date.now() / 1000) - 5 });
    const ex = await rpc(expired, "ping");
    const www = ex.res.headers.get("www-authenticate") ?? "";
    check("expired token → 401 with invalid_token and resource_metadata",
      ex.res.status === 401 && www.includes('error="invalid_token"') && www.includes("resource_metadata="));
    const wrongAud = forge("access", "hat", { cid, fam: "y", sc: "mcp", aud: "https://elsewhere/api/mcp", exp: Math.floor(Date.now() / 1000) + 600 });
    check("token for another resource → 401", (await rpc(wrongAud, "ping")).res.status === 401);

    const rev = await req("/api/oauth/revoke", form({ client_id: clientId, token: refresh }));
    check("revoke → 200", rev.status === 200);
    check("revoked connection's access token → 401", (await rpc(access, "ping")).res.status === 401);
    const r3 = await exchange({ grant_type: "refresh_token", client_id: clientId, refresh_token: refresh });
    check("revoked connection's refresh token → invalid_grant", r3.json?.error === "invalid_grant");
  }

  console.log("Password rate limit");
  {
    const { challenge: c } = pkce();
    let last = "";
    for (let i = 0; i < 6; i++) {
      const page = await openConsent(authorizeQuery(clientId, LOCAL_REDIRECT, c));
      last = await (await submitConsent(page, { decision: "allow", password: `wrong-${i}` })).text();
    }
    check("too many wrong passwords → told to wait", last.includes("Too many wrong tries"));
    const page = await openConsent(authorizeQuery(clientId, LOCAL_REDIRECT, c));
    const blocked = await submitConsent(page, { decision: "allow", password: PASSWORD });
    check("even the right password waits out the limit", blocked.status === 400 && !blocked.headers.get("location"));
  }
}

try {
  if (!baseArg) {
    console.log(`Starting next dev on :${PORT} with mocks…`);
    await startServer();
  }
  await run();
} catch (err) {
  failures.push(`crashed: ${err.stack ?? err}`);
  console.error(err);
} finally {
  stopServer();
  if (DATA_DIR) rmSync(DATA_DIR, { recursive: true, force: true });
}

console.log(`\n${passed} passed, ${failures.length} failed`);
if (failures.length) {
  for (const f of failures) console.log(`  ✗ ${f}`);
  process.exit(1);
}
