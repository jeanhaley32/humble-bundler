import json

import pytest

from humblebundle_downloader import rsc
from tests.fakes import flight_html


def test_flight_text_joins_pieces_split_mid_value():
    text = '1:{"a":"quote \\" and ] bracket","b":[1,2]}\n2:"x"\n'
    html = flight_html(text, piece_size=7)
    assert html.count("self.__next_f.push([1,") > 3
    assert rsc.flight_text(html) == text


def test_flight_text_ignores_other_push_kinds_and_scripts():
    html = (
        "<script>self.__next_f.push([0])</script>"
        '<script>self.__next_f.push([1,"abc"])</script>'
        '<script>console.log("self.__next_f.push([1,nope])")</script>'
        '<script>self.__next_f.push([1,"def"])</script>'
    )
    assert rsc.flight_text(html) == "abcdef"


def test_extract_json_object_with_brackets_inside_strings():
    value = {"t": 'a "b" ] } [ { \\ c', "n": [1, {"x": "}"}]}
    text = "prefix {} suffix".format(json.dumps(value))
    assert rsc.extract_json(text, text.index("{")) == value


def test_extract_json_unterminated_raises():
    with pytest.raises(ValueError):
        rsc.extract_json('{"a":[1,2', 0)


def test_extract_json_requires_open_bracket():
    with pytest.raises(ValueError):
        rsc.extract_json("abc", 0)


def test_find_json_values_yields_each_occurrence_and_skips_non_containers():
    text = '"items":"$undefined",' '"items":[{"a":"]"}],' 'x:"items":{"b":1}'
    assert list(rsc.find_json_values(text, "items")) == [[{"a": "]"}], {"b": 1}]


def test_parse_action_response_finds_ok_line():
    text = '0:{"a":"$@1"}\n1:{"ok":true,"data":{"signedUrls":{}}}\n'
    assert rsc.parse_action_response(text) == {"ok": True, "data": {"signedUrls": {}}}


def test_parse_action_response_none_when_absent():
    assert rsc.parse_action_response("Server action not found.") is None
    assert rsc.parse_action_response('1:{"nope":1}\n2:"s"\n') is None
