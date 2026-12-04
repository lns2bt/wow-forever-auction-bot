from dataclasses import dataclass

from .market import DEFAULT_PERIOD, MAX_ITEM_ID, PERIODS

MAX_QUANTITY = 100_000
VIEWS = {"chart": "Chart and summary", "summary": "Summary only"}

PRICE_COMMAND = {
    "name": "price",
    "description": "Look up a WoW Forever auction house price.",
    "type": 1,
    "options": [
        {
            "type": 3,
            "name": "item",
            "description": "English item name or item ID",
            "required": True,
            "autocomplete": True,
            "min_length": 1,
            "max_length": 100,
        },
        {
            "type": 4,
            "name": "period",
            "description": "Price history period (default: 7 days)",
            "choices": [{"name": label, "value": hours} for hours, label in PERIODS.items()],
        },
        {
            "type": 4,
            "name": "quantity",
            "description": "Estimate the total cost of buying this many units",
            "min_value": 1,
            "max_value": MAX_QUANTITY,
        },
        {
            "type": 3,
            "name": "view",
            "description": "Show a chart or just the summary",
            "choices": [{"name": label, "value": value} for value, label in VIEWS.items()],
        },
        {
            "type": 5,
            "name": "private",
            "description": "Only you can see the reply (default: false)",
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
