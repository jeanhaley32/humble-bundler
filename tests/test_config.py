import os
import stat

import pytest

from humble_bundler import config
from humble_bundler.config import ConfigError, Settings, resolve

SECRET = "ory_session_synthetic=SYNTHETIC-VALUE"


def write(path, text, mode=0o600):
    path.write_text(text)
    os.chmod(path, mode)
    return str(path)


def test_default_path_uses_xdg_config_home():
    env = {"XDG_CONFIG_HOME": "/xdg"}
    assert config.default_config_path(env) == "/xdg/humble-bundler/config.toml"


def test_default_path_falls_back_to_home_config(monkeypatch):
    monkeypatch.setenv("HOME", "/home/someone")
    assert config.default_config_path({}) == (
        "/home/someone/.config/humble-bundler/config.toml"
    )


def test_config_env_var_picks_the_file(tmp_path):
    env = {config.ENV_CONFIG: str(tmp_path / "x.toml")}
    assert config.default_config_path(env) == str(tmp_path / "x.toml")


def test_no_sources_gives_defaults_and_requirements_fail(tmp_path):
    s = resolve({}, env={"XDG_CONFIG_HOME": str(tmp_path / "none")})
    assert s.delay == 1.0
    assert s.cookie is None and s.cookie_file is None and s.library_path is None
    with pytest.raises(ConfigError):
        s.require_cookie()
    with pytest.raises(ConfigError):
        s.require_library()


def test_file_values_are_read(tmp_path):
    cfg = write(
        tmp_path / "c.toml",
        'library_path = "~/lib"\nplatforms = ["ebook"]\n'
        'formats = ["epub", "pdf"]\ndelay = 2.5\ncookie_file = "ck.txt"\n',
    )
    s = resolve({}, env={}, config_path=cfg)
    assert s.library_path == os.path.expanduser("~/lib")
    assert s.platforms == ["ebook"]
    assert s.formats == ["epub", "pdf"]
    assert s.delay == 2.5
    # relative paths are relative to the config file
    assert s.cookie_file == str(tmp_path / "ck.txt")


def test_env_beats_file(tmp_path):
    cfg = write(tmp_path / "c.toml", 'library_path = "/from/file"\ndelay = 5\n')
    env = {config.ENV_LIBRARY: "/from/env"}
    s = resolve({}, env=env, config_path=cfg)
    assert s.library_path == "/from/env"
    assert s.delay == 5.0  # not set in the env, so the file still applies


def test_flag_beats_env_beats_file(tmp_path):
    cfg = write(tmp_path / "c.toml", 'library_path = "/from/file"\n')
    env = {config.ENV_LIBRARY: "/from/env"}
    s = resolve({"library_path": "/from/flag"}, env=env, config_path=cfg)
    assert s.library_path == "/from/flag"
    s = resolve({"library_path": None}, env=env, config_path=cfg)
    assert s.library_path == "/from/env"


def test_cookie_comes_from_the_highest_source_that_has_one(tmp_path):
    cfg = write(tmp_path / "c.toml", 'cookie_file = "/from/file.txt"\n')
    env = {config.ENV_COOKIE: "env_cookie=1"}
    # env cookie beats the file's cookie_file
    s = resolve({}, env=env, config_path=cfg)
    assert (s.cookie, s.cookie_file) == ("env_cookie=1", None)
    # a flag cookie file beats the env cookie
    s = resolve({"cookie_file": "/from/flag.txt"}, env=env, config_path=cfg)
    assert (s.cookie, s.cookie_file) == (None, "/from/flag.txt")
    # within one source a cookie file beats a raw cookie
    env = {config.ENV_COOKIE: "a=1", config.ENV_COOKIE_FILE: "/e.txt"}
    s = resolve({}, env=env, config_path=cfg)
    assert (s.cookie, s.cookie_file) == (None, "/e.txt")


def test_raw_cookie_in_loose_config_file_warns(tmp_path):
    cfg = write(tmp_path / "c.toml", 'cookie = "{}"\n'.format(SECRET), mode=0o644)
    s = resolve({}, env={}, config_path=cfg)
    assert s.cookie == SECRET
    assert len(s.warnings) == 1
    assert "chmod 600" in s.warnings[0]
    assert SECRET not in s.warnings[0]


def test_raw_cookie_in_private_config_file_does_not_warn(tmp_path):
    cfg = write(tmp_path / "c.toml", 'cookie = "{}"\n'.format(SECRET), mode=0o600)
    assert resolve({}, env={}, config_path=cfg).warnings == []


def test_loose_cookie_file_warns(tmp_path):
    cookie = write(tmp_path / "cookie.txt", SECRET, mode=0o640)
    env = {"XDG_CONFIG_HOME": str(tmp_path / "none")}
    s = resolve({"cookie_file": cookie}, env=env)
    assert len(s.warnings) == 1 and "cookie.txt" in s.warnings[0]
    os.chmod(cookie, 0o600)
    assert resolve({"cookie_file": cookie}, env=env).warnings == []


def test_unknown_key_warns(tmp_path):
    cfg = write(tmp_path / "c.toml", "colour = 1\n")
    s = resolve({}, env={}, config_path=cfg)
    assert any("colour" in w for w in s.warnings)


@pytest.mark.parametrize(
    "text",
    [
        "delay = 'soon'\n",
        "delay = -1\n",
        "formats = [1]\n",
        "library_path = 3\n",
        "x =",
    ],
)
def test_bad_config_file_raises(tmp_path, text):
    cfg = write(tmp_path / "c.toml", text)
    with pytest.raises(ConfigError):
        resolve({}, env={}, config_path=cfg)


def test_platforms_from_flag_accept_comma_strings(tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "none")}
    s = resolve({"platforms": "ebook,audio"}, env=env)
    assert s.platforms == ["ebook", "audio"]


def test_write_template_is_private_and_parses(tmp_path):
    path = str(tmp_path / "sub" / "config.toml")
    config.write_template(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # every setting is commented out, so it loads as empty
    assert resolve({}, env={}, config_path=path).library_path is None
    with pytest.raises(ConfigError):
        config.write_template(path)
    config.write_template(path, force=True)


def test_template_is_valid_when_uncommented(tmp_path):
    lines = []
    for line in config.CONFIG_TEMPLATE.splitlines():
        key = line[2:].split(" =")[0]
        lines.append(
            line[2:] if line.startswith("# ") and key in config.CONFIG_KEYS else line
        )
    cfg = write(tmp_path / "c.toml", "\n".join(lines) + "\n")
    s = resolve({}, env={}, config_path=cfg)
    assert s.platforms == ["ebook"] and s.formats == ["epub", "pdf"]
    assert s.delay == 1.0 and s.cookie_file and s.library_path


def test_explicit_config_path_must_exist(tmp_path):
    missing = str(tmp_path / "missing.toml")
    with pytest.raises(ConfigError, match="does not exist"):
        resolve({}, env={}, config_path=missing)
    with pytest.raises(ConfigError, match="does not exist"):
        resolve({}, env={config.ENV_CONFIG: missing})


def test_missing_default_config_is_fine(tmp_path):
    s = resolve({}, env={"XDG_CONFIG_HOME": str(tmp_path / "none")})
    assert s.library_path is None


def test_toml_error_does_not_quote_the_file(tmp_path):
    cfg = write(tmp_path / "c.toml", 'cookie = "TOPSECRETVALUE\n')
    with pytest.raises(ConfigError) as e:
        resolve({}, env={}, config_path=cfg)
    assert "TOPSECRETVALUE" not in str(e.value)


def test_settings_repr_hides_the_cookie():
    assert "TOPSECRET" not in repr(Settings(cookie="a=TOPSECRET"))
