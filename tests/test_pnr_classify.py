"""Critical-path classification on real nextpnr-ecp5 cell names from spike runs."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spike"))
from pnr import classify  # noqa: E402

G = ["mgmt_unused", "cluster0", "cluster1", "cluster2", "cluster3", "sys"]
OFF = {}


def test_apb_read_path_without_leaf_register():
    assert classify("u_fabric.u_grp_cluster3.u_bridge.paddr_TRELLIS_FF_Q_26", "u_fabric.u_slice_cluster3.m_rdata_TRELLIS_FF_Q_6", OFF, G) == \
        ("apb.cluster3", "leaf_rdreg.cluster3")


def test_leaf_read_register_path_has_no_cut():
    c = {"leaf_rdreg.cluster0": 1}
    assert classify("u_fabric.u_grp_cluster0.u_bridge.paddr_TRELLIS_FF_Q", "u_fabric.u_grp_cluster0.rd_0_TRELLIS_FF_Q_5", c, G) == ("apb_leaf.cluster0", None)
    c = {"leaf_rdreg.cluster2": 1}
    assert classify("u_fabric.u_grp_cluster2.u_bridge.paddr_TRELLIS_FF_Q_17", "u_fabric.u_grp_cluster2.u_tile8.prdata_TRELLIS_FF_Q_6", c, G) == ("apb_leaf.cluster2", None)


def test_demux_ready_loop_through_passthrough_slice_names():
    assert classify("u_fabric.u_slice_cluster0.s_awaddr_TRELLIS_FF_Q_29", "s_bresp_TRELLIS_FF_Q_CE_LUT4_Z_D_LUT4_D_Z_LUT4_C_Z_TRELLIS_FF_CE", OFF, G) == \
        ("demux.ready_loop", "decode_reg")
    assert classify("u_fabric.u_slice_cluster0.s_awaddr_TRELLIS_FF_Q_29", "s_bresp_TRELLIS_FF_Q_CE", {"decode_reg": 1}, G) == ("demux.ready_loop", None)


def test_request_path_suggests_port_slice():
    assert classify("u_fabric.u_demux.g_dreg.ara_q_TRELLIS_FF_Q_3", "u_fabric.u_grp_cluster1.u_bridge.paddr_TRELLIS_FF_Q_2", OFF, G) == \
        ("req.cluster1", "port_slice.cluster1")
