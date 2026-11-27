import asyncio
import json
import os

import pytest
import requests

from humble_bundler import config, mcp_server
from humble_bundler.client import Bundle, File, Item
from humble_bundler.config import Settings
from humble_bundler.mcp_server import HumbleTools, ToolError
from tests.fakes import BUNDLE_A, BUNDLE_B, ITEM_A1, ITEM_A2, SESSION_COOKIE

SECRET_VALUE = "SYNTHETIC-VALUE%3D%3D"


def settings_for(tmp_path, **kwargs):
    values = dict(cookie=SESSION_COOKIE, library_path=str(tmp_path / "lib"), delay=0)
    values.update(kwargs)
    return Settings(**values)


class FakeClient:
    """Stands in for HumbleClient: three canned bundles, no network."""

    def __init__(self, state=True, fail=None):
        self.state = state
        self.fail = fail
        self.calls = []
        self.session = requests.Session()
        self.session.cookies.set("ory_session_synthetic", SECRET_VALUE)

    def login_state(self):
        if self.fail:
            raise self.fail
        return self.state

    def library(self):
        self.calls.append("library")
        return [Bundle("k-one", "Python Books"), Bundle("k-two", "Jazz Albums")]

    def bundle(self, key):
        self.calls.append(("bundle", key))
        if key == "k-one":
            return Bundle(
                key,
                "Python Books",
                [
                    Item(
                        "i1",
                        "Learning Python",
                        [File("lp.epub", "epub", "ebook", size=10)],
                    ),
                    Item(
                        "i2", "Fluent Python", [File("fp.pdf", "pdf", "ebook", size=20)]
                    ),
                ],
            )
        return Bundle(
            key,
            "Jazz Albums",
            [Item("i3", "Blue Train", [File("bt.flac", "flac", "audio")])],
        )


def fake_tools(tmp_path, client=None, **kwargs):
    client = client or FakeClient()
    return (
        HumbleTools(
            settings_for(tmp_path), client_factory=lambda settings: client, **kwargs
        ),
        client,
    )


def assert_no_secret(result):
    text = json.dumps(result) if not isinstance(result, str) else result
    assert "SYNTHETIC" not in text
    assert "ory_session_synthetic" not in text


###
# Reading
###
def test_login_status(tmp_path):
    tools, _ = fake_tools(tmp_path)
    result = tools.login_status()
    assert result["logged_in"] is True
    assert result["library_configured"] is True
    assert_no_secret(result)


def test_login_status_when_logged_out(tmp_path):
    tools, _ = fake_tools(tmp_path, FakeClient(state=False))
    result = tools.login_status()
    assert result["logged_in"] is False
    assert "fresh" in result["note"]


def test_no_cookie_is_a_tool_error(tmp_path):
    tools = HumbleTools(Settings(library_path=str(tmp_path)))
    with pytest.raises(ToolError, match="No cookie configured"):
        tools.login_status()


def test_list_bundles_and_query(tmp_path):
    tools, _ = fake_tools(tmp_path)
    result = tools.list_bundles()
    assert result["count"] == 2 and result["library_size"] == 2
    assert result["bundles"][0] == {"key": "k-one", "title": "Python Books"}
    result = tools.list_bundles(query="jazz")
    assert [b["key"] for b in result["bundles"]] == ["k-two"]


def test_list_bundles_platform_reads_pages_and_is_bounded(tmp_path, monkeypatch):
    tools, client = fake_tools(tmp_path)
    result = tools.list_bundles(platform="audio")
    assert [b["key"] for b in result["bundles"]] == ["k-two"]
    monkeypatch.setattr(mcp_server, "MAX_PLATFORM_READS", 1)
    with pytest.raises(ToolError, match="Narrow it down"):
        tools.list_bundles(platform="audio")


def test_get_bundle(tmp_path):
    tools, _ = fake_tools(tmp_path)
    result = tools.get_bundle("k-one")
    assert result["title"] == "Python Books"
    assert result["items"][0] == {
        "id": "i1",
        "title": "Learning Python",
        "files": [
            {"name": "lp.epub", "format": "epub", "platform": "ebook", "size": 10}
        ],
    }
    assert_no_secret(result)


@pytest.mark.parametrize(
    "key", ["../../etc/passwd", "a/b", "..", "", "k one", "k\n", "x" * 200, None, 5]
)
def test_get_bundle_rejects_keys_that_are_not_identifiers(tmp_path, key):
    tools, client = fake_tools(tmp_path)
    with pytest.raises(ToolError, match="plain identifier"):
        tools.get_bundle(key)
    assert client.calls == []


def test_search_items(tmp_path):
    tools, _ = fake_tools(tmp_path)
    result = tools.search_items("python")
    assert result["complete"] is True
    assert [i["item_id"] for i in result["items"]] == ["i1", "i2"]  # by bundle title
    result = tools.search_items("fluent")
    assert [i["item_id"] for i in result["items"]] == ["i2"]
    result = tools.search_items("python", format="epub")
    assert [i["item_id"] for i in result["items"]] == ["i1"]
    assert tools.search_items("nothing at all")["count"] == 0


def test_search_items_matches_file_names(tmp_path):
    tools, _ = fake_tools(tmp_path)
    assert [i["item_id"] for i in tools.search_items("bt.flac")["items"]] == ["i3"]


def test_search_items_needs_a_query(tmp_path):
    tools, _ = fake_tools(tmp_path)
    with pytest.raises(ToolError):
        tools.search_items("  ")


def test_search_is_bounded_by_the_time_budget_and_resumes(tmp_path):
    tools, client = fake_tools(tmp_path, time_budget=-1)
    result = tools.search_items("python")
    assert result["complete"] is False and result["bundles_searched"] == 0
    assert "call again" in result["note"]
    tools.time_budget = 100
    assert tools.search_items("python")["complete"] is True
    calls = len(client.calls)
    tools.search_items("python")
    assert [c for c in client.calls[calls:] if c != "library"] == []  # cached


def test_network_errors_become_scrubbed_tool_errors(tmp_path):
    boom = requests.ConnectionError("failed talking with " + SESSION_COOKIE)
    tools, _ = fake_tools(tmp_path, FakeClient(fail=boom))
    with pytest.raises(ToolError) as e:
        tools.login_status()
    assert_no_secret(str(e.value))
    assert "[redacted]" in str(e.value)


def test_cookie_file_contents_are_scrubbed_too(tmp_path):
    cookie_file = tmp_path / "cookie.txt"
    cookie_file.write_text("ory_session_other=FILE-SECRET-VALUE")
    settings = settings_for(tmp_path, cookie=None, cookie_file=str(cookie_file))
    client = FakeClient(fail=ValueError("bad FILE-SECRET-VALUE here"))
    tools = HumbleTools(settings, client_factory=lambda s: client)
    with pytest.raises(ToolError) as e:
        tools.login_status()
    assert "FILE-SECRET-VALUE" not in str(e.value)


###
# Downloading (the real downloader against the synthetic site)
###
def library_files(tmp_path):
    root = tmp_path / "lib"
    return sorted(
        os.path.relpath(os.path.join(d, n), root)
        for d, _, names in os.walk(root)
        for n in names
        if n != ".cache.json"
    )


def real_tools(tmp_path, **kwargs):
    return HumbleTools(settings_for(tmp_path), **kwargs)


def test_sync_library_is_a_dry_run_by_default(tmp_path, fake_humble):
    result = real_tools(tmp_path).sync_library()
    assert result["dry_run"] is True
    assert result["counts"]["planned"] == 4 and result["counts"]["downloaded"] == 0
    assert not (tmp_path / "lib").exists()
    assert fake_humble.cdn_requests() == []
    assert_no_secret(result)


def test_sync_library_for_real_reports_relative_paths(tmp_path, fake_humble):
    result = real_tools(tmp_path).sync_library(dry_run=False)
    assert result["counts"]["downloaded"] == 4
    assert library_files(tmp_path)
    for entry in result["files"]:
        assert not os.path.isabs(entry["path"])
        assert (tmp_path / "lib" / entry["path"]).is_file()
    assert str(tmp_path) not in json.dumps(result)
    assert_no_secret(result)


def test_sync_library_filters(tmp_path, fake_humble):
    result = real_tools(tmp_path).sync_library(
        formats=["EPUB"], platforms=["ebook"], dry_run=False
    )
    assert [f["path"].split(os.sep)[-1] for f in result["files"]] == ["book-one.epub"]


def test_configured_defaults_apply_unless_overridden(tmp_path, fake_humble):
    settings = settings_for(tmp_path, formats=["mp3"])
    tools = HumbleTools(settings)
    assert tools.sync_library()["counts"]["planned"] == 1
    assert tools.sync_library(formats=["pdf"])["counts"]["planned"] == 2


def test_download_bundle_and_item(tmp_path, fake_humble):
    tools = real_tools(tmp_path)
    result = tools.download_item(BUNDLE_A, ITEM_A2)
    assert result["counts"]["downloaded"] == 1
    assert library_files(tmp_path)[0].endswith("album.mp3")
    result = tools.download_bundle(BUNDLE_A, formats=["pdf", "epub"])
    assert result["counts"]["downloaded"] == 2
    assert tools.download_bundle(BUNDLE_A)["counts"]["present"] == 3


def test_download_item_unknown_item_says_so(tmp_path, fake_humble):
    result = real_tools(tmp_path).download_item(BUNDLE_A, "no-such-item")
    assert result["counts"]["downloaded"] == 0
    assert "No matching files" in result["note"]


def test_downloads_are_bounded_and_resume(tmp_path, fake_humble):
    tools = real_tools(tmp_path, max_files=1)
    result = tools.sync_library(dry_run=False)
    assert result["counts"]["downloaded"] == 1
    assert result["truncated"] == "max_files"
    assert "Call again" in result["note"]
    tools.max_files = 10
    again = tools.sync_library(dry_run=False)
    assert again["counts"]["downloaded"] == 3 and "truncated" not in again


def test_checksum_warnings_are_reported_without_the_cookie(tmp_path, fake_humble):
    fake_humble.files["book-two.pdf"] = b"changed since the catalog was made"
    result = real_tools(tmp_path).download_bundle(BUNDLE_B)
    assert result["counts"]["downloaded"] == 1
    assert "differs from Humble's catalog" in result["warnings"][0]
    assert_no_secret(result)


def test_download_needs_a_library_folder(tmp_path, fake_humble):
    tools = HumbleTools(settings_for(tmp_path, library_path=None))
    with pytest.raises(ToolError, match="No library folder"):
        tools.sync_library()


@pytest.mark.parametrize(
    "key", ["../outside", "../../etc", "/etc/passwd", "a/../b", "..", "C:\\x"]
)
def test_path_escapes_are_rejected_before_anything_runs(tmp_path, fake_humble, key):
    tools = real_tools(tmp_path)
    for call in (
        lambda: tools.download_bundle(key),
        lambda: tools.download_item(key, ITEM_A1),
        lambda: tools.download_item(BUNDLE_A, key),
        lambda: tools.get_bundle(key),
    ):
        with pytest.raises(ToolError):
            call()
    assert fake_humble.requests == []
    assert not (tmp_path / "lib").exists()


@pytest.mark.parametrize("formats", [["../x"], ["a/b"], ["pdf; rm"], [""], [3]])
def test_odd_format_arguments_are_rejected(tmp_path, fake_humble, formats):
    tools = real_tools(tmp_path)
    with pytest.raises(ToolError):
        tools.download_bundle(BUNDLE_A, formats=formats)
    with pytest.raises(ToolError):
        tools.sync_library(platforms=formats)


def test_bad_start_at_is_rejected(tmp_path, fake_humble):
    with pytest.raises(ToolError):
        real_tools(tmp_path).sync_library(start_at=-1)


def test_hostile_catalog_names_stay_inside_the_library(tmp_path, fake_humble):
    from tests import fakes

    key = fakes.make_id("1000", 7)
    fake_humble.library_pages[1] = fakes.library_html([key])
    fake_humble.add_bundle(
        key,
        "../../escape",
        [(fakes.make_id("2000", 7), "../..", "ebook", "k", {"x.pdf": b"data"})],
    )
    result = real_tools(tmp_path).download_bundle(key)
    assert result["counts"]["downloaded"] == 1
    assert not (tmp_path / "escape").exists()
    for entry in result["files"]:
        assert ".." not in entry["path"].split(os.sep)


def test_failures_do_not_leak_the_cookie(tmp_path, fake_humble):
    fake_humble.logged_in = False
    tools = real_tools(tmp_path)
    assert tools.login_status()["logged_in"] is False
    with pytest.raises(ToolError) as e:
        tools.sync_library()
    assert_no_secret(str(e.value))
    fake_humble.logged_in = True
    fake_humble.bundles.pop(BUNDLE_B)
    result = tools.sync_library()
    assert result["errors"]
    assert_no_secret(result)


###
# The MCP wiring
###
def test_server_registers_every_tool_with_a_description(tmp_path):
    pytest.importorskip("mcp")
    tools, _ = fake_tools(tmp_path)
    server = mcp_server.build_server(tools)
    listed = asyncio.run(server.list_tools())
    listed = getattr(listed, "tools", listed)
    by_name = {t.name: t for t in listed}
    assert set(by_name) == set(mcp_server.TOOL_DESCRIPTIONS)
    assert all(t.description for t in by_name.values())
    schemas = {
        name: getattr(tool, "inputSchema", None) or tool.input_schema
        for name, tool in by_name.items()
    }
    for schema in schemas.values():
        assert "cookie" not in json.dumps(schema).lower()
        assert "path" not in schema.get("properties", {})
    assert schemas["sync_library"]["properties"]["dry_run"]["default"] is True


def test_a_registered_tool_can_be_called(tmp_path):
    pytest.importorskip("mcp")
    tools, _ = fake_tools(tmp_path)
    server = mcp_server.build_server(tools)
    result = asyncio.run(server.call_tool("get_bundle", {"key": "k-two"}))
    text = str(result)
    assert "Blue Train" in text
    assert_no_secret(text)


def test_main_reports_a_bad_config_without_a_traceback(monkeypatch, tmp_path):
    cfg = tmp_path / "bad.toml"
    cfg.write_text("delay = 'x'\n")
    monkeypatch.setenv(config.ENV_CONFIG, str(cfg))
    with pytest.raises(SystemExit) as e:
        mcp_server.main()
    assert "delay" in str(e.value)
