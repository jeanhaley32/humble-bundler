# Humble Bundle Downloader

[![PyPI](https://img.shields.io/pypi/v/humblebundle-downloader.svg)](https://pypi.python.org/pypi/humblebundle-downloader)
[![PyPI](https://img.shields.io/pypi/l/humblebundle-downloader.svg)](https://pypi.python.org/pypi/humblebundle-downloader)

**Download all of your content from your Humble Bundle Library!**  

The first time this runs it may take a while because it will download everything.
After that it will only download the content that has been updated or is missing.  


## Features

- downloads new and updated content from your Humble Bundle Library on each run _(only check for updates if using `--update`)_
- cli command for easy use (downloading will also work on a headless system)
- works for SSO and 2FA accounts (you log in in your browser and hand over the session cookie)
- optional progress bar for each item downloaded _(`--progress` flag)_
- optional filter by file types using an include _or_ exclude list _(`--include/--exclude` flag)_
- optional filter by platform types like video, ebook, etc... _(`--platform` flag)_
- downloads are verified against the server's Content-Length/ETag (and compared with Humble's published md5/sha1, see `--strict-checksums`), torrents are skipped unless asked for _(`--torrents` flag)_


## Install


### Using PIP

`pip install humblebundle-downloader`


### Using docker

Remember to mount your download directory in the container using dockers `-v` argument.
`docker run ghcr.io/xtream1101/humblebundle-downloader -h`


## Instructions


### 1. Getting your session cookie

Humble Bundle rebuilt its site, and logging in now sets a cookie named `ory_session_<something>`
(the part after `ory_session_` differs per account). The tool needs that cookie.

- **Method 1 (recommended)**
    - Log in to humblebundle.com in your browser, open the developer tools (Application/Storage tab, Cookies)
      and copy the cookie whose name starts with `ory_session_`.
    - Pass the whole cookie as `name=value`: `-s 'ory_session_xxxx=VALUE'`. Wrap it in single quotes.
      A bare value without the `name=` part is rejected.

- **Method 2**
    - Export your cookies in the Netscape format using an extension and pass the file with `--cookie-file`.
      Only cookies for `humblebundle.com` are used, everything else in the file is ignored.
    - A text file holding a raw cookie string (`ory_session_xxxx=VALUE; other=value`) also works.
      If your exported cookie file is not working, it may be a formatting issue.
      This can be fixed by running the command `curl -b cookies.orig.txt --cookie-jar cookies.txt http://bogus`

The cookie is only ever sent to `humblebundle.com`. The files themselves are downloaded from Humble's CDN
using signed links, and your cookie is not sent there.
If the cookie is missing or has expired the tool stops and says you are not logged in; copy a fresh one.


### 2. Downloading your library

Use the following command to download your Humble Bundle Library:  
`hbd --session-auth 'ory_session_xxxx=VALUE' --library-path "Downloaded Library" --progress`  
_If using the docker image, exclude the `hbd` part of the command_

This directory structure will be used:  
`Downloaded Library/Purchase Name/Item Name/downloaded_file.ext`


## Notes

- Inside your library folder a file named `.cache.json` is saved and keeps track of the files that have been downloaded.
  This way running the download command again pointing to the same directory will only download new or updated files.
- Use `--help` with all `hbd` commands to see available options
- Find supported platforms for the `--platform` flag by visiting your Humble Bundle Library
  and look under the **Platform** dropdown
- Download select bundles by using the `-k` or `--keys` flag.
  Find the key by opening the bundle in your library, it is the last part of the url:
  `https://www.humblebundle.com/home/library/<key>`.
- Humble's published md5/sha1/size are stale for some re-uploaded files. A difference is logged as a warning and the file
  is kept; add `--strict-checksums` to fail those downloads instead.
- Requests are spaced out by `--delay` seconds (default 1) to be gentle on Humble's servers.
- `--update` compares the checksum Humble publishes with the one recorded when the file was downloaded.
  If it changed, the old file is renamed with a date and the new one is downloaded.
- Files downloaded by older versions of this tool (same `Purchase Name/Item Name/` layout) are recognised
  by their checksum and are not downloaded again.

### Not supported since the site rebuild

- The Humble Trove (`--trove`) and browser-only asm.js games. The old downloader's endpoints for these no longer exist.
  Trove will print a message and do nothing.
