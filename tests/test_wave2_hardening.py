"""Wave 2: path-traversal hardening (emit.write_all, MCP compile), clean-machine lint results, tool lookup."""
import json
import os
from pathlib import Path

import pytest

from fabric_compiler import cli, mcp_server, soc, tools
from fabric_compiler.emit import safe_target, write_all

ROOT = Path(__file__).resolve().parents[1]
SOC4 = str(ROOT / "examples/soc4/soc4.fab.yaml")


# ---- 1. write_all never deletes outside the output folder ---------------------------------------------------
def test_write_all_ignores_manifest_entries_outside_out_dir(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    victim_rel = tmp_path / "outside.txt"              # reached by ../outside.txt
    victim_abs = tmp_path / "abs" / "outside.txt"      # reached by an absolute path
    victim_abs.parent.mkdir()
    victim_rel.write_text("keep me")
    victim_abs.write_text("keep me too")
    stale = out / "rtl" / "stale.sv"
    stale.parent.mkdir()
    stale.write_text("old output")
    (out / "manifest.json").write_text(json.dumps({"../outside.txt": "x", str(victim_abs): "x", "rtl/stale.sv": "x"}))
    written, _ = write_all({"rtl/new.sv": "module new; endmodule\n"}, out)
    assert victim_rel.read_text() == "keep me"
    assert victim_abs.read_text() == "keep me too"
    assert not stale.exists()                           # a legitimate stale file is still pruned
    assert (out / "rtl/new.sv").exists() and "rtl/new.sv" in written


def test_write_all_ignores_symlink_that_escapes(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (out / "link.txt").symlink_to(victim)
    (out / "manifest.json").write_text(json.dumps(["link.txt"]))
    write_all({"a.txt": "a"}, out)
    assert victim.read_text() == "keep me"


def test_write_all_survives_bad_manifest_and_rejects_bad_generated_paths(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "manifest.json").write_text("not json")
    write_all({"a.txt": "a"}, out)
    for bad in ("../escape.txt", "/tmp/escape.txt"):
        with pytest.raises(ValueError):
            write_all({bad: "x"}, out)
    assert not (tmp_path / "escape.txt").exists()


def test_safe_target_cases(tmp_path):
    root = tmp_path.resolve()
    assert safe_target(root, "a/b.txt") == root / "a/b.txt"
    for bad in ("../x", "a/../../x", "/etc/passwd", "", None, 5):
        assert safe_target(root, bad) is None


# ---- 2. MCP compile rejects path-traversal output paths -----------------------------------------------------
def test_mcp_compile_rejects_path_traversal(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_MCP_ROOT", str(tmp_path))
    for bad in (str(tmp_path / ".." / "evil"), "../../evil", "/etc/strata_evil", str(tmp_path.parent / "evil")):
        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool("fabric_compile", {"spec": SOC4, "out": bad})
    for key in ("dot", "mermaid", "out"):
        with pytest.raises(mcp_server.ToolError):
            mcp_server.call_tool("fabric_export_viewer", {"spec": SOC4, "out": str(tmp_path / "v.html"), key: "/etc/strata_evil"})
    assert not Path("/etc/strata_evil").exists()


def test_mcp_compile_allows_paths_inside_root(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_MCP_ROOT", str(tmp_path))
    payload, rc = mcp_server.call_tool("fabric_compile", {"spec": SOC4, "out": str(tmp_path / "ok"), "dry_run": True})
    assert rc == 0 and payload["ok"]


def test_mcp_jsonrpc_reports_error_for_traversal(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_MCP_ROOT", str(tmp_path))
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "fabric_compile", "arguments": {"spec": SOC4, "out": "../../evil"}}}
    r = mcp_server.handle(msg, {"initialized": True})
    text = r["result"]["content"][0]["text"]
    assert r["result"]["isError"] is True and ("outside" in text or "traversal" in text)


# ---- 3. lint without Verilator returns a well-formed result -------------------------------------------------
@pytest.fixture
def no_eda(monkeypatch):
    monkeypatch.setenv("FC_EDA_BIN", str(Path("/nonexistent-eda-folder")))
    monkeypatch.setenv("PATH", "")
    for v in ("FC_VERILATOR", "FC_IVERILOG", "FC_VVP", "FC_YOSYS", "FC_STA", "FC_OPENROAD"):
        monkeypatch.delenv(v, raising=False)


def test_lint_without_verilator_is_well_formed(no_eda, tmp_path):
    (tmp_path / "rtl").mkdir()
    for fn in (cli.lint, cli.soc_lint):
        r = fn(tmp_path, "top")
        assert isinstance(r, dict)
        assert r["count"] == 0 and r["ran"] is False and r["skipped"] is True and r["ok"] is False
        assert r["exit"] is None and "verilator" in r["reason"] and r["messages"]


def test_compile_with_lint_and_no_verilator_still_succeeds(no_eda, tmp_path, capsys):
    assert cli.main(["soc", "compile", SOC4, "-o", str(tmp_path / "o"), "--lint", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["lint"]["skipped"] and out["lint"]["count"] == 0


# ---- 4. tool lookup has no hard-coded location --------------------------------------------------------------
def test_tools_find_uses_env_then_folders_then_path(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    exe = fake / "fc_fake_tool"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("FC_EDA_BIN", "/nonexistent" + os.pathsep + str(fake))
    assert tools.find("fc_fake_tool") == str(exe)
    monkeypatch.setenv("FC_EDA_BIN", "/nonexistent")
    assert tools.find("fc_fake_tool") is None
    monkeypatch.setenv("FC_FC_FAKE_TOOL", str(exe))
    assert tools.find("fc_fake_tool") == str(exe)


def test_no_hard_coded_eda_paths_in_sources():
    bad = []
    needle = "/workspace" + "/eda"
    for p in list((ROOT / "fabric_compiler").rglob("*.py")) + list((ROOT / "tests").glob("*.py")):
        if needle in p.read_text():
            bad.append(str(p.relative_to(ROOT)))
    assert bad == []
