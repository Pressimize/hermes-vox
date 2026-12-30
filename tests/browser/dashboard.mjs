// Browser regression tests for the dashboard page. Identical in hermes-verba and hermes-vox.
// Every run uses a new temporary home, random dummy credentials and a server without outbound network.
//   HERMES_AGENT_DIR  checkout of the installed Hermes (required)
//   HERMES_PYTHON     its Python (default: <HERMES_AGENT_DIR>/venv)
//   BROWSER_CHANNEL   chrome (default), msedge, chromium ...   BROWSER_PATH  or an executable
//   FFMPEG_PATH       Vox only, if ffmpeg is not on PATH
//   SHOTS_DIR         optional, screenshots are written there
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { chromium } from "playwright-core";
import { PLUGIN, SPEC, SHOTS, secret, check, crashed, contrast, start, failed, passed } from "./lib.mjs";

async function browse(browser, server, { token = true } = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "de-DE" });
  if (token) await context.addInitScript(`window.__HERMES_SESSION_TOKEN__ = ${JSON.stringify(server.token)};`);
  await context.route((url) => url.protocol.startsWith("http") && url.origin !== server.origin,
    (route) => route.abort());
  const page = await context.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  return page;
}

const open = async (page, server) => {
  await page.goto(`${server.origin}/${PLUGIN}`);
  await page.locator(".vv-stage").first().waitFor({ timeout: 60000 });
  await page.getByRole("button", { name: "No thanks" }).click({ timeout: 3000 }).catch(() => {});
};
const shot = async (page, name) => {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${PLUGIN}-${name}.png`) });
};
const order = (page) => page.locator(".vv-stage").evaluateAll((n) => n.map((e) => e.dataset.stage));
const read = (server, name) => {
  try { return fs.readFileSync(path.join(server.home, name), "utf8"); } catch { return ""; }
};

async function mainFlow(page, server) {
  const bodies = [];
  page.on("response", async (r) => {
    if (r.url().includes("/api/plugins/")) { try { bodies.push(await r.text()); } catch { /* aborted */ } }
  });
  await open(page, server);
  check("page renders", await page.locator(".vv-header h1").isVisible());
  check("local only is on by default", await page.getByRole("switch", { name: /Nur lokal/ }).isChecked());
  check("every stage starts off", (await page.locator(".vv-controls input:checked").count()) === 0);

  const before = await order(page);
  const row = page.locator(`.vv-stage[data-stage="${SPEC.cloud}"]`);
  const handle = row.locator(".vv-handle");
  await handle.focus();
  await page.keyboard.press("Home");
  check("Home moves a stage to the top", (await order(page))[0] === SPEC.cloud);
  check("focus stays on the moved handle", await handle.evaluate((n) => n === document.activeElement));
  await page.keyboard.press("ArrowDown");
  check("ArrowDown moves one position", (await order(page))[1] === SPEC.cloud);
  check("the move is announced",
    (await page.locator(".vv-sr").textContent()).includes(`Position 2 von ${before.length}`));
  // The page gives the handle its focus back after each move; only then does the next key reach it.
  const settled = (position) => page.waitForFunction(([stage, position]) => {
    const rows = [...document.querySelectorAll(".vv-stage")];
    return rows[position]?.dataset.stage === stage && rows[position].contains(document.activeElement);
  }, [SPEC.cloud, position]);
  await settled(1);
  await page.keyboard.press("ArrowUp");
  await settled(0);
  // Tall enough that the sticky save bar cannot cover the drop target.
  await page.setViewportSize({ width: 1280, height: 1800 });
  // A drag started in the same frame as the keyboard moves and the resize is lost in headless Chrome.
  await page.waitForTimeout(1000);
  let now = await order(page);
  await page.locator(".vv-stage").nth(2).locator(".vv-handle").dragTo(page.locator(".vv-stage").nth(1));
  const dragged = await order(page);
  check("drag and drop reorders", dragged[1] === now[2] && dragged[2] === now[1], { now, dragged });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.locator(".vv-stage").nth(1).getByRole("button", { name: / nach oben$/ }).click();
  check("the up button reorders", (await order(page))[0] === dragged[1]);
  await handle.focus();
  await page.keyboard.press("Home");

  await row.getByRole("switch", { name: /einschalten/ }).check();
  await page.getByRole("switch", { name: /Nur lokal/ }).uncheck();
  await row.getByRole("checkbox", { name: /Cloud freigeben/ }).check();
  if (PLUGIN === "vox") {
    // Without a voice this stage sends nothing and the network check below would prove nothing.
    await row.getByRole("button", { name: "Einstellungen" }).click();
    await row.locator("summary").filter({ hasText: "Stimmen-ID" }).first().click();
    await row.getByLabel("Stimmen-ID Deutsch").fill("dummy-voice");
  }
  const save = page.getByRole("button", { name: "Speichern", exact: true });
  const dialog = page.locator("dialog");
  const untouched = read(server, "config.yaml");
  await save.click();
  await dialog.waitFor();
  check("a cloud stage needs confirmation", (await dialog.textContent()).includes(SPEC.label));
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  check("Escape saves nothing", read(server, "config.yaml") === untouched);
  await save.click();
  await dialog.getByRole("button", { name: "Freigeben und speichern" }).click();
  await page.getByText("Gespeichert. Gilt ab").waitFor();
  const saved = await order(page);
  await page.reload();
  await page.locator(".vv-stage").first().waitFor({ timeout: 60000 });
  check("order survives a reload", JSON.stringify(await order(page)) === JSON.stringify(saved));
  check("switch survives a reload", await row.getByRole("switch", { name: /einschalten/ }).isChecked());

  await page.getByRole("tab", { name: "Schlüssel" }).click();
  const item = page.locator(`[data-key="${SPEC.key}"]`);
  const dummy = secret();
  await item.locator("input").fill(dummy);
  await item.getByRole("button", { name: "Speichern" }).click();
  await item.getByText("Gesetzt", { exact: true }).waitFor();
  check("the key field empties", (await item.locator("input").inputValue()) === "");
  check("the key is not in the page", !(await page.content()).includes(dummy));
  check("the key is in the profile .env", read(server, ".env").includes(dummy));
  check("the key is not in config.yaml", !read(server, "config.yaml").includes(dummy));

  await page.getByRole("tab", { name: "Test" }).click();
  await page.getByLabel("Was testen").selectOption("0");
  await page.getByRole("button", { name: "Test starten" }).click();
  await dialog.waitFor();
  check("a remote test asks first", (await dialog.textContent()).includes(SPEC.label));
  await dialog.getByRole("button", { name: "Senden und testen" }).click();
  await page.getByRole("heading", { name: /^Ergebnis/ }).waitFor({ timeout: 90000 });
  check("without network the test reports a network error",
    (await page.locator("tbody").textContent()).includes("Netzwerkfehler"),
    await page.locator("tbody").textContent());
  check("no response contains the key", !bodies.some((b) => b.includes(dummy)));
  check("the server log does not contain the key", !server.log().includes(dummy));
}

/** Download, cancel, retry and preview need model weights, so the browser answers for the server. */
async function mocked(page, server) {
  let job = null;
  const unexpected = [];
  await page.route(`**/api/plugins/${PLUGIN}/state*`, async (route) => {
    const response = await route.fetch();
    const state = await response.json();
    state.jobs = job ? [job] : [];
    await route.fulfill({ response, json: state });
  });
  await page.route(`**/api/plugins/${PLUGIN}/models/**`, async (route) => {
    const action = new URL(route.request().url()).pathname.split("/").pop();
    if (action !== "download") unexpected.push(action);
    const { model } = route.request().postDataJSON();
    job = { id: "mock", kind: "download", target: model, state: "running", done_bytes: 42, total_bytes: 100, error: "" };
    await route.fulfill({ json: {} });
  });
  await page.route(`**/api/plugins/${PLUGIN}/jobs**`, async (route) => {
    if (route.request().url().includes("/cancel")) job = { ...job, state: "cancelled" };
    await route.fulfill({ json: { jobs: job ? [job] : [] } });
  });
  await page.getByRole("tab", { name: "Lokale Modelle" }).click();
  const first = page.locator(".vv-model").first();
  await first.getByRole("button", { name: /herunterladen/ }).click();
  const dialog = page.locator("dialog");
  await dialog.waitFor();
  check("a download asks for the license", await dialog.getByRole("button", { name: /Lizenz akzeptieren/ }).isVisible());
  await dialog.getByRole("button", { name: /Lizenz akzeptieren/ }).click();
  await page.locator("progress").waitFor();
  await page.getByRole("button", { name: "Abbrechen" }).click();
  await page.getByText("Download abgebrochen").waitFor();
  check("a cancelled download offers retry", await page.getByRole("button", { name: /erneut versuchen/ }).isVisible());
  check("only the mocked download action was requested", unexpected.length === 0, unexpected);

  const audio = Buffer.alloc(44 + 32000);
  audio.write("RIFF", 0); audio.writeUInt32LE(36 + 32000, 4); audio.write("WAVEfmt ", 8);
  audio.writeUInt32LE(16, 16); audio.writeUInt16LE(1, 20); audio.writeUInt16LE(1, 22); audio.writeUInt32LE(16000, 24);
  audio.writeUInt32LE(32000, 28); audio.writeUInt16LE(2, 32); audio.writeUInt16LE(16, 34); audio.write("data", 36);
  audio.writeUInt32LE(32000, 40);
  await page.route(`**/api/plugins/${PLUGIN}/test*`, (route) => route.fulfill({ json: {
    status: "ok", transcript: "", text: "", audio: audio.toString("base64"), mime: "audio/wav",
    audio_label: "Testton (nachgestellt)", attempts: [{ stage: SPEC.cloud, status: "ok", latency_ms: 1 }] } }));
  await page.getByRole("tab", { name: "Test" }).click();
  await page.getByRole("button", { name: "Test starten" }).click();
  if (await dialog.count()) await dialog.getByRole("button", { name: "Senden und testen" }).click();
  await page.locator("audio").waitFor();
  check("a returned audio preview decodes", await page.locator("audio").evaluate((a) => new Promise((done) => {
    if (a.readyState) done(a.duration > 0.9); else a.onloadedmetadata = () => done(a.duration > 0.9);
  })));
  await page.unrouteAll({ behavior: "wait" });
}

/** All tabs and a dialog, wide and narrow, in one theme. */
async function appearance(page, server, theme) {
  const response = await fetch(`${server.base}/api/dashboard/theme`, { method: "PUT",
    headers: { "Content-Type": "application/json", "X-Hermes-Session-Token": server.token },
    body: JSON.stringify({ name: theme }) });
  check(`${theme}: theme can be selected`, response.ok, response.status);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(server.base);
  await page.evaluate(() => localStorage.clear());
  await open(page, server);
  const background = await page.evaluate(() => getComputedStyle(document.documentElement)
    .getPropertyValue("--background-base").trim());
  console.log(`     ${theme}: --background-base ${background}`);
  for (const [width, height] of [[1280, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    for (const [tab, slug] of [["Kette", "chain"], ["Lokale Modelle", "models"], ["Schlüssel", "keys"], ["Test", "test"]]) {
      await page.getByRole("tab", { name: tab }).click();
      await page.locator(".vv-card").first().waitFor();
      const overflow = await page.evaluate(() => Math.max(...[document.documentElement,
        document.querySelector(".vv-page")].map((n) => n.scrollWidth - n.clientWidth)));
      check(`${theme} ${width}px ${tab}: no horizontal overflow`, overflow <= 1, overflow);
      const worst = await contrast(page, ".vv-page");
      check(`${theme} ${width}px ${tab}: text contrast at least 4.5:1`, worst.ratio >= 4.5, worst);
      await shot(page, `${theme}-${width}-${slug}`);
    }
    await page.getByRole("tab", { name: "Lokale Modelle" }).click();
    await page.locator(".vv-model").first().getByRole("button", { name: /herunterladen/ }).click();
    const dialog = page.locator("dialog");
    await dialog.waitFor();
    const box = await dialog.boundingBox();
    check(`${theme} ${width}px: the dialog fits the screen`,
      box.x >= 0 && box.y >= 0 && box.x + box.width <= width && box.y + box.height <= height, box);
    const worst = await contrast(page, "dialog");
    check(`${theme} ${width}px: dialog contrast at least 4.5:1`, worst.ratio >= 4.5, worst);
    await shot(page, `${theme}-${width}-dialog`);
    await page.keyboard.press("Escape");
  }
}

/** The stage for the user's own server: address, consent and catalog, against a fixture on loopback. */
async function ownServer(browser) {
  const asked = [];
  const fixture = http.createServer((request, response) => {
    asked.push({ url: request.url, auth: request.headers.authorization });
    const data = request.url.startsWith("/v1/voices") ? [{ id: "fixture-voice", name: "Fixture", languages: ["de"] }]
      : [{ id: "fixture-model" }];
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify({ data }));
  });
  await new Promise((done) => fixture.listen(0, "127.0.0.1", done));
  const address = `http://127.0.0.1:${fixture.address().port}`;
  const server = await start(false);
  try {
    const page = await browse(browser, server);
    await open(page, server);
    const dummy = secret();
    await page.getByRole("tab", { name: "Schlüssel" }).click();
    const item = page.locator(`[data-key="${SPEC.ownKey}"]`);
    await item.locator("input").fill(dummy);
    await item.getByRole("button", { name: "Speichern" }).click();
    await item.getByText("Gesetzt", { exact: true }).waitFor();
    await page.getByRole("tab", { name: "Kette" }).click();
    const row = page.locator(`.vv-stage[data-stage="${SPEC.own}"]`);
    check("own server: it is labelled as such", await row.getByText("Eigener Server", { exact: true }).isVisible());
    check("own server: the address is reported missing", (await row.textContent()).includes("Server-Adresse"));
    await row.getByRole("button", { name: "Einstellungen" }).click();
    await row.getByLabel("Server-Adresse").fill(address);
    await row.getByRole("switch", { name: /einschalten/ }).check();
    await page.getByRole("switch", { name: /Nur lokal/ }).uncheck();
    await row.getByRole("checkbox", { name: /Netzwerk freigeben/ }).check();
    check("own server: nothing is asked before saving", asked.length === 0, asked);
    await page.getByRole("button", { name: "Speichern", exact: true }).click();
    const dialog = page.locator("dialog");
    await dialog.waitFor();
    check("own server: the consent names the address", (await dialog.textContent()).includes(address));
    await dialog.getByRole("button", { name: "Freigeben und speichern" }).click();
    await page.getByText("Gespeichert. Gilt ab").waitFor();
    // A newly saved entry gets a new row, so its settings are closed again; opening them loads the catalog.
    await row.getByRole("button", { name: "Einstellungen" }).click();
    await row.locator('option[value="fixture-model"]').waitFor({ state: "attached", timeout: 40000 });
    check("own server: the models come from the server", asked[0]?.url === "/v1/models", asked);
    check("own server: the key goes to the server", asked.every((a) => a.auth === `Bearer ${dummy}`));
    await row.locator("summary").filter({ hasText: "Modell-ID" }).click();
    await row.getByLabel("Modell-ID").fill("manual-model");
    if (PLUGIN === "vox") {
      await row.getByLabel("Modell", { exact: true }).selectOption("fixture-model");
      await row.locator('select[data-voice="de"]').selectOption("fixture-voice");
      check("own server: a voice is not offered for another language",
        (await row.locator('select[data-voice="en"] option[value="fixture-voice"]').count()) === 0);
    }
    await page.getByRole("button", { name: "Speichern", exact: true }).click();
    await page.getByText("Gespeichert. Gilt ab").waitFor();
    check("own server: the address is saved", read(server, "config.yaml").includes(address));
    check("own server: the key is not in config.yaml", !read(server, "config.yaml").includes(dummy));
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(() => Math.max(...[document.documentElement,
        document.querySelector(".vv-page")].map((n) => n.scrollWidth - n.clientWidth)));
      check(`own server ${width}px: no horizontal overflow`, overflow <= 1, overflow);
      const worst = await contrast(page, ".vv-page");
      check(`own server ${width}px: text contrast at least 4.5:1`, worst.ratio >= 4.5, worst);
    }
    check("own server: no page errors", page.errors.length === 0, page.errors);
    await page.context().close();
  } finally {
    await server.stop();
    fixture.close();
  }
}

async function loginMode(browser) {
  const server = await start(true);
  try {
    const root = `/api/plugins/${PLUGIN}`;
    const routes = [["GET", "/state"], ["GET", "/jobs"], ["PUT", "/settings"], ["PUT", `/keys/${SPEC.key}`],
      ["DELETE", `/keys/${SPEC.key}`], ["POST", "/models/download"], ["POST", "/jobs/x/cancel"], ["POST", "/test"]];
    const call = async (method, url, headers = {}, body) => (await fetch(server.base + url, { method,
      headers: { "Content-Type": "application/json", ...headers }, redirect: "manual",
      body: body ?? (method === "PUT" || method === "POST" ? "{}" : undefined) })).status;
    const refused = async (name, headers) => {
      const codes = [];
      for (const [method, route] of routes) codes.push(await call(method, root + route, headers));
      check(`login mode: every route refuses ${name}`, codes.every((c) => c === 401), codes);
    };
    await refused("a request without session", {});
    await refused("an unprovisioned session token", { "X-Hermes-Session-Token": server.token });
    await refused("a forged cookie", { Cookie: `hermes_session_at=${secret()}; hermes_session_rt=${secret()}` });
    const signIn = (password) => fetch(`${server.base}/auth/password-login`, { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: "basic", username: "tester", password }) });
    check("login mode: a wrong password is refused", (await signIn(secret())).status === 401);

    const page = await browse(browser, server, { token: false });
    await page.goto(`${server.origin}/${PLUGIN}`);
    check("login mode: the page redirects to sign-in", new URL(page.url()).pathname === "/login", page.url());
    const login = await page.evaluate(async (password) => (await fetch("/auth/password-login", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: "basic", username: "tester", password }) })).status, server.password);
    check("login mode: the right password signs in", login === 200, login);
    await open(page, server);
    check("login mode: the page works with the session cookie", await page.locator(".vv-header h1").isVisible());
    await page.getByRole("tab", { name: "Schlüssel" }).click();
    const item = page.locator(`[data-key="${SPEC.key}"]`);
    await item.locator("input").fill(secret());
    await item.getByRole("button", { name: "Speichern" }).click();
    await item.getByText("Gesetzt", { exact: true }).waitFor();
    check("login mode: writing works with the session cookie", read(server, ".env").includes(`${SPEC.key}=`));
    const stale = (await page.context().cookies()).map((c) => `${c.name}=${c.value}`).join("; ");
    check("login mode: a copied session cookie is accepted before sign-out",
      (await call("GET", `${root}/state`, { Cookie: stale })) === 200);
    check("login mode: a cookie write from a foreign origin is refused", (await call("DELETE",
      `${root}/keys/${SPEC.key}`, { Cookie: stale, Origin: "http://other.test" })) === 403);
    await page.evaluate(() => fetch("/auth/logout", { method: "POST" }));
    await refused("the signed-out browser's cookie", { Cookie: stale });
    check("login mode: no page errors", page.errors.length === 0, page.errors);
    await page.context().close();
  } finally {
    await server.stop();
  }
}

const browser = await chromium.launch({
  args: ["--no-proxy-server", "--host-resolver-rules=MAP dashboard.test 127.0.0.1"],
  ...(process.env.BROWSER_PATH ? { executablePath: process.env.BROWSER_PATH }
    : { channel: process.env.BROWSER_CHANNEL || "chrome" }),
});
let server;
try {
  console.log(`plugin ${PLUGIN}`);
  server = await start(false);
  const page = await browse(browser, server);
  await mainFlow(page, server);
  await mocked(page, server);
  for (const theme of ["default", "nous-blue"]) await appearance(page, server, theme);
  check("no page errors", page.errors.length === 0, page.errors);
  await server.stop();
  server = undefined;
  await ownServer(browser);
  await loginMode(browser);
} catch (error) {
  crashed(error);
} finally {
  if (server) await server.stop();
  await browser.close();
}
console.log(`${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
