#!/usr/bin/env python3
"""Grade logged picks against the closing line.

    python3 odds_screen.py --log      record the bets the screen flags
    python3 clv.py close              capture closing prices for games about to start
    python3 clv.py report             show how picks did against the close, by trust grade

Closing line value (CLV) for a pick is fair_probability_at_close * price_taken - 1:
the pick's expected return if the closing no-vig price is the truth. A pick
"beat the close" when that is above zero.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import odds_screen as screen

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CLOSES = "closes.jsonl"


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def closing_fair(event, pick, now, args):
    """Return (probability, source) for the pick's side at this snapshot, or (None, reason)."""
    books = {b["key"]: screen.book_groups(b) for b in event.get("bookmakers", [])}
    point = pick["point"]
    gkey = (pick["market"], pick["description"], abs(point) if point is not None else None)
    side = (pick["side"], point)

    def fair_for(book, max_total=screen.MAX_BOOK_TOTAL):
        sides = books.get(book, {}).get(gkey)
        fair = (screen.fair_probabilities(sides, max_total, pick.get("devig"))
                if sides else None)
        return fair.get(side) if fair else None

    if pick["mode"] == "consensus":
        probs = [p for b in screen.CONSENSUS_BOOKS if b != pick["book"]
                 for p in [fair_for(b, 1.15)] if p is not None]
        if len(probs) < args.min_books:
            return None, "too few books at this line"
        return sum(probs) / len(probs), f"{len(probs)} books"

    # Same rule as the screen, minus the pick's own book so it cannot grade itself.
    order, agree_set = screen.sharp_sets(pick["market"], screen.SHARP_BOOKS,
                                         screen.AGREE_BOOKS, screen.PROP_SHARP_BOOKS)
    present = {b: p for b in agree_set if b != pick["book"]
               for p in [fair_for(b)] if p is not None}
    if len(present) >= 2 and max(present.values()) - min(present.values()) <= 0.02:
        return (sum(present.values()) / len(present),
                " + ".join(screen.name(b) for b in present) + " agree")
    for book in order:
        if book == pick["book"]:
            continue
        prob = fair_for(book)
        if prob is not None:
            return prob, screen.name(book)
    return None, "no sharp price at this line"


def book_price(event, pick):
    """The pick's own book's price on the same bet at this snapshot, if still offered."""
    for bookmaker in event.get("bookmakers", []):
        if bookmaker["key"] != pick["book"]:
            continue
        for market in bookmaker.get("markets", []):
            if market["key"] != pick["market"]:
                continue
            for outcome in market.get("outcomes", []):
                if (outcome["name"] == pick["side"] and outcome.get("point") == pick["point"]
                        and (outcome.get("description") or "") == pick["description"]):
                    return outcome.get("price")
    return None


def cmd_close(args):
    picks = read_jsonl(args.log)
    closes_path = os.path.join(os.path.dirname(args.log), CLOSES)
    done = {c["id"] for c in read_jsonl(closes_path)}
    open_picks = [p for p in picks if p["id"] not in done]
    if not open_picks:
        print("No picks waiting for a closing price.")
        return 0

    now = datetime.now(timezone.utc)
    by_event = defaultdict(list)
    for pick in open_picks:
        by_event[pick["event_id"]].append(pick)

    key = os.environ.get("ODDS_API_KEY")
    if not key:
        raise SystemExit("set ODDS_API_KEY to your key from the-odds-api.com")
    client = screen.Client(key)
    graded = unmatched = waiting = missed = 0

    for event_id, group in by_event.items():
        start = screen.parse_time(group[0]["start"])
        minutes = (start - now).total_seconds() / 60
        if minutes > args.within:
            waiting += len(group)
            continue
        started = minutes <= 0
        if started and not args.historical:
            missed += len(group)
            continue

        markets = sorted({p["market"] for p in group})
        wanted = (set(screen.SHARP_BOOKS) | set(screen.AGREE_BOOKS)
                  | set(screen.PROP_SHARP_BOOKS)
                  if any(p["mode"] == "sharp" for p in group) else set())
        if any(p["mode"] == "consensus" for p in group):
            wanted |= set(screen.CONSENSUS_BOOKS)
        wanted |= {p["book"] for p in group}
        params = dict(bookmakers=",".join(sorted(wanted)), markets=",".join(markets),
                      oddsFormat="decimal")
        sport = group[0]["sport_key"]
        if started:
            # Last snapshot before the game started. Billed at 10x a live pull.
            snapshot = (start - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            reply = client.get(f"/historical/sports/{sport}/events/{event_id}/odds",
                               date=snapshot, **params)
            event, taken_at, how = reply["data"], reply["timestamp"], "historical"
        else:
            event = client.get(f"/sports/{sport}/events/{event_id}/odds", **params)
            taken_at, how = now.strftime("%Y-%m-%dT%H:%M:%SZ"), "live"

        with open(closes_path, "a", encoding="utf-8") as handle:
            for pick in group:
                prob, source = closing_fair(event, pick, now, args)
                record = {
                    "id": pick["id"],
                    "closed_at": taken_at,
                    "minutes_before_start": round(
                        (start - screen.parse_time(taken_at)).total_seconds() / 60, 1),
                    "method": how,
                    "close_prob": round(prob, 5) if prob is not None else None,
                    "close_source": source,
                    "book_close_price": book_price(event, pick),
                    "clv": round(prob * pick["price"] - 1, 5) if prob is not None else None,
                }
                handle.write(json.dumps(record) + "\n")
                if prob is None:
                    unmatched += 1
                else:
                    graded += 1

    print(f"Graded {graded} picks against the close; {unmatched} had no comparable closing "
          f"price (the line moved or was pulled).")
    if waiting:
        print(f"{waiting} picks are for games more than {args.within:g} minutes away.")
    if missed:
        print(f"{missed} picks are for games that already started. Re-run with --historical "
              f"to fetch their closing prices at 10x the credit cost.")
    print(f"API credits used: {client.used}, remaining: {client.remaining}")
    return 0


def unique_bets(rows):
    """One row per bet, at the best price logged. The same bet flagged at four
    books is one opinion, not four independent ones."""
    best = {}
    for row in rows:
        key = (row["event_id"], row["market"], row["description"], row["side"], row["point"])
        if key not in best or row["price"] > best[key]["price"]:
            best[key] = row
    return list(best.values())


def bucket(value, edges, unit="%"):
    """Label like '3-6%' for the range value falls in. edges are ascending."""
    if value is None:
        return None
    previous = None
    for index, edge in enumerate(edges):
        if value <= edge:
            label = f"up to {edge:g}{unit}" if previous is None else f"{previous:g}-{edge:g}{unit}"
            return f"{index + 1}. {label}"
        previous = edge
    return f"{len(edges) + 1}. over {edges[-1]:g}{unit}"


FACTORS = [
    ("By edge when flagged", "Edge", lambda r: bucket(r["edge"] * 100, [3, 6, 10, 15])),
    ("By fair probability", "Fair prob", lambda r: bucket(r["fair_prob"] * 100, [25, 35, 65, 75])),
    ("By sharp market hold", "Hold",
     lambda r: bucket(r["sharp_hold"] * 100 if r.get("sharp_hold") is not None else None,
                      [3, 5, 7])),
    ("By sharp line age when flagged", "Age",
     lambda r: bucket(r.get("sharp_age_min"), [5, 15, 30], " min")),
]


def summarise(rows, label_of):
    groups = defaultdict(list)
    for row in rows:
        label = label_of(row)
        if label is not None:
            groups[label].append(row)
    out = []
    for label in sorted(groups):
        items = groups[label]
        clv = [r["clv"] for r in items]
        out.append([
            str(label),
            str(len(items)),
            f"{sum(r['edge'] for r in items) / len(items) * 100:+.1f}%",
            f"{sum(clv) / len(clv) * 100:+.1f}%",
            f"{sum(c > 0 for c in clv) / len(clv) * 100:.0f}%",
        ])
    return out


def print_block(title, headers, table):
    widths = [max(len(h), *(len(line[i]) for line in table)) for i, h in enumerate(headers)]
    print(title)
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  ".join("-" * w for w in widths))
    for line in table:
        print("  ".join(cell.ljust(w) for cell, w in zip(line, widths)))
    print()


def cmd_report(args):
    picks = {p["id"]: p for p in read_jsonl(args.log)}
    closes = {c["id"]: c for c in read_jsonl(os.path.join(os.path.dirname(args.log), CLOSES))}
    rows, unmatched = [], 0
    for key, close in closes.items():
        if key not in picks:
            continue
        if close["clv"] is None:
            unmatched += 1
            continue
        if close["minutes_before_start"] > args.max_minutes:
            continue
        rows.append({**picks[key], **close})

    print(f"{len(picks)} picks logged, {len(closes)} checked at the close, "
          f"{len(rows)} graded, {unmatched} with no comparable closing price.\n")
    if not rows:
        print("Nothing graded yet. Run `clv.py close` shortly before games start.")
        return 0

    single = unique_bets(rows)
    print(f"{len(single)} distinct bets (the same bet at several books counted once, "
          "at its best price).\n")
    headers = ["", "Bets", "Avg edge when flagged", "Avg CLV", "Beat the close"]
    print_block("By trust grade", ["Grade"] + headers[1:],
                summarise(single, lambda r: r["grade"]))
    print_block("By fair-price source", ["Source"] + headers[1:],
                summarise(single, lambda r: screen.name(r["source"])))
    print_block("By book (every pick at that book)", ["Book"] + headers[1:],
                summarise(rows, lambda r: screen.name(r["book"])))
    print_block("By sport", ["Sport"] + headers[1:], summarise(single, lambda r: r["sport"]))
    if args.factors:
        for title, first, label_of in FACTORS:
            table = summarise(single, label_of)
            if table:
                print_block(title, [first] + headers[1:], table)
    if len(rows) < 200:
        print(f"Only {len(rows)} graded picks so far: treat these numbers as noise until "
              "there are a few hundred per grade.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--log", default=screen.DEFAULT_LOG, metavar="FILE",
                        help="picks file written by odds_screen.py --log")
    sub = parser.add_subparsers(dest="command", required=True)

    close = sub.add_parser("close", help="capture closing prices for games about to start")
    close.add_argument("--within", type=float, default=30,
                       help="grade games starting within this many minutes (default 30)")
    close.add_argument("--historical", action="store_true",
                       help="also fetch closes for games already started (10x credit cost)")
    close.add_argument("--min-books", type=int, default=3,
                       help="books needed for a consensus close (default 3)")
    close.set_defaults(run=cmd_close)

    report = sub.add_parser("report", help="summarise CLV by trust grade, source, book, sport")
    report.add_argument("--max-minutes", type=float, default=90,
                        help="ignore closes captured earlier than this before the start "
                             "(default 90)")
    report.add_argument("--factors", action="store_true",
                        help="also break CLV down by each trust-score factor")
    report.set_defaults(run=cmd_report)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
