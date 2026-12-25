"""sysmon — system resource monitor built purely on /proc parsing."""

from .version import __version__
from .collectors import Collector  # noqa: F401
from .api import create_app  # noqa: F401
