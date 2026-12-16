"""Isolated, bounded text extraction for the document vault."""

from io import BytesIO
import json
import os
import subprocess
import sys

from .document_vault import FILE_LIMIT, INDEX_LIMIT


PAGE_LIMIT = 100
OCR_PAGE_LIMIT = 4
IMAGE_PIXEL_LIMIT = 16_000_000


def recognize_page(content, page):
    number = str(page)
    image = subprocess.run(
        ['pdftoppm', '-f', number, '-l', number, '-singlefile', '-scale-to', '1600',
         '-gray', '-png', '-'],
        input=content, stdout=subprocess.PIPE, timeout=2, check=True,
    ).stdout
    return recognize_image(image)


def recognize_image(image):
    text = subprocess.run(
        ['tesseract', 'stdin', 'stdout', '-l', 'eng'],
        input=image, stdout=subprocess.PIPE, timeout=6, check=True,
        env={**os.environ, 'OMP_THREAD_LIMIT': '1'},
    ).stdout
    return text.decode('utf-8', errors='replace')


def extract_image(content):
    from PIL import Image, ImageOps

    raster = BytesIO()
    with Image.open(BytesIO(content), formats=['PNG', 'JPEG']) as image:
        if image.width * image.height > IMAGE_PIXEL_LIMIT:
            raise ValueError('Image exceeds the OCR pixel limit.')
        image.thumbnail((1600, 1600))
        # A fresh grayscale raster strips input metadata before local OCR.
        oriented = ImageOps.exif_transpose(image)
        gray = oriented.convert('L')
        if oriented.has_transparency_data:
            alpha = oriented.convert('RGBA').getchannel('A')
            background = Image.new('L', oriented.size, 255)
            background.paste(gray, mask=alpha)
            gray = background
        gray.info.clear()
        gray.save(raster, 'PNG')
    text = recognize_image(raster.getvalue()).strip().encode('utf-8')[:INDEX_LIMIT]
    return [(None, text.decode('utf-8', errors='ignore'))] if text else []


def collect_pages(texts, limit=INDEX_LIMIT):
    remaining = limit
    pages = []
    for number, text in enumerate(texts, 1):
        data = text.strip().encode('utf-8')[:remaining]
        if data:
            pages.append((number, data.decode('utf-8', errors='ignore')))
            remaining -= len(data)
        if remaining == 0:
            break
    return pages


def extract_pages(content, *, allow_ocr=False):
    from pypdf import PdfReader

    pdf = PdfReader(BytesIO(content), strict=False)
    pages = collect_pages(page.extract_text() for page in pdf.pages[:PAGE_LIMIT])
    if pages or not allow_ocr:
        return pages
    return collect_pages(recognize_page(content, page)
                         for page in range(1, min(len(pdf.pages), OCR_PAGE_LIMIT) + 1))


def main():
    if sys.platform.startswith('linux'):
        import resource

        memory = 160 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

    content = sys.stdin.buffer.read(FILE_LIMIT)
    if '--epub' in sys.argv[1:]:
        from .epub_text import BOOK_TEXT_LIMIT, chapter_texts

        passages = collect_pages(chapter_texts(content), BOOK_TEXT_LIMIT)
    elif '--image' in sys.argv[1:]:
        passages = extract_image(content)
    else:
        passages = extract_pages(content, allow_ocr='--ocr' in sys.argv[1:])
    sys.stdout.write(json.dumps(passages))


if __name__ == '__main__':
    main()
