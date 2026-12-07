# Hard Rock Bet: Trading Origination interview notes

Source: first-round Zoom interview with the head of the origination team (name unclear in the transcript). Transcript was machine-generated, so details are approximate.

## Context about the team and role
- Hard Rock is moving trading in-house and building its own models. Covered sports: NFL, MLB, NBA, with NHL and college sports planned. Recruiting for at least 18 months.
- Interviewer background (his own words): trader at William Hill (4 yrs, US sports), quant at bet365 (8 yrs, built same-game parlay engines for football and basketball, later managed US quoting), then Hard Rock R&D manager, now head of origination (a year in, solo until January).
- College football props are a priority. Florida is a large, mostly recreational market. Providers caused issues in college football this season, so it is being brought in-house next season.
- Models: partner company in Chicago (deal ends in about a year); an in-house quant team is being built. First run on their own infrastructure for the NFL was due in a couple of weeks.
- Tools: mostly proprietary back-end systems. Slack for communication, a thread per day, and an end-of-shift report. Fully remote.
- Shifts: about 4 shifts per week, roughly 35 hours, evenings and weekends. First 1-2 weeks shadowing. Then one NBA game at a time, up to 2 NBA at once, one NFL game at a time, MLB 2-3.
- Process: talent partner (Ingrid) next, then one more ~30 min interview, then an offer. Aim to make offers before year end. Others are in the pipeline.

## What was praised
- Task overall (he said it went well), NBA first-half total, MLB, college football SGP (+160 "exactly where I'd be"), and not falling for the "negative correlation" trap on Cunningham.

## Corrections to carry forward
1. **Mean vs median.** Use the median to set one 50/50 line. Use means when adding distributions (means add, medians do not). Summing median totals of right-skewed games gives a combined line that is too low, and bettors take the Over.
2. **Football key numbers** are 3 and 7 (then 6, 10, 14). 2.5 is not a key number.
3. **Q7 (kick return TD).** The TD used no offensive drive, so the opponent keeps all its possessions. That extra possession is worth about 2 points, so the line should be about Iowa -2.5 (ML near -130), not a pick. Total ~48.5 was fine.
4. **Q16 (first-half total).** Portland and San Antonio had the highest first-half share of points in 2025-26, so the first-half line should be above 50% of the total (about 117 on a 230.5 total).
5. **Q17 (live total).** Split the full-game total by quarter. The first half out-scores the second, so 75% of the pregame total runs a point or two high.
6. **Q18.** Lean closer to a pick at halftime than Portland -2.5.
7. **Q19 (Wembanyama out).** Spread moves about 4 points. Total should barely move, because his defense matters as much as his offense. Do not drop the total.
8. **SGP correlation language.** Say variance. If a heavy favorite's total goes over, the favorite most likely beat its own expectation, because the underdog's score is capped.
9. **Cunningham Over assists + Under points.** Near-independent. Interviewer's usual price was +220 to +230, and +260 to +275 was acceptable.

## Prep to do before the next round
- Have a clean 30-second answer on mean vs median.
- Prepare a note on data skills (SQL or Python) beyond Excel and AI-built dashboards.
- Ask about the path to lead, how traders are evaluated, and how origination and quant split once models are in-house.
- Prepare a 90-day plan for college football props.
- Say what you built: the odds calculator and the trading toolkit.

## Tools in this repo
- `odds_calculator.html`: converts odds formats and solves the missing side at 4%, 6%, 8% take (and a custom take), or prices both sides from a probability.
- `trading_toolkit.html`: live pricing (period scoring shares, manual adjustments), spread to win % with calibrated SD, SGP pricer (independence baseline, correlation, margin), and a sum-of-lines tool (mean vs median).

## Second interview (Monday, with the director of sportsbook BI and R&D)
Interviewer: Charlie Limford (name spelling uncertain in transcript), director of sportsbook Business Intelligence and R&D at Hard Rock Digital, British, long career in sports betting (William Hill ticket writer, Kambi, US sports trader at a French bookmaker). Not in the hiring line: he sends notes to the origination head and the talent partner. His stated approach: forms his own view from first principles, did not ask about the first interview. Asked up front whether you would use AI during the interview, and said he has anti-AI questions. Offered American odds. Questions were NFL-framed with maths.

### Questions and correct answers
1. **Wong teaser.** Two-team 7-point teasers at a fixed -110, teasing two 7.5-point favorites to -0.5, cross both key numbers (3 and 7). True ML about -300 each, so the joint win probability is 0.75 x 0.75 = 56.25%. A fixed -110 payout needs only 52.38%. Edge about 3.9 points, EV about +7.4% per unit. Compare the teaser with the equivalent money-line parlay.
2. **Two-point conversion, down 8 after a TD (will score again).** Win in regulation p, OT (1-p)p, lose (1-p)^2. At 50%: 50/25/25. At 40%: 40/24/36. Kicking means 100% OT (50% win). Win expectancy of going for 2 = p + 0.5(1-p)p. Break-even p = (3 - sqrt 5)/2 = 38.2%. Mistake to avoid: adding win + OT and calling anything above 50% good.
3. **Any of 8 last-place teams (each +900) wins its division.** +900 = 10%. P(none) = 0.9^8 = 43.05%, P(yes) = 56.95%. At 6%: Yes about -153, No about +119. Do not use 0.1^8 (that is all eight winning). Do not price Yes at +900 (that is one team).

### How it went (my read)
- Strengths: calm, honest about not knowing, good rapport, asked about growth path.
- Weaknesses: unfamiliar with Wong teasers, needed hints on all three questions, summed win + OT for the two-point question, and started the any-of question with the wrong approach.
- Integrity point: the interviewer asked about AI use and was told none during the interview. Do not use an assistant during a live assessment if that is what you said.

### What he told you about the team and the path
- Hard Rock's goal is to be the number one sportsbook in the world, by leading the market with proprietary models instead of just taking provider feeds (Sportradar, Genius). Florida exclusivity funds the long game. Headcount grew from about 650 to about 1,400 in 2.5 years.
- Origination ladder: traders watch games and sharp flow and feed back what the models miss; a middle layer builds rule-based interim triggers (for example automatic limit cuts, wider spreads or shading when conditions like garbage time or a position player pitching are met); the quant team owns the models. Growth paths: sport specialist, technical/coding middle layer, or quant. Sideways moves into trading, R&D or BI are common.
- Lead-oriented angle to use next time: your BI and technical background, and building simple automatic triggers.

### Next steps
- If you hear nothing by midday Eastern on Friday, nudge the talent partner or the hiring manager.
- Send a short thank-you naming one specific thing from the conversation.
