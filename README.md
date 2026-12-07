# 線上紅綠燈 · Red Light Tag

Real-time multiplayer tag for browsers (phone and computer). Python server, standard library only — nothing to install.

## Run

```bash
python3 server/server.py            # http://localhost:8000
```

The server prints a `same Wi-Fi` address (e.g. `http://192.168.1.23:8000`). Phones on the same Wi-Fi open that address.

1. One player taps **or create a new room** and gets a 6-digit room number.
2. Others type the number and tap **JOIN ROOM**.
3. The host can switch between **Easy** (original rules), **Normal** (8 shared ammo + Bubble Barrier), and **Hard** (5 shared ammo + Ink, Tornado, Black Hole).
4. With 4+ players the host taps **START GAME**.

## Controls

| | Computer | Phone |
|---|---|---|
| Move | WASD / arrow keys | joystick |
| Red light (humans) | Q | red button |
| Freeze bullet | E | snowflake button |
| Slow trap (Easy Mode only) | R | trap button |
| Bubble bullet (Normal / Hard) | R | bubble button |
| Ink bullet (Hard Mode) | F | ink button |
| Tornado (Hard, humans) / Black Hole (Hard, ghosts) | G | special button |

## Game Modes & Skills (`feat/modes-and-bubble`)

The host can select one of three modes in the lobby (`Easy` by default):

* **Easy Mode**: Preserves the original baseline gameplay (`a702670`). Unlimited ammo (up to 255), `MAX_ITEMS = 8`, includes Speed Boost, Freeze Bullet (`E`), and Slow Trap (`R`).
* **Normal Mode**: Shared **8-slot** ammo cap (`MAX_ITEMS = 12`). Includes Speed Boost, **Freeze Bullet (`E`)**, and **Bubble Barrier (`R`)**. Does **not** use Slow Trap or Slow Bullet.
* **Hard Mode**: Shared **5-slot** ammo cap (`MAX_ITEMS = 16`). Includes Speed Boost, **Freeze Bullet (`E`)**, **Bubble Barrier (`R`)**, **Ink Bullet (`F`)**, **Tornado (`G`, humans only)**, and **Black Hole (`G`, ghosts only)**. Does **not** use Slow Trap or Slow Bullet.

> In Normal and Hard Modes, players can freely fire any held bullet type via its dedicated key/button without being restricted by pickup order.

| Skill / Item | Modes | Team | Key / Phone | Base Spawn Interval | Effect & Duration (from `server/game.py`) |
|---|---|---|---|---|---|
| **Speed Boost** | All | Both | Auto on pickup | 12–15s | Boosts speed, +30% size, clears slow/ink/stun, immune to bullets/bubbles, breaks bubbles on contact. |
| **Freeze Bullet** | All | Both | `E` / snowflake | 6–8s | Tracks nearest enemy 0.5s (ghosts split 3, or 4 if humans ≥ 5× ghosts); freezes hit enemy (`1+2/L` s human, `6/(1+4/L)` s ghost). |
| **Slow Trap** | Easy only | Both | `R` / trap | 12s team CD | Places static trap (radius 32, arm 0.5s, life 8s); slows enemy by 25% for 1.5s. |
| **Bubble Barrier** | Normal, Hard | Both | `R` / bubble (`泡`) | 15s | Straight flight at 70% freeze bullet speed (no homing/split). On hitting active non-boosted enemy, spawns a solid circular barrier (diameter = `side / 32`, 1 map tile) for 3s (max 4 active). |
| **Ink Bullet** | Hard | Both | `F` / ink (`墨`) | 24–30s | Tracks 0.5s at 200% human speed (ghosts split 3); covers center ~75% of target's viewport for `3+6/L` s (human) or `18/(1+4/L)` s (ghost). Boosted players are immune. |
| **Tornado** | Hard | Humans only (ghosts clear item) | `G` / special (`風`) | 9–12s | Flies straight toward nearest ghost at 133% human speed for 2s (or wall/bubble hit); carries non-boosted ghosts along path and stuns for `3/(1+4/L)` s. |
| **Black Hole** | Hard | Ghosts only (humans clear item) | `G` / special (`洞`) | 24–30s | Spawns at caster's position (diameter 144, life 15s, max 2 active); pulls non-red, non-boosted humans at 33.3% human base speed (blocked by walls/bubbles). |

## Bots

In the lobby the host has **+ BOT** / **− BOT** buttons — add 3 bots and you can play alone.
Bots leave by themselves when every real player has left.

From a terminal instead:

```bash
python3 server/bots.py 3 --room 123456   # 3 bots join your room; you press START
python3 server/bots.py 9                 # self-test: 9 bots play a round, prints bandwidth + latency
python3 server/server.py --seconds 30    # shorter rounds while testing
```

Open `http://localhost:8000/?touch` on a computer to see the phone controls.

## Tests

```bash
python3 tests/test_game.py   # rule tests and end-to-end tests against a real server
```

## Files

```
server/server.py    HTTP + WebSocket server (hand-written on asyncio sockets), rooms, 60 Hz game loop
server/game.py      all game rules, balance table from 遊戲數據.xlsx, collision
server/protocol.py  binary message format + WebSocket framing
server/bots.py      bot players / load test
tests/test_game.py  end-to-end tests (real server + real WebSocket clients)
client/             index.html, style.css, game.js (canvas rendering, input, prediction)
DEVLOG.md           歷程文件 (development log required by the spec)
HANDOFF.md          團隊交接文件 (integration checklist & status for feat/modes-and-bubble)
```
