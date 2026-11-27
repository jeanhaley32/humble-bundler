# humble-bundler

Browse and download your Humble Bundle library from the command line, from Python, or through an
AI assistant: every ebook, comic, audiobook and DRM-free game you own, or just the parts you pick.

humble-bundler is a maintained fork of
[xtream1101/humblebundle-downloader](https://github.com/xtream1101/humblebundle-downloader).
Upstream stopped development in 2025. When Humble rebuilt its website in late 2026, the old
API and login cookie went away and upstream no longer worked. This fork talks to the new site.

> Not affiliated with or endorsed by Humble Bundle, Inc. It reads the same pages your browser
> does when you are logged in, so it can break whenever Humble changes its site. Use it only
> for content you own.


## What it does

- Downloads your whole library, or only the bundles you name.
- Re-runs only fetch what is new or missing, tracked in a `.cache.json` in the download folder.
- Filters by platform (`ebook`, `audio`, `video`, ...) and by file type (`epub`, `pdf`, ...).
- Checks every transfer against what the server sent. Humble's published checksums are
  out of date for some re-uploaded files, so a mismatch with those is a warning, not a failure.
- Writes each file atomically, so an interrupted run never leaves a half file under the real name.
- Keeps your login cookie on `humblebundle.com`. Files come from Humble's CDN through
  short-lived signed links, and the cookie is never sent there.
- Works headless, so it runs fine on a server or in a scheduled job.
- `list` and `show` print your library as text or JSON, so scripts can use it.
- Ships an optional [MCP server](#use-it-from-an-ai-assistant-mcp) so an assistant such as Claude can search
  your library and download files for you, with the cookie kept out of the conversation.
- The pieces are a Python library too: `humble_bundler.HumbleClient` does the talking to Humble
  and has no command line in it.


## Install

Requires Python 3.10 or newer.

```sh
pipx install git+https://github.com/jeanhaley32/humble-bundler.git
```

To also get the MCP server, add the `mcp` extra:

```sh
pipx install 'humble-bundler[mcp] @ git+https://github.com/jeanhaley32/humble-bundler.git'
```

or, inside a virtual environment:

```sh
pip install 'humble-bundler[mcp] @ git+https://github.com/jeanhaley32/humble-bundler.git'
```

Leave out `[mcp]` if you only want the command line. This installs `humble-bundler` (and `hbd`, a
shorter alias for the same command) and, with the extra, `humble-bundler-mcp`.


## Quick start


### 1. Copy your session cookie

The tool logs in as you by reusing your browser session.

1. Log in at [humblebundle.com](https://www.humblebundle.com) in a desktop browser.
2. Open the developer tools (F12, or Cmd+Option+I on a Mac).
3. Go to **Application** (Chrome, Edge) or **Storage** (Firefox), then **Cookies**,
   then `https://www.humblebundle.com`.
4. Find the cookie whose name starts with `ory_session_`. The part after that differs per account.
5. Copy its name and value as `name=value`.

Treat this cookie like a password: anyone holding it can act as you on Humble until you log out.
Log out of Humble when you are done to invalidate it.


### 2. Check it works

```sh
humble-bundler login-check -s 'ory_session_xxxx=VALUE'
```

Wrap the cookie in single quotes. To keep it off the command line, see [Configuration](#configuration).


### 3. Download

```sh
humble-bundler download -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary --progress
```

Files land in:

```text
~/HumbleLibrary/<Bundle name>/<Item name>/<file>
```


## Configuration

Settings are taken from the first of these that has them:

1. command line flags
2. environment variables
3. the config file

| Setting | Flag | Environment variable | Config file key |
|---|---|---|---|
| Cookie file | `-c`, `--cookie-file` | `HUMBLE_BUNDLER_COOKIE_FILE` | `cookie_file` |
| Raw cookie | `-s`, `--session-auth` | `HUMBLE_BUNDLER_COOKIE` | `cookie` |
| Library folder | `-l`, `--library-path` | `HUMBLE_BUNDLER_LIBRARY` | `library_path` |
| Platforms | `-p`, `--platform` | | `platforms` |
| File types | `-i`, `--include` | | `formats` |
| Seconds between requests | `--delay` | | `delay` |

The cookie is chosen as one unit: the first place that gives a cookie or a cookie file wins,
and a cookie file beats a raw cookie from the same place. An explicit `-e` (exclude) on the command line
replaces the `formats` from the config file.

The config file is `$XDG_CONFIG_HOME/humble-bundler/config.toml`, which is
`~/.config/humble-bundler/config.toml` when `XDG_CONFIG_HOME` is not set. Use `--config PATH` or
`HUMBLE_BUNDLER_CONFIG` to read a different one. Create a commented template (readable only by you) with:

```sh
humble-bundler config init
```

```toml
library_path = "~/HumbleLibrary"
cookie_file = "~/.config/humble-bundler/cookie.txt"
platforms = ["ebook"]
formats = ["epub", "pdf"]
delay = 1.0
```

A raw `cookie = "..."` is allowed in the file but discouraged. If the file (or the cookie file) can be read by
other users, you get a warning telling you to `chmod 600` it.


## Commands

```text
humble-bundler list [-q QUERY] [--json]    List the bundles in your library
humble-bundler show KEY [--json]           Items and files of one bundle
humble-bundler download [options]          Download (the default, see below)
humble-bundler login-check [--json]        Check that the cookie is accepted
humble-bundler config init [--path P] [--force]   Write a config file template
```

`list` and `show` print plain text, or JSON with `--json`:

```sh
humble-bundler list -q python --json
```

```json
[
  {"key": "AbCdEfGh1234", "title": "Python Books Bundle"}
]
```

```sh
humble-bundler show AbCdEfGh1234 --json
```

```json
{
  "key": "AbCdEfGh1234",
  "title": "Python Books Bundle",
  "items": [
    {
      "id": "00000000-0000-4000-2000-000000000001",
      "title": "Learning Python",
      "files": [
        {"name": "learning-python.epub", "format": "epub", "platform": "ebook",
         "download_key": "learning_python_ebook", "size": 1234567, "md5": "...", "sha1": "..."}
      ]
    }
  ]
}
```

The key of a bundle is the last part of its URL in your library. `login-check` exits with 0 when logged in,
1 when not, and 2 when Humble's answer could not be read.

Running the program with options but no command, as in `humble-bundler -s '...' -l ~/HumbleLibrary`, is the
same as `download`, so scripts written for earlier versions keep working.


## Use it from Python

```python
from humble_bundler import HumbleClient, Downloader

client = HumbleClient(cookie_file="cookie.txt", delay=1.0)
if client.is_logged_in():
    bundles = client.library()                   # key and title only
    bundle = client.bundle(bundles[0].key)       # items, files, formats, sizes
    urls = client.signed_urls(bundle.key, [bundle.items[0].id])

report = Downloader("HumbleLibrary", cookie_path="cookie.txt", ext_include=["epub"]).start()
print(report.counts())                           # downloaded, present, failed...
```

`Downloader(..., dry_run=True)` only reports what it would fetch.


## Common recipes

Only ebooks, EPUB format:

```sh
humble-bundler download -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -p ebook -i epub
```

Everything except MOBI and PDF:

```sh
humble-bundler download -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -e mobi pdf
```

One or two bundles. The key is the last part of the bundle's URL in your library,
`https://www.humblebundle.com/home/library/<key>`:

```sh
humble-bundler download -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -k <key> <key>
```

Keep the cookie off the command line by putting it in a file:

```sh
humble-bundler download --cookie-file ~/.config/humble-bundler/cookie.txt -l ~/HumbleLibrary
```

The file can hold a raw cookie string (`ory_session_xxxx=VALUE`) or a Netscape-format cookie
export. Only `humblebundle.com` cookies from it are used.


## Options

| Flag | What it does |
|---|---|
| `-s`, `--session-auth` | The session cookie as `ory_session_xxxx=VALUE`. |
| `-c`, `--cookie-file` | Read the cookie from a file instead. |
| `-l`, `--library-path` | Folder to download into. Required. |
| `-p`, `--platform` | Only these platforms, e.g. `ebook audio`. |
| `-i`, `--include` | Only these file extensions, e.g. `epub pdf`. |
| `-e`, `--exclude` | Skip these file extensions. |
| `-k`, `--keys` | Only these bundles. |
| `-u`, `--update` | Re-download files whose published version changed. The old file is kept with a date suffix. |
| `--progress` | Show a progress bar per file. |
| `--torrents` | Also fetch the `.torrent` files. |
| `--strict-checksums` | Fail a download when it does not match Humble's published checksum. |
| `--delay` | Seconds between requests, default 1. |
| `--config` | Read this config file instead of the default one. |

Run `humble-bundler download --help` for the full list.


## Use it from an AI assistant (MCP)

`humble-bundler-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server (stdio) that lets an
assistant search your library and download files. Install it with the `mcp` extra (see [Install](#install)).

It reads the same configuration as the command line (environment variables and the config file), so set up the
cookie and the library folder first and check them with `humble-bundler login-check`. The cookie is only ever read
by the server. It is not a tool argument, and the assistant never sees it, not even in an error message.

Register it with Claude Code:

```sh
claude mcp add humble-bundler \
  --env HUMBLE_BUNDLER_COOKIE_FILE=$HOME/.config/humble-bundler/cookie.txt \
  --env HUMBLE_BUNDLER_LIBRARY=$HOME/HumbleLibrary \
  -- humble-bundler-mcp
```

Or add it to Claude Desktop (`claude_desktop_config.json`) or any client that takes an `mcpServers` block.
Use absolute paths, as these clients do not expand `~` or `$HOME`:

```json
{
  "mcpServers": {
    "humble-bundler": {
      "command": "humble-bundler-mcp",
      "env": {
        "HUMBLE_BUNDLER_COOKIE_FILE": "/home/you/.config/humble-bundler/cookie.txt",
        "HUMBLE_BUNDLER_LIBRARY": "/home/you/HumbleLibrary"
      }
    }
  }
}
```

If `humble-bundler-mcp` is not on the client's `PATH` (pipx puts it in `~/.local/bin`), give the full path as
the `command`. You can leave `env` out altogether if everything is in the config file.

| Tool | What it does |
|---|---|
| `login_status` | Whether the cookie is accepted. Call this first. |
| `list_bundles(query?, platform?)` | Bundles in the library. `platform` reads each match, so use `query` too. |
| `get_bundle(key)` | The items of a bundle and their files (name, format, platform, size). |
| `search_items(query, format?)` | Search item titles, bundle titles and file names across the library. |
| `download_item(bundle_key, item_id, formats?)` | Download one item. |
| `download_bundle(key, formats?, platforms?)` | Download one bundle. |
| `sync_library(formats?, platforms?, dry_run=True, start_at?)` | Download everything. Dry run by default. |

Downloads always go under the configured library folder, and only plain identifiers are accepted as bundle keys,
item ids, formats and platforms, so a request cannot reach outside it. Results are short: counts, paths
relative to the library folder, and any warnings.

Tool calls are synchronous but bounded: each stops after 10 files or 45 seconds (checked between files and
bundles, so one very large file can run over) and says so in its result, and calling it again carries on where
it stopped, because files already downloaded are skipped. Humble is asked for one page per bundle, so searching a
large library or a dry-run `sync_library` can take several calls too. Change the limits with
`HUMBLE_BUNDLER_MCP_MAX_FILES` and `HUMBLE_BUNDLER_MCP_TIME_BUDGET` (seconds).


## Security

- The session cookie is as good as your password for Humble until you log out. Do not paste it into chats, issues
  or shell history. A command line flag shows up in the process list, so prefer a cookie file or an environment
  variable.
- Keep the cookie file and the config file readable only by you (`chmod 600`). The tool warns when they are not.
- The cookie is only sent to `humblebundle.com`, never to the download servers.
- The MCP server never takes the cookie as an argument, never returns it, and removes it from error messages.
  Anything you grant the assistant access to, such as an MCP configuration with the cookie in it, can be read by
  the programs that read that configuration, so a cookie file referenced by path is better than the cookie itself.
- Log out of Humble in your browser to invalidate the cookie when you are done.


## How it works

1. `GET /home/library` returns your bundles, embedded in the page as Next.js data.
2. `GET /home/library/<key>` lists each item in a bundle and its files.
3. A `POST` to that same page calls the site's `getSignedUrlsForEntitlements` action. It returns
   a signed CDN link for every file. The action's id changes when Humble redeploys, so the tool
   reads it from the page's JavaScript on each run.
4. Each file is downloaded from the signed link and checked against the response size and ETag.


## Troubleshooting

- **"not logged in"**: the cookie expired or was copied incompletely. Log in again and copy a
  fresh `ory_session_` cookie. The old `_simpleauth_sess` cookie no longer exists.
- **Checksum warnings**: expected for some re-uploaded files. The file is kept. Use
  `--strict-checksums` if you would rather it fail.
- **MCP tools say "No cookie configured"**: the client starts the server with its own environment, not your
  shell's. Put the variables in the client's `env` block or in the config file.
- **Signed URL errors**: Humble may have redeployed. The tool retries and re-reads the action id
  once. If it keeps failing, the site changed shape; please open an issue.


## Not supported

The Humble Trove (`--trove`) and browser-only asm.js games. Their old endpoints no longer exist.


## Credits

Originally written by [Eddy Hintze](https://github.com/xtream1101) as humblebundle-downloader.
Ported to the rebuilt Humble site and maintained by [Jean Haley](https://github.com/jeanhaley32).


## License

MIT. See [LICENSE](LICENSE).
