"""Synthetic stand-ins for humblebundle.com, built to mirror the structure of
the site's pages. Every id, title, file name and signature here is made up."""

import io
import json
import hashlib
from urllib.parse import urlsplit

import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

ACTION_ID = "7f" * 21
STALE_ACTION_ID = "40" * 21
DECOY_ACTION_ID = "60" * 21


def make_id(kind, n):
    return "00000000-0000-4000-{}-{:012d}".format(kind, n)


def sha(data, algorithm="md5"):
    return hashlib.new(algorithm, data).hexdigest()


def flight_html(rsc_text, piece_size=97):
    """Wrap RSC text in script tags the way Next.js does, cutting the text
    into pieces so values are split across pushes."""
    pieces = [rsc_text[i : i + piece_size] for i in range(0, len(rsc_text), piece_size)]
    scripts = "".join(
        "<script>self.__next_f.push([1,{}])</script>".format(json.dumps(p))
        for p in pieces
    )
    return (
        "<html><head></head><body>"
        "<script>self.__next_f.push([0])</script>" + scripts + "</body></html>"
    )


def library_html(bundle_ids, extra_titles=True):
    items = []
    for n, bundle_id in enumerate(bundle_ids):
        title = 'Synthetic Bundle {} [x] {{y}} "quoted"'.format(n)
        items.append(
            {
                "id": bundle_id,
                "title": title,
                "subTitle": "$undefined",
                "itemType": "content-entitlement",
                "type": "bundle",
                "userId": make_id("8000", 1),
                "productEntitlementId": bundle_id,
                "collection": "product-entitlements",
                "entitlements": {
                    "keys": [],
                    "downloads": [{"id": bundle_id, "type": "bundle"}],
                },
            }
        )
    rsc_text = (
        '1:"$Sreact.fragment"\n'
        '11:["$","div",null,{"children":["$","$L60",null,{"children":'
        '[["$","$L7f",null,{"vaultItems":[],"bundleItems":'
        + json.dumps(items)
        + ',"showRedeemed":true}]]}]}]\n'
    )
    return flight_html(rsc_text)


def file_struct(name, content, **extra):
    struct = {
        "id": "f" + sha(name.encode())[:23],
        "fileSize": len(content),
        "md5": sha(content),
        "sha1": sha(content, "sha1"),
        "name": name.rsplit(".", 1)[-1].upper(),
        "url": {"web": name, "bittorrent": name + ".torrent"},
    }
    struct.update(extra)
    return struct


def make_item(item_id, title, platform, key, files, **extra):
    """files: {file name: content bytes}"""
    item = {
        "id": item_id,
        "title": title,
        "type": "download_drm_free",
        "redemptionData": {},
        "downloads": [
            {
                "id": make_id("a000", 1),
                "key": key,
                "platform": platform,
                "downloadStruct": [file_struct(n, c) for n, c in files.items()],
            }
        ],
        "signedUrls": "$undefined",
    }
    item.update(extra)
    return item


def bundle_html(bundle_id, title, items, chunk_paths=("/_next/static/chunks/a.js",)):
    rsc_text = (
        '1:"$Sreact.fragment"\n'
        '10:[["children",{"s":{"n":"id","t":"d","k":"' + bundle_id + '"}}]]\n'
        '2:["$","$L6b",null,{"userLibraryItem":'
        + json.dumps(
            {
                "id": make_id("b000", 9),
                "title": title,
                "itemType": "content-entitlement",
                "type": "bundle",
                "entitlements": {
                    "keys": [],
                    "downloads": items,
                    "redemptionGroups": [],
                },
            }
        )
        + "}]\n"
    )
    scripts = "".join('<script src="{}" async></script>'.format(p) for p in chunk_paths)
    return flight_html(rsc_text).replace("</head>", scripts + "</head>")


def chunk_js(action_id, decoy=True):
    js = '"use strict";let a=1;'
    if decoy:
        js += (
            'let y=(0,x.createServerReference)("{}",x.callServer,void 0,'
            'x.findSourceMapURL,"redeemEntitlementAction"),'.format(DECOY_ACTION_ID)
        )
    js += (
        'V=(0,x.createServerReference)("{}",x.callServer,void 0,'
        'x.findSourceMapURL,"getSignedUrlsForEntitlements");'.format(action_id)
    )
    return js


def action_response(signed_urls_by_machine):
    body = {
        "ok": True,
        "data": {
            "signedUrls": signed_urls_by_machine,
            "expiresAt": "2099-01-01T00:00:00.000Z",
        },
    }
    return '0:{"a":"$@1","f":"","b":"x"}\n1:' + json.dumps(body) + "\n"


class FakeSite(BaseAdapter):
    """A requests adapter that serves the synthetic site and records every
    request it receives."""

    CDN = "https://cdn.example-humble.test/humblebundle/"

    def __init__(self):
        super().__init__()
        self.requests = []
        self.logged_in = True
        self.library_pages = {}  # page number -> html
        self.bundles = {}  # bundle id -> (html)
        self.items = {}  # entitlement id -> {download key: [file names]}
        self.files = {}  # file name -> bytes
        self.current_action_id = ACTION_ID
        self.chunks = {}
        self.post_bodies = []
        self.cdn_overrides = {}  # file name -> (status, body)
        self.omit_from_batch = set()
        self.fail_next_posts = 0  # answer "not accepted" this many times

    def close(self):
        pass

    def respond(self, request, status, body, content_type="text/html", headers=None):
        if isinstance(body, str):
            body = body.encode()
        r = requests.Response()
        r.status_code = status
        r._content = body
        r.raw = io.BytesIO(body)
        r.headers = CaseInsensitiveDict(
            {"Content-Type": content_type, "Content-Length": str(len(body))}
        )
        if headers:
            r.headers.update(headers)
        r.url = request.url
        r.request = request
        r.encoding = "utf-8"
        return r

    def send(self, request, **kwargs):
        self.requests.append(request)
        url = request.url
        if url.endswith("/user/settings"):
            flag = "true" if self.logged_in else "false"
            return self.respond(request, 200, '{"logged_in":%s}' % flag)
        if "/_next/static/chunks/" in url:
            path = urlsplit(url).path
            if path in self.chunks:
                return self.respond(request, 200, self.chunks[path])
            return self.respond(request, 404, "")
        if url.startswith(self.CDN):
            return self.serve_cdn(request, url)
        base = "https://www.humblebundle.com/home/library"
        if url.startswith(base) and request.method == "POST":
            return self.serve_action(request)
        if url.startswith(base + "/"):
            bundle_id = url[len(base) + 1 :].split("?")[0]
            if bundle_id in self.bundles:
                return self.respond(request, 200, self.bundles[bundle_id])
            return self.respond(request, 404, "")
        if url.startswith(base):
            page = 1
            if "?page=" in url:
                page = int(url.split("?page=")[1])
            if page in self.library_pages:
                return self.respond(request, 200, self.library_pages[page])
            return self.respond(request, 404, "")
        return self.respond(request, 404, "")

    def serve_cdn(self, request, url):
        name = url[len(self.CDN) :].split("?")[0]
        if name in self.cdn_overrides:
            status, body, *headers = self.cdn_overrides[name]
            return self.respond(request, status, body, headers=(headers or [None])[0])
        if name in self.files:
            return self.respond(
                request, 200, self.files[name], "application/octet-stream"
            )
        return self.respond(request, 404, "")

    def signed(self, name):
        return self.CDN + name + "?t=st=1~exp=2~hmac=0000"

    def serve_action(self, request):
        headers = request.headers
        if headers.get("Next-Action") != self.current_action_id:
            return self.respond(request, 404, "Server action not found.")
        ids = json.loads(request.body)[0]
        self.post_bodies.append(ids)
        if self.fail_next_posts > 0:
            self.fail_next_posts -= 1
            return self.respond(request, 200, '1:{"ok":false}\n', "text/x-component")
        machines = {}
        for item_id in ids:
            if len(ids) > 1 and item_id in self.omit_from_batch:
                continue
            keys = {}
            for key, names in self.items[item_id].items():
                keys[key] = {}
                for name in names:
                    keys[key][name] = self.signed(name)
                    keys[key][name + ".torrent"] = self.signed(name + ".torrent")
            machines["machine_" + item_id[-3:]] = keys
        return self.respond(request, 200, action_response(machines), "text/x-component")

    def add_bundle(self, bundle_id, title, items):
        """items: list of (item_id, title, platform, key, {name: bytes})"""
        built = []
        for item_id, item_title, platform, key, files in items:
            built.append(make_item(item_id, item_title, platform, key, files))
            self.items[item_id] = {key: list(files)}
            self.files.update(files)
            for name, content in files.items():
                self.files[name + ".torrent"] = b"d8:announce0:e"
        self.bundles[bundle_id] = bundle_html(
            bundle_id,
            title,
            built,
            chunk_paths=("/_next/static/chunks/a.js", "/_next/static/chunks/b.js"),
        )
        self.chunks.setdefault("/_next/static/chunks/a.js", "let q=1;")
        self.chunks["/_next/static/chunks/b.js"] = chunk_js(self.current_action_id)

    def humble_requests(self):
        return [
            r
            for r in self.requests
            if "www.humblebundle.com" in r.url and "/_next/static/" not in r.url
        ]

    def cdn_requests(self):
        return [r for r in self.requests if r.url.startswith(self.CDN)]


def attach(dl, site):
    """Route both of a DownloadLibrary's sessions to the fake site."""
    for session in (dl.session, dl.public_session):
        session.mount("https://", site)
    return site


SESSION_COOKIE = "ory_session_synthetic=SYNTHETIC-VALUE%3D%3D"

BUNDLE_A = make_id("1000", 1)
BUNDLE_B = make_id("1000", 2)
ITEM_A1 = make_id("2000", 1)
ITEM_A2 = make_id("2000", 2)
ITEM_B1 = make_id("2000", 3)

PDF = b"%PDF synthetic pdf bytes" * 50
EPUB = b"PK synthetic epub bytes" * 40
MP3 = b"ID3 synthetic audio bytes" * 60


def standard_site():
    """The synthetic site most tests run against: two bundles, three items."""
    site = FakeSite()
    site.library_pages[1] = library_html([BUNDLE_A, BUNDLE_B])
    site.add_bundle(
        BUNDLE_A,
        "Synthetic: Bundle A",
        [
            (
                ITEM_A1,
                "Book One",
                "ebook",
                "book_one_ebook",
                {"book-one.pdf": PDF, "book-one.epub": EPUB},
            ),
            (ITEM_A2, "Album", "audio", "album_audio", {"album.mp3": MP3}),
        ],
    )
    site.add_bundle(
        BUNDLE_B,
        "Synthetic Bundle B",
        [
            (
                ITEM_B1,
                "Book Two",
                "ebook",
                "book_two_ebook",
                {"book-two.pdf": PDF + b"2"},
            )
        ],
    )
    return site


def many_bundles_site(count):
    """A site with `count` bundles of one item and one file each."""
    site = FakeSite()
    keys = [make_id("1000", n) for n in range(count)]
    site.library_pages[1] = library_html(keys)
    for n, key in enumerate(keys):
        site.add_bundle(
            key,
            "Bundle {}".format(n),
            [
                (
                    make_id("2000", n),
                    "Item {}".format(n),
                    "ebook",
                    "key{}".format(n),
                    {"file{}.pdf".format(n): b"content %d" % n},
                )
            ],
        )
    return site


class FakeClock:
    """A clock that only moves when told to."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now
