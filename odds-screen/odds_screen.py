#!/usr/bin/env python3
"""Compare sharp sportsbook prices against other books and rank the edges.

For every bet, the sharp book's two-sided price is stripped of its margin to
get a fair probability. Every other book's price on the same bet is then
scored as expected value: edge = fair_probability * decimal_odds - 1.

Data comes from The Odds API (https://the-odds-api.com). Set ODDS_API_KEY to
your key. Standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

API = "https://api.the-odds-api.com/v4"

SPORTS = {
    "nfl": "americanfootball_nfl",
    "ncaaf": "americanfootball_ncaaf",
    "nba": "basketball_nba",
    "ncaab": "basketball_ncaab",
    "mlb": "baseball_mlb",
    "nhl": "icehockey_nhl",
}

# Tried in this order; the first one quoting both sides of a bet sets the fair price.
SHARP_BOOKS = ["pinnacle", "circasports", "novig", "prophetx"]
# Sharp + other books together stay at 10, which the API bills as one region.
OTHER_BOOKS = ["draftkings", "fanduel", "betmgm", "williamhill_us", "fanatics", "espnbet"]

GAME_MARKETS = ["h2h", "spreads", "totals"]

PROP_MARKETS = {
    "nfl": ["player_pass_yds", "player_pass_tds", "player_pass_completions",
            "player_pass_attempts", "player_pass_interceptions", "player_rush_yds",
            "player_rush_attempts", "player_reception_yds", "player_receptions"],
    "ncaaf": ["player_pass_yds", "player_pass_tds", "player_rush_yds",
              "player_reception_yds", "player_receptions"],
    "nba": ["player_points", "player_rebounds", "player_assists", "player_threes",
            "player_points_rebounds_assists", "player_points_rebounds",
            "player_points_assists", "player_rebounds_assists", "player_blocks",
            "player_steals"],
    "ncaab": ["player_points", "player_rebounds", "player_assists", "player_threes"],
    "mlb": ["pitcher_strikeouts", "pitcher_outs", "batter_hits", "batter_total_bases",
            "batter_rbis", "batter_runs_scored"],
    "nhl": ["player_points", "player_shots_on_goal", "player_assists", "player_goals",
            "player_total_saves"],
}

BOOK_NAMES = {
    "pinnacle": "Pinnacle", "circasports": "Circa", "novig": "Novig",
    "prophetx": "ProphetX", "draftkings": "DraftKings", "fanduel": "FanDuel",
    "betmgm": "BetMGM", "williamhill_us": "Caesars", "fanatics": "Fanatics",
    "espnbet": "theScore Bet", "betrivers": "BetRivers", "hardrockbet": "Hard Rock",
    "betonlineag": "BetOnline", "bovada": "Bovada", "kalshi": "Kalshi",
    "polymarket": "Polymarket",
}

# A two-sided market whose implied probabilities sum outside this range is
# treated as broken or illiquid rather than as a fair-price reference.
MIN_BOOK_TOTAL, MAX_BOOK_TOTAL = 0.97, 1.12


class Client:
    def __init__(self, key: str):
        self.key = key
        self.used = 0
        self.remaining = None

    def get(self, path: str, **params):
        url = f"{API}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"x-api-key": self.key})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                self.used += int(resp.headers.get("x-requests-last") or 0)
                self.remaining = resp.headers.get("x-requests-remaining", self.remaining)
                return json.load(resp)
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", "replace")
            try:
                message = json.loads(body).get("message", body)
            except ValueError:
                message = body
            raise SystemExit(f"The Odds API returned {err.code} for {path}: {message}")


def american(decimal_odds: float) -> str:
    if decimal_odds >= 2:
        return f"+{round((decimal_odds - 1) * 100)}"
    return f"-{round(100 / (decimal_odds - 1))}"


def parse_time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def group_key(market_key: str, outcome: dict):
    """Outcomes sharing a key are the opposing sides of one bet."""
    point = outcome.get("point")
    return (market_key, outcome.get("description") or "",
            abs(point) if point is not None else None)


def side_key(outcome: dict):
    return (outcome["name"], outcome.get("point"))


def book_groups(bookmaker: dict):
    """{group_key: {side_key: (decimal_price, last_update)}} for one book."""
    groups = defaultdict(dict)
    for market in bookmaker.get("markets", []):
        updated = market.get("last_update") or bookmaker.get("last_update")
        for outcome in market.get("outcomes", []):
            price = outcome.get("price")
            if not price or price <= 1:
                continue
            groups[group_key(market["key"], outcome)][side_key(outcome)] = (price, updated)
    return groups


def fair_probabilities(sides: dict):
    """Strip the margin proportionally. Returns {side_key: probability} or None."""
    if len(sides) < 2:
        return None
    # A spread or total needs exactly two opposing sides at this line.
    points = {point for _, point in sides}
    if points != {None} and len(sides) != 2:
        return None
    total = sum(1 / price for price, _ in sides.values())
    if not MIN_BOOK_TOTAL <= total <= MAX_BOOK_TOTAL:
        return None
    return {side: (1 / price) / total for side, (price, _) in sides.items()}


def describe(market_key: str, description: str, side) -> str:
    name, point = side
    if market_key == "h2h":
        return f"{name} ML"
    if market_key == "spreads":
        return f"{name} {point:+g}"
    if market_key == "totals":
        return f"{name} {point:g}"
    label = market_key.removeprefix("player_").removeprefix("batter_").removeprefix("pitcher_").replace("_", " ")
    line = f" {point:g}" if point is not None else ""
    return f"{description} {name}{line} {label}".strip()


def score_event(event: dict, sharp_books, other_books, now, max_age_min):
    """Yield one row per (bet side, other book) that the sharp side can price."""
    books = {b["key"]: book_groups(b) for b in event.get("bookmakers", [])}
    game = f"{event['away_team']} @ {event['home_team']}"
    start = parse_time(event["commence_time"])
    all_groups = set().union(*books.values()) if books else set()

    for gkey in all_groups:
        market_key, description, _ = gkey
        for sharp in sharp_books:
            sides = books.get(sharp, {}).get(gkey)
            if not sides:
                continue
            age = max((now - parse_time(ts)).total_seconds() / 60
                      for _, ts in sides.values() if ts)
            if age > max_age_min:
                continue
            fair = fair_probabilities(sides)
            if fair:
                break
        else:
            continue

        for book in other_books:
            if book == sharp:
                continue
            for side, (price, _) in books.get(book, {}).get(gkey, {}).items():
                prob = fair.get(side)
                if prob is None:
                    continue
                yield {
                    "sport": event["sport_title"],
                    "start": start,
                    "game": game,
                    "bet": describe(market_key, description, side),
                    "market": market_key,
                    "sharp_book": sharp,
                    "sharp_price": sides[side][0],
                    "sharp_age_min": age,
                    "fair_prob": prob,
                    "fair_price": 1 / prob,
                    "book": book,
                    "price": price,
                    "edge": prob * price - 1,
                }


def fetch_events(client, args, sport, now):
    """Return events with odds attached for one sport, game lines and/or props."""
    sport_key = SPORTS[sport]
    bookmakers = ",".join(args.sharp + args.books)
    window = {
        "commenceTimeFrom": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commenceTimeTo": (now + timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    events = {}

    if args.lines and args.markets:
        for event in client.get(f"/sports/{sport_key}/odds", bookmakers=bookmakers,
                                markets=",".join(args.markets), oddsFormat="decimal",
                                **window):
            events[event["id"]] = event

    if args.props:
        prop_markets = args.prop_markets or PROP_MARKETS[sport]
        listing = client.get(f"/sports/{sport_key}/events", **window)
        listing.sort(key=lambda e: e["commence_time"])
        for stub in listing[: args.max_events]:
            detail = client.get(f"/sports/{sport_key}/events/{stub['id']}/odds",
                                bookmakers=bookmakers, markets=",".join(prop_markets),
                                oddsFormat="decimal")
            if stub["id"] in events:
                merged = {b["key"]: b for b in events[stub["id"]]["bookmakers"]}
                for book in detail.get("bookmakers", []):
                    if book["key"] in merged:
                        merged[book["key"]]["markets"] += book["markets"]
                    else:
                        merged[book["key"]] = book
                events[stub["id"]]["bookmakers"] = list(merged.values())
            else:
                events[stub["id"]] = detail
    return list(events.values())


def name(book: str) -> str:
    return BOOK_NAMES.get(book, book)


def print_table(rows, local_tz):
    headers = ["Edge", "Bet", "Game", "Start", "Book", "Price", "Sharp", "Sharp price", "Fair"]
    table = [[
        f"{r['edge'] * 100:+.1f}%",
        r["bet"][:54],
        r["game"][:40],
        r["start"].astimezone(local_tz).strftime("%a %H:%M"),
        name(r["book"]),
        american(r["price"]),
        name(r["sharp_book"]),
        american(r["sharp_price"]),
        f"{american(r['fair_price'])} ({r['fair_prob'] * 100:.1f}%)",
    ] for r in rows]
    widths = [max(len(h), *(len(line[i]) for line in table)) for i, h in enumerate(headers)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  ".join("-" * w for w in widths))
    for line in table:
        print("  ".join(cell.ljust(w) for cell, w in zip(line, widths)))


def write_html(rows, path, generated, local_tz):
    def cell(value, cls=""):
        return f'<td class="{cls}">{html.escape(str(value))}</td>'

    body = "\n".join(
        "<tr>"
        + cell(f"{r['edge'] * 100:+.1f}%", "edge pos" if r["edge"] > 0 else "edge neg")
        + cell(r["bet"]) + cell(r["game"]) + cell(r["sport"])
        + cell(r["start"].astimezone(local_tz).strftime("%a %b %d %H:%M"))
        + cell(name(r["book"])) + cell(american(r["price"]), "num")
        + cell(name(r["sharp_book"])) + cell(american(r["sharp_price"]), "num")
        + cell(f"{american(r['fair_price'])} ({r['fair_prob'] * 100:.1f}%)", "num")
        + cell(f"{r['sharp_age_min']:.0f} min", "num")
        + "</tr>"
        for r in rows
    )
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sharp vs other books</title>
<style>
  body {{ font: 14px/1.4 system-ui, sans-serif; margin: 24px; color: #1a1a1a; background: #fafafa; }}
  h1 {{ font-size: 20px; margin: 0 0 4px; }}
  p {{ color: #555; margin: 0 0 16px; }}
  input {{ padding: 6px 10px; width: 280px; margin-bottom: 12px; font: inherit; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff; }}
  th, td {{ padding: 6px 10px; border-bottom: 1px solid #e5e5e5; text-align: left; white-space: nowrap; }}
  th {{ background: #f0f0f0; position: sticky; top: 0; cursor: pointer; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .edge {{ font-weight: 600; text-align: right; }}
  .pos {{ color: #0a7a33; }} .neg {{ color: #b3261e; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #161616; color: #e8e8e8; }} p {{ color: #aaa; }}
    table {{ background: #1e1e1e; }} th {{ background: #2a2a2a; }}
    th, td {{ border-color: #333; }} .pos {{ color: #4cc97a; }} .neg {{ color: #f28b82; }}
    input {{ background: #1e1e1e; color: inherit; border: 1px solid #444; }}
  }}
</style></head><body>
<h1>Sharp vs other books</h1>
<p>{len(rows)} prices, generated {html.escape(generated)}. Edge is the expected return per $1 staked if the sharp book's no-vig price is right.</p>
<input id="q" placeholder="Filter by team, player, book...">
<table id="t"><thead><tr>
<th>Edge</th><th>Bet</th><th>Game</th><th>Sport</th><th>Start</th><th>Book</th><th>Price</th>
<th>Sharp book</th><th>Sharp price</th><th>Fair price</th><th>Sharp line age</th>
</tr></thead><tbody>
{body}
</tbody></table>
<script>
  const rows = [...document.querySelectorAll('#t tbody tr')];
  document.getElementById('q').addEventListener('input', e => {{
    const q = e.target.value.toLowerCase();
    rows.forEach(r => r.style.display = r.textContent.toLowerCase().includes(q) ? '' : 'none');
  }});
</script>
</body></html>
"""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(page)


def csv_list(value: str):
    return [item.strip() for item in value.split(",") if item.strip()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sports", type=csv_list, default=["nfl", "nba"],
                        help=f"comma list from: {', '.join(SPORTS)} (default nfl,nba)")
    parser.add_argument("--lines", action="store_true",
                        help="also pull game lines (moneyline, spread, total)")
    parser.add_argument("--markets", type=csv_list, default=GAME_MARKETS,
                        help="game markets used with --lines (default h2h,spreads,totals)")
    parser.add_argument("--no-props", dest="props", action="store_false",
                        help="skip player props")
    parser.add_argument("--prop-markets", type=csv_list, default=None,
                        help="override the default prop types for every sport")
    parser.add_argument("--max-events", type=int, default=10,
                        help="games per sport to pull props for, soonest first (default 10)")
    parser.add_argument("--sharp", type=csv_list, default=SHARP_BOOKS,
                        help=f"sharp books in priority order (default {','.join(SHARP_BOOKS)})")
    parser.add_argument("--books", type=csv_list, default=OTHER_BOOKS,
                        help=f"books to score (default {','.join(OTHER_BOOKS)})")
    parser.add_argument("--hours", type=float, default=48,
                        help="only games starting within this many hours (default 48)")
    parser.add_argument("--min-edge", type=float, default=1.0,
                        help="smallest edge %% to show (default 1.0); use -100 for everything")
    parser.add_argument("--max-age", type=float, default=60,
                        help="ignore sharp lines older than this many minutes (default 60)")
    parser.add_argument("--top", type=int, default=40, help="rows to print (default 40)")
    parser.add_argument("--html", metavar="FILE", help="also write a sortable HTML report")
    args = parser.parse_args(argv)

    if not args.lines and not args.props:
        parser.error("nothing to pull: --no-props needs --lines")
    unknown = [s for s in args.sports if s not in SPORTS]
    if unknown:
        parser.error(f"unknown sport(s): {', '.join(unknown)}")
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        parser.error("set ODDS_API_KEY to your key from the-odds-api.com")

    client = Client(key)
    now = datetime.now(timezone.utc)
    local_tz = datetime.now().astimezone().tzinfo
    rows, event_count, sharp_seen = [], 0, defaultdict(int)

    for sport in args.sports:
        events = fetch_events(client, args, sport, now)
        event_count += len(events)
        for event in events:
            for row in score_event(event, args.sharp, args.books, now, args.max_age):
                rows.append(row)
                sharp_seen[row["sharp_book"]] += 1

    rows.sort(key=lambda r: r["edge"], reverse=True)
    shown = [r for r in rows if r["edge"] * 100 >= args.min_edge]

    print(f"{event_count} games, {len(rows)} prices compared, "
          f"{len(shown)} at or above {args.min_edge:g}% edge.")
    if sharp_seen:
        print("Fair price source: " + ", ".join(
            f"{name(book)} {count}" for book, count in sorted(sharp_seen.items(),
                                                              key=lambda kv: -kv[1])))
    print(f"API credits used: {client.used}, remaining: {client.remaining}\n")
    if shown:
        print_table(shown[: args.top], local_tz)
        if len(shown) > args.top:
            print(f"... {len(shown) - args.top} more (raise --top or use --html)")
    elif not rows:
        print("No sharp book had a usable two-sided price for these games.")

    if args.html:
        write_html(shown, args.html, now.astimezone(local_tz).strftime("%Y-%m-%d %H:%M %Z"),
                   local_tz)
        print(f"\nWrote {args.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
