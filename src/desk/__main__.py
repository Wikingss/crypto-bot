"""`python -m desk`: how the scheduler starts the supervisor, and the supervisor its processes."""

import sys

from desk.cli import main

# the lab starts helper processes, and on Windows each of them reads this file again
if __name__ == "__main__":
    sys.exit(main())
