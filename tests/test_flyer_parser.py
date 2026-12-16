import json
import subprocess
import sys

import pytest


def test_text_normalizes_money_and_keeps_purchase_conditions():
    text = (
        'Cucumber\t99¢ / ea\n'
        'Tea\t2 for $5.00\tMembers only\n'
        'Cheese\t4,99 $ / 250 g\n'
        'Pork\t$3.99/lb\n'
        'Unclear\t$3.99 or $4.99\n'
        'No sale price\tSave $2\n'
    )
    result = subprocess.run(
        [sys.executable, '-m', 'homehub.flyer_parser', '--source',
         'https://example.test/flyer', '--store', 'Ottawa test',
         '--from-date', '2026-12-09', '--to-date', '2026-12-15'],
        input=text, encoding='utf-8', capture_output=True, check=True,
    )
    payload = json.loads(result.stdout)
    assert payload['store'] == 'Ottawa test'
    assert payload['valid_to'] == '2026-12-15'
    assert [
        (row['price_cents'], row['offer_quantity'], row['basis_quantity'], row['basis_unit'])
        for row in payload['offers']
    ] == [(99, 1, 1, 'each'), (500, 2, 1, 'each'), (499, 1, 250, 'g'), (399, 1, 1, 'lb')]
    assert payload['offers'][1]['qualifier'] == 'Members only'
    assert len(payload['review']) == 2


def test_html_keeps_titles_and_prices_inside_configured_rows():
    from homehub.flyer_parser import parse_html

    offers, review = parse_html(
        '<li><div class="product">Unpriced item</div></li>'
        '<li><div class="amount">$8.00</div></li>'
        '<li><div class="product">Apples <span>Selected varieties</span></div>'
        '<script>not an offer</script><div class="amount"><b>$2.99</b> / kg</div></li>'
        '<li><div class="product">Duplicate</div><div class="amount">99¢</div>'
        '<div class="amount">$3.00</div></li>',
        row_tag='li', title_class='product', price_class='amount',
    )
    assert len(offers) == 1
    assert offers[0]['title'] == 'Apples Selected varieties'
    assert offers[0]['price_cents'] == 299
    assert offers[0]['basis_unit'] == 'kg'
    assert len(review) == 3


def test_html_accepts_nested_cards_selected_by_class():
    from homehub.flyer_parser import parse_html

    offers, review = parse_html(
        '<div><div class="card"><div class="label">Pasta</div>'
        '<div class="sticker"><span>$</span><span>2.50</span><br>EA</div>'
        '<div class="terms">Limit 2</div></div></div>',
        row_tag='div', row_class='card', title_class='label',
        price_class='sticker', qualifier_class='terms',
    )
    assert review == []
    assert [(row['price_cents'], row['qualifier']) for row in offers] == [(250, 'Limit 2')]


def test_html_cli_selects_one_edition_from_a_shared_viewer():
    html = (
        '<section id="dec-10"><div><div class="card"><b class="name">Red Grapes</b>'
        '<span class="price">$2.99/kg</span></div></div></section>'
        '<section id="dec-17"><div><div class="card"><b class="name">Green Grapes</b>'
        '<span class="price">$1.99/kg</span></div></div></section>'
    )
    command = [sys.executable, '-m', 'homehub.flyer_parser', '--format', 'html', '--row-tag', 'div',
               '--row-class', 'card', '--title-class', 'name', '--price-class', 'price',
               '--source', 'https://example.test/flyer', '--store', 'Test store',
               '--from-date', '2026-12-17', '--to-date', '2026-12-24', '--edition-id', 'dec-17']
    result = subprocess.run(command, input=html, encoding='utf-8', capture_output=True, check=True)
    assert [row['title'] for row in json.loads(result.stdout)['offers']] == ['Green Grapes']


@pytest.mark.parametrize('html', [
    '<section id="wrong"></section>',
    '<section id="edition"></section><section id="edition"></section>',
    '<section id="edition"><div></div>',
    '<script><section id="edition"></section></script>',
])
def test_html_edition_scope_rejects_missing_duplicate_or_unclosed_container(html):
    from homehub.flyer_parser import parse_html

    with pytest.raises(ValueError, match='edition container'):
        parse_html(html, row_tag='li', title_class='name', price_class='price', edition_id='edition')
