# Vox v1

Standalone Hermes Agent plugin, installed independently per profile. No Hermes fork. German and English only.

## Contract
register_tts_provider. Accept text, return validated playable audio at the requested path. Support Ogg/Opus for voice messages. List compatible voices by locale. Preserve German number rendering, optional expression tags, voice blending and speed ranges for Supertonic.

## Routing
Ordered enabled stages. Start local only. Cloud requires explicit opt-in per stage. Local-only blocks all remote inference and discovery even on failure. Skip unavailable stages. Bound each call and the whole chain. Stop on success or cancellation. Return sanitized errors and stage latency without content or credentials. Never silently enable a provider on upgrade.

## Backends
Supertonic and Piper (CPU), Microsoft Edge via explicit proxy, ElevenLabs, Mistral Voxtral, OpenRouter and Fish Audio. Check current API and locale support per model. Never assume a shared model ID or voice across vendors.

## Own server
Sonora: GET /v1/models, GET /v1/voices and POST /v1/audio/speech (WAV). A remote stage: local-only blocks it and it needs its own opt-in; a changed address needs consent again. Per-profile base URL and key reference. HTTPS, or HTTP to loopback and private addresses only. No environment proxy, no redirects, no content or credentials in errors and logs. Model IDs come from the server; manual IDs and saved selections stay.

## Catalogs
Curated list per cloud stage as offline fallback; vendor discovery where the vendor has it, only for an opted-in stage, cached per profile and key with a TTL and a manual refresh. New compatible IDs are usable without an update, deprecated ones are marked, the runtime accepts only curated or cached IDs.

## Dashboard
Separate plugin page per agent. Reorder by drag or buttons, enable stages, show missing prerequisites, replace keys through profile secret storage without reading values back. Validate and save atomically. Show effective order. Filter voices by language, preview a sample, expose speed, stability, similarity, pitch, volume and synthesis steps only where supported. Explicit synthetic single-stage and chain tests, label remote calls before sending.

## CPU catalog
Group by family then variant. Show language, size, license, measured RAM and latency when known, installed state and active choice. Explicit download with progress, cancel and retry. Pin sources and verify checksums. Activate only after offline CPU smoke test. Keep previous working model on failure. No GPU requirement or automatic deletion.

## Delivery
Land adapter and routing first, then model management and vendor adapters, then dashboard. Require offline tests, profile isolation, failure injection, DE/EN fixtures and measured CPU results before release. Migration is opt-in. Preserve existing command providers for rollback. Deployment and paid tests require separate approval.
