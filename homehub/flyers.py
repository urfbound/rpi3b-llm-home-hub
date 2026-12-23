"""Local flyer imports and deterministic price comparisons."""

from datetime import date, timedelta
from fractions import Fraction
import hashlib
import json
import re
import unicodedata
from urllib.parse import urlsplit

from .flyer_parser import parse_text


STORE_LIMIT = 16
OFFER_LIMIT = 5000
EDITION_GRACE = timedelta(days=14)
SCHEMA = """
CREATE TABLE IF NOT EXISTS flyer_stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    flyer_url TEXT NOT NULL DEFAULT '',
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
    retain_history INTEGER NOT NULL DEFAULT 0 CHECK(retain_history IN (0,1)),
    visibility TEXT NOT NULL DEFAULT 'private' CHECK(visibility IN ('private','shared')),
    UNIQUE(store_id,source,valid_from,valid_to,title,advertised_price,qualifier)
);
CREATE INDEX IF NOT EXISTS flyer_offers_lookup ON flyer_offers(store_id,title_key,valid_to);
CREATE TABLE IF NOT EXISTS flyer_price_history (
    store_id INTEGER NOT NULL REFERENCES flyer_stores(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    offer_quantity INTEGER NOT NULL,
    basis_quantity INTEGER NOT NULL,
    basis_unit TEXT NOT NULL,
    conditional INTEGER NOT NULL CHECK(conditional IN (0,1)),
    PRIMARY KEY (store_id,title,valid_from,valid_to,price_cents,
                 offer_quantity,basis_quantity,basis_unit,conditional)
) WITHOUT ROWID;
"""

BASE_UNITS = {
    'each': ('count', 1), 'g': ('mass', 1), 'kg': ('mass', 1000),
    'lb': ('mass', Fraction(45359237, 100000)), 'ml': ('volume', 1), 'l': ('volume', 1000),
}


def title_key(title):
    return ' '.join(title.casefold().split())


def title_words(title):
    letters = unicodedata.normalize('NFKD', title.casefold())
    plain = ''.join(letter for letter in letters if not unicodedata.combining(letter))
    return tuple(re.findall(r'[^\W_]+', plain))


def edition_status(start, end, today):
    if end < today:
        return 'Expired'
    if start > today:
        return 'Upcoming'
    return 'Current'


def source_url(value):
    source = value.strip()
    url = urlsplit(source)
    if (len(source) > 500 or '\\' in source or any(ord(c) < 32 for c in source)
            or url.scheme not in ('https', 'http') or not url.hostname
            or url.username is not None or url.password is not None):
        raise ValueError('Enter a valid source URL without credentials.')
    return source


def quick_rows(form):
    columns = [form.getlist(field) for field in ('title', 'price', 'qualifier')]
    if not 1 <= len(columns[0]) <= 5 or any(len(column) != len(columns[0]) for column in columns):
        raise ValueError('Enter up to five offers.')
    return '\n'.join('\t'.join(' '.join(value.split()) for value in row)
                     for row in zip(*columns) if any(value.strip() for value in row))


PAPER_SOURCE = 'Paper flyer'
MAX_IMPORT_BYTES = 32 * 1024


def parse_import(form, *, quick=False, paper=False):
    source = PAPER_SOURCE if paper else source_url(form.get('source', ''))
    rows = quick_rows(form) if quick else '\n'.join(form.get('rows', '').splitlines()).strip('\n')
    start = date.fromisoformat(form.get('valid_from', ''))
    end = date.fromisoformat(form.get('valid_to', ''))
    if end < start or (end - start).days > 90:
        raise ValueError('Choose an offer window of at most 91 days.')
    if len(rows.encode()) > MAX_IMPORT_BYTES or len(rows.splitlines()) > 300:
        raise ValueError('Import up to 300 rows and 32 KiB at once.')
    offers, review = parse_text(rows)
    return (source, start.isoformat(), end.isoformat()), rows, offers, review


def editions_revision(db, store_id, edition):
    rows = db.execute(
        'SELECT title,advertised_price,qualifier,retain_history,visibility FROM flyer_offers '
        'WHERE store_id=? AND source=? AND valid_from=? AND valid_to=? ORDER BY id',
        (store_id, *edition),
    )
    return hashlib.sha256(json.dumps([tuple(row) for row in rows]).encode()).hexdigest()


def replace_edition(db, store_id, edition, offers, retain_history, visibility):
    db.execute(
        'DELETE FROM flyer_offers WHERE store_id=? AND source=? AND valid_from=? AND valid_to=?',
        (store_id, *edition),
    )
    add_offers(db, store_id, edition, offers, retain_history, visibility=visibility)


def add_offers(db, store_id, edition, offers, retain_history, *, visibility='private'):
    db.executemany(
        'INSERT OR IGNORE INTO flyer_offers(store_id,source,valid_from,valid_to,title,title_key,'
        'price_cents,offer_quantity,basis_quantity,basis_unit,qualifier,advertised_price,retain_history,visibility) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        ((store_id, *edition, row['title'], title_key(row['title']), row['price_cents'],
          row['offer_quantity'], row['basis_quantity'], row['basis_unit'], row['qualifier'],
          row['advertised_price'], retain_history, visibility) for row in offers),
    )


def retention_cutoff(today):
    return (today - EDITION_GRACE).isoformat()


def prune_editions(db, owner, cutoff):
    expired = ("FROM flyer_offers WHERE valid_to<? AND (visibility='shared' OR store_id IN "
               "(SELECT id FROM flyer_stores WHERE owner_id=?))")
    params = cutoff, owner
    if db.execute('SELECT 1 ' + expired + ' LIMIT 1', params).fetchone() is None:
        return
    with db:
        db.execute(
            'INSERT OR IGNORE INTO flyer_price_history '
            'SELECT store_id,title,valid_from,valid_to,price_cents,offer_quantity,'
            "basis_quantity,basis_unit,qualifier<>'' " + expired + ' AND retain_history=1',
            params,
        )
        db.execute('DELETE ' + expired, params)


def unit_price(row):
    dimension, factor = BASE_UNITS[row['basis_unit']]
    return dimension, Fraction(row['price_cents'], row['basis_quantity'] * factor)


def is_comparable(row):
    return not row['qualifier'] and row['offer_quantity'] == 1


def comparison_price(row):
    if not is_comparable(row):
        return ''
    dimension, rate = unit_price(row)
    quantity, label = {'mass': (1000, 'kg'), 'volume': (1000, 'L'), 'count': (1, 'each')}[dimension]
    return f'${float(rate * quantity / 100):.2f}/{label}'


def best_prices(rows, *, minimum=1):
    groups = {}
    for row in rows:
        if not is_comparable(row):
            continue
        dimension, price = unit_price(row)
        groups.setdefault(dimension, []).append((price, row['id']))
    winners = set()
    for matches in groups.values():
        if len(matches) < minimum:
            continue
        lowest = min(matches)[0]
        winners.update(identity for price, identity in matches if price == lowest)
    return winners


def comparison_winners(active):
    groups = {}
    for rows in active.values():
        for row in rows:
            groups.setdefault(title_key(row['title']), []).append(row)
    return {winner for rows in groups.values() for winner in best_prices(rows, minimum=2)}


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


def keyword_variants(title):
    variants = []
    for term in set(title_words(title)):
        choices = {term}
        if len(term.rstrip('s')) >= 3 and not term.endswith('ss'):
            choices.add(term[:-1] if term.endswith('s') else term + 's')
        variants.append(choices)
    return variants


def matches_keywords(title, variants):
    words = set(title_words(title))
    return all(words & choices for choices in variants)


def price_history(db, owner, query):
    variants = keyword_variants(query)
    rows = db.execute(
        'SELECT h.*,s.name AS store_name FROM flyer_price_history h '
        'JOIN flyer_stores s ON s.id=h.store_id WHERE s.owner_id=? '
        'ORDER BY h.valid_to DESC,h.valid_from DESC,h.store_id,h.title,h.price_cents',
        (owner,),
    )
    matches = []
    for row in rows:
        if (matches_keywords(row['title'], variants) if variants
                else title_key(row['title']) == title_key(query)):
            matches.append(row)
            if len(matches) == 100:
                break
    return matches


def comparison(db, user_id, title, today, *, keywords=False):
    variants = keyword_variants(title) if keywords else []
    params = [user_id, today]
    title_filter = ''
    if not variants:
        title_filter = 'AND o.title_key=? '
        params.append(title_key(title))
    rows = db.execute(
        'SELECT o.* FROM flyer_offers o JOIN flyer_stores s ON s.id=o.store_id '
        "WHERE (s.owner_id=? OR o.visibility='shared') AND o.valid_from<=? " + title_filter +
        'ORDER BY o.store_id,o.valid_to DESC,o.id DESC',
        params,
    )
    active, expired = {}, set()
    for row in rows:
        if variants and not matches_keywords(row['title'], variants):
            continue
        if row['valid_to'] < today:
            expired.add(row['store_id'])
        else:
            active.setdefault(row['store_id'], []).append(row)
    return active, expired


def tracked_editions(db, user_id, today):
    editions, products = {}, {}
    for row in db.execute(
        'SELECT o.* '
        'FROM flyer_offers o JOIN flyer_stores s ON s.id=o.store_id '
        "WHERE (s.owner_id=? OR o.visibility='shared') AND o.valid_to>=? "
        'ORDER BY o.valid_from,o.valid_to,o.source,o.title_key,o.id',
        (user_id, today),
    ):
        edition = row['source'], row['valid_from'], row['valid_to']
        editions.setdefault(row['store_id'], {}).setdefault(edition, []).append(row)
        if row['valid_from'] <= today:
            products.setdefault(row['title_key'], []).append(row)

    def lowest_advertised_price(offers):
        return min((row['price_cents'] for row in offers if is_comparable(row)), default=float('inf'))

    def offer_order(row):
        dimension, rate = unit_price(row)
        return not is_comparable(row), dimension, rate

    catalog = [
        (offers[0]['title'], sorted(offers, key=offer_order), best_prices(offers, minimum=2))
        for _, offers in sorted(products.items(), key=lambda item: (lowest_advertised_price(item[1]), item[0]))
    ]
    return editions, catalog
