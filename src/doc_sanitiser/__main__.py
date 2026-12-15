"""`python -m doc_sanitiser <file>` — same as the `doc-sanitiser` command."""

import sys

from doc_sanitiser.engine import main

sys.exit(main())
