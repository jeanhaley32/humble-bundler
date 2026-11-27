"""Exceptions, and a way to describe any exception without leaking secrets.

Every HumbleError carries a message written by this package that never
contains the cookie, so it can be shown to a user or a model as it is.
Anything else (an OSError, a ValueError from http.client that quotes the
header it choked on...) must only ever be described by `safe_error`.
"""

import requests


class HumbleError(Exception):
    """An error whose message is written here and is safe to show."""


class AuthenticationError(HumbleError):
    """The cookies are missing, malformed, or the session is not logged in"""


class SignedUrlError(HumbleError):
    """The signed url server action failed or returned something unexpected"""


class ConfigError(HumbleError):
    """The configuration is unusable (bad file, wrong type, missing value)"""


class BundleNotFoundError(HumbleError, ValueError):
    """The bundle page has no library item"""


class PathEscapeError(HumbleError, ValueError):
    """A path would land outside the library folder, or goes through a symlink"""


def safe_error(error):
    """A description of `error` that cannot contain the cookie: the message of
    a HumbleError, otherwise only the kind of error (and the HTTP status)."""
    if isinstance(error, HumbleError):
        return str(error)
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return "Humble answered HTTP {}".format(error.response.status_code)
    if isinstance(error, requests.RequestException):
        return "Request to Humble failed ({})".format(type(error).__name__)
    return "Unexpected error ({})".format(type(error).__name__)
