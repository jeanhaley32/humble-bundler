import os
import sys
import json
import logging
import argparse

import requests

from . import config
from .client import HumbleClient
from .errors import HumbleError, safe_error
from .download_library import DownloadLibrary

logger = logging.getLogger(__name__)

SUBCOMMANDS = ("list", "show", "download", "login-check", "config")


def _setup_logging():
    level = (
        os.environ.get("HUMBLE_BUNDLER_LOGLEVEL")
        or os.environ.get("HBD_LOGLEVEL")
        or "INFO"
    ).upper()
    logging.basicConfig(level=level, format="%(message)s")
    # Ignore unwanted logs from the requests lib when debuging
    logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)


def _common_parser():
    """Options every command that talks to Humble takes."""
    common = argparse.ArgumentParser(add_help=False)
    cookie = common.add_mutually_exclusive_group()
    cookie.add_argument(
        "-c",
        "--cookie-file",
        type=str,
        help=(
            "Location of the cookies file. Either a Netscape cookie file or a "
            "text file holding a raw 'name=value; name2=value2' cookie string. "
            "Env: {}".format(config.ENV_COOKIE_FILE)
        ),
    )
    cookie.add_argument(
        "-s",
        "--session-auth",
        type=str,
        help=(
            "The full ory_session cookie as name=value, "
            "Ex: -s 'ory_session_xxxx=VALUE'. WRAP IN QUOTES. "
            "Prefer a cookie file or {}: a flag is visible in the process "
            "list".format(config.ENV_COOKIE)
        ),
    )
    common.add_argument(
        "--delay",
        type=float,
        default=None,
        help="Seconds to wait between requests (default: 1.0)",
    )
    common.add_argument(
        "--config",
        type=str,
        default=None,
        help="Config file to read (default: {})".format(config.default_config_path({})),
    )
    return common


def build_parser():
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="humble-bundler",
        description=(
            "Browse and download your Humble Bundle library. Options given "
            "without a command, as in `humble-bundler -l DIR -c FILE`, mean "
            "`download`."
        ),
    )
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.required = True

    ls = commands.add_parser(
        "list", parents=[common], help="List the bundles in your library"
    )
    ls.add_argument("-q", "--query", help="Only bundles whose title contains this")
    ls.add_argument("--json", action="store_true", help="Print JSON")

    show = commands.add_parser(
        "show", parents=[common], help="Show the items and files of one bundle"
    )
    show.add_argument(
        "key",
        help=(
            "The bundle key, the last part of "
            "humblebundle.com/home/library/<key>. See `list`"
        ),
    )
    show.add_argument("--json", action="store_true", help="Print JSON")

    login = commands.add_parser(
        "login-check",
        parents=[common],
        help="Check that the cookie is accepted by Humble",
    )
    login.add_argument("--json", action="store_true", help="Print JSON")

    cfg = commands.add_parser("config", help="Work with the config file")
    cfg_commands = cfg.add_subparsers(dest="config_command", metavar="action")
    cfg_commands.required = True
    init = cfg_commands.add_parser(
        "init", help="Write a commented config file template"
    )
    init.add_argument("--path", help="Where to write it (default: the config path)")
    init.add_argument("--force", action="store_true", help="Overwrite an existing file")

    dl = commands.add_parser(
        "download", parents=[common], help="Download the library (the default)"
    )
    _add_download_options(dl)
    return parser


def _add_download_options(parser):
    parser.add_argument(
        "-l",
        "--library-path",
        type=str,
        help=("Folder to download all content to. Env: {}".format(config.ENV_LIBRARY)),
    )
    parser.add_argument(
        "-t",
        "--trove",
        action="store_true",
        help="Humble Trove (not supported since the site was rebuilt)",
    )
    parser.add_argument(
        "-u",
        "--update",
        action="store_true",
        help=("Check to see if products have been updated (still get new products)"),
    )
    parser.add_argument(
        "-p",
        "--platform",
        type=str,
        nargs="*",
        help=(
            "Only get content in a platform. Values can be seen in your "
            "humble bundle's library dropdown. Ex: -p ebook video"
        ),
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Display progress bar for downloads",
    )
    filter_ext = parser.add_mutually_exclusive_group()
    filter_ext.add_argument(
        "-e",
        "--exclude",
        type=str,
        nargs="*",
        help=("File extensions to ignore when downloading files. Ex: -e pdf mobi"),
    )
    filter_ext.add_argument(
        "-i",
        "--include",
        type=str,
        nargs="*",
        help="Only download files with these extensions. Ex: -i pdf mobi",
    )
    parser.add_argument(
        "-k",
        "--keys",
        type=str,
        nargs="*",
        help=(
            "The bundle id. Find it in the url of the bundle's page, "
            "humblebundle.com/home/library/<id>. Can set multiple"
        ),
    )
    parser.add_argument(
        "--torrents",
        action="store_true",
        help="Also download the .torrent files (skipped by default)",
    )
    parser.add_argument(
        "--strict-checksums",
        action="store_true",
        help=(
            "Fail a download when its md5/sha1/size differs from Humble's catalog. "
            "By default that is only a warning, since the catalog is stale for "
            "some re-uploaded files"
        ),
    )


def parse_args(args):
    args = list(args)
    # Before there were commands, every option went straight to the program
    # and that meant "download". Keep that working.
    if args and args[0] not in SUBCOMMANDS and args[0] not in ("-h", "--help"):
        args = ["download"] + args
    return build_parser().parse_args(args)


def cli(argv=None):
    cli_args = parse_args(sys.argv[1:] if argv is None else argv)
    _setup_logging()
    try:
        sys.exit(_dispatch(cli_args) or 0)
    except HumbleError as e:
        logger.critical(str(e))
        sys.exit(1)
    except OSError as e:
        logger.critical("{}: {}".format(type(e).__name__, e.strerror or "I/O error"))
        sys.exit(1)
    except (requests.RequestException, ValueError) as e:
        # Not the text of the error: it can quote the request, cookie included
        logger.critical(safe_error(e))
        sys.exit(1)


def _settings(cli_args):
    cli_values = {
        "cookie": cli_args.session_auth,
        "cookie_file": cli_args.cookie_file,
        "delay": cli_args.delay,
        "library_path": getattr(cli_args, "library_path", None),
        "platforms": getattr(cli_args, "platform", None),
        "formats": getattr(cli_args, "include", None),
    }
    settings = config.resolve(cli_values, config_path=cli_args.config)
    if getattr(cli_args, "exclude", None):
        settings.formats = None  # an explicit -e beats the configured formats
    for warning in settings.warnings:
        logger.warning(warning)
    return settings


def _client(settings):
    settings.require_cookie()
    return HumbleClient(
        cookie=settings.cookie,
        cookie_file=settings.cookie_file,
        delay=settings.delay,
    )


def _dispatch(cli_args):
    handler = {
        "list": _list,
        "show": _show,
        "login-check": _login_check,
        "config": _config,
        "download": _download,
    }[cli_args.command]
    return handler(cli_args)


def _print_json(data):
    json.dump(data, sys.stdout, indent=2)
    sys.stdout.write("\n")


def _list(cli_args):
    client = _client(_settings(cli_args))
    bundles = client.library()
    if cli_args.query:
        needle = cli_args.query.lower()
        bundles = [b for b in bundles if needle in b.title.lower()]
    if cli_args.json:
        _print_json([{"key": b.key, "title": b.title} for b in bundles])
        return
    for bundle in bundles:
        print("{}  {}".format(bundle.key, bundle.title))


def _show(cli_args):
    client = _client(_settings(cli_args))
    bundle = client.bundle(cli_args.key)
    if cli_args.json:
        _print_json(bundle.to_dict())
        return
    print("{}  {}".format(bundle.key, bundle.title))
    for item in bundle.items:
        print("  {}  {}".format(item.id, item.title))
        for file in item.files:
            size = "" if file.size is None else "  {} bytes".format(file.size)
            print("    [{}] {}{}".format(file.platform, file.name, size))


def _login_check(cli_args):
    client = _client(_settings(cli_args))
    state = client.login_state()
    if cli_args.json:
        _print_json({"logged_in": state})
    elif state is True:
        print("Logged in")
    elif state is False:
        print("Not logged in: the cookie is wrong or has expired")
    else:
        print("Could not tell whether the session is logged in")
    return {True: 0, False: 1, None: 2}[state]


def _config(cli_args):
    path = cli_args.path or config.default_config_path()
    config.write_template(path, force=cli_args.force)
    print("Wrote {}".format(path))


def _download(cli_args):
    settings = _settings(cli_args)
    settings.require_cookie()
    settings.require_library()
    report = DownloadLibrary(
        settings.library_path,
        cookie_path=settings.cookie_file,
        cookie_auth=settings.cookie,
        progress_bar=cli_args.progress,
        ext_include=settings.formats,
        ext_exclude=cli_args.exclude,
        platform_include=settings.platforms,
        purchase_keys=cli_args.keys,
        trove=cli_args.trove,
        update=cli_args.update,
        torrents=cli_args.torrents,
        delay=settings.delay,
        strict_checksums=cli_args.strict_checksums,
    ).start()
    counts = report.counts()
    logger.info(
        "Done: {} downloaded, {} already present, {} failed".format(
            counts["downloaded"], counts["present"], counts["failed"]
        )
    )
