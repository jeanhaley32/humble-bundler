# humble-bundler

Download your Humble Bundle library from the command line: every ebook, comic, audiobook
and DRM-free game you own, or just the parts you pick.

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


## Install

Requires Python 3.10 or newer.

```sh
pipx install git+https://github.com/jeanhaley32/humble-bundler.git
```

or, inside a virtual environment:

```sh
pip install git+https://github.com/jeanhaley32/humble-bundler.git
```

The command is `hbd`.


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

### 2. Download

```sh
hbd -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary --progress
```

Wrap the cookie in single quotes. Files land in:

```
~/HumbleLibrary/<Bundle name>/<Item name>/<file>
```


## Common recipes

Only ebooks, EPUB format:

```sh
hbd -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -p ebook -i epub
```

Everything except MOBI and PDF:

```sh
hbd -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -e mobi pdf
```

One or two bundles. The key is the last part of the bundle's URL in your library,
`https://www.humblebundle.com/home/library/<key>`:

```sh
hbd -s 'ory_session_xxxx=VALUE' -l ~/HumbleLibrary -k <key> <key>
```

Keep the cookie off the command line by putting it in a file:

```sh
hbd --cookie-file ~/.config/humble-cookie.txt -l ~/HumbleLibrary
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

Run `hbd --help` for the full list.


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
- **Signed URL errors**: Humble may have redeployed. The tool retries and re-reads the action id
  once. If it keeps failing, the site changed shape; please open an issue.


## Not supported

The Humble Trove (`--trove`) and browser-only asm.js games. Their old endpoints no longer exist.


## Credits

Originally written by [Eddy Hintze](https://github.com/xtream1101) as humblebundle-downloader.
Ported to the rebuilt Humble site and maintained by [Jean Haley](https://github.com/jeanhaley32).


## License

MIT. See [LICENSE](LICENSE).
