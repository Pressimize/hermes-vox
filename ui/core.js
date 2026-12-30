/* Settings page of a Verba or Vox chain (German): all UI logic of the legacy dashboard and the Desktop
   plugin. ui/build.py puts it into both; edit it here. Identical in hermes-verba and hermes-vox.
   env: React, name (plugin), call(method, path, body, timeoutMs), and for Desktop openLink(url) and css. */
function createPage(env) {
  "use strict";

  var NAME = env.name;
  var React = env.React;
  var h = React.createElement;
  var useState = React.useState;
  var useEffect = React.useEffect;
  var useRef = React.useRef;
  var useCallback = React.useCallback;

  var STATUS = {
    ok: "Erfolgreich", silence: "Keine Sprache erkannt", cancelled: "Abgebrochen", timeout: "Zeitlimit erreicht",
    failed: "Fehlgeschlagen", unavailable: "Voraussetzung fehlt", disabled: "Ausgeschaltet",
    blocked_local_only: "Gesperrt: Nur lokal", needs_opt_in: "Cloud nicht freigegeben", unknown: "Unbekannte Stufe",
    busy: "Noch beschäftigt", error: "Fehler in der Stufe", auth: "Schlüssel abgelehnt", quota: "Guthaben erschöpft",
    rate_limited: "Zu viele Anfragen", rejected: "Vom Anbieter abgelehnt", server_error: "Fehler beim Anbieter",
    network: "Netzwerkfehler", bad_response: "Unbrauchbare Antwort", unsupported_model: "Modell nicht unterstützt",
    invalid_config: "Ungültige Einstellung", no_key: "Schlüssel fehlt", no_voice: "Keine Stimme gesetzt",
    no_ffmpeg: "ffmpeg fehlt", no_proxy: "Proxy fehlt", no_text: "Kein Text", too_large: "Audio zu groß",
    unsupported_audio: "Audioformat nicht unterstützt", silence_unverified: "Stille nicht prüfbar",
    unsupported_language: "Modell kann diese Sprache nicht", unsupported_voice: "Stimme passt nicht zum Modell",
    cache_unwritable: "Katalog nicht speicherbar", unavailable_catalog: "Katalog nicht lesbar",
    no_url: "Server-Adresse fehlt", insecure_url: "HTTP nur zu privaten Adressen", text_too_long: "Text zu lang"
  };
  var JOB = { download: "Download", activate: "Aktivierung", rollback: "Zurücksetzen" };
  var TABS = [["chain", "Kette"], ["models", "Lokale Modelle"], ["keys", "Schlüssel"], ["test", "Test"]];

  // -- helpers --------------------------------------------------------------

  // A response that nobody may act on any more: the page or the profile it was asked for is gone.
  var NEVER = new Promise(function () {});

  function link(url, text) {
    return h("a", { href: url, target: "_blank", rel: "noreferrer noopener",
      onClick: env.openLink ? function (event) { event.preventDefault(); env.openLink(url); } : undefined }, text);
  }

  function copy(value) { return JSON.parse(JSON.stringify(value)); }
  function mib(bytes) { return bytes ? Math.round(bytes / 1048576).toLocaleString("de-DE") + " MiB" : "nicht gemessen"; }
  function seconds(value) {
    return typeof value === "number" ? value.toLocaleString("de-DE") + " s" : "nicht gemessen";
  }
  function stageInfo(state, name) {
    return state.stages.filter(function (stage) { return stage.name === name; })[0] || null;
  }

  // -- catalog records ------------------------------------------------------

  /* A record without language information is not ruled out. */
  function speaks(record, code) {
    var known = record.languages || [];
    if (!known.length) return true;
    return code ? known.indexOf(code) >= 0 : known.indexOf("de") >= 0 || known.indexOf("en") >= 0;
  }
  function recordOf(info, model) {
    return (info.catalog && info.catalog.models.filter(function (item) { return item.id === model; })[0]) || null;
  }
  /* The same rule the backend applies when saving. */
  function applies(field, info, model) {
    if (field.models) return field.models.indexOf(model) >= 0;
    var record = recordOf(info, model) || {};
    if (field.needs) return !!record[field.needs];
    return !(field.unless && record[field.unless]);
  }
  function describe(record) {
    return (record.name && record.name !== record.id ? record.name + " (" + record.id + ")" : record.id) +
      (record.account ? " – eigene Stimme" : "") +
      (record.deprecated ? " – veraltet" + (record.note ? ": " + record.note : "") : "") +
      (record.listed === false ? " – nicht im Anbieterkatalog" : "");
  }
  /* Some vendors name the language only inside the voice ID. */
  function voiceLanguage(id) {
    var found = /^([a-z]{2})-[A-Z]{2}-|^(de|en)_|-(de|en|fr|es|it|ja|nl|pt|zh|ko)$/.exec(id);
    return found ? found[1] || found[2] || found[3] : "";
  }
  function voicesFor(info, record, code, model) {
    if (record && record.voices) {
      return record.voices.filter(function (id) { return !voiceLanguage(id) || voiceLanguage(id) === code; })
        .map(function (id) { return { id: id, label: id }; });
    }
    return ((info && info.catalog && info.catalog.voices) || []).filter(function (voice) {
      // A server's voices belong to some of its models.
      return speaks(voice, code) && (!voice.models || voice.models.indexOf(model) >= 0);
    }).map(function (voice) { return { id: voice.id, label: describe(voice) }; });
  }

  /* Configured entries in their order, then every stage that is not in the chain yet, switched off. */
  function draftOf(state) {
    var rows = state.chain.map(function (entry) {
      var row = copy(entry);
      row.id = "c" + entry.source_index;
      return row;
    });
    state.stages.forEach(function (stage) {
      if (!rows.some(function (row) { return row.stage === stage.name; })) {
        rows.push({
          id: "n-" + stage.name, source_index: null, stage: stage.name, known: true,
          enabled: false, cloud_opt_in: false, timeout: null, options: {}
        });
      }
    });
    return { rows: rows, globals: copy(state.globals), revision: state.revision };
  }

  /* Untouched stages at the end stay out of config.yaml. */
  function payload(draft) {
    var last = -1;
    draft.rows.forEach(function (row, index) {
      if (row.source_index !== null || row.enabled || row.cloud_opt_in || row.timeout ||
          Object.keys(row.options).length) last = index;
    });
    return {
      revision: draft.revision,
      globals: draft.globals,
      chain: draft.rows.slice(0, last + 1).map(function (row) {
        return {
          source_index: row.source_index, stage: row.stage, enabled: row.enabled,
          cloud_opt_in: row.cloud_opt_in, timeout: row.timeout, options: row.options
        };
      })
    };
  }

  function missingFor(state, row) {
    var info = stageInfo(state, row.stage);
    if (!info) return ["in dieser Version unbekannt"];
    var missing = info.missing.filter(function (item) {
      // A proxy or another key name in the entry replaces the default secret.
      return !(row.proxy_configured && item.indexOf("Proxy") === 0) &&
        !(row.options.key_env && item.indexOf("Schlüssel ") === 0);
    });
    info.fields.forEach(function (field) {
      if (field.type === "url" && field.required && !row.options[field.key]) missing.push(field.label);
      if (field.type !== "voice" || !field.required) return;
      var model = row.options.model || info.default_model;
      var voice = row.options.voice;
      var has = voice && (typeof voice === "string" || Object.keys(voice).length);
      if (!has && !Object.keys(field.defaults[model] || {}).length) missing.push("Stimme");
    });
    return missing;
  }

  function blocked(draft, state, row) {
    var info = stageInfo(state, row.stage);
    if (!info) return "unbekannte Stufe";
    if (!row.enabled) return "ausgeschaltet";
    if (info.remote && draft.globals.local_only) return "durch „Nur lokal“ gesperrt";
    if (info.remote && !row.cloud_opt_in) {
      return info.self_hosted ? "Netzwerk nicht freigegeben" : "Cloud nicht freigegeben";
    }
    return "";
  }

  /* The model store's messages are English (they are shared with the command line). */
  function german(error) {
    return [
      [/^download of (.+) failed: (.+)$/, "Download von $1 ist gescheitert ($2)."],
      [/^model check failed: (.+)$/, "Der Modelltest ist gescheitert ($1)."],
      [/^model check timed out$/, "Zeitlimit beim Modelltest."],
      [/^.+ is not installed or damaged; download it again$/, "Nicht vollständig oder beschädigt. „Reparieren“ lädt neu."],
      [/^another process is changing this model store.*$/, "Ein anderer Prozess ändert gerade die Modelle."]
    ].reduce(function (text, rule) { return text.replace(rule[0], rule[1]); }, error);
  }

  // -- small components -----------------------------------------------------

  function Badge(props) { return h("span", { className: "vv-badge vv-" + (props.tone || "plain") }, props.children); }

  function Button(props) {
    var rest = Object.assign({ type: "button" }, props);
    delete rest.tone;
    delete rest.children;
    rest.className = "vv-button" + (props.tone ? " vv-" + props.tone : "");
    return h("button", rest, props.children);
  }

  function Dialog(props) {
    var ref = useRef(null);
    var titleId = "vv-" + NAME + "-dialog-title";
    useEffect(function () {
      var node = ref.current;
      if (node && !node.open) node.showModal();
    }, []);
    return h("dialog", {
      ref: ref, className: "vv-dialog", "aria-labelledby": titleId,
      onCancel: function (event) { event.preventDefault(); props.onCancel(); }
    },
      h("h3", { id: titleId }, props.title),
      props.children,
      h("div", { className: "vv-actions vv-end" },
        h(Button, { onClick: props.onCancel, autoFocus: true }, "Abbrechen"),
        h(Button, { tone: "primary", onClick: props.onConfirm }, props.confirm)));
  }

  /* ``rows``: chain entries, to name the address of an own server. */
  function RemoteList(props) {
    return h("ul", null, props.stages.map(function (name) {
      var info = stageInfo(props.state, name);
      var row = props.rows.filter(function (item) { return item.stage === name && item.options.base_url; })[0];
      return h("li", { key: name }, "Es geht " + (info && info.sends ? info.sends : "Inhalt an " + name) +
        (row ? " (" + row.options.base_url + ")" : "") + ".");
    }));
  }

  // -- option fields --------------------------------------------------------

  function Field(props) {
    var field = props.field;
    var value = props.value;
    var id = props.id;
    var help = field.help ? h("p", { className: "vv-help", id: id + "-help" }, field.help) : null;
    var described = field.help ? id + "-help" : undefined;

    function wrap(control) {
      return h("div", { className: "vv-field" }, h("label", { htmlFor: id }, field.label), control, help);
    }
    function number(current, change, extra) {
      return h("input", Object.assign({
        type: "number", min: field.min, max: field.max, step: field.step || (field.type === "int" ? 1 : "any"),
        value: current === null || current === undefined ? "" : current, placeholder: field.placeholder,
        "aria-describedby": described,
        onChange: function (event) { change(event.target.value === "" ? null : Number(event.target.value)); }
      }, extra));
    }
    function group(children) {
      return h("fieldset", { className: "vv-field vv-wide" }, h("legend", null, field.label), children, help);
    }

    if (field.type === "bool") {
      var checked = typeof value === "boolean" ? value : field.default === true;
      return h("div", { className: "vv-field" },
        h("label", { className: "vv-check" },
          h("input", { id: id, type: "checkbox", checked: checked, "aria-describedby": described,
            onChange: function (event) { props.onChange(event.target.checked); } }),
          field.label), help);
    }
    if (field.type === "number" || field.type === "int") {
      return wrap(number(value, props.onChange, { id: id }));
    }
    if (field.type === "speed") {
      var pair = Array.isArray(value) ? value : [value === undefined ? null : value, null];
      var change = function (low, high) {
        props.onChange(low === null ? (high === null ? null : high) : (high === null ? low : [low, high]));
      };
      return group(h("div", { className: "vv-pair" },
        h("label", null, "von / fest", number(pair[0], function (v) { change(v, pair[1]); })),
        h("label", null, "bis (zufällig je Antwort)", number(pair[1], function (v) { change(pair[0], v); },
          { placeholder: "" }))));
    }
    if (field.type === "model") {
      var info = props.info;
      var models = ((info.catalog && info.catalog.models) || []).filter(function (item) {
        return item.id === value || speaks(item, props.language);
      });
      var fallback = recordOf(info, info.default_model);
      if (value && !models.some(function (item) { return item.id === value; })) {
        models = models.concat({ id: value, listed: false });
      }
      return h("div", { className: "vv-field vv-wide" }, h("label", { htmlFor: id }, field.label),
        h("select", { id: id, value: value || "",
          onChange: function (event) { props.onChange(event.target.value); } },
        h("option", { value: "" }, "Standard (" + (fallback ? describe(fallback) : info.default_model) + ")"),
        models.map(function (item) { return h("option", { key: item.id, value: item.id }, describe(item)); })),
        field.manual ? h("details", null, h("summary", null, "Modell-ID"),
          h("input", { type: "text", value: value || "", maxLength: 128, "aria-label": "Modell-ID",
            onChange: function (event) { props.onChange(event.target.value.trim()); } })) : null);
    }
    if (field.type === "select") {
      return wrap(h("select", { id: id, value: value || "", "aria-describedby": described,
        onChange: function (event) { props.onChange(event.target.value); } },
        field.options.map(function (option) {
          return h("option", { key: option.value, value: option.value }, option.label);
        })));
    }
    if (field.type === "text" || field.type === "url") {
      return wrap(h("input", { id: id, type: field.type, value: value || "", maxLength: field.max_length || 500,
        "aria-describedby": described,
        onChange: function (event) { props.onChange(event.target.value); } }));
    }
    if (field.type === "list") {
      return h("div", { className: "vv-field vv-wide" }, h("label", { htmlFor: id }, field.label),
        h("textarea", { id: id, rows: 3, value: (value || []).join("\n"),
          onChange: function (event) {
            props.onChange(event.target.value === "" ? [] : event.target.value.split("\n"));
          } }), help);
    }
    if (field.type === "multi") {
      var chosen = value || [];
      return group(h("div", { className: "vv-options" }, field.options.map(function (option) {
        return h("label", { key: option.value, className: "vv-check" },
          h("input", { type: "checkbox", checked: chosen.indexOf(option.value) >= 0,
            onChange: function (event) {
              props.onChange(event.target.checked ? chosen.concat(option.value)
                : chosen.filter(function (item) { return item !== option.value; }));
            } }), option.label);
      })));
    }
    if (field.type === "blend") {
      var weights = value || {};
      return h("details", { className: "vv-field vv-wide" },
        h("summary", null, field.label),
        h("div", { className: "vv-blend" }, field.options.map(function (option) {
          return h("label", { key: option.value }, option.label,
            h("input", { type: "number", min: 0, max: 100, step: 0.05,
              value: weights[option.value] === undefined ? "" : weights[option.value],
              onChange: function (event) {
                var next = Object.assign({}, weights);
                if (event.target.value === "") delete next[option.value];
                else next[option.value] = Number(event.target.value);
                props.onChange(next);
              } }));
        })));
    }
    if (field.type === "voice") {
      var voices = typeof value === "string" ? { de: value, en: value } : (value || {});
      var defaults = field.defaults[props.model] || {};
      return group(h("div", { className: "vv-pair" }, [["de", "Deutsch"], ["en", "Englisch"]].map(function (language) {
        var code = language[0];
        var listed = voicesFor(props.info, props.record, code, props.model);
        if (defaults[code] && !listed.some(function (voice) { return voice.id === defaults[code]; })) {
          listed = [{ id: defaults[code], label: defaults[code] }].concat(listed);
        }
        var current = voices[code] || "";
        if (current && !listed.some(function (v) { return v.id === current; })) {
          listed = listed.concat([{ id: current, label: current + " – manuell" }]);
        }
        function change(event) {
          var next = Object.assign({}, voices);
          var chosen = event.target.value.trim();
          if (chosen) next[code] = chosen;
          else delete next[code];
          props.onChange(next);
        }
        function title(v) {
          var name = v.label.replace(" (" + v.id + ")", "");
          return name.replace(/^[a-z]{2}-[A-Z]{2}-(.+?)Neural(?= |$)/, "$1");
        }
        var standard = listed.find(function (v) { return v.id === defaults[code]; });
        return h("div", { key: code, style: { minWidth: 0 } },
          h("label", null, language[1],
            h("select", { "data-voice": code, value: current, onChange: change },
              h("option", { value: "" }, standard ? "Standard: " + title(standard) : "Nicht festgelegt"),
              listed.map(function (v) {
                return h("option", { key: v.id, value: v.id, title: v.id }, title(v));
              }))),
          h("details", null, h("summary", null, "Stimmen-ID"),
            h("input", { type: "text", value: current, maxLength: field.max_length || 100,
              "aria-label": "Stimmen-ID " + language[1], onChange: change })));
      })));
    }
    return null;
  }

  // -- catalog --------------------------------------------------------------

  function Catalog(props) {
    var info = props.info;
    var catalog = info.catalog;
    var busy = useState(false);
    var failure = useState("");
    var allowed = !props.state.globals.local_only && props.state.chain.some(function (entry) {
      return entry.stage === info.name && entry.cloud_opt_in;
    });
    var discovers = !!catalog && catalog.discovery.length > 0;

    function load(force) {
      busy[1](true);
      failure[1]("");
      props.call("POST", "/catalog/" + info.name, { refresh: force }, 40000).then(function (result) {
        busy[1](false);
        failure[1](result.error);
        props.reload();
      }, function (error) {
        busy[1](false);
        props.fail(error);
      });
    }
    // Opted in and saved: fetch once what is missing or older than a day.
    useEffect(function () {
      if (discovers && allowed && (catalog.fetched_at === null || catalog.stale)) load(false);
    }, [allowed, catalog && catalog.fetched_at === null]);

    if (!catalog) return h("p", { className: "vv-help vv-wide" }, "Katalog nicht lesbar.");
    var missing = [["models", "Modelle"], ["voices", "Stimmen"]].filter(function (kind) {
      // Where a vendor lists voices per model, or has none to choose, there is nothing to say.
      return catalog.discovery.indexOf(kind[0]) < 0 &&
        info.fields.some(function (field) { return field.type === (kind[0] === "models" ? "model" : "voice"); }) &&
        !(kind[0] === "voices" && catalog.models.some(function (model) { return model.voices; }));
    }).map(function (kind) { return kind[1]; });
    var fetched = catalog.fetched_at === null ? "Grundliste (noch nicht beim Anbieter abgefragt)"
      : "Stand: " + new Date(catalog.fetched_at * 1000).toLocaleString("de-DE") +
        (catalog.stale ? " (älter als ein Tag)" : "") + (catalog.truncated ? ", gekürzt" : "");

    return h("div", { className: "vv-wide vv-catalog", "data-catalog": info.name },
      h("div", { className: "vv-row" },
        h("div", { className: "vv-title" }, h("strong", null, "Katalog"),
          h("span", { className: "vv-help", role: "status" },
            discovers ? (busy[0] ? "Wird abgefragt …" : fetched)
              : "Der Anbieter hat hierfür keine Abfrage; es gilt die Grundliste.")),
        discovers ? h(Button, { disabled: busy[0] || !allowed, onClick: function () { load(true); },
          "aria-label": info.label + ": Katalog aktualisieren" }, "Katalog aktualisieren") : null),
      discovers && !allowed ? h("p", { className: "vv-help" },
        "Abgefragt wird erst, wenn „Nur lokal“ aus und die " + (info.self_hosted ? "Netzwerk" : "Cloud") +
        "-Freigabe gespeichert ist.") : null,
      discovers && missing.length ? h("p", { className: "vv-help" },
        missing.join(" und ") + ": nur Grundliste, der Anbieter hat dafür keine Abfrage.") : null,
      failure[0] ? h("p", { role: "alert", className: "vv-error" },
        "Katalog nicht aktualisiert: " + (STATUS[failure[0]] || failure[0]) + ". Die bisherige Liste gilt weiter.")
        : null);
  }

  // -- chain ----------------------------------------------------------------

  function Chain(props) {
    var state = props.state;
    var draft = props.draft;
    var setDraft = props.setDraft;
    var open = useState({});
    var drag = useState(null);
    var over = useState(null);
    var spoken = useState("");
    var focus = useRef(null);
    var handles = useRef({});

    useEffect(function () {
      if (focus.current && handles.current[focus.current]) handles.current[focus.current].focus();
      focus.current = null;
    });

    function label(row) {
      var info = stageInfo(state, row.stage);
      return info ? info.label : row.stage || "Unbekannter Eintrag";
    }
    function update(id, change) {
      setDraft(Object.assign({}, draft, { rows: draft.rows.map(function (row) {
        return row.id === id ? Object.assign({}, row, change) : row;
      }) }));
    }
    function move(from, to, keepFocus) {
      if (to < 0 || to >= draft.rows.length || from === to) return;
      var rows = draft.rows.slice();
      var row = rows.splice(from, 1)[0];
      rows.splice(to, 0, row);
      if (keepFocus) focus.current = row.id;
      spoken[1](label(row) + " steht jetzt an Position " + (to + 1) + " von " + rows.length + ".");
      setDraft(Object.assign({}, draft, { rows: rows }));
    }
    function keys(event, index) {
      var to = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: draft.rows.length - 1 }[event.key];
      if (to === undefined) return;
      event.preventDefault();
      move(index, to, true);
    }
    function setGlobal(key, value) {
      var globals = Object.assign({}, draft.globals);
      globals[key] = value === "" ? null : value;
      setDraft(Object.assign({}, draft, { globals: globals }));
    }

    var running = draft.rows.filter(function (row) { return !blocked(draft, state, row); });

    return h("div", { className: "vv-stack" },
      h("section", { className: "vv-card", "aria-labelledby": "vv-general" },
        h("h2", { id: "vv-general" }, "Allgemein"),
        h("label", { className: "vv-check vv-switch" },
          h("input", { type: "checkbox", role: "switch", checked: draft.globals.local_only,
            onChange: function (event) { setGlobal("local_only", event.target.checked); } }),
          h("span", null, h("strong", null, "Nur lokal"),
            h("span", { className: "vv-help" },
              "Keine Cloud- oder Netzwerk-Stufe läuft oder wird angefragt, auch nicht, wenn lokale Stufen " +
              "scheitern."))),
        h("div", { className: "vv-grid" }, state.global_fields.filter(function (field) {
          return field.key !== "local_only";
        }).map(function (field) {
          return h(Field, { key: field.key, id: "vv-g-" + field.key, field: field, value: draft.globals[field.key],
            onChange: function (value) { setGlobal(field.key, value); } });
        }))),

      h("section", { className: "vv-card", "aria-labelledby": "vv-effective" },
        h("h2", { id: "vv-effective" }, "Wirksame Reihenfolge" + (props.dirty ? " nach dem Speichern" : "")),
        running.length ? h("ol", { className: "vv-effective" }, running.map(function (row) {
          var missing = missingFor(state, row);
          return h("li", { key: row.id, className: missing.length ? "vv-muted" : "" },
            label(row), missing.length ? " (wird übersprungen: " + missing.join(", ") + ")" : "");
        })) : h("p", { className: "vv-help" }, "Keine Stufe würde laufen.")),

      h("section", { className: "vv-card", "aria-labelledby": "vv-stages" },
        h("h2", { id: "vv-stages" }, "Stufen"),
        h("p", { className: "vv-help", id: "vv-order-help" },
          "Reihenfolge ändern: Griff ziehen, die Pfeiltasten am fokussierten Griff (Pos1/Ende für ganz oben oder " +
          "unten) oder die Schaltflächen ▲ ▼ benutzen."),
        h("div", { className: "vv-sr", role: "status", "aria-live": "polite" }, spoken[0]),
        h("ol", { className: "vv-stages" }, draft.rows.map(function (row, index) {
          var info = stageInfo(state, row.stage);
          var missing = missingFor(state, row);
          var why = blocked(draft, state, row);
          var expanded = !!open[0][row.id];
          var model = info ? row.options.model || info.default_model : "";
          return h("li", {
            key: row.id, "data-stage": row.stage,
            className: "vv-stage" + (drag[0] === index ? " vv-dragging" : "") + (over[0] === index ? " vv-over" : ""),
            onDragOver: function (event) {
              if (drag[0] === null) return;
              event.preventDefault();
              if (over[0] !== index) over[1](index);
            },
            onDrop: function (event) {
              event.preventDefault();
              if (drag[0] !== null) move(drag[0], index, false);
              drag[1](null);
              over[1](null);
            }
          },
            h("div", { className: "vv-row" },
              h("button", {
                type: "button", className: "vv-handle", draggable: true,
                ref: function (node) { handles.current[row.id] = node; },
                "aria-label": label(row) + " verschieben, Position " + (index + 1) + " von " + draft.rows.length,
                "aria-describedby": "vv-order-help",
                onKeyDown: function (event) { keys(event, index); },
                onDragStart: function (event) {
                  event.dataTransfer.effectAllowed = "move";
                  event.dataTransfer.setData("text/plain", row.id);
                  event.dataTransfer.setDragImage(event.currentTarget.closest("li"), 20, 20);
                  drag[1](index);
                },
                onDragEnd: function () { drag[1](null); over[1](null); }
              }, "⠿"),
              h("div", { className: "vv-title" },
                h("strong", null, (index + 1) + ". " + label(row)),
                h("div", { className: "vv-badges" },
                  h(Badge, { tone: info && info.remote ? "cloud" : "local" },
                  info && info.self_hosted ? "Eigener Server" : info && info.remote ? "Cloud" : "Lokal"),
                  missing.length
                    ? h(Badge, { tone: "warn" }, "Fehlt: " + missing.join(", "))
                    : h(Badge, { tone: "good" }, "Bereit"),
                  why ? h(Badge, null, why) : null)),
              h("div", { className: "vv-controls" },
                h("label", { className: "vv-check" },
                  h("input", { type: "checkbox", role: "switch", checked: row.enabled, disabled: !info,
                    "aria-label": label(row) + " einschalten",
                    onChange: function (event) { update(row.id, { enabled: event.target.checked }); } }),
                  "Aktiv"),
                h(Button, { onClick: function () { move(index, index - 1, false); }, disabled: index === 0,
                  "aria-label": label(row) + " nach oben" }, "▲"),
                h(Button, { onClick: function () { move(index, index + 1, false); },
                  disabled: index === draft.rows.length - 1, "aria-label": label(row) + " nach unten" }, "▼"),
                info ? h(Button, { "aria-expanded": expanded, "aria-controls": "vv-options-" + row.id,
                  onClick: function () {
                    var next = Object.assign({}, open[0]);
                    next[row.id] = !expanded;
                    open[1](next);
                  } }, expanded ? "Schließen" : "Einstellungen") : null)),
            info && info.remote ? h("label", { className: "vv-check vv-optin" },
              h("input", { type: "checkbox", checked: row.cloud_opt_in,
                onChange: function (event) { update(row.id, { cloud_opt_in: event.target.checked }); } }),
              info.self_hosted ? "Netzwerk freigeben: " + info.sends + " senden."
                : "Cloud freigeben: " + info.sends + " senden. Das kann Kosten verursachen.") : null,
            info && expanded ? h("div", { className: "vv-grid vv-options-panel", id: "vv-options-" + row.id },
              info.remote ? h(Catalog, { info: info, state: state, call: props.call, reload: props.reload,
                fail: props.fail }) : null,
              info.fields.filter(function (field) { return applies(field, info, model); }).map(function (field) {
                return h(Field, {
                  key: field.key, id: "vv-" + row.id + "-" + field.key, field: field, model: model,
                  info: info, record: recordOf(info, model), language: draft.globals.language === "de" ||
                    draft.globals.language === "en" ? draft.globals.language : "",
                  value: row.options[field.key],
                  onChange: function (value) {
                    var options = Object.assign({}, row.options);
                    var empty = value === null || value === "" ||
                      (typeof value === "object" && !Object.keys(value).length);
                    if (empty) delete options[field.key];
                    else options[field.key] = value;
                    update(row.id, { options: options });
                  }
                });
              }),
              h(Field, { id: "vv-" + row.id + "-timeout",
                field: { type: "number", label: "Zeitlimit dieser Stufe (s)", min: 1, max: 600, placeholder: "30" },
                value: row.timeout, onChange: function (value) { update(row.id, { timeout: value }); } })) : null);
        }))),

      h("div", { className: "vv-savebar" },
        h("span", { role: "status" }, props.dirty ? "Nicht gespeicherte Änderungen" : "Alles gespeichert"),
        h("div", { className: "vv-actions" },
          h(Button, { onClick: props.onReset, disabled: !props.dirty || props.busy }, "Verwerfen"),
          h(Button, { tone: "primary", onClick: function () { props.onSave(); },
            disabled: !props.dirty || props.busy }, props.busy ? "Speichert …" : "Speichern"))));
  }

  // -- models ---------------------------------------------------------------

  function Models(props) {
    var state = props.state;
    var license = useState(null);
    var families = [];
    state.models.forEach(function (model) {
      if (families.indexOf(model.family) < 0) families.push(model.family);
    });
    var busy = state.jobs.some(function (job) { return job.state === "running"; });

    function act(action, body) {
      props.call("POST", "/models/" + action, body).then(props.reload, props.fail);
    }

    function card(model) {
      var job = state.jobs.filter(function (item) { return item.target === model.id; })[0];
      var running = job && job.state === "running";
      var percent = running && job.total_bytes ? Math.min(100, Math.floor(100 * job.done_bytes / job.total_bytes)) : null;
      var live = model.active && model.tested;
      var status = live ? ["good", "Aktiv"] : model.tested ? ["local", "Getestet"]
        : model.installed ? ["warn", "Installiert, ungetestet"] : ["plain", "Nicht installiert"];
      return h("li", { key: model.id, className: "vv-model", "data-model": model.id },
        h("div", { className: "vv-row" },
          h("div", { className: "vv-title" },
            h("strong", null, model.variant),
            h("div", { className: "vv-badges" }, h(Badge, { tone: status[0] }, status[1]),
              model.previous ? h(Badge, null, "Vorheriges Modell") : null)),
          h("div", { className: "vv-controls" },
            running ? h(Button, { onClick: function () {
              props.call("POST", "/jobs/" + job.id + "/cancel").then(props.reload, props.fail);
            } }, "Abbrechen") : null,
            !running && !model.installed ? h(Button, { tone: "primary", disabled: busy,
              onClick: function () { license[1](model); },
              "aria-label": model.variant + (job ? " erneut versuchen" : " herunterladen") },
              job && job.kind === "download" ? "Erneut versuchen" : "Herunterladen") : null,
            !running && model.installed ? h(Button, { disabled: busy,
              "aria-label": model.variant + " prüfen und reparieren",
              title: "Prüft alle Dateien und lädt nur beschädigte neu",
              onClick: function () { license[1](model); } }, "Reparieren") : null,
            !running && model.installed && !live ? h(Button, { tone: "primary", disabled: busy,
              "aria-label": model.variant + " aktivieren",
              onClick: function () { act("activate", { model: model.id }); } },
              job && job.state !== "done" && job.kind === "activate" ? "Erneut versuchen" : "Aktivieren") : null)),
        h("dl", { className: "vv-facts" }, [
          ["Sprachen", model.languages.join(", ").toUpperCase()],
          ["Größe", mib(model.size)],
          ["Lizenz", link(model.license_url, model.license)],
          ["RAM (gemessen)", mib(model.ram_bytes)],
          ["Ladezeit (gemessen)", seconds(model.seconds_load)],
          ["Prüflauf (gemessen)", seconds(model.seconds_total)]
        ].map(function (fact) {
          return h("div", { key: fact[0] }, h("dt", null, fact[0]), h("dd", null, fact[1]));
        })),
        model.note ? h("p", { className: "vv-help" }, model.note) : null,
        running ? h("div", { role: "status" },
          job.kind === "download"
            ? h(React.Fragment, null,
              h("progress", { max: 100, value: percent === null ? undefined : percent,
                "aria-label": "Download von " + model.variant }),
              h("span", { className: "vv-help" }, percent + " % von " + mib(job.total_bytes)))
            : h("span", { className: "vv-help" }, JOB[job.kind] + " läuft: Test ohne Netzwerk …")) : null,
        job && job.state === "failed"
          ? h("p", { role: "alert", className: "vv-error" }, JOB[job.kind] + " fehlgeschlagen. " + german(job.error) +
              (job.kind === "download" ? "" : " Das bisherige Modell bleibt aktiv.")) : null,
        job && job.state === "cancelled"
          ? h("p", { role: "status", className: "vv-help" }, JOB[job.kind] + " abgebrochen. Geprüfte Dateien bleiben.")
          : null);
    }

    return h("div", { className: "vv-stack" },
      h("p", { className: "vv-help" },
        "Alle Modelle laufen auf der CPU. Nichts wird von selbst geladen oder gelöscht. Ein Modell wird erst nach " +
        "bestandenem Test ohne Netzwerk aktiv."),
      families.map(function (family) {
        var models = state.models.filter(function (model) { return model.family === family; });
        var info = stageInfo(state, family);
        var absent = info ? info.missing.filter(function (item) { return item.indexOf("Python-Paket") === 0; }) : [];
        var slots = models.filter(function (model) { return model.previous; });
        return h("section", { key: family, className: "vv-card", "aria-labelledby": "vv-family-" + family },
          h("h2", { id: "vv-family-" + family }, state.families[family] || family),
          absent.length ? h("p", { className: "vv-warning" },
            "Fehlt in Hermes’ Python: " + absent.join(", ") + ". Herunterladen geht, Aktivieren noch nicht.") : null,
          slots.length ? h("div", { className: "vv-actions" }, slots.map(function (model) {
            return h(Button, { key: model.slot, disabled: busy,
              onClick: function () { act("rollback", { slot: model.slot }); } },
              "Zurück zu " + model.variant);
          })) : null,
          h("ul", { className: "vv-models" }, models.map(card)));
      }),
      license[0] ? h(Dialog, {
        title: license[0].variant + " herunterladen?", confirm: "Lizenz akzeptieren und laden",
        onCancel: function () { license[1](null); },
        onConfirm: function () {
          var model = license[0];
          license[1](null);
          act("download", { model: model.id, accept_license: true });
        }
      },
        h("p", null, "Lädt bis zu " + mib(license[0].size) + " aus dem Internet in dieses Profil. Lizenz: ",
          link(license[0].license_url, license[0].license), "."),
        license[0].note ? h("p", { className: "vv-help" }, license[0].note) : null) : null);
  }

  // -- keys -----------------------------------------------------------------

  function Key(props) {
    var key = props.entry;
    var value = useState("");
    var removing = useState(false);
    var id = "vv-key-" + key.name;

    function save(event) {
      event.preventDefault();
      var secret = value[0];
      value[1]("");
      props.call("PUT", "/keys/" + key.name, { value: secret }).then(function () {
        props.done(key.label + ": Schlüssel gespeichert.");
      }, props.fail);
    }

    return h("li", { className: "vv-model", "data-key": key.name },
      h("form", { onSubmit: save },
        h("div", { className: "vv-row" },
          h("label", { htmlFor: id, className: "vv-title" }, h("strong", null, key.label),
            h("span", { className: "vv-help" }, key.name)),
          h(Badge, { tone: key.set ? "good" : "plain" }, key.set ? "Gesetzt" : "Nicht gesetzt")),
        h("div", { className: "vv-inline" },
          h("input", { id: id, type: "password", autoComplete: "new-password", value: value[0], spellCheck: false,
            placeholder: key.set ? "Neuen Wert eingeben, um zu ersetzen" : "Wert eingeben",
            onChange: function (event) { value[1](event.target.value); } }),
          h(Button, { type: "submit", tone: "primary", disabled: !value[0].trim() }, key.set ? "Ersetzen" : "Speichern"),
          key.set ? h(Button, { onClick: function () { removing[1](true); },
            "aria-label": key.label + ": Schlüssel entfernen" }, "Entfernen") : null)),
      removing[0] ? h(Dialog, {
        title: key.label + ": Schlüssel entfernen?", confirm: "Entfernen",
        onCancel: function () { removing[1](false); },
        onConfirm: function () {
          removing[1](false);
          props.call("DELETE", "/keys/" + key.name).then(function (result) {
            props.done(result.set ? key.label + ": Der Wert kommt aus der Umgebung und bleibt gesetzt."
              : key.label + ": Schlüssel entfernt.");
          }, props.fail);
        }
      }, h("p", null, "Er wird aus der .env dieses Profils gelöscht. Andere Funktionen, die " + key.name +
        " nutzen, verlieren ihn auch.")) : null);
  }

  function Keys(props) {
    return h("section", { className: "vv-card", "aria-labelledby": "vv-keys" },
      h("h2", { id: "vv-keys" }, "Schlüssel dieses Profils"),
      h("p", { className: "vv-help" },
        "Werte werden in der .env des Profils gespeichert und nie zurückgelesen oder angezeigt."),
      h("ul", { className: "vv-models" }, props.state.keys.map(function (entry) {
        return h(Key, { key: entry.name, entry: entry, call: props.call, done: props.done, fail: props.fail });
      })));
  }

  // -- test -----------------------------------------------------------------

  function Test(props) {
    var state = props.state;
    var target = useState("chain");
    var language = useState(state.globals.language || "de");
    var running = useState(false);
    var result = useState(null);
    var confirm = useState(null);

    function run(confirmed) {
      running[1](true);
      result[1](null);
      props.call("POST", "/test", {
        target: target[0] === "chain" ? "chain" : Number(target[0]), language: language[0],
        confirm_remote: confirmed, revision: state.revision
      }, 70000).then(function (data) {
        running[1](false);
        result[1](data);
      }, function (error) {
        running[1](false);
        if (error.data && error.data.code === "confirm_remote") confirm[1](error.data.stages);
        else props.fail(error);
      });
    }

    var data = result[0];
    return h("div", { className: "vv-stack" },
      h("section", { className: "vv-card", "aria-labelledby": "vv-test" },
        h("h2", { id: "vv-test" }, "Synthetischer Test"),
        h("p", { className: "vv-help" }, state.test_note),
        props.dirty ? h("p", { className: "vv-warning" },
          "Der Test nutzt die gespeicherten Einstellungen. Erst speichern oder verwerfen.") : null,
        h("div", { className: "vv-grid" },
          h("div", { className: "vv-field" }, h("label", { htmlFor: "vv-test-target" }, "Was testen"),
            h("select", { id: "vv-test-target", value: target[0],
              onChange: function (event) { target[1](event.target.value); result[1](null); } },
              h("option", { value: "chain" }, "Ganze Kette"),
              state.chain.map(function (entry, index) {
                var info = stageInfo(state, entry.stage);
                return info ? h("option", { key: index, value: String(index) },
                  "Nur " + (index + 1) + ". " + info.label + (info.remote ? " (Cloud)" : "")) : null;
              }))),
          h("div", { className: "vv-field" }, h("label", { htmlFor: "vv-test-language" }, "Sprache"),
            h("select", { id: "vv-test-language", value: language[0],
              onChange: function (event) { language[1](event.target.value); } },
              h("option", { value: "de" }, "Deutsch"), h("option", { value: "en" }, "Englisch")))),
        h("div", { className: "vv-actions" },
          h(Button, { tone: "primary", disabled: props.dirty || running[0], onClick: function () { run([]); } },
            running[0] ? "Test läuft …" : "Test starten"))),
      data ? h("section", { className: "vv-card", "aria-labelledby": "vv-result", "aria-live": "polite" },
        h("h2", { id: "vv-result" }, "Ergebnis: " + (STATUS[data.status] || data.status)),
        data.status === "silence" ? h("p", { className: "vv-help" },
          "Die Stufe hat geantwortet und im Testton keine Sprache erkannt. Das ist bei einem Ton zu erwarten.") : null,
        data.text ? h("p", null, "Gesprochener Satz: „" + data.text + "“") : null,
        data.transcript ? h("p", null, "Erkannter Text: „" + data.transcript + "“") : null,
        data.audio ? h("figure", null, h("figcaption", null, data.audio_label),
          h("audio", { controls: true, src: "data:" + data.mime + ";base64," + data.audio })) : null,
        data.attempts.length ? h("table", null,
          h("thead", null, h("tr", null, h("th", { scope: "col" }, "Stufe"), h("th", { scope: "col" }, "Status"),
            h("th", { scope: "col" }, "Dauer"))),
          h("tbody", null, data.attempts.map(function (attempt, index) {
            var info = stageInfo(state, attempt.stage);
            return h("tr", { key: index }, h("td", null, info ? info.label : attempt.stage),
              h("td", null, STATUS[attempt.status] || attempt.status),
              h("td", null, attempt.latency_ms.toLocaleString("de-DE") + " ms"));
          }))) : h("p", { className: "vv-help" }, "Die gespeicherte Kette ist leer.")) : null,
      confirm[0] ? h(Dialog, {
        title: "Daten senden?", confirm: "Senden und testen",
        onCancel: function () { confirm[1](null); },
        onConfirm: function () {
          var stages = confirm[0];
          confirm[1](null);
          run(stages);
        }
      }, h(RemoteList, { stages: confirm[0], state: state, rows: state.chain }),
        confirm[0].some(function (name) { return !(stageInfo(state, name) || {}).self_hosted; })
          ? h("p", null, "Der Anbieter kann den Aufruf berechnen.") : null) : null);
  }

  // -- page -----------------------------------------------------------------

  function page() {
    var children = Array.prototype.slice.call(arguments);
    return h.apply(null, ["div", { className: "vv-page", lang: "de" },
      env.css ? h("style", null, env.css) : null].concat(children));
  }

  function Page() {
    var state = useState(null);
    var draft = useState(null);
    var tab = useState("chain");
    var message = useState(null);
    var busy = useState(false);
    var confirm = useState(null);
    var saved = useRef("");
    var draftRef = useRef(null);
    draftRef.current = draft[0];
    var scope = useRef(null);
    var alive = useRef(true);
    var asked = useRef(0);
    var applied = useRef(0);

    useEffect(function () {
      alive.current = true;
      return function () { alive.current = false; };
    }, []);

    // Every request names the profile the page shows; the server refuses it if it would reach another.
    var call = useCallback(function (method, path, body, timeout) {
      if (scope.current) path += (path.indexOf("?") < 0 ? "?" : "&") + "scope=" + scope.current;
      var from = scope.current;
      function current() { return alive.current && scope.current === from; }
      return env.call(method, path, body, timeout).then(function (data) {
        return current() ? data : NEVER;
      }, function (error) {
        if (!current()) return NEVER;
        if (error.data && error.data.code === "profile") {
          // Said after the reload, which drops everything shown before, notices included.
          reload(true).then(function () {
            busy[1](false);
            message[1]({ tone: "error", text: error.message });
          });
          return NEVER;
        }
        throw error;
      });
    }, []);

    var accept = useCallback(function (data, discard) {
      // Another profile answered: nothing of the previous one survives.
      if (scope.current && scope.current !== data.scope) {
        discard = true;
        confirm[1](null);
        message[1](null);
        busy[1](false);
      }
      scope.current = data.scope;
      var current = draftRef.current;
      var changed = current && JSON.stringify(payload(current).chain.concat([current.globals])) !== saved.current;
      var fresh = draftOf(data);
      saved.current = JSON.stringify(payload(fresh).chain.concat([fresh.globals]));
      state[1](data);
      // A background refresh never throws away what is being edited.
      if (discard || !changed) draft[1](fresh);
    }, []);

    var fail = useCallback(function (error) { message[1]({ tone: "error", text: error.message }); }, []);
    var reload = useCallback(function (discard) {
      var number = ++asked.current;
      // No scope here: this is the request that learns which profile the page is looking at.
      return env.call("GET", "/state").then(function (data) {
        if (!alive.current || number < applied.current) return;
        applied.current = number;
        accept(data, discard === true);
      }, function (error) { if (alive.current) fail(error); });
    }, []);

    useEffect(function () { reload(true); }, []);

    var running = !!state[0] && state[0].jobs.some(function (job) { return job.state === "running"; });
    useEffect(function () {
      if (!running) return undefined;
      var timer = setInterval(function () {
        call("GET", "/jobs").then(function (data) {
          if (data.jobs.some(function (job) { return job.state === "running"; })) {
            state[1](function (old) { return Object.assign({}, old, { jobs: data.jobs }); });
          } else {
            reload();
          }
        }, fail);
      }, 1000);
      return function () { clearInterval(timer); };
    }, [running]);

    if (!state[0] || !draft[0]) {
      return page(
        message[0] ? h("div", null, h("p", { role: "alert", className: "vv-error" }, message[0].text),
          h(Button, { onClick: function () { message[1](null); reload(true); } }, "Erneut laden"))
          : h("p", { role: "status" }, "Lädt …"));
    }

    var data = state[0];
    var dirty = JSON.stringify(payload(draft[0]).chain.concat([draft[0].globals])) !== saved.current;

    function save(confirmed) {
      busy[1](true);
      message[1](null);
      call("PUT", "/settings", Object.assign(payload(draft[0]), { confirm_remote: confirmed || [] }))
        .then(function (next) {
          busy[1](false);
          accept(next, true);
          message[1]({ tone: "good", text: "Gespeichert. Gilt ab dem nächsten Aufruf." });
        }, function (error) {
          busy[1](false);
          if (error.data && error.data.code === "confirm_remote") confirm[1](error.data.stages);
          else fail(error);
        });
    }

    function tabKeys(event, index) {
      var to = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: TABS.length - 1 }[event.key];
      if (to === undefined) return;
      event.preventDefault();
      var next = TABS[(to + TABS.length) % TABS.length][0];
      tab[1](next);
      document.getElementById("vv-tab-" + next).focus();
    }

    var content = tab[0] === "chain"
      ? h(Chain, { state: data, draft: draft[0], setDraft: draft[1], dirty: dirty, busy: busy[0], onSave: save,
          call: call, reload: reload, fail: fail,
          onReset: function () { draft[1](draftOf(data)); message[1](null); reload(true); } })
      : tab[0] === "models" ? h(Models, { state: data, call: call, reload: reload, fail: fail })
        : tab[0] === "keys" ? h(Keys, { state: data, call: call, fail: fail, done: function (text) {
            message[1]({ tone: "good", text: text });
            reload();
          } })
          : h(Test, { state: data, call: call, dirty: dirty, fail: fail });

    var active = data.provider.value === data.plugin;
    return page(
      h("header", { className: "vv-header" },
        h("div", null, h("h1", null, data.title), h("p", { className: "vv-help" }, data.intro)),
        h("div", { className: "vv-badges" },
          h(Badge, null, "Profil: " + data.profile),
          h(Badge, { tone: active ? "good" : "warn" },
            active ? "Von Hermes genutzt" : "Nicht aktiv: " + data.provider.key + " = " +
              (data.provider.value || "nicht gesetzt")))),
      h("div", { className: "vv-tabs", role: "tablist", "aria-label": data.title }, TABS.map(function (item, index) {
        var selected = tab[0] === item[0];
        return h("button", { key: item[0], id: "vv-tab-" + item[0], type: "button", role: "tab",
          "aria-selected": selected, "aria-controls": "vv-panel", tabIndex: selected ? 0 : -1,
          onClick: function () { tab[1](item[0]); message[1](null); },
          onKeyDown: function (event) { tabKeys(event, index); } }, item[1]);
      })),
      message[0] ? h("p", { role: message[0].tone === "error" ? "alert" : "status",
        className: message[0].tone === "error" ? "vv-error" : "vv-notice" }, message[0].text) : null,
      // Keyed by profile: key fields, previews, dialogs and results do not outlive it.
      h("div", { key: data.scope, id: "vv-panel", role: "tabpanel", "aria-labelledby": "vv-tab-" + tab[0] }, content),
      confirm[0] ? h(Dialog, {
        title: "Netzwerk-Stufen freigeben?", confirm: "Freigeben und speichern",
        onCancel: function () { confirm[1](null); },
        onConfirm: function () {
          var stages = confirm[0];
          confirm[1](null);
          save(stages);
        }
      }, h("p", null, "Nach dem Speichern dürfen diese Stufen im normalen Betrieb Daten senden:"),
        h(RemoteList, { stages: confirm[0], state: data, rows: draft[0].rows })) : null);
  }

  return Page;
}
