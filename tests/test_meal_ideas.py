from http import HTTPStatus
import sqlite3

from test_chat_requests import app, sign_in
from test_document_vault import doc_id, index_next_pdf, upload
from test_epub_vault import small_book


def ideas(client, book=None, **overrides):
    data = {'ingredient_1': 'beans', 'ingredient_2': 'rice', 'ingredient_3': 'tomatoes'}
    if book is not None:
        data['book'] = book
    data.update(overrides)
    return client.get('/recipes/ideas', query_string=data)


def test_meal_ideas_prefer_owned_recipes_and_use_only_selected_book(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    app.config['INFERENCE_ENABLED'] = False
    assert b'/recipes/ideas' in alice.get('/recipes').data
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.executemany('INSERT INTO recipes(title,ingredients,instructions,created_by,visibility) VALUES(?,?,?,?,?)', [
            ('Family casserole', 'beans rice tomatoes', '', 3, 'shared'),
            ('My bean bowl', '', '', 2, 'private'),
            ('Private rice pilaf', 'beans rice tomatoes', '', 3, 'private'),
            ('No food match', 'toast', 'Serve beans, rice and tomatoes separately.', 2, 'shared'),
        ])
        db.executemany('INSERT INTO recipe_ingredients(recipe_id,position,name) '
                       'SELECT id,?,? FROM recipes WHERE title=?',
                       [(position, name, 'My bean bowl')
                        for position, name in enumerate(('black beans', 'rice', 'cherry tomatoes'))])
    assert upload(alice, 'cookbook.epub', small_book(chapter_text='Cook beans and rice with tomatoes.'),
                  index='1').status_code == HTTPStatus.FOUND
    book = doc_id(alice, '/resources')
    index_next_pdf(app)
    assert b'Cook beans and rice' not in ideas(alice).data
    results = ideas(alice, book).data
    assert results.index(b'My bean bowl') < results.index(b'Family casserole') < results.index(b'Cook beans and rice')
    assert results.count(b'3 of 3 ingredients matched') == 2
    assert b'Section 2' in results
    assert f'/documents/{book}/download'.encode() in results
    assert b'Private rice pilaf' not in results and b'No food match' not in results


def test_meal_ideas_recheck_book_permissions_and_pause_switch(app):
    alice = sign_in(app, 'alice', 'alice chat password')
    bob = sign_in(app, 'bob', 'bob chat password')
    assert upload(alice, 'private.epub', small_book(chapter_text='Cook beans and rice.'),
                  index='1').status_code == HTTPStatus.FOUND
    book = doc_id(alice, '/resources')
    index_next_pdf(app)
    assert ideas(bob, book).status_code == HTTPStatus.NOT_FOUND
    assert b'private.epub' not in ideas(bob).data
    app.config['DOCUMENT_INDEXING_ENABLED'] = False
    assert ideas(alice, book).status_code == HTTPStatus.NOT_FOUND
    assert b'private.epub' not in ideas(alice).data
    assert ideas(alice, ingredient_3='beans').status_code == HTTPStatus.BAD_REQUEST
