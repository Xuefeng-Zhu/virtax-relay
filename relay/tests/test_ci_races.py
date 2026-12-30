"""Exercise actual in-flight POSTs against independent controller and CI processes."""

from scripts.ci_races import run


def test_receiver_head_and_late_delivery_over_http():
    from scripts.verify_races import verify

    report = run()
    assert report["temporary_stores_removed"]
    assert verify(report)["consistent"]
