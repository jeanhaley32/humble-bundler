# Change log


## 1.0.0

humble-bundler becomes a reusable client with a command line and an optional MCP server. The program keeps
working the way 0.5.0 did, but the names changed, so this is a major release.

- Renamed: the package is `humble_bundler`, the distribution `humble-bundler`, and the command `humble-bundler`.
  `hbd` stays as an alias
- Packaging moved from poetry to a standard `pyproject.toml` (hatchling), so `pip` and `pipx` can install it
  straight from git. `poetry.lock` is gone and the unused `parsel` dependency was dropped
- New `humble_bundler.client.HumbleClient`: `is_logged_in()`, `library()`, `bundle(key)`, `signed_urls()` and
  `download_file()`, with small `Bundle`/`Item`/`File` dataclasses. It has no command line in it. The sync logic
  stays in `DownloadLibrary` (also `Downloader`), which now returns a `SyncReport` of what it did and takes
  `dry_run`, `item_ids`, `max_files`, `time_budget` and `start_at`
- Commands: `list`, `show`, `download`, `login-check` and `config init`. `list` and `show` take `--json`.
  Options without a command still mean `download`. The word `download` used to raise a deprecation error and is
  now a real command
- Configuration: flags, then `HUMBLE_BUNDLER_COOKIE`, `HUMBLE_BUNDLER_COOKIE_FILE` and `HUMBLE_BUNDLER_LIBRARY`,
  then `$XDG_CONFIG_HOME/humble-bundler/config.toml`. `-l`, `-c` and `-s` are no longer required flags, because the
  values can come from there. A cookie in a config file or a cookie file that other users can read gives a warning
- `--delay` has no default on the command line any more; the default of 1 second is applied after the config
  file is read
- Optional MCP server, `humble-bundler-mcp` (`pip install 'humble-bundler[mcp]'`), with tools to check the login,
  list and search the library, and download items, bundles or everything (a dry run by default). The cookie is
  never a tool argument or part of a result, downloads stay inside the library folder, and each call is bounded
- The cookie must be a well formed cookie (RFC 6265: no line breaks, spaces or control characters), whether it
  comes from a string, a raw cookie file or a Netscape file. The error for one that is not never repeats it, and
  errors shown to the MCP client are our own messages or only the name of the kind of error
- Bundle failures are logged without a traceback. File and folder names are made safe on Windows too (both
  path separators, reserved names such as `CON`, trailing dots and spaces), titles and ids are cleaned before they
  become folder names, folders are checked to be inside the library before anything is read, and a `.part` file
  that is a symlink is refused
- A Netscape cookie export may hold cookies that are not well formed (site preferences with JSON in them are
  common): only the `ory_session_*` cookie has to be, the others are skipped with their names logged
- `.cache.json` keeps its file mode when it is rewritten (a new one gets the mode any new file would, 0666 less
  the umask)
- `sync_library` resumes by bundle key rather than by position, so purchases made meanwhile do not move it
- An explicit `--config` path (or `HUMBLE_BUNDLER_CONFIG`) that does not exist is an error
- MCP: tool arguments have real types in the schema (`dry_run` is a boolean, `start_at` an integer, lists are
  arrays), `sync_library` resumes a real run where it stopped, `next_start_at` is the first bundle with files
  left, one download runs at a time, and the library listing is cached for five minutes (`refresh`)
- Logging is configured when the command runs rather than when the module is imported. `HUMBLE_BUNDLER_LOGLEVEL`
  is the new name of `HBD_LOGLEVEL`, which still works


## 0.5.0

Support the rebuilt Humble Bundle site. The old API (`/api/v1/order`, `/api/v1/user/download/sign`)
and the `_simpleauth_sess` cookie no longer exist, so this is a breaking release.

- Login is now the `ory_session_*` cookie: `-s 'ory_session_xxxx=VALUE'` (the full `name=value`), or `--cookie-file`
  with a Netscape file or a raw cookie string. Cookies are scoped to `humblebundle.com` and are never sent to the CDN.
  A logged out session is detected and reported
- The library and bundle pages are read from the Next.js (RSC) data embedded in the pages
- Download links come from the site's `getSignedUrlsForEntitlements` server action, one request per bundle.
  Its id changes with each site deploy so it is found from the site's JS and looked up again once if it stops working
- Downloads are written to a `.part` file and renamed once complete. The transfer is verified against the response's
  Content-Length and, when it is a plain md5, its ETag
- Humble's catalog md5/sha1/size is stale for some re-uploaded files, so a difference from the catalog is only a
  warning and the file is kept. The md5/sha1 of the file on disk is recorded in `.cache.json`, and `--update` compares
  the catalog value with the one seen at download time. `--strict-checksums` makes a catalog mismatch fail the download
- A signed url request that is not accepted is retried once with the same action id before the action id is looked up again
- Retries for network errors and 429/5xx, and `--delay` between requests
- Torrent files are skipped unless `--torrents` is given
- `-k/--keys` now takes the bundle id from the bundle's library url
- `.cache.json` keys changed (they now use the item id). Files already on disk with a matching checksum are
  recognised and not downloaded again. `--update` now compares checksums instead of `Last-Modified`
- Removed: Humble Trove and asm.js game downloads (`--trove` is still accepted and does nothing)
- Tests were rewritten around synthetic fixtures with all HTTP mocked


## 0.4.3

- Added support for asm games ([#75](https://github.com/xtream1101/humblebundle-downloader/pull/75))


## 0.4.2

- Added public docker image
- New version just to make sure the updated ci/cd pipeline is working, no code changes in this release


## 0.4.1

- Fixed crash when missing cli args ([#48](https://github.com/xtream1101/humblebundle-downloader/pull/48))
- Updated the Trove url ([#59](https://github.com/xtream1101/humblebundle-downloader/pull/59))
- Using [pre-commit](https://pre-commit.com/) hooks for formatting and linting
- Moved from setuptools to poetry for packaging


## 0.4.0

- Deprecate the `download` argument. It is no longer needed since that is the only action that can be taken


## 0.3.4

- Merged in [PR 35](https://github.com/xtream1101/humblebundle-downloader/pull/35) to fix some trove games not downloading


## 0.3.3

- Fixed crashing when file is missing on humblebundle
- Updated cookie info in readme
    - Supports passing in the cookie value of `_simpleauth_sess` by using `--session-auth`


## 0.3.1

- Added support for netscape cookies


## 0.3.0

- pip install now requires python version 3.4+
- `--trove` will only download trove products, nothing else
- Filtering flags now work when downloading trove content


## 0.2.2

- Confirm the download is complete by checking the expected size to what downloaded
- Fixed the platform filter


## 0.2.1

- Fixed include & exclude logic being switched in v0.2.0


## 0.2.0

- Added **Humble Trove** support _(`--trove` to also check/download trove content)_
- Now by default only new content is downloaded. Use `--update` to also check for updated content


## 0.1.3

- Fixed re-downloading for real this time
    - Only use the url last modified time as the check for new versions


## 0.1.2

- Stop using md5 & sha1 hashes to check if file is unique (was creating duplicate downloads of the same file)
- Strip periods from end of directory & file names
- Rename older versions of a file before download the new one


## 0.1.1

- Delete failed downloaded files


## 0.1.0

- Filename saved is now the original name of the file
- key used in cache is different due to changing the file name
    - _this may result in duplicate downloads if you have run the older version_
- Support for downloading a single Bundle/Purchase by using the
  flag `-k` or `--key` and getting the key from the url of a purchase


## 0.0.8

- gen-cookies now works with SSO feature and 2FA logins
- Added `--include` & `--exclude` cli args to filter file types


## 0.0.7

- Replace `:` with `-` in filenames
- Ignore items that do not have a web url


## 0.0.6

- Started change log
- Added more detail to readme
- Removed the use of f-strings to support more python versions
- Fixed bug where folders and files were only a single letter
