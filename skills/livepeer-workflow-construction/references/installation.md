# Installed CLI Lookup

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

For a wheel delivered outside the plugin, use Python 3.12 with `pip`. On PEP
668 hosts, the explicit `--break-system-packages` flag permits only the
user-scoped install shown here.

```bash
python3.12 -m pip --version
python3.12 -m pip install --user --break-system-packages --no-warn-script-location ./roboflow_livepeer_blocks-0.1.0-py3-none-any.whl
python3.12 -m pip check
python3.12 -m livepeer_roboflow blocks --json
python3.12 -m livepeer_roboflow build text-completion-single-block --output workflow.json --json
python3.12 -m livepeer_roboflow validate workflow.json --json
```

When a Livepeer provider run is requested, put credentials in the environment
or local `.env` consumed by the product; never echo those values.

```bash
python3.12 -m livepeer_roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider endpoint --timeout-seconds 5 --json
```

Packaging or evaluation harnesses may set:

- `LIVEPEER_ROBOFLOW_COMMAND`: installed console-script path
- `LIVEPEER_ROBOFLOW_PYTHON`: interpreter containing `livepeer_roboflow`
- `LIVEPEER_ROBOFLOW_ARTIFACT`: packaged product wheel to install
- `LIVEPEER_AGENT_MEDIA_HOME`: managed environment root
- `LIVEPEER_AGENT_MEDIA_OFFLINE=1`: require all wheel dependencies to exist in
  the wheel directory

Do not point these variables at a repository checkout for installed-product
evaluation.

## Verify

Run:

```bash
<resolved-cli> version --json
<resolved-cli> blocks --json
<resolved-cli> describe-block roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
```

If bootstrap fails with `cli_unavailable`, preserve the structured error. The
plugin bundle is incomplete unless either the Python package was installed
alongside the plugin or its wheel is bundled/discoverable through the lookup
contract above.
