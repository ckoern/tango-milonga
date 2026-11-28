"""The PyTango backend's host breaker, which needs PyTango but no database."""

import pytest

pytest.importorskip("tango")


def test_an_open_breaker_reads_as_a_timeout_not_as_refused() -> None:
    """A host that keeps timing out is slow, not gone: what the breaker cuts
    short must not read as a stale export."""
    from milonga.core.backend.pytango_backend import BREAKER_THRESHOLD, _Breaker
    from milonga.core.errors import RequestTimeout

    breaker = _Breaker()
    for _ in range(BREAKER_THRESHOLD):
        breaker.record(RequestTimeout("slow"))
    with pytest.raises(RequestTimeout, match="stopped answering"):
        breaker.check("slow-host")
