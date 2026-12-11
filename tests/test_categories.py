import pytest

from importer.categories import classify, filing_category


@pytest.mark.parametrize(("title", "category"), [
    ("Chicken and Rice Soup", "Soups & Stews"),
    ("Beef Stew (2)", "Soups & Stews"),
    ("(1) Tomato Chowder", "Soups & Stews"),
    ("Kakuni", "Main Dishes"),
    ("Spinach Lasagna", "Pasta & Noodles"),
    ("Mac and Cheese", "Pasta & Noodles"),
    ("Pasta with Tomato Sauce", "Pasta & Noodles"),
    ("Pasta Salad", "Salads"),
    ("Sourdough Bread", "Bread"),
    ("Coffee Cake", "Desserts"),
    ("Ice Cream Sandwiches", "Desserts"),
    ("Strawberry Smoothie", "Drinks"),
    ("Garlic", None),
    ("Pizza Dough", None),
    ("Homemade Pasta Sauce", None),
    ("Marinade for Chicken Tacos", None),
    ("Salad Dressing", None),
    ("Cheesecake-Flavored Smoothie", None),
    ("Soup and Salad", None),
    ("Tomato Soup with Garlic Bread", None),
    ("Tomato Soup with Bread and Butter", None),
    ("Chicken with Noodles", None),
    ("Pasta / Salad", None),
    ("Pasta - Salad", None),
    ("Tomato Soup or Chicken Soup", None),
    ("My Weeknight Favorite", None),
])
def test_classify_conservatively(title, category):
    assert classify(title) == category


def test_filing_reuses_only_an_unambiguous_equivalent():
    alias = {"id": "1", "name": "  MAIN course ", "slug": "main-course"}
    canonical = {"id": "2", "name": "Main Dishes", "slug": "main-dishes"}
    different = {"id": "3", "name": "A different organizer", "slug": "main-dishes"}
    assert filing_category("Main Dishes", [alias]) == {"id": "1", "name": alias["name"]}
    assert filing_category("Main Dishes", [alias, canonical]) is None
    assert filing_category("Main Dishes", [different]) is None
    assert filing_category("Main Dishes", []) == {"name": "Main Dishes"}
