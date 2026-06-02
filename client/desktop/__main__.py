"""Module entry point for launching the desktop GUI."""

from __future__ import annotations

from client.desktop.main import main


if __name__ == "__main__":  # pragma: no cover - exercised by packaged app/manual launch
    raise SystemExit(main())
