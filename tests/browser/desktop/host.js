// Stands in for the app shell: loads desktop/plugin.js, gives it a ctx and mounts its page.
import * as React from "react";
import { createRoot } from "react-dom/client";
import { focus, host } from "@hermes/plugin-sdk";
import plugin from "../../../desktop/plugin.js";

const contributions = [];
const state = { opened: [], sent: [], route: null };

const ctx = {
  registerMany(list) { contributions.push(...list); },
  // ctx.rest goes to the focused agent's backend; errors read like Electron's IPC rejections.
  async rest(path, options = {}) {
    const profile = state.route || host.state.profile.get();
    const url = new URL(`/api/plugins/${plugin.id}${path}`, location.origin);
    if (profile !== "default") url.searchParams.set("profile", profile);
    state.sent.push({ method: options.method || "GET", path, profile, timeoutMs: options.timeoutMs });
    const response = await fetch(url, {
      method: options.method || "GET",
      headers: { "Content-Type": "application/json", "X-Hermes-Session-Token": window.__TOKEN__ },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
    const text = await response.text();
    if (!response.ok) throw new Error(`Error invoking remote method 'hermes:api': Error: ${response.status}: ${text}`);
    return JSON.parse(text);
  },
  os: { async openExternal(url) { state.opened.push(url); return true; } },
};

plugin.register(ctx);
const root = createRoot(document.getElementById("root"));
const page = contributions.find((c) => c.area === "routes");
root.render(React.createElement(React.Fragment, null, page.render()));

window.__desktop = { plugin: { id: plugin.id, name: plugin.name, defaultEnabled: plugin.defaultEnabled },
  contributions, state, focus, unmount: () => root.unmount() };
