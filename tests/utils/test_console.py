from __future__ import annotations

import pytest

from devservices.utils.console import Status


def test_status_propagates_keyboard_interrupt() -> None:
    with pytest.raises(KeyboardInterrupt):
        with Status():
            raise KeyboardInterrupt
