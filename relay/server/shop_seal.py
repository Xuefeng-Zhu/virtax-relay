import hashlib
import json
import struct
import zlib

__all__ = ["seal", "reconcile", "check_png"]

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MIN_DIMENSION = 100
_MAX_DIMENSION = 4200
_LEGAL_FILTERS = (0, 1, 2, 3, 4)


def _sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def seal(report):
    """Lower-hex SHA-256 of the canonical JSON encoding of the whole report.

    Canonical form: json.dumps with sort_keys=True, compact separators,
    ensure_ascii=True and allow_nan=False, encoded as UTF-8.
    """
    payload = json.dumps(
        report,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return _sha256_hex(payload.encode("utf-8"))


def reconcile(v, report, check_event):
    """Reconcile the event log in *v* against *report*.

    Replays each shop_* event in order through check_event and matches every
    turn in report["turns"] to a unique shop_intent / shop_result pair.
    Raises ValueError on any mismatch.
    """
    if not isinstance(v, dict):
        raise ValueError("v must be a dict")
    run_id = v.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("v['run_id'] must be a non-empty string")
    events = v.get("events")
    if not isinstance(events, list):
        raise ValueError("v['events'] must be a list")
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("every event in v['events'] must be a dict")
    if not callable(check_event):
        raise ValueError("check_event must be callable")

    shop_events = [
        event
        for event in events
        if isinstance(event.get("kind"), str) and event["kind"].startswith("shop_")
    ]
    if not shop_events:
        raise ValueError("v['events'] contains no shop_* events")

    last = shop_events[-1]
    if last.get("kind") != "shop_phase" or last.get("tag") != "verify":
        raise ValueError("last shop_* event must be a shop_phase tagged 'verify'")
    try:
        expected_seal = seal(report)
    except (TypeError, ValueError) as exc:
        raise ValueError("report cannot be sealed: %s" % exc) from exc
    if last.get("report_sha256") != expected_seal:
        raise ValueError("report_sha256 does not match seal(report)")

    prefix = []
    for event in shop_events:
        check_event(event["kind"], event, {"events": list(prefix)})
        prefix.append(event)

    if not isinstance(report, dict):
        raise ValueError("report must be a dict")
    turns = report.get("turns")
    if not isinstance(turns, dict):
        raise ValueError("report['turns'] must be a dict mapping tag to turn dict")

    intents = [e for e in shop_events if e.get("kind") == "shop_intent"]
    results = [e for e in shop_events if e.get("kind") == "shop_result"]
    used_intents = set()
    used_results = set()

    for tag, turn in turns.items():
        if not isinstance(tag, str):
            raise ValueError("turn tags must be strings")
        if not isinstance(turn, dict):
            raise ValueError("turn %r must be a dict" % (tag,))
        for field in ("role", "prompt", "raw", "meta"):
            if field not in turn:
                raise ValueError("turn %r is missing field %r" % (tag, field))
        role = turn["role"]
        prompt = turn["prompt"]
        raw = turn["raw"]
        meta = turn["meta"]
        if not isinstance(role, str):
            raise ValueError("turn %r has a non-string role" % (tag,))
        if not isinstance(prompt, str):
            raise ValueError("turn %r has a non-string prompt" % (tag,))
        if not isinstance(raw, str):
            raise ValueError("turn %r has a non-string raw" % (tag,))

        prompt_sha256 = _sha256_hex(prompt.encode("utf-8"))

        intent_matches = [e for e in intents if e.get("tag") == tag and e.get("role") == role]
        if len(intent_matches) != 1:
            raise ValueError(
                "turn %r must match exactly one shop_intent (found %d)" % (tag, len(intent_matches))
            )
        intent = intent_matches[0]
        if intent.get("sha256") != prompt_sha256:
            raise ValueError("shop_intent sha256 mismatch for turn %r" % (tag,))

        result_matches = [e for e in results if e.get("tag") == tag and e.get("role") == role]
        if len(result_matches) != 1:
            raise ValueError(
                "turn %r must match exactly one shop_result (found %d)" % (tag, len(result_matches))
            )
        result = result_matches[0]
        if result.get("answer") != raw:
            raise ValueError("shop_result answer mismatch for turn %r" % (tag,))
        if result.get("meta") != meta:
            raise ValueError("shop_result meta mismatch for turn %r" % (tag,))

        if id(intent) in used_intents or id(result) in used_results:
            raise ValueError("duplicate turn mapping for tag %r" % (tag,))
        used_intents.add(id(intent))
        used_results.add(id(result))

    if len(used_intents) != len(intents):
        raise ValueError("extra shop_intent events with no matching turn")
    if len(used_results) != len(results):
        raise ValueError("extra shop_result events with no matching turn")
    return True


def check_png(bytes_data):
    """Validate PNG bytes using only struct and zlib.

    Checks the signature, chunk bounds, per-chunk CRC32, IHDR first,
    8-bit RGB/RGBA non-interlaced dimensions in [100, 4200], bounded
    zlib decompression of the complete IDAT pixel data with the expected
    stride, a legal filter byte per row, and IEND as the exact end.
    Raises ValueError on any mismatch.
    """
    if not isinstance(bytes_data, (bytes, bytearray, memoryview)):
        raise ValueError("PNG data must be bytes-like")
    data = bytes(bytes_data)
    if data[:8] != _PNG_SIGNATURE:
        raise ValueError("invalid PNG signature")

    size = len(data)
    pos = 8
    index = 0
    ihdr = None
    idat_parts = []
    saw_iend = False

    while pos < size:
        if size - pos < 8:
            raise ValueError("truncated chunk header at offset %d" % pos)
        (length,) = struct.unpack_from(">I", data, pos)
        ctype = data[pos + 4 : pos + 8]
        payload_start = pos + 8
        payload_end = payload_start + length
        chunk_end = payload_end + 4
        if chunk_end > size:
            raise ValueError("chunk %r overruns the data bounds" % (ctype,))
        payload = data[payload_start:payload_end]
        (stored_crc,) = struct.unpack_from(">I", data, payload_end)
        actual_crc = zlib.crc32(payload, zlib.crc32(ctype)) & 0xFFFFFFFF
        if actual_crc != stored_crc:
            raise ValueError("CRC mismatch in chunk %r" % (ctype,))

        if index == 0 and ctype != b"IHDR":
            raise ValueError("the first chunk must be IHDR")

        if ctype == b"IHDR":
            if ihdr is not None:
                raise ValueError("duplicate IHDR chunk")
            if length != 13:
                raise ValueError("IHDR chunk must be exactly 13 bytes")
            (width, height, bit_depth, color_type, compression, filter_method, interlace) = (
                struct.unpack(">IIBBBBB", payload)
            )
            if bit_depth != 8:
                raise ValueError("only 8-bit channels are supported")
            if color_type not in (2, 6):
                raise ValueError("only RGB and RGBA color types are supported")
            if compression != 0 or filter_method != 0:
                raise ValueError("unsupported compression or filter method")
            if interlace != 0:
                raise ValueError("interlaced images are not supported")
            if not (_MIN_DIMENSION <= width <= _MAX_DIMENSION):
                raise ValueError("width out of supported range")
            if not (_MIN_DIMENSION <= height <= _MAX_DIMENSION):
                raise ValueError("height out of supported range")
            ihdr = (width, height, color_type)
        elif ctype == b"IDAT":
            if ihdr is None:
                raise ValueError("IDAT chunk before IHDR")
            idat_parts.append(payload)
        elif ctype == b"IEND":
            if length != 0:
                raise ValueError("IEND chunk must be empty")
            if chunk_end != size:
                raise ValueError("IEND must be the exact end of the data")
            saw_iend = True
            break

        pos = chunk_end
        index += 1

    if not saw_iend:
        raise ValueError("missing IEND chunk")
    if ihdr is None:
        raise ValueError("missing IHDR chunk")
    if not idat_parts:
        raise ValueError("missing IDAT chunk")

    width, height, color_type = ihdr
    channels = 3 if color_type == 2 else 4
    stride = width * channels
    row_size = stride + 1
    expected = height * row_size

    decomp = zlib.decompressobj()
    pieces = []
    total = 0
    try:
        pending = b"".join(idat_parts)
        while True:
            piece = decomp.decompress(pending, expected + 1 - total)
            if piece:
                pieces.append(piece)
                total += len(piece)
            if total > expected:
                raise ValueError("IDAT data decompresses past the expected size")
            if decomp.eof:
                break
            pending = decomp.unconsumed_tail
            if not pending:
                raise ValueError("IDAT zlib stream is incomplete")
    except zlib.error as exc:
        raise ValueError("invalid IDAT zlib stream: %s" % exc) from exc

    if decomp.unconsumed_tail or decomp.unused_data:
        raise ValueError("trailing data after the IDAT zlib stream")
    tail = decomp.flush()
    if tail:
        pieces.append(tail)
        total += len(tail)
    if total != expected:
        raise ValueError("pixel data has %d bytes, expected %d" % (total, expected))

    raw = b"".join(pieces)
    for y in range(height):
        filter_byte = raw[y * row_size]
        if filter_byte not in _LEGAL_FILTERS:
            raise ValueError("illegal filter byte %d on row %d" % (filter_byte, y))
    return True
