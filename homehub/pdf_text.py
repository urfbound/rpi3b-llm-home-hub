"""Isolated, bounded text extraction for the document vault (no OCR)."""

from io import BytesIO
import json
import sys

from .document_vault import FILE_LIMIT, INDEX_LIMIT


PAGE_LIMIT = 100


def main():
    if sys.platform.startswith('linux'):
        import resource

        memory = 160 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

    from pypdf import PdfReader

    pdf = PdfReader(BytesIO(sys.stdin.buffer.read(FILE_LIMIT)), strict=False)
    remaining = INDEX_LIMIT
    pages = []
    for number, page in enumerate(pdf.pages[:PAGE_LIMIT], 1):
        data = page.extract_text().strip().encode('utf-8')[:remaining]
        if data:
            pages.append((number, data.decode('utf-8', errors='ignore')))
            remaining -= len(data)
        if remaining == 0:
            break
    sys.stdout.write(json.dumps(pages))


if __name__ == '__main__':
    main()
