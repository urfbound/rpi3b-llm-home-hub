"""Read small, unencrypted EPUBs without unpacking or rendering them."""

from html.parser import HTMLParser
from io import BytesIO
import posixpath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile


SECTION_LIMIT = 128
SECTION_BYTES = 256 * 1024
BOOK_TEXT_LIMIT = 1024 * 1024


def read_member(book, path):
    with book.open(path) as member:
        data = member.read(SECTION_BYTES + 1)
    if len(data) > SECTION_BYTES:
        raise ValueError('EPUB section is too large.')
    return data.decode('utf-8-sig')


def read_metadata(book, path):
    text = read_member(book, path)
    if '<!DOCTYPE' in text or '<!ENTITY' in text:
        raise ValueError('EPUB metadata cannot contain a DTD.')
    return ElementTree.fromstring(text)


def member_path(directory, href):
    link = urlsplit(href)
    path = unquote(link.path)
    if link.scheme or link.netloc or not path or path.startswith('/') or '\\' in path:
        raise ValueError('EPUB reading order must reference local archive entries.')
    path = posixpath.normpath(posixpath.join(directory, path))
    if path == '..' or path.startswith('../'):
        raise ValueError('EPUB reference leaves the archive.')
    return path


class ChapterText(HTMLParser):
    BLOCKS = {'br', 'div', 'p', 'li', 'tr', 'td', 'section', 'article', 'blockquote',
              'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
    OMIT = {'script', 'style', 'svg', 'math', 'template'}

    def __init__(self):
        super().__init__()
        self.in_body = False
        self.ignored = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'body':
            self.in_body = True
        elif self.in_body:
            if tag in self.OMIT:
                self.ignored.append(tag)
            elif not self.ignored and tag in self.BLOCKS:
                self.parts.append(' ')

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
        elif tag == 'body':
            self.in_body = False
        elif self.in_body and tag in self.BLOCKS:
            self.parts.append(' ')

    def handle_data(self, data):
        if self.in_body and not self.ignored:
            self.parts.append(data)


def chapter_texts(content):
    with ZipFile(BytesIO(content)) as book:
        if len(book.infolist()) > 4096 or 'META-INF/encryption.xml' in book.namelist():
            raise ValueError('EPUB is encrypted or contains too many entries.')
        container = read_metadata(book, 'META-INF/container.xml')
        rootfile = container.find('./{*}rootfiles/{*}rootfile')
        if rootfile is None:
            raise ValueError('EPUB does not have a package.')
        package_path = member_path('', rootfile.attrib['full-path'])
        package = read_metadata(book, package_path)
        manifest = {item.attrib['id']: item.attrib['href'] for item in package.findall('./{*}manifest/{*}item')
                    if item.get('media-type') == 'application/xhtml+xml'}
        for reference in package.findall('./{*}spine/{*}itemref')[:SECTION_LIMIT]:
            href = manifest.get(reference.get('idref', ''))
            if not href or reference.get('linear') == 'no':
                yield ''
                continue
            parser = ChapterText()
            parser.feed(read_member(book, member_path(posixpath.dirname(package_path), href)))
            parser.close()
            yield ''.join(parser.parts)
