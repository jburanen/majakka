"""First-party plugins bundled with Majakka.

Each subpackage is a self-contained plugin registered via the
``majakka.plugins`` entry-point group in pyproject.toml. Bundled plugins use
only the public plugin API (``majakka.core.plugins`` + ``majakka.core.models``)
so they could be split into separate packages at any time.
"""
