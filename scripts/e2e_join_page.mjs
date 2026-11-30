#!/usr/bin/env node
/**
 * End-to-end proof of the public /join/ page (T-038) against the REAL stack. Not run in CI.
 *
 * Starts, on free local ports and in a temporary directory:
 *   - a real `livekit-server` (v1.13.11) with webhooks pointing at the API and room.auto_create=false,
 *   - a tiny OpenAI-compatible fake (TTS only), then the REAL agent worker using it (--with-agent),
 *   - `voicelab-api` serving `admin/out/` (so `pnpm build` must have been run), SQLite in the temp dir,
 *   - static servers that serve `admin/out/` from other origins (CORS, insecure context checks),
 * then drives headless Chromium (fake microphone) through the scenarios below and prints PASS/FAIL.
 * Everything it starts is stopped at the end (only the processes this script started).
 *
 * Options: --with-agent (real agent worker), --only=AE (run only scenarios A and E).
 *
 * Usage (from the repository root):
 *   cd admin && pnpm build && cd ..
 *   (cd backend && uv sync --frozen)
 *   LIVEKIT_SERVER_BIN=/path/to/livekit-server node scripts/e2e_join_page.mjs [--with-agent] [--keep-logs]
 *
 * Environment: LIVEKIT_SERVER_BIN (required), PLAYWRIGHT_MODULE (default /opt/node-tools/node_modules/playwright),
 * BACKEND_PYTHON (default backend/.venv/bin/python), E2E_DIR (default: a fresh temp directory).
 * Nothing secret is printed: keys are random per run and only used locally.
 */

import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { createServer } from "node:http";
import { createServer as createNetServer } from "node:net";
import { createHmac, randomBytes } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync, createReadStream, statSync } from "node:fs";
import { networkInterfaces, tmpdir } from "node:os";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const WITH_AGENT = process.argv.includes("--with-agent");
const PLAYWRIGHT = process.env.PLAYWRIGHT_MODULE ?? "/opt/node-tools/node_modules/playwright";
const LK_BIN = process.env.LIVEKIT_SERVER_BIN;
const PYTHON = process.env.BACKEND_PYTHON ?? join(ROOT, "backend/.venv/bin/python");
const OUT_DIR = join(ROOT, "admin/out");
const DIR = process.env.E2E_DIR ?? mkdtempSync(join(tmpdir(), "join-e2e-"));
mkdirSync(DIR, { recursive: true });

if (!LK_BIN || !existsSync(LK_BIN)) throw new Error("LIVEKIT_SERVER_BIN must point to a livekit-server binary");
if (!existsSync(join(OUT_DIR, "join/index.html"))) throw new Error("admin/out/join/index.html missing: run `pnpm build` in admin/");
const { chromium } = createRequire(import.meta.url)(PLAYWRIGHT);

// ---------------------------------------------------------------- process management

const children = [];
function start(name, cmd, args, env, logFile) {
  const log = join(DIR, logFile ?? `${name}.log`);
  const child = spawn(cmd, args, {
    env: { ...process.env, NO_PROXY: "127.0.0.1,localhost", no_proxy: "127.0.0.1,localhost", HTTPS_PROXY: "", HTTP_PROXY: "", https_proxy: "", http_proxy: "", ALL_PROXY: "", all_proxy: "", ...env },
    detached: true, // own process group: only this group is killed at the end
    stdio: ["ignore", "pipe", "pipe"],
  });
  const chunks = [];
  const keep = (b) => { chunks.push(b); if (chunks.length > 4000) chunks.shift(); };
  child.stdout.on("data", keep);
  child.stderr.on("data", keep);
  child.on("exit", () => writeFileSync(log, Buffer.concat(chunks)));
  children.push({ name, child, log, chunks });
  return { child, text: () => Buffer.concat(chunks).toString() };
}

async function stopAll() {
  for (const { child } of children.reverse()) {
    if (child.exitCode === null) { try { process.kill(-child.pid, "SIGTERM"); } catch { /* gone */ } }
  }
  await new Promise((r) => setTimeout(r, 1500));
  for (const { child } of children) {
    if (child.exitCode === null) { try { process.kill(-child.pid, "SIGKILL"); } catch { /* gone */ } }
  }
}

function freePort() {
  return new Promise((ok, fail) => {
    const s = createNetServer();
    s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); });
    s.on("error", fail);
  });
}

async function waitFor(fn, what, ms = 30000) {
  const end = Date.now() + ms;
  let last;
  while (Date.now() < end) {
    try { const v = await fn(); if (v) return v; } catch (e) { last = e; }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`timeout waiting for ${what}${last ? `: ${last.message}` : ""}`);
}

// ---------------------------------------------------------------- results

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok: Boolean(ok), detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail && !ok ? `  -> ${detail}` : ""}`);
}

// ---------------------------------------------------------------- stack

const LK_KEY = "devkey";
const LK_SECRET = randomBytes(24).toString("hex"); // 48 chars, random per run
const ADMIN_KEY = randomBytes(24).toString("hex");
const ports = {};
let apiBase;
let dbPath;

async function startStack() {
  for (const n of ["lk", "lkTcp", "lkUdp", "api", "fake", "cors", "cors2", "insecure"]) ports[n] = await freePort();
  apiBase = `http://localhost:${ports.api}`;
  dbPath = join(DIR, "e2e.db");
  writeFileSync(join(DIR, "livekit.yaml"), [
    `port: ${ports.lk}`,
    "log_level: info",
    "rtc:",
    `  tcp_port: ${ports.lkTcp}`,
    `  udp_port: ${ports.lkUdp}`,
    "  use_external_ip: false",
    "  node_ip: 127.0.0.1",
    "room:",
    "  auto_create: false",
    "keys:",
    `  ${LK_KEY}: ${LK_SECRET}`,
    "webhook:",
    `  api_key: ${LK_KEY}`,
    "  urls:",
    `    - http://127.0.0.1:${ports.api}/webhooks/livekit`,
    "",
  ].join("\n"));
  start("livekit", LK_BIN, ["--config", join(DIR, "livekit.yaml")], {});
  await waitFor(async () => (await fetch(`http://127.0.0.1:${ports.lk}`)).ok, "livekit-server");

  const provider = `http://127.0.0.1:${ports.fake}/v1`;
  const common = {
    LIVEKIT_URL: `ws://127.0.0.1:${ports.lk}`,
    LIVEKIT_PUBLIC_URL: `ws://127.0.0.1:${ports.lk}`,
    LIVEKIT_API_KEY: LK_KEY,
    LIVEKIT_API_SECRET: LK_SECRET,
    DATABASE_URL: `sqlite+aiosqlite:///${dbPath}`,
    LLM_BASE_URL: provider, LLM_MODEL: "m", LLM_API_KEY: "fake-llm-key-000000",
    STT_BASE_URL: provider, STT_MODEL: "m", STT_API_KEY: "fake-stt-key-000000",
    TTS_BASE_URL: provider, TTS_MODEL: "m", TTS_VOICE: "v", TTS_API_KEY: "fake-tts-key-000000",
  };
  start("fake-provider", PYTHON, [join(ROOT, "scripts/e2e_join_fake_provider.py"), String(ports.fake)], {});
  await waitFor(async () => (await fetch(`http://127.0.0.1:${ports.fake}/x`)).status === 404, "fake provider");

  start("api", join(dirname(PYTHON), "voicelab-api"), [], {
    ...common,
    APP_ENV: "dev",
    ADMIN_API_KEY: ADMIN_KEY,
    PUBLIC_BASE_URL: apiBase,
    ADMIN_DIST_DIR: OUT_DIR,
    API_HOST: "127.0.0.1",
    API_PORT: String(ports.api),
    CORS_ORIGINS: `http://localhost:${ports.cors}`,
    TRUSTED_PROXY_IPS: "",
  });
  await waitFor(async () => (await fetch(`${apiBase}/readyz`)).ok, "API readyz");

  if (WITH_AGENT) {
    const agent = start("agent", PYTHON, ["-m", "voicelab.agent.worker", "dev", "--no-reload"], common);
    await waitFor(() => /registered worker/i.test(agent.text()), "agent worker registration", 90000);
  }
}

async function api(path, { method = "GET", body, admin = true } = {}) {
  const headers = { "content-type": "application/json" };
  if (admin) headers.authorization = `Bearer ${ADMIN_KEY}`;
  const res = await fetch(`${apiBase}${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined });
  return { status: res.status, headers: res.headers, json: res.headers.get("content-type")?.includes("json") ? await res.json() : undefined };
}

async function createCall() {
  const r = await api("/v1/calls", { method: "POST", body: { channel: "web", user_id: "web-dev-user", reason: "essai e2e" } });
  if (r.status !== 201) throw new Error(`createCall ${r.status}`);
  const url = new URL(r.json.join_url);
  return { id: r.json.id, joinUrl: r.json.join_url, key: url.searchParams.get("k"), roomName: `call-${r.json.id}` };
}

const getCall = async (id) => (await api(`/v1/calls/${id}`)).json;
const waitStatus = (id, status, ms = 20000) => waitFor(async () => (await getCall(id)).status === status && (await getCall(id)), `call ${id} -> ${status}`, ms);

function mintToken({ identity, room, agent = false, publish = true }) {
  const b64 = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const payload = {
    iss: LK_KEY, sub: identity, nbf: now - 10, exp: now + 300,
    video: { room, roomJoin: true, canSubscribe: true, canPublish: publish, canPublishSources: publish ? ["microphone"] : undefined, canPublishData: !publish, ...(agent ? { agent: true } : {}) },
  };
  const head = b64({ alg: "HS256", typ: "JWT" });
  const body = b64(payload);
  const sig = createHmac("sha256", LK_SECRET).update(`${head}.${body}`).digest("base64url");
  return `${head}.${body}.${sig}`;
}

// ---------------------------------------------------------------- static servers (other origins)

const MIME = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".txt": "text/plain", ".svg": "image/svg+xml" };
function serveOut(port, host) {
  const server = createServer((req, res) => {
    const url = new URL(req.url, "http://x");
    if (url.pathname === "/config.json") {
      res.setHeader("content-type", "application/json");
      res.end(JSON.stringify({ apiBaseUrl: apiBase }));
      return;
    }
    let file = join(OUT_DIR, decodeURIComponent(url.pathname));
    if (!file.startsWith(OUT_DIR)) { res.statusCode = 403; res.end(); return; }
    if (existsSync(file) && statSync(file).isDirectory()) file = join(file, "index.html");
    if (!existsSync(file)) { res.statusCode = 404; res.end("not found"); return; }
    res.setHeader("content-type", MIME[extname(file)] ?? "application/octet-stream");
    createReadStream(file).pipe(res);
  });
  return new Promise((ok) => server.listen(port, host, () => ok(server)));
}

// ---------------------------------------------------------------- page helpers

const INIT = `
  (() => {
    window.__raf = new Set();
    const raf = window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (cb) => { const id = raf((t) => { window.__raf.delete(id); cb(t); }); window.__raf.add(id); return id; };
    const caf = window.cancelAnimationFrame.bind(window);
    window.cancelAnimationFrame = (id) => { window.__raf.delete(id); caf(id); };
    window.__pcs = [];
    const PC = window.RTCPeerConnection;
    window.RTCPeerConnection = function (...a) { const pc = new PC(...a); window.__pcs.push(pc); return pc; };
    window.RTCPeerConnection.prototype = PC.prototype;
    Object.setPrototypeOf(window.RTCPeerConnection, PC);
  })();
`;

async function openPage(context, url, { secrets = [] } = {}) {
  const page = await context.newPage();
  await page.addInitScript(INIT);
  const rec = { console: [], requests: [], responses: [], websockets: [], secrets: [...secrets], token: undefined, js: new Map() };
  page.on("console", (m) => rec.console.push(`${m.type()}: ${m.text()}`));
  page.on("pageerror", (e) => rec.console.push(`pageerror: ${e.message}`));
  page.on("request", (r) => rec.requests.push({ url: r.url(), method: r.method(), headers: r.headers(), body: r.postData() }));
  page.on("websocket", (w) => rec.websockets.push(w.url()));
  page.on("response", async (r) => {
    rec.responses.push({ url: r.url(), status: r.status() });
    if (/\/v1\/calls\/[^/]+\/join$/.test(r.url()) && r.status() === 200) {
      try { rec.token = (await r.json()).token; } catch { /* ignore */ }
    }
    if (r.url().endsWith(".js")) { try { rec.js.set(r.url(), await r.text()); } catch { /* ignore */ } }
  });
  if (url) await page.goto(url);
  return { page, rec };
}

const joinPosts = (rec) => rec.requests.filter((r) => r.method === "POST" && /\/v1\/calls\/[^/]+\/join$/.test(r.url));
const btn = (page, name) => page.getByRole("button", { name, exact: true });
const heading = (page, name) => page.getByRole("heading", { name, exact: true });
const alerts = (page) => page.locator("main [role=alert]"); // Next adds its own empty route announcer alert
const alertText = async (page) => (await alerts(page).first().textContent({ timeout: 8000 })) ?? "";

async function noLeak(label, page, rec) {
  const secrets = [...rec.secrets, rec.token].filter(Boolean);
  const text = [rec.console.join("\n"), await page.content(), rec.requests.slice(1).map((r) => r.url).join("\n") /* the first request is the page load itself: it carries the link by definition */, rec.websockets.map((u) => u).join("\n").replace(/access_token=[^&\s]+/g, "access_token=<redacted>")].join("\n");
  const leaked = secrets.filter((s) => text.includes(s));
  const where = secrets.filter((x) => text.includes(x)).map((x) => [rec.console.some((c) => c.includes(x)) && "console", rec.requests.slice(1).some((r) => r.url.includes(x)) && "request-url", rec.websockets.some((w) => w.includes(x)) && "websocket"].filter(Boolean).join("+") || "dom");
  check(`${label}: key and token absent from console, DOM and URLs (the SDK's own websocket URL carries the token by design)`, leaked.length === 0, where.join(";"));
  const storage = await page.evaluate(() => ({ l: localStorage.length, s: sessionStorage.length })).catch(() => ({ l: 0, s: 0 }));
  check(`${label}: localStorage and sessionStorage empty`, storage.l === 0 && storage.s === 0, JSON.stringify(storage));
}

async function pcStats(page) {
  return page.evaluate(async () => {
    let inEnergy = 0, outBytes = 0, inBytes = 0;
    for (const pc of window.__pcs) {
      const stats = await pc.getStats();
      stats.forEach((s) => {
        if (s.type === "inbound-rtp" && s.kind === "audio") { inEnergy += s.totalAudioEnergy ?? 0; inBytes += s.bytesReceived ?? 0; }
        if (s.type === "outbound-rtp" && s.kind === "audio") outBytes += s.bytesSent ?? 0;
      });
    }
    return { inEnergy, inBytes, outBytes };
  });
}

const maxLevel = (page, ms) => page.evaluate(async (ms) => {
  const bar = document.querySelector('[data-testid="level-bar"]');
  let max = 0;
  const end = performance.now() + ms;
  while (performance.now() < end) {
    const m = /scaleX\(([\d.]+)\)/.exec(bar?.style.transform ?? "");
    max = Math.max(max, m ? Number(m[1]) : 0);
    await new Promise((r) => setTimeout(r, 40));
  }
  return max;
}, ms);

const BROWSER_ARGS = ["--no-sandbox", "--use-fake-device-for-media-stream"];

// ---------------------------------------------------------------- scenarios

async function scenarioHappyPath(browser) {
  console.log("\n# A. happy path (320 px, fake microphone, real agent: " + WITH_AGENT + ")");
  const call = await createCall();
  const ctx = await browser.newContext({ viewport: { width: 320, height: 640 }, permissions: ["microphone"] });
  const { page, rec } = await openPage(ctx, call.joinUrl, { secrets: [call.key] });
  await btn(page, "Rejoindre").waitFor();
  const u = new URL(page.url());
  check("A1 key removed from the address bar right after load", u.search === "" && u.hash === "" && !page.url().includes(call.key), page.url());
  check("A2 history keeps one entry for the page (replaceState, no extra entry)", (await page.evaluate(() => history.length)) === 2);
  check("A3 <meta name=referrer content=no-referrer>", (await page.locator('meta[name="referrer"]').getAttribute("content")) === "no-referrer");
  check("A4 lang=fr and no horizontal scroll at 320 px", (await page.evaluate(() => document.documentElement.lang === "fr" && document.documentElement.scrollWidth <= innerWidth)));
  const box = await btn(page, "Rejoindre").boundingBox();
  check("A5 touch target at least 44 px high", box && box.height >= 44, JSON.stringify(box));
  await page.waitForTimeout(2000);
  check("A6 NO request to /join before the click (2 s after load)", joinPosts(rec).length === 0);
  check("A7 call still ringing before the click", (await getCall(call.id)).status === "ringing");

  await btn(page, "Rejoindre").click();
  await heading(page, "Appel en cours").waitFor({ timeout: 25000 });
  const posts = joinPosts(rec);
  check("A8 exactly one exchange, no Authorization header, key only in the JSON body, no Referer", posts.length === 1 && !("authorization" in posts[0].headers) && !posts[0].headers.referer && posts[0].body === JSON.stringify({ key: call.key }) && !posts[0].url.includes(call.key), JSON.stringify({ n: posts.length, referer: posts[0]?.headers.referer, auth: posts[0]?.headers.authorization, body: posts[0]?.body?.length }));
  const active = await waitStatus(call.id, "active");
  check("A9 the API call becomes active (webhook participant_joined)", active.status === "active");
  check("A10 media websocket opened on the livekit_url (ws on a local http page)", rec.websockets.some((w) => w.startsWith(`ws://127.0.0.1:${ports.lk}/`)));
  const aria = await page.getByRole("status").textContent();
  if (WITH_AGENT) {
    await page.getByText("L'assistant est en ligne.").waitFor({ timeout: 30000 });
    await waitFor(async () => (await page.getByRole("log").textContent()).includes("Assistant"), "agent caption", 30000);
    const logText = await page.getByRole("log").textContent();
    check("A11 agent greeting captions rendered", /Assistant\s*:\s*\S+/.test(logText), logText.slice(0, 120));
    const stats = await waitFor(async () => { const s = await pcStats(page); return s.inEnergy > 0.005 ? s : null; }, "inbound audio energy", 30000).catch(() => pcStats(page));
    check("A12 the agent's spoken greeting reached the browser (inbound audio energy > 0)", stats.inEnergy > 0.005, JSON.stringify(stats));
  } else {
    check("A11 status line shown", aria.includes("Connecté"), aria);
  }
  await page.waitForTimeout(1500);
  check("A13 microphone audio is being sent (outbound bytes > 0)", (await pcStats(page)).outBytes > 0);
  const unmuted = await maxLevel(page, 4000);
  check("A14 level meter moves with the fake microphone", unmuted > 0.02, `max ${unmuted}`);

  await btn(page, "Couper le micro").click();
  await btn(page, "Réactiver le micro").waitFor();
  await page.waitForTimeout(300);
  const muted = await maxLevel(page, 1800);
  check("A15 mute: label switches and the meter drops to zero", muted === 0, `max ${muted}`);
  await btn(page, "Réactiver le micro").click();
  await btn(page, "Couper le micro").waitFor();
  check("A16 unmute works", (await maxLevel(page, 3500)) > 0.02);
  check("A17 no horizontal scroll while connected at 320 px", await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path: join(DIR, "join-connected-320.png") });

  // second tab with the same link: the key is spent
  const { page: tab2, rec: rec2 } = await openPage(ctx, call.joinUrl, { secrets: [call.key] });
  await btn(tab2, "Rejoindre").waitFor();
  await btn(tab2, "Rejoindre").click();
  const gone = await alertText(tab2);
  check("A18 same link in a second tab -> exact 410 message", gone === "Ce lien d'appel a expiré ou a déjà été utilisé. Demandez un nouvel appel.", gone);
  check("A19 no retry button after a refused key", (await btn(tab2, "Réessayer").count()) === 0 && (await btn(tab2, "Rejoindre").count()) === 0);
  check("A20 the first tab is unaffected (still connected)", (await heading(page, "Appel en cours").count()) === 1);
  await tab2.reload();
  await tab2.getByText("Ce lien d'appel est incomplet").waitFor();
  check("A21 reloading a cleaned page shows 'link incomplete' (the key lives in memory only)", true);
  check("A22 only the first tab ever called /join successfully", joinPosts(rec2).length === 1);
  await tab2.close();

  // chunk graph
  const jsTexts = [...rec.js.values()];
  const adminHits = [...rec.js].filter(([, t]) => t.includes("voicelab.adminKey") || t.includes("Clé d'administration")).map(([u]) => u.split("/").pop());
  check("A23 join bundle has no admin key code path (no 'voicelab.adminKey' storage key, no admin login text)", jsTexts.length > 0 && adminHits.length === 0, adminHits.join(","));
  check("A24 the SDK is served from the same origin (no third-party request)", rec.requests.every((r) => { const h = new URL(r.url).hostname; return h === "localhost" || h === "127.0.0.1"; }));

  const headerLeaks = rec.requests.slice(1).filter((r) => JSON.stringify(r.headers).includes(call.key)).map((r) => `${r.method} ${new URL(r.url).pathname}`);
  check("A24b the key is in NO request header (Referer included) of any asset, chunk or API request", headerLeaks.length === 0, headerLeaks.slice(0, 3).join(", "));
  const docHeaders = await fetch(`${apiBase}/join/`).then((r) => r.headers.get("referrer-policy"));
  check("A24c /join/ is served with Referrer-Policy: no-referrer (applies to its CSS and scripts)", docHeaders === "no-referrer", String(docHeaders));
  await btn(page, "Raccrocher").click();
  await heading(page, "Appel terminé").waitFor({ timeout: 10000 });
  check("A25 hangup -> neutral end screen with duration", (await page.getByText("Vous avez raccroché.").count()) === 1 && (await page.getByText(/Durée : /).count()) === 1);
  check("A26 no error alert on the end screen", (await alerts(page).count()) === 0);
  await page.waitForTimeout(600);
  check("A27 the rAF meter loop is stopped after hangup", (await page.evaluate(() => window.__raf.size)) === 0);
  const done = await waitStatus(call.id, "completed");
  check("A28 the API call becomes completed with a duration", done.status === "completed" && typeof done.duration_s === "number", String(done.duration_s));
  await noLeak("A", page, rec);
  await ctx.close();
}

async function scenarioMicDenied(browser) {
  console.log("\n# B. microphone denied does not burn the key");
  const call = await createCall();
  const ctx = await browser.newContext({ viewport: { width: 390, height: 800 }, permissions: ["microphone"] });
  // Headless Chromium cannot show a permission prompt (getUserMedia answers NotSupportedError), so the
  // refusal is injected at the API level: the exact error a user's "Block" produces.
  await ctx.addInitScript(() => {
    window.__denyMic = true;
    const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (c) => (window.__denyMic ? Promise.reject(new DOMException("Permission denied", "NotAllowedError")) : real(c));
  });
  const { page, rec } = await openPage(ctx, call.joinUrl, { secrets: [call.key] });
  await btn(page, "Rejoindre").waitFor();
  await btn(page, "Rejoindre").click();
  const msg = await alertText(page);
  check("B1 denied microphone -> French message, 'le lien n'a pas été utilisé'", msg.includes("microphone est refusé") && msg.includes("pas été utilisé"), msg);
  check("B2 no request to /join was made", joinPosts(rec).length === 0);
  check("B3 the call is still ringing (key intact)", (await getCall(call.id)).status === "ringing");
  await page.evaluate(() => { window.__denyMic = false; }); // the user allows the microphone in the settings
  await btn(page, "Réessayer").click();
  await heading(page, "Appel en cours").waitFor({ timeout: 25000 });
  check("B4 after granting the permission, « Réessayer » connects with the same key (one exchange)", joinPosts(rec).length === 1);
  await btn(page, "Raccrocher").click();
  await heading(page, "Appel terminé").waitFor();
  await waitStatus(call.id, "completed");
  await ctx.close();
}

async function scenarioGone(browser) {
  console.log("\n# C. expired key, wrong key");
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const call = await createCall();
  const db = new DatabaseSync(dbPath);
  db.prepare("UPDATE join_key SET expires_at = '2020-01-01 00:00:00.000000' WHERE call_id = ?").run(call.id);
  db.close();
  const { page } = await openPage(ctx, call.joinUrl, { secrets: [call.key] });
  await btn(page, "Rejoindre").click();
  check("C1 expired key -> same 410 message", (await alertText(page)).startsWith("Ce lien d'appel a expiré"));
  const call2 = await createCall();
  const bad = call2.joinUrl.replace(/k=(.)/, (_, c) => `k=${c === "a" ? "b" : "a"}`);
  const { page: p2 } = await openPage(ctx, bad);
  await btn(p2, "Rejoindre").click();
  check("C2 wrong key -> same 410 message", (await alertText(p2)).startsWith("Ce lien d'appel a expiré"));
  const { page: p3 } = await openPage(ctx, `${apiBase}/join/`);
  await p3.getByText("Ce lien d'appel est incomplet").waitFor();
  check("C3 no id/key in the address -> 'link incomplete', no button", (await btn(p3, "Rejoindre").count()) === 0);
  await api(`/v1/calls/${call.id}/hangup`, { method: "POST" });
  await api(`/v1/calls/${call2.id}/hangup`, { method: "POST" });
  await ctx.close();
}

async function scenarioRateLimit(browser) {
  console.log("\n# D. 429 with Retry-After");
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const call = await createCall();
  let last;
  for (let i = 0; i < 40; i += 1) {
    last = await fetch(`${apiBase}/v1/calls/${call.id}/join`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ key: `bad-${i}` }) });
    if (last.status === 429) break;
  }
  check("D1 API answers 429 + Retry-After after repeated failures", last.status === 429 && Number(last.headers.get("retry-after")) > 0, String(last.status));
  const bad = call.joinUrl.replace(/k=(.)/, (_, c) => `k=${c === "a" ? "b" : "a"}`);
  const { page } = await openPage(ctx, bad);
  await btn(page, "Rejoindre").click();
  const msg = await alertText(page);
  check("D2 429 message shows the wait in seconds", /Patientez \d+ s/.test(msg), msg);
  check("D3 no retry button after 429", (await btn(page, "Réessayer").count()) === 0);
  const { page: good, rec } = await openPage(ctx, call.joinUrl);
  await btn(good, "Rejoindre").click();
  await heading(good, "Appel en cours").waitFor({ timeout: 25000 });
  check("D4 a VALID key still works while the call id is flooded (documented API behaviour)", joinPosts(rec).length === 1);
  await btn(good, "Raccrocher").click();
  await heading(good, "Appel terminé").waitFor();
  await ctx.close();
}

async function scenarioRoomFull(browser) {
  console.log("\n# E. room full / duplicate identity / server ends the call");
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const a = await createCall();
  const { page: pa } = await openPage(ctx, a.joinUrl);
  await btn(pa, "Rejoindre").click();
  await heading(pa, "Appel en cours").waitFor({ timeout: 25000 });

  const b = await createCall();
  const { page: pb, rec: recB } = await openPage(ctx, b.joinUrl);
  await pb.route("**/v1/calls/*/join", async (route) => {
    const real = await route.fetch();
    const body = await real.json();
    await route.fulfill({ response: real, json: { ...body, room: a.roomName, identity: "intruder-e2e", token: mintToken({ identity: "intruder-e2e", room: a.roomName }) } });
  });
  await btn(pb, "Rejoindre").click();
  const full = await alertText(pb);
  check("E1 a second person in a full room (real LiveKit, max_participants=1) -> message naming the other tab/device", full.includes("déjà en cours dans un autre onglet ou appareil"), full + " | console: " + recB.console.filter((c) => /^(warn|error)/.test(c) && !c.includes("WebSocket connection")).map((c) => c.slice(0, 260)).slice(-6).join(" ## "));
  check("E2 « Réessayer » is offered (the refusal looks like a WebSocket failure to the SDK: hedged, retryable message)", (await btn(pb, "Réessayer").count()) === 1);
  await btn(pb, "Réessayer").click();
  await pb.waitForTimeout(3000);
  check("E2b the retry reuses the token: no second exchange, same message", joinPosts(recB).length === 1 && (await alertText(pb)).includes("déjà en cours dans un autre onglet ou appareil"), `dbg=${recB.console.filter((c) => c.includes("DBG")).join(" ## ")} posts=${joinPosts(recB).length} main=${(await pb.locator("main").innerText()).replace(/\n/g, " / ")} reqs=${recB.requests.map((r) => r.method + " " + r.url.slice(0, 60)).join(" ; ")}`);
  await pb.close();

  const c = await createCall();
  const { page: pc } = await openPage(ctx, c.joinUrl);
  await pc.route("**/v1/calls/*/join", async (route) => {
    const real = await route.fetch();
    const body = await real.json();
    await route.fulfill({ response: real, json: { ...body, room: a.roomName, identity: `user-${a.id}`, token: mintToken({ identity: `user-${a.id}`, room: a.roomName }) } });
  });
  await btn(pc, "Rejoindre").click();
  await heading(pc, "Appel en cours").waitFor({ timeout: 25000 });
  const dup = await alertText(pa);
  check("E3 same identity from another tab -> the old tab shows the duplicate message", dup.includes("rejoint depuis un autre onglet"), dup);
  check("E4 the old tab's microphone meter loop is stopped", (await pa.evaluate(() => window.__raf.size)) === 0);
  await btn(pc, "Raccrocher").click();
  await heading(pc, "Appel terminé").waitFor();

  const d = await createCall();
  const { page: pd } = await openPage(ctx, d.joinUrl);
  await btn(pd, "Rejoindre").click();
  await heading(pd, "Appel en cours").waitFor({ timeout: 25000 });
  await waitStatus(d.id, "active");
  await api(`/v1/calls/${d.id}/hangup`, { method: "POST" });
  await heading(pd, "Appel terminé").waitFor({ timeout: 20000 });
  check("E5 the server ends the call (API hangup) -> 'Appel terminé', not an error", (await alerts(pd).count()) === 0);
  check("E5b end message shown", (await pd.locator("main p").allTextContents()).some((t) => /terminé|mis fin/.test(t)));
  for (const id of [a.id, b.id, c.id]) await api(`/v1/calls/${id}/hangup`, { method: "POST" });
  await ctx.close();
}

async function scenarioCaptions(browser) {
  console.log("\n# F. captions from lk.transcription (agent, user on behalf of the user, HTML as text)");
  const ctx = await browser.newContext({ permissions: ["microphone"] });
  const call = await createCall();
  const { page } = await openPage(ctx, call.joinUrl);
  await btn(page, "Rejoindre").click();
  await heading(page, "Appel en cours").waitFor({ timeout: 25000 });
  const token = mintToken({ identity: "fake-agent-e2e", room: call.roomName, agent: true, publish: false });
  const pub = start("captions", PYTHON, [join(ROOT, "scripts/e2e_join_captions.py"), `ws://127.0.0.1:${ports.lk}`, `user-${call.id}`], { LK_TOKEN: token, LK_HOLD_S: "3" });
  await waitFor(async () => (await page.getByRole("log").textContent()).includes("gras"), "captions", 30000).catch(() => undefined);
  const items = await page.getByRole("log").locator("li").allTextContents();
  check("F1 agent segment grown in chunks shows the full final text", items.some((t) => t.startsWith("Assistant : Bonjour, je suis l'assistant.")), JSON.stringify(items));
  check("F2 text streamed for the user's identity is labelled « Vous »", items.some((t) => t.startsWith("Vous : Salut")), JSON.stringify(items));
  check("F3 HTML is rendered as plain text (no element injected)", items.some((t) => t.includes("<b>gras</b>")) && (await page.getByRole("log").locator("b, img").count()) === 0);
  check("F4 captions are a non-announcing log (aria-live=off)", (await page.getByRole("log").getAttribute("aria-live")) === "off");
  void pub;
  await btn(page, "Raccrocher").click();
  await heading(page, "Appel terminé").waitFor();
  check("F5 captions stay visible on the end screen", (await page.getByRole("log").locator("li").count()) >= 3);
  await ctx.close();
}

async function scenarioOrigins(browser) {
  console.log("\n# G. page served from another origin (config.json apiBaseUrl), CORS, insecure context");
  const allowed = await serveOut(ports.cors, "127.0.0.1");
  const denied = await serveOut(ports.cors2, "127.0.0.1");
  const ctx = await browser.newContext({ permissions: ["microphone"] });

  const call = await createCall();
  const u = new URL(call.joinUrl);
  const fromAllowed = `http://localhost:${ports.cors}/join/${u.search}`;
  const { page, rec } = await openPage(ctx, fromAllowed);
  await btn(page, "Rejoindre").click();
  await heading(page, "Appel en cours").waitFor({ timeout: 25000 });
  const post = joinPosts(rec)[0];
  check("G1 cross-origin join from an allowed origin works (CORS_ORIGINS)", post && post.url.startsWith(apiBase) && !post.url.startsWith(`http://localhost:${ports.cors}`));
  check("G2 still no Authorization header cross-origin", post && !("authorization" in post.headers));
  await btn(page, "Raccrocher").click();
  await heading(page, "Appel terminé").waitFor();

  const call2 = await createCall();
  const { page: p2, rec: rec2 } = await openPage(ctx, `http://127.0.0.1:${ports.cors2}/join/${new URL(call2.joinUrl).search}`);
  await btn(p2, "Rejoindre").click();
  const net = await alertText(p2);
  check("G3 origin not in CORS_ORIGINS -> network message, key not delivered", net.includes("Impossible de joindre le serveur") && (await getCall(call2.id)).status === "ringing", net);
  check("G4 « Réessayer » offered (the key was never consumed)", (await btn(p2, "Réessayer").count()) === 1);
  void rec2;

  // Retry-After readable cross-origin (expose_headers)
  const call3 = await createCall();
  for (let i = 0; i < 40; i += 1) {
    const r = await fetch(`${apiBase}/v1/calls/${call3.id}/join`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ key: `bad-${i}` }) });
    if (r.status === 429) break;
  }
  const bad = new URL(call3.joinUrl).search.replace(/k=(.)/, (_, c) => `k=${c === "a" ? "b" : "a"}`);
  const { page: p3 } = await openPage(ctx, `http://localhost:${ports.cors}/join/${bad}`);
  await btn(p3, "Rejoindre").click();
  check("G5 Retry-After is readable cross-origin (Access-Control-Expose-Headers)", /Patientez \d+ s/.test(await alertText(p3)));

  // insecure context: a non-loopback address over http
  const lan = Object.values(networkInterfaces()).flat().find((i) => i && i.family === "IPv4" && !i.internal);
  if (lan) {
    const lanServer = await serveOut(ports.insecure, "0.0.0.0");
    const { page: p4, rec: rec4 } = await openPage(ctx, `http://${lan.address}:${ports.insecure}/join/?id=01ABC&k=abc`);
    await p4.getByText("HTTPS requis").waitFor();
    check("G6 insecure origin (http, non-loopback) -> « HTTPS requis » at load, no button, no request", (await btn(p4, "Rejoindre").count()) === 0 && joinPosts(rec4).length === 0);
    lanServer.close();
  } else {
    console.log("SKIP  G6 insecure context (no non-loopback IPv4 address on this machine)");
  }
  await api(`/v1/calls/${call.id}/hangup`, { method: "POST" });
  await api(`/v1/calls/${call2.id}/hangup`, { method: "POST" });
  await api(`/v1/calls/${call3.id}/hangup`, { method: "POST" });
  allowed.close();
  denied.close();
  await ctx.close();
}

async function scenarioMisc(browser) {
  console.log("\n# H. cache headers, dark theme, keyboard");
  const res = await fetch(`${apiBase}/join/`);
  check("H1 /join/ HTML is served with Cache-Control: no-cache", res.headers.get("cache-control") === "no-cache", res.headers.get("cache-control"));
  const ctx = await browser.newContext({ colorScheme: "dark", viewport: { width: 360, height: 700 } });
  const call = await createCall();
  const { page } = await openPage(ctx, call.joinUrl);
  await btn(page, "Rejoindre").waitFor();
  check("H2 dark theme follows the system (same palette as the admin)", (await page.evaluate(() => getComputedStyle(document.body).backgroundColor)) === "rgb(14, 14, 18)");
  await page.keyboard.press("Tab");
  check("H3 the button is reachable with the keyboard and shows a focus ring", (await page.evaluate(() => document.activeElement?.textContent)) === "Rejoindre" && (await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle)) !== "none");
  await api(`/v1/calls/${call.id}/hangup`, { method: "POST" });
  await ctx.close();
}

// ---------------------------------------------------------------- main

let browser;
let exitCode = 0;
try {
  await startStack();
  console.log(`stack up (api ${apiBase}, livekit ws://127.0.0.1:${ports.lk}); logs in ${DIR}`);
  browser = await chromium.launch({ args: [...BROWSER_ARGS, "--use-fake-ui-for-media-stream"] });
  const only = (process.argv.find((a) => a.startsWith("--only=")) ?? "").slice(7).split("").filter(Boolean);
  for (const [letter, run] of [
    ["A", () => scenarioHappyPath(browser)],
    ["B", () => scenarioMicDenied(browser)],
    ["C", () => scenarioGone(browser)],
    ["D", () => scenarioRateLimit(browser)],
    ["E", () => scenarioRoomFull(browser)],
    ["F", () => scenarioCaptions(browser)],
    ["G", () => scenarioOrigins(browser)],
    ["H", () => scenarioMisc(browser)],
  ]) {
    if (only.length && !only.includes(letter)) continue;
    try { await run(); } catch (e) { check(`scenario crashed: ${e.message.split("\n")[0]}`, false); }
  }
} catch (e) {
  console.error("setup failed:", e.message);
  exitCode = 2;
} finally {
  await browser?.close().catch(() => undefined);
  await stopAll();
}
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed; logs and screenshots in ${DIR}`);
process.exit(exitCode || (failed.length ? 1 : 0));
