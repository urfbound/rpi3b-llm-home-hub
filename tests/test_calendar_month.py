from http import HTTPStatus
import sqlite3
from datetime import date

import pytest

from homehub.app import PH, create_app


@pytest.fixture
def client(tmp_path):
    app = create_app({
        'TESTING': True, 'SECRET_KEY': 'calendar-month-test-secret',
        'DATABASE': str(tmp_path / 'calendar.sqlite3'),
    })
    with app.app_context():
        from flask import g
        from homehub.app import get_db
        g.app_db_path = app.config['DATABASE']
        db = get_db()
        db.execute("INSERT INTO users(username,password_hash,role) VALUES(?,?,?)",
                   ('alex', PH.hash('alex calendar password'), 'admin'))
        db.commit()
    client = app.test_client()
    client.get('/login')
    with client.session_transaction() as session:
        csrf = session['csrf_token']
    client.post('/login', data={
        'username': 'alex', 'password': 'alex calendar password', '_csrf': csrf,
    })
    return client


def add_event(client, title, event_date):
    with sqlite3.connect(client.application.config['DATABASE']) as db:
        db.execute('INSERT INTO events(title,event_date,created_by) VALUES(?,?,1)',
                   (title, event_date))


def test_calendar_shows_selected_month_grid_and_only_its_events(client):
    add_event(client, 'Autumn dinner', '2026-10-09')
    add_event(client, 'November plans', '2026-11-02')

    response = client.get('/?month=10&year=2026')

    assert response.status_code == HTTPStatus.OK
    assert b'October 2026' in response.data
    assert b'Autumn dinner' in response.data
    assert b'November plans' not in response.data
    assert b'calendar-month-grid' in response.data
    assert b'Sunday' in response.data and b'Saturday' in response.data


def test_calendar_controls_navigate_month_jump_year_and_return_to_today(client):
    response = client.get('/?month=10&year=2026')
    body = response.data
    today = date.today()

    assert b'aria-label="Previous month"' in body
    assert b'aria-label="Next month"' in body
    assert b'name="month"' in body
    assert b'name="year"' in body
    assert b'Today' in body
    assert f'value="{today.year}" selected'.encode() in client.get(
        f'/?month={today.month}&year={today.year}'
    ).data


def test_calendar_day_selection_sets_event_date_and_keeps_month_heading(client):
    home = client.get('/?month=10&year=2026').data
    assert b'<h2>October 2026</h2>' in home
    assert b'href="/calendar?year=2026&amp;month=10&amp;day=9#calendar-agenda"' in home

    calendar = client.get('/calendar?year=2026&month=10&day=9').data
    assert b'aria-current="date"' in calendar
    assert '<title>October 9, 2026 · Home Hub</title>'.encode() in calendar
    breadcrumb = calendar.split(b'aria-label="Breadcrumb"', 1)[1].split(b'</nav>', 1)[0]
    assert b'Calendar</a>' in breadcrumb
    assert b'October 9, 2026' in breadcrumb
    assert b'href="/events/new?date=2026-10-09">New event' in calendar
    event = client.get('/events/new?date=2026-10-09').data
    assert b'name="event_date" value="2026-10-09"' in event
    assert b'href="/calendar?year=2026&amp;month=10">Calendar</a>' in event
    assert b'day=9#calendar-agenda">October 9, 2026</a>' in event
    assert b'day=9#calendar-agenda">Cancel</a>' in event


def test_calendar_agenda_lists_month_or_selected_day_without_exposing_private_details(client):
    add_event(client, 'Morning walk', '2026-10-09')
    add_event(client, 'Household dinner', '2026-10-10')
    with sqlite3.connect(client.application.config['DATABASE']) as db:
        db.execute("INSERT INTO users(username,password_hash,role) VALUES('bob',?,'user')",
                   (PH.hash('bob calendar password'),))
        db.execute("UPDATE users SET role='user' WHERE id=1")
        db.execute("INSERT INTO events(title,event_date,created_by,visibility) VALUES"
                   "('Private appointment','2026-10-09',2,'private')")
    url = '/calendar?year=2026&month=10'
    month = client.get(url).data
    assert b'>Th</span>' in month
    agenda = month.split(b'id="calendar-month-agenda"', 1)[1].split(b'</section>', 1)[0]
    assert b'href="#calendar-month-agenda">Jump to month agenda</a>' in month
    assert b'Morning walk' in agenda and b'Household dinner' in agenda
    selected = client.get(url + '&day=9').data
    assert b'href="#calendar-agenda">Jump to day agenda</a>' in selected
    agenda = selected.split(b'id="calendar-agenda"', 1)[1].split(b'</section>', 1)[0]
    assert b'Morning walk' in agenda and b'Household dinner' not in agenda
    assert b'Busy' in agenda and b'Private appointment' not in selected


def test_calendar_day_card_defaults_to_household_today_even_in_another_month(client, monkeypatch):
    monkeypatch.setattr('homehub.app.household_today', lambda: date(2026, 10, 9))
    add_event(client, 'Today only', '2026-10-09')
    add_event(client, 'Saturday plans', '2026-10-10')
    add_event(client, 'November plans', '2026-11-02')

    for url in ('/calendar', '/calendar?year=2026&month=11'):
        page = client.get(url).data
        card = page.split(b'id="calendar-agenda"', 1)[1].split(b'</section>', 1)[0]
        assert b'October 9, 2026' in card
        assert b'Today only' in card
        assert b'Saturday plans' not in card and b'November plans' not in card
        assert b'href="/events/new?date=2026-10-09"' in card
        assert b'<table' not in card

    selected = client.get('/calendar?year=2026&month=10&day=10').data
    card = selected.split(b'id="calendar-agenda"', 1)[1].split(b'</section>', 1)[0]
    assert b'Saturday plans' in card and b'Today only' not in card
    assert b'/events/new?date=2026-10-10' in card


@pytest.mark.parametrize('day', ['0', '32', 'abc'])
def test_calendar_rejects_invalid_selected_day(client, day):
    assert client.get(f'/calendar?year=2026&month=10&day={day}').status_code == HTTPStatus.BAD_REQUEST


def test_new_event_rejects_invalid_prefilled_date(client):
    assert client.get('/events/new?date=2026-02-30').status_code == HTTPStatus.BAD_REQUEST


def test_calendar_year_range_respects_retention_setting_and_disables_boundary_navigation(client):
    with sqlite3.connect(client.application.config['DATABASE']) as db:
        db.execute("INSERT INTO app_settings(key,value) VALUES('calendar_retention_years','0')")
    previous_year = date.today().year - 1

    assert client.get(f'/?month=1&year={previous_year}').status_code == HTTPStatus.BAD_REQUEST
    response = client.get(f'/?month=1&year={date.today().year}')
    assert response.status_code == HTTPStatus.OK
    assert b'No earlier retained month' in response.data


@pytest.mark.parametrize(('query', 'expected'), [
    ('month=0&year=2026', HTTPStatus.BAD_REQUEST),
    ('month=13&year=2026', HTTPStatus.BAD_REQUEST),
    ('month=abc&year=2026', HTTPStatus.BAD_REQUEST),
    ('month=10&year=1899', HTTPStatus.BAD_REQUEST),
])
def test_calendar_rejects_invalid_month_or_year(client, query, expected):
    assert client.get(f'/?{query}').status_code == expected
