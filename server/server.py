"""HTTP + WebSocket server for 線上紅綠燈, standard library only.

One TCP port serves the static client (../client) and upgrades /ws to a WebSocket.
Every room that is playing runs its own 60 Hz game-loop task.

    python3 server/server.py [--port 8000] [--seconds 180]
"""
import argparse
import asyncio
import os
import random
import socket
import struct
import traceback

import game
from bots import Bot
from game import DT, MAX_PLAYERS, MIN_PLAYERS, Game
from protocol import (C_ADD_BOT, C_CREATE, C_JOIN, C_REMOVE_BOT, C_PING, C_POS, C_RED, C_SET_MODE, C_SHOOT, C_START, C_TRAP,
                      E_FULL, E_IN_GAME, E_NEED_PLAYERS, E_NO_ROOM, E_NOT_HOST,
                      MODE_EASY, MODE_NORMAL, MODE_HARD, BULLET_FREEZE,
                      S_ERROR, S_OVER, S_PONG, S_ROOM, pack_name, read_name, ws_accept, ws_frame, ws_read)

CLIENT_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "client"))
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}
MAX_WRITE_BUFFER = 256 * 1024   # a client this far behind is dropped instead of slowing everyone

rooms = {}
PORT = 8000   # set in main(); in-process bots connect back to it


class Conn:
    def __init__(self, writer):
        self.writer = writer
        self.room = None
        self.pid = None
        self.closed = False

    def send_frame(self, frame):
        if self.closed or self.writer.transport.is_closing():
            return
        if self.writer.transport.get_write_buffer_size() > MAX_WRITE_BUFFER:
            self.close()
            return
        self.writer.write(frame)

    def send(self, payload):
        self.send_frame(ws_frame(payload))

    def close(self):
        self.closed = True
        self.writer.close()


class Room:
    def __init__(self, code):
        self.code = code
        self.members = {}   # pid -> (name, Conn)
        self.host = None
        self.mode = MODE_EASY
        self.game = None
        self.task = None
        self.bots = []      # Bot players this room's host added; they connect like any client

    def bot_pids(self):
        return {b.me for b in self.bots}

    def add_bot(self):
        names = {n for n, _ in self.members.values()} | {b.name for b in self.bots}   # incl. bots still joining
        n = next(i for i in range(1, MAX_PLAYERS + 2) if f"Bot_{i}" not in names)
        bot = Bot(f"Bot_{n}", "127.0.0.1", PORT)
        self.bots.append(bot)
        asyncio.create_task(bot.connect(self.code))

    def broadcast(self, payload):
        frame = ws_frame(payload)   # encode once, write to everyone
        for _, conn in self.members.values():
            conn.send_frame(frame)

    def send_info(self):
        names = b"".join(bytes([pid]) + pack_name(name) for pid, (name, _) in self.members.items())
        for pid, (_, conn) in self.members.items():
            conn.send(struct.pack("<BIBBBBB", S_ROOM, self.code, pid, self.host, self.game is not None,
                                  self.mode, len(self.members)) + names)

    def add(self, name, conn):
        pid = next(i for i in range(MAX_PLAYERS) if i not in self.members)
        name = name or f"Player_#{pid + 1:02d}"
        taken = {n for n, _ in self.members.values()}
        unique, k = name, 2
        while unique in taken:   # two "Player_#01"s would be impossible to tell apart
            unique, k = f"{name}_{k}", k + 1
        self.members[pid] = (unique, conn)
        conn.room, conn.pid = self, pid
        if self.host is None:
            self.host = pid
        self.send_info()

    def remove(self, conn):
        self.members.pop(conn.pid, None)
        conn.room = None
        if self.game:
            self.game.remove(conn.pid)
        self.bots = [b for b in self.bots if b.me != conn.pid]
        people = [pid for pid in self.members if pid not in self.bot_pids()]
        if not people:   # only bots left: send them home too
            for b in self.bots:
                b.close()
            self.bots = []
        if not self.members:
            if self.task:
                self.task.cancel()
            rooms.pop(self.code, None)
            return
        if self.host == conn.pid or self.host not in self.members:
            self.host = min(people or self.members)
        self.send_info()

    def flush(self):
        for pid, payload in self.game.out:
            if pid is None:
                self.broadcast(payload)
            elif pid in self.members:
                self.members[pid][1].send(payload)
        self.game.out.clear()

    def start(self):
        self.game = Game([(pid, name) for pid, (name, _) in self.members.items()], mode=self.mode)
        self.broadcast(self.game.start_message())
        self.task = asyncio.create_task(self.run())

    async def run(self):
        try:
            await self._loop()
        except asyncio.CancelledError:
            raise
        except Exception:
            traceback.print_exc()   # a crashed round ends as a humans' win instead of freezing the room
            self.game.winner = 0
            self.broadcast(bytes([S_OVER, 0]))
            self.game = self.task = None
            self.send_info()

    async def _loop(self):
        """Fixed 60 Hz tick; a snapshot goes out every tick that something changed."""
        g = self.game
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while g.winner is None:
            g.tick()
            self.flush()
            snap = g.snapshot()
            if snap:
                self.broadcast(snap)
            next_at += DT
            delay = next_at - loop.time()
            if delay < -0.25:   # far behind (laptop slept?): don't try to catch up
                next_at = loop.time()
            await asyncio.sleep(max(0.0, delay))
        self.broadcast(bytes([S_OVER, g.winner]))
        self.game = self.task = None
        self.send_info()


def new_code():
    while True:
        code = random.randint(100000, 999999)   # spec 2.1: six-digit room number
        if code not in rooms:
            return code


def on_message(conn, data):
    op = data[0]
    if op == C_PING:
        conn.send(bytes([S_PONG]) + data[1:3])
        return
    room = conn.room
    if room is None:
        if op == C_CREATE:
            code = new_code()
            rooms[code] = Room(code)
            rooms[code].add(read_name(data, 1), conn)
        elif op == C_JOIN:
            target = rooms.get(struct.unpack_from("<I", data, 1)[0])
            if target is None:
                conn.send(bytes([S_ERROR, E_NO_ROOM]))
            elif target.game is not None:
                conn.send(bytes([S_ERROR, E_IN_GAME]))
            elif len(target.members) >= MAX_PLAYERS:
                conn.send(bytes([S_ERROR, E_FULL]))
            else:
                target.add(read_name(data, 5), conn)
        return
    g = room.game
    if op in (C_ADD_BOT, C_REMOVE_BOT):
        if room.host != conn.pid:
            conn.send(bytes([S_ERROR, E_NOT_HOST]))
        elif g is not None:
            pass
        elif op == C_ADD_BOT:
            if len(room.members) >= MAX_PLAYERS:
                conn.send(bytes([S_ERROR, E_FULL]))
            else:
                room.add_bot()
        elif room.bots:
            room.bots.pop().close()
        return
    if op == C_SET_MODE:
        if room.host != conn.pid:
            conn.send(bytes([S_ERROR, E_NOT_HOST]))
        elif g is None and len(data) >= 2 and data[1] in (MODE_EASY, MODE_NORMAL, MODE_HARD):
            room.mode = data[1]
            room.send_info()
        return
    if op == C_START:
        if room.host != conn.pid:
            conn.send(bytes([S_ERROR, E_NOT_HOST]))
        elif len(room.members) < MIN_PLAYERS:
            conn.send(bytes([S_ERROR, E_NEED_PLAYERS]))
        elif g is None:
            room.start()
        return
    if g is None:
        return
    if op == C_POS:
        x, y = struct.unpack_from("<HH", data, 1)
        g.move(conn.pid, g.unq(x), g.unq(y))
    elif op == C_RED:
        g.red_light(conn.pid)
    elif op == C_SHOOT:
        kind = data[1] if len(data) >= 2 else BULLET_FREEZE
        g.shoot(conn.pid, kind)
        
    elif op == C_TRAP and len(data) == 1:  # opcode only; no client-supplied coordinates
        g.place_trap(conn.pid)
    room.flush()


async def serve_ws(reader, writer, headers):
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {ws_accept(headers['sec-websocket-key'])}\r\n\r\n").encode())
    sock = writer.get_extra_info("socket")
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # never batch small packets
    conn = Conn(writer)
    try:
        while not conn.closed:
            op, data = await ws_read(reader, 4096)
            if op == 8:     # close
                break
            if op == 9:     # ping
                conn.send_frame(ws_frame(data, 10))
            elif op in (1, 2) and data:
                try:
                    on_message(conn, data)
                except (struct.error, IndexError):
                    pass    # malformed message: ignore it
    except (asyncio.IncompleteReadError, ConnectionError, ValueError):
        pass
    finally:
        if conn.room:
            conn.room.remove(conn)
        conn.close()


def serve_file(writer, path):
    path = path.split("?", 1)[0]
    rel = "index.html" if path in ("/", "") else path.lstrip("/")
    full = os.path.realpath(os.path.join(CLIENT_DIR, rel))
    if not full.startswith(CLIENT_DIR + os.sep) or not os.path.isfile(full):
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\nConnection: close\r\n\r\nNot found")
        return
    with open(full, "rb") as f:
        body = f.read()
    ctype = CONTENT_TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
    writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                  "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode() + body)


async def handle(reader, writer):
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        lines = head.decode("latin-1").split("\r\n")
        _, path, _ = lines[0].split(" ", 2)
        headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError):
        writer.close()
        return
    if headers.get("upgrade", "").lower() == "websocket" and "sec-websocket-key" in headers:
        await serve_ws(reader, writer, headers)
        return
    serve_file(writer, path)
    try:
        await writer.drain()
    except ConnectionError:
        pass
    writer.close()


def lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))   # no packet is sent; this just picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--seconds", type=int, default=game.GAME_SECONDS, help="round length (for testing)")
    args = ap.parse_args()
    global PORT
    PORT = args.port
    game.GAME_SECONDS = args.seconds
    server = await asyncio.start_server(handle, "0.0.0.0", args.port)
    print(f"線上紅綠燈 server running")
    print(f"  this computer:  http://localhost:{args.port}")
    ip = lan_ip()
    if ip:
        print(f"  same Wi-Fi:     http://{ip}:{args.port}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
