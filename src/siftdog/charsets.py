"""Decoding fetched pages the way a browser does.

Siftdog removes the text a reader of the page can't see, so it has to read the markup the
reader's browser reads. Decoded with a charset browsers don't use, the bytes a browser shows as
text inside `<div hidden>` can come out as `</div>` and visible text (UTF-7's `+ADw-` is `<`).
So the encoding is picked as the HTML standard picks it (byte order mark, Content-Type charset,
then a prescan of the page for <meta> or an XML declaration, then UTF-8), from the labels of
the WHATWG Encoding Standard only. Python knows many more labels; those are ignored, as browsers
ignore them, and so are unknown ones, so a label can't make decoding fail either.
"""

import codecs
import string


class UnsupportedCharset(Exception):
    pass


# Every label of the Encoding Standard (https://encoding.spec.whatwg.org/encodings.json), by the
# encoding it names.
_LABELS = {
    "UTF-8": "unicode-1-1-utf-8 unicode11utf8 unicode20utf8 utf-8 utf8 x-unicode20utf8",
    "IBM866": "866 cp866 csibm866 ibm866",
    "ISO-8859-2": (
        "csisolatin2 iso-8859-2 iso-ir-101 iso8859-2 iso88592 iso_8859-2 iso_8859-2:1987 l2 latin2"
    ),
    "ISO-8859-3": (
        "csisolatin3 iso-8859-3 iso-ir-109 iso8859-3 iso88593 iso_8859-3 iso_8859-3:1988 l3 latin3"
    ),
    "ISO-8859-4": (
        "csisolatin4 iso-8859-4 iso-ir-110 iso8859-4 iso88594 iso_8859-4 iso_8859-4:1988 l4 latin4"
    ),
    "ISO-8859-5": (
        "csisolatincyrillic cyrillic iso-8859-5 iso-ir-144 iso8859-5 iso88595 iso_8859-5 "
        "iso_8859-5:1988"
    ),
    "ISO-8859-6": (
        "arabic asmo-708 csiso88596e csiso88596i csisolatinarabic ecma-114 iso-8859-6 iso-8859-6-e "
        "iso-8859-6-i iso-ir-127 iso8859-6 iso88596 iso_8859-6 iso_8859-6:1987"
    ),
    "ISO-8859-7": (
        "csisolatingreek ecma-118 elot_928 greek greek8 iso-8859-7 iso-ir-126 iso8859-7 iso88597 "
        "iso_8859-7 iso_8859-7:1987 sun_eu_greek"
    ),
    "ISO-8859-8": (
        "csiso88598e csisolatinhebrew hebrew iso-8859-8 iso-8859-8-e iso-ir-138 iso8859-8 iso88598 "
        "iso_8859-8 iso_8859-8:1988 visual"
    ),
    "ISO-8859-8-I": "csiso88598i iso-8859-8-i logical",
    "ISO-8859-10": "csisolatin6 iso-8859-10 iso-ir-157 iso8859-10 iso885910 l6 latin6",
    "ISO-8859-13": "iso-8859-13 iso8859-13 iso885913",
    "ISO-8859-14": "iso-8859-14 iso8859-14 iso885914",
    "ISO-8859-15": "csisolatin9 iso-8859-15 iso8859-15 iso885915 iso_8859-15 l9",
    "ISO-8859-16": "iso-8859-16",
    "KOI8-R": "cskoi8r koi koi8 koi8-r koi8_r",
    "KOI8-U": "koi8-ru koi8-u",
    "macintosh": "csmacintosh mac macintosh x-mac-roman",
    "windows-874": "dos-874 iso-8859-11 iso8859-11 iso885911 tis-620 windows-874",
    "windows-1250": "cp1250 windows-1250 x-cp1250",
    "windows-1251": "cp1251 windows-1251 x-cp1251",
    "windows-1252": (
        "ansi_x3.4-1968 ascii cp1252 cp819 csisolatin1 ibm819 iso-8859-1 iso-ir-100 iso8859-1 "
        "iso88591 iso_8859-1 iso_8859-1:1987 l1 latin1 us-ascii windows-1252 x-cp1252"
    ),
    "windows-1253": "cp1253 windows-1253 x-cp1253",
    "windows-1254": (
        "cp1254 csisolatin5 iso-8859-9 iso-ir-148 iso8859-9 iso88599 iso_8859-9 iso_8859-9:1989 l5 "
        "latin5 windows-1254 x-cp1254"
    ),
    "windows-1255": "cp1255 windows-1255 x-cp1255",
    "windows-1256": "cp1256 windows-1256 x-cp1256",
    "windows-1257": "cp1257 windows-1257 x-cp1257",
    "windows-1258": "cp1258 windows-1258 x-cp1258",
    "x-mac-cyrillic": "x-mac-cyrillic x-mac-ukrainian",
    "GBK": "chinese csgb2312 csiso58gb231280 gb2312 gb_2312 gb_2312-80 gbk iso-ir-58 x-gbk",
    "gb18030": "gb18030",
    "Big5": "big5 big5-hkscs cn-big5 csbig5 x-x-big5",
    "EUC-JP": "cseucpkdfmtjapanese euc-jp x-euc-jp",
    "ISO-2022-JP": "csiso2022jp iso-2022-jp",
    "Shift_JIS": "csshiftjis ms932 ms_kanji shift-jis shift_jis sjis windows-31j x-sjis",
    "EUC-KR": (
        "cseuckr csksc56011987 euc-kr iso-ir-149 korean ks_c_5601-1987 ks_c_5601-1989 ksc5601 "
        "ksc_5601 windows-949"
    ),
    "replacement": "csiso2022kr hz-gb-2312 iso-2022-cn iso-2022-cn-ext iso-2022-kr replacement",
    "UTF-16BE": "unicodefffe utf-16be",
    "UTF-16LE": "csunicode iso-10646-ucs-2 ucs-2 unicode unicodefeff utf-16 utf-16le",
    "x-user-defined": "x-user-defined",
}
# Python's codec for each encoding. The standard decodes GBK with its gb18030 decoder and Big5
# with HKSCS; its Shift_JIS and EUC-KR are Microsoft's supersets of them.
_CODECS = {
    "UTF-8": "utf-8",
    "IBM866": "cp866",
    **{f"ISO-8859-{n}": f"iso8859-{n}" for n in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16)},
    "ISO-8859-8-I": "iso8859-8",
    "KOI8-R": "koi8-r",
    "KOI8-U": "koi8-u",
    "macintosh": "mac-roman",
    "windows-874": "cp874",
    **{f"windows-{n}": f"cp{n}" for n in range(1250, 1259)},
    "x-mac-cyrillic": "mac-cyrillic",
    "GBK": "gb18030",
    "gb18030": "gb18030",
    "Big5": "big5hkscs",
    "EUC-JP": "euc-jp",
    "Shift_JIS": "cp932",
    "EUC-KR": "cp949",
    "UTF-16BE": "utf-16-be",
    "UTF-16LE": "utf-16-le",
}
# Browsers render a page in a "replacement" encoding as one U+FFFD: there's nothing to read.
# ISO-2022-JP switches character sets with escape sequences, and Python's decoders don't switch
# where browsers do (iso2022_jp_ext also takes JIS X 0212), so markup could be where only one of
# them sees it. Pages in either fail rather than come out different from what a reader sees.
_REFUSED = ("replacement", "ISO-2022-JP")
# x-user-defined puts bytes 0x80-0xFF at U+F780-U+F7FF.
_X_USER_DEFINED = {b: 0xF700 + b for b in range(0x80, 0x100)}

_BY_LABEL = {label: name for name, labels in _LABELS.items() for label in labels.split()}
_BOMS = (
    (codecs.BOM_UTF8, "UTF-8"),
    (codecs.BOM_UTF16_BE, "UTF-16BE"),
    (codecs.BOM_UTF16_LE, "UTF-16LE"),
)
_ASCII_WHITESPACE = "\t\n\x0c\r "
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
XML_TYPES = ("application/xhtml+xml", "application/xml", "text/xml")
# Browsers prescan the first 1024 bytes; the standard asks them not to stall for more.
PRESCAN_BYTES = 1024


def decode(body: bytes, content_type: str, charset: str | None) -> str:
    """A fetched page's text. `charset` is the Content-Type header's charset parameter.
    Raises UnsupportedCharset for an encoding in _REFUSED."""
    mime_type = content_type.split(";")[0].strip().lower()
    encoding, start = _sniff(body, mime_type, charset)
    if encoding in _REFUSED:
        raise UnsupportedCharset(f"unsupported charset: {encoding}")
    if encoding == "x-user-defined":
        return body[start:].decode("latin-1").translate(_X_USER_DEFINED)
    return body[start:].decode(_CODECS[encoding], errors="replace")


def _sniff(body: bytes, mime_type: str, charset: str | None) -> tuple[str, int]:
    """The encoding, and where the text starts (after a byte order mark)."""
    for bom, encoding in _BOMS:
        if body.startswith(bom):
            return encoding, len(bom)
    if header := get_encoding(charset):
        return header, 0
    head, declared = body[:PRESCAN_BYTES], None
    if mime_type in ("text/html", ""):  # no Content-Type: browsers sniff, and pages are HTML
        declared = prescan(head)
    elif mime_type in XML_TYPES:  # XML parsers read the XML declaration, not <meta>
        declared = _utf16_xml_declaration(head) or xml_encoding(head)
    return declared or "UTF-8", 0


def get_encoding(label: str | None) -> str | None:
    """The encoding a label names, or None for a label the standard doesn't have."""
    if label is None:
        return None
    return _BY_LABEL.get(label.strip(_ASCII_WHITESPACE).translate(_ASCII_LOWER))


# The HTML standard's "prescan a byte stream to determine its encoding" and "get an XML
# encoding", step for step. A <meta> inside a comment or an attribute value doesn't count; one
# inside a <script> does, for browsers too.
# https://html.spec.whatwg.org/multipage/parsing.html#prescan-a-byte-stream-to-determine-its-encoding
_SPACE = frozenset(b"\t\n\x0c\r ")
_SPACE_OR_SLASH = _SPACE | {0x2F}
_LETTERS = frozenset(string.ascii_letters.encode())
_NULL = object()  # "no charset yet", which the standard distinguishes from an unknown one


def prescan(data: bytes) -> str | None:
    """The encoding an HTML page declares in `data` (its first bytes), or None."""
    if utf16 := _utf16_xml_declaration(data):
        return utf16
    try:
        return _meta_charset(data)
    except IndexError:  # ran out of bytes without finding a <meta> charset
        return xml_encoding(data)


def _utf16_xml_declaration(data: bytes) -> str | None:
    if data.startswith(b"<\x00?\x00x\x00"):
        return "UTF-16LE"
    if data.startswith(b"\x00<\x00?\x00x"):
        return "UTF-16BE"
    return None


def _meta_charset(data: bytes) -> str:
    """Scan for a <meta> charset. Returns only when it finds one; every read past the end of
    `data` raises IndexError, which ends the scan."""
    pos = 0
    while True:
        if data[pos] == 0x3C:  # <
            if data.startswith(b"<!--", pos):
                pos = _find(data, b"-->", pos + 2) + 2  # `<!-->` is a whole comment
            elif data[pos + 1 : pos + 5].lower() == b"meta" and data[pos + 5] in _SPACE_OR_SLASH:
                pos, charset = _meta(data, pos + 5)
                if charset is not None:
                    return charset
            elif data[pos + 1] in _LETTERS or (data[pos + 1] == 0x2F and data[pos + 2] in _LETTERS):
                while data[pos] not in _SPACE and data[pos] != 0x3E:
                    pos += 1
                while (attribute := _attribute(data, pos))[0] is not None:
                    pos = attribute[2]
                pos = attribute[2]
            elif data[pos + 1] in b"!/?":
                pos = _find(data, b">", pos + 1)
        pos += 1


def _meta(data: bytes, pos: int) -> tuple[int, str | None]:
    """The attributes of a <meta> tag from `pos`: where they end, and the charset they declare."""
    names: set[str] = set()
    got_pragma, need_pragma, charset = False, None, _NULL
    while True:
        name, value, pos = _attribute(data, pos)
        if name is None:
            break
        if name in names:
            continue
        names.add(name)
        if name == "http-equiv" and value == "content-type":
            got_pragma = True
        elif name == "content":
            if (encoding := _content_charset(value)) and charset is _NULL:
                charset, need_pragma = encoding, True
        elif name == "charset":
            charset, need_pragma = get_encoding(value), False
    if need_pragma is None or (need_pragma and not got_pragma) or charset is None:
        return pos, None
    if charset in ("UTF-16BE", "UTF-16LE"):
        return pos, "UTF-8"
    if charset == "x-user-defined":
        return pos, "windows-1252"
    return pos, charset


def _attribute(data: bytes, pos: int) -> tuple[str | None, str, int]:
    """The standard's "get an attribute": name, value and the position after them. The name is
    None when the tag ends first."""
    while data[pos] in _SPACE_OR_SLASH:
        pos += 1
    if data[pos] == 0x3E:
        return None, "", pos
    name, value = bytearray(), bytearray()
    while True:
        b = data[pos]
        if b == 0x3D and name:
            pos += 1
            break
        if b in _SPACE:
            while data[pos] in _SPACE:
                pos += 1
            if data[pos] != 0x3D:
                return _text(name), "", pos
            pos += 1
            break
        if b in (0x2F, 0x3E):
            return _text(name), "", pos
        name.append(_lower(b))
        pos += 1
    while data[pos] in _SPACE:
        pos += 1
    quote = data[pos]
    if quote in (0x22, 0x27):
        while True:
            pos += 1
            if data[pos] == quote:
                return _text(name), _text(value), pos + 1
            value.append(_lower(data[pos]))
    if quote == 0x3E:
        return _text(name), "", pos
    while data[pos] not in _SPACE and data[pos] != 0x3E:
        value.append(_lower(data[pos]))
        pos += 1
    return _text(name), _text(value), pos


def _content_charset(content: str) -> str | None:
    """The standard's "extracting a character encoding from a meta element", for the content
    attribute of <meta http-equiv="Content-Type">."""
    pos = 0
    while (pos := content.find("charset", pos)) >= 0:
        pos += len("charset")
        while pos < len(content) and content[pos] in _ASCII_WHITESPACE:
            pos += 1
        if pos == len(content) or content[pos] != "=":
            continue
        pos += 1
        while pos < len(content) and content[pos] in _ASCII_WHITESPACE:
            pos += 1
        if pos == len(content):
            return None
        if content[pos] in "\"'":
            end = content.find(content[pos], pos + 1)
            return get_encoding(content[pos + 1 : end]) if end >= 0 else None
        end = pos
        while end < len(content) and content[end] not in _ASCII_WHITESPACE + ";":
            end += 1
        return get_encoding(content[pos:end])
    return None


def xml_encoding(data: bytes) -> str | None:
    """The encoding an XML declaration at the very start of `data` names, or None."""
    if not data.startswith(b"<?xml"):
        return None
    end = data.find(b">")
    pos = data.find(b"encoding", 0, end)
    if end < 0 or pos < 0:
        return None
    pos += len(b"encoding")
    while pos < len(data) and data[pos] <= 0x20:
        pos += 1
    if pos == len(data) or data[pos] != 0x3D:
        return None
    pos += 1
    while pos < len(data) and data[pos] <= 0x20:
        pos += 1
    if pos == len(data) or data[pos] not in (0x22, 0x27):
        return None
    close = data.find(data[pos : pos + 1], pos + 1)
    label = data[pos + 1 : close]
    if close < 0 or any(b <= 0x20 for b in label):
        return None
    encoding = get_encoding(label.decode("latin-1"))
    return "UTF-8" if encoding in ("UTF-16BE", "UTF-16LE") else encoding


def _find(data: bytes, sub: bytes, start: int) -> int:
    if (i := data.find(sub, start)) < 0:
        raise IndexError(sub)
    return i


def _lower(b: int) -> int:
    return b + 0x20 if 0x41 <= b <= 0x5A else b


def _text(raw: bytearray) -> str:
    return raw.decode("latin-1")
