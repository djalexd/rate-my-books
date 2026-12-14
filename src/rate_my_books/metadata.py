"""What local book files say about themselves (EPUB package metadata, MOBI/AZW3 EXTH headers and text records):
their ISBN, and for `normalize` their title, authors, language and the start of their text."""

import html
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

_CONTAINER_NS = '{urn:oasis:names:tc:opendocument:xmlns:container}'
_DC_IDENTIFIER = '{http://purl.org/dc/elements/1.1/}identifier'
_MOBI_HEAD_BYTES = 256 * 1024  # the EXTH header sits near the start of the file
_EXTH_ISBN = 104


def normalize_isbn(text: str) -> str | None:
    """The ISBN-13 for an ISBN-10 or ISBN-13 (with or without `urn:isbn:`, dashes, spaces); None if invalid."""
    raw = re.sub(r'[\s-]', '', re.sub(r'(?i)^\s*(urn:)?isbn:?', '', text)).upper()
    if re.fullmatch(r'\d{9}[\dX]', raw):
        total = sum((10 - i) * (10 if c == 'X' else int(c)) for i, c in enumerate(raw))
        if total % 11:
            return None
        raw = '978' + raw[:9]
        return raw + str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(raw)) % 10)
    if re.fullmatch(r'97[89]\d{10}', raw) and sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(raw)) % 10 == 0:
        return raw
    return None


def _epub_identifiers(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        container = ET.fromstring(archive.read('META-INF/container.xml'))
        rootfile = container.find(f'.//{_CONTAINER_NS}rootfile')
        if rootfile is None or not rootfile.get('full-path'):
            return []
        package = ET.fromstring(archive.read(str(rootfile.get('full-path'))))
    return [el.text or '' for el in package.iter(_DC_IDENTIFIER)]


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], 'big')


def exth_records(data: bytes) -> list[tuple[int, bytes]]:
    """(type, value) records of the EXTH header of a MOBI/AZW3 file's first bytes; [] when there is none."""
    if len(data) < 86 or data[60:68] not in (b'BOOKMOBI', b'TEXtREAd'):
        return []
    record0 = _u32(data, 78)  # offset of the first record in the PalmDB record list
    mobi = record0 + 16  # the MOBI header follows the 16-byte PalmDOC header
    if data[mobi : mobi + 4] != b'MOBI' or not _u32(data, record0 + 0x80) & 0x40:
        return []
    exth = mobi + _u32(data, mobi + 4)
    if data[exth : exth + 4] != b'EXTH':
        return []
    records = []
    pos = exth + 12
    for _ in range(_u32(data, exth + 8)):
        kind, length = _u32(data, pos), _u32(data, pos + 4)
        if length < 8 or pos + length > len(data):
            break
        records.append((kind, data[pos + 8 : pos + length]))
        pos += length
    return records


def _mobi_identifiers(path: Path) -> list[str]:
    with path.open('rb') as f:
        head = f.read(_MOBI_HEAD_BYTES)
    return [value.decode('utf-8', 'ignore') for kind, value in exth_records(head) if kind == _EXTH_ISBN]


def read_embedded_isbn(path: Path) -> str | None:
    """The first valid ISBN in the file's own metadata, as ISBN-13; None for other formats or unreadable files."""
    suffix = path.suffix.lower()
    try:
        if suffix == '.epub':
            candidates = _epub_identifiers(path)
        elif suffix in ('.mobi', '.azw3', '.azw'):
            candidates = _mobi_identifiers(path)
        else:
            return None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ET.ParseError):
        return None
    return next((isbn for isbn in map(normalize_isbn, candidates) if isbn), None)


# --- title, authors, language and a sample of the text, for `normalize` -------------------------------------------

_DC = '{http://purl.org/dc/elements/1.1/}'
_OPF = '{http://www.idpf.org/2007/opf}'
_EXTH_AUTHOR, _EXTH_PUBLISHER, _EXTH_DATE, _EXTH_CONTRIBUTOR, _EXTH_TITLE, _EXTH_LANGUAGE = 100, 101, 106, 108, 503, 524
_MOBI_READ_BYTES = 2 * 1024 * 1024
_TEXT_RECORDS = 12  # ~50 KB of text: plenty to tell the language
_EPUB_TEXT_CHARS = 50_000


@dataclass(frozen=True)
class BookInfo:
    """What a book file says about itself; empty when it says nothing (or is not an EPUB/MOBI/AZW3)."""

    title: str | None = None
    authors: tuple[str, ...] = ()
    language: str | None = None  # as written in the metadata ('en', 'rum', 'en-US')
    text: str = ''  # the start of the book, without markup
    publisher: str | None = None
    date: str | None = None  # as written ('2011-02-04T23:00:00+00:00')
    producer: str | None = None  # the software that made the file ('calibre (0.7.40) [http://...]')


def _plain(markup: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', markup))).strip()


def _epub_info(path: Path, max_chars: int | None = _EPUB_TEXT_CHARS) -> BookInfo:
    with zipfile.ZipFile(path) as archive:
        container = ET.fromstring(archive.read('META-INF/container.xml'))
        rootfile = container.find(f'.//{_CONTAINER_NS}rootfile')
        if rootfile is None or not rootfile.get('full-path'):
            return BookInfo()
        opf_path = str(rootfile.get('full-path'))
        package = ET.fromstring(archive.read(opf_path))
        title = next((el.text.strip() for el in package.iter(f'{_DC}title') if el.text and el.text.strip()), None)
        authors = tuple(el.text.strip() for el in package.iter(f'{_DC}creator') if el.text and el.text.strip())
        language = next((el.text.strip() for el in package.iter(f'{_DC}language') if el.text), None)
        publisher = next((el.text.strip() for el in package.iter(f'{_DC}publisher') if el.text), None)
        date = next((el.text.strip() for el in package.iter(f'{_DC}date') if el.text), None)
        producer = next((el.text.strip() for el in package.iter(f'{_DC}contributor') if el.text), None)
        hrefs = {item.get('id'): item.get('href') for item in package.iter(f'{_OPF}item')}
        base = PurePosixPath(opf_path).parent
        names = set(archive.namelist())
        text = ''
        for itemref in package.iter(f'{_OPF}itemref'):
            href = hrefs.get(itemref.get('idref'))
            name = str(base / unquote(href)) if href else None
            if name is None or name not in names:
                continue
            text += ' ' + _plain(archive.read(name).decode('utf-8', 'ignore'))
            if max_chars is not None and len(text) >= max_chars:
                break
    return BookInfo(title, authors, language, text.strip(), publisher, date, producer)


def palmdoc_decompress(data: bytes) -> bytes:
    """Undo PalmDOC (LZ77-like) compression, used by most MOBI and AZW3 text records."""
    out = bytearray()
    i = 0
    while i < len(data):
        c = data[i]
        i += 1
        if 1 <= c <= 8:  # the next c bytes as they are
            out += data[i : i + c]
            i += c
        elif c < 0x80:  # 0 and 0x09-0x7f: itself
            out.append(c)
        elif c >= 0xC0:  # a space and a character
            out += bytes((0x20, c ^ 0x80))
        elif i < len(data):  # 0x80-0xbf: copy 3-10 bytes from 1-2047 bytes back
            pair = (c << 8) | data[i]
            i += 1
            distance, length = (pair >> 3) & 0x7FF, (pair & 7) + 3
            if not 0 < distance <= len(out):
                break  # corrupt; keep what was decoded
            for _ in range(length):
                out.append(out[-distance])
    return bytes(out)


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], 'big')


def _trailing_size(record: bytes, extra_flags: int) -> int:
    """How many bytes at the end of a text record are trailing entries (indexing data, not text)."""

    def entry_size(end: int) -> int:  # a backward-encoded variable-width integer ending at `end`
        size, shift = 0, 0
        for pos in range(end - 1, max(end - 4, 0) - 1, -1):
            byte = record[pos]
            size |= (byte & 0x7F) << shift
            shift += 7
            if byte & 0x80:
                break
        return size

    size = 0
    flags = extra_flags >> 1
    while flags:
        if flags & 1:
            size += entry_size(len(record) - size)
        flags >>= 1
    if extra_flags & 1 and len(record) > size:  # multibyte characters cut at the record's end
        size += (record[len(record) - size - 1] & 0x3) + 1
    return min(size, len(record))


def _mobi_text(data: bytes, max_records: int | None = _TEXT_RECORDS) -> str:
    """The text records (the first `max_records`, or all), decompressed and without markup; '' for HUFF/CDIC
    compression or a short read."""
    record_count = _u16(data, 76)
    if record_count < 2:
        return ''

    def offset(k: int) -> int:
        return _u32(data, 78 + 8 * k)

    record0 = offset(0)
    mobi = record0 + 16
    compression, text_records = _u16(data, record0), _u16(data, record0 + 8)
    if compression not in (1, 2):
        return ''
    is_mobi = data[mobi : mobi + 4] == b'MOBI'
    encoding = 'utf-8' if is_mobi and _u32(data, mobi + 0x0C) == 65001 else 'cp1252'
    # offsets in record 0 (0xF2 is the MOBI header's 0xE2), present when the MOBI header is long enough
    extra_flags = _u16(data, record0 + 0xF2) if is_mobi and _u32(data, mobi + 4) >= 0xE4 else 0
    last = (
        min(text_records, record_count - 1) if max_records is None else min(text_records, max_records, record_count - 1)
    )
    chunks = []
    for k in range(1, last + 1):
        start, end = offset(k), offset(k + 1)
        if end > len(data) or end <= start:
            break
        chunk = data[start:end]
        chunk = chunk[: len(chunk) - _trailing_size(chunk, extra_flags)]
        chunks.append(palmdoc_decompress(chunk) if compression == 2 else chunk)
    return _plain(b''.join(chunks).decode(encoding, 'ignore'))


def read_full_text(path: Path) -> str:
    """The whole text of a local MOBI/AZW3 or EPUB, without markup; '' for other formats or unreadable files."""
    suffix = path.suffix.lower()
    try:
        if suffix in ('.mobi', '.azw3', '.azw'):
            data = path.read_bytes()
            return _mobi_text(data, None) if data[60:68] in (b'BOOKMOBI', b'TEXtREAd') else ''
        if suffix == '.epub':
            return _epub_info(path, max_chars=None).text
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ET.ParseError):
        pass
    return ''


def _mobi_info(path: Path) -> BookInfo:
    with path.open('rb') as f:
        data = f.read(_MOBI_READ_BYTES)
    if len(data) < 86 or data[60:68] not in (b'BOOKMOBI', b'TEXtREAd'):
        return BookInfo()
    records = exth_records(data)  # [] when the file has no EXTH header

    def values(kind: int) -> list[str]:
        return [v.decode('utf-8', 'ignore').strip() for k, v in records if k == kind and v.strip()]

    title = next(iter(values(_EXTH_TITLE)), None) or _mobi_full_name(data)

    def first(kind: int) -> str | None:
        return next(iter(values(kind)), None)

    return BookInfo(
        title,
        tuple(values(_EXTH_AUTHOR)),
        first(_EXTH_LANGUAGE),
        _mobi_text(data),
        first(_EXTH_PUBLISHER),
        first(_EXTH_DATE),
        first(_EXTH_CONTRIBUTOR),
    )


def _mobi_full_name(data: bytes) -> str | None:
    """The title in the MOBI header, for files without an EXTH title."""
    record0 = _u32(data, 78)
    mobi = record0 + 16
    if data[mobi : mobi + 4] != b'MOBI':
        return None
    start, length = record0 + _u32(data, mobi + 0x44), _u32(data, mobi + 0x48)
    encoding = 'utf-8' if _u32(data, mobi + 0x0C) == 65001 else 'cp1252'
    name = data[start : start + min(length, 512)].decode(encoding, 'ignore').strip()
    return name or None


def read_book_info(path: Path) -> BookInfo:
    """Title, authors, language and the start of the text of a local EPUB/MOBI/AZW3; empty for others or on error."""
    suffix = path.suffix.lower()
    try:
        if suffix == '.epub':
            return _epub_info(path)
        if suffix in ('.mobi', '.azw3', '.azw'):
            return _mobi_info(path)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ET.ParseError):
        pass
    return BookInfo()
