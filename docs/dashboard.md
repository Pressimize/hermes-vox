# Vox settings page

A German page **Vox** that edits the settings of one agent (profile). It exists twice, with the same logic and
the same backend: as a plugin page for Hermes Desktop and the Webapp (`desktop/plugin.js`), and as a tab of the
legacy `hermes dashboard`.

| Tab | What it does |
|---|---|
| Kette | Local-only switch, stage order (drag, arrow keys on the handle, buttons), stage switches, cloud or network opt-in per stage, parameters (for your own server also its address and key name), effective order. Saved in one write. |
| Lokale Modelle | CPU models by family and variant: license, download with progress and cancel, retry, repair, activate after an offline test, rollback. Nothing is deleted. |
| Schlüssel | Write-only keys in the profile's `.env`: set, replace, remove. Never read back. |
| Kette: Katalog | In a cloud or own-server stage's settings: models (and voices) from the vendor or server, when they were fetched, **Katalog aktualisieren**. Only for a saved, opted-in stage with local-only off; see [README](../README.md#model-and-voice-catalogs). `POST /api/plugins/vox/catalog/{stage}`. |
| Test | One stage or the whole chain on a fixed German or English sentence, never your own text. Remote stages are named and confirmed first. |

The page does not set `tts.provider`; it only shows whether Hermes currently uses Vox. Switch with
`tts.provider: vox` in `config.yaml`, and back to the previous value to roll back.

## Access and opt-in

| Access | Vox page | How to get it |
|---|---|---|
| Hermes Desktop | sidebar entry **Vox**, command **Vox öffnen**, path `/vox` | two switches, both off by default, see below |
| Webapp (`hermes webapp`) | the same | the same; the Webapp loads desktop plugins from the serving host |
| `hermes dashboard` (deprecated by Hermes) | tab **Vox** | `plugins.enabled` only |
| CLI and files | no page | `hermes vox list/download/verify/activate/rollback/bench`, `config.yaml`, the profile's `.env` |

1. Install the plugin for the agent (see the README) and enable its Python half: `hermes plugins enable vox`
   (`plugins.enabled` in that profile's `config.yaml`). Restart Hermes so the backend routes are mounted.
2. In Desktop or the Webapp open **Capabilities → Plugins** (redesigned interface: **Market → Plugins**), press
   **Rescan** if **Vox** is missing, and switch its Desktop half on.

Desktop copies `plugins/vox/desktop/` to `$HERMES_HOME/desktop-plugins/vox/` and runs that one copy for every
agent. Only plugin folders on the computer running Desktop are copied; with a remote backend, install the desktop
half through **Install from Git** with the Desktop target checked (documented by Hermes, not tried here).

## Profiles

The page always shows the agent of the focused chat, named in **Profil:**. When that changes, the page starts
over: drafts, typed keys, open confirmations, test results and audio previews are discarded, late answers are
ignored, and a click that happens before the page has redrawn sends nothing. Every request after the first also
names the profile it was loaded from; the backend refuses it (`409`) if it would reach another one. Downloads
already running continue for the profile that started them.

## Compatibility and limits

- Built and tested against the Desktop SDK of Hermes `ad9875b15b0e` only. It needs `host.state.profile`,
  `connectionId` and `focusedSessionOwner`, `ROUTES_AREA`, `SIDEBAR_NAV_AREA`, `PALETTE_AREA` and `ctx.rest`.
- Checked in the real Webapp and Hermes Desktop of that commit on Windows, with throwaway profiles: opt-in under
  **Capabilities → Plugins**, sidebar entry, saving, confirmation, write-only keys, switching between two agents,
  reload. The automated tests run the file against a stand-in for the SDK (`tests/browser/desktop/`). Not
  covered: drag and drop next to the app's own drop targets, a remote backend.
- Reloading the Webapp or Desktop on `#/vox` opens the start page: Hermes loads disk plugins after it has
  resolved the address. Use the sidebar entry.
- An agent with an older version of this plugin (0.4.x) has a backend that ignores the profile check; the page
  still starts over on a switch. Keep the versions of all agents equal.
- Under `plugins.isolation: host` Hermes serves the backend through the plugin host; that path is untested.
- The legacy dashboard stays as it was, plus the profile check.

## Screenshots

From a throwaway `HERMES_HOME` on Windows with the outbound network blocked.

Desktop plugin in the test harness (not the Hermes app; its theme colors are the harness's own):

![Desktop plugin, chain, dark](screenshots/desktop-chain.png)
![Desktop plugin, license dialog, light](screenshots/desktop-dialog.png)
![Desktop plugin, models at 390 px](screenshots/desktop-mobile.png)

Legacy dashboard. Pictures marked *mocked* replace the server answer in the browser, because the state needs
model weights, which were never downloaded.

![Configured chain](screenshots/chain.png)
![Confirmation before a cloud stage is saved](screenshots/confirm-cloud.png)
![Confirmation before a remote test](screenshots/confirm-test.png)
![Write-only keys](screenshots/keys.png)
![Model catalog with an active model and a running download (mocked)](screenshots/models-mock.png)
![Failed download without network](screenshots/download-failed.png)
![Audio preview (mocked server answer)](screenshots/preview-mock.png)
![390 px wide](screenshots/mobile.png)

## Server side

- Hermes authenticates every `/api/plugins/vox/` request and binds the profile from `?profile=`. The plugin
  must be in that profile's `plugins.enabled`.
- Values are validated against `dashboard_spec.py`. Options the page does not edit (a `proxy`, options of a
  newer version) stay in `config.yaml` and are not sent to the browser.
- Turning a cloud stage live, and every test that would send data, needs the stage names in
  `confirm_remote`; a changed config is refused as stale.
- Logs name action and exception type only, never bodies, keys, text, audio or transcripts.
- Downloads and activations run in the dashboard process. A restart forgets their progress; verified files
  stay.

## Test steps

Automated, offline, with fake stages and models (needs the Python of an installed Hermes with FastAPI and
httpx):

```sh
HERMES_HOME=$(mktemp -d) HERMES_DISABLE_LAZY_INSTALLS=1 PYTHONPATH=<hermes-agent> <hermes python> -m unittest discover -s tests
```

In the browser (needs Node 20+, Chrome, and an installed Hermes):

```sh
cd tests/browser
npm ci
HERMES_AGENT_DIR=<hermes-agent> npm test              # legacy dashboard
HERMES_AGENT_DIR=<hermes-agent> npm run test:desktop  # desktop/plugin.js in the SDK stand-in
```

Vox also needs ffmpeg on `PATH` or in `FFMPEG_PATH`.
Optional: `HERMES_PYTHON`, `BROWSER_CHANNEL` (`msedge`, `chromium`) or `BROWSER_PATH`, and `SHOTS_DIR` for
screenshots. Each run creates a temporary home with random dummy credentials, blocks outbound connections of
the dashboard process and ends it and its helper gateway afterwards (the gateway only gets an unusable proxy).
If you abort a run, check for leftover `gateway run` processes and `dashboard-test-*` folders in the temp
directory. It covers keyboard, drag and button reordering, cloud
confirmations, persistence, write-only keys, the offline test, mocked download/cancel/preview, the default
(dark) and `nous-blue` (light) themes at 1280 px and 390 px (no horizontal overflow, text contrast at least
4.5:1, dialog fits), and route protection behind sign-in. It does not download or run a model.

Behind sign-in, Hermes also accepts a token you provision in `HERMES_DASHBOARD_SESSION_TOKEN`, as a second
credential. Set it only on purpose.

The desktop run covers registration and opt-in, the same editing, key, confirmation and test flows, model
download and cancel (mocked), agent switches with pending input and late answers, a misrouted write, an agent
without the plugin, and both a dark and a light palette at 1280 px and 390 px.

The sources of both UIs are in `ui/`: `core.js` holds the page, `dashboard.js` and `desktop.js` connect it,
and `python ui/build.py` writes `dashboard/dist/index.js` and `desktop/plugin.js`. A unit test fails if they
are stale.

By hand, in a throwaway home:

1. Copy the repository to `<tmp>/plugins/vox`, put `plugins: {enabled: [vox]}` in `<tmp>/config.yaml` and
   start `HERMES_HOME=<tmp> hermes dashboard`. Open the tab **Vox**: local-only is on, every stage is off.
2. Focus a drag handle, press Home, arrow down, arrow up; drag a card; use ▲ ▼. Save, reload: same order.
3. Switch a cloud stage on, turn local-only off, tick "Cloud freigeben", save: a dialog names the vendor. Esc
   saves nothing.
4. Store a dummy key: the field empties, the value appears in `<tmp>/.env` only.
5. Test that stage: the vendor is named before anything is sent. With a dummy key it ends in "Schlüssel
   abgelehnt"; without network in "Netzwerkfehler".
6. With a second profile, switch profiles: chain, keys and models differ.
7. Under Lokale Modelle, download (real download), cancel, retry, activate, then activate another and roll back.
