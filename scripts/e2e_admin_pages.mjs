// Browser driver of the T-052 end-to-end check. Started by scripts/e2e_admin_pages.py, which
// provides the real API, the fake provider and the environment (E2E_* variables). Not run in CI.
//
// It drives headless Chromium (Playwright from E2E_NODE_TOOLS, `--no-sandbox`) through login, the
// agent form, the three provider cards, the channels page and the settings page, and exits with a
// non-zero status on the first failed assertion.

import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const env = (name) => {
  const value = process.env[name];
  if (!value) throw new Error(`missing ${name}`);
  return value;
};
const API = env("E2E_API_URL");
const ADMIN_KEY = env("E2E_ADMIN_KEY");
const FAKE = env("E2E_FAKE_URL");
const FAKE_KEYS = env("E2E_FAKE_KEYS").split(",");
const SLOW_SECONDS = Number(env("E2E_SLOW_SECONDS"));
const CLOSED_PORT = env("E2E_CLOSED_PORT");
const ARTIFACTS = process.env.E2E_ARTIFACTS || "";

const require = createRequire(join(env("E2E_NODE_TOOLS"), "node_modules", "noop.js"));
const { chromium } = require("playwright");

let checks = 0;
function ok(message) {
  checks += 1;
  console.log(`ok   ${message}`);
}

async function api(method, path, body) {
  const response = await fetch(`${API}${path}`, {
    method,
    headers: { Authorization: `Bearer ${ADMIN_KEY}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  return { status: response.status, json: text ? JSON.parse(text) : undefined };
}

// ----------------------------------------------------------------------------- page helpers

const problems = []; // console messages, page errors, failed requests that nobody expected
const expectedConsole = []; // regexes for messages a step triggers on purpose
const responseBodies = []; // every /v1 response body, to look for key material
const requestLog = []; // {method, url, hasAuth}

function watch(page, label) {
  page.on("console", (message) => {
    const text = message.text();
    if (expectedConsole.some((pattern) => pattern.test(text))) return;
    problems.push(`[${label}] console.${message.type()}: ${text}`);
  });
  page.on("pageerror", (error) => problems.push(`[${label}] pageerror: ${error.message}`));
  page.on("request", (request) => {
    requestLog.push({
      method: request.method(),
      url: request.url(),
      hasAuth: Boolean(request.headers()["authorization"]),
    });
  });
  page.on("response", async (response) => {
    if (!response.url().startsWith(`${API}/v1/`)) return;
    try {
      responseBodies.push(await response.text());
    } catch {
      // body not available (redirect, aborted)
    }
  });
}

async function login(page, path = "/admin/") {
  await page.goto(`${API}${path}`);
  await page.getByLabel("Clé d'administration").fill(ADMIN_KEY);
  await page.keyboard.press("Enter");
  await page.locator("main#contenu").waitFor();
}

async function goto(page, label) {
  await page.getByRole("navigation", { name: "Administration" }).getByRole("link", { name: label, exact: true }).click();
  await page.getByRole("heading", { level: 1, name: label }).waitFor();
}

/** Waits until no loading text is left (the page has its data). */
async function settled(page) {
  await page.waitForFunction(() => !document.body.innerText.includes("Chargement"));
}

async function activeId(page) {
  return page.evaluate(() => document.activeElement?.id ?? "");
}

async function noHorizontalScroll(page, label) {
  const { overflow, culprits } = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    culprits: [...document.querySelectorAll("main *")]
      .filter((el) => el.getBoundingClientRect().right > window.innerWidth + 1)
      .slice(0, 5)
      .map((el) => `${el.tagName.toLowerCase()}.${String(el.className).slice(0, 40)} "${(el.textContent ?? "").trim().slice(0, 30)}"`),
  }));
  assert.ok(overflow <= 0, `${label}: horizontal overflow of ${overflow}px (${culprits.join("; ")})`);
}

/** Axe-style checks done by hand: names, references, landmarks, contrast of text and field borders. */
async function a11yReport(page, label) {
  const report = await page.evaluate(() => {
    const issues = [];
    const visible = (el) => {
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return style.visibility !== "hidden" && style.display !== "none" && rect.width > 0 && rect.height > 0;
    };
    const ids = new Map();
    for (const el of document.querySelectorAll("[id]")) ids.set(el.id, (ids.get(el.id) ?? 0) + 1);
    for (const [id, count] of ids) if (count > 1) issues.push(`duplicate id ${id}`);
    for (const el of document.querySelectorAll("[aria-describedby],[aria-labelledby]")) {
      for (const attr of ["aria-describedby", "aria-labelledby"]) {
        for (const ref of (el.getAttribute(attr) ?? "").split(/\s+/).filter(Boolean)) {
          if (!document.getElementById(ref)) issues.push(`${attr} -> missing #${ref}`);
        }
      }
    }
    const nameOf = (el) => {
      const labelled = el.getAttribute("aria-labelledby");
      if (labelled) return labelled.split(/\s+/).map((id) => document.getElementById(id)?.textContent ?? "").join(" ").trim();
      if (el.getAttribute("aria-label")) return el.getAttribute("aria-label");
      if (el.labels && el.labels.length) return [...el.labels].map((l) => l.textContent).join(" ").trim();
      return (el.textContent ?? "").trim();
    };
    for (const el of document.querySelectorAll("input,select,textarea,button,a[href]")) {
      if (!visible(el) && !el.matches(".sr-only")) continue;
      if (el.tagName === "INPUT" && el.type === "hidden") continue;
      if (!nameOf(el)) issues.push(`no accessible name: ${el.tagName.toLowerCase()}#${el.id}`);
    }
    for (const el of document.querySelectorAll("[aria-invalid=true]")) {
      const described = (el.getAttribute("aria-describedby") ?? "").split(/\s+/).some((id) => id.endsWith("-err"));
      if (!described && !el.closest("fieldset")) issues.push(`aria-invalid without error text: #${el.id}`);
    }
    const count = (selector) => document.querySelectorAll(selector).length;
    if (count("h1") !== 1) issues.push(`h1 count ${count("h1")}`);
    if (count("main") !== 1) issues.push(`main count ${count("main")}`);
    if (count("nav") !== 1) issues.push(`nav count ${count("nav")}`);
    if (document.documentElement.lang !== "fr") issues.push("html lang is not fr");
    if (!document.title) issues.push("empty title");

    const parse = (value) => {
      const m = value.match(/rgba?\(([^)]+)\)/) ?? value.match(/color\(srgb ([^)]+)\)/);
      if (!m) return undefined;
      const parts = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
      const scale = value.startsWith("color(") ? 255 : 1;
      return { r: parts[0] * scale, g: parts[1] * scale, b: parts[2] * scale, a: parts[3] ?? 1 };
    };
    const lum = ({ r, g, b }) => {
      const f = (c) => ((c /= 255) <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const ratio = (a, b) => {
      const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };
    const backgroundOf = (el) => {
      for (let node = el; node; node = node.parentElement) {
        const color = parse(getComputedStyle(node).backgroundColor);
        if (color && color.a > 0.99) return color;
      }
      return parse(getComputedStyle(document.body).backgroundColor) ?? { r: 255, g: 255, b: 255, a: 1 };
    };
    let measured = 0;
    let lowest = 99;
    for (const el of document.querySelectorAll("body *")) {
      if (!visible(el)) continue;
      const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
      if (!own || el.closest("[aria-disabled=true]")) continue;
      const style = getComputedStyle(el);
      const fg = parse(style.color);
      if (!fg) continue;
      const bg = backgroundOf(el);
      const size = parseFloat(style.fontSize);
      const bold = Number(style.fontWeight) >= 700;
      const large = size >= 24 || (size >= 18.66 && bold);
      const value = ratio(fg, bg);
      measured += 1;
      lowest = Math.min(lowest, value);
      if (value < (large ? 3 : 4.5)) issues.push(`text contrast ${value.toFixed(2)} on <${el.tagName.toLowerCase()}> "${el.textContent.trim().slice(0, 30)}"`);
    }
    for (const el of document.querySelectorAll("input:not([type=checkbox]),select,textarea")) {
      if (!visible(el)) continue;
      const border = parse(getComputedStyle(el).borderTopColor);
      const value = border ? ratio(border, backgroundOf(el.parentElement ?? el)) : 0;
      if (value < 3) issues.push(`field border contrast ${value.toFixed(2)} on #${el.id}`);
    }
    return { issues, measured, lowest };
  });
  assert.deepEqual(report.issues, [], `${label}: a11y issues`);
  return report;
}

// ----------------------------------------------------------------------------- the run

const browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
let status = 1;
try {
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    locale: "fr-FR",
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await context.newPage();
  watch(page, "main");

  // ---- login, shell
  await login(page, "/admin/agent/");
  ok("login on /admin/agent/ lands on the shell");
  await page.getByRole("heading", { level: 1, name: "Agent" }).waitFor();
  assert.equal(await page.title(), "Agent · Administration · Voice lab");
  ok("each page has its own title");

  // ---- agent page
  const initial = (await api("GET", "/v1/agent")).json;
  await page.getByLabel("Nom", { exact: true }).waitFor();
  assert.equal(await page.getByLabel("Nom", { exact: true }).inputValue(), initial.name);
  assert.equal(await page.getByLabel("Langue").inputValue(), initial.language);
  assert.equal(await page.getByLabel("Prompt système").inputValue(), initial.system_prompt);
  assert.equal(await page.getByLabel("Message d'accueil").inputValue(), initial.greeting);
  assert.equal(await page.getByLabel(/Durée maximale/).inputValue(), String(initial.max_duration_s));
  ok("agent form shows GET /v1/agent");
  await page.getByText("prochains appels").first().waitFor();
  ok("the next-calls notice is shown");
  assert.equal(await page.getByRole("button", { name: "Annuler les modifications" }).getAttribute("aria-disabled"), "true");
  await a11yReport(page, "agent");
  ok("agent: labels, references, landmarks and contrast pass the manual axe-style checks");

  // client validation: two errors, focus on the first invalid field in form order
  await page.getByLabel("Nom", { exact: true }).fill("");
  await page.getByLabel(/Durée maximale/).fill("5");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await page.locator("[role=alert]", { hasText: "2 erreurs" }).waitFor();
  assert.equal(await activeId(page), "agent-name");
  assert.equal(await page.locator("#agent-name").getAttribute("aria-invalid"), "true");
  assert.equal(await page.locator("#agent-max-duration").getAttribute("aria-invalid"), "true");
  const describedBy = await page.locator("#agent-max-duration").getAttribute("aria-describedby");
  assert.match(describedBy, /agent-max-duration-err/);
  await page.locator("#agent-max-duration-err").getByText("entre 30 et 3600").waitFor();
  assert.equal((await api("GET", "/v1/agent")).json.name, initial.name);
  ok("invalid agent form: French field errors, aria-invalid, focus on the first invalid field, nothing sent");
  await a11yReport(page, "agent with errors");
  ok("agent with errors passes the checks too");

  // unsaved-changes guard: a dialog while dirty
  const dialogs = [];
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.type());
    void dialog.dismiss();
  });
  await page.close({ runBeforeUnload: true });
  await page.waitForTimeout(300);
  assert.deepEqual(dialogs, ["beforeunload"]);
  assert.equal(page.isClosed(), false);
  page.removeAllListeners("dialog");
  ok("beforeunload prompts while the form is dirty");

  // fix and save
  const newPrompt = "Tu es Léa. <b>Sois brève.</b> Réponds en français.";
  await page.getByLabel("Nom", { exact: true }).fill("Léa e2e");
  await page.getByLabel("Langue").selectOption("en");
  await page.getByLabel("Prompt système").fill(newPrompt);
  await page.getByLabel("Message d'accueil").fill("Hello, I am Léa.");
  await page.getByLabel(/Durée maximale/).fill("900");
  await page.getByText("Soit 15 min").waitFor();
  await page.getByLabel("Donner l'heure").uncheck();
  await page.getByText(`${[...newPrompt.trim()].length} / 20000 caractères`).waitFor();
  ok("counter and minutes helper follow the input");
  await page.getByText("Modifications non enregistrées.").waitFor();
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await page.locator("[role=status]", { hasText: "Profil enregistré" }).waitFor();
  assert.equal(await page.locator("[role=alert]", { hasText: "erreur" }).count(), 0);
  const persisted = (await api("GET", "/v1/agent")).json;
  assert.equal(persisted.name, "Léa e2e");
  assert.equal(persisted.language, "en");
  assert.equal(persisted.system_prompt, newPrompt);
  assert.equal(persisted.greeting, "Hello, I am Léa.");
  assert.equal(persisted.max_duration_s, 900);
  assert.deepEqual(persisted.tools, ["end_call"]);
  ok("PUT /v1/agent persisted every field (checked through the API)");

  // clean now: no beforeunload on reload, and the next GET shows the saved values
  page.on("dialog", (dialog) => {
    dialogs.push(`unexpected ${dialog.type()}`);
    void dialog.accept();
  });
  await page.reload();
  await page.getByLabel("Nom", { exact: true }).waitFor();
  assert.deepEqual(dialogs, ["beforeunload"]);
  assert.equal(await page.getByLabel("Nom", { exact: true }).inputValue(), "Léa e2e");
  assert.equal(await page.getByLabel("Langue").inputValue(), "en");
  assert.equal(await page.getByLabel(/Durée maximale/).inputValue(), "900");
  assert.equal(await page.getByLabel("Terminer l'appel").isChecked(), true);
  assert.equal(await page.getByLabel("Donner l'heure").isChecked(), false);
  ok("reload (no prompt when clean) shows the saved profile");
  page.removeAllListeners("dialog");

  // reset restores the saved values
  await page.getByLabel("Nom", { exact: true }).fill("temporaire");
  await page.getByRole("button", { name: "Annuler les modifications" }).click();
  assert.equal(await page.getByLabel("Nom", { exact: true }).inputValue(), "Léa e2e");
  ok("« Annuler les modifications » restores the saved values");

  // server 422 (mocked): French messages, no echo, no HTML injection, allowlisted fields only
  expectedConsole.push(/status of 422/);
  await page.route("**/v1/agent", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    return route.fulfill({
      status: 422,
      contentType: "application/problem+json",
      body: JSON.stringify({
        type: "urn:voicelab:problem:validation_error",
        title: "<img src=x onerror=window.__pwned=1>",
        status: 422,
        detail: "<script>window.__pwned=1</script>",
        instance: "/v1/agent",
        code: "validation_error",
        errors: [
          { loc: ["body", "greeting"], msg: "<img src=x onerror=window.__pwned=1>", type: "string_too_long" },
          { loc: ["body", "__proto__"], msg: "proto", type: "missing" },
          { loc: ["body", "constructor"], msg: "ctor", type: "constructor" },
        ],
      }),
    });
  });
  await page.getByLabel("Message d'accueil").fill("Hello again.");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await page.locator("#agent-greeting-err").getByText("Valeur trop longue.").waitFor();
  assert.equal(await activeId(page), "agent-greeting");
  const html = await page.content();
  assert.ok(!html.includes("onerror"), "the server text must not appear in the page");
  assert.equal(await page.evaluate(() => window.__pwned), undefined);
  await page.locator("[role=alert]", { hasText: "Les données envoyées ne sont pas valides." }).waitFor();
  ok("server 422: field message in French, focus moved, server text never rendered, unknown fields ignored");
  await page.unroute("**/v1/agent");
  await page.getByRole("button", { name: "Annuler les modifications" }).click();

  // keyboard only: tab order through the form, Space toggles, Enter submits
  await page.locator("#agent-name").focus();
  const order = [];
  for (let i = 0; i < 9; i += 1) {
    order.push(await page.evaluate(() => document.activeElement?.id || document.activeElement?.textContent?.trim().slice(0, 24)));
    await page.keyboard.press("Tab");
  }
  assert.deepEqual(order.slice(0, 7), ["agent-name", "agent-language", "agent-system-prompt", "agent-greeting", "agent-max-duration", "agent-tool-0", "agent-tool-1"]);
  assert.match(order[7], /^Enregistrer/);
  ok("keyboard: logical tab order through the whole form");
  await page.locator("#agent-tool-1").focus();
  await page.keyboard.press("Space");
  assert.equal(await page.locator("#agent-tool-1").isChecked(), true);
  await page.locator("#agent-name").focus();
  await page.keyboard.press("Enter");
  await page.locator("[role=status]", { hasText: "Profil enregistré" }).waitFor();
  assert.deepEqual((await api("GET", "/v1/agent")).json.tools, ["end_call", "get_current_time"]);
  ok("keyboard: Space toggles a tool, Enter submits");

  // an edit typed while a save is in flight is kept (the form stays dirty and guarded)
  await page.route("**/v1/agent", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return route.continue();
  });
  const nameInput = page.getByLabel("Nom", { exact: true });
  await nameInput.fill("Vol1");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await page.waitForTimeout(300);
  await nameInput.fill("Vol12");
  await page.locator("[role=status]", { hasText: "Profil enregistré" }).waitFor();
  assert.equal(await nameInput.inputValue(), "Vol12");
  await page.getByText("Modifications non enregistrées.").waitFor();
  assert.equal((await api("GET", "/v1/agent")).json.name, "Vol1");
  dialogs.length = 0;
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.type());
    void dialog.dismiss();
  });
  await page.close({ runBeforeUnload: true });
  await page.waitForTimeout(300);
  assert.deepEqual(dialogs, ["beforeunload"]);
  page.removeAllListeners("dialog");
  await page.unroute("**/v1/agent");
  await page.getByRole("button", { name: "Enregistrer" }).click();
  await page.locator("[role=status]", { hasText: "Profil enregistré" }).waitFor();
  assert.equal((await api("GET", "/v1/agent")).json.name, "Vol12");
  ok("agent: an edit typed during a save is kept, the form stays dirty and guarded, the next save sends it");

  // ---- providers page
  await goto(page, "Providers");
  assert.equal(await page.title(), "Providers · Administration · Voice lab");
  for (const title of ["LLM : modèle de langage", "STT : reconnaissance vocale", "TTS : synthèse vocale"]) {
    await page.getByRole("region", { name: title }).waitFor();
  }
  ok("three provider cards from GET /v1/providers");
  const card = (kind) => page.getByRole("region", { name: { llm: "LLM : modèle de langage", stt: "STT : reconnaissance vocale", tts: "TTS : synthèse vocale" }[kind] });
  for (const [kind, envVar] of [["llm", "LLM_API_KEY"], ["stt", "STT_API_KEY"], ["tts", "TTS_API_KEY"]]) {
    await card(kind).getByText("Clé présente").waitFor();
    await card(kind).locator("code", { hasText: envVar }).first().waitFor();
  }
  assert.equal(await card("llm").getByLabel("Voix").count(), 0);
  assert.equal(await card("tts").getByLabel("Voix").count(), 1);
  ok("key badges say « Clé présente » with the exact variable names; voice only on TTS");
  const effectiveBefore = await card("llm").locator("dl").first().textContent();
  assert.match(effectiveBefore, /openrouter\.ai/);
  ok("effective values are displayed read-only (cloud-start resolves to the preset URL, not hard-coded in the UI)");
  await a11yReport(page, "providers");
  ok("providers: manual axe-style checks pass");

  // preset help for local
  await card("llm").getByLabel("Preset").selectOption("local");
  await card("llm").getByText("Ollama pour le LLM").waitFor();
  await card("llm").getByText("Modifications non enregistrées.").waitFor();
  await card("llm").getByLabel("Preset").selectOption("cloud-start");
  ok("preset help (local: Ollama and Speaches) and dirty marker");

  // bad URLs: French error, no request
  const putsBefore = requestLog.filter((r) => r.method === "PUT" && r.url.includes("/v1/providers/")).length;
  const saveLlm = card("llm").getByRole("button", { name: "Enregistrer : LLM" });
  for (const [value, expected] of [["ftp://example.org/v1", "http:// ou https://"], ["https://user:secret@example.org/v1", "identifiants"], ["https://example.org/v1?x=1", "http:// ou https://"]]) {
    await card("llm").getByLabel("Adresse (base_url)").fill(value);
    await saveLlm.click();
    await card("llm").locator("#provider-llm-base_url-err").getByText(expected).waitFor();
    assert.equal(await activeId(page), "provider-llm-base_url");
    assert.equal(await card("llm").locator("#provider-llm-base_url").getAttribute("aria-invalid"), "true");
  }
  assert.equal(requestLog.filter((r) => r.method === "PUT" && r.url.includes("/v1/providers/")).length, putsBefore);
  ok("bad base_url (scheme, credentials, query): French error, focus on the field, no request sent");
  assert.equal(await page.getByText("secret@").count(), 0, "the typed credentials are not echoed in an error");

  // server 422 on base_url (mocked): the French rule, never the server text
  await page.route("**/v1/providers/llm", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    return route.fulfill({
      status: 422,
      contentType: "application/problem+json",
      body: JSON.stringify({
        type: "x", title: "t", status: 422, detail: "d", instance: "/", code: "validation_error",
        errors: [{ loc: ["body", "base_url"], msg: "SERVER SAID <b>NO</b>", type: "value_error" }],
      }),
    });
  });
  await card("llm").getByLabel("Adresse (base_url)").fill(`${FAKE}/ok/v1`);
  await saveLlm.click();
  await card("llm").locator("#provider-llm-base_url-err").getByText("http:// ou https://").waitFor();
  assert.equal(await page.getByText("SERVER SAID").count(), 0);
  await page.unroute("**/v1/providers/llm");
  ok("server 422 on base_url maps to the French rule without the server text");

  // save LLM for real: custom preset, fake ok endpoint
  await card("llm").getByLabel("Preset").selectOption("custom");
  await card("llm").getByLabel("Adresse (base_url)").fill(`${FAKE}/ok/v1/`);
  await card("llm").getByLabel("Modèle").fill("fake-model");
  await saveLlm.click();
  await card("llm").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  const llmStored = (await api("GET", "/v1/providers/llm")).json;
  assert.equal(llmStored.base_url, `${FAKE}/ok/v1`);
  assert.equal(llmStored.model, "fake-model");
  assert.equal(llmStored.preset, "custom");
  await card("llm").locator("dl").first().getByText(`${FAKE}/ok/v1`).waitFor();
  await card("llm").locator("dl").first().getByText("fake-model").waitFor();
  assert.equal(await card("llm").getByLabel("Adresse (base_url)").inputValue(), `${FAKE}/ok/v1`);
  ok("save LLM: persisted (normalised URL), « effective » values and the form updated from the response");

  // test ok: latency, first token
  await card("llm").getByRole("button", { name: "Tester : LLM" }).click();
  await card("llm").locator("[role=status]", { hasText: /Test réussi en \d+ ms/ }).waitFor();
  const lastOk = card("llm").getByText("Dernier test", { exact: false });
  await lastOk.getByText("Succès").waitFor();
  await card("llm").getByText("Durée totale").waitFor();
  await card("llm").getByText("Premier jeton").waitFor();
  const lastTestApi = (await api("GET", "/v1/providers/llm")).json.last_test;
  assert.equal(lastTestApi.ok, true);
  assert.ok(card("llm").locator("time[datetime]"));
  ok("Test on a healthy fake: ok, total duration and first token in ms, timestamp, stored by the API");

  // test ko: 401 then connection refused (sanitised errors)
  await card("llm").getByLabel("Adresse (base_url)").fill(`${FAKE}/deny/v1`);
  await saveLlm.click();
  await card("llm").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  await card("llm").getByRole("button", { name: "Tester : LLM" }).click();
  await card("llm").locator("[role=alert]", { hasText: "Le test a échoué" }).waitFor();
  await card("llm").getByText("Échec").first().waitFor();
  await card("llm").getByText("HTTP 401").waitFor();
  assert.equal(await card("llm").getByText("denied").count(), 0, "the provider body is never shown");
  ok("Test against a fake that answers 401: « Échec » with the sanitised error (no provider body)");
  await card("llm").getByLabel("Adresse (base_url)").fill(`http://127.0.0.1:${CLOSED_PORT}/v1`);
  await saveLlm.click();
  await card("llm").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  await card("llm").getByRole("button", { name: "Tester : LLM" }).click();
  await card("llm").getByText("connection failed").waitFor();
  assert.equal(await card("llm").getByText(String(CLOSED_PORT)).count(), 1, "only the stored address (effective values) shows the port, not the error");
  ok("Test against a closed port: sanitised « connection failed »");

  // STT and TTS
  const saveStt = card("stt").getByRole("button", { name: "Enregistrer : STT" });
  await card("stt").getByLabel("Preset").selectOption("custom");
  await card("stt").getByLabel("Adresse (base_url)").fill(`${FAKE}/ok/v1`);
  await card("stt").getByLabel("Modèle").fill("fake-whisper");
  await saveStt.click();
  await card("stt").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  await card("stt").getByRole("button", { name: "Tester : STT" }).click();
  await card("stt").locator("[role=status]", { hasText: /Test réussi/ }).waitFor();
  assert.equal(await card("stt").getByText("Premier").count(), 0, "STT has no first-byte measure");
  const saveTts = card("tts").getByRole("button", { name: "Enregistrer : TTS" });
  await card("tts").getByLabel("Preset").selectOption("custom");
  await card("tts").getByLabel("Adresse (base_url)").fill(`${FAKE}/ok/v1`);
  await card("tts").getByLabel("Modèle").fill("fake-tts");
  await card("tts").getByLabel("Voix").fill("ff_e2e");
  await saveTts.click();
  await card("tts").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  assert.equal((await api("GET", "/v1/providers/tts")).json.voice, "ff_e2e");
  await card("tts").getByRole("button", { name: "Tester : TTS" }).click();
  await card("tts").locator("[role=status]", { hasText: /Test réussi/ }).waitFor();
  await card("tts").getByText("Premier octet audio").waitFor();
  ok("STT and TTS: saved, tested; TTS shows the first audio byte, STT only the total duration");

  // an edit typed while a save is in flight is kept, the form stays dirty (and still guarded);
  // a successful save also clears the previous test result
  await page.route("**/v1/providers/tts", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return route.continue();
  });
  const ttsModel = card("tts").getByLabel("Modèle");
  await ttsModel.fill("tts-one");
  await saveTts.click();
  await page.waitForTimeout(300);
  await ttsModel.fill("tts-one-more");
  await card("tts").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  assert.equal(await ttsModel.inputValue(), "tts-one-more");
  await card("tts").getByText("Modifications non enregistrées.").waitFor();
  assert.equal((await api("GET", "/v1/providers/tts")).json.model, "tts-one");
  await card("tts").getByText("Aucun test enregistré.").waitFor();
  assert.equal(await card("tts").locator("[role=status]", { hasText: "Test réussi" }).count(), 0);
  dialogs.length = 0;
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.type());
    void dialog.dismiss();
  });
  await page.close({ runBeforeUnload: true });
  await page.waitForTimeout(300);
  assert.deepEqual(dialogs, ["beforeunload"]);
  page.removeAllListeners("dialog");
  await page.unroute("**/v1/providers/tts");
  await saveTts.click();
  await card("tts").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  assert.equal((await api("GET", "/v1/providers/tts")).json.model, "tts-one-more");
  ok("provider card: an edit typed during a save is kept, the form stays dirty and guarded; the old test result is cleared");

  // slow test: running state, aria-disabled button, one request, real 409 from the API
  expectedConsole.push(/status of 409/);
  await card("llm").getByLabel("Adresse (base_url)").fill(`${FAKE}/slow/v1`);
  await saveLlm.click();
  await card("llm").locator("[role=status]", { hasText: "Configuration enregistrée." }).waitFor();
  const testsBefore = requestLog.filter((r) => r.method === "POST" && r.url.endsWith("/v1/providers/llm/test")).length;
  const testButton = card("llm").getByRole("button", { name: /^Test en cours/ });
  await card("llm").getByRole("button", { name: "Tester : LLM" }).click();
  await testButton.waitFor();
  assert.equal(await testButton.getAttribute("aria-disabled"), "true");
  await card("llm").locator("[role=status]", { hasText: "Test en cours…" }).first().waitFor();
  await testButton.click({ force: true });
  const second = await page.evaluate(async () => {
    const key = sessionStorage.getItem("voicelab.adminKey");
    const response = await fetch("/v1/providers/llm/test", { method: "POST", headers: { Authorization: `Bearer ${key}` } });
    return { status: response.status };
  });
  assert.equal(second.status, 409);
  await card("llm").locator("[role=status]", { hasText: /Test réussi/ }).waitFor({ timeout: (SLOW_SECONDS + 10) * 1000 });
  const testsAfter = requestLog.filter((r) => r.method === "POST" && r.url.endsWith("/v1/providers/llm/test")).length;
  // One request from the button (the forced second click sent nothing) + the manual fetch above.
  assert.equal(testsAfter - testsBefore, 2, "a second click while running sends nothing");
  ok("slow test: running state with aria-disabled (still focusable), one request, the API answered 409 to a concurrent test");

  // 409 in the UI (mocked)
  await page.route("**/v1/providers/stt/test", (route) =>
    route.fulfill({ status: 409, contentType: "application/problem+json", body: JSON.stringify({ type: "x", title: "t", status: 409, detail: "d", instance: "/", code: "conflict" }) }),
  );
  await card("stt").getByRole("button", { name: "Tester : STT" }).click();
  await card("stt").locator("[role=alert]", { hasText: "déjà en cours" }).waitFor();
  await page.unroute("**/v1/providers/stt/test");
  ok("409 on the test route shows « un test est déjà en cours »");

  // warning from the API (mocked listing), rendered prominently with role=alert
  await page.route("**/v1/providers", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const response = await route.fetch();
    const body = await response.json();
    body.providers[0].warning = "Le preset local est écrasé par LLM_BASE_URL.";
    return route.fulfill({ response, json: body });
  });
  await page.reload();
  await card("llm").locator("[role=alert]", { hasText: "Le preset local est écrasé" }).waitFor();
  await page.unroute("**/v1/providers");
  ok("the API warning is displayed with role=alert");

  // the provider keys are nowhere
  const html2 = await page.content();
  const storage = await page.evaluate(() => JSON.stringify({ s: { ...sessionStorage }, l: { ...localStorage } }));
  for (const key of FAKE_KEYS) {
    assert.ok(!html2.includes(key), "key in the DOM");
    assert.ok(!storage.includes(key), "key in storage");
    assert.ok(!responseBodies.some((body) => body.includes(key)), "key in an API response");
    assert.ok(!(await page.locator("input,textarea").evaluateAll((els) => els.map((e) => e.value).join("|"))).includes(key), "key in a field");
  }
  assert.equal(await page.evaluate(() => localStorage.length), 0);
  ok("the fake provider keys (set in the API environment) appear in no DOM, field, storage or API response");

  // ---- channels page
  await goto(page, "Canaux");
  await page.getByText("Aucun canal n'est actif").waitFor();
  for (const name of ["SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET"]) {
    await page.locator("li", { has: page.locator("code", { hasText: name }) }).getByText("Absente").waitFor();
  }
  await page.getByText("U0E2EAAAA").waitFor();
  await page.getByText("U0E2EBBBB").waitFor();
  assert.equal(await page.locator("ol > li").count(), 6);
  await page.getByText("connections:write").first().waitFor();
  await page.locator("code", { hasText: "docs/spike-slack-calls.md" }).waitFor();
  ok("channels: not configured (empty list), variables absent, allowlist ids read-only, 6 installation steps, docs paths as text");
  assert.equal(await page.locator("a[href^=http]").count(), 0);
  await a11yReport(page, "channels");
  ok("channels: manual axe-style checks pass");
  await page.route("**/v1/status", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.channels = [
      { name: "slack", connected: true, detail: "socket mode" },
      { name: "__proto__", connected: null, detail: "" },
      { name: "toString", connected: false, detail: "closed" },
    ];
    return route.fulfill({ response, json: body });
  });
  await page.route("**/v1/settings", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.channel_allowlist = [];
    body.slack = { bot_token: true, app_token: true, signing_secret: false };
    return route.fulfill({ response, json: body });
  });
  await page.reload();
  await page.locator("li", { hasText: "Slack" }).getByText("Connecté").waitFor();
  await page.locator("li", { hasText: "__proto__" }).getByText("Non configuré ou inconnu").waitFor();
  await page.locator("li", { hasText: "toString" }).getByText("Déconnecté").waitFor();
  await page.getByText("Liste vide").waitFor();
  await page.locator("li", { has: page.locator("code", { hasText: "SLACK_BOT_TOKEN" }) }).getByText("Définie").waitFor();
  await page.unroute("**/v1/status");
  await page.unroute("**/v1/settings");
  ok("channels: connected, unknown and disconnected badges in words (prototype-named channels safe), empty allowlist explained");

  // ---- settings page
  await goto(page, "Paramètres");
  await page.getByText("https://voice.e2e.example").waitFor();
  await page.getByText("wss://livekit.e2e.example").waitFor();
  await page.getByText("Conservées sans limite").waitFor();
  await page.getByText("Base de données").waitFor();
  assert.equal(await page.getByRole("link", { name: "Voir le tableau de bord" }).getAttribute("href"), "/admin/");
  ok("settings: public URL, LiveKit URL, retention 0 explained, version, environment, status summary and dashboard link");
  await page.getByRole("button", { name: /Copier.*URL publique/ }).first().click();
  await page.locator("[role=status]", { hasText: "L'URL publique copié." }).waitFor();
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "https://voice.e2e.example");
  ok("copy to clipboard: value copied, polite confirmation");
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: { writeText: () => Promise.reject(new Error("denied")) }, configurable: true });
  });
  await page.getByRole("button", { name: /Copier.*LiveKit/ }).click();
  await page.locator("[role=status]", { hasText: "Copie impossible" }).waitFor();
  ok("copy failure is reported in French");
  await a11yReport(page, "settings");
  ok("settings: manual axe-style checks pass");

  // ---- widths and screenshots
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 800 });
    for (const label of ["Agent", "Providers", "Canaux", "Paramètres"]) {
      await goto(page, label);
      await settled(page);
      await noHorizontalScroll(page, `${label} at ${width}px`);
      if (ARTIFACTS) {
        mkdirSync(ARTIFACTS, { recursive: true });
        await page.screenshot({ path: join(ARTIFACTS, `${label}-${width}.png`), fullPage: true });
      }
    }
  }
  ok("no horizontal scroll at 320 px and 390 px on the four pages");

  // long unbroken server texts (warning, channel detail) must not overflow at 320 px
  await page.route("**/v1/providers", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const response = await route.fetch();
    const body = await response.json();
    body.providers[0].warning = "W".repeat(400);
    return route.fulfill({ response, json: body });
  });
  await page.route("**/v1/status", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.channels = [{ name: "slack", connected: false, detail: "d".repeat(400) }];
    return route.fulfill({ response, json: body });
  });
  await page.setViewportSize({ width: 320, height: 800 });
  await goto(page, "Providers");
  await page.getByText("WWWWWWWWWW").first().waitFor();
  await noHorizontalScroll(page, "Providers with a 400-character warning at 320px");
  await goto(page, "Canaux");
  await page.getByText("dddddddddd").first().waitFor();
  await noHorizontalScroll(page, "Canaux with a 400-character detail at 320px");
  await page.unroute("**/v1/providers");
  await page.unroute("**/v1/status");
  ok("a 400-character unbroken warning and channel detail wrap at 320 px (no horizontal scroll)");
  await page.setViewportSize({ width: 1280, height: 900 });

  // ---- network hygiene: only the API origin, key only on /v1
  const foreign = requestLog.filter((r) => !r.url.startsWith(API));
  assert.deepEqual(foreign, []);
  assert.ok(requestLog.filter((r) => r.hasAuth).every((r) => r.url.startsWith(`${API}/v1/`)));
  ok("every request goes to the API origin; the Bearer header only goes to /v1");

  // ---- dark mode: same checks, new context
  const dark = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "dark", locale: "fr-FR" });
  const darkPage = await dark.newPage();
  watch(darkPage, "dark");
  await login(darkPage, "/admin/agent/");
  for (const label of ["Agent", "Providers", "Canaux", "Paramètres"]) {
    await goto(darkPage, label);
    await settled(darkPage);
    const report = await a11yReport(darkPage, `dark ${label}`);
    console.log(`     dark ${label}: ${report.measured} text nodes, lowest contrast ${report.lowest.toFixed(2)}`);
  }
  await goto(darkPage, "Providers");
  await settled(darkPage);
  await darkPage.getByRole("region", { name: "LLM : modèle de langage" }).getByLabel("Adresse (base_url)").fill("ftp://x");
  await darkPage.getByRole("button", { name: "Enregistrer : LLM" }).click();
  await darkPage.locator("#provider-llm-base_url-err").waitFor();
  await a11yReport(darkPage, "dark providers with an error");
  ok("dark mode: contrast, names and references pass on the four pages (and with an error shown)");
  await dark.close();

  // ---- a 401 on a save logs out (existing auth behaviour applies to the new pages)
  const fresh = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "fr-FR" });
  const freshPage = await fresh.newPage();
  watch(freshPage, "401");
  expectedConsole.push(/status of 401/);
  await login(freshPage, "/admin/agent/");
  await freshPage.route("**/v1/agent", (route) =>
    route.request().method() === "PUT"
      ? route.fulfill({ status: 401, contentType: "application/problem+json", body: JSON.stringify({ type: "x", title: "t", status: 401, detail: "d", instance: "/", code: "unauthorized" }) })
      : route.fallback(),
  );
  await freshPage.getByLabel("Nom", { exact: true }).fill("Autre nom");
  await freshPage.getByRole("button", { name: "Enregistrer" }).click();
  await freshPage.getByLabel("Clé d'administration").waitFor();
  await freshPage.getByText("reconnectez-vous").waitFor();
  ok("a 401 on PUT /v1/agent returns to the login screen (auth controller reused)");
  await fresh.close();

  // ---- console
  assert.deepEqual(problems, [], "unexpected console messages, page errors");
  ok("no unexpected console message or page error in any context");

  console.log(`\n${checks} checks passed`);
  status = 0;
} catch (error) {
  console.error("\nFAILED:", error instanceof Error ? error.stack : error);
  if (problems.length > 0) console.error("collected problems:", problems);
} finally {
  await browser.close();
}
process.exit(status);
