from typing import NamedTuple

from django.utils.translation import gettext_lazy as _


class Theme(NamedTuple):
    """Display name and Home layout for a selectable theme."""

    name: str
    layout: str


THEMES = {
    "folio": Theme(_("Folio"), "folio"),
    "matte-black": Theme(_("Matte Black"), "spotlight"),
    "contact-sheet": Theme(_("Contact Sheet"), "gallery"),
    "classic": Theme(_("Classic"), "classic"),
}


def theme_choices():
    """Keep settings and model validation in sync as themes are added."""
    return [(key, theme.name) for key, theme in THEMES.items()]


def get_theme(user):
    """Use Classic for anonymous visitors or a retired theme."""
    return THEMES.get(getattr(user, "theme", None), THEMES["classic"])
