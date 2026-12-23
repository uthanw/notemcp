"""notemcp — standalone local MCP server for a Markdown notes corpus.

Independent of any site code: it only shares the content directory.
Fast paths: lazy inverted index (latin words + CJK bigrams) for search,
pre-lowered text + line offsets for grep.
"""

__version__ = "0.1.0"
