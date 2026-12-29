"""Drawers: forms that slide in from the right edge, to add or edit one thing.

Part of the public plugin API, since 9.1. Pages have tables and graphs, and what is changed about
one thing, such as a zone, is in a drawer over the page. Like a panel, a drawer returns *data* and
core draws it: columns of groups with fields, and one Save for all of them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from majakka.core.plugins.fields import FieldName, FieldType, InputField, check_fields
from majakka.core.plugins.panels import Button, ButtonIcon, Id, Text, _Strict

MAX_ROWS_SENT = 500  # of one Rows, from the browser


class DrawerSpec(_Strict):
    """A drawer of a plugin. Declared in ``PluginManifest.drawers``. Open it with
    ``Button.drawer``, a link from drawer_href(), or the button that it gets on a page. Only
    operators and administrators can open it."""

    id: Id
    title: str = Field(min_length=1, max_length=80)  # "Zone", or "Add a zone"
    # How many columns its groups are in at first, which is how wide it is. Users can drag its edge.
    columns: int = Field(default=1, ge=1, le=3)
    # Every action that a button in it may trigger, from PluginManifest.actions.
    actions: list[Id] = Field(default_factory=list)
    admin_only: bool = False  # as PanelSpec.admin_only
    # The text of a button for it in the title bar of a page, such as "Add Zone": of the main page,
    # or of ``page``, one of PluginManifest.pages. drawer_view() then gets what follows "?" in the
    # address of the page, and the values that its panels share (PanelSpec.shares).
    button: str = Field(default="", max_length=40)
    # With "add", the button is in the theme colour with its text. Another icon is shown alone.
    icon: ButtonIcon = "add"
    page: Id | None = None
    # Since plugin API 9.4: the settings that the plugin has for one host. They are in the Host
    # details drawer, below the panels with PanelSpec.per_host, and not in a drawer of their own.
    # drawer_view() gets the id of the host as ``view["host"]``. Only ``columns`` and ``save`` of
    # its contents are used. A plugin has one of these at most.
    host_settings: bool = False

    @model_validator(mode="after")
    def _button_for_page(self) -> DrawerSpec:
        if self.page and not self.button:
            raise ValueError("page says where the button of a drawer is: give it one")
        if self.host_settings and self.button:
            raise ValueError("host_settings are in the Host details drawer: they have no button")
        return self


class Switch(_Strict):
    """Buttons that choose which parts of the drawer are shown: those with this ``shown_for``, and
    the ones without any. What is not shown is kept and sent too, so one Save is about all of it.
    For something that has several of the same, such as the services of a project. One a drawer."""

    type: Literal["switch"] = "switch"
    label: str
    choices: dict[str, str] = Field(min_length=1)  # value -> label
    default: str = ""  # which is chosen at first; empty: the first one

    @model_validator(mode="after")
    def _known(self) -> Switch:
        if self.default and self.default not in self.choices:
            raise ValueError("the default of a switch is one of its choices")
        return self


class Fields(_Strict):
    type: Literal["fields"] = "fields"
    fields: list[InputField] = Field(min_length=1)
    shown_for: str = ""  # a choice of the Switch


class Rows(_Strict):
    """Rows that users add, change and remove, such as ports. Its action gets all of them, as text
    under ``name``: read it with rows_of()."""

    type: Literal["rows"] = "rows"
    name: FieldName
    # What is in a row, one or more: TEXT fields, or SECRET ones, whose values are hidden while
    # typing. Their label is for screen readers.
    columns: list[InputField] = Field(min_length=1, max_length=4)
    # None: a value that is not shown, such as a password. It comes back as None if the user leaves
    # it as it is.
    rows: list[list[str | None]] = Field(default_factory=list)
    add: str = "Add"  # the text of the button, such as "Add port"
    shown_for: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> Rows:
        if any(
            f.type not in (FieldType.TEXT, FieldType.SECRET) or f.lines > 1 or f.when
            for f in self.columns
        ):
            raise ValueError("rows have text fields of one line, without 'when'")
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("every row needs a value for each column")
        secret = [f.is_secret for f in self.columns]
        if any(v and s for row in self.rows for v, s in zip(row, secret, strict=True)):
            raise ValueError("a secret is never shown: use None")
        return self


DrawerPart = Text | Switch | Fields | Rows


class DrawerGroup(_Strict):
    """A titled box with settings that belong together."""

    title: str = Field(min_length=1, max_length=80)
    hint: str = Field(default="", max_length=500)
    collapsible: bool = False  # as Group.collapsible
    open: bool = False
    parts: list[Annotated[DrawerPart, Field(discriminator="type")]]


class DrawerContent(_Strict):
    # The groups of each column. In a narrower drawer, a column goes below the one before.
    columns: list[list[DrawerGroup]] = Field(min_length=1, max_length=3)
    # What it is about, after the title and in the theme colour, such as the name of the zone.
    name: str = Field(default="", max_length=300)
    subtitle: str = Field(default="", max_length=300)
    # Sends every field of the drawer. None if there is nothing to save. panel_action() has more
    # about what a button sends.
    save: Button | None = None
    # More buttons that send them, such as "Save and recreate".
    more: list[Button] = Field(default_factory=list, max_length=2)
    # At the right end, such as "Delete zone". Sends its own params only.
    delete: Button | None = None

    # With DrawerSpec.host_settings: the user has to confirm what is shown, such as what the plugin
    # found by itself. Save then sends it also if nothing was changed, if its group is open.
    confirm: bool = False

    @property
    def parts(self) -> list[DrawerPart]:
        return [p for column in self.columns for g in column for p in g.parts]

    def buttons(self) -> list[Button]:
        return [b for b in (self.save, *self.more, self.delete) if b]

    @model_validator(mode="after")
    def _consistent(self) -> DrawerContent:
        fields = [f for p in self.parts if isinstance(p, Fields) for f in p.fields]
        check_fields(fields, files=True)
        if any(f.is_secret and f.type is not FieldType.SECRET for f in fields):
            raise ValueError("a drawer cannot ask for secrets, except one-line ones")
        rows = [p.name for p in self.parts if isinstance(p, Rows)]
        names = [f.name for f in fields] + rows
        if len(set(names)) != len(names):
            raise ValueError("rows and fields need names of their own")
        if any(set(names) & b.params.keys() for b in (self.save, *self.more) if b):
            raise ValueError("a field and a parameter have the same name")
        if any(b.drawer or b.reboot for b in self.buttons()):
            raise ValueError("the buttons of a drawer do something, and open no other drawer")
        switches = [p for p in self.parts if isinstance(p, Switch)]
        if len(switches) > 1:
            raise ValueError("a drawer has one switch")
        choices = switches[0].choices if switches else {}
        shown_for = {p.shown_for for p in self.parts if isinstance(p, Fields | Rows)}
        if shown_for - {""} - choices.keys():
            raise ValueError("shown_for needs a choice of the switch")
        return self


def drawer_href(
    plugin_id: str, drawer: str, view: Mapping[str, str] | None = None, page: str = ""
) -> str:
    """The address of a drawer, for Cell.href: over the page where the link is, or else over the
    main page of the plugin or ``page``, such as "/plugins/apt/pages/install?id=1"."""
    path = f"/drawers/{plugin_id}/{drawer}" + (f"?{urlencode(view)}" if view else "")
    return _over(page or f"/plugins/{plugin_id}", path)


def reboot_href(plugin_id: str, host_id: str, page: str = "") -> str:
    """The same for core's drawer to reboot a host that the plugin uses, with what else that stops
    (since plugin API 9.3). ``Button.reboot`` is a button for it."""
    path = f"/hosts/{quote(host_id, safe='')}/reboot?{urlencode({'plugin': plugin_id})}"
    return _over(page or f"/plugins/{plugin_id}", path)


def host_href(plugin_id: str, host_id: str) -> str:
    """The address of core's drawer with the details of a host that the plugin uses, for Cell.href
    (since plugin API 9.4). It opens over the page where the link is, with the groups of this
    plugin open: its panels with PanelSpec.per_host, and its DrawerSpec.host_settings."""
    return f"/hosts/{quote(host_id, safe='')}/details?{urlencode({'plugin': plugin_id})}"


def _over(page: str, drawer: str) -> str:
    return f"{page}{'&' if '?' in page else '?'}{urlencode({'drawer': drawer})}"


_sent = TypeAdapter(Annotated[list[list[str | None]], Field(max_length=MAX_ROWS_SENT)])


def rows_of(params: Mapping[str, str], rows: Rows) -> list[list[str | None]]:
    """What the user entered in these rows, without spaces around it. Rows that are empty are left
    out. Raises ValueError with a message for the user. The values still have to be checked."""
    try:
        found = _sent.validate_json(params.get(rows.name) or "[]")
    except ValidationError as exc:
        raise ValueError("The rows could not be read. Reload the page.") from exc
    out = []
    for row in found:
        if len(row) != len(rows.columns):
            raise ValueError("The rows could not be read. Reload the page.")
        values = [v if v is None else v.strip() for v in row]
        for value, column in zip(values, rows.columns, strict=True):
            if value and len(value) > column.max_length:
                raise ValueError(f"{column.label}: use up to {column.max_length} characters.")
        if any(values):
            out.append(values)
    return out
