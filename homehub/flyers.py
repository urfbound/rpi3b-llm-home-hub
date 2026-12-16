"""Local flyer imports and deterministic price comparisons."""

from datetime import date
from fractions import Fraction
import hashlib
import json
from urllib.parse import urlsplit

from .flyer_parser import parse_text


STORE_LIMIT = 16
OFFER_LIMIT = 5000
SCHEMA = """
CREATE TABLE IF NOT EXISTS flyer_stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS flyer_offers (
    id INTEGER PRIMARY KEY,
    store_id INTEGER NOT NULL REFERENCES flyer_stores(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    title TEXT NOT NULL,
    title_key TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    offer_quantity INTEGER NOT NULL,
    basis_quantity INTEGER NOT NULL,
    basis_unit TEXT NOT NULL,
    qualifier TEXT NOT NULL,
    advertised_price TEXT NOT NULL,
    UNIQUE(store_id,source,valid_from,valid_to,title,advertised_price,qualifier)
);
CREATE INDEX IF NOT EXISTS flyer_offers_lookup ON flyer_offers(store_id,title_key,valid_to);
"""

BASE_UNITS = {
    'each': ('count', 1), 'g': ('mass', 1), 'kg': ('mass', 1000),
    'lb': ('mass', Fraction(45359237, 100000)), 'ml': ('volume', 1), 'l': ('volume', 1000),
}


def title_key(title):
    return ' '.join(title.casefold().split())


def parse_import(form):
    source = form.get('source', '').strip()
    rows = '\n'.join(form.get('rows', '').splitlines()).strip('\n')
    url = urlsplit(source)
    start = date.fromisoformat(form.get('valid_from', ''))
    end = date.fromisoformat(form.get('valid_to', ''))
    if (len(source) > 500 or '\\' in source or any(ord(c) < 32 for c in source)
            or url.scheme not in ('https', 'http') or not url.hostname
            or url.username is not None or url.password is not None):
        raise ValueError('Enter a valid source URL without credentials.')
    if end < start or (end - start).days > 90:
        raise ValueError('Choose an offer window of at most 91 days.')
    if len(rows.encode()) > 32768 or len(rows.splitlines()) > 300:
        raise ValueError('Import up to 300 rows and 32 KiB at once.')
    offers, review = parse_text(rows)
    return (source, start.isoformat(), end.isoformat()), rows, offers, review


def editions_revision(db, store_id, edition):
    rows = db.execute(
        'SELECT title,advertised_price,qualifier FROM flyer_offers '
        'WHERE store_id=? AND source=? AND valid_from=? AND valid_to=? ORDER BY id',
        (store_id, *edition),
    )
    return hashlib.sha256(json.dumps([tuple(row) for row in rows]).encode()).hexdigest()


def replace_edition(db, store_id, edition, offers):
    db.execute(
        'DELETE FROM flyer_offers WHERE store_id=? AND source=? AND valid_from=? AND valid_to=?',
        (store_id, *edition),
    )
    db.executemany(
        'INSERT OR IGNORE INTO flyer_offers(store_id,source,valid_from,valid_to,title,title_key,'
        'price_cents,offer_quantity,basis_quantity,basis_unit,qualifier,advertised_price) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
        ((store_id, *edition, row['title'], title_key(row['title']), row['price_cents'],
          row['offer_quantity'], row['basis_quantity'], row['basis_unit'], row['qualifier'],
          row['advertised_price']) for row in offers),
    )


def unit_price(row):
    dimension, factor = BASE_UNITS[row['basis_unit']]
    return dimension, Fraction(row['price_cents'], row['basis_quantity'] * factor)


def best_prices(rows):
    groups = {}
    for row in rows:
        if row['qualifier'] or row['offer_quantity'] != 1:
            continue
        dimension, price = unit_price(row)
        groups.setdefault(dimension, []).append((price, row['id']))
    winners = set()
    for matches in groups.values():
        lowest = min(matches)[0]
        winners.update(identity for price, identity in matches if price == lowest)
    return winners


def recipe_cost(ingredients, offers_by_title):
    total, missing = Fraction(0), []
    for name, quantity, unit in ingredients:
        measure = BASE_UNITS.get(unit)
        if not measure or quantity is None or quantity <= 0:
            missing.append(name)
            continue
        dimension, factor = measure
        rates = []
        for row in offers_by_title.get(title_key(name), ()):
            offered_dimension, rate = unit_price(row)
            if offered_dimension == dimension and not row['qualifier'] and row['offer_quantity'] == 1:
                rates.append(rate)
        if rates:
            total += min(rates) * quantity * factor
        else:
            missing.append(name)
    return total, missing


def comparison(db, user_id, title, today):
    rows = db.execute(
        'SELECT o.* FROM flyer_offers o JOIN flyer_stores s ON s.id=o.store_id '
        'WHERE s.owner_id=? AND o.title_key=? AND o.valid_from<=? '
        'ORDER BY o.store_id,o.valid_to DESC,o.id DESC',
        (user_id, title_key(title), today),
    ).fetchall()
    active, expired = {}, set()
    for row in rows:
        if row['valid_to'] < today:
            expired.add(row['store_id'])
        else:
            active.setdefault(row['store_id'], []).append(row)
    return active, expired
