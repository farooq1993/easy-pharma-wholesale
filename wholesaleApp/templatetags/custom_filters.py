from django import template

register = template.Library()


@register.filter(name="get_item")
def get_item(dictionary, key):
    """Safely get a dictionary value using a dynamic key."""
    if not isinstance(dictionary, dict):
        return None
    return dictionary.get(key)