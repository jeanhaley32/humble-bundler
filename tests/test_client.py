import os

import pytest

from humble_bundler.client import (
    AuthenticationError,
    Bundle,
    File,
    HumbleClient,
    parse_bundle,
    parse_cookie_string,
)
from humble_bundler.download_library import (
    DEFERRED,
    DOWNLOADED,
    PLANNED,
    PRESENT,
    Downloader,
    ensure_within,
    sync,
)
from tests import fakes
from tests.fakes import (
    BUNDLE_A,
    BUNDLE_B,
    EPUB,
    ITEM_A1,
    ITEM_A2,
    ITEM_B1,
    PDF,
    SESSION_COOKIE,
)


def new_client(site, **kwargs):
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("retry_backoff", 0)
    c = HumbleClient(cookie=SESSION_COOKIE, **kwargs)
    fakes.attach(c, site)
    return c


def new_downloader(tmp_path, site, **kwargs):
    kwargs.setdefault("delay", 0)
    kwargs.setdefault("retry_backoff", 0)
    d = Downloader(str(tmp_path / "lib"), cookie_auth=SESSION_COOKIE, **kwargs)
    fakes.attach(d, site)
    return d


###
# Login
###
def test_is_logged_in(site):
    assert new_client(site).is_logged_in() is True
    site.logged_in = False
    c = new_client(site)
    assert c.is_logged_in() is False
    assert c.login_state() is False


def test_login_state_unknown_when_the_page_does_not_say(site):
    c = new_client(site)
    original = site.respond
    site.respond = lambda request, status, body, *a, **kw: original(
        request,
        status,
        "<html>nothing here</html>" if "settings" in request.url else body,
        *a,
        **kw,
    )
    assert c.login_state() is None
    assert c.is_logged_in() is False


def test_client_without_a_cookie_can_be_built():
    assert HumbleClient().is_logged_in is not None


def test_bad_cookie_error_does_not_echo_the_value():
    with pytest.raises(AuthenticationError) as e:
        parse_cookie_string("SUPERSECRETVALUE")
    assert "SUPERSECRETVALUE" not in str(e.value)


###
# Library and bundles
###
def test_library_lists_bundles_without_items(site):
    bundles = new_client(site).library()
    assert [b.key for b in bundles] == [BUNDLE_A, BUNDLE_B]
    assert all(isinstance(b, Bundle) and b.items == [] for b in bundles)
    assert bundles[0].title.startswith("Synthetic Bundle 0")


def test_bundle_has_items_and_files(site):
    bundle = new_client(site).bundle(BUNDLE_A)
    assert bundle.key == BUNDLE_A
    assert bundle.title == "Synthetic: Bundle A"
    assert [i.id for i in bundle.items] == [ITEM_A1, ITEM_A2]
    book = bundle.items[0]
    assert book.title == "Book One"
    by_name = {f.name: f for f in book.files}
    assert sorted(by_name) == ["book-one.epub", "book-one.pdf"]
    pdf = by_name["book-one.pdf"]
    assert isinstance(pdf, File)
    assert (pdf.format, pdf.platform, pdf.download_key) == (
        "pdf",
        "ebook",
        "book_one_ebook",
    )
    assert pdf.size == len(PDF)
    assert pdf.md5 == fakes.sha(PDF)
    assert pdf.sha1 == fakes.sha(PDF, "sha1")


def test_bundle_to_dict_is_json_friendly(site):
    import json

    data = new_client(site).bundle(BUNDLE_B).to_dict()
    assert json.loads(json.dumps(data))["items"][0]["files"][0]["format"] == "pdf"


def test_missing_bundle_raises(site):
    import requests

    with pytest.raises(requests.HTTPError):
        new_client(site).bundle("does-not-exist")


###
# Signed urls and downloading one file
###
def test_signed_urls_and_download_file(tmp_path, site):
    c = new_client(site)
    urls = c.signed_urls(BUNDLE_A, [ITEM_A1])
    url = urls["book_one_ebook"]["book-one.epub"]

    dest = tmp_path / "out" / "book.epub"
    files = {f.name: f for f in c.bundle(BUNDLE_A).items[0].files}
    result = c.download_file(url, str(dest), expected=files["book-one.epub"])

    assert dest.read_bytes() == EPUB
    assert result["size"] == len(dest.read_bytes())
    assert result["md5"] == fakes.sha(dest.read_bytes())
    assert not os.path.exists(str(dest) + ".part")
    assert c.warnings == []


def test_signed_urls_fetches_the_bundle_page_itself(site):
    c = new_client(site)
    assert c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]
    pages = [r.url for r in site.humble_requests() if r.method == "GET"]
    assert pages == ["https://www.humblebundle.com/home/library/" + BUNDLE_B]


def test_download_file_failure_returns_none_and_leaves_nothing(tmp_path, site):
    c = new_client(site)
    dest = tmp_path / "x.bin"
    assert c.download_file(site.CDN + "missing.bin?t=1", str(dest)) is None
    assert not dest.exists()
    assert not os.path.exists(str(dest) + ".part")


def test_catalog_mismatch_is_a_warning_on_the_client(tmp_path, site):
    c = new_client(site)
    url = c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]["book-two.pdf"]
    stale = File(name="book-two.pdf", format="pdf", platform="ebook", md5="0" * 32)
    dest = tmp_path / "book-two.pdf"
    assert c.download_file(url, str(dest), expected=stale)["md5"]
    assert dest.exists()
    assert len(c.warnings) == 1 and "book-two.pdf" in c.warnings[0]


def test_strict_checksums_fail_the_download(tmp_path, site):
    c = new_client(site, strict_checksums=True)
    url = c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]["book-two.pdf"]
    stale = File(name="book-two.pdf", format="pdf", platform="ebook", md5="0" * 32)
    assert c.download_file(url, str(tmp_path / "f.pdf"), expected=stale) is None


###
# Syncing a library
###
def rel(report):
    return sorted((f.file, f.status) for f in report.files)


def test_sync_reports_what_it_downloaded(tmp_path, site):
    report = new_downloader(tmp_path, site).start()
    assert report.counts() == {
        "present": 0,
        "planned": 0,
        "downloaded": 4,
        "failed": 0,
        "deferred": 0,
    }
    assert report.bundles_checked == 2
    assert report.truncated is None
    assert all(not os.path.isabs(f.file) for f in report.files)
    assert (tmp_path / "lib" / report.files[0].file).is_file()


def test_second_sync_finds_everything_present(tmp_path, site):
    new_downloader(tmp_path, site).start()
    report = new_downloader(tmp_path, site).start()
    assert report.count(PRESENT) == 4
    assert report.count(DOWNLOADED) == 0


def test_dry_run_writes_nothing(tmp_path, site):
    report = new_downloader(tmp_path, site, dry_run=True).start()
    assert report.count(PLANNED) == 4
    assert not (tmp_path / "lib").exists()
    assert site.cdn_requests() == []


def test_dry_run_does_not_write_the_cache_for_files_already_on_disk(tmp_path, site):
    new_downloader(tmp_path, site).start()
    os.remove(tmp_path / "lib" / ".cache.json")
    report = new_downloader(tmp_path, site, dry_run=True).start()
    assert report.count(PRESENT) == 4
    assert not (tmp_path / "lib" / ".cache.json").exists()


def test_item_filter(tmp_path, site):
    d = new_downloader(
        tmp_path, site, purchase_keys=[BUNDLE_A], item_ids=[ITEM_A2], ext_include=None
    )
    report = d.start()
    assert [f.file.split(os.sep)[-1] for f in report.files] == ["album.mp3"]


def test_extension_and_platform_filters_apply(tmp_path, site):
    report = new_downloader(
        tmp_path, site, ext_include=["epub"], platform_include=["ebook"]
    ).start()
    assert [f.file.split(os.sep)[-1] for f in report.files] == ["book-one.epub"]


def test_max_files_stops_and_defers_the_rest(tmp_path, site):
    report = new_downloader(tmp_path, site, max_files=1).start()
    assert report.count(DOWNLOADED) == 1
    assert report.truncated == "max_files"
    assert report.count(DEFERRED) == 2  # the rest of the first bundle
    # Running again carries on from what is already there
    again = new_downloader(tmp_path, site, max_files=10).start()
    assert again.truncated is None
    assert again.count(DOWNLOADED) == 3


def test_start_at_skips_bundles(tmp_path, site):
    report = new_downloader(tmp_path, site, start_at=1, dry_run=True).start()
    assert report.bundles_checked == 1
    assert [f.file.split(os.sep)[-1] for f in report.files] == ["book-two.pdf"]


def test_time_budget_reports_where_to_continue(tmp_path, site, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(
        "humble_bundler.download_library.time.monotonic", lambda: now[0]
    )
    original = Downloader._process_bundle

    def slow_bundle(self, bundle_id):
        now[0] += 100
        return original(self, bundle_id)

    monkeypatch.setattr(Downloader, "_process_bundle", slow_bundle)
    report = new_downloader(tmp_path, site, dry_run=True, time_budget=10).start()
    assert report.truncated == "time_budget"
    assert report.bundles_checked == 1
    assert report.next_start_at == 1


def test_bundle_failure_is_recorded(tmp_path, site):
    del site.bundles[BUNDLE_B]
    report = new_downloader(tmp_path, site, dry_run=True).start()
    assert report.errors and BUNDLE_B in report.errors[0]
    assert SESSION_COOKIE not in "".join(report.errors)


def test_sync_function(tmp_path, site, monkeypatch):
    original = Downloader.__init__

    def attach_init(self, *a, **kw):
        original(self, *a, **kw)
        fakes.attach(self, site)

    monkeypatch.setattr(Downloader, "__init__", attach_init)
    report = sync(str(tmp_path / "lib"), cookie_auth=SESSION_COOKIE, delay=0)
    assert report.count(DOWNLOADED) == 4


###
# Paths stay inside the library
###
def test_ensure_within(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    assert ensure_within(str(root), str(root / "a" / "b")) == str(root / "a" / "b")
    with pytest.raises(ValueError):
        ensure_within(str(root), str(root / ".." / "elsewhere"))
    with pytest.raises(ValueError):
        ensure_within(str(root), str(tmp_path / "lib-sibling"))


def test_symlink_out_of_the_library_is_refused(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(ValueError):
        ensure_within(str(root), str(root / "link" / "file"))


def test_hostile_titles_stay_inside_the_library(tmp_path, site):
    hostile = fakes.make_id("1000", 7)
    item = fakes.make_id("2000", 7)
    site.library_pages[1] = fakes.library_html([hostile])
    site.add_bundle(
        hostile, "../../escape", [(item, "..", "ebook", "k", {"evil.pdf": PDF})]
    )
    report = new_downloader(tmp_path, site).start()
    assert report.count(DOWNLOADED) == 1
    for dirpath, _, names in os.walk(tmp_path):
        for name in names:
            assert str(tmp_path / "lib") in dirpath or name == ".cache.json"
    assert not (tmp_path / "escape").exists()


def test_package_exports_the_public_names():
    import humble_bundler

    for name in humble_bundler.__all__:
        assert hasattr(humble_bundler, name)
    assert humble_bundler.Downloader is humble_bundler.DownloadLibrary


###
# Cookies are validated without echoing them
###
BAD_COOKIES = [
    "ory_session_abc=TOPSECRETVALUE123\nother=1",
    "ory_session_abc=TOPSECRET\r\nX-Injected: 1",
    "ory_session_abc=TOP SECRET",
    "ory_session_abc=TOP\x00SECRET",
    "ory_session_abc=TOP\x7fSECRET",
    "ory_session_abc=TOP,SECRET",
    'ory_session_abc=TOP"SECRET',
    "ory session=TOPSECRET",
    "ory_session_abc=TOP\\SECRET",
]


@pytest.mark.parametrize("raw", BAD_COOKIES)
def test_parse_cookie_string_rejects_what_is_not_a_cookie(raw):
    with pytest.raises(AuthenticationError) as e:
        parse_cookie_string(raw)
    assert "TOPSECRET" not in str(e.value)
    assert "ory_session_abc" not in str(e.value)


@pytest.mark.parametrize("raw", BAD_COOKIES)
def test_client_refuses_a_bad_cookie_string(raw):
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie=raw)
    assert "TOPSECRET" not in str(e.value)


def test_well_formed_cookies_still_parse():
    assert parse_cookie_string('a=1; b="x=y=="; c=') == [
        ("a", "1"),
        ("b", '"x=y=="'),
        ("c", ""),
    ]
    assert parse_cookie_string("ory_session_x=A-b_c.d~e%3D|!#$&'*+")


def test_two_line_raw_cookie_file_is_rejected_without_echo(tmp_path):
    cookie_file = tmp_path / "cookie.txt"
    cookie_file.write_text("ory_session_abc=TOPSECRETVALUE123\nother=1\n")
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie_file=str(cookie_file))
    assert "TOPSECRET" not in str(e.value)


def test_one_line_raw_cookie_file_with_a_newline_at_the_end_works(tmp_path):
    cookie_file = tmp_path / "cookie.txt"
    cookie_file.write_text("ory_session_abc=VALUE\n")
    client = HumbleClient(cookie_file=str(cookie_file))
    assert [c.name for c in client.session.cookies] == ["ory_session_abc"]


def test_malformed_netscape_file_is_rejected_without_echo(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".humblebundle.com\tTRUE\t/\tTRUE\t0\tory_session_abc\tTOPSECRETVALUE\n"
        "this line is TOPSECRET garbage\n"
    )
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie_file=str(cookie_file))
    assert "TOPSECRET" not in str(e.value)
    assert "cookies.txt" not in str(e.value)


def test_netscape_cookie_with_control_characters_is_rejected(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".humblebundle.com\tTRUE\t/\tTRUE\t0\tory_session_abc\tTOP\x01SECRET\n"
    )
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie_file=str(cookie_file))
    assert "TOP" not in str(e.value)


def test_binary_and_missing_cookie_files_do_not_echo_anything(tmp_path):
    binary = tmp_path / "cookie.bin"
    binary.write_bytes(b"\xff\xfe TOPSECRET \x00")
    for path in (binary, tmp_path / "missing.txt"):
        with pytest.raises(AuthenticationError) as e:
            HumbleClient(cookie_file=str(path))
        assert "TOPSECRET" not in str(e.value) and str(tmp_path) not in str(e.value)


def test_errors_are_humble_errors_with_safe_messages():
    from humble_bundler.errors import HumbleError, safe_error

    assert issubclass(AuthenticationError, HumbleError)
    assert safe_error(AuthenticationError("fine")) == "fine"
    assert safe_error(ValueError("TOPSECRET")) == "Unexpected error (ValueError)"
    assert safe_error(OSError(2, "TOPSECRET")) == "Unexpected error (FileNotFoundError)"


###
# Names that are not safe on every platform
###
def test_file_names_split_on_both_kinds_of_separator():
    from humble_bundler.client import _file_name

    assert _file_name("..\\..\\evil.pdf") == "evil.pdf"
    assert _file_name("a/b\\c/d.pdf?x=1") == "d.pdf"
    assert _file_name("dir\\") is None
    assert _file_name("..\\") is None
    assert _file_name("bad\x00name.pdf") is None


@pytest.mark.parametrize("name", ["CON", "nul.txt", "Com1.pdf", "LPT9", "aux.tar.gz"])
def test_reserved_device_names_are_prefixed(name):
    from humble_bundler.client import _clean_name, _file_name

    assert _file_name("dir/" + name) == "_" + name
    assert _clean_name(name) == "_" + name


def test_trailing_dots_and_spaces_are_removed():
    from humble_bundler.client import _clean_name, _file_name

    assert _file_name("book.pdf. . ") == "book.pdf"
    assert _file_name("...") is None
    assert _clean_name("name . ") == "name"
    assert _clean_name("..") == ""
    assert _clean_name("Console Games") == "Console Games"


###
# Writing a download
###
def test_download_refuses_to_write_through_a_symlink(tmp_path, site):
    c = new_client(site)
    url = c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]["book-two.pdf"]
    target = tmp_path / "victim.txt"
    target.write_text("keep me")
    dest = tmp_path / "out.pdf"
    os.symlink(target, str(dest) + ".part")
    assert c.download_file(url, str(dest)) is None
    assert target.read_text() == "keep me"
    assert not dest.exists()


###
# next_start_at, and not logging what an error quotes
###
def test_next_start_at_is_the_first_bundle_with_deferred_files(tmp_path, site):
    report = new_downloader(tmp_path, site, max_files=1).start()
    # the first bundle still has two files to go, so it is not skipped
    assert report.next_start_at == 0
    report = new_downloader(tmp_path, site, max_files=3).start()
    assert report.truncated is None or report.next_start_at is not None


def test_next_start_at_is_the_first_unvisited_bundle_when_nothing_was_deferred(
    tmp_path,
):
    site = fakes.many_bundles_site(4)
    report = new_downloader(tmp_path, site, max_files=2).start()
    assert report.count(DOWNLOADED) == 2
    assert report.truncated == "max_files"
    assert report.next_start_at == 2
    again = new_downloader(tmp_path, site, max_files=2, start_at=2).start()
    assert again.count(DOWNLOADED) == 2 and again.truncated is None


def test_a_run_always_makes_progress_even_when_the_clock_is_against_it(
    tmp_path, monkeypatch
):
    site = fakes.many_bundles_site(5)
    clock = fakes.FakeClock()
    monkeypatch.setattr("humble_bundler.download_library.time", clock)
    original = Downloader._get_bundle

    def slow(self, key):
        clock.now += 100  # every bundle page alone is over the budget
        return original(self, key)

    monkeypatch.setattr(Downloader, "_get_bundle", slow)
    position, seen = 0, []
    for _ in range(12):
        report = new_downloader(
            tmp_path, site, time_budget=1, start_at=position
        ).start()
        seen.append(position)
        if report.next_start_at is None:
            break
        assert report.next_start_at >= position
        position = report.next_start_at
    assert report.next_start_at is None
    files = [n for _, _, names in os.walk(tmp_path) for n in names]
    assert len([n for n in files if n.endswith(".pdf")]) == 5
    assert seen == sorted(seen)


def test_bundle_failure_logs_no_traceback_and_no_secret(
    tmp_path, site, caplog, monkeypatch
):
    def boom(self, key):
        raise ValueError("Invalid header value b'ory_session_abc=TOPSECRET'")

    caplog.set_level("DEBUG")
    monkeypatch.setattr(Downloader, "_get_bundle", boom)
    report = new_downloader(tmp_path, site, dry_run=True).start()
    assert report.errors
    assert "TOPSECRET" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)
    assert "Unexpected error (ValueError)" in caplog.text


###
# Folder names and paths
###
def test_empty_titles_fall_back_to_cleaned_ids(tmp_path, site):
    key = fakes.make_id("1000", 8)
    site.library_pages[1] = fakes.library_html([key])
    site.add_bundle(
        key, "", [(fakes.make_id("2000", 8), "", "ebook", "k", {"a.pdf": PDF})]
    )
    report = new_downloader(tmp_path, site).start()
    assert report.count(DOWNLOADED) == 1
    assert report.files[0].file.split(os.sep)[0] == key


def test_hostile_ids_cannot_make_a_folder_outside_the_library(tmp_path, site):
    # -k takes whatever the user types; an empty title makes it the folder name
    bad = "../../outside"
    site.bundles[bad] = site.bundles[BUNDLE_B]
    d = new_downloader(tmp_path, site, purchase_keys=[bad], dry_run=True)
    report = d.start()
    assert not (tmp_path / "outside").exists()
    for f in report.files:
        assert ".." not in f.file.split(os.sep)


def test_paths_are_checked_before_any_file_is_read(tmp_path, site, monkeypatch):
    lib = tmp_path / "lib"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "book-two.pdf").write_bytes(PDF + b"2")
    lib.mkdir()
    # the bundle folder is a symlink out of the library
    os.symlink(outside, lib / "Synthetic Bundle B")
    read = []
    original = Downloader._file_hash
    monkeypatch.setattr(
        Downloader,
        "_file_hash",
        lambda self, path, alg: read.append(path) or original(self, path, alg),
    )
    (outside / "Book Two").mkdir()
    (outside / "Book Two" / "book-two.pdf").write_bytes(PDF + b"2")
    report = new_downloader(tmp_path, site, purchase_keys=[BUNDLE_B]).start()
    assert read == []
    assert report.files == []
    assert site.cdn_requests() == []


def test_cache_file_writes_are_atomic_and_leave_no_temp_files(tmp_path, site):
    new_downloader(tmp_path, site).start()
    names = os.listdir(tmp_path / "lib")
    assert ".cache.json" in names and not [n for n in names if n.endswith(".tmp")]


def test_concurrent_cache_writes_leave_one_valid_file(tmp_path, site):
    import json
    import threading

    d = new_downloader(tmp_path, site)

    def write(n):
        for i in range(25):
            d._update_cache_data("k{}:{}".format(n, i), {"md5": "x" * 32})

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    data = json.loads((tmp_path / "lib" / ".cache.json").read_text())
    assert len(data) == 100
    assert not [n for n in os.listdir(tmp_path / "lib") if n.endswith(".tmp")]


###
# Netscape files: only the login cookie has to be well formed
###
def test_netscape_export_with_json_prefs_next_to_a_good_session_cookie(
    tmp_path, caplog
):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".humblebundle.com\tTRUE\t/\tTRUE\t0\tory_session_synthetic\tGOODVALUE\n"
        '.humblebundle.com\tTRUE\t/\tTRUE\t0\tprefs\t{"a":1,"b":2}\n'
    )
    client = HumbleClient(cookie_file=str(cookie_file))
    assert [c.name for c in client.session.cookies] == ["ory_session_synthetic"]
    assert "prefs" in caplog.text
    assert '"a":1' not in caplog.text and "GOODVALUE" not in caplog.text


def test_a_bad_session_cookie_in_a_netscape_file_is_still_refused(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".humblebundle.com\tTRUE\t/\tTRUE\t0\tory_session_abc\tTOP SECRET\n"
    )
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie_file=str(cookie_file))
    assert "TOP" not in str(e.value) and "cookie file" in str(e.value)


def test_netscape_file_of_only_bad_cookies_has_nothing_usable(tmp_path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        '.humblebundle.com\tTRUE\t/\tTRUE\t0\tprefs\t{"a":1}\n'
    )
    with pytest.raises(AuthenticationError, match="No humblebundle.com cookies"):
        HumbleClient(cookie_file=str(cookie_file))


def test_file_errors_do_not_tell_you_to_copy_it_again():
    with pytest.raises(AuthenticationError) as e:
        parse_cookie_string("a=1\nb=2", from_file=True)
    assert "Copy it again" not in str(e.value) and "file" in str(e.value)
    with pytest.raises(AuthenticationError) as e:
        parse_cookie_string("a=1\nb=2")
    assert "Copy it again" in str(e.value)


def test_two_line_raw_cookie_file_message_is_about_the_file(tmp_path):
    cookie_file = tmp_path / "cookie.txt"
    cookie_file.write_text("ory_session_abc=TOPSECRET\nother=1\n")
    with pytest.raises(AuthenticationError) as e:
        HumbleClient(cookie_file=str(cookie_file))
    assert "Copy it again" not in str(e.value)


###
# The cache file keeps its mode
###
def test_cache_file_keeps_its_mode_on_rewrite(tmp_path, site):
    lib = tmp_path / "lib"
    lib.mkdir()
    cache = lib / ".cache.json"
    cache.write_text("{}")
    for mode in (0o644, 0o600):
        os.chmod(cache, mode)
        new_downloader(tmp_path, site, purchase_keys=[BUNDLE_B]).start()
        os.remove(lib / "Synthetic Bundle B" / "Book Two" / "book-two.pdf")
        assert (cache.stat().st_mode & 0o777) == mode
        cache.write_text("{}")


def test_a_new_cache_file_gets_the_usual_mode(tmp_path, site):
    old = os.umask(0o027)
    try:
        new_downloader(tmp_path, site, purchase_keys=[BUNDLE_B]).start()
    finally:
        os.umask(old)
    mode = (tmp_path / "lib" / ".cache.json").stat().st_mode & 0o777
    assert mode == 0o666 & ~0o027


###
# Starting from a bundle key
###
def test_start_key_follows_the_bundle_when_the_library_shifts(tmp_path):
    site = fakes.many_bundles_site(4)
    keys = [fakes.make_id("1000", n) for n in range(4)]
    first = new_downloader(tmp_path, site, max_files=2).start()
    assert first.next_start_key == keys[2]
    # something new is bought and lands first, moving every index up by one
    new_key = fakes.make_id("1000", 9)
    site.add_bundle(
        new_key,
        "Bundle new",
        [(fakes.make_id("2000", 9), "Item new", "ebook", "keynew", {"new.pdf": b"n"})],
    )
    site.library_pages[1] = fakes.library_html([new_key] + keys)
    rest = new_downloader(tmp_path, site, start_key=keys[2]).start()
    assert rest.started_at == 3  # an index would have said 2
    names = sorted(f.file.split(os.sep)[-1] for f in rest.files)
    assert names == ["file2.pdf", "file3.pdf"]
    assert rest.warnings == []


def test_start_key_that_left_the_library_starts_over_with_a_warning(tmp_path):
    site = fakes.many_bundles_site(3)
    report = new_downloader(tmp_path, site, start_key="gone", dry_run=True).start()
    assert report.started_at == 0 and report.bundles_checked == 3
    assert any("no longer in the library" in w for w in report.warnings)


def test_base64_catalog_checksums_match(tmp_path, site):
    # Humble's catalog gives some checksums base64 encoded rather than hex.
    import base64

    c = new_client(site)
    url = c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]["book-two.pdf"]
    dest = tmp_path / "book-two.pdf"
    got = c.download_file(url, str(dest))
    as_b64 = {
        algorithm: base64.b64encode(bytes.fromhex(got[algorithm])).decode()
        for algorithm in ("md5", "sha1")
    }
    wanted = File(name="book-two.pdf", format="pdf", platform="ebook", **as_b64)
    c2 = new_client(site, strict_checksums=True)
    assert c2.download_file(url, str(tmp_path / "again.pdf"), expected=wanted)
    assert c2.warnings == []


def test_base64_catalog_checksum_mismatch_is_still_caught(tmp_path, site):
    import base64

    c = new_client(site)
    url = c.signed_urls(BUNDLE_B, [ITEM_B1])["book_two_ebook"]["book-two.pdf"]
    stale = File(
        name="book-two.pdf",
        format="pdf",
        platform="ebook",
        md5=base64.b64encode(b"\0" * 16).decode(),
    )
    assert c.download_file(url, str(tmp_path / "f.pdf"), expected=stale)
    assert len(c.warnings) == 1 and "md5" in c.warnings[0]


def test_parse_bundle_skips_undefined_downloads():
    # The RSC payload encodes a missing list as the string "$undefined".
    from humble_bundler.client import parse_bundle

    library_item = {
        "productEntitlementId": "k",
        "title": "Bundle",
        "entitlements": {
            "downloads": [
                {"id": "a", "title": "Key only", "downloads": "$undefined"},
                {
                    "id": "b",
                    "title": "Book",
                    "downloads": [
                        "$undefined",
                        {"platform": "ebook", "downloadStruct": "$undefined"},
                        {
                            "platform": "ebook",
                            "key": "dl",
                            "downloadStruct": [
                                "$undefined",
                                {"url": {"web": "book.epub"}, "fileSize": 3},
                            ],
                        },
                    ],
                },
            ]
        },
    }
    bundle = parse_bundle(library_item)
    assert [i.id for i in bundle.items] == ["a", "b"]
    assert bundle.items[0].files == []
    assert [f.name for f in bundle.items[1].files] == ["book.epub"]
    assert parse_bundle({"title": "x", "entitlements": "$undefined"}).items == []


def test_items_without_files_are_skipped_not_fatal():
    """Humble's Next.js pages send "$undefined" where an item has no files,
    e.g. app-only or key-only items. They must not break the whole bundle."""
    items = [
        fakes.make_item(
            ITEM_A1, "App Only", "android", "app_only", {}, downloads="$undefined"
        ),
        fakes.make_item(
            ITEM_A2, "Game", "android", "game_android", {"game.apk": b"apk"}
        ),
    ]
    items[1]["downloads"].append({"platform": "audio", "downloadStruct": "$undefined"})
    bundle = parse_bundle(
        {"id": BUNDLE_A, "title": "T", "entitlements": {"downloads": items}}
    )
    assert [i.title for i in bundle.items] == ["App Only", "Game"]
    assert bundle.items[0].files == []
    assert [f.name for f in bundle.items[1].files] == ["game.apk"]
