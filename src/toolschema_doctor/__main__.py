"""Enable ``python -m toolschema_doctor``."""

import sys

from toolschema_doctor.cli import main

if __name__ == "__main__":
    sys.exit(main())
