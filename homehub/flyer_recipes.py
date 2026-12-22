"""Match visible flyer offers to recipes without changing their source text."""

from dataclasses import dataclass
from fractions import Fraction
import re

from .flyers import BASE_UNITS, is_comparable, title_words, unit_price
from .recipe_amounts import parse_recipe_amount


BRAND_LABEL = re.compile(r'\s*\(brand:[^()]+\)', re.IGNORECASE)
PREP_WORD = r'(?:(?:finely|roughly|thinly|freshly)\s+)?' \
    r'(?:chopped|diced|sliced|minced|grated|peeled|crushed|softened|melted)'
LEADING_PREP = re.compile(rf'^(?:{PREP_WORD}\s+)+', re.IGNORECASE)
TRAILING_PREP = re.compile(rf',\s*{PREP_WORD}$', re.IGNORECASE)
NUMBER = r'[0-9]+(?:[.,][0-9]+)?'
SIZE = re.compile(
    rf'\s+(?:(?P<count>[0-9]+)\s*[x×]\s*)?(?P<amount>{NUMBER})\s*'
    r'(?P<unit>kg|g|lbs?|ml|l)(?:\s+(?:bag|box|pack|bottle|tub|tray))?$',
    re.IGNORECASE,
)
COUNT = re.compile(r'\s+(?P<count>[0-9]+)\s*-?\s*(?:pack|count|ct)$', re.IGNORECASE)
AMBIGUOUS_SIZE = re.compile(
    rf'\s+{NUMBER}\s*(?:kg|g|lbs?|ml|l)?\s*(?:[-–—/]|or|to)\s*{NUMBER}\s*'
    r'(?:kg|g|lbs?|ml|l)(?:\s+(?:bag|box|pack|bottle|tub|tray))?$', re.IGNORECASE,
)
UNSIZED_PACKAGE = re.compile(r'\s+(?:bag|box|pack|bottle|tub|tray|value pack)$', re.IGNORECASE)

# Food vocabulary only. Unlabelled prefixes can suggest a match, not set a price.
PLURALS = {'potatoes': 'potato', 'tomatoes': 'tomato', 'peaches': 'peach'}
ALIASES = {('scallion',): ('green', 'onion'), ('spring', 'onion'): ('green', 'onion'),
           ('aubergine',): ('eggplant',), ('courgette',): ('zucchini',)}
BROADER = {('spaghetti',): ('pasta',), ('penne',): ('pasta',), ('linguine',): ('pasta',)}
DEFAULT_VARIETIES = {
    ('onion',): (('yellow', 'onion'),),
    ('egg',): (('large', 'egg'), ('medium', 'egg'), ('extra', 'large', 'egg'), ('small', 'egg')),
    ('mushroom',): (('white', 'mushroom'), ('whole', 'white', 'mushroom')),
}
UNITS = {
    **BASE_UNITS,
    'oz': ('mass', Fraction(45359237, 1600000)),
    'tsp': ('volume', Fraction('4.92892159375')),
    'tbsp': ('volume', Fraction('14.78676478125')),
    'cup': ('volume', Fraction('236.5882365')),
    'fl oz': ('volume', Fraction('29.5735295625')),
}
UNIT_ALIASES = {
    'ea': 'each', 'item': 'each', 'items': 'each',
    'gram': 'g', 'grams': 'g', 'kilogram': 'kg', 'kilograms': 'kg',
    'lbs': 'lb', 'pound': 'lb', 'pounds': 'lb',
    'ounce': 'oz', 'ounces': 'oz', 'fluid ounce': 'fl oz', 'fluid ounces': 'fl oz',
    'milliliter': 'ml', 'millilitre': 'ml', 'milliliters': 'ml', 'millilitres': 'ml',
    'liter': 'l', 'litre': 'l', 'liters': 'l', 'litres': 'l',
    'teaspoon': 'tsp', 'teaspoons': 'tsp', 'tablespoon': 'tbsp', 'tablespoons': 'tbsp',
    'cups': 'cup',
}


@dataclass(slots=True)
class IngredientDeal:
    name: str
    offer: object = None
    cents: Fraction | None = None
    status: str = ''
    confirmed: bool = False


def product_key(name):
    words = title_words(name)
    key = tuple(PLURALS.get(word, word[:-1] if len(word) > 3 and word.endswith('s')
                           and not word.endswith(('ss', 'us', 'is')) else word)
                for word in words)
    return ALIASES.get(key, key)


def recipe_product(name):
    product, package, _ = package_details(LEADING_PREP.sub('', TRAILING_PREP.sub('', name.strip())))
    key = product_key(product)
    # For these vegetables, the unqualified product is the raw vegetable.
    if key in {('raw', 'carrot'), ('raw', 'celery'), ('raw', 'onion')}:
        key = key[1:]
    return key, package


def package_details(title):
    """Separate product text, optional package measure, and whether it is packaged."""
    title = BRAND_LABEL.sub('', title).strip()
    prefix, separator, suffix = title.rpartition(' (')
    parenthesized = bool(separator and suffix.endswith(')'))
    text = ' ' + suffix[:-1] if parenthesized else title

    def size_match(pattern):
        return pattern.fullmatch(text) if parenthesized else pattern.search(text)

    if match := size_match(AMBIGUOUS_SIZE):
        return prefix if parenthesized else title[:match.start()], None, True
    if match := size_match(SIZE):
        product = prefix if parenthesized else title[:match.start()]
        amount_text = match['amount']
        if ',' in amount_text and len(amount_text.split(',')[1]) == 3:
            return product, None, True  # Decimal or thousands separator.
        amount = Fraction(amount_text.replace(',', '.'))
        unit = match['unit'].lower().removesuffix('s')
        dimension, factor = BASE_UNITS[unit]
        return product, (dimension, amount * factor * int(match['count'] or 1)), True
    if match := size_match(COUNT):
        product = prefix if parenthesized else title[:match.start()]
        return product, ('count', int(match['count'])), True
    if match := UNSIZED_PACKAGE.search(title):
        return title[:match.start()], None, True
    return title, None, False


def recipe_offer_index(catalog):
    """Use only the already filtered active offers visible on Flyers."""
    exact, by_word = {}, {}
    for title, rows, _ in catalog:
        product, package, packaged = package_details(title)
        for row in rows:
            key = recipe_product(row['ingredient_name'])[0] if row['ingredient_name'] else product_key(product)
            if not key:
                continue
            dimension, rate = unit_price(row)
            carton = key[-1] == 'egg'
            if row['basis_unit'] == 'each' and row['basis_quantity'] == 1 and (packaged or carton):
                dimension, rate = None, None
                if package and package[1] > 0:
                    dimension, size = package
                    rate = Fraction(row['price_cents'], size)
            exact.setdefault(key, []).append((row, dimension, rate))
            by_word.setdefault(key[-1], set()).add(key)
    return exact, by_word


def related_offer(key, exact, by_word):
    # A phrase inside another product isn't its identity (egg vs. egg nog).
    broad = BROADER.get(key, key)
    probes = DEFAULT_VARIETIES.get(key, ())
    if key != ('onion',):
        probes = (*probes, broad)
    candidates = [
        (len(candidate) - len(probe), candidate)
        for probe in probes for candidate in by_word.get(probe[-1], ())
        if candidate[-len(probe):] == probe
    ]
    best = min(candidates, default=(0, None))[1]
    return exact[best][0][0] if best else None


def ingredient_deal(ingredient, exact, by_word):
    name = ingredient['name']
    key, package = recipe_product(name)
    matches = [match for variant in (key, *DEFAULT_VARIETIES.get(key, ()))
               for match in exact.get(variant, ())]
    if not matches:
        offer = related_offer(key, exact, by_word) if key else None
        return IngredientDeal(name, offer, status='Possible match' if offer else 'No current offer')

    amount = parse_recipe_amount(ingredient['quantity'])
    unit = ' '.join(ingredient['unit'].lower().split()) or 'each'
    if unit in ('package', 'packages', 'pkg', 'pkgs', 'pack', 'packs'):
        measure = package
    else:
        measure = UNITS.get(UNIT_ALIASES.get(unit, unit))
    if not measure or measure[1] <= 0 or amount is None or amount <= 0:
        return IngredientDeal(name, matches[0][0], status='No compatible recipe quantity', confirmed=True)

    dimension, factor = measure
    eligible = [(rate, row) for row, offered_dimension, rate in matches
                if dimension == offered_dimension and is_comparable(row)]
    if eligible:
        rate, offer = min(eligible, key=lambda entry: entry[0])
        return IngredientDeal(name, offer, amount * factor * rate, confirmed=True)
    for row, offered_dimension, _ in matches:
        if dimension == offered_dimension:
            return IngredientDeal(name, row, status='Conditional or multi-buy offer', confirmed=True)
    offer, offered_dimension, _ = matches[0]
    status = 'No compatible price unit'
    if key[-1] == 'egg' and dimension == 'count' and offered_dimension is None:
        status = 'Carton count not given'
    elif dimension == 'count' and offered_dimension in ('mass', 'volume'):
        status += ': offer gives no individual item count'
    elif offered_dimension is None or (offered_dimension == 'count' and offer['basis_unit'] == 'each'):
        status += ': package weight, volume or count not given for the recipe measure'
    else:
        status += ': recipe and offer use different measures'
    return IngredientDeal(name, offer, status=status, confirmed=True)
