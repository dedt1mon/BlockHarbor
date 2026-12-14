"""The M3 wire never grants identity, paths or an unbounded allocation."""

import hashlib
import json
import unittest

from launcher import room_wire as wire


class RoomWireTests(unittest.TestCase):
    def base(self, kind, **fields):
        return {"type": kind, "epoch": "1" * 32, "peerEpoch": "2" * 32,
                "messageId": "3" * 32, **fields}

    def logical(self, kind, **fields):
        return {"type": kind, "requestId": "4" * 32, **fields}

    def raw(self, header, body=b"", *, version=wire.VERSION, magic=wire.MAGIC):
        return wire.PREFIX.pack(magic, version, len(header), len(body)) + header + body

    def test_binary_chunk_round_trip_has_no_json_encoding_of_body(self):
        body = bytes(range(256)) * (wire.MAX_CHUNK // 256)
        header = self.base("chunk", sequence=1, offset=0)
        raw = wire.encode(header, body)
        frame = wire.decode(raw)
        self.assertEqual(frame.payload, body)
        self.assertTrue(raw.endswith(body))
        self.assertEqual(dict(frame.header), header)
        self.assertLessEqual(len(raw), wire.MAX_FRAME)
        with self.assertRaises(TypeError):
            frame.header["epoch"] = "0" * 32

    def test_every_logical_operation_has_only_its_declared_fields(self):
        room = {"roomId": "5" * 32, "revision": 1}
        offer = {**room, "offerId": "6" * 32}
        obj = {**offer, "objectId": "7" * 64}
        rows = [
            (self.logical("rooms-request"), b""),
            (self.logical("rooms"), b"[]"),
            (self.logical("offer-request", **room), b""),
            (self.logical("offer", **offer, snapshotId="8" * 64), b"{}"),
            (self.logical("revoke", **offer, reason="changed"), b""),
            (self.logical("object-request", **obj, offset=0, length=3), b""),
            (self.logical("object-data", **obj, offset=0, length=3), b"abc"),
            (self.logical("object-refused", **obj, reason="forbidden"), b""),
        ]
        for header, body in rows:
            with self.subTest(kind=header["type"]):
                self.assertEqual(wire.message(header, body), header)
                for key in ("peerId", "authenticated", "url", "path", "command"):
                    with self.assertRaises(wire.WireError):
                        wire.message({**header, key: "untrusted"}, body)
                with self.assertRaises(wire.WireError):
                    wire.message({k: v for k, v in header.items() if k != "requestId"}, body)

    def test_body_bounds_apply_before_reassembly(self):
        room = {"roomId": "5" * 32, "revision": wire.MAX_REVISION,
                "offerId": "6" * 32, "snapshotId": "7" * 64}
        header = self.logical("offer", **room)
        valid = self.base("begin", size=wire.MAX_OFFER, sha256="8" * 64, header=header)
        frame = wire.decode(wire.encode(valid))
        self.assertEqual(frame.header["size"], wire.MAX_OFFER)
        with self.assertRaises(TypeError):
            frame.header["header"]["revision"] = 2
        for size in (0, wire.MAX_OFFER + 1, True, 1.0, -1):
            with self.subTest(size=size), self.assertRaises(wire.WireError):
                wire.encode({**valid, "size": size})
        for size in (0, wire.MAX_ROOMS + 1):
            with self.assertRaises(wire.WireError):
                wire.message_header(self.logical("rooms"), size)

    def test_object_ranges_have_exact_integer_bounds_and_body_lengths(self):
        header = self.logical("object-data", roomId="5" * 32, revision=1,
                              offerId="6" * 32, objectId="7" * 64,
                              offset=wire.MAX_OBJECT - wire.MAX_OBJECT_CHUNK,
                              length=wire.MAX_OBJECT_CHUNK)
        self.assertEqual(wire.message_header(header, wire.MAX_OBJECT_CHUNK), header)
        for changes, size in [({"offset": -1}, wire.MAX_OBJECT_CHUNK),
                              ({"offset": wire.MAX_OBJECT}, wire.MAX_OBJECT_CHUNK),
                              ({"length": 0}, 0), ({"length": True}, 1),
                              ({"revision": True}, wire.MAX_OBJECT_CHUNK),
                              ({"revision": wire.MAX_REVISION + 1}, wire.MAX_OBJECT_CHUNK),
                              ({"objectId": "A" * 64}, wire.MAX_OBJECT_CHUNK),
                              ({}, wire.MAX_OBJECT_CHUNK - 1)]:
            with self.subTest(changes=changes, size=size), self.assertRaises(wire.WireError):
                wire.message_header({**header, **changes}, size)

    def test_strict_json_rejects_duplicate_nested_keys_floats_nan_and_bad_utf8(self):
        values = [b'{"type":"hello","epoch":"1","epoch":"2"}',
                  b'{"outer":{"same":1,"same":2}}', b'{"number":1.0}',
                  b'{"number":NaN}', b'{"number":Infinity}', b'\xff',
                  b'\xef\xbb\xbf{}', b'{} trailing', b'[' * 1100 + b']' * 1100]
        for raw in values:
            with self.subTest(raw=raw[:60]), self.assertRaises(wire.WireError):
                wire.loads(raw)
        self.assertEqual(wire.loads(b'{"a":[1,true,null]}'), {"a": [1, True, None]})

    def test_closed_physical_schema_refuses_version_fields_and_body_in_control(self):
        valid = {"type": "hello", "epoch": "1" * 32}
        for header in [{**valid, "peerId": "76561198000000000"},
                       {**valid, "version": 1}, {**valid, "epoch": "x" * 32},
                       {"type": "unknown", "epoch": "1" * 32},
                       {"type": True, "epoch": "1" * 32}]:
            with self.subTest(header=header), self.assertRaises(wire.WireError):
                wire.decode(self.raw(json.dumps(header).encode()))
        with self.assertRaises(wire.WireError):
            wire.encode(valid, b"unexpected")
        with self.assertRaises(wire.WireError):
            wire.encode(valid, bytearray())
        for version in (0, 1, wire.VERSION + 1, 255):
            with self.assertRaises(wire.WireError):
                wire.decode(self.raw(wire.json_bytes(valid), version=version))

    def test_envelope_declared_lengths_trailing_bytes_and_maximums_are_exact(self):
        raw = wire.encode({"type": "hello", "epoch": "1" * 32})
        for malformed in (raw[:-1], raw + b"\x00", raw.replace(wire.MAGIC, b"FAIL", 1),
                          b"x" * (wire.MAX_FRAME + 1), wire.PREFIX.pack(wire.MAGIC, 1, 0, 0),
                          self.raw(b" " * (wire.MAX_HEADER + 1)), bytearray(raw)):
            with self.subTest(length=len(malformed)), self.assertRaises(wire.WireError):
                wire.decode(malformed)
        with self.assertRaises(wire.WireError):
            wire.encode(self.base("chunk", sequence=1, offset=0), b"x" * (wire.MAX_CHUNK + 1))

    def test_ack_and_cancel_are_bound_to_finite_fields(self):
        header = self.base("ack", sequence=0, offset=0, frameSha256=hashlib.sha256(b"a").hexdigest())
        self.assertEqual(dict(wire.decode(wire.encode(header)).header), header)
        for changes in ({"sequence": True}, {"sequence": -1},
                        {"sequence": wire.MAX_SEQUENCE + 1}, {"offset": -1},
                        {"frameSha256": "0" * 63}):
            with self.assertRaises(wire.WireError):
                wire.encode({**header, **changes})
        for reason in wire.REASONS:
            wire.decode(wire.encode(self.base("cancel", reason=reason)))
        with self.assertRaises(wire.WireError):
            wire.encode(self.base("cancel", reason="http://host/private"))


if __name__ == "__main__":
    unittest.main()
