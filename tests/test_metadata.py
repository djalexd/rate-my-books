import zipfile
from pathlib import Path

import pytest

from rate_my_books.metadata import exth_records, normalize_isbn, read_embedded_isbn

DUNE = '9780441013593'


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('978-0-441-01359-3', DUNE),
        ('urn:isbn:9780441013593', DUNE),
        ('ISBN 0441013597', DUNE),  # ISBN-10 becomes ISBN-13
        ('0-8044-2957-X', '9780804429573'),
        ('9780441013594', None),  # bad check digit
        ('urn:uuid:1234', None),
        ('B000FC1JAI', None),  # an ASIN
    ],
)
def test_normalize_isbn(raw: str, expected: str | None) -> None:
    assert normalize_isbn(raw) == expected


def _epub(path: Path, identifiers: list[str]) -> Path:
    ids = ''.join(f'<dc:identifier>{i}</dc:identifier>' for i in identifiers)
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr(
            'META-INF/container.xml',
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles>'
            '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            '</rootfiles></container>',
        )
        z.writestr(
            'OEBPS/content.opf',
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{ids}</metadata></package>',
        )
    return path


def _mobi(records: list[tuple[int, bytes]]) -> bytes:
    header_len = 232
    head = bytearray(78)
    head[60:68] = b'BOOKMOBI'
    head[76:78] = (1).to_bytes(2, 'big')
    record0 = 78 + 8 + 2
    head += record0.to_bytes(4, 'big') + bytes(4) + bytes(2)
    rec = bytearray(16 + header_len)
    rec[16:20] = b'MOBI'
    rec[20:24] = header_len.to_bytes(4, 'big')
    rec[0x80:0x84] = (0x40).to_bytes(4, 'big')
    body = b''.join(kind.to_bytes(4, 'big') + (len(v) + 8).to_bytes(4, 'big') + v for kind, v in records)
    exth = b'EXTH' + (12 + len(body)).to_bytes(4, 'big') + len(records).to_bytes(4, 'big') + body
    return bytes(head + rec + exth)


def test_epub_isbn(tmp_path: Path) -> None:
    path = _epub(tmp_path / 'Dune.epub', ['urn:uuid:5b3c', 'urn:isbn:978-0-441-01359-3'])
    assert read_embedded_isbn(path) == DUNE


def test_epub_without_isbn(tmp_path: Path) -> None:
    assert read_embedded_isbn(_epub(tmp_path / 'Dune.epub', ['urn:uuid:5b3c'])) is None


def test_mobi_isbn(tmp_path: Path) -> None:
    path = tmp_path / 'Dune.mobi'
    path.write_bytes(_mobi([(100, b'Frank Herbert'), (104, b'0441013597')]))
    assert exth_records(path.read_bytes())[0] == (100, b'Frank Herbert')
    assert read_embedded_isbn(path) == DUNE


@pytest.mark.parametrize('name', ['broken.epub', 'broken.mobi', 'scan.pdf'])
def test_unreadable_or_other_files_have_no_isbn(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_bytes(b'not a book')
    assert read_embedded_isbn(path) is None
