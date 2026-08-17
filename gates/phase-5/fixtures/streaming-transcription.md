# Streaming transcription

Use `livepeer.audio-transcriptions.websocket@1` for live PCM audio, incremental
transcript events, and a persistent diarized session. The reviewed offering is
`nemo-meeting-stream`.

Resolve the offering first, then connect to
`WS /v1/audio/transcriptions/stream`. Send little-endian, mono, 16 kHz PCM16
as binary WebSocket frames. Query parameters select the session id, language,
meeting preset, and speaker bound. Send `{"type":"finish"}` to flush final
events and close cleanly.

The session emits a snapshot followed by typed partial, final, speaker, and
lifecycle events. The work unit is accepted `audio_seconds`. Preserve event
order and session identity. On a policy or malformed-input close, fix the
request before reconnecting. After a transport failure, reconnect with a new
or released session id and bounded backoff.

Endpoint access uses `LIVEPEER_API_KEY`. Gateway SDK access uses the
clearinghouse-issued signer URL and headers. Discovery availability is not a
capacity guarantee.
