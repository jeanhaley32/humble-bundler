import os
import re
import sys
import json
import time
import hashlib
import logging
import datetime
import requests
import http.cookiejar
from urllib.parse import urljoin

from . import rsc

logger = logging.getLogger(__name__)

BASE_URL = "https://www.humblebundle.com"
HUMBLE_DOMAIN = "humblebundle.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0 "
    "humblebundle-downloader"
)
SIGNED_URLS_ACTION = "getSignedUrlsForEntitlements"
# Safety net for the defensive library pagination
MAX_LIBRARY_PAGES = 50
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
CACHE_DATE_FORMAT = "%a, %d %b %Y %H:%M:%S %Z"


class AuthenticationError(Exception):
    """The cookies are missing, malformed, or the session is not logged in"""


class SignedUrlError(Exception):
    """The signed url server action failed or returned something unexpected"""


def _clean_name(dirty_str):
    allowed_chars = (" ", "_", ".", "-", "[", "]")
    clean = []
    for c in dirty_str.replace("+", "_").replace(":", " -"):
        if c.isalpha() or c.isdigit() or c in allowed_chars:
            clean.append(c)

    return "".join(clean).strip().rstrip(".")


def _is_humble_domain(domain):
    domain = domain.lstrip(".").lower()
    return domain == HUMBLE_DOMAIN or domain.endswith("." + HUMBLE_DOMAIN)


def parse_cookie_string(raw):
    """Parse a raw cookie string like "name=value; name2=value2" into a list
    of (name, value) pairs. A leading "Cookie:" header name is tolerated."""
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
            raise AuthenticationError(
                "Cookie '{}' is not in the form name=value. Pass the full "
                "ory_session cookie, e.g. 'ory_session_xxxx=VALUE'".format(name or part)
            )
        pairs.append((name, value.strip()))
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


class DownloadLibrary:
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
    ):
        self.library_path = library_path
        self.progress_bar = progress_bar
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
        self.delay = delay
        self.retries = max(1, retries)
        self.retry_backoff = retry_backoff
        self.strict_checksums = strict_checksums

        self._last_request = None
        self._action_id = None
        self._rediscovered = False

        # The cookies live in this session's jar and are scoped to
        # humblebundle.com, so they are only sent there.
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        # Everything that is not the Humble site itself (the signed cdn urls,
        # the static JS chunks) goes through a session that has no cookies.
        self.public_session = requests.Session()
        self.public_session.headers["User-Agent"] = USER_AGENT

        if cookie_path:
            self._load_cookie_file(cookie_path)
        elif cookie_auth:
            self._set_cookies(parse_cookie_string(cookie_auth))

    ###
    # Auth
    ###
    def _set_cookies(self, pairs):
        if not pairs:
            raise AuthenticationError("No cookies were given")
        for name, value in pairs:
            self.session.cookies.set_cookie(_humble_cookie(name, value))

    def _load_cookie_file(self, cookie_path):
        try:
            cookie_jar = http.cookiejar.MozillaCookieJar(cookie_path)
            cookie_jar.load(ignore_discard=True, ignore_expires=True)
        except http.cookiejar.LoadError:
            # Not a Netscape file, treat it as a raw "name=value; ..." string
            with open(cookie_path, "r") as f:
                self._set_cookies(parse_cookie_string(f.read()))
            return

        kept = 0
        for cookie in cookie_jar:
            if _is_humble_domain(cookie.domain):
                self.session.cookies.set_cookie(cookie)
                kept += 1
            else:
                logger.debug("Ignoring cookie for {}".format(cookie.domain))
        if kept == 0:
            raise AuthenticationError(
                "No {} cookies found in {}".format(HUMBLE_DOMAIN, cookie_path)
            )

    def _check_logged_in(self):
        r = self._request(self.session, "GET", BASE_URL + "/user/settings")
        match = re.search(r'"logged_in"\s*:\s*(true|false)', r.text)
        if match and match.group(1) == "false":
            raise AuthenticationError(
                "Not logged in. The ory_session cookie is missing, wrong, or has "
                "expired. Log in again in your browser and copy a fresh cookie."
            )
        if match is None:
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
    def start(self):
        self.cache_file = os.path.join(self.library_path, ".cache.json")
        self.cache_data = self._load_cache_data(self.cache_file)

        if self.trove is True:
            logger.error(
                "The Humble Trove is not supported since the Humble Bundle "
                "site was rebuilt"
            )
            return

        self._check_logged_in()
        self.purchase_keys = (
            self.purchase_keys if self.purchase_keys else self._get_purchase_keys()
        )
        for bundle_id in self.purchase_keys:
            try:
                self._process_bundle(bundle_id)
            except (requests.RequestException, SignedUrlError, ValueError):
                logger.exception("Failed to process bundle {}".format(bundle_id))

    def _get_page_flight(self, url):
        r = self._request(self.session, "GET", url)
        return rsc.flight_text(r.text), r.text

    def _library_ids(self, flight):
        for items in rsc.find_json_values(flight, "bundleItems"):
            if isinstance(items, list):
                return [
                    item["productEntitlementId"]
                    for item in items
                    if isinstance(item, dict) and item.get("productEntitlementId")
                ]
        # Layout changed, fall back to any entitlement id in the data
        return re.findall(r'"productEntitlementId":"([^"]+)"', flight)

    def _get_purchase_keys(self):
        """Return the ids of every bundle in the library.

        The captured library page carries the whole library in its first
        response (the pages shown in the UI are client side). Further
        `?page=N` pages are still tried and the result de-duplicated, so a
        server side paginated library is not silently cut short.
        """
        ids = []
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

            new_ids = [i for i in self._library_ids(flight) if i not in seen]
            if not new_ids:
                break
            seen.update(new_ids)
            ids.extend(new_ids)
            logger.debug("Library page {} added {} bundles".format(page, len(new_ids)))
        logger.info("Found {} bundles in the library".format(len(ids)))
        return ids

    def _get_bundle(self, bundle_id):
        url = "{}/home/library/{}".format(BASE_URL, bundle_id)
        flight, html = self._get_page_flight(url)
        for library_item in rsc.find_json_values(flight, "userLibraryItem"):
            if isinstance(library_item, dict):
                return library_item, html
        raise ValueError("Bundle page for {} has no library item".format(bundle_id))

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

    ###
    # Processing
    ###
    def _file_name(self, web_name):
        name = web_name.split("?")[0].split("/")[-1].strip()
        if name in ("", ".", ".."):
            return None
        return name

    def _wanted_files(self, bundle_id, bundle_title, item):
        """List the files of a library item that should be downloaded."""
        item_title = _clean_name(item.get("title") or "") or item["id"]
        downloads = item.get("downloads")
        if not isinstance(downloads, list):
            logger.info(
                "No downloads: {}/{}".format(bundle_title, item_title),
            )
            return []

        wanted = []
        for download in downloads:
            platform = download.get("platform", "")
            if self._should_download_platform(platform) is False:
                logger.info(
                    "Skipping {platform} for {product_title}".format(
                        platform=platform, product_title=item_title
                    )
                )
                continue

            for file_struct in download.get("downloadStruct") or []:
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
        bundle_title = _clean_name(library_item.get("title") or "") or bundle_id
        logger.info("Checking bundle: " + str(bundle_title))

        entitlements = library_item.get("entitlements") or {}
        items = entitlements.get("downloads")
        if not isinstance(items, list):
            return

        to_download = []
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            for wanted in self._wanted_files(bundle_id, bundle_title, item):
                needed, is_update = self._needs_download(wanted)
                if needed:
                    wanted["is_update"] = is_update
                    to_download.append(wanted)

        if not to_download:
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
                except (SignedUrlError, requests.RequestException):
                    logger.exception("Failed to sign urls for item {}".format(item_id))
                    continue
                for download_key, files in extra.items():
                    signed.setdefault(download_key, {}).update(files)

        for wanted in to_download:
            url = signed.get(wanted["download_key"], {}).get(wanted["web_name"])
            if url is None:
                logger.error(
                    "No signed url for {}/{}".format(
                        wanted["item_title"], wanted["filename"]
                    )
                )
                continue
            try:
                self._download_wanted(wanted, url)
            except Exception:
                logger.exception("Failed to download {}".format(wanted["filename"]))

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
        os.makedirs(wanted["folder"], exist_ok=True)
        local_file = os.path.join(wanted["folder"], wanted["filename"])
        part_file = local_file + ".part"

        logger.info("Downloading: {local_filename}".format(local_filename=local_file))
        result = None
        for attempt in range(self.retries):
            try:
                result = self._download_file(url, part_file, wanted)
                break
            except (Exception, KeyboardInterrupt) as e:
                if self.progress_bar:
                    # Do not overwrite the progress bar on next print
                    print()
                self._remove_quietly(part_file)
                if isinstance(e, KeyboardInterrupt):
                    sys.exit()
                retryable = not (
                    isinstance(e, requests.HTTPError)
                    and e.response is not None
                    and e.response.status_code < 500
                    and e.response.status_code != 429
                )
                logger.error("Failed to download file {}: {}".format(local_file, e))
                if not retryable or attempt + 1 >= self.retries:
                    return False
                self._sleep_before_retry(attempt)

        if wanted.get("is_update"):
            self._rename_old_file(local_file, self._old_file_date(wanted["cache_key"]))
        os.replace(part_file, local_file)
        if self.progress_bar:
            print()
        self._update_cache_data(
            wanted["cache_key"],
            self._file_info(wanted, result["last_modified"], result),
        )
        return True

    def _remove_quietly(self, path):
        try:
            os.remove(path)
        except OSError:
            pass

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
            with open(part_file, "wb") as outfile:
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

    def _compare_with_catalog(self, wanted, actual):
        mismatches = []
        for algorithm in ("md5", "sha1"):
            if wanted[algorithm] and wanted[algorithm].lower() != actual[algorithm]:
                mismatches.append(
                    "{} (catalog {}, file {})".format(
                        algorithm, wanted[algorithm], actual[algorithm]
                    )
                )
        if isinstance(wanted["size"], int) and wanted["size"] != actual["size"]:
            mismatches.append(
                "size (catalog {}, file {})".format(wanted["size"], actual["size"])
            )
        if not mismatches:
            return
        message = "{} differs from Humble's catalog: {}".format(
            wanted["filename"], ", ".join(mismatches)
        )
        if self.strict_checksums:
            raise ValueError("checksum mismatch, " + message)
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

    ###
    # Cache
    ###
    def _update_cache_data(self, cache_file_key, file_info):
        self.cache_data[cache_file_key] = file_info
        # Update cache file with newest data so if the script
        # quits it can keep track of the progress
        # Note: Only safe because of single thread,
        # need to change if refactor to multi threading
        os.makedirs(os.path.dirname(self.cache_file) or ".", exist_ok=True)
        tmp_file = self.cache_file + ".tmp"
        with open(tmp_file, "w") as outfile:
            json.dump(
                self.cache_data,
                outfile,
                sort_keys=True,
                indent=4,
            )
        os.replace(tmp_file, self.cache_file)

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
