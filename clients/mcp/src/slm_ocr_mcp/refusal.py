"""A file the tool will not send."""


class RefusedError(Exception):
    """A file that is not sent. The message names the path as it was given, and
    nothing about what lies outside the workspace."""
