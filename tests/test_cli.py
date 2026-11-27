import pytest
from humblebundle_downloader.cli import parse_args


def test_old_action_format():
    with pytest.raises(DeprecationWarning):
        _ = parse_args(["download", "-l", "some_path", "-c", "fake_cookie"])


def test_no_action():
    args = parse_args(["-l", "some_path", "-c", "fake_cookie"])
    assert args.library_path == "some_path"
    assert args.cookie_file == "fake_cookie"


def test_no_args():
    with pytest.raises(SystemExit) as ex:
        parse_args([])
    assert ex.value.code == 2


def test_session_auth_flag_takes_full_cookie():
    args = parse_args(["-l", "some_path", "-s", "ory_session_x=VALUE"])
    assert args.session_auth == "ory_session_x=VALUE"
    assert args.cookie_file is None


def test_cookie_file_and_session_auth_are_exclusive():
    with pytest.raises(SystemExit):
        parse_args(["-l", "p", "-c", "cookies.txt", "-s", "ory_session_x=V"])


def test_new_flags_default_off():
    args = parse_args(["-l", "some_path", "-c", "fake_cookie"])
    assert args.torrents is False
    assert args.delay == 1.0
    args = parse_args(["-l", "p", "-c", "c", "--torrents", "--delay", "2.5"])
    assert args.torrents is True
    assert args.delay == 2.5


def test_strict_checksums_flag():
    assert parse_args(["-l", "p", "-c", "c"]).strict_checksums is False
    assert parse_args(["-l", "p", "-c", "c", "--strict-checksums"]).strict_checksums
