# hermes-vox
Configurable speech synthesis chains for Hermes Agent

**Status:** routing, model catalog, two local CPU backends (`supertonic`, `piper`), a backend for your own
Sonora server and five cloud backends
(`edge`, `elevenlabs`, `mistral`, `openrouter`, `fish-audio`). Automated tests use simulated providers and malformed audio
fixtures. Separate integration checks exercised Sonora with NeuTTS Mini 1 and Pokka Mini in
German and English. ElevenLabs and Edge were also exercised. Mistral and Fish Audio still
need live verification. Save your current `tts.provider` before switching.
Requirements: [SPEC.md](SPEC.md).

## Quickstart

Needs [Hermes Agent](https://github.com/NousResearch/hermes-agent) and, for anything but WAV output, `ffmpeg`.
The example uses a German Piper voice on the CPU. `$HERMES_HOME` is the home of the profile; each profile has its
own copy and settings.

Compatibility checks used Hermes Agent revision `941d3d1c88`. This plugin uses internal
Hermes APIs. Test new Hermes versions in a separate profile before upgrading.
Set `HERMES_HOME` to the existing profile directory first. Run the following in a
POSIX shell script. Review the model license before running the acceptance step.

```sh
# Run from a clean source checkout. Use the existing profile directory.
set -eu
: "${HERMES_HOME:?Set HERMES_HOME to the absolute path of your Hermes profile}"
case "$HERMES_HOME" in /*) ;; *) echo "Use an absolute profile path" >&2; exit 1 ;; esac
test -f "$HERMES_HOME/config.yaml"
export HERMES_HOME
dest="$HERMES_HOME/plugins/vox"
mkdir -p "$HERMES_HOME/plugins"
mkdir "$dest"  # refuse to overwrite an existing plugin
cp ./*.py catalog.json plugin.yaml LICENSE NOTICE.md "$dest/"
cp -R dashboard desktop "$dest/"
hermes plugins enable vox
hermes vox download piper/de_DE-thorsten-medium                    # shows the license
```

After reviewing the license, run these commands only if you accept it. Use the same exported `HERMES_HOME`.

```sh
hermes vox download piper/de_DE-thorsten-medium --accept-license
hermes vox activate piper/de_DE-thorsten-medium                    # offline test, then switch
```

Then in the profile's `config.yaml` (merge with what is there), and restart a running gateway:

```yaml
tts:
  provider: vox
plugins:
  entries:
    vox:
      settings:
        local_only: true
        language: de
        chain:
          - {stage: piper, enabled: true}
```

To go back, restore the previous `tts.provider`.

## Files

The repository root is the plugin directory:

```
$HERMES_HOME/plugins/vox/
  plugin.yaml  __init__.py  provider.py  routing.py  stages.py  engines.py  german.py  audio.py  decode.py
  models.py  worker.py  cli.py  catalog.json  cloud.py  catalogs.py  cloud_tts.py
  selfhosted.py  sonora.py
  dashboard_spec.py  dashboard/  desktop/
```

## Settings page

A German page **Vox** for Hermes Desktop and the Webapp (opt-in: **Capabilities → Plugins**), and the same page as
a tab of the legacy `hermes dashboard`: stage order, local-only and cloud opt-in, parameters, write-only keys, the
CPU model catalog and synthetic tests. It was checked in the real Webapp and Desktop; the automated tests use a
stand-in SDK. See [docs/dashboard.md](docs/dashboard.md) for setup, compatibility limits and test steps.

## Configuration

In the profile's `config.yaml`. `elevenlabs` shows a cloud stage that is switched off.

```yaml
tts:
  provider: vox            # after a model is active
plugins:
  entries:
    vox:
      settings:
        local_only: true
        chain_timeout: 60
        language: de       # de, en or unset
        chain:
          - {stage: supertonic, enabled: true, blend: {F2: 0.7, F4: 0.3}, speed: [1.05, 1.2], steps: 16}
          - {stage: piper, enabled: true, timeout: 30}
          - {stage: sonora, enabled: false, cloud_opt_in: false, base_url: "https://sonora.example.org"}
          - {stage: elevenlabs, enabled: false, cloud_opt_in: false}
```

The generic `voice` and `model` arguments are ignored because IDs differ per vendor; each chain entry
is passed to its stage as options.

| Option | Stage | Meaning |
|---|---|---|
| `voice` (default `F1`) or `blend` | supertonic | voice `F1`–`F5`, `M1`–`M5`, or weighted mix |
| `steps` (default 8) | supertonic | synthesis steps |
| `tags` (default `laugh`, `sigh`, `breath`), `sentences_per_tag` (2) | supertonic | expression tags; `tags: []` removes all |
| `numbers: false` | supertonic | do not write German numbers out |
| `speed`: number or `[min, max]` | both | 0.7–2.0; a speed in the request wins |
| `cpu_threads` (default: up to 4) | both | inference threads |

With `language: de`, unit words that Hermes writes in English ("64 percent") become German again, and for
Supertonic amounts, dates, years, units, versions and large numbers are written out. Expression tags are
kept only between two sentences; Piper removes them. Without a language Supertonic gets no language hint and
no German preparation, and Piper takes its German voice if one is active, else the English one.

## Models

The engines come with `plugins enable`: `supertonic` and `num2words` for Supertonic, `sherpa-onnx`,
`sherpa-onnx-core` and `numpy` for Piper. Hermes installs them into the environment it manages; a `pip install`
of your own is lost when Hermes rebuilds it. After updating an installed copy, `disable` and `enable` it again,
then restart a running gateway. sherpa-onnx stays below 2.x, which removed espeak-ng and cannot speak Piper
voices. `list` names what is missing.

```sh
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox list
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox download piper/de_DE-thorsten-medium                    # shows the license
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox download piper/de_DE-thorsten-medium --accept-license
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox activate piper/de_DE-thorsten-medium                    # offline test, then switch
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox rollback piper:de                                       # or piper:en, supertonic
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox verify piper/de_DE-thorsten-medium
hermes -p "${PROFILE:?Set PROFILE to the profile name}" vox bench piper/de_DE-thorsten-medium --language de
```

| Model | Download | License |
|---|---|---|
| `supertonic/3` (German, English) | 383 MiB | OpenRAIL-M (use restrictions) |
| `piper/de_DE-thorsten-medium`, `-int8` | 64, 20 MiB | CC0-1.0 (voice data) |
| `piper/en_US-ljspeech-medium`, `-int8` | 64, 20 MiB | public domain (voice data) |

The Piper archives include espeak-ng data (GPL-3.0), and sherpa-onnx uses espeak-ng. Piper voices with
research-only or non-commercial data (`lessac`, `ryan`) are left out.

- Models live in `$HERMES_HOME/vox-models`, per profile. Nothing is downloaded on its own and no model
  is deleted.
- Every file is pinned to a source revision, size and checksum (`catalog.json`). Ctrl+C cancels; a repeated
  download keeps the files already verified (a partial file starts over). Network errors are retried.
- `activate` loads and runs the model in a separate process with network access refused; each of its
  languages must yield audible audio. Only then does it become active; on failure, crash, timeout or
  cancellation the previous one stays. Audible audio **does not** show that it sounds right.
- The RAM and time shown by `list` are what that test measured on this machine. `bench` prints load time,
  synthesis time, peak memory and real-time factor; it changes nothing.
- A damaged model fails its stage and the chain moves on; download it again to repair it.
- Under `plugins.isolation: host` Hermes does not register plugin commands, so `hermes vox` is missing.

## Own server (Sonora)

Stage `sonora` speaks through your own server, API as in Sonora's `SPEC.md`: `GET /v1/models`,
`GET /v1/voices?model=`, `POST /v1/audio/speech` with a WAV answer. To use it with local fallback:

```yaml
          - {stage: sonora, enabled: true, cloud_opt_in: true, base_url: "http://10.0.0.5:8000",
             model: neutts-mini-1, voice: {de: <id>, en: <id>}, timeout: 60}
          - {stage: supertonic, enabled: true}
```

`SONORA_API_KEY` goes into the profile's `.env`. It is a remote stage like a cloud stage: it runs only with `local_only: false`, `enabled: true` **and**
`cloud_opt_in: true` (the page calls this the network opt-in). Saving a new address for an enabled stage
asks for consent again.

- **Address** `base_url`: `https://host[:port][/prefix]`, or `http://` if **every** address of the host is
  loopback or private (`10/8`, `172.16/12`, `192.168/16`, `100.64/10`, `fc00::/7`); otherwise the stage fails
  as `insecure_url` without sending anything. No user name, password, query or fragment; a trailing `/v1` is
  dropped. Plain HTTP shows key and content to anyone on that network.
- **Key:** a bearer token from the profile's secret storage, required. `key_env` names another secret
  starting with `SONORA_`; other names are refused, so another service's key is never sent there.
- Environment proxies are **ignored** (a server reachable only through a proxy does not work), redirects are
  not followed, there are no retries and errors are status words only. HTTPS certificates are verified; a
  private CA has to be trusted by the system (or `SSL_CERT_FILE`).

- **Models and voices** come from the server (button **Katalog aktualisieren**, cached per address and key).
  Offline the list holds `neutts-mini-1` (default) and `pokka-mini`. Any model or voice ID can be typed and
  a saved one stays, listed or not. There is no default voice (`no_voice`).
- Sonora needs a language. Without one, the first language (German, then English) with a configured voice is
  used; for a single voice ID what the catalog says, else German.
- `speed` is not sent. Text over 4000 characters after preparation fails as `text_too_long` and the next stage
  speaks it. A full queue (429) is `rate_limited`; the next stage runs, `Retry-After` is not waited for.
- The answer is WAV; other formats are made locally, so ffmpeg is required as for cloud stages.

## Cloud stages

Keys are read per call from the profile's secret storage (`agent.secret_scope.get_secret`, normally
that profile's `.env`), never from `config.yaml`. Keys added only through `hermes auth add` are not seen.

A cloud stage runs only with `local_only: false`, `enabled: true` **and** `cloud_opt_in: true`. Otherwise
it is neither probed nor is its key read. Vendor endpoints are fixed in code, redirects are not followed, there
are no retries (the next stage is the retry) and replies are capped at 32 MiB. A failed stage reports one
word: `auth`, `quota`, `rate_limited`, `rejected`, `server_error`, `network`, `timeout`, `bad_response`,
`unsupported_model` or `invalid_config`, never a response body, URL or key. `unavailable` means a
prerequisite is missing. Accepted model IDs are the curated ones below and those of the cached catalog.
Further words here: `no_voice`, `no_proxy`, `no_text`, `no_ffmpeg`, `unsupported_language`, `unsupported_voice`.

| Stage | Secret | Endpoint | Models (first is the default) | Speed |
|---|---|---|---|---|
| `edge` | none | Microsoft Edge's online service via `edge-tts`, **through a proxy only** | none | 0.5-2.0 |
| `elevenlabs` | `ELEVENLABS_API_KEY` | `api.elevenlabs.io/v1/text-to-speech/{voice}` | `eleven_multilingual_v2`, `eleven_flash_v2_5`, `eleven_v3`, `eleven_v4`, `eleven_v4_turbo`, `eleven_turbo_v2_5` (deprecated) | 0.7-1.2 |
| `mistral` | `MISTRAL_API_KEY` | `api.mistral.ai/v1/audio/speech` | `voxtral-mini-tts-3-1`, `voxtral-mini-tts-3-0` | none |
| `openrouter` | `OPENROUTER_API_KEY` | `openrouter.ai/api/v1/audio/speech` | `mistralai/voxtral-mini-tts-3-1`, `mistralai/voxtral-mini-tts-3-0`, `microsoft/mai-voice-2.1`, `microsoft/mai-voice-2.1-flash`, `elevenlabs/eleven-multilingual-v2`, `elevenlabs/eleven-flash-v2.5`, `fish-audio/s2.1-pro`, `elevenlabs/eleven-turbo-v2.5` (deprecated) | 0.5-2.0 (ElevenLabs 0.7-1.2, Voxtral none) |
| `fish-audio` | `FISH_API_KEY` | `api.fish.audio/v1/tts` | `s3-pro`, `s3-pro-free`, `s2.1-pro`, `s2-pro`, `drama-3` | 0.5-2.0 (not `s3-pro-free`) |

Endpoints, model IDs and voices checked against vendor documentation on 2026-12-29. Fish's `s1` retires on
2026-12-31 and is not offered. `edge-tts` is an unofficial client of a service Microsoft does not document
for this use; it can stop working at any time.

`voice` is one ID, or one per language: `voice: {de: ..., en: ...}`.

| Stage | Voice without `voice` |
|---|---|
| `edge` | `de-DE-KatjaNeural`, `en-US-AriaNeural` |
| `mistral`, OpenRouter's Voxtral models | `voice_481` (Heidi, German), `voice_447` (Margaret, US English) |
| `fish-audio` | Fish's own default voice |
| `elevenlabs`, other OpenRouter models | none, `voice` is required |

Other options: `model`, `speed` (number; a speed in the request wins), `stability` and `similarity`
(`elevenlabs`), `expressiveness` 1-4 (`mistral`), `proxy`, `volume` (`"+10%"`) and `pitch` (`"-5Hz"`)
(`edge`). Unsupported options are ignored.

**Edge** needs `pip install edge-tts` in Hermes' Python (tested against the 7.2.7 interface) and an HTTP(S)
proxy, from the secret `EDGE_TTS_PROXY` (use this if the URL carries a password) or the entry's `proxy`.
Without one it sends nothing, whatever the environment's proxy variables say. The other stages use the
environment's usual proxy variables.

Every cloud stage needs a local ffmpeg: it asks for MP3, converts to the requested format and checks it.
Without ffmpeg nothing is sent. Voice lists show the configured (or default) voice per language, then those
of the cached catalog.

## Model and voice catalogs

Every cloud stage has a short curated list that works offline. Where the vendor can be asked, the settings
page adds what it reports, so a new compatible model is selectable without a plugin update.

- **Only after opt-in.** A vendor is asked only for a stage saved with `cloud_opt_in: true` while
  `local_only` is `false`: by **Katalog aktualisieren**, or when its settings are opened and the list is missing
  or older than 24 hours. Speaking, transcribing and listing never fetch.
- **Cache per profile and key** in `$HERMES_HOME/vox-catalog/<stage>.json`, without the key itself. After a
  key (or Edge proxy) change the old file is ignored: refresh again, or a model known only from it is refused
  as `unsupported_model`. An expired list stays valid for running; a failed refresh keeps it.
- **Bounds:** fixed HTTPS endpoints, no redirects, GET only, 25 s per refresh, 8 MiB per reply, at most
  20 pages and 2000 entries.
- Models that speak neither German nor English are hidden, and a run in a language a model does not list fails
  as `unsupported_language`. No language information means "not ruled out".
- Deprecated entries are marked (**veraltet**) and stay selectable. Curated IDs the vendor no longer lists are
  marked **nicht im Anbieterkatalog**.

| Stage | Models | Voices | Deprecation |
|---|---|---|---|
| `elevenlabs` | `GET api.elevenlabs.io/v1/models` | `GET api.elevenlabs.io/v2/voices` (account, saved and premade) | fixed table (the API reports none for models), `is_legacy` for voices |
| `mistral` | `GET api.mistral.ai/v1/models` | `GET api.mistral.ai/v2/audio/voices` (presets and own) | `deprecation` from the model list |
| `openrouter` | public `openrouter.ai/api/v1/models` and `/api/v1/audio/speech/models`, no key sent | per model (`supported_voices`); others are refused as `unsupported_voice`. No account voices | `expiration_date`, plus a fixed table |
| `fish-audio` | **no endpoint**: curated only, because Fish bills an unknown ID as `s3-pro` | `GET api.fish.audio/model`: all of the account's, plus the best 100 public ones per language | none |
| `edge` | one fixed service | `edge-tts` voice list through the proxy, German and English locales only | `Status` of the voice |
| `supertonic`, `piper` | offline `catalog.json` | the installed model's files | none |

Voices are suggestions in the voice fields; any ID can still be typed. Groq has no TTS stage here.

## Routing

- Only entries with `enabled: true` run, in list order. An update never adds or enables one.
- `local_only` is `true` unless set to `false`. It blocks remote stages before they are probed.
- A remote stage additionally needs `cloud_opt_in: true`.
- `timeout` (default 30 s) bounds one stage, `chain_timeout` (default 60 s) the whole chain; both max 600 s.
- Success, cancellation (`/stop`) and silence end the chain.
- Errors name stage and status only, never content, exception text or keys.

Python cannot kill a thread. A timed-out or cancelled stage gets its cancel event set, its result is
discarded and it is skipped (`busy`) until it returns. Real stages must honour `timeout` and `cancel`;
a request already sent to a cloud vendor cannot be recalled.

`/stop` is read from `tools.context.is_interrupted`, a Hermes internal (`hermes plugins validate` warns).
Under `plugins.isolation: host` (not the default) it is untested and `/stop` may not reach the chain.

## Audio

A stage writes into a private temporary directory. The result is checked and only then moved to the
requested path. WAV is checked by its structure. Ogg/Opus, MP3 and FLAC are fully decoded offline by a
local ffmpeg (`FFMPEG_PATH`, else the one Hermes finds, else `PATH`) with the matching codec only; input
goes through a pipe, so no file or URL is opened from it. Invalid audio, a decoder timeout (at most 20 s,
within the stage timeout), more than 30 minutes or 32 MiB, and **a missing ffmpeg** fail the stage, and
the next one runs. Without ffmpeg only `.wav` output works. MP3 has no end marker or checksum, so a
damaged or truncated MP3 that still decodes is accepted. Hermes converts non-Ogg output to Opus for voice
messages (needs ffmpeg).
Stage latency is written to the Hermes log.

## Tests

Offline, no model weights. Standard library only; tests needing ffmpeg (with libopus and libmp3lame),
`numpy`, `num2words`, `supertonic` or `sherpa-onnx` are skipped without them:

```sh
python -m unittest discover -s tests
```

Without Hermes the base class is stubbed and the `/stop` test is skipped. To test against an installed
Hermes, use its venv Python with `PYTHONPATH` set to the `hermes-agent` directory.

## License and authors

The code of this project is released under the [MIT License](LICENSE), Copyright (c) 2026 Pressimize.
Third-party software, models and voices are not covered and keep their own terms: see [NOTICE.md](NOTICE.md).

Authors: Pressimize, with Claude (Anthropic) as co-author.
