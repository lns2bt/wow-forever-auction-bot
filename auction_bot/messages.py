"""User-facing text. English is the default; German follows the member's Discord language.

Error replies pair a sarcastic one-liner with a plain `-#` hint, so the joke never hides
what to do next. The card itself stays English for everyone in the channel.
"""

import random
from collections.abc import Sequence

GERMAN = "de"

QUIPS: dict[str, dict[str, Sequence[str]]] = {
    "quota": {
        "en": (
            (
                "Six lookups in an hour. *Burp.* The market didn't change, Morty. You did. "
                "You got worse."
            ),
            (
                "You've checked prices more often than the goblins update them. That's not "
                "trading, that's a coping mechanism."
            ),
            (
                "Congratulations, you've unlocked the achievement 'Refresh Addict'. The reward "
                "is waiting."
            ),
            "The Auction House is hourly. You're not. Go mine some ore or something.",
            "I'm a price bot, not your therapist. Come back when the hour's up.",
        ),
        "de": (
            (
                "Sechs Abfragen in einer Stunde. *Rülps.* Der Markt hat sich nicht verändert, "
                "Morty. Du schon. Zum Schlechteren."
            ),
            (
                "Du hast öfter nachgesehen, als die Goblins Preise aktualisieren. Das ist kein "
                "Handel mehr, das ist ein Bewältigungsmechanismus."
            ),
            "Glückwunsch, Erfolg freigeschaltet: „Refresh-Junkie“. Die Belohnung ist Warten.",
            "Das Auktionshaus läuft stündlich. Du offensichtlich nicht. Geh Erz farmen oder so.",
            "Ich bin ein Preis-Bot, nicht dein Therapeut. Komm wieder, wenn die Stunde rum ist.",
        ),
    },
    "no_match": {
        "en": (
            "I searched every dimension's Auction House. That item doesn't exist in any of them.",
            "Nobody's selling that, Morty. Probably because you made it up.",
            "Zero results. Even the Twisting Nether has better inventory than this search.",
        ),
        "de": (
            (
                "Ich habe die Auktionshäuser aller Dimensionen durchsucht. Das Item gibt es in "
                "keiner davon."
            ),
            "Das verkauft keiner, Morty. Vermutlich, weil du es dir ausgedacht hast.",
            "Null Treffer. Sogar der Wirbelnde Nether hat ein besseres Sortiment.",
        ),
    },
    "no_history": {
        "en": (
            (
                "The item exists, but nobody on this server ever bothered to sell it. "
                "Bold market strategy."
            ),
            "No price history. Either it's priceless or it's worthless. My money's on worthless.",
        ),
        "de": (
            (
                "Das Item gibt es, aber auf diesem Server hat es nie jemand verkauft. "
                "Mutige Marktstrategie."
            ),
            "Keine Preisdaten. Entweder unbezahlbar oder wertlos. Ich tippe auf wertlos.",
        ),
    },
    "market_down": {
        "en": (
            "The Auction House data portal is down. Probably a goblin tripped over the cable.",
            "Can't reach the market. Somewhere a goblin is unplugging and replugging the router.",
        ),
        "de": (
            (
                "Die Auktionshaus-Daten sind gerade weg. Vermutlich ist ein Goblin übers Kabel "
                "gestolpert."
            ),
            "Markt nicht erreichbar. Irgendwo zieht ein Goblin gerade den Router-Stecker.",
        ),
    },
    "broken": {
        "en": (
            "Something broke and, for once, it wasn't the economy.",
            "I tried to draw your chart and accidentally created a pocket dimension. Try again.",
        ),
        "de": (
            "Etwas ist kaputtgegangen, und ausnahmsweise war es nicht die Wirtschaft.",
            (
                "Beim Zeichnen deines Charts ist mir versehentlich eine Taschendimension entstanden. "
                "Versuch es nochmal."
            ),
        ),
    },
    "wrong_channel": {
        "en": (
            "Wrong channel. There's a whole channel for this, and it isn't this one.",
            "Prices go in the price channel. That's not a rule I made up, okay, it is, but still.",
        ),
        "de": (
            "Falscher Channel. Dafür gibt es einen eigenen, und das ist nicht dieser hier.",
            (
                "Preise gehören in den Preis-Channel. Die Regel hab ich mir ausgedacht, gilt "
                "aber trotzdem."
            ),
        ),
    },
    "not_your_menu": {
        "en": (
            "Hands off, that's somebody else's menu. Run your own `/price`.",
            "That menu has an owner, and it's not you. Get your own, Morty.",
        ),
        "de": (
            "Finger weg, das Menü gehört jemand anderem. Mach dein eigenes `/price`.",
            "Das Menü hat einen Besitzer, und das bist nicht du. Hol dir dein eigenes, Morty.",
        ),
    },
    "stale_control": {
        "en": ("This control expired. Like most of the deals in that channel.",),
        "de": ("Dieses Bedienelement ist abgelaufen. Wie die meisten Angebote in dem Channel.",),
    },
}

# A few searches that will never be on the Auction House, but deserve an answer anyway.
SEARCH_EGGS = {
    "plumbus": {
        "en": "Everyone already has a plumbus at home. That's why nobody lists one.",
        "de": "Jeder hat schon einen Plumbus zu Hause. Deshalb stellt ihn keiner ein.",
    },
    "schmeckles": {
        "en": "This market runs on gold, silver and copper. Keep your schmeckles.",
        "de": "Hier wird mit Gold, Silber und Kupfer bezahlt. Behalt deine Schmeckles.",
    },
    "mega seeds": {
        "en": "Not sold here. And I'm not asking where you'd store them.",
        "de": "Gibt es hier nicht. Und ich frage lieber nicht, wo du sie aufbewahren willst.",
    },
    "portal gun": {
        "en": "Not for sale. Try a Hearthstone, it's the budget version.",
        "de": "Unverkäuflich. Nimm einen Ruhestein, das ist die Budget-Version.",
    },
}

TEXT = {
    "quota_hint": {
        "en": "Next lookup <t:{retry_at}:R> · {limit} per hour",
        "de": "Nächste Abfrage <t:{retry_at}:R> · {limit} pro Stunde",
    },
    "quota_left": {
        "en": "{remaining}/{limit} lookups left",
        "de": "{remaining}/{limit} Abfragen übrig",
    },
    "quota_check_failed": {
        "en": "Could not check the `/price` limit. Try again shortly.",
        "de": "Das `/price`-Limit konnte nicht geprüft werden. Versuch es gleich nochmal.",
    },
    "no_match_hint": {
        "en": "No English item name matches “{query}”. Try the autocomplete or an item ID.",
        "de": "Kein englischer Itemname passt zu „{query}“. Nutze die Vorschläge oder eine "
        "Item-ID.",
    },
    "no_history_hint": {
        "en": "No history for item `{item_id}` on {market}.",
        "de": "Keine Preisdaten für Item `{item_id}` auf {market}.",
    },
    "market_down_hint": {
        "en": "Auction House data is temporarily unavailable. Try again shortly.",
        "de": "Auktionshaus-Daten sind vorübergehend nicht verfügbar. Versuch es gleich nochmal.",
    },
    "broken_hint": {
        "en": "Could not build the price reply. Try again shortly.",
        "de": "Die Preisantwort konnte nicht erstellt werden. Versuch es gleich nochmal.",
    },
    "wrong_channel_hint": {
        "en": "Use `/price` in <#{channel}>.",
        "de": "Nutze `/price` in <#{channel}>.",
    },
    "not_enabled": {
        "en": "`/price` is not enabled on this server.",
        "de": "`/price` ist auf diesem Server nicht aktiviert.",
    },
    "stale_control_hint": {
        "en": "Run `/price` again.",
        "de": "Führe `/price` nochmal aus.",
    },
    "not_your_menu_hint": {
        "en": "Only the member who ran `/price` can choose here.",
        "de": "Nur wer `/price` ausgeführt hat, kann hier wählen.",
    },
    "invalid_options": {
        "en": "Invalid command options.",
        "de": "Ungültige Befehlsoptionen.",
    },
    "pick_prompt": {
        "en": "**{count} items** match “{query}”. Pick one:",
        "de": "**{count} Items** passen zu „{query}“. Wähle eins:",
    },
    "pick_more": {
        "en": "Showing the first {shown}. Type more of the name to narrow it down.",
        "de": "Die ersten {shown} werden angezeigt. Tippe mehr vom Namen, um einzugrenzen.",
    },
    "pick_placeholder": {
        "en": "Choose an item",
        "de": "Item auswählen",
    },
}


def language(locale: object) -> str:
    return GERMAN if isinstance(locale, str) and locale.startswith(GERMAN) else "en"


def text(key: str, locale: object = None, **values: object) -> str:
    return TEXT[key][language(locale)].format(**values)


def quip(kind: str, locale: object = None) -> str:
    return random.choice(QUIPS[kind][language(locale)])


def joke_reply(kind: str, hint: str, locale: object = None) -> str:
    """A one-line joke with the actual instruction as small subtext below it."""
    return f"{quip(kind, locale)}\n-# {hint}"


def search_egg(query: str, locale: object = None) -> str | None:
    egg = SEARCH_EGGS.get(" ".join(query.casefold().split()))
    return egg[language(locale)] if egg else None
