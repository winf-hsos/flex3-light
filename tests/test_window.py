"""The window's own local port (2026-12-15)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_the_window_takes_its_own_port_and_moves_on_when_it_is_taken():
    import socket
    import recorder
    port = recorder.ui_port()
    assert port >= recorder.UI_PORT
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", port))
        assert recorder.ui_port(first=port) != port
