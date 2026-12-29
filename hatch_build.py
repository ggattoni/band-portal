"""Build the stylesheet whenever the package is built."""

import subprocess
import sys
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class StylesheetHook(BuildHookInterface):
    """Put a fresh stylesheet in source archives and wheels."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:  # noqa: ARG002
        """Run before each build."""
        if version == "editable":
            return  # A development install: `make css` builds it when needed.
        root = Path(self.root)
        tool = root / "tools/build_css.py"
        # A source archive has the finished stylesheet instead of the tool.
        if tool.exists():
            subprocess.run([sys.executable, tool], check=True)
        elif not (root / "src/band_portal/static/app.css").exists():
            raise FileNotFoundError("static/app.css is missing and can't be built")
