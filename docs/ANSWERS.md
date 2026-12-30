# answers.json: every key

An agent looks at a recording and writes what it found into `answers.json`. GameDecon checks the
file (`gamedecon check`) and makes the workbook from it (`gamedecon build`). Nothing is computed by
the agent: totals, play times and shares all come from the entries below.

Rules for every entry:

- Times are **seconds inside one recording file**: 12 min 34.5 s is `754.5`, not `12:34.5`. They
  start at 0 in each file. `"video"` names the file (`"v1"`, `"v2"` ...; left out = `"v1"`). A
  stretch that runs into the next file has `"end_video"` too.
- Every entry, a board too, can have `"sure": false`, for what you could not establish, and a
  `"note"`. Leave out what you do not know: an empty cell is better than an invented value, and a
  wrong value marked sure is the worst of all.
- All names must be declared: a currency in `currencies`, a booster in `boosters`, a blocker in
  `blockers`, also in a first draft.
- Keys that begin with an underscore are comments.

```json
{
 "game": "Example", "author": "",
 "levels": [
  {"video": "v1", "level": 11, "start_s": 11.5, "end_s": 55.0, "result": "win", "result_s": 56.5,
   "reward": {"coins": 22}, "difficulty": "Normal", "moves_start": 25, "moves_left": 6,
   "board": {"at_s": 14.0, "cols": 9, "rows": 9, "missing": 0, "box": [0.05, 0.31, 0.95, 0.74]}}],
 "ads": [{"start_s": 60.0, "end_s": 91.5, "kind": "forced"}],
 "breaks": [{"start_s": 56.5, "end_s": 60.0, "what": "result"}],
 "currencies": [{"name": "coins", "first": {"at_s": 0.5, "value": 100},
                 "last": {"at_s": 119.0, "value": 122}}],
 "money": [{"at_s": 58.0, "currency": "coins", "before": 100, "after": 122, "why": "level_reward",
            "level": 0}],
 "boosters": [{"name": "Hammer", "type": "Gameplay", "first_level": 11, "or_earlier": true}],
 "booster_uses": [{"name": "Hammer", "at_s": 30.5, "level": 0}],
 "blockers": [{"name": "Crate", "placement": "Cell", "first_level": 11}],
 "settled": []
}
```

## levels

One entry per **try**, in order; a level played twice has two entries. A level interrupted by an ad
or a menu is still one entry; a level that was left and starts again from the beginning is a new one.

- `level`: the number on screen. When the game shows no number, `label` with what it shows
  (`"BOSS"`); both when you know the number but the screen says something else.
  Stages of one long run count as levels when each has its own number.
- `game`: only when the recording holds several games; the same words for the same game. When a level
  is left for another game and goes on later, it stays one entry, with the other game's entries
  inside it; if it starts again from the beginning, it is a new one.
- `start_s`: the first frame in which the level's own playing field can be seen, even faintly or while
  it slides in: not the level menu, not a loading or intro screen. In a game without a board it is
  the first frame of the run without the menu's buttons. If a popup lies over the field, the level
  has started all the same: the popup is a break inside the level. A level that was already running
  when the recording began starts at 0, with a `note`.
- `end_s`: the **last thing the player does** that decides the level: the last tap, the last piece
  let go, the last move (its counter falls for the last time). What then goes on by itself does not
  belong to the level: cascades, cars that drive off, a figure that climbs, fireworks, logos. In a
  game that decides without a last action (a runner, a fight), take the moment itself: the last
  target or gate is reached, the squad breaks. If you cannot see it, take the first sign of the
  result. A `quit` level ends when the player opens the menu to leave it. An ad is
  often shown between the last move and the result: the level ended before the ad.
- `result`: `win`, `fail`, `quit` (the player left), `unfinished` (the recording ended). `result_s`:
  the first frame of the first result screen (a logo or "Victory!" counts; also when it flashes up
  before an ad and comes back after it); in the same file as `end_s`. Leave it out when the game
  shows none. The time between `end_s` and `result_s` needs no entry of its own.
- `reward`: what the level paid, per currency; each name must be in `currencies`. The change of the
  balance is an entry in `money` as well. A reward multiplied by an ad is one amount: 10 tripled is
  `reward` 30 and one money entry of 30, `why` `ad_reward`.
- `difficulty` (the game's own word), `timer_start`, `timer_left` (seconds), `moves_start`,
  `moves_left` (also when the game shows them as icons you can count), `continues` (how often the
  player paid to go on). `timer_left` and `moves_left` are the counters after the last move.
- `board`: counted on the frame at `at_s`, when the whole board is visible and nothing moves. `cols`
  x `rows` is the full grid; `missing` = cells of it that are not part of the board (holes, notches,
  gaps between two parts); `box` = the outer edge of the cells as [left, top, right, bottom] in
  fractions of the whole frame (0 to 1), so that `gamedecon boards` can draw your grid over the
  picture. When the pieces lie on no regular grid, or the game has obstacles but no board, leave out
  `cols`, `rows`, `missing` and `box` and give only the counts: `colors` = different colours of
  movable pieces; `objects` = movable pieces, power-ups included (a piece that covers several cells
  counts once); `empty` = cells with nothing on them; `blockers` = name: how many you can see, with
  the names of the list `blockers` (`{}` when you looked and there are none; left out, the workbook
  leaves those cells blank). What is hidden under something else is not counted; say so in `note`.

## ads and breaks

`ads`: full-screen ads (video, playable, end card, the store page or app they opened, the way back
through the phone's screens), not banners. An ad starts with the first frame in which any part of it
covers the game (its black screen belongs to it; an "Ad break" countdown over the game is still a
break `popup`) and ends with the first frame in which the game, its loading screen or its hub is
back and nothing of the ad or its store page lies over it. A
store page or app that the player opened, not an ad, is a break `other_app`. Ads that follow each
other without the game or its menus between them are one entry; when the game, its hub or a menu
shows in between, even for a moment, they are two. If the second one is the **same ad going on**
after the player looked away, add `"resumed": true`: it is not counted again. `kind`: `forced`,
`rewarded` (the player chose to watch it for a reward), `unknown`.

`breaks`: everything that is neither play nor an ad: `menu`, `shop`, `popup`, `result`, `loading`,
`other_app` (also the phone's home screen and app switcher), `play`, `other`. Inside a level a break
interrupts the play time. Levels, ads and breaks together account for the whole recording; `check`
lists longer stretches nobody explained. In a game without levels, `levels` stays empty and every
stretch in which it is played is a break `play`, with the game's name in `game`; it counts as play
time.

## currencies and money

`currencies`: every balance of the player, with the first and last value that can be read. One
balance shown in several places (a hub and its games) is one currency, even when one place is
behind or ahead for a while: follow one place (the game, when it shows the balance), and say in a
`note` where another one was earlier. `first` is the first value that can be read, not one worked out
from later ones. When two games
have a currency or booster of the same name, tell them apart: `"coins (game A)"`.

`money`: every change of a balance: `at_s` (the first moment the new number stands still, not each
step while it counts up), `before`, `after` **as the screen shows them** (1.14K is 1140; the exact
amount, if you know it, goes into `note`), `why`, `level` (**position in `levels`, from 0**, not the
level number), `booster`, `source` (what paid it, or what it paid for, in the game's words). A
payment whose balance is not visible at that moment (a continue in a level) is entered when the
player pays, with the balance seen before and after it. When the game shows only the amount
("+500"), add it to the last balance and mark the entry `"sure": false` until a balance confirms it.
When two rewards run into one count, enter one change; when the next balance does not fit the amounts
shown, enter the rest as a `gain` of its own, not sure, with a `note`. Coins that a hub pays while a
game is played, without saying what for, are `gain`.
`why`: `level_reward`, `ad_reward`, `gain`, `purchase`, `continue`, `booster`, `in_level_spend`,
`spend`, `reset` (taken away without buying anything), `between_recordings` (changed while nothing
was recorded).

`gamedecon track` finds the changes of a number on screen; you decide what they mean.

## boosters, booster_uses, blockers

`boosters`: `name`, `game` (only with several games), `type` (for example Gameplay or Pre-level),
`description`, `design_purpose`, `first_level` (where the player can first use it, not where its
locked button shows), `first_seen` ({"video", "at_s"}), `icon` ({"video", "at_s", "box"}: where to
cut its picture). `or_earlier: true` when it was already there when the recording began. `blockers`
are the same with `placement` instead of `type`, and without `design_purpose`. Permanent upgrades
bought between levels are purchases in `money`, not boosters.

`booster_uses`: `name`, `at_s` (when it takes effect), `level` (position in `levels`, from 0), and
`end_s` for one that lasts: it then counts in every level it runs through. Free uses count too; coins
paid for a use are also an entry in `money`. An empty list says that no booster was used; without
the key the workbook leaves the cells blank.

## settled

`check` asks questions about places that look wrong. Look at the frames it names. If your answer was
wrong, correct it. If it is right, record why: `{"id": "ad-shows-game-v1-643-650", "why": "the
playable ad copies the game"}`. Settled questions are listed in the Coverage sheet. An id holds what
it asks about: when you change the answer later, the question comes back.
