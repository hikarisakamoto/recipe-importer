"""Allow ``python -m importer`` as an alternative to the ``recipe`` command."""

from importer.cli import main

raise SystemExit(main())
