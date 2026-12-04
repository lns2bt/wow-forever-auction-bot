# WoW Forever Auction Bot

[![CI](https://github.com/lns2bt/wow-forever-auction-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/lns2bt/wow-forever-auction-bot/actions/workflows/ci.yml)

**Auction prices and charts in Discord for WoW Forever EU Horde PvP.** Look up an item by name or ID, share its price history, or estimate what a stack would cost. The bot runs on Discord's HTTP interactions, so it fits on Vercel Hobby without an always-on server.

![Landing page showing an example Arcanite Bar price card and chart](docs/preview.webp)

## Use `/price`

```text
/price item:Linen Cloth
/price item:12360 period:24h quantity:20
/price item:2589 view:Summary only private:True
```

| Option | What it does |
|---|---|
| `item` | English item name with autocomplete, or a numeric Blizzard item ID. |
| `period` | `24h`, `7d` (default), `14d`, or `30d` of hourly history. |
| `quantity` | Optional snapshot cost for 1–100,000 units, filling the lowest price levels first. |
| `view` | `Chart and summary` (default) or `Summary only`. |
| `private` | Show the result only to you. Replies are public by default. |

The card follows the Auction House website's quote header: item and market activity on the left, the latest lowest ask, next ask, gap and vendor bid on the right. It also shows listed supply and the number of inferred sales in 24 hours. Prices use `g`, `s`, and `c` for gold, silver, and copper (for example, `2g 65s 97c`). The trend compares the first and last available asks in the selected period. Gaps in the line chart represent missing asks or snapshots.

The Discord embed shows the linked item name, with the current price and period trend on one line. The item icon, colored prices, and chart appear below in the market card. `Summary only` keeps the compact quote header and drops the chart. The card uses [Inter](https://rsms.me/inter/), distributed under the [SIL Open Font License](auction_bot/fonts/OFL.txt).

Select **Explore** on a shared reply to open a private preview. In that preview, choose **24h**, **7d**, **14d**, **30d**, or **Market details** from one menu. Changing views updates the same private message and leaves the shared reply in place. **Market details** shows the median of the hourly lowest asks for the selected period, how the current ask compares, the listed supply, and inferred 24-hour sales.

Prices are per unit unless a total is shown. The order book exposes up to 60 price levels; if they cannot cover the requested quantity, the bot reports the shortfall instead of extrapolating. These are listing prices at the source snapshot, not sale prices or guaranteed fills.

Each member can submit **6 `/price` lookups per server in a rolling hour**, shared across channels. The bot replies privately with the next available time when the limit is reached. Autocomplete, Explore, and Market details do not count.

## Set channel access in Discord

Open **Server Settings → Integrations**, select the bot, and edit the permissions for `/price`. Disable **All Channels** and allow the channels where members should be able to run the command. Test with a regular member account: Discord administrators can still run commands in restricted channels.

Leave `DISCORD_CHANNEL_ID` unset (or set the server's `DISCORD_GUILDS` entry to `null`) to manage channel access entirely in Discord. A configured channel ID is an additional restriction to that channel and its threads.

## Deploy to Vercel

1. **Create a test Discord application.** In the [Developer Portal](https://discord.com/developers/applications), copy the **Application ID** and **Public Key** from **General Information**. In Discord, enable **Developer Mode** under **Settings → Advanced**, then copy the test **Server ID** and optionally the auction **Channel ID**.
2. **Install the app on the test server.** Configure **Guild Install** with `bot` and `applications.commands`, then open the install link. Give the app access to the auction channel, including **View Channel**, **Send Messages**, **Embed Links**, and **Attach Files**. For threads, grant **Send Messages in Threads**. No privileged intents or administrator permissions are needed.
3. **Import this repository into Vercel** using the FastAPI preset and repository root. Add the following production environment variables and deploy:

   | Variable | Required | Value |
   |---|---|---|
   | `DISCORD_APPLICATION_ID` | Yes | Application ID from the Discord Developer Portal. |
   | `DISCORD_PUBLIC_KEY` | Yes | Public Key from the same application. |
   | `DISCORD_GUILD_ID` | For a single server | Server ID where `/price` is allowed. Ignored when `DISCORD_GUILDS` is set. |
   | `DISCORD_CHANNEL_ID` | No | Additional restriction to this channel and its threads. |
   | `DISCORD_GUILDS` | For multiple servers | JSON map of server IDs to optional channel IDs. Use `null` to manage channels in Discord. |

4. **Connect Discord to the deployment.** Under **General Information**, set **Interactions Endpoint URL** to `https://YOUR-PROJECT.vercel.app/api/interactions`. Use the production URL; the endpoint must be reachable by Discord without a Vercel login. Discord will verify it with a signed ping.
5. **Register the command.** Locally, copy `.env.example` to `.env`. Fill in `DISCORD_APPLICATION_ID`, `DISCORD_GUILD_ID`, and `DISCORD_TOKEN` (from the application's **Bot** settings). With [uv](https://docs.astral.sh/uv/) installed, run:

   ```sh
   uv run --locked --env-file .env python -m auction_bot.register
   ```

   This creates or updates `/price` in that server. The token is only used for registration; the deployed handler does not need it. Re-run the command when the slash-command options change.
6. **Try the test server.** Use `/price item:Linen Cloth` and `/price item:2589 quantity:20 private:True`. The app can answer commands even if its Discord presence shows as offline.

### Add another Discord server

Install the same app on the new server. Set `DISCORD_GUILDS` locally and in Vercel, for example `DISCORD_GUILDS='{"111111111111111111":null,"222222222222222222":null}'` in `.env` (omit the outer single quotes in the Vercel UI). Redeploy and register `/price` on the new server with `uv run --locked --env-file .env python -m auction_bot.register --guild-id <server-id>`. Both servers use the same endpoint; Discord permissions and member quotas apply separately on each server.

## Development

```sh
uv sync --locked
uv run --locked uvicorn app:app --reload
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
```

The landing page and its sample chart are available at [localhost:8000](http://localhost:8000) without credentials. To load test-app settings for signed HTTP requests, run `uv run --locked --env-file .env uvicorn app:app --reload`.

| Path | Responsibility |
|---|---|
| `app.py` | Verifies signed Discord requests, handles autocomplete, and acknowledges `/price` before fetching data. |
| `auction_bot/` | Command options, Auction House client, price summaries, PNG charts, and Discord replies. |
| `site/` | Static landing page with an interactive sample chart; no live data calls. |
| `tests/` | HTTP interaction, caching, and price behavior checks using fixtures. |

## Data and hosting

[auctionhouse.tk.gg](https://auctionhouse.tk.gg/data/) provides the data for market [`eu-2-113`](https://auctionhouse.tk.gg/m/eu-2-113) from Blizzard's hourly snapshots. The bot reads on demand and shares cached catalog and item responses through Vercel Runtime Cache, with an in-process cache for warm instances and local development. Concurrent requests for the same data within an instance share a download. If autocomplete is still loading on a cold request, it returns an empty list rather than missing Discord's deadline; enter an ID or keep typing.

The bot also uses Runtime Cache to share quota history, with an in-process copy. No database or Redis setup is required. Quotas are best-effort on Vercel: simultaneous requests on different instances or early cache eviction can allow more than six lookups. A syntactically valid `/price` lookup counts once admitted, even if the market has no result.

This is an unofficial community project.

## Ideas for the next release

- **Price alerts:** Notify a member when an item's lowest ask crosses their target. Store each alert and remember the last triggered snapshot to avoid repeated pings.
- **Watchlist:** Give the guild a shortlist of crafting materials, consumables, or raid supplies to check together.
- **Market comparison:** Compare the same item on EU PvP Horde, Alliance, and Blackwater with a `compare` option. Make every market and snapshot explicit.
- **Sales context:** Add an optional view for 24-hour traded volume, with confirmed and estimated sales clearly labeled where the source provides both.
