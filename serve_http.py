"""Compatibility shim: the HTTP server now lives in the package as ``moodle_mcp.serve_http``.

``pip install`` gives you the ``moodle-mcp-http`` command (or ``python -m moodle_mcp.serve_http``,
``uvicorn moodle_mcp.serve_http:app``). This file keeps ``python serve_http.py`` and
``uvicorn serve_http:app`` working from a clone of the repository.
"""

import sys
from pathlib import Path

try:
    from moodle_mcp import serve_http as _impl
except ImportError:  # a clone without the package installed
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from moodle_mcp import serve_http as _impl

if __name__ == "__main__":
    _impl.main()
else:
    sys.modules[__name__] = _impl
