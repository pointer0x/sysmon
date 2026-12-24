"""Console entry point: run the API with uvicorn."""
from __future__ import annotations

import os

import uvicorn


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    reload = os.environ.get("SYSMON_RELOAD", "").lower() in ("1", "true", "yes")
    uvicorn.run("sysmon.api:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    main()
