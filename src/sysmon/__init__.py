"""sysmon — system resource monitor built purely on /proc parsing."""

__version__ = "0.1.0"

from .collectors import Collector  # noqa: F401
from .api import create_app  # noqa: F401
