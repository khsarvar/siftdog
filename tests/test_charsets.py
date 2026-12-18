"""Decoding pages as browsers do (charsets.py): which labels count, where a page's own
declaration is read, and which encodings are refused."""

import codecs

import pytest

from siftdog import charsets
from siftdog.charsets import UnsupportedCharset, decode, get_encoding, prescan


def test_every_encoding_of_the_standard_is_decoded_or_refused():
    for name in charsets._LABELS:
        assert name in charsets._CODECS or name in charsets._REFUSED or name == "x-user-defined"


@pytest.mark.parametrize("codec", sorted(set(charsets._CODECS.values())))
def test_no_codec_raises_on_any_bytes(codec):
    # Whatever a page sends, decoding must not raise: an exception out of fetch() fails the
    # whole request, not just that URL.
    junk = bytes(range(256)) + b"\x81<\xff\xfe\x00\x1b$B<p>\xd8\x00" + bytes(range(255, -1, -1))
    assert isinstance(junk.decode(codec, errors="replace"), str)


@pytest.mark.parametrize(
    "label",
    # Python decodes all of these (or knows the name), browsers none: UTF-7 and the escape codecs
    # turn ASCII into markup, EBCDIC moves it, and hex, base64 and friends aren't text encodings.
    [
        "utf-7",
        "unicode_escape",
        "raw_unicode_escape",
        "punycode",
        "cp500",
        "hex",
        "base64",
        "rot13",
        "zlib",
        "idna",
        "undefined",
        "utf-32",
        "bogus",
        "",
    ],
)
def test_labels_browsers_dont_know_are_ignored(label):
    body = f'<meta charset="{label}"><p>+ADw-caf\u00e9</p>'.encode()
    assert decode(body, "text/html", None).endswith("<p>+ADw-café</p>")
    assert decode(body, "text/html", label).endswith("<p>+ADw-café</p>")


def test_labels_are_matched_as_the_standard_matches_them():
    assert get_encoding("\tUTF8 ") == "UTF-8"
    assert get_encoding("Latin1") == "windows-1252"  # as browsers decode it
    assert get_encoding("\u212aoi8-r") is None  # KELVIN SIGN: ASCII case-insensitive only


@pytest.mark.parametrize(
    "head, encoding",
    [
        (b'<meta charset="windows-1252">', "windows-1252"),
        (b"<META CHARSET=Windows-1252>", "windows-1252"),
        (b'<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">', "Shift_JIS"),
        (b"<meta content='text/html;charset=\"euc-kr\"' http-equiv=content-type>", "EUC-KR"),
        # content= counts only with http-equiv="Content-Type".
        (b'<meta content="text/html; charset=Shift_JIS">', None),
        # Not inside a comment, nor inside another tag's attribute value.
        (b'<!-- <meta charset="iso-8859-1"> --><meta charset="utf-8">', "UTF-8"),
        (b'<!-- <meta charset="iso-8859-1"> -->', None),
        (b'<!--><meta charset="windows-1252">', "windows-1252"),
        (b'<a title="<meta charset=windows-1252>">x</a>', None),
        # An unknown label doesn't end the scan.
        (b'<meta charset="utf-7"><meta charset="windows-1252">', "windows-1252"),
        # Read from ASCII-compatible bytes, a UTF-16 label can't be right.
        (b'<meta charset="utf-16">', "UTF-8"),
        (b'<meta charset="x-user-defined">', "windows-1252"),
        # An XML declaration counts only at the very start, and only without a <meta> charset.
        (b'<?xml version="1.0" encoding="windows-1252"?><p>', "windows-1252"),
        (b'<?xml version="1.0" encoding="windows-1252"?><meta charset="utf-8">', "UTF-8"),
        (b' <?xml version="1.0" encoding="windows-1252"?>', None),
        (b"<?xml version='1.0' encoding='utf-16'?>", "UTF-8"),
        ("<?xml".encode("utf-16-le"), "UTF-16LE"),
    ],
)
def test_prescan_finds_what_browsers_find(head, encoding):
    assert prescan(head) == encoding


def test_a_meta_charset_after_the_first_1024_bytes_is_not_read():
    body = b"<p>" + b"x" * 1100 + b'</p><meta charset="windows-1252"><p>caf\xc3\xa9</p>'
    assert decode(body, "text/html", None).endswith("<p>café</p>")


def test_declarations_count_only_where_browsers_read_them():
    # text/plain shows a <meta> as text; an XML parser reads only the XML declaration.
    meta = b'<meta charset="iso-8859-1"> caf\xc3\xa9'
    assert decode(meta, "text/plain", None).endswith("café")
    assert decode(meta, "application/xml", None).endswith("café")
    xml = b'<?xml version="1.0" encoding="windows-1252"?><a>caf\xe9</a>'
    assert decode(xml, "application/xml", None).endswith("<a>café</a>")
    assert decode(xml, "text/html", None).endswith("<a>café</a>")


def test_byte_order_mark_then_header_then_page():
    assert decode(codecs.BOM_UTF8 + "café".encode(), "text/html", "windows-1252") == "café"
    assert decode("café".encode("utf-16-le"), "text/html", "utf-16") == "café"
    page = b'<meta charset="utf-8">caf\xe9'
    assert decode(page, "text/html", " Windows-1252 ").endswith("café")


def test_x_user_defined_maps_high_bytes_to_private_use():
    assert decode(b"a\x80\xff", "text/html", "x-user-defined") == "a\uf780\uf7ff"


@pytest.mark.parametrize(
    "body, charset",
    [
        (b"\x1b$B<d\x1b(B<p>x</p>", "iso-2022-jp"),
        (b'<meta charset="iso-2022-jp"><p>x</p>', None),
        (b"<p>x</p>", "iso-2022-kr"),
        (b'<meta charset="hz-gb-2312"><p>x</p>', None),
    ],
)
def test_iso_2022_jp_and_replacement_encodings_are_refused(body, charset):
    with pytest.raises(UnsupportedCharset):
        decode(body, "text/html", charset)
