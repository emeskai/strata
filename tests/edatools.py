"""Test helpers: locate EDA tools and skip cleanly when a tool is missing.

Tool lookup is fabric_compiler.tools.find: FC_<TOOL>, then the FC_EDA_BIN folders, then PATH.
"""
import pytest

from fabric_compiler import cli


def eda(name):
    """Path of tool NAME. Skips the calling test when the tool is not installed."""
    p = cli._eda(name)
    if not p:
        pytest.skip(f"{name} not installed")
    return p


def need(*names):
    """Skip the calling test unless every named tool is installed."""
    for n in names:
        eda(n)


def soc_lint(outdir, top):
    """cli.soc_lint, but skips the calling test when Verilator is missing."""
    r = cli.soc_lint(outdir, top)
    if r.get("skipped"):
        pytest.skip(r["reason"])
    return r
