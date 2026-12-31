"""Dashboard panels: what a plugin declares, and the content it returns.

Part of the public plugin API. A panel returns *data* (text, tables, charts, ...)
and core draws it. Panels so follow the user's theme, and text that came from a
host can never inject markup. A new content type is a core change: add a block
here and a branch in ``web/templates/_panel_content.html``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from majakka.core.links import icon_tag, web_address
from majakka.core.models import HealthStatus
from majakka.core.plugins.fields import FieldType, InputField, check_fields

GRID_COLUMNS = 12
MAX_ROWS = 20
# Sizes are in sixths of a column or row, so halves and thirds both fit. Users resize in thirds.
GRID_STEPS = 6


def on_grid(size: float) -> float:
    """A size in sixths. Raises ValueError for one between them."""
    steps = round(size * GRID_STEPS)
    if abs(size * GRID_STEPS - steps) > 1e-3:  # also "2.33333", as pages write it
        raise ValueError("a size goes in steps of a sixth, such as 2, 2.5 or 2.3333")
    return steps / GRID_STEPS


GridSize = Annotated[float, AfterValidator(on_grid)]
MAX_SELECTED = 5000  # rows of a table
MAX_POINTS = 1000  # of a graph
MAX_SERIES = 8  # the chart palette has eight colours that stay distinguishable


def _safe_href(value: str) -> str:
    local = value.startswith("/") and not value.startswith(("//", "/\\"))
    if not local and not value.startswith(("https://", "http://")):
        raise ValueError("links must start with /, https:// or http://")
    return value


Id = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Href = Annotated[str, AfterValidator(_safe_href)]


class _Strict(BaseModel):
    """Reject misspelled fields, so plugin authors see mistakes."""

    model_config = ConfigDict(extra="forbid")


# What a panel mostly shows, for its icon where users choose panels (since plugin API 7.19).
PanelKind = Literal["ring", "chart", "table", "glance", "form", "text", "diagram", "diff", "links"]


class PanelSpec(_Strict):
    """A dashboard panel a plugin offers. Declared in ``PluginManifest.panels``."""

    id: Id
    title: str
    description: str = ""  # shown in the "Add a panel" list
    # The panel is never drawn narrower than this many pixels (or the whole
    # dashboard, when the window itself is narrower).
    min_width: int = Field(default=240, ge=120, le=1200)
    # Size when first added: columns out of 12, and rows of about 5 rem. Halves and thirds work too.
    width: GridSize = Field(default=4, ge=1, le=GRID_COLUMNS)
    height: GridSize = Field(default=3, ge=1, le=MAX_ROWS)
    # At this size, shrink the panel to what its content needs. A user who resizes it gets
    # exactly the size they choose, the usual one too, until they double-click to fit again.
    # But one with "height" and without a table or graph still grows where it would scroll.
    # The other two keep the width, and are only for the pages of the plugin: on the dashboard,
    # the panel has the size above. "height": as low as possible without a scroll bar, and as
    # high as the others in its row that have this too. "window": what is left of the window
    # below the panels above it.
    fit: bool | Literal["height", "window"] = False
    # Since plugin API 7.22: the row above its tables, with their search, filters and buttons,
    # is hidden at first, until a user shows it with the button in the title bar.
    hide_tools: bool = False
    # Reload the content this often while the dashboard is open.
    refresh_seconds: int | None = Field(default=None, ge=5)
    # Every action a button in this panel may trigger, from PluginManifest.actions.
    actions: list[Id] = Field(default_factory=list)
    # Since plugin API 8.0: only administrators can use its buttons and forms, and operators see
    # what read-only users see. For a panel that changes the plugin for all users, such as one
    # that calls ctx.save_settings().
    admin_only: bool = False
    # What a user can set on their dashboard for this panel, such as which hosts it is
    # about. panel_view() gets the values in ``view``, as text, or else the defaults.
    settings: list[InputField] = Field(default_factory=list)
    # Users can add it more than once, each with its own title and settings.
    multiple: bool = False
    # The names in ``view`` that this panel has in common with other panels of the plugin
    # on the same page that share them too, and have the same settings. If someone
    # changes one in a filter or a chart, all of those panels follow.
    shares: list[Id] = Field(default_factory=list)
    # This panel is about one host. It is not on the dashboard or the page of the plugin, but
    # on a page for each host: /plugins/<plugin id>/hosts/<host id>. panel_view() gets the id
    # of the host as ``view["host"]``, from the browser: check it.
    per_host: bool = False
    # With per_host, since plugin API 9.5: it is not on that page, but in the Host details drawer
    # when that is opened from this plugin, above the settings of DrawerSpec.host_settings. For a
    # few facts and buttons that belong to those. Its size does not count there.
    in_details: bool = False
    # With in_details, since plugin API 9.13: in a group of its own, with its title, above the group
    # with the settings of the plugin. For what is not about those, such as a table. "open" or
    # "folded" is how the group is at first. A folded one is loaded once a user opens it.
    details_group: Literal["open", "folded"] | None = None
    # The id of one of ``PluginManifest.pages``: this panel is only there, and not on the dashboard
    # or the main page of the plugin.
    page: Id | None = None
    # Whether users can add it to their dashboard. Those with per_host or page never are.
    dashboard: bool = True
    # Whether it is on its page at first. If not, users can add it there when they customize it.
    usual: bool = True
    # What it mostly shows: a ring, another chart, a table, a glance (Stats), a form, text, a
    # diagram or a diff. Shown as an icon where users choose panels. None: Majakka learns it
    # from the content, once the panel has been shown.
    kind: PanelKind | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PanelSpec:
        _check_inputs(self.settings)
        if self.in_details and not self.per_host:
            raise ValueError("in_details is for a panel with per_host")
        if self.details_group and not self.in_details:
            raise ValueError("details_group is for a panel with in_details")
        if self.per_host and (self.settings or self.multiple):
            raise ValueError("settings and multiple are for the dashboard, not for per_host")
        if self.page and (self.per_host or self.settings or self.multiple):
            raise ValueError("per_host, settings and multiple are not for a panel with a page")
        if not self.dashboard and (self.settings or self.multiple):
            raise ValueError("settings and multiple are for the dashboard")
        if self.multiple and not self.settings:
            raise ValueError("a panel that can be added more than once needs settings")
        return self


class PageSpec(_Strict):
    """Another page of the plugin, at ``/plugins/<plugin id>/pages/<id>``, for the panels that
    name it in ``PanelSpec.page``. It is not in the sidebar: link to it with ``Cell.href``, or
    go there with ``ActionResult.href``. What follows "?" in its address is in the ``view``
    that panel_view() gets."""

    id: Id
    title: str = Field(min_length=1, max_length=80)
    # A name after the "?": its value follows the title, as in "Zone example.lan".
    about: Id | None = None


# ------------------------------------------------------------------ content blocks
class Text(_Strict):
    type: Literal["text"] = "text"
    text: str
    heading: str = ""
    status: HealthStatus | None = None  # adds a matching icon
    hint: bool = False  # smaller and gray, like the help of a field
    # In a fixed-width font, with its lines and spaces as they are, such as a file. It scrolls
    # sideways if a line is too long.
    code: bool = False
    # Since plugin API 8.14: what the text is, before it on the same line, small and gray like a
    # hint, such as the name of a field before what was entered. Several of them are a list.
    label: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def _plain_hint(self) -> Text:
        if self.label and (self.hint or self.status or self.code):
            raise ValueError("a text with a label has no status, and is no hint or code")
        if self.hint and self.status:
            raise ValueError("a hint has no status")
        if self.code and (self.hint or self.status):
            raise ValueError("code has no status and is no hint")
        return self


class WidgetSpec(_Strict):
    """A number in the title bar of a page: a short title, and an integer below it, as in a
    glance. Declared in ``PluginManifest.widgets`` (since plugin API 7.19). Users choose which
    widgets a page has, and their order, when they customize it."""

    id: Id
    # Short, one or two words: "Hosts", "Failed jobs". It is shown small, above the number.
    title: str = Field(min_length=1, max_length=24)
    description: str = ""  # in the list to add one from: what it counts
    refresh_seconds: int = Field(default=30, ge=5)
    # On the main page of the plugin at first. Users can add any widget to any page.
    usual: bool = False
    # Since plugin API 7.22: the id of one of the plugin's pages (PageSpec) that the widget is
    # about, such as the page of one project. It is only on that page, and widget_view() gets
    # what follows "?" in its address. ``usual`` then puts it there at first.
    page: Id | None = None
    # Since plugin API 8.9: a link, not a number, in the title bar of the plugin's pages of hosts,
    # such as to the documentation for the version on that host. See Plugin.host_link().
    # ``usual`` puts it there at first, also for users who changed that page before.
    host_link: bool = False

    @model_validator(mode="after")
    def _one_place(self) -> WidgetSpec:
        if self.host_link and self.page:
            raise ValueError("a widget with host_link is on the pages of hosts, not on a page")
        return self


class WidgetLink(_Strict):
    """What host_link() returns: a text, with an icon if it has one, that opens an address in a
    new tab. Since plugin API 8.9."""

    text: str = Field(min_length=1, max_length=100)
    href: Annotated[str, Field(max_length=2000), AfterValidator(web_address)]
    # As users choose them for their own links: sh-restic, si-github, mdi-book or none.
    icon: Annotated[str, Field(max_length=100), AfterValidator(icon_tag)] = ""


class WidgetValue(_Strict):
    """What widget_value() returns: the number, and where a click on its title goes."""

    value: int
    href: Href | None = None
    # Since plugin API 7.22: of how many, shown as "2 of 3", such as containers that run.
    total: int | None = Field(default=None, ge=0)
    # Since plugin API 8.1: small and grey right after the number, such as "GB" or "/ 7d".
    unit: str = Field(default="", max_length=12)


class Stat(_Strict):
    label: str
    value: str | int | float
    note: str = ""
    status: HealthStatus | None = None
    href: Href | None = None


# spinner: something runs (since API 7.19). list: about layout, nothing urgent (since 7.22).
# globe: anyone can reach it (since 8.13).
# info: with href, the button for details as on the Hosts page (since 9.14).
CellSymbol = Literal["console", "disc", "spinner", "list", "globe", "info"]
# Colours that say something, in the colours of the theme: see Chart.colors and Cell.color.
ChartColor = Literal["red", "orange", "yellow", "green", "blue", "grey"]


class Cell(_Strict):
    """A table cell with a status icon or a link, or one that is a filter."""

    text: str
    status: HealthStatus | None = None
    href: Href | None = None
    # A link to another site opens in a window of its own, and not in a tab, such as a console.
    window: bool = False
    note: str = ""  # plain text after it, which is not part of the link
    dot: bool = False  # only a dot in the colour of the status; the text is its tooltip
    # Grey, for a value that is not its own, such as one that is inherited. ``tooltip``: shown on
    # hover, such as where it comes from.
    muted: bool = False
    tooltip: str = ""
    # For a dot: this colour in place of that of the status, where it says more, such as how
    # severe something is. The status still decides how the column sorts.
    # Since plugin API 9.13 also for plain text, without a status: the text is in this colour.
    color: ChartColor | None = None
    icon: bool = False  # the same, with only the icon of the status
    os_logo: str = ""  # the id of a host: show the logo of its OS before the text
    # Only this symbol, in the colour of the status, or grey without one. The text is its tooltip.
    # With ``href``, the symbol is the link.
    symbol: CellSymbol | None = None
    # This symbol before the text, in the theme colour, for something to notice that is neither
    # good nor bad, such as a site that is public (since API 8.13).
    mark: CellSymbol | None = None
    # A bar that is this full, from 0 to 1, before the text, in the colour of the status.
    meter: float | None = Field(default=None, ge=0, le=1)
    # A click on the text, or on the rest of its row if it has no other filter, sets this name in
    # ``view`` to ``value``, as with Filters. ``chosen``: that is the value now, so the row stands
    # out. With a status, the text is in its colour; with ``muted``, grey and not underlined, for
    # a row that is a filter more than the text is.
    filter: Id | None = None
    value: str = ""
    chosen: bool = False
    # Small grey text after the rest, such as an id, or when it was last read: "Refreshed 5m ago".
    hint: str = Field(default="", max_length=80)
    # What replaces the text, on a second line after an arrow, such as the version that an update
    # installs. ``to_href``: a link for it, such as to its changelog. Searched with the text; the
    # column sorts by the text first.
    to: str = Field(default="", max_length=200)
    to_href: Href | None = None
    # An info icon (a circle with an i) right after the text, with this as its tooltip, such as
    # advice about the value: "The name comes from the first service".
    info: str = Field(default="", max_length=200)
    # Small grey text on a second line, at the bottom of the row, such as what is in a project:
    # "Running services: web, db". It may run on below the cells to its right, so the other
    # cells of its row keep to the first line. Give the table ``lines=2``. Searched with the text.
    below: str = Field(default="", max_length=300)
    # More of that line, right after it, in the theme colour, such as the tag of an image after
    # its repository: below="docker.io/library/nginx:", below_marked="1.27" (since API 7.20).
    below_marked: str = Field(default="", max_length=300)
    # And grey again after that: " and 1.29 is the latest version available" (since API 7.20).
    below_after: str = Field(default="", max_length=300)
    # More of that line, after a bar, in the theme colour: what needs attention, such as
    # "Stopped or exited services: db".
    below_more: str = Field(default="", max_length=300)
    # The second line shows all of it, wrapped to the width of its own cell, for a longer text
    # such as a finding: give the cell room, a wide column. Not with below_more.
    below_wraps: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Cell:
        if (self.hint or self.to or self.info or self.below) and (
            self.dot or self.icon or self.symbol or self.meter is not None
        ):
            raise ValueError("a hint, a to, an info or a below is for a cell with a text")
        if self.below_wraps and (not self.below or self.below_more):
            raise ValueError("below_wraps is for a second line without below_more")
        if (self.below_more or self.below_marked or self.below_after) and not self.below:
            raise ValueError("below_more, below_marked and below_after follow below")
        if self.below_wraps and self.below_marked:
            raise ValueError("below_wraps is for a second line without below_marked")
        if self.below and self.to:
            raise ValueError("a cell has a to or a below: both are on its second line")
        if self.to_href and not self.to:
            raise ValueError("to_href is the link of to")
        if (self.dot or self.icon) and (
            not self.status or not self.text or self.href or self.note or self.os_logo
        ):
            raise ValueError("a dot or icon needs a status and a text, but no link, note or logo")
        if self.meter is not None and (self.dot or self.icon or self.os_logo or self.filter):
            raise ValueError("a meter goes with a text, but no dot, icon, logo or filter")
        if self.symbol and (not self.text or self.dot or self.icon or self.note or self.os_logo):
            raise ValueError("a symbol needs a text, but no dot, icon, note or logo")
        if self.mark and (
            not self.text
            or self.status
            or self.dot
            or self.icon
            or self.symbol
            or self.meter is not None
            or self.os_logo
            or self.filter
        ):
            raise ValueError("a mark goes with a text, but no status, other icon or filter")
        if self.window and (not self.href or self.href.startswith("/")):
            raise ValueError("a window is for a link to another site")
        if (self.muted or self.tooltip) and (self.dot or self.icon or self.symbol):
            raise ValueError("a dot, icon or symbol has its text as its tooltip already")
        if (
            self.color
            and not self.dot
            and (self.status or self.symbol or self.filter or self.muted or self.os_logo)
        ):
            raise ValueError("only a dot or plain text can have a colour")
        if self.dot and self.icon:
            raise ValueError("choose a dot or an icon")
        if self.filter:
            if not self.value or self.href or self.dot or self.icon:
                raise ValueError("a filter needs a value, but no link")
        elif self.value or self.chosen:
            raise ValueError("value and chosen are for a cell with a filter")
        return self


class Link(_Strict):
    text: str = Field(min_length=1)
    href: Href | None = None  # none: plain text, such as a port (since plugin API 7.18)
    pill: str = Field(default="", max_length=12)  # something short before it, such as a score
    status: HealthStatus | None = None  # the colour of the pill
    note: str = ""  # the tooltip of the pill
    # A button after the text that opens this in a new tab (since plugin API 8.13).
    open: Href | None = None

    @model_validator(mode="after")
    def _about_the_pill(self) -> Link:
        if not self.pill and (self.status or self.note):
            raise ValueError("status and note are for the pill of a link")
        return self


class Links(_Strict):
    """A table cell with any number of links. The first few are shown, and the others after a
    click: put the most important ones first."""

    links: list[Link]
    sort: float | None = None  # sort the column by this number, and not by the texts
    # Since plugin API 7.18. ``shown``: how many are shown before "N more", in place of as many
    # as fit on two lines. ``tooltip``: shown on hover, such as all of them.
    shown: int | None = Field(default=None, ge=1)
    tooltip: str = Field(default="", max_length=300)
    # Since 7.20: all of them on one line while the table has room for that; if it would be
    # wider than its panel, longest lists first, as many as fit on that line, but at least
    # ``shown`` (or one), and "N more".
    fit: bool = False


ButtonIcon = Literal[
    "add",
    "barrier",  # maintenance (since plugin API 8.13, as "shield")
    "bug",
    "check",  # since plugin API 8.9, as "undo"
    "console",  # since plugin API 9.14
    "delete",
    "delete_linked",  # with what needs it (since plugin API 9.11, as "delete_settings")
    "delete_settings",  # with its settings
    "disc",
    "download",
    "github",  # the logo (since plugin API 9.2)
    "key",
    "pencil",
    "power",
    "refresh",
    "restart",
    "run",
    "run_all",  # since plugin API 8.8
    "search",
    "shield",
    "stop",
    "stop_now",
    "undo",
    "upgrade",
    "upgrade_full",
]


class Button(_Strict):
    action: Id | Literal[""] = ""  # one of PanelSpec.actions
    # In place of an action: opens this one of PluginManifest.drawers. drawer_view() gets ``params``
    # (since plugin API 9.1). Not in a Form, or with ``confirm``.
    drawer: Id | None = None
    # Or: opens core's drawer to reboot the host with this id, with what else that stops. Only for
    # a host that the plugin uses, or that one of its linked items is (since plugin API 9.6): see
    # ctx.linked_host. As for ``drawer``, not in a Form, or with ``confirm``. See
    # reboot_href() too (since plugin API 9.3).
    reboot: str = ""
    # Or: opens a console in a window of its own, and Plugin.open_console() gets ``params``, with
    # the id of the host as "host" (since plugin API 9.14). As for ``drawer``, not in a Form, or
    # with ``confirm``.
    console: bool = False
    label: str
    confirm: str = ""  # ask this question first
    danger: bool = False
    icon: ButtonIcon | None = None  # show this in place of the label, now its tooltip
    with_label: bool = False  # show the label too, after the icon (since plugin API 8.8)
    last: datetime | None = None  # when this was last done, for the tooltip
    # Sent back to panel_action(). The browser can change it: check it there.
    params: dict[str, str] = Field(default_factory=dict)
    # For one that turns something on or off, such as with the icon "power": how it is now. On is
    # green, off is gray. Read-only users see this too.
    on: bool | None = None
    disabled: bool = False  # it is there, but cannot be pressed: say why in the label
    # In the theme colour, for the one thing to do next, such as going to a setup. Not with danger
    # or on: they have colours of their own.
    primary: bool = False
    # Outlined in the theme colour: the second choice next to a primary one.
    outline: bool = False
    # How what is on is doing: green if this is empty or OK, orange with a "!" for WARNING and
    # CRITICAL, and white for UNKNOWN. ``note`` says more, before the label in the tooltip.
    status: HealthStatus | None = None
    note: str = ""

    @model_validator(mode="after")
    def _status_of_something(self) -> Button:
        does = [bool(self.action), bool(self.drawer), bool(self.reboot), self.console]
        if does.count(True) != 1:
            raise ValueError("a button needs an action, or a drawer to open")
        if not self.action and (self.confirm or self.on is not None):
            raise ValueError("a button that opens a drawer has no question, and is not on or off")
        if self.console and not self.params.get("host"):
            raise ValueError("a button for a console needs the id of its host in params")
        if self.status and not self.on:
            raise ValueError("the status of a button is for one that is on")
        if self.with_label and not self.icon:
            raise ValueError("a button without an icon always has its label")
        if self.note and not self.icon:
            raise ValueError("the note of a button is for the tooltip of its icon")
        if self.outline and (self.primary or self.danger or self.on is not None):
            raise ValueError("an outlined button is not primary, danger or on")
        return self


class Stats(_Strict):
    """Headline numbers, side by side, and buttons to their right, such as those that change
    what the numbers count. Only operators and administrators see the buttons."""

    type: Literal["stats"] = "stats"
    items: list[Stat] = Field(min_length=1)
    buttons: list[Button] = Field(default_factory=list, max_length=8)


class Pick(_Strict):
    """A button next to those in ``Table.select`` that is on or off. On: the table only shows the
    rows with these keys, and they are all selected. Off: all rows again, and none selected."""

    name: Id
    label: str
    keys: Sequence[str] = Field(min_length=1)
    status: HealthStatus | None = None  # its colour


class Table(_Strict):
    """Give it every row: core does the searching and paging, so only the rows that
    are shown go to the browser."""

    type: Literal["table"] = "table"
    columns: list[str] = Field(min_length=1)
    # The columns that are hidden until a user turns them on. Users can choose from all that
    # have a title; their choice is kept by title, and by the place of the table in the panel.
    hidden: list[str] = Field(default_factory=list)
    # The columns that are only as wide as their title and text need, on one line. The others share
    # the rest of the panel. For short things, such as a status or a number.
    fixed: list[str] = Field(default_factory=list)
    # Columns that belong together, by the title of the group, such as {"Version change":
    # ["Major", "Minor"]}. Each group has a line on each side, and its title centred above its
    # columns. Put the columns of a group next to each other.
    groups: dict[str, list[str]] = Field(default_factory=dict)
    # A Button in a row is about that row. Read-only users do not see it.
    rows: Sequence[Sequence[Cell | Links | Button | str | int | float | datetime | None]]
    empty: str = "Nothing to show."
    search: bool = False  # a search box, for the text in all columns
    # Buttons about the whole table, such as one that reads it again, next to the search box.
    # One with ``last`` says when that was, in the browser's time zone, next to it. One that is
    # ``primary`` and has an icon with its label is at the right end of the row.
    # Read-only users see that time, but not the button.
    tools: list[Button] = Field(default_factory=list)
    # A tool with the icon "refresh" goes beside the title of the panel, with how long ago that was.
    # True: it stays with the other tools, and says that in its tooltip (since plugin API 9.11).
    refresh_in_tools: bool = False
    # A short hint after the search box and the tools, such as how long the rows are kept.
    note: str = Field(default="", max_length=200)
    # A star at the start of each row, which users click to mark it as a favorite. Each user's
    # favorites stay at the top, in the order of the sort, wherever they are in ``rows``. Needs
    # ``keys``: they are what is kept. Read-only users can have favorites too.
    favorites: bool = False
    page_size: int | None = Field(default=None, ge=1, le=500)  # None = all on one page
    # Buttons for the rows a user ticked. panel_action() gets the keys of those rows as
    # params["selected"], one per line. Read-only users see none of it.
    select: list[Button] = Field(default_factory=list)
    keys: Sequence[str] | None = None  # for select: what each row stands for
    picks: list[Pick] = Field(default_factory=list)  # to select certain rows at once
    # Asked for next to those buttons. panel_action() gets the values as text, by name.
    fields: list[InputField] = Field(default_factory=list)
    # Every row this many lines of text tall, also those with less in them, so that rows with
    # two lines, such as cells with ``to``, do not make the table uneven.
    lines: Literal[1, 2] = 1
    # How it is sorted until a user sorts it: the title of a column after "+" (up) or "-" (down),
    # such as "+State". Empty: in the order of ``rows``.
    sort: str = Field(default="", max_length=81)
    # What the table shows, chosen after its search and tools: fields of the type BOOL, buttons
    # that are on or off as with Filters(buttons=True), or SELECT, a menu with its label as its
    # name for screen readers, or with ``buttons`` a row of buttons, one pressed at a time.
    # ``default`` is how they are now. Leave out the rows that they hide: panel_view() gets a
    # BOOL as "true" or "false", and a SELECT as its chosen key.
    filters: list[InputField] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rows_match(self) -> Table:
        if any(len(r) != len(self.columns) for r in self.rows):
            raise ValueError("every row needs one cell per column")
        titles = {c for c in self.columns if c}
        if unknown := set(self.hidden) - titles:
            raise ValueError(f"hidden has titles that are not in columns: {sorted(unknown)}")
        if unknown := set(self.fixed) - titles:
            raise ValueError(f"fixed has titles that are not in columns: {sorted(unknown)}")
        if self.filters:
            _check_inputs(self.filters, table=True)
            if any(f.type not in (FieldType.BOOL, FieldType.SELECT) for f in self.filters):
                raise ValueError("the filters of a table are of the type BOOL or SELECT")
        if self.sort and (self.sort[:1] not in "+-" or self.sort[1:] not in titles):
            raise ValueError("sort is + or - and the title of a column")
        if self.hidden and titles == set(self.hidden):
            raise ValueError("a table needs at least one column that is not hidden")
        grouped = [c for columns in self.groups.values() for c in columns]
        if unknown := set(grouped) - titles:
            raise ValueError(f"groups has titles that are not in columns: {sorted(unknown)}")
        if len(set(grouped)) != len(grouped):
            raise ValueError("a column can be in one group only")
        for group, columns in self.groups.items():
            if not group or len(group) > 40 or not group.isprintable() or not columns:
                raise ValueError("a group needs a short title, and columns")
        if bool(self.select) and self.keys is None:
            raise ValueError("rows can only be selected if they have keys")
        if self.favorites and self.keys is None:
            raise ValueError("rows can only be favorites if they have keys")
        if self.keys is not None:
            if len(self.keys) != len(self.rows) or len(set(self.keys)) != len(self.keys):
                raise ValueError("every row needs its own key")
            if not all(k and k.isprintable() for k in self.keys):
                raise ValueError("keys are printable text")
        if self.picks:
            if not self.select or self.keys is None:
                raise ValueError("picks are for tables with select")
            if len({p.name for p in self.picks}) != len(self.picks):
                raise ValueError("every pick needs its own name")
            if {k for p in self.picks for k in p.keys} - set(self.keys):
                raise ValueError("a pick has keys that no row has")
        if any("selected" in b.params for b in self.select):
            raise ValueError("the parameter 'selected' is for the rows")
        if self.fields:
            _check_inputs(self.fields)
            if not self.select:
                raise ValueError("fields are for the buttons in select")
            taken = {"selected", *(name for b in self.select for name in b.params)}
            if taken & {f.name for f in self.fields}:
                raise ValueError("a field and a parameter have the same name")
        return self


class Series(_Strict):
    name: str
    values: Sequence[FiniteFloat | None]  # None = no data at that point


class Chart(_Strict):
    """A graph. All series share the x labels and one y axis. A ring has one series, and
    shows how a total is divided over the labels. Give it all of them, the largest first: it
    shows as many as fit in the panel, and one part for the others."""

    type: Literal["chart"] = "chart"
    kind: Literal["line", "area", "bar", "ring"] = "line"
    title: str  # may be empty if the title of the panel says enough
    labels: list[str] = Field(min_length=1)
    series: list[Series] = Field(min_length=1, max_length=MAX_SERIES)
    unit: str = ""  # e.g. "%", "GB"
    stacked: bool = False  # bar charts only
    # Rings only: a click on a part sets this name in ``view`` to the key of that part,
    # and a second click clears it. The part for the others has no key: use chosen_keys().
    filter: Id | None = None
    keys: list[str] = Field(default_factory=list)  # one for each label
    # Rings only: the colour of each part, where it means something, such as how severe it is.
    # One for each label. Without them, the parts have the usual colours of series.
    colors: list[ChartColor] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Chart:
        if any(len(s.values) != len(self.labels) for s in self.series):
            raise ValueError("every series needs one value per label")
        if self.stacked:
            if self.kind != "bar":
                raise ValueError("only bar charts can be stacked")
            if any((v or 0) < 0 for s in self.series for v in s.values):
                raise ValueError("stacked bars cannot be negative")
        if self.kind == "ring":
            if len(self.series) != 1:
                raise ValueError("a ring has one series")
            if any((v or 0) < 0 for v in self.series[0].values):
                raise ValueError("the parts of a ring cannot be negative")
            if self.colors and len(self.colors) != len(self.labels):
                raise ValueError("a ring needs one colour per label, or none")
        elif self.filter or self.colors:
            raise ValueError("only a ring can be a filter or have colours")
        elif len(self.labels) > MAX_POINTS:
            raise ValueError(f"a graph has up to {MAX_POINTS} labels")
        if self.filter or self.keys:
            if not self.filter or len(self.keys) != len(self.labels):
                raise ValueError("a filter needs one key per label")
            if not all(self.keys) or len(set(self.keys)) != len(self.keys):
                raise ValueError("every part needs its own key")
            if not all(k.isprintable() for k in self.keys):
                raise ValueError("keys are printable text")
        return self


OTHERS = "!"  # starts the value for the part with the others, before the keys that are not in it


def utc_text(at: datetime) -> str:
    """A time for text that a plugin writes, such as in a Text or a tooltip: "2026-12-23
    17:14:01 UTC". The browser shows every time in this form in its own time zone, so write
    times only so, never in Majakka's time zone or another (since plugin API 7.19). A datetime
    in a table cell needs nothing: it is shown so already."""
    aware = at if at.tzinfo else at.replace(tzinfo=UTC)
    return aware.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def chosen_keys(value: str, keys: Iterable[str]) -> set[str] | None:
    """Which ``keys`` of a ring a user chose, from its value in ``view``. That is one of them,
    or all that did not fit in the panel. ``None`` if nothing is chosen, or something that is
    not there any more."""
    first, *shown = value.split("\n")
    if first == OTHERS and shown:
        return set(keys) - set(shown)
    return {value} if value in set(keys) else None


class NodeLine(_Strict):
    label: str
    status: HealthStatus | None = None


class Node(_Strict):
    id: str
    label: str
    status: HealthStatus | None = None
    # Things that belong together, one below the other in the box, with ``label`` as their
    # heading (since plugin API 9.14).
    lines: list[NodeLine] = Field(default_factory=list, max_length=100)


class Edge(_Strict):
    source: str
    target: str


class Diagram(_Strict):
    """Boxes joined by arrows, laid out left to right."""

    type: Literal["diagram"] = "diagram"
    title: str
    vertical: bool = False  # from top to bottom, such as for a long chain (since plugin API 9.13)
    nodes: list[Node] = Field(min_length=1, max_length=100)
    edges: list[Edge] = Field(default_factory=list, max_length=300)

    @model_validator(mode="after")
    def _edges_exist(self) -> Diagram:
        ids = {n.id for n in self.nodes}
        if len(ids) != len(self.nodes):
            raise ValueError("node ids must be unique")
        if any(e.source not in ids or e.target not in ids for e in self.edges):
            raise ValueError("every edge must join two nodes of the diagram")
        return self


class Buttons(_Strict):
    """Only users who may make changes (operators and administrators) see these."""

    type: Literal["buttons"] = "buttons"
    items: list[Button] = Field(min_length=1)
    # Small and grey after them, such as when it was last done. Everyone sees it. Since plugin
    # API 8.8.
    hint: str = ""


def _check_inputs(fields: list[InputField], *, form: bool = False, table: bool = False) -> None:
    check_fields(fields, files=form)
    if not (table or form) and any(f.buttons for f in fields):
        raise ValueError("only a form and the filters of a table can have buttons for a select")
    # A form may ask for a one-line secret, for a secret setting of the plugin: see
    # ctx.save_setting_secret. It is never shown again, so it cannot have a default.
    allowed = (FieldType.SECRET,) if form else ()
    if any(f.is_secret and f.type not in allowed for f in fields):
        raise ValueError("a panel cannot ask for secrets, except a one-line one in a form")
    if not form and any(f.when or f.placeholders for f in fields):
        raise ValueError("in a panel, only fields in a form can use 'when' and 'placeholders'")


class Filters(_Strict):
    """Fields that choose what the panel shows. A change loads the panel again, and
    panel_view() gets the values. Changes nothing, so read-only users have it too."""

    type: Literal["filters"] = "filters"
    # ``default`` is what the field shows: the value that panel_view() got.
    fields: list[InputField] = Field(min_length=1)
    # Draw them as buttons that are on or off. For fields of the type BOOL.
    buttons: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Filters:
        _check_inputs(self.fields)
        if self.buttons and any(f.type is not FieldType.BOOL for f in self.fields):
            raise ValueError("only fields of the type BOOL can be buttons")
        return self


class Form(_Strict):
    """Fields with a button. panel_action() gets the values as text, with "true" or
    "false" for BOOL, next to ``params``. Those that are hidden by ``when`` are left out. BOOL
    fields at the end are next to the button. Only operators and administrators see it. A SECRET
    field is empty each time, and its value is never logged: save it with
    ctx.save_setting_secret, and never put it in a message. With a FILES field (since plugin API
    8.12), panel_upload() is called in place of panel_action() if the user chose any."""

    type: Literal["form"] = "form"
    fields: list[InputField] = Field(min_length=1)
    button: Button
    # More buttons after it, which send the same fields, each with its own action and params.
    more: list[Button] = Field(default_factory=list, max_length=3)
    # Sent as soon as a field changes, without a button to press: for a choice that is saved
    # at once. ``button`` is not shown, but says what to do. Not with ``more``.
    instant: bool = False
    # Since plugin API 7.22: one short field with its button beside it, in place of the
    # button below the fields, such as a name and Update. Not with ``more``.
    inline: bool = False
    # Since plugin API 8.8: each field below the one before, for a narrow panel.
    stacked: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Form:
        _check_inputs(self.fields, form=True)
        if sum(f.type is FieldType.FILES for f in self.fields) > 1:
            raise ValueError("a form has one field for files, which takes any number of them")
        if self.instant and any(f.type is FieldType.FILES for f in self.fields):
            raise ValueError("a form with files is sent with its button")
        for button in [self.button, *self.more]:
            if button.drawer or button.reboot:
                raise ValueError("the buttons of a form send it, and open no drawer")
            if {f.name for f in self.fields} & button.params.keys():
                raise ValueError("a field and a parameter have the same name")
        if self.instant and self.more:
            raise ValueError("a form that is sent at once has no more buttons")
        if self.inline and (len(self.fields) != 1 or self.more or self.instant):
            raise ValueError("an inline form has one field and one button")
        return self


class Divider(_Strict):
    """A line across the panel between the parts of it, such as between a status and a form,
    which then need no panels of their own."""

    type: Literal["divider"] = "divider"


class Diff(_Strict):
    """Two versions of a text side by side, in a fixed-width font, as a diff shows them: removed
    lines in red on the left, added ones in green on the right, and changed ones in both."""

    type: Literal["diff"] = "diff"
    before: str = Field(max_length=1_000_000)
    after: str = Field(max_length=1_000_000)
    before_title: str = "Before"
    after_title: str = "After"
    # Lines that stay the same kept around each change, and longer runs of them folded into one
    # row that says how many. None: the whole of both texts.
    context: int | None = Field(default=None, ge=0, le=50)


class Group(_Strict):
    """A titled box around parts of the panel that belong together, as on the pages of Settings,
    such as the settings for one subject with a form of their own. Since plugin API 8.5."""

    type: Literal["group"] = "group"
    title: str = Field(min_length=1, max_length=80)
    hint: str = Field(default="", max_length=500)  # what it is for, small below the title
    # Since plugin API 8.9: a click on the title shows or hides the rest, for what is seldom needed.
    # ``open``: whether it is shown at first. After that, it stays as the user left it.
    collapsible: bool = False
    open: bool = False
    blocks: list[Annotated[Text | Stats | Buttons | Form | Divider, Field(discriminator="type")]]


Block = Annotated[
    Text | Stats | Table | Chart | Diagram | Buttons | Filters | Form | Divider | Diff | Group,
    Field(discriminator="type"),
]


@dataclass(frozen=True, slots=True)
class UploadedFile:
    """A file that a user chose in a FILES field of a Form. Since plugin API 8.12."""

    name: str  # as the browser sent it: check it before you use it as the name of a file
    data: bytes = field(repr=False)


class PanelContent(_Strict):
    blocks: list[Block]
    # In place of PanelSpec.title, for one that depends on what is shown. If a user gave the
    # panel a title of their own, that one stays.
    title: str = Field(default="", max_length=200)
    # Small grey text after the title, such as the path of the file that it shows.
    subtitle: str = Field(default="", max_length=300)
    # Since plugin API 8.8: a few words of small grey text beside the title, such as a version.
    title_hint: str = Field(default="", max_length=60)
    # Load the panel again after this many seconds, also while someone uses it. For something
    # that is going on now and ends soon: leave it out once that is done.
    reload_seconds: int | None = Field(default=None, ge=1, le=60)

    def buttons(self) -> list[Button]:
        """Every button in it, wherever it is."""
        found: list[Button] = []
        blocks = [part for b in self.blocks for part in (b.blocks if isinstance(b, Group) else [b])]
        for b in blocks:
            if isinstance(b, Buttons):
                found += b.items
            elif isinstance(b, Table):
                found += b.select
                found += [c for row in b.rows for c in row if isinstance(c, Button)]
            elif isinstance(b, Form):
                found.append(b.button)
        return found


class Change(_Strict):
    """What an action would replace, such as the version of an image. Since plugin API 8.10."""

    name: str
    detail: str = ""  # small and grey below the name
    before: str
    after: str  # on a line below it, after an arrow, as Cell.to


class Choice(_Strict):
    """One thing to choose in a Question. Since plugin API 9.14."""

    value: str = Field(min_length=1)
    label: str = Field(min_length=1)
    hint: str = ""  # small and grey after it, such as where it is and its size


class Question(_Strict):
    """Ask this before the action is done, with what it would change. Since plugin API 8.10."""

    text: str
    # The titles of the columns of ``changes``: what changes, and from what to what.
    columns: tuple[str, str] = ("Name", "Version")
    changes: list[Change] = Field(default_factory=list)
    note: str = ""  # small and grey below them, such as what could not be checked
    # Checkboxes, of the type BOOL. panel_action() gets them as "true" or "false", by name.
    options: list[InputField] = Field(default_factory=list, max_length=4)
    # The user has to choose one of these to go on. A long list has a search box. panel_action()
    # gets its value as params["chosen"]: check it, as a browser can send anything (since plugin
    # API 9.14).
    choices: list[Choice] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def _only_checkboxes(self) -> Question:
        _check_inputs(self.options)
        taken = ("confirmed", "chosen")
        if any(f.type is not FieldType.BOOL or f.name in taken for f in self.options):
            raise ValueError(f"the options of a question are BOOL fields, not named {taken}")
        return self


class ActionResult(_Strict):
    """What to tell the user after a button was pressed or a workflow step ran."""

    # Empty: nothing is shown, such as for a button that only opens a page (since plugin API 9.1).
    message: str
    ok: bool = True
    # False: nothing was changed. The message fades, and is not in the notifications. That is also
    # so for an action with ActionSpec.reads_only (since plugin API 9.1).
    changed: bool = True
    # For drawer_action(), with ok=False: what is wrong, by the name of the field, or of the Rows.
    # "ports.0" is the first of the rows that were sent. Shown there (since plugin API 9.1).
    errors: dict[str, str] = Field(default_factory=dict)
    output: str = ""  # longer text, shown with the results of a workflow
    # False: the message fades after a few seconds. True: it stays until dismissed.
    persistent: bool = False
    # For panel_action(): the job it started, so that the message links to it.
    job_id: str | None = None
    # For panel_action(): show the panel with these values for panel_view().
    view: dict[str, str] | None = None
    # For panel_action(): go to this page of Majakka, such as "/plugins/apt/pages/install?id=1".
    href: Href | None = None
    # For panel_action(): nothing was done yet. Majakka asks this, and if the user goes on, calls
    # panel_action() again with the same ``params``, the options, and confirmed="true" (since
    # plugin API 8.10).
    ask: Question | None = None
    # For run_action(): it restarted the host. The job then shows what else that stopped, see
    # linked.py (since API 8.4).
    restarted: bool = False
    # For run_action() of an action with ActionSpec.answers: yes or no, whatever ``ok`` is. None: it
    # could not find out, which is not the same as no (since plugin API 9.8).
    answer: bool | None = None

    @model_validator(mode="after")
    def _stays_here(self) -> ActionResult:
        if self.href and not self.href.startswith("/"):
            raise ValueError("href is for pages of Majakka, and starts with /")
        if self.errors and self.ok:
            raise ValueError("errors are for an action that was refused")
        if self.ask and (not self.ok or self.job_id or self.href):
            raise ValueError("a question comes before the action, not with its result")
        return self
