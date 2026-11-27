"""An MCP server (stdio) that lets a model browse and download your Humble
Bundle library.

Install with `pip install humble-bundler[mcp]` and run `humble-bundler-mcp`.
The session cookie is read from the environment or the config file, exactly as
for the CLI (see `config.py`). It is never a tool argument and is never put in
a tool result. Files are only ever written under the configured library
folder; bundle keys and item ids that are not plain identifiers are refused.

Downloads are synchronous. Each call stops after `max_files` downloads or
`time_budget` seconds (checked between files and bundles, so one very large
file can overrun it) and says so in its result. A real (not dry) sync_library
then remembers the key of the bundle it stopped at, for as long as the server
runs, and the next call carries on from there; a dry run, or a call after a
restart, is given `start_at` (the `next_start_at` of the result) to do the
same. Files already downloaded are never fetched twice.

Nothing that is not written here is ever shown to the model: an error is a
message of this package or only the name of the kind of error.
"""

import os
import re
import sys
import time
import asyncio
import logging
import functools
import threading

from . import config
from .client import HumbleClient, parse_cookie_string
from .download_library import DownloadLibrary, PRESENT
from .errors import AuthenticationError, safe_error

logger = logging.getLogger(__name__)

ENV_MAX_FILES = "HUMBLE_BUNDLER_MCP_MAX_FILES"
ENV_TIME_BUDGET = "HUMBLE_BUNDLER_MCP_TIME_BUDGET"
DEFAULT_MAX_FILES = 10
# Some MCP clients give up on a tool call after about a minute
DEFAULT_TIME_BUDGET = 45.0
# How long the library listing and bundle pages are reused (seconds)
DEFAULT_CACHE_TTL = 300.0
MAX_LISTED_BUNDLES = 200
MAX_LISTED_FILES = 50
MAX_SEARCH_HITS = 50
# Filtering the library by platform reads one page per bundle; refuse to do it
# for more bundles than this in one call
MAX_PLATFORM_READS = 25

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}")
_WORD = re.compile(r"[A-Za-z0-9]{1,20}")

INSTRUCTIONS = (
    "Browse and download the user's own Humble Bundle library. Start with "
    "login_status. Find bundles with list_bundles or search_items, look at "
    "one with get_bundle (it lists item ids and file formats), then fetch "
    "files with download_item or download_bundle. sync_library downloads "
    "everything and defaults to a dry run: show the user what it plans "
    "before running it for real. Every request to Humble is rate limited, "
    "so whole-library operations take a while; results say when they "
    "stopped early and how to continue."
)


# The SDK shows the model the text of its own ToolError and hides everything
# else, so ours derives from it when the SDK is installed.
try:
    from mcp.server.mcpserver.exceptions import ToolError as _SdkToolError
except ImportError:
    try:
        from mcp.server.fastmcp.exceptions import ToolError as _SdkToolError
    except ImportError:
        _SdkToolError = Exception


class ToolError(_SdkToolError):
    """A problem to report to the model. The message is safe to show."""


def _identifier(value, what):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ToolError(
            "{} must be a plain identifier (letters, digits, '-', '_'), "
            "as shown by list_bundles/get_bundle".format(what)
        )
    return value


def _words(values, what):
    """Validate a list of file extensions / platform names."""
    if values is None:
        return None
    if isinstance(values, str):
        values = [values]
    for value in values:
        if not isinstance(value, str) or not _WORD.fullmatch(value):
            raise ToolError("{} must be short names like 'epub'".format(what))
    return [v.lower() for v in values]


def _file_view(file):
    return {
        "name": file.name,
        "format": file.format,
        "platform": file.platform,
        "size": file.size,
    }


def _bundle_view(bundle):
    return {
        "key": bundle.key,
        "title": bundle.title,
        "items": [
            {
                "id": item.id,
                "title": item.title,
                "files": [_file_view(f) for f in item.files],
            }
            for item in bundle.items
        ],
    }


class HumbleTools:
    """The tool implementations, kept apart from the MCP plumbing so they can
    be called (and tested) directly. `client_factory(settings)` and
    `downloader_factory(settings, **options)` can be replaced for tests."""

    def __init__(
        self,
        settings,
        max_files=DEFAULT_MAX_FILES,
        time_budget=DEFAULT_TIME_BUDGET,
        client_factory=None,
        downloader_factory=None,
        cache_ttl=DEFAULT_CACHE_TTL,
    ):
        self.settings = settings
        self.max_files = max_files
        self.time_budget = time_budget
        self.cache_ttl = cache_ttl
        self._client_factory = client_factory or self._default_client
        self._downloader_factory = downloader_factory or self._default_downloader
        self._secrets = set()
        self._remember_secrets(settings.cookie)
        self._cache_lock = threading.Lock()
        self._index = {}  # bundle key -> (when, Bundle with items)
        self._library = None  # (when, [Bundle])
        # Only one download at a time: they share the library folder and its
        # cache file, and the tools run in worker threads
        self._download_lock = threading.Lock()
        self._resume = None  # (filters, bundle key) of an unfinished sync

    ###
    # Plumbing
    ###
    def _remember_secrets(self, cookie_string):
        if not cookie_string:
            return
        self._secrets.add(cookie_string.strip())
        try:
            for _, value in parse_cookie_string(cookie_string):
                self._secrets.add(value)
        except AuthenticationError:
            pass

    def _remember_client(self, client):
        for cookie in getattr(getattr(client, "session", None), "cookies", []):
            if cookie.value:
                self._secrets.add(cookie.value)
        if self.settings.cookie_file and os.path.isfile(self.settings.cookie_file):
            try:
                with open(self.settings.cookie_file) as f:
                    self._remember_secrets(f.read())
            except (OSError, UnicodeDecodeError):
                pass

    def scrub(self, text):
        """Remove anything that looks like the cookie from a message."""
        text = str(text)
        for secret in sorted(self._secrets, key=len, reverse=True):
            if len(secret) >= 4:
                text = text.replace(secret, "[redacted]")
        return text

    def _default_client(self, settings):
        return HumbleClient(
            cookie=settings.cookie,
            cookie_file=settings.cookie_file,
            delay=settings.delay,
        )

    def _default_downloader(self, settings, **options):
        return DownloadLibrary(
            settings.library_path,
            cookie_path=settings.cookie_file,
            cookie_auth=settings.cookie,
            delay=settings.delay,
            **options,
        )

    def _client(self):
        try:
            self.settings.require_cookie()
            client = self._client_factory(self.settings)
        except (config.ConfigError, AuthenticationError) as e:
            raise ToolError(self.scrub(e))
        self._remember_client(client)
        return client

    def _run(self, call):
        """Run call(). Whatever goes wrong, the model gets a ToolError with
        a message that is safe to show: our own wording, or just the kind of
        error. Raw exception text can quote the request, cookie included."""
        try:
            return call()
        except ToolError:
            raise
        except Exception as e:
            message = safe_error(e)
            logger.error("Tool failed: %s", message)
            raise ToolError(self.scrub(message))

    def _fresh(self, when):
        return self.cache_ttl > 0 and time.monotonic() - when < self.cache_ttl

    def _library_bundles(self, client, refresh=False):
        with self._cache_lock:
            if refresh:
                self._library, self._index = None, {}
            cached = self._library
        if cached is not None and self._fresh(cached[0]):
            return cached[1]
        bundles = client.library()
        with self._cache_lock:
            self._library = (time.monotonic(), bundles)
        return bundles

    def _cached_bundle(self, key):
        with self._cache_lock:
            cached = self._index.get(key)
        if cached is not None and self._fresh(cached[0]):
            return cached[1]
        return None

    ###
    # Reading
    ###
    def login_status(self):
        """Whether Humble accepts the configured session cookie."""

        def call():
            self.settings.require_cookie()
            state = self._client().login_state()
            return {
                "logged_in": state,
                "library_configured": bool(self.settings.library_path),
                "note": {
                    True: "Session is logged in.",
                    False: "Not logged in: the cookie is wrong or expired. "
                    "The user must copy a fresh ory_session cookie.",
                    None: "Humble did not say whether the session is logged in.",
                }[state],
            }

        return self._run(call)

    def list_bundles(
        self,
        query: str | None = None,
        platform: str | None = None,
        refresh: bool = False,
    ):
        """The bundles in the library, optionally filtered."""

        def call():
            client = self._client()
            bundles = self._library_bundles(client, refresh)
            total = len(bundles)
            if query:
                needle = query.lower()
                bundles = [b for b in bundles if needle in b.title.lower()]
            wanted_platforms = _words(platform, "platform")
            if wanted_platforms:
                if len(bundles) > MAX_PLATFORM_READS:
                    raise ToolError(
                        "Filtering by platform reads every matching bundle's page "
                        "({} of them). Narrow it down with `query` first (limit "
                        "{}).".format(len(bundles), MAX_PLATFORM_READS)
                    )
                bundles = [
                    b
                    for b in bundles
                    if self._platforms_of(client, b.key) & set(wanted_platforms)
                ]
            shown = bundles[:MAX_LISTED_BUNDLES]
            result = {
                "count": len(bundles),
                "library_size": total,
                "bundles": [{"key": b.key, "title": b.title} for b in shown],
            }
            if len(shown) < len(bundles):
                result["truncated"] = True
            return result

        return self._run(call)

    def _bundle(self, client, key, refresh=False):
        bundle = None if refresh else self._cached_bundle(key)
        if bundle is None:
            bundle = client.bundle(key)
            with self._cache_lock:
                self._index[key] = (time.monotonic(), bundle)
        return bundle

    def _platforms_of(self, client, key):
        return {
            f.platform.lower() for i in self._bundle(client, key).items for f in i.files
        }

    def get_bundle(self, key: str, refresh: bool = False):
        """One bundle with its items and files."""

        def call():
            _identifier(key, "key")
            return _bundle_view(self._bundle(self._client(), key, refresh))

        return self._run(call)

    def search_items(self, query: str, format: str | None = None):
        """Search item titles and file names across the library."""

        def call():
            if not isinstance(query, str) or not query.strip():
                raise ToolError("query must not be empty")
            formats = _words(format, "format")
            client = self._client()
            bundles = self._library_bundles(client)
            needle = query.lower()
            deadline = time.monotonic() + self.time_budget
            searched = 0
            hits = []
            for bundle in bundles:
                if (
                    self._cached_bundle(bundle.key) is None
                    and time.monotonic() >= deadline
                ):
                    break
                full = self._bundle(client, bundle.key)
                searched += 1
                title_match = needle in full.title.lower()
                for item in full.items:
                    files = [
                        f for f in item.files if not formats or f.format in formats
                    ]
                    matches = (
                        title_match
                        or needle in item.title.lower()
                        or any(needle in f.name.lower() for f in files)
                    )
                    if files and matches:
                        hits.append(
                            {
                                "bundle_key": full.key,
                                "bundle_title": full.title,
                                "item_id": item.id,
                                "item_title": item.title,
                                "files": [_file_view(f) for f in files],
                            }
                        )
            result = {
                "count": len(hits),
                "bundles_searched": searched,
                "bundles_total": len(bundles),
                "complete": searched == len(bundles),
                "items": hits[:MAX_SEARCH_HITS],
            }
            if len(hits) > MAX_SEARCH_HITS:
                result["truncated"] = True
            if not result["complete"]:
                result["note"] = (
                    "Stopped after the time budget; the bundles read so far are "
                    "kept, call again to search the rest."
                )
            return result

        return self._run(call)

    ###
    # Downloading
    ###
    def _download(self, dry_run=False, **options):
        self.settings.require_cookie()
        self.settings.require_library()
        options.setdefault("ext_include", self.settings.formats)
        options.setdefault("platform_include", self.settings.platforms)
        if not self._download_lock.acquire(blocking=False):
            raise ToolError(
                "Another download is still running. Wait for it to finish, "
                "then call again."
            )
        try:
            downloader = self._downloader_factory(
                self.settings,
                dry_run=dry_run,
                max_files=self.max_files,
                time_budget=self.time_budget,
                **options,
            )
            self._remember_client(downloader)
            return self._summary(downloader.start(), dry_run)
        finally:
            self._download_lock.release()

    def _summary(self, report, dry_run):
        listed = [f for f in report.files if f.status != PRESENT]
        result = {
            "dry_run": dry_run,
            "bundles_checked": report.bundles_checked,
            "counts": report.counts(),
            "files": [self._file_entry(f) for f in listed[:MAX_LISTED_FILES]],
            "paths_are_relative_to": "the configured library folder",
        }
        if len(listed) > MAX_LISTED_FILES:
            result["files_omitted"] = len(listed) - MAX_LISTED_FILES
        if report.warnings:
            result["warnings"] = [self.scrub(w) for w in report.warnings]
        if report.errors:
            result["errors"] = [self.scrub(e) for e in report.errors]
        if report.truncated:
            result["truncated"] = report.truncated
            result["note"] = (
                "Stopped early ({}). Call again to continue; files already "
                "downloaded are not fetched again.".format(report.truncated)
            )
            if report.next_start_at is not None:
                result["next_start_at"] = report.next_start_at
                result["next_start_key"] = report.next_start_key
        if report.started_at:
            result["started_at"] = report.started_at
        if not report.files and not report.errors and "note" not in result:
            result["note"] = "No matching files. Check the key, item id and filters."
        return result

    def _file_entry(self, f):
        entry = {"path": f.file, "status": f.status}
        if f.size is not None:
            entry["size"] = f.size
        if f.update:
            entry["update"] = True
        return entry

    def download_item(
        self, bundle_key: str, item_id: str, formats: list[str] | None = None
    ):
        """Download one item of a bundle into the library folder."""

        def call():
            _identifier(bundle_key, "bundle_key")
            _identifier(item_id, "item_id")
            options = {"purchase_keys": [bundle_key], "item_ids": [item_id]}
            if formats is not None:
                options["ext_include"] = _words(formats, "formats")
            return self._download(**options)

        return self._run(call)

    def download_bundle(
        self,
        key: str,
        formats: list[str] | None = None,
        platforms: list[str] | None = None,
    ):
        """Download every wanted file of one bundle."""

        def call():
            _identifier(key, "key")
            options = {"purchase_keys": [key]}
            if formats is not None:
                options["ext_include"] = _words(formats, "formats")
            if platforms is not None:
                options["platform_include"] = _words(platforms, "platforms")
            return self._download(**options)

        return self._run(call)

    def sync_library(
        self,
        formats: list[str] | None = None,
        platforms: list[str] | None = None,
        dry_run: bool = True,
        start_at: int = 0,
        restart: bool = False,
    ):
        """Download the whole library; a dry run by default."""

        def call():
            if not isinstance(start_at, int) or start_at < 0:
                raise ToolError("start_at must be a non-negative integer")
            options = {}
            if formats is not None:
                options["ext_include"] = _words(formats, "formats")
            if platforms is not None:
                options["platform_include"] = _words(platforms, "platforms")
            filters = (
                tuple(sorted(options.get("ext_include", self.settings.formats) or ())),
                tuple(
                    sorted(
                        options.get("platform_include", self.settings.platforms) or ()
                    )
                ),
            )
            # A real run carries on where the last one stopped (same filters),
            # by bundle key, so purchases made meanwhile do not move it
            if not dry_run and not start_at and not restart:
                if self._resume and self._resume[0] == filters:
                    options["start_key"] = self._resume[1]
            result = self._download(dry_run=bool(dry_run), start_at=start_at, **options)
            if not dry_run:
                key = result.get("next_start_key")
                self._resume = None if key is None else (filters, key)
            return result

        return self._run(call)


TOOL_DESCRIPTIONS = {
    "login_status": (
        "Check whether the configured Humble session cookie is accepted. "
        "Call this first. Takes no arguments; the cookie is configured on the "
        "server and cannot be passed here."
    ),
    "list_bundles": (
        "List the bundles in the library as {key, title}. `query` keeps "
        "bundles whose title contains it (case-insensitive). `platform` "
        "(e.g. 'ebook', 'audio', 'video') keeps bundles that have files for "
        "that platform; it reads each matching bundle page, so use `query` "
        "to narrow it down first."
    ),
    "get_bundle": (
        "Show one bundle: its items (id, title) and each item's files "
        "(name, format, platform, size in bytes). `key` is the bundle key "
        "from list_bundles. Use the item ids with download_item."
    ),
    "search_items": (
        "Search item titles, bundle titles and file names across the whole "
        "library, optionally only items with a file of `format` (e.g. "
        "'epub'). Reads bundle pages at a polite rate, so a big library may "
        "need several calls: the result says if it is `complete`."
    ),
    "download_item": (
        "Download the files of one item (`item_id`, from get_bundle) of a "
        "bundle (`bundle_key`) into the library folder. `formats` limits "
        "the file types, e.g. ['epub']; default is the configured formats "
        "or everything. Returns counts and paths relative to the library."
    ),
    "download_bundle": (
        "Download all wanted files of one bundle (`key`) into the library "
        "folder, optionally limited to `formats` (e.g. ['epub','pdf']) and "
        "`platforms` (e.g. ['ebook']). Files already present are skipped. "
        "Stops after a bounded number of files and says how to continue."
    ),
    "sync_library": (
        "Download the whole library, optionally limited to `formats` and "
        "`platforms`. `dry_run` defaults to true: it only reports what would "
        "be downloaded, so show that to the user and only then call again "
        "with dry_run=false. Each call is bounded; when the result has "
        "`truncated`, call again: a real run carries on from where it "
        "stopped (the result's `started_at` says where), a dry run needs "
        "`start_at` set to the result's `next_start_at`. `restart` makes a "
        "real run begin at the first bundle again."
    ),
}


def build_server(tools):
    """Register the tools on an MCP server object."""
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
        except ImportError:
            raise ImportError(
                "The MCP server needs the 'mcp' package: "
                "pip install 'humble-bundler[mcp]'"
            )
    server = Server("humble-bundler", instructions=INSTRUCTIONS)
    for name, description in TOOL_DESCRIPTIONS.items():
        server.add_tool(
            _in_thread(getattr(tools, name)), name=name, description=description
        )
    return server


def _in_thread(func):
    """Run a blocking tool in a worker thread so the server keeps answering
    pings and cancellations while it waits on Humble."""

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)

    return wrapper


def _env_number(name, default, kind):
    try:
        return kind(os.environ[name]) if os.environ.get(name) else default
    except ValueError:
        raise config.ConfigError("{} must be a number".format(name))


def main():
    # stdout carries the protocol, so everything else goes to stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    try:
        settings = config.resolve()
        tools = HumbleTools(
            settings,
            max_files=_env_number(ENV_MAX_FILES, DEFAULT_MAX_FILES, int),
            time_budget=_env_number(ENV_TIME_BUDGET, DEFAULT_TIME_BUDGET, float),
        )
        server = build_server(tools)
    except (config.ConfigError, ImportError) as e:
        sys.exit("humble-bundler-mcp: {}".format(e))
    for warning in settings.warnings:
        logger.warning(warning)
    if not (settings.cookie or settings.cookie_file):
        logger.warning(
            "No cookie configured yet: set %s or %s, or cookie_file in %s",
            config.ENV_COOKIE_FILE,
            config.ENV_COOKIE,
            settings.config_path,
        )
    server.run()


if __name__ == "__main__":
    main()
