"""A client for the Humble Bundle site.

`HumbleClient` knows how to log in with a session cookie, list the library,
read a bundle, ask for signed download links and download one file. It has no
idea about command lines or config files; the CLI and the MCP server are
built on top of it (see `download_library.DownloadLibrary` for the part that
syncs a whole library to a folder).
"""

import os
import base64
import binascii
import string
import re
import sys
import json
import time
import hashlib
import logging
import warnings
import requests
import http.cookiejar
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin

from . import rsc
from .errors import (  # noqa: F401  (re-exported)
    AuthenticationError,
    BundleNotFoundError,
    PathEscapeError,
    SignedUrlError,
    safe_error,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://www.humblebundle.com"
HUMBLE_DOMAIN = "humblebundle.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0 "
    "humble-bundler"
)
SESSION_COOKIE_PREFIX = "ory_session_"
SIGNED_URLS_ACTION = "getSignedUrlsForEntitlements"
# Safety net for the defensive library pagination
MAX_LIBRARY_PAGES = 50
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)


###
# Data
###
@dataclass
class File:
    """One downloadable file of an item, as listed in Humble's catalog.

    `md5`, `sha1` and `size` are the catalog values, which are stale for some
    re-uploaded files, so treat them as a hint rather than the truth."""

    name: str
    format: str
    platform: str
    download_key: str = None
    size: int = None
    md5: str = None
    sha1: str = None


@dataclass
class Item:
    """One product in a bundle (a book, an album, a game...)."""

    id: str
    title: str
    files: list = field(default_factory=list)


@dataclass
class Bundle:
    """A bundle in the library. `items` is empty for the entries returned by
    `HumbleClient.library()`, which only know the key and the title; call
    `HumbleClient.bundle(key)` to get the items and their files."""

    key: str
    title: str
    items: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


# Names Windows will not create as files or folders, with or without extension
_RESERVED_NAME = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", re.I)
_PATH_SEPARATORS = re.compile(r"[\\/]")


def _safe_component(name):
    """Make one file or folder name safe on every platform: no trailing dots
    or spaces and no reserved device names. May return an empty string."""
    name = name.strip().rstrip(" .")
    if _RESERVED_NAME.fullmatch(name):
        name = "_" + name
    return name


def _clean_name(dirty_str):
    allowed_chars = (" ", "_", ".", "-", "[", "]")
    clean = []
    for c in dirty_str.replace("+", "_").replace(":", " -"):
        if c.isalpha() or c.isdigit() or c in allowed_chars:
            clean.append(c)

    return _safe_component("".join(clean))


def _file_name(web_name):
    """The bare file name of a catalog url, or None if there is none. Both
    kinds of path separator are honoured, so no name can climb out of its
    folder on any platform."""
    name = _PATH_SEPARATORS.split(web_name.split("?")[0])[-1]
    if "\x00" in name:
        return None
    if os.name == "nt":
        name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    name = _safe_component(name)
    if name in ("", ".", ".."):
        return None
    return name


def _extension(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _as_list(value):
    """`value` if it is a list, else an empty list. The RSC payload encodes a
    missing value as the string "$undefined", which must not be iterated."""
    return value if isinstance(value, list) else []


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def parse_bundle(library_item):
    """Build a Bundle (with its items and files) from the `userLibraryItem`
    data of a bundle page."""
    key = library_item.get("productEntitlementId") or library_item.get("id") or ""
    bundle = Bundle(key=key, title=library_item.get("title") or "")
    entitlements = _as_dict(library_item.get("entitlements"))
    for raw_item in _as_list(entitlements.get("downloads")):
        if not isinstance(raw_item, dict) or not raw_item.get("id"):
            continue
        item = Item(id=raw_item["id"], title=raw_item.get("title") or "")
        for download in _as_list(raw_item.get("downloads")):
            if not isinstance(download, dict):
                continue
            for struct in _as_list(download.get("downloadStruct")):
                if not isinstance(struct, dict):
                    continue
                name = _file_name((struct.get("url") or {}).get("web") or "")
                if name is None:
                    continue
                size = struct.get("fileSize")
                item.files.append(
                    File(
                        name=name,
                        format=_extension(name),
                        platform=download.get("platform") or "",
                        download_key=download.get("key"),
                        size=size if isinstance(size, int) else None,
                        md5=struct.get("md5"),
                        sha1=struct.get("sha1"),
                    )
                )
        bundle.items.append(item)
    return bundle


def _is_humble_domain(domain):
    domain = domain.lstrip(".").lower()
    return domain == HUMBLE_DOMAIN or domain.endswith("." + HUMBLE_DOMAIN)


# RFC 6265: a cookie name is a token, a value is cookie-octets (optionally
# in double quotes). Nothing outside that, such as a line break, is accepted:
# http.client would reject it with an error that quotes the whole header.
_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_COOKIE_OCTETS = r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*"
_COOKIE_VALUE = re.compile(r'"{0}"|{0}'.format(_COOKIE_OCTETS))


def is_valid_cookie(name, value):
    return bool(_COOKIE_NAME.fullmatch(name) and _COOKIE_VALUE.fullmatch(value))


def check_cookie(name, value, from_file=False):
    """Raise AuthenticationError unless this is a well formed cookie. The
    message never repeats what was given: it may be the secret itself."""
    if is_valid_cookie(name, value):
        return
    if from_file:
        raise AuthenticationError(
            "The cookie file has a cookie with characters that are not "
            "allowed in a cookie, such as a line break or a space. The file "
            "must hold the cookie on one line as name=value, or be a "
            "Netscape cookie export"
        )
    raise AuthenticationError(
        "The cookie has characters that are not allowed in a cookie, such "
        "as a line break or a space. Copy it again as one line, "
        "name=value, e.g. 'ory_session_xxxx=VALUE'"
    )


def parse_cookie_string(raw, from_file=False):
    """Parse a raw cookie string like "name=value; name2=value2" into a list
    of (name, value) pairs. A leading "Cookie:" header name is tolerated.
    `from_file` only changes the wording of the errors."""
    raw = raw.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[len("cookie:") :]
    pairs = []
    for part in raw.split(";"):
        part = part.strip()
        if not part:
            continue
        name, sep, value = part.partition("=")
        name = name.strip()
        if not sep or not name:
            # The text is not echoed: it may be the secret itself
            raise AuthenticationError(
                "The cookie is not in the form name=value. Pass the full "
                "ory_session cookie, e.g. 'ory_session_xxxx=VALUE'"
            )
        value = value.strip()
        check_cookie(name, value, from_file)
        pairs.append((name, value))
    return pairs


def _plain_md5_etag(etag):
    """The md5 an ETag carries, or None. Multipart uploads get an etag like
    "<md5>-<parts>" which is not the md5 of the file."""
    if not etag:
        return None
    etag = etag.strip()
    if etag[:2].upper() == "W/":
        etag = etag[2:]
    etag = etag.strip('"').lower()
    return etag if re.fullmatch(r"[0-9a-f]{32}", etag) else None


def _humble_cookie(name, value):
    return requests.cookies.create_cookie(
        name=name,
        value=value,
        domain="." + HUMBLE_DOMAIN,
        path="/",
        secure=True,
    )


def _catalog_digest(value, algorithm):
    """A catalog checksum as lowercase hex, or None if it is not one. Humble's
    catalog gives some checksums as hex and others base64 encoded, so a value
    that is not hex of the right length is decoded as base64."""
    if not isinstance(value, str) or not value:
        return None
    length = hashlib.new(algorithm).digest_size
    value = value.strip()
    if len(value) == length * 2 and all(c in string.hexdigits for c in value):
        return value.lower()
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw.hex() if len(raw) == length else None


class HumbleClient:
    """Talk to humblebundle.com as the logged in user.

    Give it the session cookie either as a string (`cookie`, the full
    `ory_session_xxxx=VALUE`) or as a file (`cookie_file`, a Netscape export
    or a text file with a raw cookie string). Requests are spaced `delay`
    seconds apart and retried `retries` times on network errors and 429/5xx.
    """

    def __init__(
        self,
        cookie=None,
        cookie_file=None,
        delay=1.0,
        retries=3,
        retry_backoff=2.0,
        strict_checksums=False,
        progress_bar=False,
    ):
        self.delay = delay
        self.retries = max(1, retries)
        self.retry_backoff = retry_backoff
        self.strict_checksums = strict_checksums
        self.progress_bar = progress_bar
        # Human readable notes about things that went wrong but did not stop
        # the run, such as a catalog checksum mismatch
        self.warnings = []

        self._last_request = None
        self._action_id = None
        self._rediscovered = False
        self._page_cache = (None, None)

        # The cookies live in this session's jar and are scoped to
        # humblebundle.com, so they are only sent there.
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        # Everything that is not the Humble site itself (the signed cdn urls,
        # the static JS chunks) goes through a session that has no cookies.
        self.public_session = requests.Session()
        self.public_session.headers["User-Agent"] = USER_AGENT

        if cookie_file:
            self._load_cookie_file(cookie_file)
        elif cookie:
            self._set_cookies(parse_cookie_string(cookie))

    ###
    # Auth
    ###
    def _set_cookies(self, pairs, from_file=False):
        if not pairs:
            raise AuthenticationError("No cookies were given")
        for name, value in pairs:
            check_cookie(name, value, from_file)
            self.session.cookies.set_cookie(_humble_cookie(name, value))

    def _load_cookie_file(self, cookie_path):
        try:
            cookie_jar = http.cookiejar.MozillaCookieJar(cookie_path)
            with warnings.catch_warnings():
                # cookiejar prints a traceback for a line it cannot read
                warnings.simplefilter("ignore")
                cookie_jar.load(ignore_discard=True, ignore_expires=True)
        except http.cookiejar.LoadError:
            # Not a Netscape file, treat it as a raw "name=value; ..." string.
            # LoadError is not passed on: it quotes the offending line.
            text = self._read_cookie_text(cookie_path)
            self._set_cookies(parse_cookie_string(text, from_file=True), from_file=True)
            return
        except (OSError, ValueError):
            raise AuthenticationError("The cookie file could not be read")

        kept = 0
        for cookie in cookie_jar:
            if _is_humble_domain(cookie.domain):
                value = cookie.value or ""
                if cookie.name.startswith(SESSION_COOKIE_PREFIX):
                    # The login itself has to be usable
                    check_cookie(cookie.name, value, from_file=True)
                elif not is_valid_cookie(cookie.name, value):
                    # A browser export holds all sorts of other cookies (site
                    # preferences with JSON in them...): leave those out
                    logger.warning(
                        "Skipping the cookie {} from the cookie file: it is "
                        "not a well formed cookie".format(ascii(cookie.name))
                    )
                    continue
                self.session.cookies.set_cookie(cookie)
                kept += 1
            else:
                logger.debug("Ignoring cookie for {}".format(cookie.domain))
        if kept == 0:
            raise AuthenticationError(
                "No {} cookies found in the cookie file".format(HUMBLE_DOMAIN)
            )

    def _read_cookie_text(self, cookie_path):
        try:
            with open(cookie_path, "r") as f:
                return f.read()
        except (OSError, ValueError):
            raise AuthenticationError("The cookie file could not be read")

    def login_state(self):
        """True if Humble says the session is logged in, False if it says it
        is not, None if the answer could not be read."""
        r = self._request(self.session, "GET", BASE_URL + "/user/settings")
        match = re.search(r'"logged_in"\s*:\s*(true|false)', r.text)
        if match is None:
            return None
        return match.group(1) == "true"

    def is_logged_in(self):
        """True only when Humble confirms the session is logged in."""
        return self.login_state() is True

    def _check_logged_in(self):
        state = self.login_state()
        if state is False:
            raise AuthenticationError(
                "Not logged in. The ory_session cookie is missing, wrong, or has "
                "expired. Log in again in your browser and copy a fresh cookie."
            )
        if state is None:
            logger.warning("Could not tell if the session is logged in, continuing")

    ###
    # HTTP
    ###
    def _polite_wait(self):
        if self._last_request is not None and self.delay > 0:
            remaining = self.delay - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request = time.monotonic()

    def _sleep_before_retry(self, attempt, response=None):
        wait = self.retry_backoff * (2**attempt)
        if response is not None and response.headers.get("Retry-After", "").isdigit():
            wait = max(wait, min(int(response.headers["Retry-After"]), 60))
        if wait > 0:
            time.sleep(wait)

    def _request(self, session, method, url, **kwargs):
        """Make a request, politely spaced, retrying connection errors and
        retryable status codes. Raises for any other non-2xx status."""
        last_error = None
        for attempt in range(self.retries):
            self._polite_wait()
            response = None
            try:
                response = session.request(method, url, timeout=60, **kwargs)
            except requests.RequestException as e:
                last_error = e
                logger.debug("{} {} failed: {}".format(method, url, e))
            else:
                if response.status_code not in RETRY_STATUS_CODES:
                    response.raise_for_status()
                    return response
                last_error = requests.HTTPError(
                    "{} for url: {}".format(response.status_code, url),
                    response=response,
                )
            if attempt + 1 < self.retries:
                self._sleep_before_retry(attempt, response)
        raise last_error

    ###
    # Library and bundle pages
    ###
    def _get_page_flight(self, url):
        r = self._request(self.session, "GET", url)
        return rsc.flight_text(r.text), r.text

    def _library_entries(self, flight):
        """The (key, title) of each bundle listed in a library page."""
        for items in rsc.find_json_values(flight, "bundleItems"):
            if isinstance(items, list):
                return [
                    (item["productEntitlementId"], item.get("title") or "")
                    for item in items
                    if isinstance(item, dict) and item.get("productEntitlementId")
                ]
        # Layout changed, fall back to any entitlement id in the data
        return [
            (key, "") for key in re.findall(r'"productEntitlementId":"([^"]+)"', flight)
        ]

    def _get_library_entries(self):
        """Return the (key, title) of every bundle in the library.

        The captured library page carries the whole library in its first
        response (the pages shown in the UI are client side). Further
        `?page=N` pages are still tried and the result de-duplicated, so a
        server side paginated library is not silently cut short.
        """
        entries = []
        seen = set()
        for page in range(1, MAX_LIBRARY_PAGES + 1):
            url = BASE_URL + "/home/library"
            if page > 1:
                url += "?page={}".format(page)
            try:
                flight, _ = self._get_page_flight(url)
            except requests.RequestException:
                if page == 1:
                    raise
                logger.debug("No library page {}".format(page))
                break

            if page == 1 and "bundleItems" not in flight:
                raise AuthenticationError(
                    "Unable to read the library, cookies missing or expired?"
                )

            new_entries = [e for e in self._library_entries(flight) if e[0] not in seen]
            if not new_entries:
                break
            seen.update(key for key, _ in new_entries)
            entries.extend(new_entries)
            logger.debug(
                "Library page {} added {} bundles".format(page, len(new_entries))
            )
        logger.info("Found {} bundles in the library".format(len(entries)))
        return entries

    def _get_purchase_keys(self):
        return [key for key, _ in self._get_library_entries()]

    def library(self):
        """Every bundle in the library, as Bundles with a key and a title but
        no items (that takes one request per bundle, see `bundle`)."""
        return [
            Bundle(key=key, title=title) for key, title in self._get_library_entries()
        ]

    def _get_bundle(self, bundle_id):
        url = "{}/home/library/{}".format(BASE_URL, bundle_id)
        flight, html = self._get_page_flight(url)
        for library_item in rsc.find_json_values(flight, "userLibraryItem"):
            if isinstance(library_item, dict):
                self._page_cache = (bundle_id, html)
                return library_item, html
        raise BundleNotFoundError(
            "Bundle page for {} has no library item".format(bundle_id)
        )

    def bundle(self, key):
        """One bundle with its items and their files. `key` is the last part
        of the bundle's library url."""
        library_item, _ = self._get_bundle(key)
        bundle = parse_bundle(library_item)
        bundle.key = key
        return bundle

    ###
    # Signed urls
    ###
    def _discover_action_id(self, html, page_url):
        chunk_paths = []
        for path in re.findall(r"/_next/static/[^\"'\s\\<>]+?\.js", html):
            if path not in chunk_paths:
                chunk_paths.append(path)
        pattern = re.compile(
            r'createServerReference\)?\(\s*"([0-9a-fA-F]+)"[^()]*?"{}"'.format(
                SIGNED_URLS_ACTION
            )
        )
        for path in chunk_paths:
            try:
                chunk = self._request(
                    self.public_session, "GET", urljoin(page_url, path)
                ).text
            except requests.RequestException:
                logger.debug("Could not load chunk {}".format(path))
                continue
            match = pattern.search(chunk)
            if match:
                logger.debug(
                    "Found {} action id {}".format(SIGNED_URLS_ACTION, match.group(1))
                )
                return match.group(1)
        raise SignedUrlError(
            "Could not find the {} action in the site's JS".format(SIGNED_URLS_ACTION)
        )

    def _call_signed_urls_action(self, action_id, bundle_url, entitlement_ids):
        r = self._request(
            self.session,
            "POST",
            bundle_url,
            data=json.dumps([entitlement_ids]),
            headers={
                "Next-Action": action_id,
                "Content-Type": "text/plain;charset=UTF-8",
                "Accept": "text/x-component",
                "Origin": BASE_URL,
                "Referer": bundle_url,
            },
        )
        result = rsc.parse_action_response(r.text)
        if result is None or result.get("ok") is not True:
            raise SignedUrlError("Signed url request was not accepted")
        data = result.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("signedUrls"), dict):
            raise SignedUrlError("Signed url response has no signedUrls")
        return data["signedUrls"]

    def _call_signed_urls_action_with_retry(self, action_id, bundle_url, ids):
        """The action sometimes answers "not accepted" once and then works, so
        try the same action id one more time before giving up on it."""
        try:
            return self._call_signed_urls_action(action_id, bundle_url, ids)
        except (SignedUrlError, requests.RequestException) as e:
            logger.info("Signed url request failed ({}), trying again".format(e))
            self._sleep_before_retry(0)
            return self._call_signed_urls_action(action_id, bundle_url, ids)

    def _get_signed_urls(self, bundle_id, bundle_html, entitlement_ids):
        """Return {downloadKey: {filename: signed_url}} for the entitlements."""
        bundle_url = "{}/home/library/{}".format(BASE_URL, bundle_id)
        if self._action_id is None:
            self._action_id = self._discover_action_id(bundle_html, bundle_url)

        try:
            by_machine = self._call_signed_urls_action_with_retry(
                self._action_id, bundle_url, entitlement_ids
            )
        except (SignedUrlError, requests.RequestException):
            if self._rediscovered:
                raise
            # The action id changes with each site deploy, find the current one
            self._rediscovered = True
            logger.info("Signed url request failed, looking for a new action id")
            old_id = self._action_id
            self._action_id = self._discover_action_id(bundle_html, bundle_url)
            if self._action_id == old_id:
                raise
            by_machine = self._call_signed_urls_action_with_retry(
                self._action_id, bundle_url, entitlement_ids
            )

        merged = {}
        for downloads in by_machine.values():
            if not isinstance(downloads, dict):
                continue
            for download_key, files in downloads.items():
                if isinstance(files, dict):
                    merged.setdefault(download_key, {}).update(files)
        return merged

    def signed_urls(self, bundle_key, item_ids):
        """Short-lived CDN links for the files of some items of a bundle, as
        {download_key: {file name: url}}. The links need no cookie."""
        cached_key, html = self._page_cache
        if cached_key != bundle_key:
            _, html = self._get_bundle(bundle_key)
        return self._get_signed_urls(bundle_key, html, list(item_ids))

    ###
    # Downloading
    ###
    def _remove_quietly(self, path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _download_with_retries(self, url, part_file, expected):
        """Download url to part_file, retrying what is worth retrying. Returns
        the result of `_download_file`, or None when it gave up."""
        for attempt in range(self.retries):
            try:
                return self._download_file(url, part_file, expected)
            except (Exception, KeyboardInterrupt) as e:
                if self.progress_bar:
                    # Do not overwrite the progress bar on next print
                    print()
                self._remove_quietly(part_file)
                if isinstance(e, KeyboardInterrupt):
                    sys.exit()
                retryable = not isinstance(e, PathEscapeError) and not (
                    isinstance(e, requests.HTTPError)
                    and e.response is not None
                    and e.response.status_code < 500
                    and e.response.status_code != 429
                )
                logger.error("Failed to download file {}: {}".format(part_file, e))
                if not retryable or attempt + 1 >= self.retries:
                    return None
                self._sleep_before_retry(attempt)
        return None

    def download_file(self, signed_url, dest, expected=None):
        """Download a signed url to `dest`, writing a `.part` file that is
        renamed once complete. `expected` is a File (or a dict with md5, sha1,
        size and filename) to compare the result with. Returns a dict with the
        md5, sha1, size and last_modified of what was written, or None if the
        download failed."""
        os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        part_file = dest + ".part"
        result = self._download_with_retries(signed_url, part_file, expected)
        if result is None:
            return None
        os.replace(part_file, dest)
        if self.progress_bar:
            print()
        return result

    def _download_file(self, url, part_file, wanted):
        """Download url to part_file (never sending Humble cookies).

        The transfer is verified against the response itself: the
        Content-Length and, when it is a plain md5, the ETag. Humble's catalog
        checksums and sizes are only compared afterwards, since they are stale
        for files that were re-uploaded. Returns the md5, sha1 and size of what
        was written and the Last-Modified value.
        """
        self._polite_wait()
        digests = {"md5": hashlib.md5(), "sha1": hashlib.sha1()}

        with self.public_session.get(url, stream=True, timeout=60) as product_r:
            product_r.raise_for_status()
            total_length = product_r.headers.get("content-length")
            total_length = int(total_length) if total_length else None
            # With a content-encoding the length is of the encoded body
            if product_r.headers.get("content-encoding"):
                total_length = None
            dl = 0
            with self._open_part_file(part_file) as outfile:
                for data in product_r.iter_content(chunk_size=65536):
                    dl += len(data)
                    outfile.write(data)
                    for digest in digests.values():
                        digest.update(data)
                    self._show_progress(dl, total_length)

            if total_length is not None and dl < total_length:
                raise ValueError("Download did not complete")
            if total_length is not None and dl > total_length:
                logger.warning("Downloaded more content than expected")

            actual = {a: d.hexdigest() for a, d in digests.items()}
            actual["size"] = dl
            etag = _plain_md5_etag(product_r.headers.get("ETag"))
            if (
                etag
                and not product_r.headers.get("content-encoding")
                and etag != actual["md5"]
            ):
                raise ValueError(
                    "Transfer corrupted, md5 {} does not match the ETag {}".format(
                        actual["md5"], etag
                    )
                )
            actual["last_modified"] = product_r.headers.get("Last-Modified")

        self._compare_with_catalog(wanted, actual)
        return actual

    def _open_part_file(self, part_file):
        """Open the file a download is written to, refusing to write through a
        symlink that was left (or planted) where the file should go."""
        if os.path.islink(part_file):
            raise PathEscapeError("Refusing to write through a symlink")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        try:
            return os.fdopen(os.open(part_file, flags, 0o666), "wb")
        except OSError:
            if os.path.islink(part_file):
                raise PathEscapeError("Refusing to write through a symlink")
            raise

    def _compare_with_catalog(self, wanted, actual):
        if wanted is None:
            return
        if isinstance(wanted, File):
            wanted = {**asdict(wanted), "filename": wanted.name}
        mismatches = []
        for algorithm in ("md5", "sha1"):
            expected = _catalog_digest(wanted.get(algorithm), algorithm)
            if expected and expected != actual[algorithm]:
                mismatches.append(
                    "{} (catalog {}, file {})".format(
                        algorithm, wanted[algorithm], actual[algorithm]
                    )
                )
        if isinstance(wanted.get("size"), int) and wanted["size"] != actual["size"]:
            mismatches.append(
                "size (catalog {}, file {})".format(wanted["size"], actual["size"])
            )
        if not mismatches:
            return
        message = "{} differs from Humble's catalog: {}".format(
            wanted.get("filename", "file"), ", ".join(mismatches)
        )
        if self.strict_checksums:
            raise ValueError("checksum mismatch, " + message)
        self.warnings.append(message)
        logger.warning(
            message + ". The download completed, so the file is kept; "
            "the catalog is probably stale"
        )

    def _show_progress(self, dl, total_length):
        if not self.progress_bar:
            return
        if total_length is None:
            print("\t{dl}".format(dl=dl), end="\r")
            return
        pb_width = 50
        done = int(pb_width * dl / total_length)
        print(
            "\t{percent}% [{filler}{space}]".format(
                percent=int(done * (100 / pb_width)),
                filler="=" * min(max(done, 0), pb_width),
                space=" " * min(max((pb_width - done), 0), pb_width),
            ),
            end="\r",
        )
