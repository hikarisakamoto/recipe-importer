"""Conservative filing categories derived from the finished dish's title."""

import re
from collections.abc import Mapping, Sequence


CATEGORY_PATH = "organizers/categories"
CATEGORY_LABELS = {
    "Main Dishes": ("Main Dish", "Main Course", "Main Courses"),
    "Soups & Stews": ("Soups and Stews", "Soup & Stew"),
    "Salads": ("Salad",),
    "Pasta & Noodles": ("Pasta and Noodles",),
    "Bread": ("Breads",),
    "Desserts": ("Dessert",),
    "Drinks": ("Drink", "Beverage", "Beverages"),
}
_DISH_ENDINGS = {
    "Main Dishes": r"curr(?:y|ies)|fried rice|risotto|tacos?|burritos?|pizza|meatloaf|"
                   r"braised pork belly|kakuni",
    "Soups & Stews": r"soups?|stews?|chowders?|gumbo",
    "Salads": r"salads?",
    "Pasta & Noodles": r"pastas?|spaghetti|linguine|fettuccine|penne|lasagn[ae]|mac and cheese|noodles|ramen|udon",
    "Bread": r"bread|baguettes?|focaccia|ciabatta|sourdough",
    "Desserts": r"cakes?|cheesecakes?|cookies|brownies|puddings?|ice cream|"
                r"ice cream sandwiches|tiramisu|cr[eè]me br[uû]l[eé]e",
    "Drinks": r"smoothies?|milkshakes?|lemonade|lattes?|cocktails?|mocktails?",
}
_ENDINGS = {name: re.compile(rf"\b(?:{endings})$") for name, endings in _DISH_ENDINGS.items()}
# These separators can introduce a second dish, an alternative, or an explanatory subtitle.
_AMBIGUOUS = re.compile(r"\b(?:or|for|versus|vs|two ways|three ways|inspired|flavou?red)\b|[/+&:;(),]|[–—]| - ")
_SECOND_DISH = re.compile(r"\b(?:and|with)\b")


def classify(title: str) -> str | None:
    """Return one category when the title has a clear dish head; otherwise abstain."""
    title = " ".join(title.casefold().split())
    title = re.sub(r"^\([1-9]\d*\) | \([1-9]\d*\)$", "", title).rstrip(".!?")
    if _AMBIGUOUS.search(title):
        return None
    head, _, accompaniment = title.partition(" with ")
    # A title such as "Chicken and Rice Soup" has one dish head; "Soup and Salad" has two.
    other_parts = _SECOND_DISH.split(head)[:-1] + _SECOND_DISH.split(accompaniment)
    if any(pattern.search(part.strip()) for part in other_parts for pattern in _ENDINGS.values()):
        return None
    return next((name for name, pattern in _ENDINGS.items() if pattern.search(head)), None)


def filing_category(category: str, catalog: Sequence[Mapping[str, str]]) -> dict[str, str] | None:
    """Reuse a unique equivalent category, or suggest its canonical name when absent."""
    names = {name.casefold() for name in (category, *CATEGORY_LABELS[category])}
    matches = [record for record in catalog if record["name"].strip().casefold() in names]
    if len(matches) == 1:
        return {"id": matches[0]["id"], "name": matches[0]["name"]}
    # Mealie falls back to matching the slug on a name-only write. Don't use that
    # fallback if the slug is already held by a category with a different name.
    slug = re.sub(r"[^a-z0-9]+", "-", category.casefold()).strip("-")
    if matches or any(record["slug"] == slug for record in catalog):
        return None
    return {"name": category}
