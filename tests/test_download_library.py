import json
import logging
import os

import pytest

from humblebundle_downloader import download_library
from humblebundle_downloader.download_library import (
    AuthenticationError,
    DownloadLibrary,
    parse_cookie_string,
)
from tests import fakes
from tests.fakes import FakeSite, make_id, library_html

SESSION_COOKIE = "ory_session_synthetic=SYNTHETIC-VALUE%3D%3D"

BUNDLE_A = make_id("1000", 1)
BUNDLE_B = make_id("1000", 2)
ITEM_A1 = make_id("2000", 1)
ITEM_A2 = make_id("2000", 2)
ITEM_B1 = make_id("2000", 3)

PDF = b"%PDF synthetic pdf bytes" * 50
EPUB = b"PK synthetic epub bytes" * 40
MP3 = b"ID3 synthetic audio bytes" * 60


def new_dl(tmp_path, cookie=SESSION_COOKIE, **kwargs):
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("retry_backoff", 0)
    return DownloadLibrary(str(tmp_path / "lib"), cookie_auth=cookie, **kwargs)


@pytest.fixture
def site():
    site = FakeSite()
    site.library_pages[1] = library_html([BUNDLE_A, BUNDLE_B])
    site.add_bundle(
        BUNDLE_A,
        "Synthetic: Bundle A",
        [
            (
                ITEM_A1,
                "Book One",
                "ebook",
                "book_one_ebook",
                {"book-one.pdf": PDF, "book-one.epub": EPUB},
            ),
            (ITEM_A2, "Album", "audio", "album_audio", {"album.mp3": MP3}),
        ],
    )
    site.add_bundle(
        BUNDLE_B,
        "Synthetic Bundle B",
        [
            (
                ITEM_B1,
                "Book Two",
                "ebook",
                "book_two_ebook",
                {"book-two.pdf": PDF + b"2"},
            )
        ],
    )
    return site


def run(dl, site):
    fakes.attach(dl, site)
    dl.start()
    return dl


def lib_files(tmp_path):
    root = tmp_path / "lib"
    found = []
    for dirpath, _, names in os.walk(root):
        for name in names:
            found.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted(found)


###
# Auth and cookies
###
def test_parse_cookie_string():
    assert parse_cookie_string("a=1; b=x=y==; ") == [("a", "1"), ("b", "x=y==")]
    assert parse_cookie_string("Cookie: a=1") == [("a", "1")]


def test_parse_cookie_string_requires_name_and_value():
    with pytest.raises(AuthenticationError):
        parse_cookie_string("JUSTAVALUE")
    with pytest.raises(AuthenticationError):
        parse_cookie_string("=novalue")


def test_session_flag_rejects_bare_value(tmp_path):
    with pytest.raises(AuthenticationError):
        new_dl(tmp_path, cookie="BAREVALUE")


def test_cookie_sent_to_humble_but_never_to_cdn(tmp_path, site):
    run(new_dl(tmp_path), site)

    humble = site.humble_requests()
    assert humble
    assert all(SESSION_COOKIE in r.headers.get("Cookie", "") for r in humble)
    assert site.cdn_requests()
    for r in site.cdn_requests():
        assert "Cookie" not in r.headers
    assert [r for r in site.requests if "/_next/static/" in r.url]
    for r in site.requests:
        if "/_next/static/" in r.url:
            assert "Cookie" not in r.headers


def test_session_has_no_global_cookie_header(tmp_path):
    dl = new_dl(tmp_path)
    assert "cookie" not in {k.lower() for k in dl.session.headers}
    assert "cookie" not in {k.lower() for k in dl.public_session.headers}


def test_cookie_file_netscape_keeps_only_humble_cookies(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".humblebundle.com\tTRUE\t/\tTRUE\t0\tory_session_synthetic\tNETSCAPE-VALUE\n"
        "www.humblebundle.com\tFALSE\t/\tTRUE\t0\tother\tx\n"
        ".example.org\tTRUE\t/\tTRUE\t0\ttracker\tsecret\n"
    )
    dl = DownloadLibrary(str(tmp_path / "lib"), cookie_path=str(cookie_file))
    assert sorted(c.name for c in dl.session.cookies) == [
        "ory_session_synthetic",
        "other",
    ]


def test_cookie_file_with_only_foreign_cookies_fails(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".example.org\tTRUE\t/\tTRUE\t0\ttracker\tsecret\n"
    )
    with pytest.raises(AuthenticationError):
        DownloadLibrary(str(tmp_path / "lib"), cookie_path=str(cookie_file))


def test_cookie_file_raw_string(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("ory_session_synthetic=RAW; csrf=abc\n")
    dl = DownloadLibrary(str(tmp_path / "lib"), cookie_path=str(cookie_file))
    assert {c.name: c.value for c in dl.session.cookies} == {
        "ory_session_synthetic": "RAW",
        "csrf": "abc",
    }
    assert all(c.domain == ".humblebundle.com" for c in dl.session.cookies)


def test_logged_out_fails_clearly(tmp_path, site):
    site.logged_in = False
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    with pytest.raises(AuthenticationError, match="Not logged in"):
        dl.start()
    assert not any("/home/library" in r.url for r in site.requests)


def test_library_without_data_fails_clearly(tmp_path, site):
    site.library_pages[1] = "<html>please log in</html>"
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    with pytest.raises(AuthenticationError, match="library"):
        dl.start()


###
# Library listing
###
def test_library_ids_from_first_page_and_stops_when_page_two_adds_nothing(
    tmp_path, site
):
    site.library_pages[2] = site.library_pages[1]
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    assert dl._get_purchase_keys() == [BUNDLE_A, BUNDLE_B]


def test_library_follows_extra_pages_and_dedupes(tmp_path, site):
    extra = make_id("1000", 3)
    site.library_pages[2] = library_html([BUNDLE_B, extra])
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    assert dl._get_purchase_keys() == [BUNDLE_A, BUNDLE_B, extra]


def test_explicit_keys_skip_library_listing(tmp_path, site):
    run(new_dl(tmp_path, purchase_keys=[BUNDLE_B]), site)
    assert not any(r.url.endswith("/home/library") for r in site.requests)
    assert lib_files(tmp_path) == [
        ".cache.json",
        os.path.join("Synthetic Bundle B", "Book Two", "book-two.pdf"),
    ]


###
# Downloading
###
def test_downloads_library_layout_and_cache(tmp_path, site):
    run(new_dl(tmp_path), site)

    assert lib_files(tmp_path) == sorted(
        [
            ".cache.json",
            os.path.join("Synthetic - Bundle A", "Book One", "book-one.pdf"),
            os.path.join("Synthetic - Bundle A", "Book One", "book-one.epub"),
            os.path.join("Synthetic - Bundle A", "Album", "album.mp3"),
            os.path.join("Synthetic Bundle B", "Book Two", "book-two.pdf"),
        ]
    )
    pdf = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One" / "book-one.pdf"
    assert pdf.read_bytes() == PDF

    cache = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    assert sorted(cache) == sorted(
        [
            ITEM_A1 + ":book-one.pdf",
            ITEM_A1 + ":book-one.epub",
            ITEM_A2 + ":album.mp3",
            ITEM_B1 + ":book-two.pdf",
        ]
    )
    assert cache[ITEM_A1 + ":book-one.pdf"]["md5"] == fakes.sha(PDF)


def test_signed_urls_requested_once_per_bundle_with_batched_ids(tmp_path, site):
    run(new_dl(tmp_path), site)

    assert site.post_bodies == [[ITEM_A1, ITEM_A2], [ITEM_B1]]
    posts = [r for r in site.requests if r.method == "POST"]
    assert [r.url.rsplit("/", 1)[-1] for r in posts] == [BUNDLE_A, BUNDLE_B]
    for post in posts:
        assert post.headers["Next-Action"] == fakes.ACTION_ID
        assert post.headers["Accept"] == "text/x-component"
        assert post.headers["Content-Type"] == "text/plain;charset=UTF-8"
    assert json.loads(posts[0].body) == [[ITEM_A1, ITEM_A2]]


def test_action_id_is_discovered_once_and_cached(tmp_path, site):
    run(new_dl(tmp_path), site)
    chunk_fetches = [r for r in site.requests if "/_next/static/" in r.url]
    assert len(chunk_fetches) == 2  # a.js (no action) and b.js (has it), once


def test_second_run_downloads_nothing(tmp_path, site):
    run(new_dl(tmp_path), site)
    before = len(site.cdn_requests())
    posts_before = len(site.post_bodies)

    run(new_dl(tmp_path), site)
    assert len(site.cdn_requests()) == before
    assert len(site.post_bodies) == posts_before


def test_no_part_files_left_behind(tmp_path, site):
    run(new_dl(tmp_path), site)
    assert not [f for f in lib_files(tmp_path) if f.endswith(".part")]


def test_torrents_skipped_by_default_and_fetched_on_request(tmp_path, site):
    run(new_dl(tmp_path), site)
    assert not [f for f in lib_files(tmp_path) if f.endswith(".torrent")]

    run(new_dl(tmp_path / "t", torrents=True), site)
    torrents = [f for f in lib_files(tmp_path / "t") if f.endswith(".torrent")]
    assert len(torrents) == 4


def test_platform_filter(tmp_path, site):
    run(new_dl(tmp_path, platform_include=["audio"]), site)
    assert lib_files(tmp_path) == sorted(
        [
            ".cache.json",
            os.path.join("Synthetic - Bundle A", "Album", "album.mp3"),
        ]
    )
    # Bundle B has nothing wanted, so it is never signed
    assert site.post_bodies == [[ITEM_A2]]


def test_ext_include_and_exclude(tmp_path, site):
    run(new_dl(tmp_path / "inc", ext_include=["EPUB"]), site)
    assert [f for f in lib_files(tmp_path / "inc") if f != ".cache.json"] == [
        os.path.join("Synthetic - Bundle A", "Book One", "book-one.epub")
    ]

    run(new_dl(tmp_path / "exc", ext_exclude=["pdf", "epub"]), site)
    assert [f for f in lib_files(tmp_path / "exc") if f != ".cache.json"] == [
        os.path.join("Synthetic - Bundle A", "Album", "album.mp3")
    ]


def test_checksum_mismatch_is_not_kept_or_cached(tmp_path, site, caplog):
    site.cdn_overrides["album.mp3"] = (200, b"corrupted")
    with caplog.at_level(logging.ERROR):
        run(new_dl(tmp_path, retries=2, strict_checksums=True), site)

    names = lib_files(tmp_path)
    assert not [f for f in names if "album" in f]
    cache = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    assert ITEM_A2 + ":album.mp3" not in cache
    assert "checksum mismatch" in caplog.text
    # It was retried
    assert len([r for r in site.cdn_requests() if "album.mp3" in r.url]) == 2


def test_download_error_status_does_not_abort_the_rest(tmp_path, site):
    site.cdn_overrides["book-one.pdf"] = (403, b"expired")
    run(new_dl(tmp_path), site)

    names = lib_files(tmp_path)
    assert os.path.join("Synthetic - Bundle A", "Book One", "book-one.epub") in names
    assert os.path.join("Synthetic Bundle B", "Book Two", "book-two.pdf") in names
    assert not [f for f in names if f.endswith("book-one.pdf")]
    # 403 is not retried
    assert len([r for r in site.cdn_requests() if "book-one.pdf" in r.url]) == 1


def test_server_errors_are_retried(tmp_path, site):
    statuses = iter([503, 503])
    original = site.serve_cdn

    def flaky(request, url):
        if "album.mp3" in url:
            status = next(statuses, None)
            if status:
                return site.respond(request, status, "")
        return original(request, url)

    site.serve_cdn = flaky
    run(new_dl(tmp_path, retries=3), site)
    assert os.path.join("Synthetic - Bundle A", "Album", "album.mp3") in lib_files(
        tmp_path
    )


def test_existing_file_with_matching_checksum_is_adopted_without_download(
    tmp_path, site
):
    folder = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One"
    folder.mkdir(parents=True)
    (folder / "book-one.pdf").write_bytes(PDF)

    run(new_dl(tmp_path), site)
    assert not [r for r in site.cdn_requests() if "book-one.pdf" in r.url]
    cache = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    assert ITEM_A1 + ":book-one.pdf" in cache
    # The pdf was not asked for, the epub next to it was
    assert site.post_bodies[0] == [ITEM_A1, ITEM_A2]


def test_existing_file_with_wrong_content_is_replaced(tmp_path, site):
    folder = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One"
    folder.mkdir(parents=True)
    (folder / "book-one.pdf").write_bytes(b"truncated")

    run(new_dl(tmp_path), site)
    assert (folder / "book-one.pdf").read_bytes() == PDF


def test_update_renames_old_file_when_checksum_changed(tmp_path, site):
    run(new_dl(tmp_path), site)

    new_pdf = PDF + b" second edition"
    site.files["book-one.pdf"] = new_pdf
    built = [
        fakes.make_item(
            ITEM_A1,
            "Book One",
            "ebook",
            "book_one_ebook",
            {"book-one.pdf": new_pdf, "book-one.epub": EPUB},
        ),
        fakes.make_item(ITEM_A2, "Album", "audio", "album_audio", {"album.mp3": MP3}),
    ]
    site.bundles[BUNDLE_A] = fakes.bundle_html(
        BUNDLE_A,
        "Synthetic: Bundle A",
        built,
        chunk_paths=("/_next/static/chunks/a.js", "/_next/static/chunks/b.js"),
    )

    run(new_dl(tmp_path, update=True), site)

    folder = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One"
    assert (folder / "book-one.pdf").read_bytes() == new_pdf
    old = [
        n
        for n in os.listdir(folder)
        if n.startswith("book-one_") and n.endswith(".pdf")
    ]
    assert len(old) == 1
    assert (folder / old[0]).read_bytes() == PDF
    # Unchanged files were left alone
    assert [n for n in os.listdir(folder) if "epub" in n] == ["book-one.epub"]


def test_update_without_flag_ignores_changed_checksum(tmp_path, site):
    run(new_dl(tmp_path), site)
    cdn_before = len(site.cdn_requests())
    site.bundles[BUNDLE_A] = fakes.bundle_html(
        BUNDLE_A,
        "Synthetic: Bundle A",
        [
            fakes.make_item(
                ITEM_A1,
                "Book One",
                "ebook",
                "book_one_ebook",
                {"book-one.pdf": PDF + b"x", "book-one.epub": EPUB},
            ),
            fakes.make_item(
                ITEM_A2, "Album", "audio", "album_audio", {"album.mp3": MP3}
            ),
        ],
        chunk_paths=("/_next/static/chunks/b.js",),
    )
    run(new_dl(tmp_path), site)
    assert len(site.cdn_requests()) == cdn_before


###
# Server action id
###
def test_stale_action_id_is_rediscovered_once(tmp_path, site):
    new_id = "5a" * 21
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    dl._action_id = fakes.STALE_ACTION_ID
    site.current_action_id = new_id
    site.chunks["/_next/static/chunks/b.js"] = fakes.chunk_js(new_id)

    dl.start()

    assert dl._action_id == new_id
    assert os.path.join("Synthetic Bundle B", "Book Two", "book-two.pdf") in lib_files(
        tmp_path
    )
    used = [r.headers["Next-Action"] for r in site.requests if r.method == "POST"]
    # The stale id is tried twice (plain retry) before looking for a new one
    assert used == [fakes.STALE_ACTION_ID, fakes.STALE_ACTION_ID, new_id, new_id]


def test_action_that_keeps_failing_gives_up_after_one_rediscovery(tmp_path, site):
    site.current_action_id = "never-matches"
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    dl.start()

    assert lib_files(tmp_path) == []  # nothing downloaded, nothing crashed
    posts = [r for r in site.requests if r.method == "POST"]
    # Each bundle gets a plain retry. Only the first failure triggers a
    # rediscovery, which finds the same id again, so nothing new to retry with.
    assert len(posts) == 4
    chunk_fetches = [r for r in site.requests if "/_next/static/" in r.url]
    assert len(chunk_fetches) == 4  # two chunks, discovered twice


def test_missing_action_in_js_is_reported(tmp_path, site):
    site.chunks["/_next/static/chunks/b.js"] = "let nothing=1;"
    dl = new_dl(tmp_path)
    fakes.attach(dl, site)
    dl.start()
    assert lib_files(tmp_path) == []


def test_item_missing_from_batch_is_requested_on_its_own(tmp_path, site):
    site.omit_from_batch = {ITEM_A2}
    run(new_dl(tmp_path), site)

    assert site.post_bodies == [[ITEM_A1, ITEM_A2], [ITEM_A2], [ITEM_B1]]
    assert os.path.join("Synthetic - Bundle A", "Album", "album.mp3") in lib_files(
        tmp_path
    )


###
# Filters
###
def test_include_logic_has_values():
    dl = DownloadLibrary("fake_library_path", ext_include=["pdf", "EPub"])
    assert dl._should_download_file_by_ext("a.pdf") is True
    assert dl._should_download_file_by_ext("a.df") is False
    assert dl._should_download_file_by_ext("a.ePub") is True
    assert dl._should_download_file_by_ext("a.mobi") is False


def test_include_and_exclude_logic_empty():
    for kwargs in ({"ext_include": []}, {"ext_exclude": []}, {}):
        dl = DownloadLibrary("fake_library_path", **kwargs)
        assert dl._should_download_file_by_ext("a.pdf") is True
        assert dl._should_download_file_by_ext("a.mobi") is True


def test_exclude_logic_has_values():
    dl = DownloadLibrary("fake_library_path", ext_exclude=["pdf", "EPub"])
    assert dl._should_download_file_by_ext("a.pdf") is False
    assert dl._should_download_file_by_ext("a.df") is True
    assert dl._should_download_file_by_ext("a.ePub") is False


@pytest.mark.parametrize("platforms", [None, [], ["all"]])
def test_download_platform_filter_everything(platforms):
    dl = DownloadLibrary("fake_library_path", platform_include=platforms)
    assert dl._should_download_platform("ebook") is True
    assert dl._should_download_platform("audio") is True


def test_download_platform_filter_audio():
    dl = DownloadLibrary("fake_library_path", platform_include=["Audio"])
    assert dl._should_download_platform("ebook") is False
    assert dl._should_download_platform("audio") is True


def test_trove_is_reported_unsupported_without_requests(tmp_path, site, caplog):
    with caplog.at_level(logging.ERROR):
        run(new_dl(tmp_path, trove=True), site)
    assert "not supported" in caplog.text
    assert site.requests == []


def test_file_name_cannot_escape_the_folder(tmp_path):
    dl = new_dl(tmp_path)
    assert dl._file_name("../../evil.pdf") == "evil.pdf"
    assert dl._file_name("dir/x.pdf?sig=1") == "x.pdf"
    assert dl._file_name("..") is None
    assert download_library.BASE_URL.startswith("https://www.humblebundle.com")


###
# Signed url retry
###
def test_not_accepted_signed_url_request_is_retried_with_the_same_action_id(
    tmp_path, site
):
    site.fail_next_posts = 1
    run(new_dl(tmp_path), site)

    posts = [r for r in site.requests if r.method == "POST"]
    assert [r.headers["Next-Action"] for r in posts] == [fakes.ACTION_ID] * 3
    assert len(lib_files(tmp_path)) == 5
    # No rediscovery: the two chunks were only fetched for the first discovery
    assert len([r for r in site.requests if "/_next/static/" in r.url]) == 2


###
# Checksums and transfer integrity
###
STALE_BODY = b"re-uploaded epub bytes" * 30


def stale_book(site):
    """The CDN serves a file that is not what the catalog describes."""
    site.cdn_overrides["book-one.epub"] = (200, STALE_BODY)


def test_catalog_mismatch_warns_but_keeps_the_file(tmp_path, site, caplog):
    stale_book(site)
    with caplog.at_level(logging.WARNING):
        run(new_dl(tmp_path), site)

    path = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One" / "book-one.epub"
    assert path.read_bytes() == STALE_BODY
    assert "differs from Humble's catalog" in caplog.text
    assert "md5" in caplog.text and "size" in caplog.text
    # No retry for a catalog mismatch
    assert len([r for r in site.cdn_requests() if "book-one.epub" in r.url]) == 1


def test_catalog_mismatch_caches_the_actual_md5(tmp_path, site):
    stale_book(site)
    run(new_dl(tmp_path), site)

    cache = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    entry = cache[ITEM_A1 + ":book-one.epub"]
    assert entry["md5"] == fakes.sha(STALE_BODY)
    assert entry["sha1"] == fakes.sha(STALE_BODY, "sha1")
    assert entry["catalog_md5"] == fakes.sha(EPUB)


def test_update_does_not_redownload_a_file_with_a_stale_catalog(tmp_path, site):
    stale_book(site)
    run(new_dl(tmp_path), site)
    before = len([r for r in site.cdn_requests() if "book-one.epub" in r.url])

    run(new_dl(tmp_path, update=True), site)
    after = len([r for r in site.cdn_requests() if "book-one.epub" in r.url])
    assert after == before


def test_update_redownloads_when_the_catalog_changes_after_a_stale_download(
    tmp_path, site
):
    stale_book(site)
    run(new_dl(tmp_path), site)

    newer = EPUB + b" third upload"
    site.cdn_overrides.pop("book-one.epub")
    site.files["book-one.epub"] = newer
    site.bundles[BUNDLE_A] = fakes.bundle_html(
        BUNDLE_A,
        "Synthetic: Bundle A",
        [
            fakes.make_item(
                ITEM_A1,
                "Book One",
                "ebook",
                "book_one_ebook",
                {"book-one.pdf": PDF, "book-one.epub": newer},
            ),
            fakes.make_item(
                ITEM_A2, "Album", "audio", "album_audio", {"album.mp3": MP3}
            ),
        ],
        chunk_paths=("/_next/static/chunks/b.js",),
    )
    run(new_dl(tmp_path, update=True), site)

    folder = tmp_path / "lib" / "Synthetic - Bundle A" / "Book One"
    assert (folder / "book-one.epub").read_bytes() == newer
    old = [n for n in os.listdir(folder) if n.startswith("book-one_")]
    assert len(old) == 1 and (folder / old[0]).read_bytes() == STALE_BODY


def test_strict_checksums_restores_failure_on_catalog_mismatch(tmp_path, site, caplog):
    stale_book(site)
    with caplog.at_level(logging.ERROR):
        run(new_dl(tmp_path, strict_checksums=True, retries=2), site)

    assert not [f for f in lib_files(tmp_path) if "book-one.epub" in f]
    assert "checksum mismatch" in caplog.text
    assert len([r for r in site.cdn_requests() if "book-one.epub" in r.url]) == 2
    cache = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    assert ITEM_A1 + ":book-one.epub" not in cache


def test_etag_that_is_a_plain_md5_must_match_the_transfer(tmp_path, site, caplog):
    wrong = '"{}"'.format("0" * 32)
    site.cdn_overrides["book-one.epub"] = (200, EPUB, {"ETag": wrong})
    with caplog.at_level(logging.ERROR):
        run(new_dl(tmp_path, retries=2), site)

    assert not [f for f in lib_files(tmp_path) if "book-one.epub" in f]
    assert "ETag" in caplog.text
    assert len([r for r in site.cdn_requests() if "book-one.epub" in r.url]) == 2


def test_matching_etag_is_accepted_even_when_the_catalog_is_stale(tmp_path, site):
    etag = '"{}"'.format(fakes.sha(STALE_BODY))
    site.cdn_overrides["book-one.epub"] = (200, STALE_BODY, {"ETag": etag})
    run(new_dl(tmp_path), site)
    assert [f for f in lib_files(tmp_path) if "book-one.epub" in f]


def test_multipart_etag_is_not_treated_as_an_md5(tmp_path, site):
    site.cdn_overrides["book-one.epub"] = (
        200,
        EPUB,
        {"ETag": '"{}-12"'.format("a" * 32)},
    )
    run(new_dl(tmp_path), site)
    assert [f for f in lib_files(tmp_path) if "book-one.epub" in f]


def test_truncated_transfer_fails_against_content_length(tmp_path, site, caplog):
    site.cdn_overrides["book-one.epub"] = (
        200,
        EPUB[:100],
        {"Content-Length": str(len(EPUB))},
    )
    with caplog.at_level(logging.ERROR):
        run(new_dl(tmp_path, retries=2), site)

    assert not [f for f in lib_files(tmp_path) if "book-one.epub" in f]
    assert "did not complete" in caplog.text
    assert len([r for r in site.cdn_requests() if "book-one.epub" in r.url]) == 2
