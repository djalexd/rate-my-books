"""ISBNs embedded in local book files (EPUB package metadata, MOBI/AZW3 EXTH headers)."""

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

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
