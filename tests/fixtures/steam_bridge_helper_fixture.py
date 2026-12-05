"""Controlled private-pipe fixture. No Steam SDK, accounts, friends or networking."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from launcher.steam_bridge import OPEN, READY, DATA, EOF, CLOSE, decode, encode
from launcher.steam_bridge_session import ID, packet, read_packet


def emit(kind, request, payload=b""):
    sys.stdout.buffer.write(packet(kind, request, payload)); sys.stdout.buffer.flush()


emit(128, 0, ID.pack(101))
nonce = b"f" * 32
outgoing = {}
try:
    while True:
        kind, request, body = read_packet(sys.stdin.buffer)
        if kind == 1:
            name = b"Fixture friend"
            emit(129, request, struct.pack("!HQH", 1, 202, len(name)) + name)
            emit(131, 0, struct.pack("!QQ", 303, 999))
        elif kind == 2:
            emit(130, request, ID.pack(555))
        elif kind == 3:
            emit(134, request, body)
        elif kind == 4:
            emit(132, request, ID.pack(303) + body + nonce)
        elif kind == 5:
            target = ID.unpack_from(body)[0]
            message, room, stream, incoming_sequence, data = decode(body[8:])
            emit(137, 0, ID.pack(target) + room + struct.pack("!III", stream, incoming_sequence, len(body) - 8))
            if room != nonce or target != 303:
                raise RuntimeError("Fixture received unexpected room")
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
                raise RuntimeError("Fixture received unexpected frame")
            outgoing[stream] = sequence + 1
            emit(133, 0, ID.pack(303) + response)
        elif kind == 6:
            outgoing.clear(); emit(135, request)
        elif kind == 7:
            break
        elif kind == 8:
            emit(136, request, body)
        else:
            raise RuntimeError("Fixture received unexpected command")
except EOFError:
    pass
