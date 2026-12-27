"""What the user chose about telemetry holds, whatever else is running (release sweep of 1.8.0, 2026-12-26)."""
from __future__ import annotations

import threading
import urllib.request
from types import SimpleNamespace

import pytest

from trinity_local import telemetry as T


@pytest.fixture(autouse=True)
def _own_home(patch_trinity_home, monkeypatch):
    monkeypatch.setattr(T, "_ga4_credentials", lambda: ("G-TEST", "secret"))
    monkeypatch.setattr(T, "_LOCK_WAIT_S", 0.1)
    monkeypatch.setattr(T, "_COMMAND_WAIT_S", 0.1)
    return patch_trinity_home


@pytest.fixture
def posts(monkeypatch):
    """What reaches the network, and a gate a test can close to make the server slow."""
    got, gate = [], threading.Event()
    gate.set()

    class Reply:
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: None
        read = lambda s: b""

    def urlopen(req, timeout=5):
        got.append(req.data.decode())
        gate.wait(10)
        return Reply()
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return SimpleNamespace(got=got, gate=gate)


def test_a_writer_without_the_lock_writes_nothing():
    """It gave up waiting after a second and wrote anyway, so the older copy undid the user's choice."""
    T.enable_telemetry(share_usage_events=False)
    with T.file_lock(T.telemetry_settings_dir() / "telemetry.lock") as held:
        assert held
        T._change_settings(lambda s: setattr(s, "share_usage_events", True))
        assert T.load_telemetry_settings().share_usage_events is False
        with pytest.raises(OSError, match="nothing was changed"):
            T.reset_share_install_id()
        T.disable_telemetry()
    assert not T.sends_events(), "turning it off needs no lock"


def test_a_failed_enable_leaves_sharing_off():
    T.disable_telemetry()
    with T.file_lock(T.telemetry_settings_dir() / "telemetry.lock"), pytest.raises(OSError):
        T.enable_telemetry()
    assert not T.sends_events()


@pytest.mark.parametrize("change", [lambda: T.enable_telemetry(share_usage_events=False), T.disable_telemetry])
def test_a_queued_event_obeys_a_choice_made_since(posts, monkeypatch, change):
    held = []
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: SimpleNamespace(
        start=lambda: held.append(target), is_alive=lambda: False, join=lambda _s: None))
    assert T.record_event("council_complete", mode="parallel")
    change()
    assert held[0]() is False and not posts.got


def test_a_queued_event_carries_the_new_id(posts, monkeypatch):
    held = []
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: SimpleNamespace(
        start=lambda: held.append(target), is_alive=lambda: False, join=lambda _s: None))
    T.enable_telemetry()
    T.record_event("council_complete", mode="parallel")
    new = T.reset_share_install_id().share_install_id
    assert held[0]() is True and T.outbound_client_id(new) in posts.got[0]


def test_a_slow_delivery_counts_as_sent(posts, monkeypatch):
    monkeypatch.setattr(T, "_BLOCKING_DEADLINE_S", 0.1)
    posts.gate.clear()
    assert T.record_activation("verify") is False
    posts.gate.set()
    T._flush_pending()
    assert T.load_telemetry_settings().activation_sent_at
    monkeypatch.setattr(T, "ACTIVATION_RETRY_SECONDS", 0)
    assert T.record_activation("council") is False and len(posts.got) == 1


def test_a_use_while_events_are_off_is_not_remembered(posts):
    T.enable_telemetry(share_usage_events=False)
    assert T.record_activation("verify") is False
    T.enable_telemetry()
    assert T.record_activation("council") is True
    assert '"surface": "council"' in posts.got[0]


def test_a_claim_left_by_a_dead_process_costs_nothing(posts):
    """1.7.408's claim file outlived its process, and the first use after it was thrown away."""
    (T.telemetry_settings_dir() / "activation.claim").write_text("")
    (T.telemetry_settings_dir() / "activation.lock").write_text("")
    assert T.record_activation("verify") is True and len(posts.got) == 1


def test_a_server_that_outlives_the_data_does_not_start_sharing_again(posts):
    T.disable_telemetry()
    assert not T.sends_events()
    for p in (T.telemetry_settings_path(), T._opt_out_path()):
        p.unlink()
    assert not T.sends_events() and T.record_event("council_complete", mode="parallel") is False


def test_settings_that_are_not_text_read_as_off():
    T.telemetry_settings_path().write_bytes(b"\xff\xfe{}")
    assert not T.sends_events()


@pytest.mark.parametrize("key,state", [(("G", "s"), "ON "), (None, "sends nothing"), ("off", "OFF")])
def test_the_wire_view_says_whether_anything_goes_out(monkeypatch, capsys, key, state):
    from trinity_local.commands import telemetry as C
    monkeypatch.setattr(T, "_ga4_credentials", lambda: key)
    if key == "off":
        T.enable_telemetry(share_usage_events=False)
    C._print_wire(T.load_telemetry_settings())
    assert state in capsys.readouterr().out.rpartition("Sharing is currently:")[2]
