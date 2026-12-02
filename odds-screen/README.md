# Odds screen

Compares sharp sportsbook prices against other books and ranks the edges.

For each bet, the sharp book's two-sided price has its margin removed to give a
fair probability. Every other book's price on the same bet and the same line is
scored as `edge = fair probability x decimal odds - 1`.

## Run

Needs Python 3.9+ and a key from [The Odds API](https://the-odds-api.com). No packages to install.

```bash
export ODDS_API_KEY=your-key

python3 odds_screen.py                          # NFL + NBA player props
python3 odds_screen.py --sports nba,nhl         # pick the sports
python3 odds_screen.py --html report.html       # also write an HTML report
python3 odds_screen.py --lines                  # add moneyline, spread, total
python3 odds_screen.py --lines --no-props       # game lines only
python3 odds_screen.py --agree-only             # only bets Pinnacle and Circa agree on
python3 odds_screen.py --consensus --sports ncaab,ncaaf   # college props, no sharp book
python3 odds_screen.py --min-edge -100          # show every comparison, not just edges
```

Run `python3 odds_screen.py --help` for all options.

## Defaults

| Setting | Default |
|---|---|
| Sharp books, in priority order | Pinnacle, Circa, FanDuel (props only), Novig, ProphetX |
| Books scored | DraftKings, FanDuel, BetMGM, Caesars, Fanatics, theScore Bet |
| Games | Starting within 48 hours, not yet started |
| Minimum edge shown | 1% |
| Sharp line age limit | 60 minutes |
| Player props | On, for the soonest 10 games per sport |
| Game lines | Off; add with `--lines` |

The first sharp book that quotes both sides of a bet at the same line sets the
fair price; the output names which one was used for each row.

## Agreement highlighting

A row is marked `AGREE` (and highlighted in the HTML report) when at least two
sharp books quote the bet at the same line and their no-vig probabilities are
within 2 percentage points. The fair price for those rows is the average of the
agreeing books, and they sort to the top.

The sharp books counted are Pinnacle and Circa, plus FanDuel on player props
only. Change them with `--agree` and `--prop-sharp` (pass `--prop-sharp ''` to
drop FanDuel), and the tolerance with `--agree-tol`.

FanDuel is still scored as a book you can bet. When its price is far from
Pinnacle's, that now counts as sharp books disagreeing, which lowers the trust
score instead of showing as a clean edge.

## Trust score

Every row gets a trust score from 0 to 100 and a grade (A 80+, B 65+, C 50+,
D below). It rates how far to believe the edge, not the chance the bet wins.

| Factor | Points | Scores highest when |
|---|---|---|
| Who set the fair price | 40 | Two or more of Pinnacle, Circa and FanDuel (props) agree (40); one of them alone (30); an exchange alone or sharp books disagreeing (15); retail consensus (5 to 25) |
| How tight that price is | 20 | The sharp market's margin is 3% or less, or consensus books are within 1 point |
| How fresh it is | 15 | The sharp line updated in the last 5 minutes |
| Price shape | 15 | Fair probability is between 35% and 65%; longshots score lowest |
| Edge size | 10 | Edge is 6% or less; very large edges are usually stale or wrong prices |
| Exchange price | -15 | Applied when the bet itself is on an exchange, where size is unknown |

Use `--sort trust` to rank by it and `--min-trust 65` to hide low-trust rows.
The weights are a rule of thumb and have not been checked against results.

## Closing line tracking

Checks whether the trust score means anything by grading each flagged bet
against the sharp price just before the game starts.

```bash
python3 odds_screen.py --log     # record the bets shown (first sighting of each)
python3 clv.py close             # capture closing prices for games starting within 30 min
python3 clv.py report            # CLV by trust grade, source, book and sport
```

Closing line value for a pick is `closing fair probability x price taken - 1`.
A pick beat the close when that is above zero. If A-grade picks beat the close
more often than C-grade picks, the trust score is working.

- `clv.py close` only grades games that have not started. Run it shortly
  before tip-off; `--within 60` widens the window.
- `clv.py close --historical` fetches the last snapshot before the start for
  games already under way. It is billed at 10 credits per prop type per game
  instead of 1, and nothing runs it automatically.
- A pick whose line moved or was pulled has no comparable closing price and is
  counted separately.
- Picks are stored in `data/picks.jsonl` and closes in `data/closes.jsonl`.

## Results tracking

Checks the picks, and the books themselves, against what actually happened.

```bash
python3 odds_screen.py --log --snapshot   # before games: log picks, save every book's prices
python3 results.py fetch                  # after games: pull final box scores
python3 results.py report                 # grade picks and books
```

- `--snapshot` saves every book's over/under price on every prop line (not just
  the flagged ones) to `data/quotes/`, one file per game, replaced on each run.
- `results.py fetch` reads final box scores from ESPN's public scoreboard data.
  No key is needed. It covers NBA, college basketball, NFL, college football
  and NHL.
- College team names differ between the odds feed and ESPN, so games are
  matched by closest name on the same date; a game it cannot match confidently
  is listed and left ungraded.
- Football box scores only list players with a passing, rushing or receiving
  line. A listed player's missing stat counts as zero; a player not listed at
  all is left ungraded, since the box score cannot say whether they played.
- `results.py report` shows two things:
  - **Flagged picks:** record, units and ROI at 1 unit each, by trust grade,
    fair-price source and book, next to the win rate the fair price expected.
  - **Books:** how well each book's no-vig price matched results across every
    line (Brier score, lower is better), and how often the book was right when
    its price stood 3 or more points apart from the other books' average.
- Picks are matched on the exact line. Pushes, voids (player did not play) and
  ungradable picks are counted separately from wins and losses.
- The same bet flagged at several books is counted once, at its best price, in
  the by-grade tables. The report also shows how many bets sit on one player or
  one game, since those are not independent.
- `--factors` breaks results down by each trust-score input (edge size, fair
  probability, sharp hold, line age) so the weights can be checked.
- A de-vig table scores multiplicative, power and Shin margin removal on the
  sharp books' prices, including how often longshot sides actually hit.

## De-vig method

`--devig multiplicative` (default), `power` or `shin` sets how the margin is
removed. Power and Shin take more of the margin out of longshots. The default
stays multiplicative until the de-vig table in `results.py report` shows which
one matches results best.

## Exchanges and outliers

- Novig and ProphetX only set the fair price when their quote is under 10
  minutes old (`--exchange-max-age`), because their prices carry no size.
- Any edge above 15% is capped at a D grade and marked unverified. It is still
  logged so grading can show whether such edges are real.

## Running it on a schedule

`.github/workflows/odds-screen.yml` runs everything on GitHub Actions and
commits the data: two screen runs each evening plus a weekend midday run,
closing-price checks every 5 minutes from noon to midnight ET, and results at
3:17am ET. The closing check costs no API credits unless a logged game starts
within 15 minutes, so each pick is graded 0 to 15 minutes before its game.

It needs the repository secret `ODDS_API_KEY`, and scheduled runs only fire
from the repository's default branch.

## Consensus mode

Pinnacle and Circa do not post college player props, so `--consensus` drops the
sharp books. Each book is scored against the no-vig average of every other book
quoting the same line (at least 3, set with `--min-books`). A row is marked
`AGREE` when those other books are within 3 percentage points of each other.

Books used: FanDuel, Caesars, BetMGM, BetRivers, Hard Rock, BetOnline, Bovada,
ProphetX, ReBet and Fliff. This is weaker evidence than a sharp book's price:
the book that is off may be the one that is right.

## API credits

Each request costs `markets x regions`, and up to 10 books count as one region.
The defaults use exactly 10 books.

- Props: one request per game, costing one credit per prop type returned.
  With the default prop types that is up to 10 per NBA game, 9 per NFL game and
  5 per NHL game. Use `--max-events` or `--prop-markets` to cap it.
- Game lines (`--lines`): 3 credits per sport per run.

Every run prints the credits it used and how many remain.

## Limits

- The margin is removed proportionally, which slightly overstates the fair
  price of longshots.
- Exchange prices (Novig, ProphetX) can be thin on props, so a fair price taken
  from them is less reliable than one from Pinnacle or Circa.
- Pinnacle's odds in this feed come from its public site and can lag.
- One-sided markets such as anytime touchdown scorer are skipped because there
  is no opposing price to remove the margin with.
