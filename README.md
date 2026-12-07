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
```
