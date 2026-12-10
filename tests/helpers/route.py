"""Delivery routes for in-process playbook tests (v0.4): `load_config()` and `main()` ask `aipb.delivery` for the
playbook's channels. Use `use_route("ntfy")` in setUpModule/setUp and `.stop()` in the matching tear-down, or as a
context manager. `no_route()` simulates a playbook whose delivery step was never done."""
import os
import sys
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "core", "lib"))

from aipb import delivery  # noqa: E402
from aipb.util import AipbError  # noqa: E402


def use_route(*channels, mode="on"):
    ch = delivery.Channels(channels if mode == "on" else [])
    ch.mode = mode
    return mock.patch.object(delivery, "channels_for", side_effect=lambda pid, L=None: ch)


def no_route():
    def boom(pid, L=None):
        raise AipbError(f"{pid} has no delivery route yet.", "Run the delivery step: `aipb delivery route set ...`.")
    return mock.patch.object(delivery, "channels_for", side_effect=boom)
