import re
import sqlite3
from datetime import date

from test_chat_requests import app, csrf, sign_in


def post(client, url, **values):
    return client.post(url, data={'_csrf': csrf(client), **values})


def import_edition(client, store_id, start, end, rows, *, retain=False):
    fields = dict(store_id=store_id, source='https://example.test/flyer',
                  valid_from=start, valid_to=end, rows=rows)
    preview = post(client, '/flyers/import', **fields)
    assert preview.status_code == 200
    signature = re.search(rb'name="review" value="([^"]+)"', preview.data)[1].decode()
    assert post(client, '/flyers/import', **fields, review=signature,
                retain_history='1' if retain else '').status_code == 302
    return preview.data


def test_quick_price_entry_reuses_edition_and_appends_without_duplicates(app, monkeypatch):
    today = date(2026, 12, 16)
    monkeypatch.setattr('homehub.app.household_today', lambda db=None: today)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    source = 'https://example.test/flyer'
    assert post(alice, '/flyers/stores', name='Market', flyer_url=source).status_code == 302
    assert b'Open official flyer' in alice.get('/flyers').data
    assert post(bob, '/flyers/stores/1/link', flyer_url=source).status_code == 404
    assert post(alice, '/flyers/stores/1/link', flyer_url='javascript:alert(1)').status_code == 400
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Pears\t$2.00/kg')
    with sqlite3.connect(app.config['DATABASE']) as db:
        list_id = db.execute(
            "INSERT INTO household_lists(title,visibility,created_by,kind) VALUES('Basket','private',2,'shopping')"
        ).lastrowid
        item_id = db.execute("INSERT INTO shopping_items(text,list_id,created_by) VALUES('Grapes',?,2)",
                             (list_id,)).lastrowid
    assert b'Log price' in alice.get(f'/lists?list_id={list_id}').data
    quick = f'/flyers/quick?item_id={item_id}'
    page = alice.get(quick).data
    assert b'value="Grapes"' in page and b'value="2026-12-22"' in page and source.encode() in page
    assert bob.get(quick).status_code == 404
    assert bob.get('/flyers/quick?store_id=1').status_code == 404

    common = dict(store_id='1', source=source, valid_from='2026-12-16', valid_to='2026-12-22')
    review = post(alice, '/flyers/import', **common, mode='quick',
                  title=['Grapes', 'Apples', ''], price=['$3.97 / 500 g', '$2.00/kg', ''],
                  qualifier=['', 'Limit 2', ''])
    assert review.status_code == 200 and b'$7.94/kg' in review.data
    signature = re.search(rb'name="review" value="([^"]+)"', review.data)[1].decode()
    payload = dict(common, rows='Grapes\t$3.97 / 500 g\t\nApples\t$2.00/kg\tLimit 2', review=signature)
    assert post(alice, '/flyers/import', **payload).status_code == 409
    for _ in range(2):
        saved = post(alice, '/flyers/import', **payload, mode='quick')
        assert saved.status_code == 302 and '/flyers/quick?store_id=1' in saved.location
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT title FROM flyer_offers ORDER BY title').fetchall() == [
            ('Apples',), ('Grapes',), ('Pears',),
        ]

    today = date(2026, 12, 23)
    assert b'value="2026-12-22"' not in alice.get(quick).data


def test_flyer_retention_keeps_only_opted_in_price_history_after_two_weeks(app, monkeypatch):
    today = date(2026, 12, 16)
    monkeypatch.setattr('homehub.app.household_today', lambda db: today)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    preview = import_edition(alice, 1, '2026-12-10', '2026-12-16',
                             'Red Grapes\t2 for $5.00\tSpecial member wording', retain=True)
    assert b'name="retain_history"' in preview
    import_edition(alice, 1, '2026-12-11', '2026-12-16', 'Green Grapes\t$3.95/kg')

    today = date(2026, 12, 30)
    assert b'Only expired offers' in alice.get('/flyers?q=grapes').data
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT count(*) FROM flyer_offers').fetchone() == (2,)

    today = date(2026, 12, 31)
    page = alice.get('/flyers?q=grape').data
    assert b'Price history' in page and b'Red Grapes' in page and b'2 for $5.00' in page
    assert b'Green Grapes' not in page and b'Special member wording' not in page
    assert b'Red Grapes' not in bob.get('/flyers?q=grape').data
    alice.get('/flyers?q=grape')
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT count(*) FROM flyer_offers').fetchone() == (0,)
        assert db.execute('SELECT count(*) FROM flyer_price_history').fetchone() == (1,)
    too_old = post(alice, '/flyers/import', store_id=1, source='https://example.test/flyer',
                   valid_from='2026-12-10', valid_to='2026-12-16', rows='Red Grapes\t$5.00')
    assert too_old.status_code == 400
    assert post(alice, '/flyers/stores/1/remove').status_code == 302
    assert b'Red Grapes' not in alice.get('/flyers?q=grape').data


def test_flyer_keyword_search_shows_titles_without_ranking_different_products_together(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    for store in ('Tiger', 'Market'):
        assert post(alice, '/flyers/stores', name=store).status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22',
                   'Red Seedless Grapes\t$3.97/kg\nGreen Grapes\t$1.99/kg\nGrapefruit\t$1.49/kg')
    import_edition(alice, 2, '2026-12-16', '2026-12-22', 'Red Seedless Grapes\t$2.99/kg')

    page = alice.get('/flyers?q=grape').data.split(b'id="active-prices"', 1)[0]
    assert page.count(b'Red Seedless Grapes') == 2
    assert b'Green Grapes' in page and b'Grapefruit' not in page
    assert page.count(b'Lowest comparable unit price') == 1
    assert re.search(rb'\$2\.99/kg[^<]*<small>.*?</small>\s*.*Lowest comparable unit price', page)
    narrower = alice.get('/flyers?q=seedless%2C+RED+grapes').data.split(b'id="active-prices"', 1)[0]
    assert b'$3.97/kg' in narrower and b'$1.99/kg' not in narrower
    assert b'Red Seedless Grapes' not in bob.get('/flyers?q=grape').data


def test_flyer_changeover_distinguishes_preview_current_and_expired(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    client = sign_in(app, 'alice', 'alice chat password')
    assert post(client, '/flyers/stores', name='Market').status_code == 302
    old = import_edition(client, 1, '2026-12-10', '2026-12-16', 'Red Grapes\t$2.99/kg')
    new = import_edition(client, 1, '2026-12-17', '2026-12-24', 'Green Grapes\t$1.99/kg')
    assert b'Current edition' in old
    assert b'Upcoming edition' in new
    first = client.get('/flyers?q=grapes').data
    comparison = first.split(b'id="active-prices"', 1)[0]
    assert b'$2.99/kg' in comparison and b'$1.99/kg' not in comparison
    assert b'Upcoming edition' in first and b'December 17, 2026' in first

    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 17))
    second = client.get('/flyers?q=grapes').data
    assert b'$1.99/kg' in second and b'$2.99/kg' not in second
    late = import_edition(client, 1, '2026-12-10', '2026-12-16', 'Red Grapes\t$2.99/kg')
    assert b'Expired edition' in late
    assert b'Only expired offers' in client.get('/flyers?q=red+grapes').data


def test_flyer_catalog_groups_active_offers_and_lists_editions_under_their_stores(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    for store in ('Tiger', 'Market'):
        assert post(alice, '/flyers/stores', name=store).status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22',
                   'Pears\t$1.20/lb\nPears\t$0.50/kg\tMembers only\nBananas\t$0.99/kg')
    import_edition(alice, 2, '2026-12-10', '2026-12-16', 'PEARS\t$2.00/kg')
    import_edition(alice, 2, '2026-12-17', '2026-12-24', 'Preview Apples\t$1.00/kg')
    import_edition(alice, 1, '2026-12-09', '2026-12-15', 'Expired Oranges\t$1.00/kg')

    page = alice.get('/flyers').data
    catalog = page.split(b'id="active-prices"', 1)[1].split(b'</section>', 1)[0]
    assert catalog.lower().index(b'bananas') < catalog.lower().index(b'pears')
    assert len(re.findall(rb'<summary>\s*Pears\s*</summary>', catalog, re.I)) == 1
    assert catalog.index(b'$2.00/kg') < catalog.index(b'$1.20/lb') < catalog.index(b'$0.50/kg')
    assert b'Members only' in catalog
    assert b'Preview Apples' not in catalog and b'Expired Oranges' not in page
    tracking = page.split(b'Tracked stores', 1)[1].split(b'</section>', 1)[0]
    market, tiger = tracking.split(b'Tiger', 1)
    assert b'Market' in market and b'Preview Apples' in market and b'$2.00/kg' in market
    assert b'Preview Apples' not in tiger and b'Bananas' in tiger
    assert b'Preview Apples' not in bob.get('/flyers').data


def test_flyers_private_review_and_sixteen_store_comparison(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 15))
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert re.search(rb'href="/lists"[^>]*>Lists</a>\s*<a href="/flyers"', alice.get('/flyers').data)
    for index in range(16):
        assert post(alice, '/flyers/stores', name=f'Store {index}').status_code == 302
    assert post(alice, '/flyers/stores', name='Too many').status_code == 409
    fields = dict(store_id='1', source='https://example.test/flyer',
                  valid_from='2026-12-14', valid_to='2026-12-20',
                  rows='Apples\t$2.00/kg\nApples\t$1 or $2')
    preview = post(alice, '/flyers/import', **fields)
    assert preview.status_code == 200
    assert b'1 row excluded' in preview.data
    assert b'No current offer' in alice.get('/flyers?q=Apples').data
    signature = re.search(rb'name="review" value="([^"]+)"', preview.data)[1].decode()
    assert post(bob, '/flyers/import', **fields, review=signature).status_code == 404
    assert post(alice, '/flyers/import', **dict(fields, rows='Apples\t$1.00/kg'),
                review=signature).status_code == 409
    browser_fields = dict(fields, rows=fields['rows'].replace('\n', '\r\n'))
    assert post(alice, '/flyers/import', **browser_fields, review=signature).status_code == 302
    assert post(alice, '/flyers/import', **fields, review=signature).status_code == 302
    with sqlite3.connect(app.config['DATABASE']) as db:
        list_id = db.execute(
            "INSERT INTO household_lists(title,visibility,created_by,kind) VALUES('Private basket','private',2,'shopping')"
        ).lastrowid
        item_id = db.execute("INSERT INTO shopping_items(text,list_id,created_by) VALUES('Apples',?,2)",
                             (list_id,)).lastrowid
    page = alice.get(f'/flyers?item_id={item_id}').data
    assert b'$2.00' in page and page.count(b'No current offer') == 15
    assert b'$2.00' not in bob.get('/flyers?q=Apples').data
    assert b'$2.00' in alice.get(f'/flyers?list_id={list_id}').data
    assert bob.get(f'/flyers?item_id={item_id}').status_code == 404
    assert bob.get(f'/flyers?list_id={list_id}').status_code == 404
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT count(*) FROM flyer_offers').fetchone() == (1,)
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 21))
    assert b'Only expired offers' in alice.get(f'/flyers?item_id={item_id}').data


def test_comparable_offers_do_not_mix_conditions_or_dimensions():
    from homehub.flyers import best_prices

    def offer(price, unit, basis_quantity=1, qualifier='', quantity=1):
        return dict(price_cents=price, basis_unit=unit, basis_quantity=basis_quantity,
                    offer_quantity=quantity, qualifier=qualifier, id=price)

    rows = [offer(200, 'kg'), offer(120, 'lb'), offer(100, 'kg', qualifier='Member'),
            offer(150, 'each'), offer(90, 'g', 100), offer(100, 'each', quantity=2)]
    assert best_prices(rows) == {200, 150}


def test_recipe_estimate_uses_compatible_units_and_exposes_missing_prices():
    from fractions import Fraction
    from homehub.flyers import recipe_cost

    offer = dict(price_cents=200, basis_unit='kg', basis_quantity=1,
                 qualifier='', offer_quantity=1)
    ingredients = [('Apples', Fraction(250), 'g'), ('Butter', Fraction(50), 'g')]
    assert recipe_cost(ingredients, {'apples': [offer]}) == (50, ['Butter'])
    assert recipe_cost(ingredients[:1], {'apples': [dict(offer, basis_unit='each')]}) == (0, ['Apples'])
