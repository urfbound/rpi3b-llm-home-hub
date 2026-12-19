"""Exact parsing of numeric recipe quantities."""

from fractions import Fraction
import re


VULGAR_FRACTIONS = {
    '¼': Fraction(1, 4), '½': Fraction(1, 2), '¾': Fraction(3, 4),
    '⅐': Fraction(1, 7), '⅑': Fraction(1, 9), '⅒': Fraction(1, 10),
    '⅓': Fraction(1, 3), '⅔': Fraction(2, 3), '⅕': Fraction(1, 5),
    '⅖': Fraction(2, 5), '⅗': Fraction(3, 5), '⅘': Fraction(4, 5),
    '⅙': Fraction(1, 6), '⅚': Fraction(5, 6), '⅛': Fraction(1, 8),
    '⅜': Fraction(3, 8), '⅝': Fraction(5, 8), '⅞': Fraction(7, 8),
}
QUANTITY_NUMBER = re.compile(
    r'(?P<mixed_vulgar>\d+\s*[¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞])|'
    r'(?P<mixed>\d+\s+\d+/\d+)|(?P<fraction>\d+/\d+)|'
    r'(?P<number>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)|'
    r'(?P<vulgar>[¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞])'
)


def parse_recipe_amount(quantity):
    """Return a precise numeric amount when the full field is numeric."""
    token = (quantity or '').strip()
    match = QUANTITY_NUMBER.fullmatch(token)
    if not match:
        return None
    try:
        if match.group('vulgar'):
            return VULGAR_FRACTIONS[token]
        if match.group('mixed_vulgar'):
            integer = re.match(r'\d+', token).group(0)
            fraction = token[len(integer):].strip()
            return Fraction(int(integer), 1) + VULGAR_FRACTIONS[fraction]
        if match.group('mixed'):
            integer, fraction = token.split()
            numerator, denominator = fraction.split('/')
            return Fraction(int(integer), 1) + Fraction(int(numerator), int(denominator))
        if match.group('fraction'):
            numerator, denominator = token.split('/')
            return Fraction(int(numerator), int(denominator))
        return Fraction(token.replace(',', ''))
    except (ValueError, ZeroDivisionError):
        return None
