# Advertised Capability Phase 7 Blind Validation

Date: 2026-08-20

Scope: fresh blind validation from `AGENTS.md`,
`docs/specifications/002-advertised-capability-access.md`, the shipped
`skills/livepeer-workflow-construction/SKILL.md`, and the installed
`livepeer-roboflow` CLI. I did not use boss-thread history, did not inspect
`.env`, did not print credentials, did not start model containers, and did
not edit other repos or the milestone ledger.

All live `gateway_sdk` workload commands used:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-}
```

## Discovery Summary

Commands:

```bash
livepeer-roboflow blocks --origin livepeer --search text-completion --json
livepeer-roboflow blocks --origin livepeer --search transcription --json
livepeer-roboflow blocks --origin livepeer --search gateway --json
livepeer-roboflow search --offline --offering vllm-qwen3-coder-30b-sdk-canary --json
livepeer-roboflow search --offline --capability audio.transcription --json
livepeer-roboflow search --offline --capability audio.asr --json
```

Findings:

- `roboflow_livepeer_blocks/livepeer_text_completion@v1` is installed and
  provider-bound for `gateway_sdk`; the vLLM interface profile is verified,
  but `search` reports `catalog_access.executable: false` with reason
  `live_discovery_required`.
- `roboflow_livepeer_blocks/livepeer_audio_transcribe@v1` is installed and
  `search --capability audio.transcription` reports
  `catalog_access.executable: true`, reason `installed_typed_block`.
- `roboflow_livepeer_blocks/livepeer_gateway_call@v1` is installed.
- `whisper-large-v3-asr` is unverified and non-executable:
  `catalog_access.reason: discovery_unroutable`.

## Task 1: Typed Text Completion

Workflow:

```bash
livepeer-roboflow build text-completion-single-block \
  --output artifacts/phase7-blind-validation/text-completion.workflow.json \
  --json
livepeer-roboflow validate artifacts/phase7-blind-validation/text-completion.workflow.json --json
```

Validation passed with `public_workflow_contract`.

Live command:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-} \
livepeer-roboflow run \
  --workflow artifacts/phase7-blind-validation/text-completion.workflow.json \
  --input prompt='"Reply with OK."' \
  --provider gateway_sdk \
  --max-price-wei 250000000000 \
  --timeout-seconds 20 \
  --json
```

Result: failed closed.

- `ok: false`
- `error_code: text_completion_response_malformed`
- `error: completion text must be a string`
- CLI failure envelope reported `authorized_wei=0`, `paid_wei=0`, USD
  unknown, but this is not trusted as a spend measurement because the
  failure happened after the provider returned a response and the CLI falls
  back to prepayment cost on post-response normalization failures. Recorded
  spend for this lane is therefore `authorized_wei=unknown`,
  `paid_wei=unknown`, USD unknown.

This is honest typed-driver UX for the current live vLLM shape: the sibling
generic profile call completed against the same app and showed the two-token
output in `message.reasoning` with `message.content: null`; the typed block
does not fabricate a string from that response shape.

## Task 2: Realtime Transcription

Input audio was a local two-second WAV cut from the repository MP3:

```bash
ffmpeg -hide_banner -loglevel error -y -ss 0 -t 2 \
  -i 'Why I Dont Make Fun Of Python.mp3' -ar 16000 -ac 1 \
  artifacts/phase7-blind-validation/python-sample.wav
```

Workflow used `roboflow_livepeer_blocks/livepeer_audio_transcribe@v1` with
`audio_path` as a workflow input and outputs `text`, `chunks`, and `result`.
The first blind-authored version selected non-declared `provider_metadata`
and `usage` outputs directly; `validate` correctly failed with
`workflow_selector_invalid`. After selecting `$steps.transcribe.result`,
validation passed.

Live command:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-} \
livepeer-roboflow run \
  --workflow artifacts/phase7-blind-validation/audio-transcription.workflow.json \
  --provider gateway_sdk \
  --max-price-wei 5000000000000 \
  --timeout-seconds 60 \
  --json
```

Result: completed.

- Transcript: `I can feel it bubbling.`
- Chunk count: `1`
- Provider: `gateway_sdk`
- Driver: `audio.transcription.realtime-websocket@v1`
- Application: `livepeer-example/realtime-transcription`
- Usage: `pcm_bytes=64000`
- Cost metadata: `authorized_wei=62545211952`, `paid_wei=unknown`,
  `usd=unknown`

This used a file source only; no browser/WebRTC capture was used.

## Task 3: Generic Gateway Profile Call

Catalog/profile:

- Offering: `vllm-qwen3-coder-30b-sdk-canary`
- App: `vllm/qwen3-coder-30b`
- API profile: `openai.chat-completions@v1`
- Request path: `/v1/chat/completions`
- Verification: `verified`

Validation:

```bash
livepeer-roboflow validate artifacts/phase7-blind-validation/qwen-generic.workflow.json --json
```

Live command:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-} \
livepeer-roboflow run \
  --workflow artifacts/phase7-blind-validation/qwen-generic.workflow.json \
  --input prompt='"Reply with OK."' \
  --provider gateway_sdk \
  --max-price-wei 250000000000 \
  --timeout-seconds 20 \
  --json
```

Result: completed.

- Response model: `qwen3.8-27b`
- `finish_reason: length`
- `message.content: null`
- `message.reasoning: "The user"`
- Usage: `prompt_tokens=43`, `completion_tokens=2`, `total_tokens=45`
- Cost metadata: `authorized_wei=42530744128`, `paid_wei=unknown`,
  `usd=unknown`

## Task 4: External WORKFLOWS_PLUGINS Block

Following the skill cookbook, I authored
`qwen_profile_plugin/qwen_profile_completion@v1` under ignored local
artifacts and set:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-workflow-kit/artifacts/phase7-blind-validation:${PYTHONPATH:-}
WORKFLOWS_PLUGINS=qwen_profile_plugin
```

Commands:

```bash
livepeer-roboflow blocks --search qwen-profile --json
livepeer-roboflow describe-block qwen_profile_plugin/qwen_profile_completion@v1 --json
livepeer-roboflow validate artifacts/phase7-blind-validation/qwen-profile.workflow.json --json
```

Results:

- Block appeared with discriminator
  `qwen_profile_plugin/qwen_profile_completion@v1`.
- Purpose: `Typed wrapper for the cataloged Qwen profile.`
- Workflow validation passed with `public_workflow_contract`.
- Offline/fake runtime path was validated by the permanent focused tests:

```bash
python3 -m pytest -q \
  tests/test_advertised_capability_phase6_skill.py::test_external_profile_plugin_example_runs_with_offline_injected_runtime \
  tests/test_advertised_capability_phase6_skill.py::test_external_profile_plugin_example_validates_via_documented_subprocess_path
```

Result: `2 passed`.

No live external-plugin run was needed because the generic live call already
covered the same verified profile under capped spend.

## Task 5: Unverified Profile UX

Catalog command:

```bash
livepeer-roboflow search --offline --capability audio.asr --json
```

Catalog result:

- Offering: `whisper-large-v3-asr`
- Profile verification: `unverified`
- `catalog_access.executable: false`
- `catalog_access.reason: discovery_unroutable`

Fail-closed workload command:

```bash
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-} \
livepeer-roboflow run \
  --workflow artifacts/phase7-blind-validation/unverified-asr.workflow.json \
  --provider gateway_sdk \
  --max-price-wei 1 \
  --timeout-seconds 10 \
  --json
```

Result:

- `ok: false`
- `error_code: provider_transport_failed`
- `error: Livepeer provider transport failed (NoRunnerAvailableError)`
- Cost envelope: `authorized_wei=0`, `paid_wei=0`, USD unknown

The agent-facing run error did not include the catalog reason
`discovery_unroutable`; that reason was visible from `search`.

## Spend Summary

New Phase 7 lane workload ceilings:

- Typed text completion: `250000000000` wei
- Generic vLLM Gateway call: `250000000000` wei
- Realtime transcription: `5000000000000` wei
- Unverified ASR fail-closed attempt: `1` wei

Known new authorized wei:

- Typed text completion: `unknown`; the CLI failure envelope reported `0`,
  but that value is not trusted because the failure happened after a priced
  provider response. A sibling generic call to the same app authorized
  `42530744128` wei, so this lane likely authorized roughly `4.25e10` wei.
- Generic vLLM Gateway call: `42530744128`
- Realtime transcription: `62545211952`
- Unverified ASR: `0`
- Total known new authorized: at least `105075956080` wei, plus the
  unmeasured typed text-completion authorization.

Known paid wei:

- Typed text completion: `unknown`
- Unverified ASR: `0`
- Generic vLLM Gateway call: `unknown`
- Realtime transcription: `unknown`

USD spend remains unknown where the provider metadata reports USD as unknown.
Even with an estimated `42530744128` wei typed-lane authorization, the Phase 7
authorized total would be approximately `147606700208` wei, below the
requested Phase 7 local ceiling of `250000000000000` wei.

Known advertised-capability authorized spend across phases:

- Phases 1-4 known authorized: `85630754792` wei
- Phase 5 known authorized: `0` wei
- Phase 6 known authorized: `0` wei; offline only
- Phase 7 known authorized: at least `105075956080` wei, plus the unmeasured
  typed text-completion authorization
- Run-wide known authorized: at least `190706710872` wei, or approximately
  `233237455000` wei including the typed-lane estimate

## Triage

Product-serving finding added to `docs/deferred-findings.md`: the verified
typed text-completion path fails closed against the current live vLLM response
shape while the generic profile path completes. I did not change profile
verification, block executability, or catalog flags.

Product-serving finding also added for the root cause of the typed lane's
unknown spend: post-response failures currently lose measured authorization
cost and the CLI reports a prepayment zero envelope instead.

No new network-side ask was added. The unverified ASR blocker is already
represented by `discovery_unroutable` in the catalog and by existing
`docs/network-side-asks.md` signer-origin/schema asks.

## Validation

Completed:

```bash
python3 -m compileall -q livepeer_roboflow roboflow_livepeer_blocks

python3 -m pytest -q \
  tests/test_advertised_capability_phase6_skill.py::test_external_profile_plugin_example_runs_with_offline_injected_runtime \
  tests/test_advertised_capability_phase6_skill.py::test_external_profile_plugin_example_validates_via_documented_subprocess_path

python3 -m pytest -q \
  tests/test_advertised_capability_phase6_skill.py \
  tests/test_runtime_convergence_phase10.py \
  tests/test_gateway_sdk_transcription.py

python3 -m pytest -q tests

git diff --check
```

Results:

- Compileall passed.
- Focused external-plugin tests: `2 passed`.
- Focused Phase 6/spend-control/transcription tests: `29 passed`.
- Full stock offline suite: `2104 passed, 44 skipped`.
- Full branch-SDK offline suite: `2104 passed, 44 skipped` (reviewer run with
  `PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src`).
- `git diff --check` passed before staging.
