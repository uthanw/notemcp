"""Configuration, resolved from NOTEMCP_* environment variables.

- NOTEMCP_CONTENT_DIR      notes corpus directory (default: auto-detect a `content/`
                           with .md files by walking up from this package)
- NOTEMCP_MAX_READ_LINES   read_note per-call hard cap (default 500)
- NOTEMCP_DEFAULT_READ_LINES  read_note default window when end_line omitted (default 150)
- NOTEMCP_MAX_GREP_MATCHES    grep hard cap (default 100)
- NOTEMCP_DEFAULT_GREP_MATCHES grep shown matches by default (default 20)
- NOTEMCP_DEFAULT_CONTEXT_LINES grep context lines (default 1)
- NOTEMCP_DEFAULT_SEARCH_LIMIT / NOTEMCP_MAX_SEARCH_LIMIT / NOTEMCP_MAX_RECENT
- NOTEMCP_DEFAULT_RECENT   recent_notes default count (default 10)
- NOTEMCP_REFRESH_SECS     min seconds between corpus change checks (default 30)
"""

from __future__ import annotations

import os
from pathlib import Path

_ENV_PREFIX = "NOTEMCP_"


def _env(name: str, default: str) -> str:
    return os.environ.get(_ENV_PREFIX + name, default)


def _looks_like_content(c: Path) -> bool:
    """A content dir: contains .md files either at the top or one level down."""
    if not c.is_dir():
        return False
    return any(c.glob("*.md")) or any(c.glob("*/*.md"))


def _find_content_dir() -> Path:
    """Walk upward from this package looking for a content dir full of .md notes.

    Deliberately does NOT look for any particular site script — notemcp is
    independent and only needs the notes themselves.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        c = parent / "content"
        if _looks_like_content(c):
            return c
    cwd = Path.cwd().resolve()
    for parent in [cwd, *cwd.parents]:
        c = parent / "content"
        if _looks_like_content(c):
            return c
    return cwd / "content"


class Settings:
    def __init__(self) -> None:
        content_env = _env("CONTENT_DIR", "")
        self.content_dir: Path = (
            Path(content_env).expanduser().resolve() if content_env else _find_content_dir()
        )
        self.max_read_lines: int = int(_env("MAX_READ_LINES", "500"))
        self.default_read_lines: int = int(_env("DEFAULT_READ_LINES", "150"))
        self.max_grep_matches: int = int(_env("MAX_GREP_MATCHES", "100"))
        self.default_grep_matches: int = int(_env("DEFAULT_GREP_MATCHES", "20"))
        self.default_context_lines: int = int(_env("DEFAULT_CONTEXT_LINES", "1"))
        self.default_search_limit: int = int(_env("DEFAULT_SEARCH_LIMIT", "12"))
        self.max_search_limit: int = int(_env("MAX_SEARCH_LIMIT", "50"))
        self.max_recent: int = int(_env("MAX_RECENT", "50"))
        self.default_recent: int = int(_env("DEFAULT_RECENT", "10"))
        self.refresh_secs: float = float(_env("REFRESH_SECS", "30"))


settings = Settings()
