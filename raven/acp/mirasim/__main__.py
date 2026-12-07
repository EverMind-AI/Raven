"""``python -m raven.acp.mirasim --agent <id>``: serve one Mira agent over ACP on stdio."""

from raven.acp.mirasim.server import main

raise SystemExit(main())
