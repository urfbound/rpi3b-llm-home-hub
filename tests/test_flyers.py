import re
import sqlite3
from datetime import date

from test_chat_requests import app, csrf, sign_in


def post(client, url, **values):
    return client.post(url, data={'_csrf': csrf(client), **values})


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
