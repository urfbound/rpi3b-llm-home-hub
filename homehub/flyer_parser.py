"""Normalize locally supplied Canadian flyer HTML or tab-separated text."""

import argparse
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
import json
import re
import sys
from urllib.parse import urlsplit


MAX_INPUT_BYTES = 4 * 1024 * 1024
MONEY = r'(?P<money>\$\s*[0-9]{1,6}(?:[.,][0-9]{2})?|[0-9]{1,6}[.,][0-9]{2}\s*\$|[0-9]{1,2}\s*¢)'
PRICE = re.compile(
    r'(?:(?P<count>[1-9][0-9]{0,2})\s+(?:for|pour)\s+)?' + MONEY
    + r'(?:(?:\s*(?:/|per\s+)\s*(?P<quantity>[1-9][0-9]{0,4})?\s*|\s+)'
      r'(?P<unit>each|ea\.?|un\.?|kg|g|lb|ml|l))?',
    re.IGNORECASE,
)
UNITS = {'ea': 'each', 'un': 'each'}


def normalized_offer(title, price, qualifier=''):
    title, price, qualifier = (' '.join(value.split()) for value in (title, price, qualifier))
    match = PRICE.fullmatch(price)
    if not title or len(title) > 300 or len(qualifier) > 300 or not match:
        return None
    unit = (match['unit'] or 'each').lower().rstrip('.')
    unit = UNITS.get(unit, unit)
    if match['count'] and match['unit']:
        return None  # A multibuy plus a separate price basis needs review.
    money = match['money']
    amount = Decimal(money.replace('$', '').replace('¢', '').replace(' ', '').replace(',', '.'))
    cents = int(amount if '¢' in money else amount * 100)
    if cents <= 0:
        return None
    return {
        'title': title, 'price_cents': cents,
        'offer_quantity': int(match['count'] or '1'),
        'basis_quantity': int(match['quantity'] or '1'),
        'basis_unit': unit,
        'qualifier': qualifier,
        'advertised_price': price,
    }


def normalize_rows(rows):
    offers, review = [], []
    for number, row in enumerate(rows, 1):
        offer = normalized_offer(*row) if 2 <= len(row) <= 3 else None
        if offer is None:
            review.append({'row': number, 'reason': 'Missing or ambiguous offer fields'})
        else:
            offers.append(offer)
    return offers, review


def parse_text(document):
    return normalize_rows(line.split('\t') for line in document.splitlines() if line.strip())


class OfferHTML(HTMLParser):
    """Extract named fields from independent list items, cards or table rows."""

    def __init__(self, row_tag, row_class, field_classes, edition_id):
        super().__init__()
        self.row_tag = row_tag
        self.row_class = row_class
        self.field_classes = field_classes
        self.rows = []
        self.depth = 0
        self.fields = None
        self.capture = None
        self.ignored = None
        self.edition_id = edition_id
        self.editions_found = 0
        self.edition_tag = None
        self.edition_depth = 0

    def handle_starttag(self, tag, attrs):
        if self.ignored:
            return
        if tag in ('script', 'style', 'template'):
            self.ignored = tag
            return
        attributes = dict(attrs)
        if self.edition_id is not None:
            if attributes.get('id') == self.edition_id:
                self.editions_found += 1
                if self.editions_found > 1:
                    raise ValueError('Expected exactly one edition container with the selected ID')
                self.edition_tag = tag
            if tag == self.edition_tag and (self.edition_depth or attributes.get('id') == self.edition_id):
                self.edition_depth += 1
            if not self.edition_depth:
                return
        classes = (attributes.get('class') or '').split()
        if tag == self.row_tag and (self.depth or self.row_class is None or self.row_class in classes):
            self.depth += 1
            if self.depth == 1:
                self.fields = {field: [] for field in self.field_classes}
        if not self.in_row():
            return
        if self.capture:
            field, element, depth = self.capture
            if tag == element:
                self.capture = (field, element, depth + 1)
            if tag in ('br', 'div', 'p', 'span'):
                self.fields[field][-1].append(' ')
            return
        for field, selector in self.field_classes.items():
            if selector in classes:
                self.fields[field].append([])
                self.capture = (field, tag, 1)
                break

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
            return
        if self.edition_id is not None:
            if not self.edition_depth:
                return
            if tag == self.edition_tag:
                self.edition_depth -= 1
                if not self.edition_depth:
                    self.edition_tag = None
        if self.in_row() and self.capture:
            field, element, depth = self.capture
            if tag == element:
                self.capture = (field, element, depth - 1) if depth > 1 else None
        if tag == self.row_tag and self.depth:
            self.depth -= 1
            if self.depth == 0:
                fields = self.fields
                if any(fields.values()):
                    if (self.capture is None and len(fields['title']) == len(fields['price']) == 1
                            and len(fields['qualifier']) <= 1):
                        self.rows.append([''.join(parts[0]) if parts else '' for parts in fields.values()])
                    else:
                        self.rows.append([])
                self.capture = None
                self.fields = None

    def handle_data(self, data):
        if (self.capture and self.in_row() and not self.ignored
                and (self.edition_id is None or self.edition_depth)):
            self.fields[self.capture[0]][-1].append(data)

    def in_row(self):
        return self.depth > 0 if self.row_class is not None else self.depth == 1


def parse_html(document, *, row_tag, title_class, price_class, qualifier_class=None, row_class=None,
               edition_id=None):
    parser = OfferHTML(row_tag, row_class, {'title': title_class, 'price': price_class,
                                            'qualifier': qualifier_class}, edition_id)
    parser.feed(document)
    parser.close()
    if edition_id is not None and (parser.editions_found != 1 or parser.edition_depth):
        raise ValueError('Expected one complete edition container with the selected ID')
    if parser.fields and any(parser.fields.values()):
        parser.rows.append([])
    return normalize_rows(parser.rows)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--format', choices=('text', 'html'), default='text')
    cli.add_argument('--row-tag', default='li')
    cli.add_argument('--row-class')
    cli.add_argument('--title-class')
    cli.add_argument('--price-class')
    cli.add_argument('--qualifier-class')
    cli.add_argument('--edition-id', help='HTML ID of the selected edition container')
    cli.add_argument('--source', required=True, help='Original flyer URL, not fetched by this script')
    cli.add_argument('--store', required=True, help='Store or edition scope verified by the operator')
    cli.add_argument('--from-date', type=date.fromisoformat, required=True)
    cli.add_argument('--to-date', type=date.fromisoformat, required=True)
    options = cli.parse_args()
    if options.edition_id is not None and (options.format != 'html' or not options.edition_id.strip()):
        cli.error('--edition-id requires HTML format and a nonempty ID')
    source = urlsplit(options.source)
    if (source.scheme not in ('http', 'https') or not source.hostname
            or source.username is not None or source.password is not None):
        cli.error('source must be an HTTP(S) URL without credentials')
    if not options.store.strip() or options.from_date > options.to_date:
        cli.error('store and a valid date window are required')
    document = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(document) > MAX_INPUT_BYTES:
        cli.error('input exceeds 4 MiB')
    try:
        text = document.decode('utf-8-sig')
    except UnicodeDecodeError:
        cli.error('input must be UTF-8')
    if options.format == 'html':
        if not options.title_class or not options.price_class:
            cli.error('HTML needs explicit title and price classes')
        try:
            offers, review = parse_html(
                text, row_tag=options.row_tag, title_class=options.title_class,
                price_class=options.price_class, qualifier_class=options.qualifier_class,
                row_class=options.row_class, edition_id=options.edition_id,
            )
        except ValueError as error:
            cli.error(str(error))
    else:
        offers, review = parse_text(text)
    print(json.dumps({
        'source': options.source, 'store': options.store, 'currency': 'CAD',
        'valid_from': options.from_date.isoformat(), 'valid_to': options.to_date.isoformat(),
        'offers': offers, 'review': review,
    }))


if __name__ == '__main__':
    main()
