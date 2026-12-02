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
import gzip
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
# Bets where at least two of these quote the same line and price it alike get highlighted.
AGREE_BOOKS = ["pinnacle", "circasports"]
# Also treated as sharp, and counted for agreement, on player props only.
PROP_SHARP_BOOKS = ["fanduel"]
# Books averaged in --consensus mode, for markets the sharp books do not post
# (college player props). Ten books, so still one region.
CONSENSUS_BOOKS = ["fanduel", "williamhill_us", "betmgm", "betrivers", "hardrockbet",
                   "betonlineag", "bovada", "prophetx", "rebet", "fliff"]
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
    "polymarket": "Polymarket", "rebet": "ReBet", "fliff": "Fliff",
}

SUSPECT_EDGE = 0.15

EXCHANGES = {"novig", "prophetx", "kalshi", "polymarket", "polymarket_us", "betopenly"}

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


DEVIG_METHODS = ("multiplicative", "power", "shin")
DEVIG = "multiplicative"  # set from --devig


def _bisect(func, low, high):
    """Root of an increasing-or-decreasing func on [low, high]."""
    rising = func(high) > func(low)
    for _ in range(60):
        mid = (low + high) / 2
        if (func(mid) > 0) == rising:
            high = mid
        else:
            low = mid
    return (low + high) / 2


def devig(prices, method=None):
    """No-vig probabilities for the decimal prices of one market's outcomes.

    multiplicative: scale every implied probability by the same factor.
    power: raise each to a common exponent, which takes more margin out of
        longshots than favourites.
    shin: Shin's model, which attributes the margin to informed bettors and
        also shades longshots more.
    """
    method = method or DEVIG
    implied = [1 / price for price in prices]
    total = sum(implied)
    if method == "power" and abs(total - 1) > 1e-9:
        k = _bisect(lambda k: sum(q ** k for q in implied) - 1, 0.2, 5.0)
        return [q ** k for q in implied]
    if method == "shin" and total > 1 + 1e-9:
        def shin(z):
            return [((z * z + 4 * (1 - z) * q * q / total) ** 0.5 - z) / (2 * (1 - z))
                    for q in implied]
        z = _bisect(lambda z: sum(shin(z)) - 1, 0.0, 0.5)
        return shin(z)
    return [q / total for q in implied]


def fair_probabilities(sides: dict, max_total: float = MAX_BOOK_TOTAL, method=None):
    """Strip the margin. Returns {side_key: probability} or None."""
    if len(sides) < 2:
        return None
    # A spread or total needs exactly two opposing sides at this line.
    points = {point for _, point in sides}
    if points != {None} and len(sides) != 2:
        return None
    total = sum(1 / price for price, _ in sides.values())
    if not MIN_BOOK_TOTAL <= total <= max_total:
        return None
    keys = list(sides)
    return dict(zip(keys, devig([sides[k][0] for k in keys], method)))


def is_prop(market_key: str) -> bool:
    return market_key.startswith(("player_", "batter_", "pitcher_"))


def sharp_sets(market_key, sharp_books, agree_books, prop_sharp):
    """(priority order, agreement set) of sharp books for one market."""
    extra = [b for b in prop_sharp if is_prop(market_key)]
    order = ([b for b in sharp_books if b not in EXCHANGES] + extra
             + [b for b in sharp_books if b in EXCHANGES])
    agree = list(agree_books) + extra if agree_books else []
    return list(dict.fromkeys(order + agree)), list(dict.fromkeys(agree))


def hold(sides: dict) -> float:
    """A two-sided market's margin: implied probabilities summed, minus 1."""
    return sum(1 / price for price, _ in sides.values()) - 1


def trust(row: dict):
    """Score 0-100 for how far to believe a row's edge, with a grade and reasons.

    A rule of thumb built from what the feed shows, not a calibrated
    probability: who set the fair price, how tight and fresh that price is,
    and whether the edge looks like a real gap or an artefact.
    """
    points, notes = 0, []

    # Who set the fair price (40)
    if row["sharp_book"] == "consensus":
        count = len(row["sharp_prices"])
        if row["agreed"]:
            points += min(25, 12 + 3 * (count - 3))
            notes.append(f"{count} books agree, no sharp book")
        else:
            points += 5
            notes.append(f"{count} books disagree, no sharp book")
    elif row["agreed"]:
        points += 40
        notes.append(" + ".join(name(b) for b in row["agree_with"]) + " agree")
    elif row["agree_gap"] is not None:
        points += 15
        notes.append(" and ".join(name(b) for b in row["sharp_seen"]) + " disagree")
    elif row["sharp_book"] in ("pinnacle", "circasports", *PROP_SHARP_BOOKS):
        points += 30
        notes.append(f"{name(row['sharp_book'])} only")
    else:
        points += 15
        notes.append(f"{name(row['sharp_book'])} only (exchange)")

    # How tight that price is (20)
    if row["sharp_book"] == "consensus":
        gap = row["agree_gap"] * 100
        points += 20 if gap <= 1 else 15 if gap <= 2 else 10 if gap <= 3 else 5 if gap <= 5 else 0
        if gap > 3:
            notes.append(f"books {gap:.0f} pts apart")
    else:
        margin = row["sharp_hold"] * 100
        points += (20 if margin <= 3 else 15 if margin <= 5 else 10 if margin <= 7
                   else 5 if margin <= 9 else 0)
        if margin > 7:
            notes.append(f"wide sharp market ({margin:.0f}% hold)")

    # How fresh it is (15)
    age = row["sharp_age_min"]
    points += 15 if age <= 5 else 12 if age <= 15 else 8 if age <= 30 else 4
    if age > 15:
        notes.append(f"line {age:.0f} min old")

    # Longshots and heavy favourites are where vig removal is least accurate (15)
    prob = row["fair_prob"]
    points += (15 if 0.35 <= prob <= 0.65 else 10 if 0.25 <= prob <= 0.75
               else 5 if 0.15 <= prob <= 0.85 else 0)
    if not 0.25 <= prob <= 0.75:
        notes.append("longshot" if prob < 0.25 else "heavy favourite")

    # Very large edges are more often stale or wrong prices than gifts (10)
    edge = row["edge"] * 100
    points += 10 if edge <= 6 else 6 if edge <= 10 else 3 if edge <= 15 else 0
    if edge > 10:
        notes.append("edge unusually large")

    # An exchange price may be a small resting order
    if row["book"] in EXCHANGES:
        points -= 15
        notes.append("exchange price, size unknown")

    # Past this size an "edge" is far more often a stale or mis-mapped price.
    # Still logged, so grading can show whether that holds.
    if edge > SUSPECT_EDGE * 100:
        points = min(points, 49)
        notes.append(f"over {SUSPECT_EDGE * 100:.0f}% edge: unverified")

    points = max(0, min(100, points))
    grade = "A" if points >= 80 else "B" if points >= 65 else "C" if points >= 50 else "D"
    return points, grade, "; ".join(notes)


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


def score_event(event: dict, sharp_books, other_books, now, max_age_min,
                agree_books=(), agree_tol=0.02, prop_sharp=(), exchange_max_age=10):
    """Yield one row per (bet side, other book) that the sharp side can price.

    When at least two books in the agreement set quote the bet at the same line
    and their no-vig probabilities are within agree_tol of each other, the row
    is marked as agreed and the fair price is the average of those books.
    Books in prop_sharp join the sharp and agreement sets for player props.
    An exchange only sets the fair price if its quote is under exchange_max_age
    minutes old: its prices carry no size and can be thin resting orders.
    """
    books = {b["key"]: book_groups(b) for b in event.get("bookmakers", [])}
    game = f"{event['away_team']} @ {event['home_team']}"
    start = parse_time(event["commence_time"])
    all_groups = set().union(*books.values()) if books else set()

    for gkey in all_groups:
        market_key, description, _ = gkey
        order, agree_set = sharp_sets(market_key, sharp_books, agree_books, prop_sharp)
        quotes = {}  # sharp book -> (sides, fair probabilities, age in minutes)
        for sharp in order:
            sides = books.get(sharp, {}).get(gkey)
            if not sides:
                continue
            age = max((now - parse_time(ts)).total_seconds() / 60
                      for _, ts in sides.values() if ts)
            limit = min(max_age_min, exchange_max_age) if sharp in EXCHANGES else max_age_min
            if age > limit:
                continue
            fair = fair_probabilities(sides)
            if fair:
                quotes[sharp] = (sides, fair, age)
        if not quotes:
            continue

        sharp = next(book for book in order if book in quotes)
        sides, fair, age = quotes[sharp]
        agreed, gap = False, None
        present = [book for book in agree_set if book in quotes]
        if len(present) >= 2:
            fairs = [quotes[book][1] for book in present]
            common = set.intersection(*(set(f) for f in fairs))
            if common:
                gap = max(max(f[side] for f in fairs) - min(f[side] for f in fairs)
                          for side in common)
                agreed = gap <= agree_tol
                if agreed:
                    fair = {side: sum(f[side] for f in fairs) / len(fairs) for side in common}
                    age = max(quotes[book][2] for book in present)

        for book in other_books:
            if book in quotes and (book == sharp or (agreed and book in present)):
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
                    "event_id": event["id"],
                    "sport_key": event["sport_key"],
                    "description": description,
                    "side": side[0],
                    "point": side[1],
                    "sharp_book": sharp,
                    "sharp_price": sides[side][0],
                    "sharp_prices": {b: quotes[b][0][side][0] for b in quotes
                                     if side in quotes[b][0]},
                    "agreed": agreed,
                    "agree_with": present if agreed else [],
                    "sharp_seen": present,
                    "agree_gap": gap,
                    "sharp_hold": (sum(hold(quotes[b][0]) for b in present) / len(present)
                                   if agreed else hold(sides)),
                    "sharp_age_min": age,
                    "fair_prob": prob,
                    "fair_price": 1 / prob,
                    "book": book,
                    "price": price,
                    "edge": prob * price - 1,
                }


def score_event_consensus(event: dict, books_list, now, max_age_min,
                          min_books=3, agree_tol=0.03):
    """Score each book against the no-vig average of every other book.

    Used where no sharp book posts the market. A row is marked as agreed when
    at least min_books other books quote the same line and their no-vig
    probabilities are within agree_tol of each other.
    """
    books = {b["key"]: book_groups(b) for b in event.get("bookmakers", [])
             if b["key"] in books_list}
    game = f"{event['away_team']} @ {event['home_team']}"
    start = parse_time(event["commence_time"])
    all_groups = set().union(*books.values()) if books else set()

    for gkey in all_groups:
        market_key, description, _ = gkey
        quotes = {}
        for book in books_list:
            sides = books.get(book, {}).get(gkey)
            if not sides:
                continue
            age = max((now - parse_time(ts)).total_seconds() / 60
                      for _, ts in sides.values() if ts)
            if age > max_age_min:
                continue
            fair = fair_probabilities(sides, max_total=1.15)
            if fair:
                quotes[book] = (sides, fair, age)

        for book, (sides, _, _) in quotes.items():
            others = {b: q for b, q in quotes.items() if b != book}
            if len(others) < min_books:
                continue
            for side, (price, _) in sides.items():
                probs = [q[1][side] for q in others.values() if side in q[1]]
                if len(probs) < min_books:
                    continue
                prob = sum(probs) / len(probs)
                gap = max(probs) - min(probs)
                yield {
                    "sport": event["sport_title"],
                    "start": start,
                    "game": game,
                    "bet": describe(market_key, description, side),
                    "market": market_key,
                    "event_id": event["id"],
                    "sport_key": event["sport_key"],
                    "description": description,
                    "side": side[0],
                    "point": side[1],
                    "sharp_book": "consensus",
                    "sharp_price": 1 / prob,
                    "sharp_prices": {b: q[0][side][0] for b, q in others.items()
                                     if side in q[0]},
                    "agreed": gap <= agree_tol,
                    "agree_with": [],
                    "sharp_seen": [],
                    "agree_gap": gap,
                    "sharp_age_min": max(q[2] for q in others.values()),
                    "fair_prob": prob,
                    "fair_price": 1 / prob,
                    "book": book,
                    "price": price,
                    "edge": prob * price - 1,
                }


def sharp_label(row, agree_books):
    """'Pinnacle -120 / Circa -118' for agreed rows, else the single source."""
    if row["sharp_book"] == "consensus":
        prices = sorted(row["sharp_prices"].values())
        return f"{len(prices)} books, {american(prices[0])} to {american(prices[-1])}"
    if row["agreed"]:
        return " / ".join(f"{name(b)} {american(row['sharp_prices'][b])}"
                          for b in row["agree_with"])
    return f"{name(row['sharp_book'])} {american(row['sharp_price'])}"


def fetch_events(client, args, sport, now):
    """Return events with odds attached for one sport, game lines and/or props."""
    sport_key = SPORTS[sport]
    bookmakers = ",".join(dict.fromkeys(args.sharp + args.agree + args.prop_sharp + args.books))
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


def print_table(rows, local_tz, agree_books):
    headers = ["", "Trust", "Edge", "Bet", "Game", "Start", "Book", "Price", "Sharp price", "Fair"]
    table = [[
        "AGREE" if r["agreed"] else "",
        f"{r['grade']} {r['trust']}",
        f"{r['edge'] * 100:+.1f}%",
        r["bet"][:54],
        r["game"][:40],
        r["start"].astimezone(local_tz).strftime("%a %H:%M"),
        name(r["book"]),
        american(r["price"]),
        sharp_label(r, agree_books),
        f"{american(r['fair_price'])} ({r['fair_prob'] * 100:.1f}%)",
    ] for r in rows]
    widths = [max(len(h), *(len(line[i]) for line in table)) for i, h in enumerate(headers)]
    color = sys.stdout.isatty()
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  ".join("-" * w for w in widths))
    for r, line in zip(rows, table):
        text = "  ".join(cell.ljust(w) for cell, w in zip(line, widths))
        print(f"\033[1;30;43m{text}\033[0m" if color and r["agreed"] else text)


def write_html(rows, path, generated, local_tz, agree_names):
    def cell(value, cls=""):
        return f'<td class="{cls}">{html.escape(str(value))}</td>'

    body = "\n".join(
        ('<tr class="agreed">' if r["agreed"] else "<tr>")
        + cell("Agree" if r["agreed"] else "", "tag")
        + f'<td><span class="grade g{r["grade"]}">{r["grade"]} {r["trust"]}</span></td>'
        + cell(f"{r['edge'] * 100:+.1f}%", "edge pos" if r["edge"] > 0 else "edge neg")
        + cell(r["bet"]) + cell(r["game"]) + cell(r["sport"])
        + cell(r["start"].astimezone(local_tz).strftime("%a %b %d %H:%M"))
        + cell(name(r["book"])) + cell(american(r["price"]), "num")
        + cell(sharp_label(r, None))
        + cell(f"{american(r['fair_price'])} ({r['fair_prob'] * 100:.1f}%)", "num")
        + cell(f"{r['sharp_age_min']:.0f} min", "num")
        + cell(r["why"], "why")
        + "</tr>"
        for r in rows
    )
    agreed_count = sum(r["agreed"] for r in rows)
    if agree_names:
        legend = (f"at least two of {agree_names} quote the same line and agree on the "
                  "fair price, and the other book is off.")
    else:
        legend = "the other books quote the same line and agree with each other, and this book is off."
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
  tr.agreed td {{ background: #fff3bf; }}
  .tag {{ font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: #8a6100; }}
  .swatch {{ display: inline-block; width: 12px; height: 12px; background: #fff3bf; border: 1px solid #d9b800; vertical-align: -1px; }}
  .grade {{ display: inline-block; min-width: 38px; padding: 1px 6px; border-radius: 4px; font-weight: 700; font-size: 12px; text-align: center; color: #fff; }}
  .gA {{ background: #0a7a33; }} .gB {{ background: #4d8f1f; }} .gC {{ background: #b07a00; }} .gD {{ background: #a33a32; }}
  .why {{ color: #666; font-size: 12px; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #161616; color: #e8e8e8; }} p {{ color: #aaa; }}
    table {{ background: #1e1e1e; }} th {{ background: #2a2a2a; }}
    th, td {{ border-color: #333; }} .pos {{ color: #4cc97a; }} .neg {{ color: #f28b82; }}
    tr.agreed td {{ background: #4a3d00; }} .tag {{ color: #ffd95a; }} .why {{ color: #aaa; }}
    .swatch {{ background: #4a3d00; border-color: #a88a00; }}
    input {{ background: #1e1e1e; color: inherit; border: 1px solid #444; }}
  }}
</style></head><body>
<h1>Sharp vs other books</h1>
<p>{len(rows)} prices, generated {html.escape(generated)}. Edge is the expected return per $1 staked if the fair price is right.</p>
<p>Trust (A to D, 0 to 100) rates how far to believe the edge: who set the fair price, how tight and fresh it is, and whether the edge looks real. It is a rule of thumb, not a win probability.</p>
<p><span class="swatch"></span> {agreed_count} highlighted: {html.escape(legend)}</p>
<input id="q" placeholder="Filter by team, player, book...">
<table id="t"><thead><tr>
<th></th><th>Trust</th><th>Edge</th><th>Bet</th><th>Game</th><th>Sport</th><th>Start</th><th>Book</th><th>Price</th>
<th>Sharp price</th><th>Fair price</th><th>Sharp line age</th><th>Why this trust score</th>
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


DEFAULT_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "picks.jsonl")


def pick_id(row: dict) -> str:
    return "|".join(str(row[k]) for k in
                    ("event_id", "market", "description", "side", "point", "book"))


def log_picks(rows, path, mode, now):
    """Append rows not already in the log. Returns how many were new.

    A pick is one bet at one book; only its first sighting is kept, so the
    logged price is the one on offer when the screen first flagged it.
    """
    seen = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            seen = {json.loads(line)["id"] for line in handle if line.strip()}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    added = 0
    with open(path, "a", encoding="utf-8") as handle:
        for row in rows:
            key = pick_id(row)
            if key in seen:
                continue
            seen.add(key)
            added += 1
            handle.write(json.dumps({
                "id": key,
                "logged_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "mode": mode,
                "event_id": row["event_id"],
                "sport_key": row["sport_key"],
                "sport": row["sport"],
                "game": row["game"],
                "start": row["start"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                "market": row["market"],
                "description": row["description"],
                "side": row["side"],
                "point": row["point"],
                "bet": row["bet"],
                "book": row["book"],
                "price": row["price"],
                "fair_prob": round(row["fair_prob"], 5),
                "edge": round(row["edge"], 5),
                "source": ("consensus" if mode == "consensus" else
                           " + ".join(name(b) for b in row["agree_with"]) + " agree"
                           if row["agreed"] else name(row["sharp_book"])),
                "agreed": row["agreed"],
                "trust": row["trust"],
                "grade": row["grade"],
                "devig": DEVIG,
                "sharp_hold": round(row["sharp_hold"], 4) if "sharp_hold" in row else None,
                "sharp_age_min": round(row["sharp_age_min"], 1),
                "agree_gap": (round(row["agree_gap"], 4)
                              if row["agree_gap"] is not None else None),
            }) + "\n")
    return added


def sharp_names(args) -> str:
    names = [name(b) for b in args.agree]
    names += [f"{name(b)} (props only)" for b in args.prop_sharp if b not in args.agree]
    return ", ".join(names)


DEFAULT_QUOTES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "quotes")


def snapshot_quotes(events, directory):
    """Save every book's over/under price on every prop line, one file per game.

    Unlike the pick log this keeps the prices that were not flagged too, so
    results.py can later check which books' prices matched what happened.
    Re-running replaces a game's file, so it holds the latest pull before the start.
    """
    os.makedirs(directory, exist_ok=True)
    saved = 0
    for event in events:
        rows = []
        for bookmaker in event.get("bookmakers", []):
            for gkey, sides in book_groups(bookmaker).items():
                market_key, player, point = gkey
                over, under = sides.get(("Over", point)), sides.get(("Under", point))
                if not is_prop(market_key) or not over or not under:
                    continue
                rows.append({"m": market_key, "p": player, "pt": point, "b": bookmaker["key"],
                             "o": over[0], "u": under[0], "t": over[1]})
        if not rows:
            continue
        saved += len(rows)
        with gzip.open(os.path.join(directory, event["id"] + ".json.gz"), "wt",
                       encoding="utf-8") as fh:
            json.dump({"event_id": event["id"], "sport_key": event["sport_key"],
                       "sport": event["sport_title"],
                       "game": f"{event['away_team']} @ {event['home_team']}",
                       "away": event["away_team"], "home": event["home_team"],
                       "start": event["commence_time"], "quotes": rows}, fh,
                      separators=(",", ":"))
    return saved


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
    parser.add_argument("--books", type=csv_list, default=None,
                        help=f"books to score (default {','.join(OTHER_BOOKS)}; with "
                             f"--consensus, {','.join(CONSENSUS_BOOKS)})")
    parser.add_argument("--hours", type=float, default=48,
                        help="only games starting within this many hours (default 48)")
    parser.add_argument("--min-edge", type=float, default=1.0,
                        help="smallest edge %% to show (default 1.0); use -100 for everything")
    parser.add_argument("--max-age", type=float, default=60,
                        help="ignore sharp lines older than this many minutes (default 60)")
    parser.add_argument("--consensus", action="store_true",
                        help="no sharp book: score each book against the no-vig average "
                             "of the others (for college props)")
    parser.add_argument("--min-books", type=int, default=3,
                        help="other books needed to form a consensus (default 3)")
    parser.add_argument("--agree", type=csv_list, default=AGREE_BOOKS,
                        help="highlight bets where these books quote the same line and "
                             f"agree on the fair price (default {','.join(AGREE_BOOKS)})")
    parser.add_argument("--prop-sharp", type=csv_list, default=PROP_SHARP_BOOKS,
                        help="books also treated as sharp on player props only "
                             f"(default {','.join(PROP_SHARP_BOOKS)}); pass '' for none")
    parser.add_argument("--agree-tol", type=float, default=None,
                        help="how close the no-vig probabilities must be, in percentage "
                             "points (default 2.0, or 3.0 with --consensus)")
    parser.add_argument("--agree-only", action="store_true",
                        help="show only the highlighted bets")
    parser.add_argument("--min-trust", type=int, default=0,
                        help="hide rows with a trust score below this (0-100, default 0)")
    parser.add_argument("--sort", choices=["edge", "trust"], default="edge",
                        help="edge: agreed rows first, then by edge (default); "
                             "trust: by trust score")
    parser.add_argument("--log", nargs="?", const=DEFAULT_LOG, metavar="FILE",
                        help="record the bets shown so clv.py can grade them against "
                             "the closing line (default file data/picks.jsonl)")
    parser.add_argument("--snapshot", nargs="?", const=DEFAULT_QUOTES, metavar="DIR",
                        help="save every book's price on every prop line so results.py can "
                             "check the books against what happened (default data/quotes)")
    parser.add_argument("--exchange-max-age", type=float, default=10,
                        help="an exchange (Novig, ProphetX) only sets the fair price if its "
                             "quote is newer than this many minutes (default 10)")
    parser.add_argument("--devig", choices=DEVIG_METHODS, default="multiplicative",
                        help="how to remove the margin (default multiplicative); "
                             "results.py report compares all three against results")
    parser.add_argument("--top", type=int, default=40, help="rows to print (default 40)")
    parser.add_argument("--html", metavar="FILE", help="also write a sortable HTML report")
    args = parser.parse_args(argv)

    global DEVIG
    DEVIG = args.devig
    if args.books is None:
        args.books = CONSENSUS_BOOKS if args.consensus else OTHER_BOOKS
    if args.agree_tol is None:
        args.agree_tol = 3.0 if args.consensus else 2.0
    if args.consensus:
        args.sharp, args.agree, args.prop_sharp = [], [], []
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

    snapshot_rows = 0
    for sport in args.sports:
        events = fetch_events(client, args, sport, now)
        event_count += len(events)
        if args.snapshot:
            snapshot_rows += snapshot_quotes(events, args.snapshot)
        for event in events:
            if args.consensus:
                scored = score_event_consensus(event, args.books, now, args.max_age,
                                               args.min_books, args.agree_tol / 100)
            else:
                scored = score_event(event, args.sharp, args.books, now, args.max_age,
                                     args.agree, args.agree_tol / 100, args.prop_sharp,
                                     args.exchange_max_age)
            for row in scored:
                rows.append(row)
                sharp_seen[row["sharp_book"]] += 1

    for row in rows:
        row["trust"], row["grade"], row["why"] = trust(row)
    if args.sort == "trust":
        rows.sort(key=lambda r: (r["trust"], r["edge"]), reverse=True)
    else:
        rows.sort(key=lambda r: (r["agreed"], r["edge"]), reverse=True)
    shown = [r for r in rows if r["edge"] * 100 >= args.min_edge
             and r["trust"] >= args.min_trust
             and (r["agreed"] or not args.agree_only)]
    agreed_all = sum(r["agreed"] for r in rows)
    agreed_shown = sum(r["agreed"] for r in shown)

    print(f"{event_count} games, {len(rows)} prices compared, "
          f"{len(shown)} at or above {args.min_edge:g}% edge.")
    if args.consensus:
        print(f"Fair price: no-vig average of the other books (at least {args.min_books}). "
              f"They agree within {args.agree_tol:g} points on {agreed_all} prices; "
              f"{agreed_shown} of them are at or above {args.min_edge:g}% edge.")
    elif sharp_seen:
        print("Fair price source: " + ", ".join(
            f"{name(book)} {count}" for book, count in sorted(sharp_seen.items(),
                                                              key=lambda kv: -kv[1])))
    if args.agree:
        print(f"At least two of {sharp_names(args)} agree on {agreed_all} of those "
              f"prices; {agreed_shown} of them are at or above {args.min_edge:g}% edge.")
    print(f"API credits used: {client.used}, remaining: {client.remaining}\n")
    if shown:
        if args.top > 0:
            print_table(shown[: args.top], local_tz, args.agree)
        if len(shown) > args.top:
            print(f"... {len(shown) - args.top} more (raise --top or use --html)")
    elif not rows:
        print("Not enough books quoted both sides of the same line for these games."
              if args.consensus else
              "No sharp book had a usable two-sided price for these games.")

    if args.log:
        added = log_picks(shown, args.log, "consensus" if args.consensus else "sharp", now)
        print(f"\nLogged {added} new picks to {args.log} ({len(shown) - added} already logged)")

    if args.snapshot:
        print(f"\nSaved {snapshot_rows} book prices to {args.snapshot}")

    if args.html:
        write_html(shown, args.html, now.astimezone(local_tz).strftime("%Y-%m-%d %H:%M %Z"),
                   local_tz, sharp_names(args) if args.agree else "")
        print(f"\nWrote {args.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
