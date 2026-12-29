"""Entry point for the public Windows executable."""

from desktop_agent.app import main

raise SystemExit(main(require_elevation=False))
