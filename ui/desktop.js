/* Hermes Desktop and Webapp adapter. ui/build.py puts ui/core.js and the styles at the markers.
   One copy of this file serves every agent, so everything on screen is bound to the (connection, agent)
   it was loaded for: a switch remounts the page, and late answers are dropped. */
import * as sdk from "@hermes/plugin-sdk";
import * as React from "react";

var NAME = /*NAME*/;
var TITLE = /*TITLE*/;
var ICON = /*ICON*/;
var CSS = /*CSS*/;
var host = sdk.host;

/*CORE*/

/* The agent ctx.rest reaches right now; the same stores it reads. */
function scopeKey() {
  var owner = host.state.focusedSessionOwner.get();
  return JSON.stringify([
    (owner && owner.connectionId) || host.state.connectionId.get() || "",
    (owner && owner.profile) || host.state.profile.get() || "",
    sdk.gatewayActivationEpoch ? sdk.gatewayActivationEpoch() : 0
  ]);
}

/* ctx.rest rejects with "<status>: <body>", possibly behind an IPC prefix. */
function failure(error) {
  var found = /\b(\d{3}): ([\s\S]*)$/.exec(String((error && error.message) || ""));
  var data = {};
  if (found) {
    try { data = JSON.parse(found[2]) || {}; } catch (ignored) { data = {}; }
  }
  var text = typeof data.error === "string" ? data.error
    : found && found[1] === "404" ? "Das Backend ist für diesen Agenten nicht erreichbar. Plugin für den " +
      "Agenten aktivieren (plugins.enabled) und Hermes neu starten."
      : "Anfrage an Hermes fehlgeschlagen" + (found ? " (HTTP " + found[1] + ")." : ".");
  var out = new Error(text);
  out.data = data;
  return out;
}

function transport(ctx, key) {
  var never = new Promise(function () {});
  return function (method, path, body, timeout) {
    // The agent may have changed before React re-rendered: then nothing is sent at all.
    if (scopeKey() !== key) return never;
    var options = { method: method, timeoutMs: timeout || 30000 };
    if (body !== undefined) options.body = body;
    return ctx.rest(path, options).then(function (data) {
      return scopeKey() === key ? data : never;
    }, function (error) {
      if (scopeKey() !== key) return never;
      throw failure(error);
    });
  };
}

function Bound(props) {
  var Page = React.useState(function () {
    return createPage({
      React: React, name: NAME, css: CSS, call: transport(props.ctx, props.scope),
      openLink: function (url) { props.ctx.os.openExternal(url); }
    });
  })[0];
  return React.createElement(Page);
}

function Root(props) {
  // Subscribed only to re-render; the key itself is read from the stores.
  sdk.useValue(host.state.profile);
  sdk.useValue(host.state.connectionId);
  sdk.useValue(host.state.focusedSessionOwner);
  if (sdk.useGatewayActivationEpoch) sdk.useGatewayActivationEpoch();
  var key = scopeKey();
  return React.createElement(Bound, { key: key, scope: key, ctx: props.ctx });
}

export default {
  id: NAME,
  name: TITLE,
  defaultEnabled: false,
  register(ctx) {
    var path = "/" + NAME;
    ctx.registerMany([
      { id: "page", area: sdk.ROUTES_AREA, data: { path: path },
        render: function () { return React.createElement(Root, { ctx: ctx }); } },
      { id: "nav", area: sdk.SIDEBAR_NAV_AREA, data: { path: path, label: TITLE, codicon: ICON } },
      { id: "open", area: sdk.PALETTE_AREA, data: {
        id: NAME + ".open", label: TITLE + " öffnen", keywords: [NAME, "sprache"],
        run: function () { host.navigate(path); } } }
    ]);
  }
};
