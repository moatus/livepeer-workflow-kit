"""``python -m livepeer_roboflow`` entrypoint -> CLI."""

from __future__ import annotations

import sys

# The entrypoint loads project-local dotenv configuration before importing the
# provider-aware CLI module. Explicit process environment values always win.
from .entrypoint import main

if __name__ == "__main__":
    sys.exit(main())
