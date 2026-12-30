// Shared by dashboard.mjs and desktop.mjs: a throwaway dashboard server, result counting, contrast.
import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO = path.resolve(HERE, "..", "..");
export const PLUGIN = JSON.parse(fs.readFileSync(path.join(REPO, "dashboard", "manifest.json"), "utf8")).name;
export const SPEC = {
  verba: { cloud: "groq", label: "Groq", key: "GROQ_API_KEY", own: "crispasr", ownKey: "CRISPASR_API_KEY" },
  vox: { cloud: "elevenlabs", label: "ElevenLabs", key: "ELEVENLABS_API_KEY", own: "sonora", ownKey: "SONORA_API_KEY" },
}[PLUGIN];
export const AGENT = process.env.HERMES_AGENT_DIR;
if (!AGENT) { console.error("Set HERMES_AGENT_DIR to the installed hermes-agent directory."); process.exit(2); }
export const PYTHON = process.env.HERMES_PYTHON || path.join(AGENT, "venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
export const SHOTS = process.env.SHOTS_DIR;
export const secret = () => `dummy-${randomBytes(16).toString("hex")}`;

export let failed = 0, passed = 0;
export const crashed = (error) => { failed++; console.error(error); };
export function check(name, ok, info = "") {
  ok ? passed++ : failed++;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok || info === "" ? "" : "  " + JSON.stringify(info)}`);
}

const freePort = () => new Promise((done) => {
  const server = net.createServer().listen(0, "127.0.0.1", () => {
    const { port } = server.address();
    server.close(() => done(port));
  });
});

/** A dashboard on a throwaway home. `login` puts it behind username/password sign-in. */
export async function start(login) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "dashboard-test-"));
  const home = path.join(root, "home");
  const plugin = path.join(home, "plugins", PLUGIN);
  fs.cpSync(REPO, plugin, { recursive: true,
    filter: (source) => !/(^|[\\/])(\.git|tests|docs|node_modules|__pycache__)$/.test(source) });
  const password = secret(), token = secret();
  const port = await freePort();
  // Behind sign-in the browser uses this name (mapped to loopback): a public URL engages the gate.
  const origin = login ? `http://dashboard.test:${port}` : `http://127.0.0.1:${port}`;
  const config = [`plugins:`, `  enabled: [${PLUGIN}]`];
  if (login) {
    config.push("dashboard:", `  public_url: ${origin}`, "  basic_auth:",
      "    username: tester", `    password: ${password}`, `    secret: ${secret()}`);
  }
  fs.writeFileSync(path.join(home, "config.yaml"), config.join("\n") + "\n");

  const env = {};
  for (const name of ["PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "LANG", "FFMPEG_PATH"]) {
    if (process.env[name]) env[name] = process.env[name];
  }
  for (const name of ["HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"]) env[name] = root;
  // Without HERMES_DISABLE_LAZY_INSTALLS a new home makes Hermes try to sync its dependencies on start.
  Object.assign(env, { HERMES_HOME: home, HERMES_DISABLE_LAZY_INSTALLS: "1",
    HTTP_PROXY: "http://127.0.0.1:9", HTTPS_PROXY: "http://127.0.0.1:9", NO_PROXY: "127.0.0.1,localhost" });

  // Behind sign-in no token is provisioned: Hermes would accept a provisioned one as a second credential.
  if (!login) env.HERMES_DASHBOARD_SESSION_TOKEN = token;

  const child = spawn(PYTHON, ["-I", "-B", path.join(HERE, "serve.py"), AGENT, String(port)], { env, cwd: root,
    detached: process.platform !== "win32" });
  let log = "";
  child.stdout.on("data", (d) => { log += d; });
  child.stderr.on("data", (d) => { log += d; });
  const base = `http://127.0.0.1:${port}`;
  const stop = async () => {
    if (child.exitCode === null) {
      const gone = new Promise((r) => child.once("exit", r));
      // The dashboard starts a helper gateway, and the Windows venv python.exe is only a launcher: end the tree.
      if (process.platform === "win32") spawnSync("taskkill", ["/T", "/F", "/PID", String(child.pid)]);
      else process.kill(-child.pid);
      await gone;
    }
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
  };
  for (let i = 0; i < 240; i++) {
    try { if ((await fetch(`${base}/api/health`)).ok) return { base, origin, home, token, password, stop, log: () => log }; }
    catch { /* not listening yet */ }
    if (child.exitCode !== null) break;
    await new Promise((r) => setTimeout(r, 500));
  }
  console.error(log.slice(-4000));
  await stop();
  throw new Error("dashboard did not start");
}

/** Lowest text contrast below `selector`, composited over its ancestors' background colors. */
export const contrast = (page, selector) => page.evaluate((selector) => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const g = canvas.getContext("2d", { willReadFrequently: true });
  const paint = (color, alpha = 1) => { g.globalAlpha = alpha; g.fillStyle = color; g.fillRect(0, 0, 1, 1); };
  const pixel = () => [...g.getImageData(0, 0, 1, 1).data].slice(0, 3);
  const light = (rgb) => rgb.map((v) => v / 255).map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  let worst = { ratio: 21, text: "" };
  for (const node of document.querySelectorAll(`${selector}, ${selector} *`)) {
    const text = [...node.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim();
    const box = node.getBoundingClientRect();
    if (!text || box.width < 2 || box.height < 2 || node.closest(".vv-sr, option, :disabled")) continue;
    const chain = [];
    for (let n = node; n; n = n.parentElement) chain.unshift(n);
    paint("#fff");
    for (const n of chain) paint(getComputedStyle(n).backgroundColor);
    const behind = pixel();
    paint(getComputedStyle(node).color, chain.reduce((a, n) => a * Number(getComputedStyle(n).opacity), 1));
    const [hi, lo] = [light(pixel()), light(behind)].sort((a, b) => b - a);
    const ratio = (hi + 0.05) / (lo + 0.05);
    if (ratio < worst.ratio) worst = { ratio: Math.round(ratio * 100) / 100, text: text.slice(0, 40) };
  }
  return worst;
}, selector);

