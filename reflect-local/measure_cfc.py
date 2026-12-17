"""Custom fact collector for Chaoxing-Full-Control."""
from __future__ import annotations

import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "zreflect"))

from facts import fact  # noqa: E402


def _count_mcp_tools() -> int:
    server_py = os.path.join(REPO, "src", "chaoxing_mcp", "server.py")
    with open(server_py, encoding="utf-8") as fh:
        text = fh.read()
    return len(re.findall(r"^@mcp\.tool\(", text, re.MULTILINE))


def _count_l2_components() -> int:
    lic_path = os.path.join(REPO, "licenses.json")
    with open(lic_path, encoding="utf-8") as fh:
        doc = json.load(fh)
    return len(doc.get("components") or {})


def measure():
    """Measure MCP tool count and L2 component count."""
    tools_cmd = (
        'python3 -c "import re; '
        "print(len(re.findall(r'^@mcp\\.tool\\(', open('src/chaoxing_mcp/server.py').read(), re.M)))\""
    )
    comps_cmd = (
        'python3 -c "import json; '
        "print(len(json.load(open('licenses.json'))['components']))\""
    )
    return {
        "mcp_tools": fact(_count_mcp_tools(), tools_cmd, "Registered read-only MCP tool count"),
        "l2_components": fact(
            _count_l2_components(), comps_cmd, "Static-Contract L2 declared components"
        ),
    }
