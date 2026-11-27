import os

import pytest

from humble_bundler.client import (
    AuthenticationError,
    Bundle,
    File,
    HumbleClient,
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
