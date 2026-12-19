"""Start an isolated Richman stdio MCP with a disposable synthetic archive."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .start_local import seed_sample


def main() -> None:
    with TemporaryDirectory(prefix="richman-mcp-demo-") as temp:
        for key in list(os.environ):
            if key.startswith(("RICHMAN_", "OPENAI_")):
                del os.environ[key]
        os.environ.update(
            RICHMAN_DATA_MODE="demo", RICHMAN_POLYMARKET_MODE="demo", RICHMAN_RESEARCH_AUTO="0",
            RICHMAN_RESEARCH_DB=str(Path(temp) / "research.sqlite3"),
        )
        seed_sample(Path(temp))
        # This process can only read the fresh fixture, never the user's archive.
        os.environ["RICHMAN_MCP_LOCAL_DATA"] = "1"
        from backend.research_mcp import server
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
