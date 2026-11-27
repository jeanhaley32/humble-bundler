"""Helpers for reading the React Server Components (RSC) data Humble Bundle's
Next.js site embeds in its pages and returns from server actions."""

import re
import json

_PUSH_RE = re.compile(r"self\.__next_f\.push\(\[\s*1\s*,\s*")
_STRUCTURAL_RE = re.compile(r'["\[\]{}\\]')
_ACTION_LINE_RE = re.compile(r"^[0-9a-fA-F]+:(.*)$")
_decoder = json.JSONDecoder()


def flight_text(html):
    """Join every `self.__next_f.push([1,"..."])` string in a page.

    Each string is a JSON string literal, so it is decoded with the JSON
    decoder (which finds the closing quote correctly even when the payload
    contains escaped quotes) and the decoded pieces are concatenated.
    """
    chunks = []
    pos = 0
    while True:
        m = _PUSH_RE.search(html, pos)
        if m is None:
            break
        start = m.end()
        pos = start
        if start >= len(html) or html[start] != '"':
            continue
        try:
            chunk, end = _decoder.raw_decode(html, start)
        except ValueError:
            continue
        if isinstance(chunk, str):
            chunks.append(chunk)
        pos = end
    return "".join(chunks)


def extract_json(text, start):
    """Return the object or array that begins at text[start] (a `{` or `[`).

    Brackets are matched while skipping over string literals, so brackets and
    quotes inside strings cannot unbalance the match.
    """
    if start >= len(text) or text[start] not in "{[":
        raise ValueError("no JSON object or array at offset {}".format(start))
    depth = 0
    pos = start
    in_string = False
    while True:
        m = _STRUCTURAL_RE.search(text, pos)
        if m is None:
            raise ValueError("unterminated JSON starting at offset {}".format(start))
        c = m.group()
        pos = m.end()
        if in_string:
            if c == "\\":
                pos += 1  # skip the escaped character
            elif c == '"':
                in_string = False
            continue
        if c == '"':
            in_string = True
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:pos])


def find_json_values(text, key):
    """Yield every JSON object/array stored under `"key":` anywhere in text."""
    marker = '"{}":'.format(key)
    pos = 0
    while True:
        idx = text.find(marker, pos)
        if idx == -1:
            return
        start = idx + len(marker)
        pos = start
        if start < len(text) and text[start] in "{[":
            try:
                yield extract_json(text, start)
            except ValueError:
                continue


def parse_action_response(text):
    """Return the first `<id>:{...}` line of a server action response that is
    a JSON object with an `ok` field, or None when there isn't one."""
    for line in text.splitlines():
        m = _ACTION_LINE_RE.match(line)
        if m is None:
            continue
        payload = m.group(1).strip()
        if not payload.startswith("{"):
            continue
        try:
            value = json.loads(payload)
        except ValueError:
            continue
        if isinstance(value, dict) and "ok" in value:
            return value
    return None
