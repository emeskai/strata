"""Locate external EDA tools (Verilator, Icarus Verilog, Yosys, OpenSTA, OpenROAD).

Search order for tool NAME:
  1. the environment variable FC_<NAME> (for example FC_YOSYS), when it names an existing file;
  2. each folder in FC_EDA_BIN (several folders are separated by os.pathsep);
  3. the PATH (shutil.which).
Nothing is hard-coded. A missing tool gives None, so callers can skip or report cleanly.
"""
import os
import shutil
from pathlib import Path


def find(name):
    """Return the absolute path of tool NAME, or None when it is not installed."""
    env = os.environ.get("FC_" + name.upper().replace("-", "_"))
    if env and Path(env).is_file():
        return str(Path(env))
    for d in os.environ.get("FC_EDA_BIN", "").split(os.pathsep):
        if d and Path(d, name).is_file():
            return str(Path(d, name))
    return shutil.which(name)


def env_path(var):
    """Return Path(os.environ[var]) when the variable is set and the path exists, else None."""
    v = os.environ.get(var)
    return Path(v) if v and Path(v).exists() else None
