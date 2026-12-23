from http import HTTPStatus
import sqlite3
import re

import pytest

from homehub.constants import RECIPE_USER_NOTE_MAXIMUM
from homehub.app import PH, create_app


@pytest.fixture
def app(tmp_path):
    app = create_app({
        'TESTING': True, 'SECRET_KEY': 'recipe-sharing-test-secret',
        'DATABASE': str(tmp_path / 'recipes.sqlite3'),
    })
    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        for username, display, role, kind in (
            ('alex', 'Alex', 'admin', 'person'),
            ('bob', 'Bob', 'user', 'person'),
            ('carol', 'Carol', 'user', 'person'),
            ('house', 'House', 'user', 'house'),
        ):
            db.execute('INSERT INTO users(username,display_name,password_hash,role,account_kind) '
                       'VALUES(?,?,?,?,?)', (username, display, PH.hash(f'{username} password'), role, kind))
        db.commit()
    return app


def csrf(client):
    client.get('/login')
    with client.session_transaction() as session:
        return session['csrf_token']


def sign_in(app, username):
    client = app.test_client()
    response = client.post('/login', data={
        'username': username, 'password': f'{username} password', '_csrf': csrf(client),
    })
    assert response.status_code == HTTPStatus.FOUND
    return client


def seed_recipe(app, visibility='shared', owner=1):
    with sqlite3.connect(app.config['DATABASE']) as db:
        cursor = db.execute('INSERT INTO recipes(title,description,default_servings,created_by,visibility) '
                            'VALUES(?,?,?,?,?)', ('House soup', 'Warm and easy', 4, owner, visibility))
        recipe_id = cursor.lastrowid
        db.execute('INSERT INTO recipe_ingredients(recipe_id,position,name) VALUES(?,?,?)',
                   (recipe_id, 0, 'Beans'))
        db.execute('INSERT INTO recipe_steps(recipe_id,position,text) VALUES(?,?,?)',
                   (recipe_id, 0, 'Simmer.'))
        db.commit()
    return recipe_id


def recipe_edit_payload(client, **overrides):
    payload = {
        '_csrf': csrf(client), 'title': 'House soup', 'description': 'Warm and easy',
        'default_servings': '4', 'ingredient_quantity': [''], 'ingredient_unit': [''],
        'ingredient_name': ['Beans'], 'ingredient_note': [''], 'step': ['Simmer.'],
        'visibility': 'private', 'category': 'Dinner',
    }
    payload.update(overrides)
    return payload


def test_private_recipe_is_visible_only_to_owner_allowlist_and_admin(app):
    recipe_id = seed_recipe(app, visibility='private')
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('INSERT INTO recipe_access(recipe_id,user_id) VALUES(?,2)', (recipe_id,))
        db.commit()
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    house = sign_in(app, 'house')
    admin = sign_in(app, 'alex')

    detail = bob.get(f'/recipes/{recipe_id}')
    assert detail.status_code == HTTPStatus.OK
    assert '<title>🔒 House soup · Home Hub</title>'.encode() in detail.data
    assert 'title="Private">🔒</span>'.encode() in detail.data
    assert b'House soup' in bob.get('/recipes').data
    denied = carol.get(f'/recipes/{recipe_id}')
    assert denied.status_code == HTTPStatus.NOT_FOUND
    assert b'House soup' not in denied.data
    assert carol.get(f'/recipes/{recipe_id}?servings=8').status_code == HTTPStatus.NOT_FOUND
    assert b'House soup' not in carol.get('/recipes').data
    assert carol.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'Should not persist', '_csrf': csrf(carol),
    }).status_code == HTTPStatus.NOT_FOUND
    assert house.get(f'/recipes/{recipe_id}').status_code == HTTPStatus.NOT_FOUND
    assert admin.get(f'/recipes/{recipe_id}').status_code == HTTPStatus.OK


def test_recipe_visibility_is_in_card_footer_not_in_card_title(app):
    shared = seed_recipe(app)
    private = seed_recipe(app, visibility='private')
    alex = sign_in(app, 'alex')
    for recipe_id, icon, label in ((shared, '👥', 'Shared with household'), (private, '🔒', 'Private')):
        detail = alex.get(f'/recipes/{recipe_id}').data
        assert f'<title>{icon} House soup · Home Hub</title>'.encode() in detail
        library = alex.get(f'/recipes?preview={recipe_id}').data
        assert f'<title>{icon} House soup · Recipes · Home Hub</title>'.encode() in library
        assert library.count(f'title="{label}">{icon}</span>'.encode()) == 2
        cards = re.findall(rb'<li>(.*?</li>)', library.split(b'<ul class="recipe-cards">', 1)[1], re.S)
        card = next(card for card in cards if f'title="{label}"'.encode() in card)
        assert re.search(rb'<a [^>]+>House soup</a>', card)
        assert re.search(rb'<div class="recipe-card-footer">.*title="' + label.encode() + rb'"', card, re.S)


def test_recipe_favourites_are_personal_and_follow_recipe_access(app):
    recipe_id = seed_recipe(app)
    other = seed_recipe(app, visibility='private')
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    alex = sign_in(app, 'alex')
    house = sign_in(app, 'house')
    url = f'/recipes/{recipe_id}/favorite'
    assert b'Add House soup to favourites' in bob.get('/recipes').data
    assert bob.post(url, data={'favorite': '1'}).status_code == HTTPStatus.BAD_REQUEST
    assert bob.post(url, data={'favorite': '1', '_csrf': csrf(bob)}, follow_redirects=True).status_code == HTTPStatus.OK
    assert b'Remove House soup from favourites' in bob.get(f'/recipes/{recipe_id}').data
    assert b'House soup</a>' in bob.get('/recipes?scope=favourites&q=beans').data
    assert b'House soup</a>' not in carol.get('/recipes?scope=favourites').data
    assert house.post(url, data={'favorite': '1', '_csrf': csrf(house)}).status_code == HTTPStatus.FORBIDDEN
    assert bob.post(f'/recipes/{other}/favorite', data={
        'favorite': '1', '_csrf': csrf(bob),
    }).status_code == HTTPStatus.NOT_FOUND
    assert alex.post(f'/recipes/{recipe_id}/edit', data=recipe_edit_payload(alex)).status_code == HTTPStatus.FOUND
    assert b'House soup</a>' not in bob.get('/recipes?scope=favourites').data
    assert alex.post(f'/recipes/{recipe_id}/edit', data=recipe_edit_payload(
        alex, visibility='shared',
    )).status_code == HTTPStatus.FOUND
    assert b'House soup</a>' not in bob.get('/recipes?scope=favourites').data


def test_recipe_star_totals_update_on_cards_and_detail(app):
    recipe_id = seed_recipe(app)
    other_id = seed_recipe(app, visibility='private')
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    house = sign_in(app, 'house')
    detail = f'/recipes/{recipe_id}'

    def check_count(client, number):
        count = f'class="recipe-star-count">{number}</span>'.encode()
        assert count in client.get('/recipes').data
        assert count in client.get(detail).data

    check_count(bob, 0)
    for user, number in ((bob, 1), (carol, 2)):
        assert user.post(detail + '/favorite', data={
            '_csrf': csrf(user), 'favorite': '1',
        }).status_code == HTTPStatus.FOUND
        check_count(bob, number)
    check_count(house, 2)
    assert b'name="favorite"' not in house.get(detail).data
    assert b'from favourites' in bob.get(detail).data
    assert bob.post(detail + '/favorite', data={
        '_csrf': csrf(bob), 'favorite': '0',
    }).status_code == HTTPStatus.FOUND
    check_count(bob, 1)
    assert b'to favourites' in bob.get(detail).data
    assert bob.get(f'/recipes/{other_id}').status_code == HTTPStatus.NOT_FOUND


def test_recipe_favourites_limit_and_removal_after_schema_upgrade(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('DROP TABLE IF EXISTS recipe_favourites')
        db.execute('PRAGMA user_version=41')
        db.executemany("INSERT INTO recipes(title,created_by) VALUES(?,1)",
                       [(f'Dish {n:02d}',) for n in range(1, 66)])
    upgraded = create_app(dict(app.config))
    bob = sign_in(upgraded, 'bob')
    carol = sign_in(upgraded, 'carol')

    def favourite(client, recipe_id, value='1'):
        return client.post(f'/recipes/{recipe_id}/favorite?scope=favourites', data={
            'favorite': value, '_csrf': csrf(client),
        }, follow_redirects=True)

    for recipe_id in range(1, 65):
        assert favourite(bob, recipe_id).status_code == HTTPStatus.OK
    assert b'up to 64' not in favourite(bob, 64).data
    assert b'up to 64' in favourite(bob, 65).data
    assert b'Dish 65</a>' in favourite(carol, 65).data
    assert b'Dish 65</a>' not in bob.get('/recipes?scope=favourites').data
    assert b'Dish 01</a>' not in favourite(bob, 1, value='0').data
    assert b'Dish 65</a>' in favourite(bob, 65).data


def test_recipe_tag_cloud_and_preview_follow_recipe_access(app):
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    assert bob.post('/recipes', data=recipe_edit_payload(
        bob, tags='Secret family tag', allowed_user_ids='3',
    )).status_code == HTTPStatus.FOUND
    assert b'Secret family tag' in carol.get('/recipes').data
    assert b'Open recipe' in carol.get('/recipes?preview=1').data
    assert bob.post('/recipes/1/edit', data=recipe_edit_payload(
        bob, category='Lunch', tags='New secret', allowed_user_ids=[],
    )).status_code == HTTPStatus.FOUND
    assert b'>House soup</a>' in bob.get('/recipes?category=Lunch&tag=new+secret').data
    assert b'Secret family tag' not in bob.get('/recipes').data
    page = carol.get('/recipes?preview=1').data
    assert b'House soup' not in page
    assert b'New secret' not in page
    assert b'id="recipe-preview"' not in page


def test_recipe_search_ranks_ingredient_matches_and_prefers_own_recipes(app):
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.executemany('INSERT INTO recipes(title,ingredients,instructions,created_by) VALUES(?,?,?,?)', [
            ('My dinner', 'beans rice tomatoes', 'Start in a slow cooker.', 2),
            ('House dinner', 'beans rice tomatoes', '', 1),
            ('Quick snack', 'beans', '', 1),
            ('Plain toast', 'bread', '', 1),
        ])
    bob = sign_in(app, 'bob')
    app.config['INFERENCE_ENABLED'] = False
    page = bob.get('/recipes?q=BEANS+rice+tomatoes').data
    assert page.index(b'My dinner') < page.index(b'House dinner') < page.index(b'Quick snack')
    assert b'Plain toast' not in page
    mine = bob.get('/recipes?q=beans&scope=mine').data
    assert b'My dinner' in mine and b'House dinner' not in mine
    assert b'My dinner' in bob.get('/recipes?q=slow+cooker').data
    assert bob.get('/recipes?q=' + 'a' * 81).status_code == HTTPStatus.BAD_REQUEST


def test_recipe_search_uses_live_visibility_and_excludes_personal_notes(app):
    recipe = seed_recipe(app, visibility='private')
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('INSERT INTO recipe_access(recipe_id,user_id) VALUES(?,2)', (recipe,))
        db.execute('INSERT INTO recipe_notes(recipe_id,user_id,note) VALUES(?,1,?)',
                   (recipe, 'Private truffle trick'))
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    assert b'House soup' in bob.get('/recipes?q=beans+simmer').data
    assert b'House soup' not in carol.get('/recipes?q=beans').data
    assert b'House soup' not in bob.get('/recipes?q=truffle').data
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('DELETE FROM recipe_access WHERE recipe_id=? AND user_id=2', (recipe,))
    assert b'House soup' not in bob.get('/recipes?q=beans').data


def test_recipe_creation_can_be_private_with_an_allowlist(app):
    alex = sign_in(app, 'alex')
    response = alex.post('/recipes', data={
        'title': 'Private pie', 'description': '', 'default_servings': '4', 'category': 'Dessert',
        'ingredient_quantity': ['1'], 'ingredient_unit': ['cup'],
        'ingredient_name': ['berries'], 'ingredient_note': [''], 'step': ['Bake.'],
        'visibility': 'private', 'allowed_user_ids': ['2'], '_csrf': csrf(alex),
    })

    assert response.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        recipe_id, visibility = db.execute('SELECT id,visibility FROM recipes WHERE title=?',
                                           ('Private pie',)).fetchone()
        allowed = db.execute('SELECT user_id FROM recipe_access WHERE recipe_id=?',
                             (recipe_id,)).fetchall()
    assert visibility == 'private'
    assert allowed == [(2,)]


def test_personal_notes_are_private_to_each_author_but_visible_to_recipe_viewers(app):
    recipe_id = seed_recipe(app)
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    house = sign_in(app, 'house')

    assert bob.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'Add lemon zest', '_csrf': csrf(bob),
    }).status_code == HTTPStatus.FOUND
    assert bob.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'Use fresh lemon zest', '_csrf': csrf(bob),
    }).status_code == HTTPStatus.FOUND
    assert carol.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'Serve with salad', '_csrf': csrf(carol),
    }).status_code == HTTPStatus.FOUND

    bob_page = bob.get(f'/recipes/{recipe_id}')
    house_page = house.get(f'/recipes/{recipe_id}')
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT user_id,note FROM recipe_notes WHERE recipe_id=? ORDER BY user_id',
                          (recipe_id,)).fetchall() == [(2, 'Use fresh lemon zest'), (3, 'Serve with salad')]
    assert b'Use fresh lemon zest' in bob_page.data
    assert b'Serve with salad' in bob_page.data
    assert b'>Edit</button>' in bob_page.data
    assert re.search(r'<form id="edit-note-\d+"[^>]* hidden>', bob_page.data.decode())
    assert b'aria-label="Delete your note"' in bob_page.data
    assert b'Use fresh lemon zest' in house_page.data
    assert b'Edit note' not in house_page.data


def test_recipe_note_length_is_128_and_house_account_cannot_add_notes(app):
    recipe_id = seed_recipe(app)
    bob = sign_in(app, 'bob')
    house = sign_in(app, 'house')

    too_long = bob.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'x' * 129, '_csrf': csrf(bob),
    })
    house_attempt = house.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'A note', '_csrf': csrf(house),
    })

    assert too_long.status_code == HTTPStatus.BAD_REQUEST
    assert house_attempt.status_code == HTTPStatus.FORBIDDEN
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM recipe_notes').fetchone()[0] == 0


def test_recipe_note_accepts_exactly_128_characters(app):
    recipe_id = seed_recipe(app)
    bob = sign_in(app, 'bob')

    response = bob.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'x' * RECIPE_USER_NOTE_MAXIMUM, '_csrf': csrf(bob),
    })

    assert response.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT length(note) FROM recipe_notes WHERE recipe_id=?',
                          (recipe_id,)).fetchone()[0] == RECIPE_USER_NOTE_MAXIMUM


def test_recipe_owner_must_confirm_before_removing_notes_of_revoked_users(app):
    recipe_id = seed_recipe(app)
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    alex = sign_in(app, 'alex')
    for member, note in ((bob, 'Keep this'), (carol, 'Remove this')):
        assert member.post(f'/recipes/{recipe_id}/notes', data={
            'text': note, '_csrf': csrf(member),
        }).status_code == HTTPStatus.FOUND

    first = alex.post(f'/recipes/{recipe_id}/edit', data=recipe_edit_payload(
        alex, allowed_user_ids=['2'],
    ))

    assert first.status_code == HTTPStatus.OK
    assert b'Carol' in first.data
    assert b"Carol&#39;s note" in first.data or b"Carol's note" in first.data
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT visibility FROM recipes WHERE id=?', (recipe_id,)).fetchone()[0] == 'shared'
        assert db.execute('SELECT COUNT(*) FROM recipe_notes WHERE recipe_id=?', (recipe_id,)).fetchone()[0] == 2

    confirmed = alex.post(f'/recipes/{recipe_id}/edit', data=recipe_edit_payload(
        alex, allowed_user_ids=['2'], confirm_note_removal='yes',
    ))

    assert confirmed.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT visibility FROM recipes WHERE id=?', (recipe_id,)).fetchone()[0] == 'private'
        assert db.execute('SELECT user_id,note FROM recipe_notes WHERE recipe_id=?',
                          (recipe_id,)).fetchall() == [(2, 'Keep this')]
        assert db.execute('SELECT user_id FROM recipe_access WHERE recipe_id=?',
                          (recipe_id,)).fetchall() == [(2,)]


def test_recipe_note_can_be_deleted_only_by_its_author(app):
    recipe_id = seed_recipe(app)
    bob = sign_in(app, 'bob')
    carol = sign_in(app, 'carol')
    assert bob.post(f'/recipes/{recipe_id}/notes', data={
        'text': 'Add pepper', '_csrf': csrf(bob),
    }).status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        note_id = db.execute('SELECT id FROM recipe_notes WHERE recipe_id=?', (recipe_id,)).fetchone()[0]

    denied = carol.post(f'/recipes/{recipe_id}/notes/{note_id}/delete', data={'_csrf': csrf(carol)})
    allowed = bob.post(f'/recipes/{recipe_id}/notes/{note_id}/delete', data={'_csrf': csrf(bob)})

    assert denied.status_code == HTTPStatus.FORBIDDEN
    assert allowed.status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('SELECT COUNT(*) FROM recipe_notes WHERE id=?', (note_id,)).fetchone()[0] == 0
