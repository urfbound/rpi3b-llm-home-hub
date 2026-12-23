import re
import sqlite3
from datetime import date
from pathlib import Path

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


def add_priced_recipe(app, title, ingredients, *, owner=2, visibility='shared'):
    with sqlite3.connect(app.config['DATABASE']) as db:
        recipe_id = db.execute(
            'INSERT INTO recipes(title,default_servings,created_by,visibility) VALUES(?,2,?,?)',
            (title, owner, visibility),
        ).lastrowid
        db.executemany(
            'INSERT INTO recipe_ingredients(recipe_id,position,name,quantity,unit) VALUES(?,?,?,?,?)',
            ((recipe_id, position, *ingredient) for position, ingredient in enumerate(ingredients)),
        )


def recipe_section(client):
    page = client.get('/flyers?recipes=1')
    assert page.status_code == 200
    return page.get_data(as_text=True).split('<h2>Low-cost recipes</h2>', 1)[1].split('</section>', 1)[0]


def test_recipe_deals_use_normalized_names_and_package_prices(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(
        alice, 1, '2026-12-16', '2026-12-22',
        'Carrots 2 lb bag\t$0.97 / ea\nGreen Onions\t$1/kg\n'
        'Eggs 12-pack\t$3 / ea\nOlive Oil 1 L\t$10 / ea\n'
        'Unsalted Butter (brand: Example Market) 454 g\t$4.54 / ea\n'
        'Salted Butter 454 g\t$0.99 / ea\n'
        'Carrots\t$0.10/kg\tMembers only\nCarrots 1 kg\t2 for $0.20',
    )
    add_priced_recipe(app, 'Roasted carrots', [('Carrot, chopped', '1', 'pound')])
    add_priced_recipe(app, 'Eggs and scallions', [('egg', '2', ''), ('scallions', '100', 'grams')])
    add_priced_recipe(app, 'Oil dressing', [('olive oil', '2', 'tablespoons')])
    add_priced_recipe(app, 'Butter tasting', [('unsalted butter', '200', 'g')])
    section = recipe_section(alice)
    assert 'Roasted carrots · $0.24 per serving' in section
    assert 'Eggs and scallions · $0.30 per serving' in section
    assert 'Oil dressing · $0.15 per serving' in section
    assert 'Butter tasting · $1.00 per serving' in section
    assert '$0.97 / ea' in alice.get('/flyers').get_data(as_text=True)


def test_recipe_deals_explain_partial_matches_without_inventing_prices(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(
        alice, 1, '2026-12-16', '2026-12-22',
        'Yellow Onions 2 lb bag\t$0.97 / ea\nGreen Cabbage\t$0.49/lb\n'
        'Example Market Pasta\t$1.99 / ea\nPotato Chips 177–235 g\t$2.66 / ea\n'
        'Broth 2 x 500 mL\t$2 / ea\nPlain Yogurt 500 g or 750 g\t$3 / ea\n'
        'Olive Oil 1 L\t$3 / ea\tMembers only\nGreen Onion\t$0.20 / ea',
    )
    add_priced_recipe(app, 'Soup', [
        ('Yellow Onion', '1', ''), ('green cabbage', '4', 'cups'), ('broth', '500', 'ml'),
        ('olive oil', '1', 'tbsp'), ('salt', '', ''),
    ])
    add_priced_recipe(app, 'Pasta snack', [('Spaghetti', '250', 'g'), ('Potato Chips', '100', 'g')])
    add_priced_recipe(app, 'Yogurt bowl', [('Plain Yogurt', '100', 'g')])
    section = recipe_section(alice)
    assert 'No recipes have a complete comparable estimate' in section
    details = section.split('Recipes with flyer deals', 1)[1]
    for phrase in ('Soup', 'Yellow Onions 2 lb bag', 'Green Cabbage', 'No compatible price unit',
                   'Broth 2 x 500 mL', '$1.00', 'Members only', 'No current offer',
                   'Pasta snack', 'Example Market Pasta', 'Possible match', 'Potato Chips 177–235 g',
                   'Plain Yogurt 500 g or 750 g'):
        assert phrase in details
    assert '>Green Onion<' not in details


def test_recipe_deals_only_use_current_offers_and_visible_recipes(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Carrots 1 kg\t$2 / ea')
    import_edition(alice, 1, '2026-12-17', '2026-12-23', 'Carrots 1 kg\t$0.10 / ea')
    import_edition(alice, 1, '2026-12-09', '2026-12-15', 'Carrots 1 kg\t$0.11 / ea')
    add_priced_recipe(app, 'Shared carrots', [('carrot', '1', 'kg')])
    add_priced_recipe(app, 'Private carrots', [('carrot', '1', 'kg')], visibility='private')
    assert 'Shared carrots · $1.00 per serving' in recipe_section(alice)
    assert 'Shared carrots' not in recipe_section(bob)
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("UPDATE flyer_offers SET visibility='shared' WHERE price_cents=200")
    section = recipe_section(bob)
    assert 'Shared carrots · $1.00 per serving' in section
    assert 'Private carrots' not in section


def test_recipe_deals_keep_recipe_and_offer_package_sizes_separate(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(
        alice, 1, '2026-12-16', '2026-12-22',
        'Cream Cheese (500 g)\t$5 / ea\nCarrots 2 lb bag\t$2/kg\n'
        'Plain Yogurt (500–750 g)\t$3 / ea\nCooking Oil 1,500 mL\t$0.10 / ea',
    )
    add_priced_recipe(app, 'Cream cheese spread', [('Cream Cheese (250 g)', '2', 'pkg')])
    add_priced_recipe(app, 'Carrot sticks', [('Carrots', '1', 'kg')])
    add_priced_recipe(app, 'Yogurt dip', [('Plain Yogurt', '200', 'g')])
    add_priced_recipe(app, 'Oil marinade', [('Cooking Oil', '200', 'ml')])
    section = recipe_section(alice)
    assert 'Cream cheese spread · $2.50 per serving' in section
    assert 'Carrot sticks · $1.00 per serving' in section
    details = section.split('Recipes with flyer deals', 1)[1]
    assert 'Yogurt dip' in details and 'Oil marinade' in details
    assert details.count('No compatible price unit') == 2


def test_recipe_deal_discovery_prefers_food_identity_over_shared_words(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(
        alice, 1, '2026-12-16', '2026-12-22',
        'Example Large Eggs\t$4 / ea\nExample Egg Nog\t$2 / ea\n'
        'Green Onions\t$1 / kg\nYellow Onions 2 lb bag\t$1 / ea\n'
        'Carrots 2 lb bag\t$2 / ea\nWhole White Mushrooms 227 g\t$2 / ea',
    )
    add_priced_recipe(app, 'A cake', [('egg', '2', ''), ('flour', '200', 'g')])
    add_priced_recipe(app, 'Z stew', [
        ('chopped onion', '100', 'g'), ('grated raw carrots', '1', 'lb'),
        ('mushrooms, finely sliced', '227', 'g'), ('stock', '1', 'cup'),
    ])
    section = recipe_section(alice)
    assert section.index('Z stew') < section.index('A cake')
    assert '3 confirmed' in section and '3 of 4 ingredients priced' in section
    assert 'Example Large Eggs' in section and 'Example Egg Nog' not in section
    assert 'Yellow Onions 2 lb bag' in section and 'Green Onions' not in section
    assert 'Whole White Mushrooms 227 g' in section and 'No current offer' in section
    assert section.index('Recipes with flyer deals') < section.index('Complete per-serving estimates')
    assert 'No recipes have a complete comparable estimate' in section


def test_flyer_owner_can_confirm_product_but_missing_carton_size_is_not_guessed(app, monkeypatch):
    today = date(2026, 12, 16)
    monkeypatch.setattr('homehub.app.household_today', lambda db: today)
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Example Large Eggs\t$4 / ea')
    add_priced_recipe(app, 'Boiled eggs', [('eggs', '2', '')])
    url = '/flyers/offers/1/ingredient'
    product = dict(store_id='1', title_key='example large eggs')
    assert 'Confirm ingredient for Example Large Eggs' in recipe_section(alice)
    assert alice.post(url, data={'ingredient': 'eggs'}).status_code == 400
    assert post(alice, url, ingredient='!!!').status_code == 400
    assert post(alice, url, ingredient='x' * 129).status_code == 400
    assert post(bob, url, ingredient='eggs', **product).status_code == 404
    assert post(alice, url, ingredient='eggs', **product).status_code == 302
    section = recipe_section(alice)
    assert '1 confirmed' in section and 'Carton count not given' in section
    assert 'Boiled eggs · $' not in section
    assert 'Example Large Eggs' not in recipe_section(bob)
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("UPDATE flyer_offers SET visibility='shared'")
    assert 'Carton count not given' in recipe_section(bob)
    assert 'Confirm ingredient for Example Large Eggs' not in recipe_section(bob)
    assert post(bob, url, ingredient='eggs', **product).status_code == 404
    import_edition(alice, 1, '2026-12-23', '2026-12-29', 'Example Large Eggs\t$5 / ea')
    today = date(2026, 12, 23)
    assert 'Carton count not given' in recipe_section(alice)
    assert post(alice, url, ingredient='', **product).status_code == 404
    assert post(alice, '/flyers/offers/2/ingredient', ingredient='', **product).status_code == 302
    assert 'Possible match' in recipe_section(alice)


def test_flyer_ingredient_confirmation_upgrades_existing_offers(app, monkeypatch):
    from homehub.app import initialize_database
    from homehub.constants import LATEST_SCHEMA_VERSION

    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Example Butter 454 g\t$4.54 / ea')
    add_priced_recipe(app, 'Butter tasting', [('butter', '200', 'g')])
    path = app.config['DATABASE']
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE IF EXISTS flyer_product_ingredients')
        db.execute('PRAGMA user_version=41')
    initialize_database(Path(path))
    assert 'Possible match' in recipe_section(alice)
    assert post(alice, '/flyers/offers/1/ingredient', ingredient='butter',
                store_id='1', title_key='example butter 454 g').status_code == 302
    assert 'Butter tasting · $1.00 per serving' in recipe_section(alice)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (LATEST_SCHEMA_VERSION,)
        assert db.execute('SELECT title,advertised_price FROM flyer_offers').fetchone() == (
            'Example Butter 454 g', '$4.54 / ea',
        )


def test_flyer_confirmation_does_not_label_a_replaced_product(app, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda db: date(2026, 12, 16))
    alice = sign_in(app, 'alice', 'alice chat password')
    assert post(alice, '/flyers/stores', name='Market').status_code == 302
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Example Butter 454 g\t$4.54 / ea')
    import_edition(alice, 1, '2026-12-16', '2026-12-22', 'Example Cheddar 454 g\t$4.54 / ea')
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT id,title FROM flyer_offers').fetchall() == [(1, 'Example Cheddar 454 g')]
    stale = post(alice, '/flyers/offers/1/ingredient',
                 ingredient='butter', store_id='1', title_key='example butter 454 g')
    assert stale.status_code == 409
