"""Settings for the CLI and the MCP server.

Each setting is taken from the first place that has it:

1. command line flags (passed in by the CLI as a dict)
2. environment variables (HUMBLE_BUNDLER_COOKIE, HUMBLE_BUNDLER_COOKIE_FILE,
   HUMBLE_BUNDLER_LIBRARY)
3. the TOML config file, $XDG_CONFIG_HOME/humble-bundler/config.toml
   (~/.config/humble-bundler/config.toml when XDG_CONFIG_HOME is unset)

The cookie is the one setting that is chosen as a pair: the first place that
gives either a cookie or a cookie file wins, and a cookie file beats a raw
cookie given in the same place.
"""

import os
import re
import stat
from dataclasses import dataclass, field

from .errors import ConfigError  # noqa: F401  (re-exported)

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

APP_NAME = "humble-bundler"
ENV_COOKIE = "HUMBLE_BUNDLER_COOKIE"
ENV_COOKIE_FILE = "HUMBLE_BUNDLER_COOKIE_FILE"
ENV_LIBRARY = "HUMBLE_BUNDLER_LIBRARY"
ENV_CONFIG = "HUMBLE_BUNDLER_CONFIG"
DEFAULT_DELAY = 1.0

CONFIG_KEYS = ("library_path", "platforms", "formats", "delay", "cookie_file", "cookie")

CONFIG_TEMPLATE = """\
# humble-bundler configuration.
# Every setting here can be overridden by an environment variable or a command
# line flag; see the README. Delete the lines you do not need.

# Folder that downloads go into. Env: HUMBLE_BUNDLER_LIBRARY, flag: -l
# library_path = "~/HumbleLibrary"

# Where your session cookie lives. Env: HUMBLE_BUNDLER_COOKIE_FILE, flag: -c
# The file holds either the raw cookie string (ory_session_xxxx=VALUE) or a
# Netscape cookie export. Keep it readable by you only: chmod 600.
# cookie_file = "~/.config/humble-bundler/cookie.txt"

# Discouraged: the raw cookie itself. Env: HUMBLE_BUNDLER_COOKIE, flag: -s
# If you do put it here, chmod 600 this file, or you will get a warning.
# cookie = "ory_session_xxxx=VALUE"

# Only get content for these platforms (see the dropdown in your Humble
# library), e.g. ["ebook", "audio"]. Leave out for everything.
# platforms = ["ebook"]

# Only download files with these extensions, e.g. ["epub", "pdf"].
# formats = ["epub", "pdf"]

# Seconds to wait between requests. Be polite to Humble's servers.
# delay = 1.0
"""


@dataclass
class Settings:
    cookie: str = field(default=None, repr=False)
    cookie_file: str = None
    library_path: str = None
    platforms: list = None
    formats: list = None
    delay: float = DEFAULT_DELAY
    config_path: str = None
    # Things worth telling the user that do not stop anything
    warnings: list = field(default_factory=list)

    def require_cookie(self):
        if not (self.cookie or self.cookie_file):
            raise ConfigError(
                "No cookie configured. Give a cookie file with -c or "
                "{}, or a cookie with -s or {}, or set cookie_file in the "
                "config file ({}).".format(
                    ENV_COOKIE_FILE, ENV_COOKIE, self.config_path or "none found"
                )
            )

    def require_library(self):
        if not self.library_path:
            raise ConfigError(
                "No library folder configured. Give one with -l, set {}, or "
                "set library_path in the config file ({}).".format(
                    ENV_LIBRARY, self.config_path or "none found"
                )
            )


def default_config_path(env=None):
    env = os.environ if env is None else env
    if env.get(ENV_CONFIG):
        return os.path.abspath(os.path.expanduser(env[ENV_CONFIG]))
    base = env.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(base, APP_NAME, "config.toml")


def _group_or_world_readable(path):
    if os.name != "posix":
        return None
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return None
    return mode if mode & 0o077 else None


def _as_list(value, key):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError("'{}' must be a list of strings".format(key))
    return value or None


def _as_delay(value, source):
    try:
        delay = float(value)
    except (TypeError, ValueError):
        raise ConfigError("delay from {} is not a number".format(source))
    if delay < 0:
        raise ConfigError("delay from {} must not be negative".format(source))
    return delay


def _path(value, base_dir=None):
    path = os.path.expanduser(value)
    if base_dir and not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    return os.path.abspath(path)


def load_config_file(path, warnings, required=False):
    """Read the TOML config file into a dict of validated settings. A missing
    file gives an empty dict, unless it was asked for by name (`required`)."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        if required:
            raise ConfigError("Config file {} does not exist".format(path))
        return {}
    except tomllib.TOMLDecodeError as e:
        # Only where the problem is, never the text: it may hold a cookie
        where = re.search(r"\(at [^)]*\)", str(e))
        raise ConfigError(
            "Config file {} is not valid TOML {}".format(
                path, where.group(0) if where else ""
            ).strip()
        )
    except OSError as e:
        raise ConfigError(
            "Cannot read config file {}: {}".format(path, e.strerror or "I/O error")
        )

    for key in data:
        if key not in CONFIG_KEYS:
            warnings.append("Ignoring unknown setting '{}' in {}".format(key, path))

    base_dir = os.path.dirname(path)
    values = {}
    for key in ("library_path", "cookie_file"):
        if data.get(key) is not None:
            if not isinstance(data[key], str):
                raise ConfigError("'{}' in {} must be a string".format(key, path))
            values[key] = _path(data[key], base_dir)
    if data.get("cookie") is not None:
        if not isinstance(data["cookie"], str):
            raise ConfigError("'cookie' in {} must be a string".format(path))
        values["cookie"] = data["cookie"]
        mode = _group_or_world_readable(path)
        if mode:
            warnings.append(
                "{} holds a raw cookie but is readable by others (mode {:o}). "
                "Run: chmod 600 {}".format(path, mode, path)
            )
    for key in ("platforms", "formats"):
        values[key] = _as_list(data.get(key), key)
    if data.get("delay") is not None:
        values["delay"] = _as_delay(data["delay"], path)
    return {k: v for k, v in values.items() if v is not None}


def _pick_cookie(sources):
    for source in sources:
        if source.get("cookie_file"):
            return None, source["cookie_file"]
        if source.get("cookie"):
            return source["cookie"], None
    return None, None


def resolve(cli=None, env=None, config_path=None):
    """Merge flags, environment and config file into Settings.

    `cli` maps setting names (cookie, cookie_file, library_path, platforms,
    formats, delay) to the values given on the command line; unset flags are
    None. `config_path` overrides the config file location."""
    env = os.environ if env is None else env
    cli = {k: v for k, v in (cli or {}).items() if v is not None}
    warnings = []

    # A file named on the command line or in HUMBLE_BUNDLER_CONFIG must exist;
    # the default location may be missing
    explicit = bool(config_path or env.get(ENV_CONFIG))
    config_path = config_path or default_config_path(env)
    from_file = load_config_file(config_path, warnings, required=explicit)

    from_cli = {}
    for key in ("cookie", "library_path", "cookie_file"):
        if key in cli:
            from_cli[key] = _path(cli[key]) if key != "cookie" else cli[key]
    for key in ("platforms", "formats"):
        if key in cli:
            from_cli[key] = _as_list(cli[key], key)
    if "delay" in cli:
        from_cli["delay"] = _as_delay(cli["delay"], "the command line")

    from_env = {}
    if env.get(ENV_COOKIE):
        from_env["cookie"] = env[ENV_COOKIE]
    if env.get(ENV_COOKIE_FILE):
        from_env["cookie_file"] = _path(env[ENV_COOKIE_FILE])
    if env.get(ENV_LIBRARY):
        from_env["library_path"] = _path(env[ENV_LIBRARY])

    sources = (from_cli, from_env, from_file)
    cookie, cookie_file = _pick_cookie(sources)

    def first(key, default=None):
        for source in sources:
            if source.get(key) is not None:
                return source[key]
        return default

    settings = Settings(
        cookie=cookie,
        cookie_file=cookie_file,
        library_path=first("library_path"),
        platforms=first("platforms"),
        formats=first("formats"),
        delay=first("delay", DEFAULT_DELAY),
        config_path=config_path,
        warnings=warnings,
    )
    if cookie_file and os.path.exists(cookie_file):
        mode = _group_or_world_readable(cookie_file)
        if mode:
            warnings.append(
                "The cookie file {} is readable by others (mode {:o}). "
                "Run: chmod 600 {}".format(cookie_file, mode, cookie_file)
            )
    return settings


def write_template(path, force=False):
    """Write the commented config template, readable by the owner only.
    Refuses to overwrite an existing file unless `force`."""
    if os.path.exists(path) and not force:
        raise ConfigError("{} already exists (use --force to overwrite)".format(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(CONFIG_TEMPLATE)
    os.chmod(path, 0o600)
    return path
