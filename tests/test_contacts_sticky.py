import sqlite3
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from homehub.app import PH, create_app, initialize_database


@pytest.fixture
def app(tmp_path):
    app = create_app({
        'TESTING': True, 'SECRET_KEY': 'contacts-sticky-test-secret',
        'DATABASE': str(tmp_path / 'contacts-sticky.sqlite3'),
    })
    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        db.executemany(
            'INSERT INTO users(username,display_name,password_hash,role) VALUES(?,?,?,?)',
            [('alex', 'Alex', PH.hash('alex contacts password'), 'admin'),
             ('bob', 'Bob', PH.hash('bob contacts password'), 'user'),
             ('carol', 'Carol', PH.hash('carol contacts password'), 'user')],
        )
        db.commit()
    return app


def sign_in(app, username):
    client = app.test_client()
    client.get('/login')
    with client.session_transaction() as session:
        csrf = session['csrf_token']
    response = client.post('/login', data={
        'username': username, 'password': f'{username} contacts password',
        '_csrf': csrf,
    })
    assert response.status_code == HTTPStatus.FOUND
    return client


def csrf(client):
    with client.session_transaction() as session:
        return session['csrf_token']


def test_contacts_have_a_dedicated_signed_in_tab(app):
    assert app.test_client().get('/contacts').status_code == HTTPStatus.FOUND
    alex = sign_in(app, 'alex')
    home = alex.get('/').data
    assert b'href="/contacts"' in home
    assert b'id="contact-form"' not in home
    page = alex.get('/contacts')
    assert page.status_code == HTTPStatus.OK
    assert b'href="/contacts" aria-current="page">Contacts</a>' in page.data
    assert b'<h1>Contacts</h1>' in page.data


def test_contacts_are_owner_managed_and_shared_contacts_are_read_only(app):
    alex = sign_in(app, 'alex')
    created = alex.post('/contacts', data={
        '_csrf': csrf(alex), 'name': 'Grandma', 'phone': '555-0100',
        'email': 'grandma@example.test', 'organization': 'Family',
        'home_address': '12 Maple Street', 'visibility': 'shared',
    })
    assert created.status_code == HTTPStatus.FOUND
    assert created.location == '/contacts#contacts'

    bob = sign_in(app, 'bob')
    page = bob.get('/contacts')
    assert b'Grandma' in page.data
    assert b'12 Maple Street' in page.data
    assert bob.post('/contacts/1/delete', data={'_csrf': csrf(bob)}).status_code == HTTPStatus.FORBIDDEN

    own_private = bob.post('/contacts', data={
        '_csrf': csrf(bob), 'name': 'Private contact', 'visibility': 'private',
    })
    assert own_private.status_code == HTTPStatus.FOUND
    assert b'Private contact' in bob.get('/contacts').data
    assert b'Private contact' not in alex.get('/contacts').data


def test_contact_delete_requires_a_deliberate_confirmation_step_in_ui(app):
    alex = sign_in(app, 'alex')
    alex.post('/contacts', data={
        '_csrf': csrf(alex), 'name': 'Grandma', 'visibility': 'shared',
    })
    page = alex.get('/contacts').data
    assert b'type="button" aria-haspopup="dialog" aria-controls="delete-contact-1"' in page
    dialog = page.split(b'<dialog id="delete-contact-1"', 1)[1].split(b'</dialog>', 1)[0]
    assert b'Delete Grandma?' in dialog
    assert b'action="/contacts/1/delete"' in dialog
    assert b'Cancel' in dialog
    assert b'name="_csrf"' in dialog


def test_sticky_recipients_are_individual_named_checkboxes(app):
    alex = sign_in(app, 'alex')
    page = alex.get('/sticky-notes').data
    assert b'<legend>Choose people</legend>' in page
    assert b'type="checkbox" name="recipient_ids" value="2"' in page
    assert b'type="checkbox" name="recipient_ids" value="3"' in page


def test_contact_owner_can_edit_contact_and_visibility(app):
    alex = sign_in(app, 'alex')
    alex.post('/contacts', data={
        '_csrf': csrf(alex), 'name': 'Old name', 'visibility': 'private',
    })
    updated = alex.post('/contacts/1', data={
        '_csrf': csrf(alex), 'name': 'New name', 'home_address': '8 Cedar Lane',
        'visibility': 'shared',
    })
    assert updated.status_code == HTTPStatus.FOUND
    assert updated.location == '/contacts#contacts'
    page = sign_in(app, 'bob').get('/contacts').data
    assert b'New name' in page
    assert b'8 Cedar Lane' in page


def test_contact_duplicate_confirmation_uses_a_styled_dialog(app):
    alex = sign_in(app, 'alex')
    page = alex.get('/contacts').data
    assert b'id="duplicate-contact-dialog"' in page
    assert b'window.confirm' not in page


def test_contact_limit_and_input_validation_are_enforced(app):
    alex = sign_in(app, 'alex')
    bad = alex.post('/contacts', data={
        '_csrf': csrf(alex), 'name': 'x' * 129, 'visibility': 'private',
    })
    assert bad.status_code == HTTPStatus.BAD_REQUEST

    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        db.executemany(
            'INSERT INTO contacts(owner_user_id,name,visibility) VALUES(1,?,?)',
            [(f'Contact {number}', 'private') for number in range(128)],
        )
        db.commit()
    full = alex.post('/contacts', data={
        '_csrf': csrf(alex), 'name': 'One too many', 'visibility': 'private',
    })
    assert full.status_code == HTTPStatus.CONFLICT


def test_sticky_notes_are_recipient_private_and_author_deletable(app):
    alex = sign_in(app, 'alex')
    created = alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Welcome home', 'color': 'yellow',
        'recipient_ids': '2', 'expires_in_days': '7',
    })
    assert created.status_code == HTTPStatus.FOUND
    note_url = '/sticky-notes/1/delete'

    bob = sign_in(app, 'bob')
    assert b'Welcome home' in bob.get('/sticky-notes').data
    assert bob.post(note_url, data={'_csrf': csrf(bob)}).status_code == HTTPStatus.FORBIDDEN
    carol = sign_in(app, 'carol')
    assert b'Welcome home' not in carol.get('/sticky-notes').data
    assert b'Welcome home' in alex.get('/sticky-notes').data

    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        note = get_db().execute(
            'SELECT expires_at FROM sticky_notes WHERE id=1'
        ).fetchone()
        assert note['expires_at'] is not None
        assert datetime.fromisoformat(note['expires_at']).tzinfo == timezone.utc

def test_sticky_note_without_recipients_defaults_to_author_only(app):
    alex = sign_in(app, 'alex')
    created = alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Just for me', 'color': 'blue',
    })
    assert created.status_code == HTTPStatus.FOUND
    assert b'Just for me' in alex.get('/sticky-notes').data
    assert b'Just for me' not in sign_in(app, 'bob').get('/sticky-notes').data

def test_sticky_note_sharing_rejects_inactive_or_unknown_recipients(app):
    alex = sign_in(app, 'alex')
    response = alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Not authorized recipient', 'color': 'blue',
        'recipient_ids': '999',
    })
    assert response.status_code == HTTPStatus.BAD_REQUEST

def test_sticky_notes_offer_owner_edit_copy_and_delete_confirmation(app):
    alex = sign_in(app, 'alex')
    alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Editable note', 'color': 'blue',
        'everyone': '1',
    })
    page = alex.get('/sticky-notes')
    assert b'Edit sticky note' in page.data
    assert b'Copy to clipboard' in page.data
    assert b'id="sticky-delete-dialog"' in page.data
    assert b'confirm(' not in page.data
    assert b'.sticky-card footer{color:#30302b}' in page.data

def test_only_sticky_note_owner_can_edit(app):
    alex = sign_in(app, 'alex')
    alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Original', 'color': 'blue', 'everyone': '1',
    })
    bob = sign_in(app, 'bob')
    denied = bob.post('/sticky-notes/1/edit', data={
        '_csrf': csrf(bob), 'text': 'Changed', 'color': 'pink',
    })
    assert denied.status_code == HTTPStatus.FORBIDDEN
    saved = alex.post('/sticky-notes/1/edit', data={
        '_csrf': csrf(alex), 'text': 'Changed', 'color': 'pink',
    })
    assert saved.status_code == HTTPStatus.FOUND
    assert b'Changed' in alex.get('/sticky-notes').data


def test_sticky_note_validation_rejects_bad_length_color_and_expiry(app):
    alex = sign_in(app, 'alex')
    for values in (
        {'text': 'x' * 129, 'color': 'yellow', 'expires_in_days': ''},
        {'text': 'hello', 'color': 'ultraviolet', 'expires_in_days': ''},
        {'text': 'hello', 'color': 'yellow', 'expires_in_days': '366'},
    ):
        response = alex.post('/sticky-notes', data={'_csrf': csrf(alex), **values})
        assert response.status_code == HTTPStatus.BAD_REQUEST


def test_expired_notes_do_not_consume_active_note_limit(app):
    alex = sign_in(app, 'alex')
    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        db.execute(
            "INSERT INTO sticky_notes(author_user_id,text,color,everyone,created_at,expires_at) "
            "VALUES(1,'Expired','yellow',1,'2020-01-01T00:00:00+00:00','2020-01-02T00:00:00+00:00')"
        )
        db.executemany(
            "INSERT INTO sticky_notes(author_user_id,text,color,everyone,created_at) "
            "VALUES(1,?,'yellow',1,'2020-01-01T00:00:00+00:00')",
            [(f'Active {number}',) for number in range(63)],
        )
        db.commit()
    response = alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'New note', 'color': 'yellow', 'everyone': '1',
    })
    assert response.status_code == HTTPStatus.FOUND


def test_sticky_note_limit_counts_only_active_notes(app):
    alex = sign_in(app, 'alex')
    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        db.executemany(
            "INSERT INTO sticky_notes(author_user_id,text,color,everyone,created_at) "
            "VALUES(1,?,'yellow',1,'2020-01-01T00:00:00+00:00')",
            [(f'Active {number}',) for number in range(64)],
        )
        db.commit()
    response = alex.post('/sticky-notes', data={
        '_csrf': csrf(alex), 'text': 'Too many', 'color': 'yellow', 'everyone': '1',
    })
    assert response.status_code == HTTPStatus.CONFLICT


def post_note(client, text, parent=None, **options):
    url = '/sticky-notes' if parent is None else f'/sticky-notes/{parent}/reply'
    return client.post(url, data={
        '_csrf': csrf(client), 'text': text, 'color': 'yellow', **options,
    })


def test_reply_inherits_audience_and_stale_reply_appends(app):
    alex, bob, carol = (sign_in(app, user) for user in ('alex', 'bob', 'carol'))
    assert post_note(alex, 'Original note', recipient_ids='2').status_code == HTTPStatus.FOUND
    assert post_note(carol, 'Not allowed', 1).status_code == HTTPStatus.NOT_FOUND
    assert bob.post('/sticky-notes/1/reply', data={'text': 'No CSRF'}).status_code == HTTPStatus.BAD_REQUEST
    assert post_note(bob, 'First reply', 1, everyone='1', recipient_ids='3').status_code == HTTPStatus.FOUND
    response = post_note(alex, 'Second reply', 1)
    assert response.status_code == HTTPStatus.FOUND
    original = bob.get('/sticky-notes').data
    assert b'Original note' in original and b'First reply' not in original
    assert b'Next note' in original and b'1 of 3' in original
    assert b'class="sticky-card sticky-yellow sticky-stack-newer"' in original
    middle = bob.get('/sticky-notes?note=2').data
    assert b'First reply' in middle and b'2 of 3' in middle
    assert b'Previous note' in middle and b'Next note' in middle
    assert b'class="sticky-card sticky-yellow sticky-stack-older sticky-stack-newer"' in middle
    last = bob.get(response.location).data
    assert b'Second reply' in last and b'3 of 3' in last
    assert b'class="sticky-card sticky-yellow sticky-stack-older"' in last
    assert b'First reply' not in carol.get('/sticky-notes?note=2').data
    assert b'Second reply' not in carol.get('/sticky-notes?note=3').data


def test_deleting_note_removes_only_that_note_and_later_replies(app):
    alex, bob, carol = (sign_in(app, user) for user in ('alex', 'bob', 'carol'))
    assert post_note(alex, 'Original note', everyone='1').status_code == HTTPStatus.FOUND
    assert post_note(bob, 'Middle note', 1).status_code == HTTPStatus.FOUND
    assert post_note(carol, 'Last note', 2).status_code == HTTPStatus.FOUND
    assert carol.post('/sticky-notes/2/delete', data={'_csrf': csrf(carol)}).status_code == HTTPStatus.FORBIDDEN
    assert bob.post('/sticky-notes/2/delete', data={'_csrf': csrf(bob)}).status_code == HTTPStatus.FOUND
    assert b'Original note' in carol.get('/sticky-notes?note=3').data
    assert b'Last note' not in carol.get('/sticky-notes?note=3').data
    assert b'0 / 64' in bob.get('/sticky-notes').data
    assert b'0 / 64' in carol.get('/sticky-notes').data
    response = post_note(bob, 'Replacement reply', 1)
    assert response.status_code == HTTPStatus.FOUND
    assert post_note(carol, 'Another last note', 1).status_code == HTTPStatus.FOUND
    replacement_id = parse_qs(urlsplit(response.location).query)['note'][0]
    assert alex.post(f'/sticky-notes/{replacement_id}/delete',
                     data={'_csrf': csrf(alex)}).status_code == HTTPStatus.FOUND
    assert b'0 / 64' in carol.get('/sticky-notes').data


def test_reply_expiry_cannot_outlast_tail_and_expiry_keeps_earlier_notes(app):
    alex, bob = (sign_in(app, user) for user in ('alex', 'bob'))
    assert post_note(alex, 'Original note', expires_in_days='10', everyone='1').status_code == HTTPStatus.FOUND
    assert post_note(bob, 'Too late', 1, expires_in_days='11').status_code == HTTPStatus.BAD_REQUEST
    assert post_note(bob, 'Shorter reply', 1, expires_in_days='2').status_code == HTTPStatus.FOUND
    assert post_note(alex, 'Too late from stale form', 1, expires_in_days='3').status_code == HTTPStatus.BAD_REQUEST
    assert post_note(alex, 'Inherited expiry', 1).status_code == HTTPStatus.FOUND
    with sqlite3.connect(app.config['DATABASE']) as db:
        first, second = db.execute('SELECT expires_at FROM sticky_notes WHERE id IN (2,3) ORDER BY id')
        assert first == second and first[0] is not None
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        db.execute('UPDATE sticky_notes SET expires_at=? WHERE id=2', (past,))
    assert b'Original note' in alex.get('/sticky-notes?note=3').data
    assert b'Inherited expiry' not in alex.get('/sticky-notes?note=3').data
    assert b'0 / 64' in bob.get('/sticky-notes').data
    assert b'1 / 64' in alex.get('/sticky-notes').data
    assert post_note(bob, 'Fresh reply', 1).status_code == HTTPStatus.FOUND


def test_reply_limit_and_author_quota(app):
    alex = sign_in(app, 'alex')
    assert post_note(alex, 'Original').status_code == HTTPStatus.FOUND
    for index in range(32):
        assert post_note(alex, f'Reply {index}', 1).status_code == HTTPStatus.FOUND
    assert post_note(alex, 'Too deep', 1).status_code == HTTPStatus.CONFLICT
    assert b'33 / 64' in alex.get('/sticky-notes').data
    for index in range(31):
        assert post_note(alex, f'Other note {index}').status_code == HTTPStatus.FOUND
    assert post_note(alex, 'Over quota', 34).status_code == HTTPStatus.CONFLICT


def test_upgraded_sticky_note_keeps_its_audience_and_can_receive_replies(app):
    alex, bob, carol = (sign_in(app, user) for user in ('alex', 'bob', 'carol'))
    assert post_note(alex, 'Original legacy note', recipient_ids='2').status_code == HTTPStatus.FOUND
    path = Path(app.config['DATABASE'])
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(sticky_notes)')}
        if 'parent_note_id' in columns:
            db.execute('DROP INDEX sticky_notes_one_reply')
            db.execute('ALTER TABLE sticky_notes DROP COLUMN parent_note_id')
        db.execute('PRAGMA user_version=33')
    initialize_database(path)
    assert b'Original legacy note' in bob.get('/sticky-notes').data
    assert b'Original legacy note' not in carol.get('/sticky-notes').data
    assert post_note(bob, 'New reply to legacy note', 1).status_code == HTTPStatus.FOUND
