"""Empty, for servers that are still running 1.7.408.

An update replaces the files under a running MCP server. The old server's code imports these names on its first tool
call, outside the part that turns a missing module into "reconnect", so every call failed with a bare import error.
With them it goes on, and says that its code has changed. To be removed when 1.7 servers are gone (see retired_names.py).
"""
_active = None


def set_active_session(*_: object) -> None:
    pass


def clear_active_session(*_: object) -> None:
    pass
