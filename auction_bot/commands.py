from dataclasses import dataclass, replace

from .market import DEFAULT_PERIOD, MARKET_KEY, MAX_ITEM_ID, ORIGIN, PERIODS

MAX_QUANTITY = 100_000
VIEWS = {"chart": "Chart and summary", "summary": "Summary only"}
VIEWS_DE = {"chart": "Chart und Übersicht", "summary": "Nur Übersicht"}
PRICE_CONTROL_PREFIX = "price:v1"
PICK_CONTROL_PREFIX = "pick:v1"
MAX_PICK_OPTIONS = 25

PRICE_COMMAND = {
    "name": "price",
    "description": "Look up a WoW Forever auction house price.",
    "description_localizations": {"de": "Auktionshauspreis in WoW Forever nachschlagen."},
    "type": 1,
    "options": [
        {
            "type": 3,
            "name": "item",
            "description": "English item name or item ID",
            "description_localizations": {"de": "Englischer Itemname oder Item-ID"},
            "required": True,
            "autocomplete": True,
            "min_length": 1,
            "max_length": 100,
        },
        {
            "type": 4,
            "name": "period",
            "description": "Price history period (default: 7 days)",
            "description_localizations": {"de": "Zeitraum der Preishistorie (Standard: 7 Tage)"},
            "choices": [{"name": label, "value": hours} for hours, label in PERIODS.items()],
        },
        {
            "type": 4,
            "name": "quantity",
            "description": "Estimate the total cost of buying this many units",
            "description_localizations": {"de": "Gesamtkosten für so viele Einheiten schätzen"},
            "min_value": 1,
            "max_value": MAX_QUANTITY,
        },
        {
            "type": 3,
            "name": "view",
            "description": "Show a chart or just the summary",
            "description_localizations": {"de": "Chart anzeigen oder nur die Übersicht"},
            "choices": [
                {"name": label, "name_localizations": {"de": VIEWS_DE[value]}, "value": value}
                for value, label in VIEWS.items()
            ],
        },
        {
            "type": 5,
            "name": "private",
            "description": "Only you can see the reply (default: false)",
            "description_localizations": {"de": "Nur du siehst die Antwort (Standard: nein)"},
        },
    ],
}


@dataclass(frozen=True)
class PriceRequest:
    item: str
    period: int
    quantity: int | None
    view: str
    private: bool

    @property
    def item_id(self) -> int | None:
        if self.item.isascii() and self.item.isdecimal():
            return int(self.item)
        return None

    @classmethod
    def from_options(cls, options: list[dict]) -> "PriceRequest":
        values = {option["name"]: option["value"] for option in options}
        item = values.get("item", "")
        period = values.get("period", DEFAULT_PERIOD)
        quantity = values.get("quantity")
        view = values.get("view", "chart")
        private = values.get("private", False)
        if not isinstance(item, str) or not item.strip() or len(item) > 100:
            raise ValueError("Enter an item name or ID.")
        if type(period) is not int or period not in PERIODS:
            raise ValueError("Choose 24h, 7d, 14d, or 30d.")
        if quantity is not None and (
            type(quantity) is not int or not 1 <= quantity <= MAX_QUANTITY
        ):
            raise ValueError(f"Choose a quantity between 1 and {MAX_QUANTITY:,}.")
        if not isinstance(view, str) or view not in VIEWS or not isinstance(private, bool):
            raise ValueError("Choose a valid view and visibility.")

        request = cls(item.strip(), period, quantity, view, private)
        if request.item_id is not None and not 1 <= request.item_id <= MAX_ITEM_ID:
            raise ValueError("Enter a valid item ID.")
        return request

    @classmethod
    def from_component(cls, data: dict) -> "PriceRequest":
        custom_id = data.get("custom_id")
        kind = data.get("component_type")
        if not isinstance(custom_id, str) or len(custom_id) > 100 or kind not in (2, 3):
            raise ValueError("Invalid price control.")
        prefix, version, item, period, quantity, view = custom_id.split(":")
        if f"{prefix}:{version}" != PRICE_CONTROL_PREFIX:
            raise ValueError("Unknown price control.")
        if not all(value.isascii() and value.isdecimal() for value in (item, period, quantity)):
            raise ValueError("Invalid price control.")
        if not 1 <= int(item) <= MAX_ITEM_ID or int(period) not in PERIODS:
            raise ValueError("Invalid item or period.")
        if not 0 <= int(quantity) <= MAX_QUANTITY or view not in ("chart", "details"):
            raise ValueError("Invalid price view.")
        request = cls(item, int(period), int(quantity) or None, view, True)
        if kind == 2:
            return request

        values = data.get("values")
        if not isinstance(values, list) or len(values) != 1:
            raise ValueError("Choose one price view.")
        if values[0] == "details":
            return replace(request, view="details")
        for hours, label in PERIODS.items():
            if values[0] == label:
                return replace(request, period=hours, view="chart")
        raise ValueError("Unknown price view.")


def parse_pick(data: dict) -> tuple[PriceRequest, str]:
    """Parse an item choice from the ambiguous-name menu. Returns the request and its owner."""
    custom_id, values = data.get("custom_id"), data.get("values")
    if (
        data.get("component_type") != 3
        or not isinstance(custom_id, str)
        or len(custom_id) > 100
        or not isinstance(values, list)
        or len(values) != 1
        or not isinstance(values[0], str)
    ):
        raise ValueError("Invalid item choice.")
    prefix, version, owner, period, quantity, view, private = custom_id.split(":")
    item = values[0]
    numbers = (owner, period, quantity, private, item)
    if f"{prefix}:{version}" != PICK_CONTROL_PREFIX or not all(
        value.isascii() and value.isdecimal() for value in numbers
    ):
        raise ValueError("Invalid item choice.")
    if (
        not 1 <= int(item) <= MAX_ITEM_ID
        or int(period) not in PERIODS
        or not 0 <= int(quantity) <= MAX_QUANTITY
        or view not in VIEWS
        or private not in ("0", "1")
    ):
        raise ValueError("Invalid item choice.")
    request = PriceRequest(item, int(period), int(quantity) or None, view, private == "1")
    return request, owner


def pick_menu(owner: str, request: PriceRequest, matches: list, placeholder: str) -> list[dict]:
    custom_id = ":".join(
        (
            PICK_CONTROL_PREFIX,
            owner,
            str(request.period),
            str(request.quantity or 0),
            request.view,
            "1" if request.private else "0",
        )
    )
    options = [
        {"label": match.name[:100], "value": str(match.id), "description": f"Item ID {match.id}"}
        for match in matches[:MAX_PICK_OPTIONS]
    ]
    menu = {"type": 3, "custom_id": custom_id, "placeholder": placeholder, "options": options}
    return [{"type": 1, "components": [menu]}]


def item_url(item_id: int) -> str:
    return f"{ORIGIN}/m/{MARKET_KEY}/{item_id}"


def price_controls(item_id: int, request: PriceRequest) -> list[dict]:
    quantity = request.quantity or 0
    custom_id = f"{PRICE_CONTROL_PREFIX}:{item_id}:{request.period}:{quantity}:chart"
    link = {"type": 2, "style": 5, "label": "Auction House", "url": item_url(item_id)}
    if not request.private:
        button = {
            "type": 2,
            "style": 2,
            "label": "Explore",
            "emoji": {"name": "🔍"},
            "custom_id": custom_id,
        }
        return [{"type": 1, "components": [button, link]}]

    options = [
        {
            "label": f"Chart · {label}",
            "value": label,
            "default": period == request.period and request.view == "chart",
        }
        for period, label in PERIODS.items()
    ]
    options.append(
        {
            "label": "Market details",
            "value": "details",
            "description": "Median ask, order book depth and 24h sales",
            "default": request.view == "details",
        }
    )
    select = {
        "type": 3,
        "custom_id": custom_id,
        "placeholder": "Choose a period or market details",
        "options": options,
    }
    return [{"type": 1, "components": [select]}, {"type": 1, "components": [link]}]
