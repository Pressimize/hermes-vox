# Third-party notices

This repository holds no model weights, voices or vendored libraries. Python packages are installed by Hermes
when the plugin is enabled, models only on request; both keep their own licenses.

## Local models (`catalog.json` pins source, size and checksum)

- `supertonic/3` (Supertone): OpenRAIL-M, with use restrictions.
- Piper voices `de_DE-thorsten-medium` (CC0-1.0 voice data) and `en_US-ljspeech-medium` (public domain voice data).
- The Piper archives include espeak-ng data (GPL-3.0), and sherpa-onnx uses espeak-ng.

## Services and test tools

Cloud stages call Microsoft Edge's online service (through the unofficial `edge-tts` client), ElevenLabs,
Mistral, OpenRouter and Fish Audio under each vendor's terms. Product names belong to their owners. The optional
browser tests install the packages listed in `tests/browser/package-lock.json`, each under its own license.
Screenshots under `docs/` show the plugin inside Hermes Agent (Nous Research).

## Authors and license

Pressimize, with Claude (Anthropic) as co-author. The code of this project is under the MIT License
([LICENSE](LICENSE)), which does not cover the third-party components listed here.
