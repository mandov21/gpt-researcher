#!/usr/bin/env python3
"""Grade logged picks and book prices against what actually happened.

    python3 results.py fetch     pull final box scores for finished games
    python3 results.py report    win/loss by trust grade, and how each book's prices held up

Box scores come from ESPN's public scoreboard data (no key needed): NBA, college
basketball, NFL, college football and NHL.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import re
import sys
import unicodedata
import urllib.request
from collections import defaultdict
from difflib import SequenceMatcher
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import odds_screen as screen
from clv import CLOSES, FACTORS, print_block, read_jsonl, unique_bets

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
# sport key -> (ESPN path, extra scoreboard query, box score layout)
ESPN_SPORTS = {
    "basketball_nba": ("basketball/nba", "", "basketball"),
    "basketball_ncaab": ("basketball/mens-college-basketball", "&groups=50&limit=500",
                         "basketball"),
    "americanfootball_nfl": ("football/nfl", "", "football"),
    "americanfootball_ncaaf": ("football/college-football", "&groups=80&limit=500", "football"),
    "icehockey_nhl": ("hockey/nhl", "", "hockey"),
}
RESULTS = "results.jsonl"
EASTERN = ZoneInfo("America/New_York")

# Box score layout -> prop market -> box score numbers to add up.
STAT_COLUMNS = {
    "basketball": {
        "player_points": ["PTS"],
        "player_rebounds": ["REB"],
        "player_assists": ["AST"],
        "player_threes": ["3PM"],
        "player_blocks": ["BLK"],
        "player_steals": ["STL"],
        "player_points_rebounds_assists": ["PTS", "REB", "AST"],
        "player_points_rebounds": ["PTS", "REB"],
        "player_points_assists": ["PTS", "AST"],
        "player_rebounds_assists": ["REB", "AST"],
    },
    "football": {
        "player_pass_yds": ["pass_yds"],
        "player_pass_tds": ["pass_td"],
        "player_pass_completions": ["pass_cmp"],
        "player_pass_attempts": ["pass_att"],
        "player_pass_interceptions": ["pass_int"],
        "player_rush_yds": ["rush_yds"],
        "player_rush_attempts": ["rush_att"],
        "player_reception_yds": ["rec_yds"],
        "player_receptions": ["rec"],
    },
    "hockey": {
        "player_points": ["G", "A"],
        "player_goals": ["G"],
        "player_assists": ["A"],
        "player_shots_on_goal": ["S"],
        "player_total_saves": ["SV"],
    },
}

# Football box score category -> {ESPN column: our stat name}
FOOTBALL_COLUMNS = {
    "passing": {"YDS": "pass_yds", "TD": "pass_td", "INT": "pass_int"},
    "rushing": {"YDS": "rush_yds", "CAR": "rush_att"},
    "receiving": {"YDS": "rec_yds", "REC": "rec"},
}


def norm(player: str) -> str:
    """'Nikola Jokić' and 'Kelly Oubre Jr.' -> 'nikola jokic', 'kelly oubre'."""
    text = unicodedata.normalize("NFKD", player).encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z ]", "", text.lower().replace("-", " ")).split()
    return " ".join(w for w in words if w not in {"jr", "sr", "ii", "iii", "iv", "v"})


def espn(path: str):
    request = urllib.request.Request(f"{ESPN}/{path}", headers={"User-Agent": "odds-screen"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.load(reply)


def load_quotes(directory):
    games = []
    for path in glob.glob(os.path.join(directory, "*.json.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            games.append(json.load(handle))
    return games


def team_key(team: str) -> str:
    text = unicodedata.normalize("NFKD", team).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9 ]", " ", text.replace("&", ""))
    swaps = {"state": "st", "saint": "st", "university": "", "univ": ""}
    return " ".join(swaps.get(w, w) for w in text.split()).strip()


def team_score(odds_name: str, espn_team: dict) -> float:
    """How well an odds-feed team name matches an ESPN team, 0 to 1."""
    nickname = espn_team.get("name", "")
    candidates = {espn_team.get("displayName", ""),
                  f"{espn_team.get('shortDisplayName', '')} {nickname}",
                  f"{espn_team.get('location', '')} {nickname}",
                  f"{espn_team.get('abbreviation', '')} {nickname}"}
    target = team_key(odds_name)
    return max(SequenceMatcher(None, target, team_key(c)).ratio() for c in candidates)


def find_game(board, away, home):
    """The scoreboard game for these two teams, or None. Names differ between
    the feeds for colleges ('Miss Valley St' vs 'Mississippi Valley State')."""
    best, best_score, runner_up = None, 0.0, 0.0
    for game in board.get("events", []):
        teams = [c["team"] for c in game["competitions"][0]["competitors"]]
        if len(teams) != 2:
            continue
        scores = [(team_score(away, teams[i]), team_score(home, teams[1 - i])) for i in (0, 1)]
        low, mean = max((min(pair), sum(pair) / 2) for pair in scores)
        score = mean if low >= 0.6 else 0.0
        if score > best_score:
            best, best_score, runner_up = game, score, best_score
        elif score > runner_up:
            runner_up = score
    if best_score >= 0.8 and best_score - runner_up >= 0.05:
        return best
    return None


def basketball_players(summary):
    players = {}
    for team in summary["boxscore"]["players"]:
        block = team["statistics"][0]
        for athlete in block["athletes"]:
            stats = {}
            if athlete.get("stats"):
                raw = dict(zip(block["labels"], athlete["stats"]))
                stats = {c: float(raw[c]) for c in ("PTS", "REB", "AST", "STL", "BLK")
                         if c in raw}
                stats["3PM"] = float(raw["3PT"].split("-")[0])
            players[norm(athlete["athlete"]["displayName"])] = stats
    return players


def hockey_players(summary):
    """Skaters get goals, assists and shots on goal; goalies get saves."""
    players = defaultdict(dict)
    for team in summary["boxscore"]["players"]:
        for block in team["statistics"]:
            wanted = ("SV",) if block.get("name") == "goalies" else ("G", "A", "S")
            for athlete in block["athletes"]:
                raw = dict(zip(block["labels"], athlete.get("stats") or []))
                stats = players[norm(athlete["athlete"]["displayName"])]
                for column in wanted:
                    if column in raw:
                        stats[column] = float(raw[column])
    return dict(players)


def football_players(summary):
    """Only players with a passing, rushing or receiving line appear. Any of
    those stats a listed player lacks counts as zero."""
    players = defaultdict(dict)
    for team in summary["boxscore"]["players"]:
        for block in team["statistics"]:
            wanted = FOOTBALL_COLUMNS.get(block["name"])
            if not wanted:
                continue
            for athlete in block["athletes"]:
                raw = dict(zip(block["labels"], athlete["stats"]))
                stats = players[norm(athlete["athlete"]["displayName"])]
                for column, key in wanted.items():
                    if column in raw:
                        stats[key] = float(raw[column])
                if block["name"] == "passing" and "/" in raw.get("C/ATT", ""):
                    done, tried = raw["C/ATT"].split("/")
                    stats["pass_cmp"], stats["pass_att"] = float(done), float(tried)
    return dict(players)


def box_score(sport_key, away, home, start):
    """{normalised player: {stat: number}} for a final game, or a reason string.

    Basketball players who did not play are present with an empty dict.
    """
    path, extra, layout = ESPN_SPORTS[sport_key]
    day = start.astimezone(EASTERN).strftime("%Y%m%d")
    game = find_game(espn(f"{path}/scoreboard?dates={day}{extra}"), away, home)
    if game is None:
        return "no match"
    if game["status"]["type"]["name"] != "STATUS_FINAL":
        return "not final"
    summary = espn(f"{path}/summary?event={game['id']}")
    if not summary.get("boxscore", {}).get("players"):
        return "no box score"
    parse = {"basketball": basketball_players, "football": football_players,
             "hockey": hockey_players}[layout]
    return parse(summary)


def cmd_fetch(args):
    data_dir = os.path.dirname(args.log)
    results_path = os.path.join(data_dir, RESULTS)
    done = {r["event_id"] for r in read_jsonl(results_path)}
    now = datetime.now(timezone.utc)

    games = {}
    for pick in read_jsonl(args.log):
        away, home = pick["game"].split(" @ ")
        games[pick["event_id"]] = (pick["sport_key"], away, home, pick["start"])
    for game in load_quotes(args.quotes):
        games[game["event_id"]] = (game["sport_key"], game["away"], game["home"], game["start"])

    fetched = pending = unsupported = 0
    problems = []
    with open(results_path, "a", encoding="utf-8") as handle:
        for event_id, (sport_key, away, home, start_text) in games.items():
            if event_id in done:
                continue
            start = screen.parse_time(start_text)
            if sport_key not in ESPN_SPORTS:
                unsupported += 1
                continue
            hours = 3.5 if "football" in sport_key else 2.5 if "hockey" in sport_key else 2
            if now < start + timedelta(hours=hours):
                pending += 1
                continue
            players = box_score(sport_key, away, home, start)
            if players == "not final":
                pending += 1
                continue
            if isinstance(players, str):
                problems.append(f"{away} @ {home}: {players}")
                continue
            handle.write(json.dumps({"event_id": event_id, "sport_key": sport_key,
                                     "game": f"{away} @ {home}", "start": start_text,
                                     "players": players}) + "\n")
            fetched += 1
    print(f"Fetched {fetched} final box scores; {pending} games not final yet; "
          f"{unsupported} in sports without box score support.")
    if problems:
        print(f"{len(problems)} games could not be graded:")
        for line in problems:
            print("  " + line)
    return 0


def actual(results, event_id, market, player):
    """The stat total, or None if unknown, or 'dnp' if the player did not play."""
    game = results.get(event_id)
    if game is None:
        return None
    layout = ESPN_SPORTS[game.get("sport_key", "basketball_nba")][2]
    columns = STAT_COLUMNS[layout].get(market)
    if columns is None:
        return None
    stats = game["players"].get(norm(player))
    if stats is None:
        return None
    if not stats:
        return "dnp"
    if layout == "hockey" and not any(c in stats for c in columns):
        return None  # a saves prop on a skater, or a goals prop on a goalie
    return sum(stats.get(c, 0.0) for c in columns)


def pct(part, whole):
    return f"{part / whole * 100:.0f}%" if whole else "-"


def picks_tables(picks, closes, results):
    """Settle each pick as won, lost, push or void. Returns (settled, pushes, voids, unknown)."""
    settled, pushes, voids, unknown = [], [], [], []
    for pick in picks:
        total = actual(results, pick["event_id"], pick["market"], pick["description"])
        if total is None:
            unknown.append(pick)
        elif total == "dnp":
            voids.append(pick)
        elif total == pick["point"]:
            pushes.append(pick)
        else:
            won = (total > pick["point"]) == (pick["side"] == "Over")
            settled.append({**pick, "won": won, "units": pick["price"] - 1 if won else -1.0,
                            "clv": closes.get(pick["id"], {}).get("clv")})
    return settled, pushes, voids, unknown


def summarise_picks(rows, label_of):
    groups = defaultdict(list)
    for row in rows:
        label = label_of(row)
        if label is not None:
            groups[label].append(row)
    table = []
    for label in sorted(groups):
        items = groups[label]
        wins = sum(r["won"] for r in items)
        units = sum(r["units"] for r in items)
        expected = sum(r["fair_prob"] for r in items)
        clv = [r["clv"] for r in items if r["clv"] is not None]
        table.append([
            str(label), f"{wins}-{len(items) - wins}", pct(wins, len(items)),
            pct(expected, len(items)), f"{units:+.2f}", f"{units / len(items) * 100:+.1f}%",
            f"{sum(clv) / len(clv) * 100:+.1f}%" if clv else "-",
        ])
    return table


def devig_table(games, results):
    """Score each de-vig method on the sharp books' prices against results."""
    sharp = set(screen.AGREE_BOOKS) | set(screen.PROP_SHARP_BOOKS)
    stats = {m: {"n": 0, "brier": 0.0, "long_n": 0, "long_pred": 0.0, "long_hit": 0}
             for m in screen.DEVIG_METHODS}
    for game in games:
        for q in game["quotes"]:
            if q["b"] not in sharp:
                continue
            implied = 1 / q["o"] + 1 / q["u"]
            if not screen.MIN_BOOK_TOTAL <= implied <= screen.MAX_BOOK_TOTAL:
                continue
            total = actual(results, game["event_id"], q["m"], q["p"])
            if total is None or total == "dnp" or total == q["pt"]:
                continue
            over = total > q["pt"]
            longshot_is_over = q["o"] > q["u"]
            for method, entry in stats.items():
                prob_over = screen.devig([q["o"], q["u"]], method)[0]
                entry["n"] += 1
                entry["brier"] += (prob_over - over) ** 2
                # the side priced at +150 or longer
                if max(q["o"], q["u"]) >= 2.5:
                    entry["long_n"] += 1
                    entry["long_pred"] += prob_over if longshot_is_over else 1 - prob_over
                    entry["long_hit"] += over == longshot_is_over
    return stats


def book_tables(games, results, lean):
    """Per book: how its no-vig prices scored, and how it did when it stood apart."""
    stats = defaultdict(lambda: {"n": 0, "brier": 0.0, "hold": 0.0,
                                 "apart": 0, "apart_right": 0, "apart_brier": 0.0,
                                 "rest_brier": 0.0})
    for game in games:
        lines = defaultdict(dict)  # (market, player, point) -> {book: fair over probability}
        for q in game["quotes"]:
            total = 1 / q["o"] + 1 / q["u"]
            if not screen.MIN_BOOK_TOTAL <= total <= 1.15:
                continue
            lines[(q["m"], q["p"], q["pt"])][q["b"]] = ((1 / q["o"]) / total, total - 1)
        for (market, player, point), books in lines.items():
            total = actual(results, game["event_id"], market, player)
            if total is None or total == "dnp" or total == point:
                continue
            over = 1.0 if total > point else 0.0
            for book, (prob, margin) in books.items():
                entry = stats[book]
                entry["n"] += 1
                entry["brier"] += (prob - over) ** 2
                entry["hold"] += margin
                others = [p for b, (p, _) in books.items() if b != book]
                if len(others) < 2:
                    continue
                rest = sum(others) / len(others)
                if abs(prob - rest) < lean:
                    continue
                entry["apart"] += 1
                entry["apart_right"] += (prob > rest) == bool(over)
                entry["apart_brier"] += (prob - over) ** 2
                entry["rest_brier"] += (rest - over) ** 2
    return stats


def cmd_report(args):
    data_dir = os.path.dirname(args.log)
    results = {r["event_id"]: r for r in read_jsonl(os.path.join(data_dir, RESULTS))}
    if not results:
        print("No box scores yet. Run `results.py fetch` after games finish.")
        return 0
    closes = {c["id"]: c for c in read_jsonl(os.path.join(data_dir, CLOSES))}
    picks = [p for p in read_jsonl(args.log) if p["event_id"] in results]
    settled, pushes, voids, unknown = picks_tables(picks, closes, results)
    single = unique_bets(settled)

    print(f"{len(results)} finished games, {len(picks)} logged picks in them: "
          f"{len(settled)} settled, {len(pushes)} pushes, {len(voids)} void "
          f"(player did not play), {len(unknown)} not gradable.")
    if unknown:
        names = sorted({f"{p['description']} ({p['market']})" for p in unknown})
        print("  Not gradable (player or stat not in the box score): " + ", ".join(names[:25])
              + (f" and {len(names) - 25} more" if len(names) > 25 else ""))
    if single:
        per_player = defaultdict(int)
        per_game = defaultdict(int)
        for row in single:
            per_player[(row["event_id"], row["description"])] += 1
            per_game[row["event_id"]] += 1
        print(f"  {len(single)} distinct bets on {len(per_player)} players in {len(per_game)} "
              f"games; most on one player {max(per_player.values())}, most in one game "
              f"{max(per_game.values())}. Bets on the same player or game move together, "
              "so the effective sample is smaller than the count.")
    print()
    if single:
        headers = ["Record", "Win rate", "Expected", "Units", "ROI", "Avg CLV"]
        blocks = [
            ("Distinct bets by trust grade (1 unit each, best price)", "Grade", single,
             lambda r: r["grade"]),
            ("Distinct bets by fair-price source", "Source", single, lambda r: r["source"]),
            ("Every pick by book bet at", "Book", settled, lambda r: screen.name(r["book"])),
            ("Distinct bets by sport", "Sport", single, lambda r: r["sport"]),
        ]
        if args.factors:
            blocks += [(title, first, single, label_of) for title, first, label_of in FACTORS]
        for title, first, rows, label_of in blocks:
            table = summarise_picks(rows, label_of)
            if table:
                print_block(title, [first] + headers, table)

    games = [g for g in load_quotes(args.quotes) if g["event_id"] in results]
    stats = book_tables(games, results, args.lean / 100)
    if stats:
        table = []
        for book, e in sorted(stats.items(), key=lambda kv: kv[1]["brier"] / kv[1]["n"]):
            table.append([
                screen.name(book), str(e["n"]), f"{e['hold'] / e['n'] * 100:.1f}%",
                f"{e['brier'] / e['n']:.4f}", str(e["apart"]),
                pct(e["apart_right"], e["apart"]),
                (f"{(e['rest_brier'] - e['apart_brier']) / e['apart']:+.4f}"
                 if e["apart"] else "-"),
            ])
        print_block(
            f"Books: every prop price in the snapshot vs the result "
            f"(stood apart = {args.lean:g}+ points from the other books' average)",
            ["Book", "Lines", "Avg hold", "Error score", "Stood apart", "Right when apart",
             "Edge over the rest"], table)
        print("Error score is the Brier score of the book's no-vig price: lower is better, and\n"
              "0.25 is what a coin flip scores. 'Right when apart' is how often the result fell\n"
              "on the side the book leaned to. 'Edge over the rest' is positive when the book's\n"
              "price beat the other books' average on those lines.\n")

        methods = devig_table(games, results)
        table = [[m, str(e["n"]), f"{e['brier'] / e['n']:.4f}", str(e["long_n"]),
                  pct(e["long_pred"], e["long_n"]), pct(e["long_hit"], e["long_n"])]
                 for m, e in methods.items() if e["n"]]
        if table:
            print_block("De-vig methods on the sharp books' prices (Pinnacle, Circa, FanDuel)",
                        ["Method", "Lines", "Error score", "Longshot sides (+150 or longer)",
                         "Predicted to hit", "Actually hit"], table)
            print("The best method is the one whose 'predicted to hit' is closest to "
                  "'actually hit'\nwith the lowest error score.\n")
    lines = max((e["n"] for e in stats.values()), default=0)
    if len(single) < 300 or lines < 3000:
        print("Small sample: this cannot yet separate a sharp book from a lucky one, or one "
              "de-vig method\nfrom another. Read these as a working check, not a verdict.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--log", default=screen.DEFAULT_LOG, metavar="FILE",
                        help="picks file written by odds_screen.py --log")
    parser.add_argument("--quotes", default=screen.DEFAULT_QUOTES, metavar="DIR",
                        help="snapshot folder written by odds_screen.py --snapshot")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", help="pull final box scores for finished games"
                   ).set_defaults(run=cmd_fetch)
    report = sub.add_parser("report", help="grade picks and books against the results")
    report.add_argument("--lean", type=float, default=3.0,
                        help="points a book must differ from the rest to count as standing "
                             "apart (default 3.0)")
    report.add_argument("--factors", action="store_true",
                        help="also break results down by each trust-score factor")
    report.set_defaults(run=cmd_report)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
