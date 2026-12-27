"""One module per language, found automatically. Adding a language means adding a file here."""

import importlib
import pkgutil

from ..facts import Language


def load() -> dict[str, Language]:
    """Language name -> a fresh instance of its Language class."""
    found = {}
    for module in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        language = importlib.import_module(f"{__name__}.{module.name}").LANGUAGE()
        found[language.name] = language
    return found
