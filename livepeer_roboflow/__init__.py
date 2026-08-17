"""Livepeer + Roboflow centric block architecture — the platform package.

This package provides the Livepeer "Session Runtime Plane" and "Capability Compute Plane"
that supervise Roboflow workflow graphs for live media sessions:

- ``livepeer_roboflow.schemas``       typed descriptor/event/artifact/search/pack contracts
- ``livepeer_roboflow.capabilities``  capability discovery + binding (``runners.toml``)
- ``livepeer_roboflow.session_runtime`` session lifecycle, timebase, events, artifacts, search, budget
- ``livepeer_roboflow.packs``         workflow-pack loading
- ``livepeer_roboflow.templates``     graph templates + eject
- ``livepeer_roboflow.cli``           the ``livepeer-roboflow`` CLI (validate/doctor/run/eject/list)

Product contract: ``input + workflow + session = events + artifacts + search``.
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
SESSION_RUNTIME_VERSION = "0.1.0"

__all__ = ["__version__", "SESSION_RUNTIME_VERSION"]
