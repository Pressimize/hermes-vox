// desktop/plugin.js against a stand-in for the Desktop SDK and a real, offline Hermes backend.
// Identical in hermes-verba and hermes-vox. Same environment variables as dashboard.mjs.
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { build } from "esbuild";
import { chromium } from "playwright-core";
import { AGENT, HERE, PLUGIN, REPO, SHOTS, SPEC, check, contrast, crashed, failed, passed, secret, start } from "./lib.mjs";

const bundle = (await build({
  entryPoints: [path.join(HERE, "desktop", "host.js")], bundle: true, write: false, format: "esm",
  alias: { "@hermes/plugin-sdk": path.join(HERE, "desktop", "sdk.js") }, nodePaths: [path.join(HERE, "node_modules")],
  define: { "process.env.NODE_ENV": '"production"' },
})).outputFiles[0].text;

// Theme variables a Desktop theme provides; the values are this harness's own.
const THEMES = {
  dark: "--bg:#16181d;--ui-bg-elevated:#20232a;--ui-text-primary:#e8e9ec;--ui-accent:#6ea8ff;--ui-green:#3fbf87;" +
    "--ui-yellow:#e0b04a;--ui-purple:#b694ff;--ui-red:#ff7b72;--ui-stroke-primary:#777",
  light: "--bg:#ffffff;--ui-bg-elevated:#f4f5f7;--ui-text-primary:#1c1e22;--ui-accent:#2563c9;--ui-green:#157a4f;" +
    "--ui-yellow:#8a6100;--ui-purple:#6d3fd1;--ui-red:#b3261e;--ui-stroke-primary:#777",
};

/** A server with two agents (`default`, `b`) and one without the plugin (`c`). */
const server = await start(false);
const profiles = path.join(server.home, "profiles");
for (const [name, enabled] of [["b", `[${PLUGIN}]`], ["c", "[]"]]) {
  fs.cpSync(path.join(server.home, "plugins"), path.join(profiles, name, "plugins"), { recursive: true });
  fs.writeFileSync(path.join(profiles, name, "config.yaml"), `plugins:\n  enabled: ${enabled}\n`);
}
const read = (file) => { try { return fs.readFileSync(path.join(server.home, file), "utf8"); } catch { return ""; } };
// Hermes adds its own `gateway` section to the launch profile once a second one exists; it is not ours.
const own = (dir) => ["config.yaml", ".env"].map((f) => read(path.join(dir, f))
  .replace(/^gateway:\r?\n(?:[ \t].*\r?\n)*/m, "")).join("\n---\n");
const snapshot = (profile) => own(path.join("profiles", profile));

const browser = await chromium.launch({
  args: ["--no-proxy-server"],
  ...(process.env.BROWSER_PATH ? { executablePath: process.env.BROWSER_PATH }
    : { channel: process.env.BROWSER_CHANNEL || "chrome" }),
});

async function open(theme = "dark") {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "de-DE" });
  await context.route((url) => url.origin !== server.origin, (route) => route.abort());
  await context.route(`${server.origin}/__desktop__`, (route) => route.fulfill({ contentType: "text/html", body:
    `<!doctype html><meta charset="utf-8"><style>:root{${THEMES[theme]}}html,body{margin:0;height:100%}` +
    `body{background:var(--bg);color:var(--ui-text-primary);font:14px system-ui,sans-serif}#root{height:100vh}</style>` +
    `<div id="root"></div><script>window.__TOKEN__=${JSON.stringify(server.token)}</script>` +
    `<script type="module" src="/__desktop__.js"></script>` }));
  await context.route(`${server.origin}/__desktop__.js`, (route) =>
    route.fulfill({ contentType: "text/javascript", body: bundle }));
  const page = await context.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(`${server.origin}/__desktop__`);
  await page.locator(".vv-stage").first().waitFor({ timeout: 60000 });
  return page;
}

const profileBadge = (page, name) => page.locator(".vv-badge", { hasText: `Profil: ${name}` }).waitFor();
const focus = (page, profile, options) => page.evaluate(([p, o]) => window.__desktop.focus(p, o), [profile, options]);
const sent = (page) => page.evaluate(() => window.__desktop.state.sent.length);
const tab = (page, name) => page.getByRole("tab", { name }).click();
const stage = (page) => page.locator(`.vv-stage[data-stage="${SPEC.cloud}"]`);
const keyItem = (page) => page.locator(`[data-key="${SPEC.key}"]`);
const notices = (page) => page.locator(".vv-notice, .vv-error").allTextContents();

/** Hold the next response matching `pattern` until release(). The request has reached the server. */
async function hold(page, pattern) {
  let release, arrived;
  const gate = new Promise((r) => { release = r; }), here = new Promise((r) => { arrived = r; });
  let done;
  const finished = new Promise((r) => { done = r; });
  await page.route(pattern, async (route) => {
    const response = await route.fetch();
    arrived();
    await gate;
    await route.fulfill({ response });
    done();
  }, { times: 1 });
  return { arrived: here, release: async () => { release(); await finished; await page.waitForTimeout(400); } };
}

async function mainFlow(page) {
  const info = await page.evaluate(() => ({ plugin: window.__desktop.plugin,
    areas: window.__desktop.contributions.map((c) => c.area) }));
  check("the plugin is opt-in and named like its backend",
    info.plugin.id === PLUGIN && info.plugin.defaultEnabled === false, info.plugin);
  check("page, sidebar entry and command are registered",
    JSON.stringify(info.areas) === JSON.stringify(["routes", "sidebar.nav", "palette"]), info.areas);
  await profileBadge(page, "default");
  check("local only is on by default", await page.getByRole("switch", { name: /Nur lokal/ }).isChecked());

  const handle = stage(page).locator(".vv-handle");
  await handle.focus();
  await page.keyboard.press("Home");
  check("Home moves a stage to the top",
    (await page.locator(".vv-stage").first().getAttribute("data-stage")) === SPEC.cloud);
  await stage(page).getByRole("switch", { name: /einschalten/ }).check();
  await page.getByRole("switch", { name: /Nur lokal/ }).uncheck();
  await stage(page).getByRole("checkbox", { name: /Cloud freigeben/ }).check();
  if (PLUGIN === "vox") {
    await stage(page).getByRole("button", { name: "Einstellungen" }).click();
    await stage(page).locator("summary").filter({ hasText: "Stimmen-ID" }).first().click();
    await stage(page).getByLabel("Stimmen-ID Deutsch").fill("dummy-voice");
  }
  const dialog = page.locator("dialog");
  const save = page.getByRole("button", { name: "Speichern", exact: true });
  const untouched = read("config.yaml");
  await save.click();
  await dialog.waitFor();
  check("a cloud stage needs confirmation", (await dialog.textContent()).includes(SPEC.label));
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  check("Escape saves nothing", read("config.yaml") === untouched);
  await save.click();
  await dialog.getByRole("button", { name: "Freigeben und speichern" }).click();
  await page.getByText("Gespeichert. Gilt ab").waitFor();
  check("the settings are in the profile's config.yaml", read("config.yaml").includes(SPEC.cloud));

  await tab(page, "Schlüssel");
  const dummy = secret();
  await keyItem(page).locator("input").fill(dummy);
  await keyItem(page).getByRole("button", { name: "Speichern" }).click();
  await keyItem(page).getByText("Gesetzt", { exact: true }).waitFor();
  check("the key field empties", (await keyItem(page).locator("input").inputValue()) === "");
  check("the key is in .env only", read(".env").includes(dummy) && !read("config.yaml").includes(dummy));
  check("the key is not in the page", !(await page.content()).includes(dummy));

  await tab(page, "Test");
  await page.getByLabel("Was testen").selectOption("0");
  await page.getByRole("button", { name: "Test starten" }).click();
  await dialog.waitFor();
  check("a remote test asks first", (await dialog.textContent()).includes(SPEC.label));
  await dialog.getByRole("button", { name: "Senden und testen" }).click();
  await page.getByRole("heading", { name: /^Ergebnis/ }).waitFor({ timeout: 90000 });
  check("without network the test reports a network error",
    (await page.locator("tbody").textContent()).includes("Netzwerkfehler"));
  check("the test gets a long timeout", await page.evaluate(() =>
    window.__desktop.state.sent.filter((r) => r.path.startsWith("/test")).every((r) => r.timeoutMs === 70000)));

  await tab(page, "Lokale Modelle");
  await page.locator(".vv-model dd a").first().click();
  check("license links open through the app", await page.evaluate(() => window.__desktop.state.opened.length === 1));
}

/** Nothing typed, shown or still on its way for one agent may appear for, or reach, another. */
async function isolation(page) {
  const before = { a: own(""), b: snapshot("b") };
  const unchanged = () => own("") === before.a && snapshot("b") === before.b;

  await tab(page, "Schlüssel");
  await keyItem(page).locator("input").fill("pending-secret");
  await focus(page, "b");
  await profileBadge(page, "b");
  await tab(page, "Schlüssel");
  check("a pending key is cleared on a switch", (await keyItem(page).locator("input").inputValue()) === "" &&
    !(await page.content()).includes("pending-secret"));
  check("the other agent has its own keys", await keyItem(page).getByText("Nicht gesetzt").isVisible());
  await focus(page, "default");
  await profileBadge(page, "default");
  await tab(page, "Schlüssel");
  check("switching back does not restore it", (await keyItem(page).locator("input").inputValue()) === "");

  await keyItem(page).getByRole("button", { name: /entfernen/ }).click();
  await page.locator("dialog").waitFor();
  await focus(page, "b");
  await profileBadge(page, "b");
  check("an open confirmation closes on a switch", (await page.locator("dialog").count()) === 0);
  await focus(page, "default");
  await profileBadge(page, "default");

  await tab(page, "Kette");
  await stage(page).getByRole("switch", { name: /einschalten/ }).uncheck();
  await focus(page, "b");
  await profileBadge(page, "b");
  check("a draft does not follow", await page.getByText("Alles gespeichert").isVisible() &&
    await page.getByRole("switch", { name: /Nur lokal/ }).isChecked());
  await focus(page, "default");
  await profileBadge(page, "default");
  check("switches alone write nothing", unchanged());

  // The stores already name another agent, React has not re-rendered yet.
  await tab(page, "Kette");
  await stage(page).getByRole("switch", { name: /einschalten/ }).uncheck();
  const count = await sent(page);
  await focus(page, "b", { silent: true });
  await page.getByRole("button", { name: "Speichern", exact: true }).click();
  await page.waitForTimeout(500);
  check("a click in the gap sends nothing", (await sent(page)) === count && unchanged());
  await focus(page, "b");
  await profileBadge(page, "b");

  // A slow answer for the previous agent.
  let held = await hold(page, `**/api/plugins/${PLUGIN}/state*`);
  await focus(page, "default");
  await held.arrived;
  await focus(page, "b");
  await profileBadge(page, "b");
  await held.release();
  check("a late state answer is dropped", await page.locator(".vv-badge", { hasText: "Profil: b" }).isVisible() &&
    await page.getByRole("switch", { name: /Nur lokal/ }).isChecked());

  await focus(page, "default");
  await profileBadge(page, "default");
  await tab(page, "Test");
  await page.getByRole("button", { name: "Test starten" }).click();
  await page.locator("dialog").waitFor();
  // Held: the run after the confirmation, not the server's request for it.
  held = await hold(page, `**/api/plugins/${PLUGIN}/test*`);
  await page.locator("dialog").getByRole("button", { name: "Senden und testen" }).click();
  await held.arrived;
  await focus(page, "b");
  await profileBadge(page, "b");
  await tab(page, "Test");
  await held.release();
  check("a late test result is dropped", (await page.getByRole("heading", { name: /^Ergebnis/ }).count()) === 0);

  await focus(page, "default");
  await profileBadge(page, "default");
  await tab(page, "Schlüssel");
  held = await hold(page, `**/api/plugins/${PLUGIN}/keys/**`);
  await keyItem(page).locator("input").fill(secret());
  await keyItem(page).getByRole("button", { name: "Ersetzen" }).click();
  await held.arrived;
  await focus(page, "b");
  await profileBadge(page, "b");
  await held.release();
  check("a late key answer shows no notice", (await notices(page)).length === 0, await notices(page));
  check("the key went to the agent it was typed for", snapshot("b") === before.b);

  await focus(page, "default");
  await profileBadge(page, "default");
  const wav = Buffer.alloc(44 + 32000);
  wav.write("RIFF", 0); wav.writeUInt32LE(36 + 32000, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22); wav.writeUInt32LE(16000, 24);
  wav.writeUInt32LE(32000, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write("data", 36);
  wav.writeUInt32LE(32000, 40);
  await page.route(`**/api/plugins/${PLUGIN}/test*`, (route) => route.fulfill({ json: {
    status: "ok", transcript: "", text: "", audio: wav.toString("base64"), mime: "audio/wav",
    audio_label: "Testton (nachgestellt)", attempts: [{ stage: SPEC.cloud, status: "ok", latency_ms: 1 }] } }),
  { times: 1 });
  await tab(page, "Test");
  await page.getByRole("button", { name: "Test starten" }).click();
  await page.locator("audio").waitFor();
  await focus(page, "b");
  await profileBadge(page, "b");
  await tab(page, "Test");
  check("an audio preview does not survive a switch", (await page.locator("audio").count()) === 0);

  // The app routes to another agent than the page was loaded for: the backend refuses.
  await focus(page, "default");
  await profileBadge(page, "default");
  await tab(page, "Schlüssel");
  await page.evaluate(() => { window.__desktop.state.route = "b"; });
  await keyItem(page).locator("input").fill(secret());
  await keyItem(page).getByRole("button", { name: "Ersetzen" }).click();
  await page.getByText("Das Profil hat gewechselt").waitFor();
  await profileBadge(page, "b");
  await page.waitForTimeout(500);
  check("a misrouted write is refused by the backend and the reason stays on screen",
    snapshot("b") === before.b && await page.getByText("Das Profil hat gewechselt").isVisible());
  await page.evaluate(() => { window.__desktop.state.route = null; });

  await focus(page, "c");
  await page.getByText("Backend ist für diesen Agenten nicht erreichbar").waitFor();
  check("an agent without the plugin gets a German explanation", (await page.locator(".vv-stage").count()) === 0);
  await focus(page, "default");
  await profileBadge(page, "default");
}

/** Model jobs need weights, so the browser answers for the server. */
async function models(page) {
  let job = null, polls = 0;
  await page.route(`**/api/plugins/${PLUGIN}/state*`, async (route) => {
    const response = await route.fetch();
    const state = await response.json();
    state.jobs = job ? [job] : [];
    await route.fulfill({ response, json: state });
  });
  await page.route(`**/api/plugins/${PLUGIN}/models/**`, async (route) => {
    const { model } = route.request().postDataJSON();
    job = { id: "mock", kind: "download", target: model, state: "running", done_bytes: 42, total_bytes: 100, error: "" };
    await route.fulfill({ json: {} });
  });
  await page.route(`**/api/plugins/${PLUGIN}/jobs**`, async (route) => {
    polls++;
    if (route.request().url().includes("/cancel")) job = { ...job, state: "cancelled" };
    await route.fulfill({ json: { jobs: job ? [job] : [] } });
  });
  await tab(page, "Lokale Modelle");
  const download = () => page.locator(".vv-model").first().getByRole("button", { name: /herunterladen|erneut/ });
  const dialog = page.locator("dialog");
  await download().click();
  check("a download asks for the license", await dialog.getByRole("button", { name: /Lizenz akzeptieren/ }).isVisible());
  await dialog.getByRole("button", { name: /Lizenz akzeptieren/ }).click();
  await page.locator("progress").waitFor();
  await page.getByRole("button", { name: "Abbrechen" }).click();
  await page.getByText("Download abgebrochen").waitFor();
  check("a cancelled download offers retry", await page.getByRole("button", { name: /erneut versuchen/ }).isVisible());
  await download().click();
  await dialog.getByRole("button", { name: /Lizenz akzeptieren/ }).click();
  await page.locator("progress").waitFor();
  await page.waitForTimeout(1500);
  await page.evaluate(() => window.__desktop.unmount());
  const last = polls;
  await page.waitForTimeout(2500);
  check("polling stops when the page goes away", last > 0 && polls === last, { last, polls });
}

/** The vendor is unreachable here: a cache file as the backend writes it stands in for its answer. */
function cacheCatalog(fetchedAt) {
  const key = new RegExp(`^${SPEC.key}=['"]?([^'"\\r\\n]+)`, "m").exec(read(".env"))[1];
  const record = (id, languages = [], extra = {}) => ({ id, name: id, languages, ...extra });
  const salt = "fixture";
  const folder = path.join(server.home, `${PLUGIN}-catalog`);
  fs.mkdirSync(folder, { recursive: true });
  fs.writeFileSync(path.join(folder, `${SPEC.cloud}.json`), JSON.stringify({
    salt, key: createHash("sha256").update(`${salt}\0${key}`).digest("hex"), fetched_at: fetchedAt, truncated: false,
    models: [record("fixture-new", ["de", "en"]), record("fixture-english", ["en"]),
      record("fixture-old", [], { deprecated: true, note: "Ersatz: fixture-new" })],
    voices: PLUGIN === "vox" ? [record("voice-german", ["de"], { name: "Anna" }), record("voice-english", ["en"])] : null,
  }));
}

async function catalog() {
  const box = (page) => page.locator(`[data-catalog="${SPEC.cloud}"]`);
  const settings = async (page) => {
    await stage(page).getByRole("button", { name: "Einstellungen" }).click();
    await box(page).waitFor();
  };
  const offered = (page) => stage(page).getByLabel("Modell", { exact: true }).locator("option").allTextContents();

  cacheCatalog(Date.now() / 1000);
  let page = await open();
  await page.getByLabel("Sprache", { exact: true }).selectOption("de");
  await settings(page);
  check("a fresh cache is shown with its time", (await box(page).textContent()).includes("Stand:"));
  let models = await offered(page);
  check("cached models are offered and deprecated ones are marked", models.includes("fixture-new") &&
    models.some((m) => m.startsWith("fixture-old – veraltet: Ersatz")), models);
  check("models without the chosen language are hidden", !models.includes("fixture-english"), models);
  if (PLUGIN === "vox") {
    const listed = (code) => stage(page).locator(`select[data-voice="${code}"] option`)
      .evaluateAll((nodes) => nodes.map((n) => n.value));
    const german = await listed("de"), english = await listed("en");
    check("voice shows its name and retains its ID", await stage(page).locator("option[value=voice-german]").textContent() === "Anna");
    check("voices are offered by language", german.includes("voice-german") && !german.includes("voice-english") &&
      english.includes("voice-english"), { german, english });
  }
  check("open settings: text contrast at least 4.5:1", (await contrast(page, ".vv-options-panel")).ratio >= 4.5);
  await box(page).getByRole("button", { name: /Katalog aktualisieren/ }).click();
  await box(page).getByRole("alert").waitFor({ timeout: 60000 });
  check("a failed refresh says so and keeps the list",
    (await box(page).getByRole("alert").textContent()).includes("Netzwerkfehler") &&
    (await offered(page)).includes("fixture-new"));
  await stage(page).getByLabel("Modell", { exact: true }).selectOption("fixture-new");
  await page.getByRole("button", { name: "Speichern", exact: true }).click();
  await page.getByText("Gespeichert. Gilt ab").waitFor();
  check("a discovered model is saved", read("config.yaml").includes("fixture-new"));
  check("no page errors with a catalog", page.errors.length === 0, page.errors);
  await page.context().close();

  cacheCatalog(1);
  page = await open();
  const asked = page.waitForResponse((r) => r.url().includes(`/catalog/${SPEC.cloud}`), { timeout: 60000 });
  await settings(page);
  check("an expired cache is refreshed when the settings open", (await asked).ok());
  await page.getByRole("switch", { name: /Nur lokal/ }).check();
  await page.getByRole("button", { name: "Speichern", exact: true }).click();
  await page.getByText("Gespeichert. Gilt ab").waitFor();
  check("local only disables the refresh",
    await box(page).getByRole("button", { name: /Katalog aktualisieren/ }).isDisabled());
  await page.context().close();
}

async function appearance(theme) {
  const page = await open(theme);
  for (const [width, height] of [[1280, 900], [390, 844], [320, 700]]) {
    await page.setViewportSize({ width, height });
    for (const [name, slug] of [["Kette", "chain"], ["Lokale Modelle", "models"], ["Schlüssel", "keys"], ["Test", "test"]]) {
      await tab(page, name);
      await page.locator(".vv-card").first().waitFor();
      const overflow = await page.locator(".vv-page").evaluate((n) => n.scrollWidth - n.clientWidth);
      check(`${theme} ${width}px ${name}: no horizontal overflow`, overflow <= 1, overflow);
      if (slug === "chain") {
        const opaque = await page.locator(".vv-savebar").evaluate((bar) => {
          bar.style.setProperty("--ui-bg-elevated", "initial");
          const layer = getComputedStyle(bar, "::before");
          const solid = layer.backgroundImage !== "none" && layer.backgroundColor.startsWith("rgb(");
          bar.style.removeProperty("--ui-bg-elevated");
          return solid;
        });
        check(`${theme} ${width}px: save bar has an opaque fallback`, opaque);
      }
      const worst = await contrast(page, ".vv-page");
      check(`${theme} ${width}px ${name}: text contrast at least 4.5:1`, worst.ratio >= 4.5, worst);
      if (SHOTS) {
        fs.mkdirSync(SHOTS, { recursive: true });
        await page.screenshot({ path: path.join(SHOTS, `${PLUGIN}-desktop-${theme}-${width}-${slug}.png`) });
      }
    }
    await tab(page, "Lokale Modelle");
    await page.locator(".vv-model").first().getByRole("button", { name: /herunterladen/ }).click();
    const box = await page.locator("dialog").boundingBox();
    check(`${theme} ${width}px: the dialog is centered and fits`, box.x >= 0 && box.y > 0 &&
      box.x + box.width <= width && Math.abs(box.x - (width - box.x - box.width)) < 2, box);
    if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${PLUGIN}-desktop-${theme}-${width}-dialog.png`) });
    await page.keyboard.press("Escape");
  }
  await tab(page, "Kette");
  check("the page scrolls itself", await page.locator(".vv-page").evaluate((n) => {
    n.scrollTop = 10000; return n.scrollTop > 0; }));
  check(`${theme}: no page errors`, page.errors.length === 0, page.errors);
  await page.context().close();
}

try {
  console.log(`desktop plugin ${PLUGIN} (backend: ${AGENT})`);
  const page = await open();
  await mainFlow(page);
  await isolation(page);
  await models(page);
  check("no page errors", page.errors.length === 0, page.errors);
  await page.context().close();
  await catalog();
  for (const theme of ["dark", "light"]) await appearance(theme);
} catch (error) {
  crashed(error);
} finally {
  await server.stop();
  await browser.close();
}
console.log(`${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
