# Installed CLI Contract

Use this reference only when `livepeer-roboflow` is not on `PATH`.

## Locate the Product

Try these surfaces in order:

1. `livepeer-roboflow`
2. `python3 -m livepeer_roboflow`
3. `<plugin-root>/scripts/livepeer-cli`

The plugin launcher checks an installed console script, an installed Python
module, and its managed environment. If the plugin bundle includes one product
wheel under `wheels/`, it installs that default wheel into a user-scoped
managed environment and runs the module. Python 3.12 is the supported runtime.
The wheel's default dependencies include installed-stock Roboflow Inference,
official `livepeer-gateway` 1.x, and `python-dotenv`; no extra or separately
staged Inference wheel is part of the public installation procedure.

For a wheel delivered outside the plugin, use Python 3.12 with `pip`. This
user-scoped sequence does not require `venv` or `ensurepip`. On PEP 668 hosts,
the explicit `--break-system-packages` flag permits only this `--user` install;
it does not write system package directories.

<!-- decision020-clean-install-start -->
```bash
python3.12 -m pip --version
python3.12 -m pip install --user --break-system-packages --no-warn-script-location ./roboflow_livepeer_blocks-0.1.0-py3-none-any.whl
python3.12 -m pip check
cp "$(python3.12 -c 'import site; print(site.USER_BASE)')/share/livepeer-agent-media/.env.example" .env
python3.12 -m livepeer_roboflow build text-completion-single-block --output workflow.json --json > build-result.json
python3.12 -m livepeer_roboflow validate workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"runner"' \
  --provider runner --max-cost-usd 0 --json > validate-result.json
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"runner"' \
  --provider runner --max-cost-usd 0 --recorded-local \
  --json > recorded-result.json
```
<!-- decision020-clean-install-end -->

Place `LIVEPEER_GATEWAY_TOKEN` in `.env`. Both advertised entrypoints load the
nearest project `.env` without overriding explicit environment values and
without printing or persisting credential values. The current production
canary is:

```bash
python3.12 -m livepeer_roboflow run --workflow workflow.json \
  --input prompt='"Reply with OK."' \
  --input provider='"gateway_sdk"' \
  --provider gateway_sdk --max-price-wei 1000000000000000 \
  --timeout-seconds 5 --json
```

Packaging or evaluation harnesses may instead set:

- `LIVEPEER_ROBOFLOW_COMMAND`: installed console-script path
- `LIVEPEER_ROBOFLOW_PYTHON`: interpreter containing `livepeer_roboflow`
- `LIVEPEER_ROBOFLOW_ARTIFACT`: packaged product wheel to install
- `LIVEPEER_AGENT_MEDIA_HOME`: managed environment root
- `LIVEPEER_AGENT_MEDIA_OFFLINE=1`: require all wheel dependencies to exist in
  the wheel directory

Do not point any of these variables at a repository checkout. A plugin
evaluation must work from installed artifacts.

## Verify

Run:

```bash
<resolved-cli> version --json
<resolved-cli> capabilities --json
<resolved-cli> doctor --provider gateway_sdk --json
```

The gateway doctor is local-only by default. Add `--network-discovery` only
when one read-only SDK discovery request is intended. Doctor never selects a
runner, sends an application request, or starts payment. An unsupported
interpreter or unavailable SDK reports `externally_blocked` prominently even
when no gateway credential is configured.

If bootstrap fails with `cli_unavailable`, preserve the structured error. The
packaging artifact is incomplete unless either the Python package was installed
alongside the plugin or its wheel is bundled/discoverable through the contract
above.
