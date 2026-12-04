"""Wire protocol shared by the server and the bots: opcodes, flags and WebSocket framing.

Every game message is one binary WebSocket frame: 1 opcode byte followed by
little-endian fields. Positions are u16 fractions of the arena side (0..65535),
so a player update is 6 bytes no matter how big the map is.
"""
import asyncio
import base64
import hashlib
import os
import struct

# client -> server
C_CREATE = 0x01  # [name_len u8][name utf-8]
C_JOIN = 0x02    # [room u32][name_len u8][name utf-8]
C_START = 0x03
C_PING = 0x04    # [seq u16], echoed back as S_PONG
C_ADD_BOT = 0x05     # host only, in the lobby
C_REMOVE_BOT = 0x06  # host only, removes the newest bot
C_ENABLE_RESUME = 0x07  # opt in before creating or joining a room
C_RESUME = 0x08         # [room u32][private token: 16 bytes]
C_LEAVE = 0x09          # release the seat, keep the WebSocket open
C_SETTINGS = 0x0A       # [difficulty u8][map u8][items u8], host only, lobby only; each 0/1/2
C_POS = 0x10     # [x u16][y u16]  own position (client-predicted, server-validated)
C_RED = 0x11     # enter red light
C_SHOOT = 0x12   # fire a freeze bullet
C_TRAP = 0x13    # place a slow trap at the server-known player position

# server -> client
S_ROOM = 0x81    # [room u32][you u8][host u8][playing u8][n u8] n x ([id u8][name_len u8][name])
S_ERROR = 0x82   # [code u8]
S_START = 0x83   # [seconds u16][k u8][k x f32][n u8] n x ([id u8][flags u8][x u16][y u16])
                 # f32 indices 16-18 = map level, bot difficulty, item speed (this round's settings)
S_SNAP = 0x84    # [n u8] n x ([id u8][flags u8][x u16][y u16])  only players that changed
                 # [m u8] m x ([bullet id u8, bit7 = ghost bullet][x u16][y u16])
S_ITEM = 0x85    # [1][id u8][type u8][x u16][y u16] spawn | [0][id u8] remove
S_SETPOS = 0x86  # [x u16][y u16]  server correction of your own position
S_OVER = 0x87    # [winner u8]  1 = ghosts, 0 = humans
S_PONG = 0x88    # [seq u16]
S_AMMO = 0x89    # [count u8]
S_TRAP = 0x8A    # [1][team/id u8][x u16][y u16][age ms u16, recovery only] | [0][team/id u8] remove
S_TRAP_READY = 0x8B  # [team u8][ready u8], team 0 = humans, 1 = ghosts
S_SESSION = 0x8C     # [grace period ms u16][private token: 16 bytes], sent only to its owner
S_RESUMED = 0x8D     # [playing u8][tick u32][remaining ms u32][initial human count u8]
S_LEFT = 0x8E        # acknowledges C_LEAVE
S_PRESENCE = 0x8F    # [offline player IDs, one u8 each]
S_SETTINGS = 0x90    # [difficulty u8][map u8][items u8], every member, after each S_ROOM and on each change

E_NO_ROOM, E_IN_GAME, E_FULL, E_NEED_PLAYERS, E_NOT_HOST = 1, 2, 3, 4, 5
E_RESUME_EXPIRED, E_RESUME_BUSY, E_WAIT_OFFLINE = 6, 7, 8
RESUME_TOKEN_BYTES = 16

# player flag bits (S_START / S_SNAP)
F_GHOST, F_ALIVE, F_RED, F_FROZEN, F_BOOST, F_SLOW = 1, 2, 4, 8, 16, 32

_WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_accept(key):
    return base64.b64encode(hashlib.sha1(key.encode() + _WS_GUID).digest()).decode()


def ws_frame(payload, opcode=2, masked=False):
    """Encode one unfragmented frame. Clients must mask, servers must not (RFC 6455)."""
    n = len(payload)
    mbit = 0x80 if masked else 0
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, mbit | n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, mbit | 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, mbit | 127, n)
    if not masked:
        return head + payload
    mask = os.urandom(4)
    return head + mask + _unmask(payload, mask)


def _unmask(data, mask):
    return bytes(b ^ mask[i & 3] for i, b in enumerate(data))


async def ws_read(reader, max_len=1 << 16):
    """Read one frame and return (opcode, payload). Our messages never fragment."""
    b0, b1 = await reader.readexactly(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack("!H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", await reader.readexactly(8))[0]
    if n > max_len:
        raise ValueError("frame too large")
    mask = await reader.readexactly(4) if b1 & 0x80 else None
    data = await reader.readexactly(n)
    return b0 & 0x0F, _unmask(data, mask) if mask else data


def pack_name(name):
    raw = name.encode("utf-8")[:24]
    return bytes([len(raw)]) + raw


def read_name(data, off):
    n = data[off]
    return data[off + 1:off + 1 + n].decode("utf-8", "ignore").strip()


async def open_ws(host, port, path="/ws"):
    """Minimal WebSocket client handshake (used by bots.py)."""
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode()
    writer.write(
        f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    head = await reader.readuntil(b"\r\n\r\n")
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        raise ConnectionError("WebSocket handshake failed")
    return reader, writer
