// The part of @hermes/plugin-sdk the plugin uses, with the semantics the Desktop SDK documents.
// Not the app: tests/test_ui_build.py checks the names against an installed Hermes's SDK source.
import * as React from "react";

function atom(value) {
  const listeners = new Set();
  return {
    get: () => value,
    set(next, { silent = false } = {}) {
      value = next;
      if (!silent) listeners.forEach((listener) => listener());
    },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  };
}

const owner = (profile) => ({ connectionId: "local", profile });
let epoch = 0;
export const host = {
  state: { profile: atom("default"), connectionId: atom("local"), focusedSessionOwner: atom(owner("default")) },
  navigate(path) { window.__navigated = path; },
};
export const useValue = (store) => React.useSyncExternalStore(store.subscribe, store.get);
export const gatewayActivationEpoch = () => epoch;
export const useGatewayActivationEpoch = () => epoch;
export const ROUTES_AREA = "routes";
export const SIDEBAR_NAV_AREA = "sidebar.nav";
export const PALETTE_AREA = "palette";

/** Test control: focus another agent. `silent` changes the stores before React learns of it. */
export function focus(profile, options) {
  host.state.focusedSessionOwner.set(owner(profile), options);
  host.state.profile.set(profile, options);
}
