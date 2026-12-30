/* Legacy dashboard adapter. ui/build.py puts ui/core.js at the marker. */
(function () {
  "use strict";

  var SDK = window.__HERMES_PLUGIN_SDK__;
  var REGISTRY = window.__HERMES_PLUGINS__;
  if (!SDK || !REGISTRY) return;
  var found = /dashboard-plugins\/(?:@[^/]+\/)?([^/]+)\//.exec((document.currentScript || {}).src || "");
  if (!found) return;
  var NAME = found[1];
  var BASE = "/api/plugins/" + NAME;

  /*CORE*/

  function call(method, path, body) {
    var init = { method: method };
    if (body !== undefined) {
      init.headers = { "Content-Type": "application/json" };
      init.body = JSON.stringify(body);
    }
    return SDK.authedFetch(BASE + path, init).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (response.ok) return data;
        var error = new Error(data.error || data.detail || ("HTTP " + response.status));
        error.data = data;
        throw error;
      });
    });
  }

  REGISTRY.register(NAME, createPage({
    React: Object.assign({}, SDK.React, SDK.hooks), name: NAME, call: call
  }));
})();
