from fabric_compiler.verify import compare


def test_stale_data_after_recovery_reports_second_address():
    vectors = [(2, 0x100, 0, 1, 2, 0), (0, 0x200, 0, 1, 0, 0xabc)]
    result = compare("TX 2 00000000\nTX 0 00000def\nDONE\n", vectors)
    assert result["address"] == "0x00000200"
    assert result["expected"] == ["0", "00000abc"]
    assert result["observed"] == ["0", "00000def"]


def test_missing_or_duplicate_completion_fails():
    vectors = [(0, 0, 0, 1, 0, 0)]
    row = "TX 0 00000000\n"
    assert compare("DONE\n", vectors)
    assert compare(row * 2 + "DONE\n", vectors)
    assert compare(row, vectors)
    assert not compare(row + "DONE\n", vectors)


def test_soc9_cli(tmp_path, capsys):
    import json
    import pytest
    from fabric_compiler import tools
    from fabric_compiler.cli import main
    from fabric_compiler.verify import PROFILE

    if not all(tools.find(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Icarus and vvp required")
    assert main(["verify", str(PROFILE), "--seed", "42", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["seed"] == 42 and result["transactions"] == 531
    assert result["coverage"]["inverted_batches"] == 64
    assert result["coverage"]["power_cut_inversions"] == 8
    assert result["coverage"]["read_stall_cycles"] > 0
    assert result["coverage"]["write_stall_cycles"] > 0


def test_packaged_profile_matches_example():
    from fabric_compiler.verify import HERE, PROFILE
    assert PROFILE.read_text() == (HERE.parent / "examples/soc9/soc9.fab.yaml").read_text()


def test_checker_detects_ignored_write_strobes(monkeypatch):
    import pytest
    from fabric_compiler import soc, tools
    from fabric_compiler.verify import PROFILE, verify

    if not all(tools.find(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Icarus and vvp required")
    original = soc.build

    def ignore_strobes(*args, **kwargs):
        built = original(*args, **kwargs)
        files = built["files"]
        key = "rtl/soc9_fabric.sv"
        assert files[key].count(".s_wstrb(cpu_wstrb)") == 1
        files[key] = files[key].replace(".s_wstrb(cpu_wstrb)", ".s_wstrb(4'hf)")
        return built

    monkeypatch.setattr(soc, "build", ignore_strobes)
    result = verify(PROFILE, 42)
    assert not result["ok"]
    assert (result["master"], result["operation"], result["address"]) == ("cpu", "read", "0x00200000")
    assert result["expected"][0] == result["observed"][0] == "0"
    assert result["expected"][1] != result["observed"][1]
