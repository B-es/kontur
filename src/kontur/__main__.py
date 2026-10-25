"""Allow ``python -m kontur`` to run the CLI."""

from .cli import main

raise SystemExit(main())
