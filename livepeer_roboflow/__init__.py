"""Livepeer + Roboflow workflow capability package.

This package provides Livepeer capability bindings for stock Roboflow workflow
graphs:

- ``livepeer_roboflow.schemas``       typed descriptor/event/artifact/search/pack contracts
- ``livepeer_roboflow.capabilities``  capability discovery + provider binding
- ``livepeer_roboflow.runtime``       shared Livepeer runtime and provider clients
- ``livepeer_roboflow.workflow_executor`` stock Roboflow execution boundary
- ``livepeer_roboflow.workflow_pipeline`` stock Roboflow video pipeline boundary
- ``livepeer_roboflow.packs``         workflow-pack loading
- ``livepeer_roboflow.goldens``       portable example workflow catalog
- ``livepeer_roboflow.cli``           the ``livepeer-roboflow`` CLI

Product contract: finite workflows use stock ``ExecutionEngine`` and video
streams use stock ``InferencePipeline``. Livepeer is injected only for graphs
containing Livepeer blocks.
"""

from __future__ import annotations

# Python imports the package before either ``python -m livepeer_roboflow`` or
# the generated ``livepeer-roboflow = livepeer_roboflow.cli:main`` console
# entrypoint can import their target module.  Keep this shared boundary
# deliberately lightweight and establish stock Workflow settings here, before
# CLI/capability/finite-workflow imports can reach stock Inference.
from .inference_environment import configure_workflow_only_inference as _bootstrap

_bootstrap()
del _bootstrap

__version__ = "0.1.0"

__all__ = ["__version__"]
