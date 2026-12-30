"""Sync a Humble Bundle library to a folder.

`DownloadLibrary` (also available as `Downloader`) builds on `HumbleClient`:
it decides which files are wanted (platform and extension filters), skips the
ones already on disk or in the `.cache.json`, and downloads the rest. Every
file it looks at is recorded in the `SyncReport` that `start()` returns, so a
caller does not have to read the log to know what happened.
"""

import os
import json
import time
import hashlib
import logging
import stat
import secrets
import datetime
import threading
import requests
from dataclasses import dataclass, field

from .client import (  # noqa: F401  (re-exported for callers and tests)
    BASE_URL,
    AuthenticationError,
    HumbleClient,
    SignedUrlError,
    _clean_name,
    _file_name,
    parse_cookie_string,
)
from .errors import HumbleError, PathEscapeError, safe_error

logger = logging.getLogger(__name__)

CACHE_DATE_FORMAT = "%a, %d %b %Y %H:%M:%S %Z"

# What happened to a wanted file
PRESENT = "present"
PLANNED = "planned"
DOWNLOADED = "downloaded"
FAILED = "failed"
DEFERRED = "deferred"

# One lock for every cache file write in this process; each write is also an
# atomic rename, so other processes only ever see a whole file
_CACHE_LOCK = threading.Lock()


def ensure_within(root, path):
    """Return `path` if it is `root` or inside it, once symlinks and `..` are
    resolved. Raises PathEscapeError (a ValueError) otherwise."""
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    if os.path.commonpath([real_root, real_path]) != real_root:
        raise PathEscapeError("Refusing to use a path outside the library folder")
    return path


@dataclass
class FileResult:
    bundle: str
    item: str
    file: str  # path relative to the library folder
    status: str
    size: int = None
    update: bool = False


@dataclass
class SyncReport:
    files: list = field(default_factory=list)
    bundles_checked: int = 0
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    truncated: str = None  # why the run stopped early, if it did
    # The first bundle that still has deferred or unvisited files, as an index
    # into the library; start again from there when truncated
    next_start_at: int = None
    next_start_key: str = None  # the key of that bundle, which does not shift
    started_at: int = 0  # the bundle index this run began at

    def count(self, status):
        return sum(1 for f in self.files if f.status == status)

    def counts(self):
        return {
            status: self.count(status)
            for status in (PRESENT, PLANNED, DOWNLOADED, FAILED, DEFERRED)
        }


class DownloadLibrary(HumbleClient):
    def __init__(
        self,
        library_path,
        cookie_path=None,
        cookie_auth=None,
        progress_bar=False,
        ext_include=None,
        ext_exclude=None,
        platform_include=None,
        purchase_keys=None,
        trove=False,
        update=False,
        torrents=False,
        delay=1.0,
        retries=3,
        retry_backoff=2.0,
        strict_checksums=False,
        item_ids=None,
        dry_run=False,
        max_files=None,
        time_budget=None,
        start_at=0,
        start_key=None,
    ):
        super().__init__(
            cookie=cookie_auth,
            cookie_file=cookie_path,
            delay=delay,
            retries=retries,
            retry_backoff=retry_backoff,
            strict_checksums=strict_checksums,
            progress_bar=progress_bar,
        )
        self.library_path = library_path
        self.ext_include = (
            [] if ext_include is None else list(map(str.lower, ext_include))
        )
        self.ext_exclude = (
            [] if ext_exclude is None else list(map(str.lower, ext_exclude))
        )

        if platform_include is None or "all" in platform_include:
            # if 'all', then do not need to use this check
            platform_include = []
        self.platform_include = list(map(str.lower, platform_include))

        self.purchase_keys = purchase_keys
        self.trove = trove
        self.update = update
        self.torrents = torrents
        # Only these items of the bundle(s), when given
        self.item_ids = list(item_ids) if item_ids else []
        # Look, but do not download or write anything
        self.dry_run = dry_run
        # Stop after this many downloads / seconds; run again to carry on
        self.max_files = max_files
        self.time_budget = time_budget
        self.start_at = start_at
        # Begin at this bundle, wherever it is in the library now. Wins over
        # start_at, which is a position and shifts when the library does
        self.start_key = start_key

        self.cache_file = os.path.join(self.library_path, ".cache.json")
        self.cache_data = {}
        self.report = SyncReport()

    def start(self):
        """Download everything wanted and return a SyncReport."""
        self.cache_data = self._load_cache_data(self.cache_file)
        self.report = SyncReport()
        self._deadline = (
            time.monotonic() + self.time_budget if self.time_budget else None
        )
        self._downloads_done = 0
        self._current_index = 0
        self._first_deferred = None

        if self.trove is True:
            logger.error(
                "The Humble Trove is not supported since the Humble Bundle "
                "site was rebuilt"
            )
            return self.report

        self._check_logged_in()
        self.purchase_keys = (
            self.purchase_keys if self.purchase_keys else self._get_purchase_keys()
        )
        self._first_deferred = None
        stopped_at = None
        first = self._first_index()
        self.report.started_at = first
        for index, bundle_id in enumerate(self.purchase_keys):
            if index < first:
                continue
            # Every run looks at one bundle at least, so a run always moves on
            if self.report.bundles_checked and self._out_of_budget():
                stopped_at = index
                break
            self._current_index = index
            try:
                self.report.bundles_checked += 1
                self._process_bundle(bundle_id)
            except (requests.RequestException, HumbleError, ValueError) as e:
                # No traceback: the text of some errors quotes the request
                logger.error(
                    "Failed to process bundle {}: {}".format(bundle_id, safe_error(e))
                )
                self.report.errors.append(
                    "bundle {}: {}".format(bundle_id, type(e).__name__)
                )
        if self.report.truncated:
            behind = [i for i in (self._first_deferred, stopped_at) if i is not None]
            if behind:
                self.report.next_start_at = min(behind)
                self.report.next_start_key = self.purchase_keys[min(behind)]
        self.report.warnings = list(self.warnings)
        return self.report

    def _first_index(self):
        if not self.start_key:
            return self.start_at
        try:
            return list(self.purchase_keys).index(self.start_key)
        except ValueError:
            self.warnings.append(
                "The bundle to carry on from is no longer in the library, so "
                "this run started from the first bundle"
            )
            return 0

    def _out_of_budget(self, in_files=False):
        if self.max_files is not None and self._downloads_done >= self.max_files:
            self.report.truncated = "max_files"
            return True
        # The first download of a run is never put off by the clock, so a
        # slow bundle page cannot stop a run from ever getting anywhere
        if (
            self._deadline is not None
            and time.monotonic() >= self._deadline
            and (self._downloads_done or not in_files)
        ):
            self.report.truncated = "time_budget"
            return True
        return False

    def _record(self, wanted, status, size=None):
        self.report.files.append(
            FileResult(
                bundle=wanted["bundle_title"],
                item=wanted["item_title"],
                file=os.path.relpath(
                    os.path.join(wanted["folder"], wanted["filename"]),
                    self.library_path,
                ),
                status=status,
                size=size,
                update=bool(wanted.get("is_update")),
            )
        )

    ###
    # Processing
    ###
    def _file_name(self, web_name):
        return _file_name(web_name)

    def _wanted_files(self, bundle_id, bundle_title, item):
        """List the files of a library item that should be downloaded."""
        item_title = _clean_name(item.get("title") or "") or _clean_name(item["id"])
        item_title = item_title or "item"
        # Checked before anything is read from disk below
        try:
            ensure_within(
                self.library_path,
                os.path.join(self.library_path, bundle_title, item_title),
            )
        except PathEscapeError:
            logger.error(
                "Skipping {}/{}: outside the library".format(bundle_title, item_title)
            )
            return []
        downloads = item.get("downloads")
        if not isinstance(downloads, list):
            logger.info(
                "No downloads: {}/{}".format(bundle_title, item_title),
            )
            return []

        wanted = []
        for download in downloads:
            if not isinstance(download, dict):
                continue
            platform = download.get("platform", "")
            if self._should_download_platform(platform) is False:
                logger.info(
                    "Skipping {platform} for {product_title}".format(
                        platform=platform, product_title=item_title
                    )
                )
                continue

            structs = download.get("downloadStruct")
            for file_struct in structs if isinstance(structs, list) else []:
                if not isinstance(file_struct, dict):
                    continue
                urls = file_struct.get("url") or {}
                kinds = ["web"] + (["bittorrent"] if self.torrents else [])
                if not any(urls.get(kind) for kind in kinds):
                    logger.info(
                        "No downloadable url(s) found: {}/{}".format(
                            bundle_title, item_title
                        )
                    )
                    continue
                for kind in kinds:
                    web_name = urls.get(kind)
                    if not web_name:
                        continue
                    filename = self._file_name(web_name)
                    if filename is None:
                        logger.error("Bad file name {!r}".format(web_name))
                        continue
                    if self._should_download_file_by_ext_and_log(filename) is False:
                        continue
                    # The checksums and size describe the web file only
                    is_web = kind == "web"
                    wanted.append(
                        {
                            "item_id": item["id"],
                            "bundle_title": bundle_title,
                            "item_title": item_title,
                            "download_key": download.get("key"),
                            "web_name": web_name,
                            "filename": filename,
                            "folder": os.path.join(
                                self.library_path, bundle_title, item_title
                            ),
                            "cache_key": "{}:{}".format(item["id"], filename),
                            "md5": file_struct.get("md5") if is_web else None,
                            "sha1": file_struct.get("sha1") if is_web else None,
                            "size": file_struct.get("fileSize") if is_web else None,
                        }
                    )
        return wanted

    def _file_hash(self, path, algorithm):
        h = hashlib.new(algorithm)
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    def _local_file_matches(self, wanted, local_file):
        """True if the file already on disk is the one we would download,
        which picks up files from earlier versions of this tool."""
        if not os.path.isfile(local_file):
            return False
        for algorithm in ("md5", "sha1"):
            if wanted[algorithm]:
                return self._file_hash(local_file, algorithm) == wanted[algorithm]
        if isinstance(wanted["size"], int):
            return os.path.getsize(local_file) == wanted["size"]
        return False

    def _needs_download(self, wanted):
        """Decide whether a file needs downloading, using the cache and the
        files already on disk. Returns (needed, update_of_cached_file)."""
        cache_info = self.cache_data.get(wanted["cache_key"], {})
        local_file = os.path.join(wanted["folder"], wanted["filename"])

        if cache_info:
            if self.update is not True:
                return False, False
            for algorithm in ("md5", "sha1"):
                # The catalog checksum seen at download time, which can differ
                # from the checksum of the file when Humble's catalog is stale
                recorded = cache_info.get("catalog_" + algorithm) or cache_info.get(
                    algorithm
                )
                if wanted[algorithm] and recorded:
                    if wanted[algorithm].lower() == recorded.lower():
                        return False, False
                    return True, True
            # Nothing to compare, so there is no sign it was updated
            return False, False

        if self._local_file_matches(wanted, local_file):
            logger.debug("Already on disk: {}".format(local_file))
            self._update_cache_data(wanted["cache_key"], self._file_info(wanted))
            return False, False
        return True, False

    def _file_info(self, wanted, last_modified=None, actual=None):
        """What the cache records about a file. `md5`/`sha1` are those of the
        file on disk when known, `catalog_*` are what Humble listed for it."""
        file_info = {
            "url_last_modified": last_modified
            or datetime.datetime.now(datetime.timezone.utc).strftime(
                "%a, %d %b %Y %H:%M:%S GMT"
            )
        }
        for algorithm in ("md5", "sha1"):
            if wanted[algorithm]:
                file_info[algorithm] = wanted[algorithm]
                if actual:
                    file_info["catalog_" + algorithm] = wanted[algorithm]
            if actual and actual.get(algorithm):
                file_info[algorithm] = actual[algorithm]
        return file_info

    def _process_bundle(self, bundle_id):
        library_item, bundle_html = self._get_bundle(bundle_id)
        bundle_title = _clean_name(library_item.get("title") or "") or (
            _clean_name(bundle_id) or "bundle"
        )
        logger.info("Checking bundle: " + str(bundle_title))

        entitlements = library_item.get("entitlements")
        if not isinstance(entitlements, dict):
            return
        items = entitlements.get("downloads")
        if not isinstance(items, list):
            return

        to_download = []
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            if self.item_ids and item["id"] not in self.item_ids:
                continue
            for wanted in self._wanted_files(bundle_id, bundle_title, item):
                needed, is_update = self._needs_download(wanted)
                if needed:
                    wanted["is_update"] = is_update
                    to_download.append(wanted)
                else:
                    self._record(wanted, PRESENT)

        if not to_download:
            return

        if self.dry_run:
            for wanted in to_download:
                self._record(wanted, PLANNED, wanted["size"])
            return

        item_ids = list(dict.fromkeys(w["item_id"] for w in to_download))
        signed = self._get_signed_urls(bundle_id, bundle_html, item_ids)

        # If a batch did not cover an item, ask for that item on its own
        for item_id in item_ids:
            missing = [
                w
                for w in to_download
                if w["item_id"] == item_id
                and w["web_name"] not in signed.get(w["download_key"], {})
            ]
            if missing and len(item_ids) > 1:
                try:
                    extra = self._get_signed_urls(bundle_id, bundle_html, [item_id])
                except (SignedUrlError, requests.RequestException) as e:
                    logger.error(
                        "Failed to sign urls for item {}: {}".format(
                            item_id, safe_error(e)
                        )
                    )
                    continue
                for download_key, files in extra.items():
                    signed.setdefault(download_key, {}).update(files)

        for wanted in to_download:
            if self._out_of_budget(in_files=True):
                self._record(wanted, DEFERRED, wanted["size"])
                if self._first_deferred is None:
                    self._first_deferred = self._current_index
                continue
            url = signed.get(wanted["download_key"], {}).get(wanted["web_name"])
            if url is None:
                logger.error(
                    "No signed url for {}/{}".format(
                        wanted["item_title"], wanted["filename"]
                    )
                )
                self._record(wanted, FAILED)
                continue
            try:
                done = self._download_wanted(wanted, url)
            except Exception as e:
                logger.error(
                    "Failed to download {}: {}".format(
                        wanted["filename"], safe_error(e)
                    )
                )
                done = False
            if done:
                self._downloads_done += 1
                self._record(wanted, DOWNLOADED, done["size"])
            else:
                self._record(wanted, FAILED)

    ###
    # Downloading
    ###
    def _rename_old_file(self, local_filename, append_str):
        # Check if older file exists, if so rename
        if os.path.isfile(local_filename) is True:
            base, ext = os.path.splitext(local_filename)
            new_name = "{name}_{append_str}{ext}".format(
                name=base, append_str=append_str, ext=ext
            )
            os.rename(local_filename, new_name)
            logger.info("Renamed older file to {new_name}".format(new_name=new_name))

    def _old_file_date(self, cache_key):
        cached = self.cache_data.get(cache_key, {}).get("url_last_modified")
        try:
            return datetime.datetime.strptime(cached, CACHE_DATE_FORMAT).strftime(
                "%Y-%m-%d"
            )
        except (TypeError, ValueError):
            return datetime.date.today().strftime("%Y-%m-%d")

    def _download_wanted(self, wanted, url):
        """Download one wanted file. Returns what was written (a dict with
        its size and checksums), or None if it failed."""
        ensure_within(self.library_path, wanted["folder"])
        os.makedirs(wanted["folder"], exist_ok=True)
        local_file = os.path.join(wanted["folder"], wanted["filename"])
        part_file = local_file + ".part"

        logger.info("Downloading: {local_filename}".format(local_filename=local_file))
        result = self._download_with_retries(url, part_file, wanted)
        if result is None:
            return None

        if wanted.get("is_update"):
            self._rename_old_file(local_file, self._old_file_date(wanted["cache_key"]))
        os.replace(part_file, local_file)
        if self.progress_bar:
            print()
        self._update_cache_data(
            wanted["cache_key"],
            self._file_info(wanted, result["last_modified"], result),
        )
        return result

    ###
    # Cache
    ###
    def _update_cache_data(self, cache_file_key, file_info):
        self.cache_data[cache_file_key] = file_info
        if self.dry_run:
            return
        # Update cache file with newest data so if the script
        # quits it can keep track of the progress
        with _CACHE_LOCK:
            directory = os.path.dirname(self.cache_file) or "."
            os.makedirs(directory, exist_ok=True)
            # The mode of the file being replaced is kept; a new file gets
            # the mode any new file would (0o666 less the umask, which the
            # OS applies)
            try:
                mode = stat.S_IMODE(os.stat(self.cache_file).st_mode)
            except OSError:
                mode = None
            tmp_file = os.path.join(
                directory, ".cache.{}.tmp".format(secrets.token_hex(8))
            )
            fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            try:
                with os.fdopen(fd, "w") as outfile:
                    if mode is not None and hasattr(os, "fchmod"):
                        os.fchmod(outfile.fileno(), mode)
                    json.dump(self.cache_data, outfile, sort_keys=True, indent=4)
                os.replace(tmp_file, self.cache_file)
            except BaseException:
                self._remove_quietly(tmp_file)
                raise

    def _load_cache_data(self, cache_file):
        try:
            with open(cache_file, "r") as f:
                cache_data = json.load(f)
        except FileNotFoundError:
            cache_data = {}

        return cache_data

    ###
    # Filters
    ###
    def _should_download_platform(self, platform):
        platform = platform.lower()
        if self.platform_include and platform not in self.platform_include:
            return False
        return True

    def _should_download_file_by_ext_and_log(self, filename):
        if self._should_download_file_by_ext(filename) is False:
            logger.info("Skipping the file {filename}".format(filename=filename))
            return False
        return True

    def _should_download_file_by_ext(self, filename):
        ext = filename.split(".")[-1]
        return self._should_download_ext(ext)

    def _should_download_ext(self, ext):
        ext = ext.lower()
        if self.ext_include != []:
            return ext in self.ext_include
        elif self.ext_exclude != []:
            return ext not in self.ext_exclude
        return True


Downloader = DownloadLibrary


def sync(library_path, **kwargs):
    """Sync a library to `library_path` and return the SyncReport. Takes the
    same keyword arguments as DownloadLibrary (cookie_auth, cookie_path,
    ext_include, platform_include, dry_run...)."""
    return DownloadLibrary(library_path, **kwargs).start()
