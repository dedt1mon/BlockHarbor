"""Private-pipe process fixture only: no SDK, Steam client or game is contacted."""
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from launcher.steam_bridge import OPEN, READY, DATA, EOF, CLOSE, decode, encode
from launcher.steam_bridge_session import ID, PRODUCTION_READY, packet, read_packet
from tests.fixtures.steam_production_bundle import FIXTURE_APP_ID

SELF = 0x0110000100000000 + 101
FRIEND = 0x0110000100000000 + 202
OWNER = 0x0110000100000000 + 303
mode = sys.argv[1] if len(sys.argv) > 1 else "normal"


def emit(kind, request, payload=b""):
    sys.stdout.buffer.write(packet(kind, request, payload)); sys.stdout.buffer.flush()


if mode == "development-hello":
    emit(128, 0, ID.pack(SELF))
elif mode == "pre-hello-offer":
    emit(139, 0, struct.pack("!QQ", OWNER, 999))
elif mode != "silent":
    hello = PRODUCTION_READY.pack(2 if mode == "wrong-version" else 1, FIXTURE_APP_ID,
                                  480 if mode == "wrong-app-id" else FIXTURE_APP_ID,
                                  101 if mode == "invalid-self" else SELF)
    emit(138, 0, hello)
    if mode == "duplicate-hello":
        emit(138, 0, hello)

nonce = b"p" * 32
outgoing = {}
try:
    while True:
        kind, request, body = read_packet(sys.stdin.buffer)
        if kind == 1:
            name = b"Offline fixture friend"
            emit(129, request, struct.pack("!HQH", 1, FRIEND, len(name)) + name)
            emit(139, 0, struct.pack("!QQ", OWNER, 999))
        elif kind == 2:
            emit(130, request, ID.pack(555))
        elif kind == 3:
            emit(134, request, body)
        elif kind == 4:
            emit(132, request, ID.pack(FRIEND if mode == "wrong-owner" else OWNER) + body + nonce)
        elif kind == 5:
            target = ID.unpack_from(body)[0]
            message, room, stream, incoming_sequence, data = decode(body[8:])
            emit(137, 0, ID.pack(target) + room + struct.pack("!III", stream, incoming_sequence, len(body) - 8))
            if room != nonce or target != OWNER:
                raise RuntimeError("Fixture received an unexpected room")
            sequence = outgoing.get(stream, 0)
            if message == OPEN:
                response = encode(READY, nonce, stream, sequence)
            elif message == DATA:
                response = encode(DATA, nonce, stream, sequence, data)
            elif message == EOF:
                response = encode(EOF, nonce, stream, sequence)
            elif message == CLOSE:
                response = encode(CLOSE, nonce, stream, sequence)
            else:
                raise RuntimeError("Fixture received an unexpected frame")
            outgoing[stream] = sequence + 1
            emit(133, 0, ID.pack(OWNER) + response)
        elif kind == 6:
            outgoing.clear(); emit(135, request)
        elif kind == 7:
            break
        elif kind == 8:
            emit(136, request, body)
        elif kind == 9:
            emit(140, request, body)
        else:
            raise RuntimeError("Fixture received an unexpected command")
except (EOFError, BrokenPipeError):
    pass
