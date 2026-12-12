"""Shared pytest setup."""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

# The MCP server writes only below FC_MCP_ROOT. Tests write to the repository and to pytest temp folders.
os.environ.setdefault("FC_MCP_ROOT", os.pathsep.join([str(Path(__file__).resolve().parents[1]), str(Path(tempfile.gettempdir()).resolve())]))

# Without systemrdl-compiler, every test that imports SystemRDL (directly, or through the soc4_rdl and soc64 examples) skips.
# The patch is global (not a fixture) so that module-scoped fixtures skip their tests too.
if importlib.util.find_spec("systemrdl") is None:
    from fabric_compiler import rdl

    def _skip_import_rdl(*_a, **_k):
        pytest.skip("systemrdl-compiler is not installed")

    rdl.import_rdl = _skip_import_rdl

# bin/fabric runs the same Python as the test run, so tests also work in a fresh clone with no .venv folder.
os.environ.setdefault("FC_PYTHON", sys.executable)
