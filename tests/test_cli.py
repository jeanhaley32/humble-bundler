import json
import os

import pytest

from humble_bundler import cli as cli_module
from humble_bundler.cli import parse_args
from tests.fakes import BUNDLE_A, BUNDLE_B, SESSION_COOKIE

ENV_KEYS = (
    "HUMBLE_BUNDLER_COOKIE",
    "HUMBLE_BUNDLER_COOKIE_FILE",
    "HUMBLE_BUNDLER_LIBRARY",
    "HUMBLE_BUNDLER_CONFIG",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def run_cli(*argv):
    with pytest.raises(SystemExit) as ex:
        cli_module.cli(list(argv))
    return ex.value.code


###
# Parsing
###
def test_old_style_invocation_is_download():
    args = parse_args(["-l", "some_path", "-c", "fake_cookie"])
    assert args.command == "download"
    assert args.library_path == "some_path"
    assert args.cookie_file == "fake_cookie"


def test_explicit_download_command():
    args = parse_args(["download", "-l", "some_path", "-c", "fake_cookie"])
    assert args.command == "download"
    assert args.library_path == "some_path"


def test_no_args_is_a_usage_error():
    with pytest.raises(SystemExit) as ex:
        parse_args([])
    assert ex.value.code == 2


def test_help_is_not_rewritten_into_download(capsys):
    with pytest.raises(SystemExit) as ex:
        parse_args(["--help"])
    assert ex.value.code == 0
    assert "list" in capsys.readouterr().out


def test_session_auth_flag_takes_full_cookie():
    args = parse_args(["-l", "some_path", "-s", "ory_session_x=VALUE"])
    assert args.session_auth == "ory_session_x=VALUE"
    assert args.cookie_file is None


def test_cookie_file_and_session_auth_are_exclusive():
    with pytest.raises(SystemExit):
        parse_args(["-l", "p", "-c", "cookies.txt", "-s", "ory_session_x=V"])
    with pytest.raises(SystemExit):
        parse_args(["list", "-c", "cookies.txt", "-s", "ory_session_x=V"])


def test_new_flags_default_off():
    args = parse_args(["-l", "some_path", "-c", "fake_cookie"])
    assert args.torrents is False
    assert args.delay is None  # the default of 1.0 comes from the settings
    args = parse_args(["-l", "p", "-c", "c", "--torrents", "--delay", "2.5"])
    assert args.torrents is True
    assert args.delay == 2.5


def test_strict_checksums_flag():
    assert parse_args(["-l", "p", "-c", "c"]).strict_checksums is False
    assert parse_args(["-l", "p", "-c", "c", "--strict-checksums"]).strict_checksums


def test_subcommands_parse():
    assert parse_args(["list", "--json", "-q", "x"]).query == "x"
    assert parse_args(["show", "KEY", "--json"]).key == "KEY"
    assert parse_args(["login-check"]).command == "login-check"
    assert parse_args(["config", "init", "--force"]).force is True


###
# Commands against the synthetic site
###
def test_list_json(fake_humble, capsys):
    code = run_cli("list", "--json", "-s", SESSION_COOKIE, "--delay", "0")
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert [b["key"] for b in data] == [BUNDLE_A, BUNDLE_B]
    assert set(data[0]) == {"key", "title"}


def test_list_text_and_query(fake_humble, capsys):
    code = run_cli("list", "-q", "bundle 1", "-s", SESSION_COOKIE, "--delay", "0")
    assert code == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith(BUNDLE_B)


def test_show_json(fake_humble, capsys):
    run_cli("show", BUNDLE_A, "--json", "-s", SESSION_COOKIE, "--delay", "0")
    data = json.loads(capsys.readouterr().out)
    assert data["key"] == BUNDLE_A
    assert data["items"][0]["files"][0]["name"] in ("book-one.pdf", "book-one.epub")
    assert "size" in data["items"][0]["files"][0]


def test_show_text(fake_humble, capsys):
    run_cli("show", BUNDLE_B, "-s", SESSION_COOKIE, "--delay", "0")
    out = capsys.readouterr().out
    assert "Book Two" in out and "book-two.pdf" in out


def test_cookie_never_printed(fake_humble, capsys):
    run_cli("list", "--json", "-s", SESSION_COOKIE, "--delay", "0")
    captured = capsys.readouterr()
    assert "SYNTHETIC-VALUE" not in captured.out + captured.err


def test_login_check(fake_humble, capsys):
    assert run_cli("login-check", "-s", SESSION_COOKIE, "--delay", "0") == 0
    assert "Logged in" in capsys.readouterr().out
    fake_humble.logged_in = False
    assert run_cli("login-check", "--json", "-s", SESSION_COOKIE, "--delay", "0") == 1
    assert json.loads(capsys.readouterr().out) == {"logged_in": False}


def test_cookie_from_env_and_cookie_file(fake_humble, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("HUMBLE_BUNDLER_COOKIE", SESSION_COOKIE)
    assert run_cli("login-check", "--delay", "0") == 0
    monkeypatch.delenv("HUMBLE_BUNDLER_COOKIE")
    cookie = tmp_path / "cookie.txt"
    cookie.write_text(SESSION_COOKIE)
    os.chmod(cookie, 0o600)
    monkeypatch.setenv("HUMBLE_BUNDLER_COOKIE_FILE", str(cookie))
    assert run_cli("login-check", "--delay", "0") == 0


def test_missing_cookie_is_a_clean_error(fake_humble, caplog):
    assert run_cli("list") == 1
    assert "No cookie configured" in caplog.text


def test_bare_old_invocation_downloads(fake_humble, tmp_path, capsys):
    lib = tmp_path / "lib"
    code = run_cli("-s", SESSION_COOKIE, "-l", str(lib), "--delay", "0")
    assert code == 0
    assert (lib / ".cache.json").is_file()
    files = [f for _, _, names in os.walk(lib) for f in names]
    assert sorted(f for f in files if f != ".cache.json") == [
        "album.mp3",
        "book-one.epub",
        "book-one.pdf",
        "book-two.pdf",
    ]


def test_download_uses_library_and_filters_from_config(fake_humble, tmp_path):
    lib = tmp_path / "lib"
    cfg = tmp_path / "c.toml"
    cfg.write_text('library_path = "{}"\nformats = ["epub"]\ndelay = 0\n'.format(lib))
    code = run_cli("download", "--config", str(cfg), "-s", SESSION_COOKIE)
    assert code == 0
    names = [f for _, _, ns in os.walk(lib) for f in ns if f != ".cache.json"]
    assert names == ["book-one.epub"]


def test_exclude_flag_beats_configured_formats(fake_humble, tmp_path):
    lib = tmp_path / "lib"
    cfg = tmp_path / "c.toml"
    cfg.write_text('formats = ["epub"]\ndelay = 0\n')
    run_cli(
        "download", "--config", str(cfg), "-s", SESSION_COOKIE, "-l", str(lib),
        "-e", "pdf", "mp3",
    )  # fmt: skip
    names = [f for _, _, ns in os.walk(lib) for f in ns if f != ".cache.json"]
    assert names == ["book-one.epub"]


def test_download_without_library_is_a_clean_error(fake_humble, caplog):
    assert run_cli("download", "-s", SESSION_COOKIE) == 1
    assert "No library folder" in caplog.text


def test_config_init_writes_template(tmp_path, capsys):
    target = tmp_path / "xdg" / "humble-bundler" / "config.toml"
    assert run_cli("config", "init") == 0
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert run_cli("config", "init") == 1  # will not overwrite
    assert run_cli("config", "init", "--force") == 0
    assert run_cli("config", "init", "--path", str(tmp_path / "other.toml")) == 0


def test_explicit_config_that_does_not_exist_is_an_error(fake_humble, caplog):
    assert (
        run_cli("list", "--config", "/no/such/config.toml", "-s", SESSION_COOKIE) == 1
    )
    assert "does not exist" in caplog.text


def test_bad_cookie_is_a_clean_error_without_the_cookie(fake_humble, caplog):
    assert run_cli("list", "-s", "ory_session_abc=TOPSECRET\nmore") == 1
    assert (
        "TOPSECRET" not in caplog.text
        and "characters that are not allowed" in caplog.text
    )


def test_unexpected_value_errors_show_only_their_kind(fake_humble, caplog, monkeypatch):
    def boom(self):
        raise ValueError("Invalid header value b'ory_session_abc=TOPSECRET'")

    monkeypatch.setattr(cli_module.HumbleClient, "library", boom)
    assert run_cli("list", "-s", SESSION_COOKIE, "--delay", "0") == 1
    assert (
        "TOPSECRET" not in caplog.text
        and "Unexpected error (ValueError)" in caplog.text
    )


def test_download_error_in_the_cookie_file_is_clean(fake_humble, caplog, tmp_path):
    cookie = tmp_path / "cookie.txt"
    cookie.write_text("ory_session_abc=TOPSECRET\nother=1\n")
    os.chmod(cookie, 0o600)
    assert run_cli("login-check", "-c", str(cookie)) == 1
    assert "TOPSECRET" not in caplog.text
    assert str(tmp_path) not in caplog.text


def test_dockerignore_keeps_credentials_out_of_the_image():
    root = os.path.dirname(os.path.dirname(__file__))
    with open(os.path.join(root, ".dockerignore")) as f:
        rules = f.read()
    for pattern in ("cookie", "config.toml", ".cache.json"):
        assert pattern in rules
