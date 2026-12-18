from unittest.mock import patch

from verify_dr_time_three_chains import (
    T4_TX_A,
    T4_TX_B,
    all_reports_verified,
    lineage_marker_status,
    verify_testnet4,
)


LINEAGE = [
    {"height": 25344},
    {"height": 25351},
    {"height": 43750},
]


def test_present_markers_are_only_a_partial_result():
    markers = [{"height": height} for height in (25344, 25351, 43750)]

    status, found = lineage_marker_status(markers, LINEAGE)

    assert status == "partial"
    assert found == [True, True, True]


def test_missing_marker_does_not_pass_lineage_check():
    markers = [{"height": height} for height in (25344, 43750)]

    status, found = lineage_marker_status(markers, LINEAGE)

    assert status == "fail"
    assert found == [True, False, True]


def test_testnet_marker_does_not_claim_transaction_inclusion():
    markers = [{
        "kind": "drtime-3chains",
        "height": 43924,
        "text": f"T4 {T4_TX_A[:8]} {T4_TX_B[:8]}",
    }]
    with patch(
        "excalibur_wallet.checkpoints.scan_attestations",
        return_value={"markers": markers},
    ):
        report = verify_testnet4()

    assert report["status"] == "partial"
    assert all(report["results"])
    assert report["unverified"]
    assert not all_reports_verified({"testnet4": report})


def test_missing_testnet_marker_fails_local_marker_check():
    with patch(
        "excalibur_wallet.checkpoints.scan_attestations",
        return_value={"markers": []},
    ):
        report = verify_testnet4()

    assert report["status"] == "fail"
    assert report["results"][-1] is False


def test_overall_verdict_rejects_partial_sections():
    assert not all_reports_verified({
        "lineage": {"status": "partial", "results": [True]},
    })
    assert all_reports_verified({
        "signature": {"status": "ok", "results": [True]},
    })
