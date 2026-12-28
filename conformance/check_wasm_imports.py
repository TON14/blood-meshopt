#!/usr/bin/env python3
"""Verify a WebAssembly binary is valid, has code, declares zero imports, and exports required symbols."""
from pathlib import Path
import argparse
import gzip
import sys

WASM_MAGIC = b"\x00asm"
WASM_VERSION = b"\x01\x00\x00\x00"


def read_uleb128(data: bytes, pos: int, end: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if pos >= end:
            raise ValueError(f"truncated ULEB128 at byte {pos}")
        byte = data[pos]
        pos += 1
        if shift == 28 and (byte & 0xf0) != 0:
            raise ValueError(f"ULEB128 overflows u32 at byte {pos - 1}")
        value |= (byte & 0x7f) << shift
        if (byte & 0x80) == 0:
            return value, pos
        shift += 7
        if shift > 28:
            raise ValueError(f"ULEB128 too long at byte {pos - 1}")


def read_name(data: bytes, pos: int, end: int) -> tuple[str, int]:
    length, pos = read_uleb128(data, pos, end)
    if pos + length > end:
        raise ValueError(f"truncated WASM name at byte {pos}")
    raw = data[pos : pos + length]
    try:
        name = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"invalid UTF-8 in WASM name at byte {pos}: {exc}") from exc
    return name, pos + length


def inspect_wasm(data: bytes) -> tuple[list[tuple[str, str]], dict[str, int], int]:
    """Return (imports, exports_name_to_kind, code_body_count)."""
    if len(data) < 8:
        raise ValueError(f"file too short for WASM header ({len(data)} bytes)")
    if data[:4] != WASM_MAGIC:
        raise ValueError("invalid WASM magic bytes")
    if data[4:8] != WASM_VERSION:
        raise ValueError(f"unsupported WASM version: {data[4:8].hex()}")

    pos = 8
    total = len(data)
    imports: list[tuple[str, str]] = []
    exports: dict[str, int] = {}
    code_count = 0
    seen_import_section = False
    seen_export_section = False
    seen_code_section = False

    while pos < total:
        section_id = data[pos]
        pos += 1
        if section_id > 13:
            raise ValueError(f"invalid WASM section id {section_id} at byte {pos - 1}")
        section_size, pos = read_uleb128(data, pos, total)
        section_end = pos + section_size
        if section_end > total:
            raise ValueError(
                f"truncated WASM section {section_id}: needs {section_size} bytes at {pos}, only {total - pos} remain"
            )

        if section_id == 2:
            if seen_import_section:
                raise ValueError("duplicate WASM Import section")
            seen_import_section = True
            count, ipos = read_uleb128(data, pos, section_end)
            for _ in range(count):
                mod, ipos = read_name(data, ipos, section_end)
                field, ipos = read_name(data, ipos, section_end)
                if ipos >= section_end:
                    raise ValueError(f"truncated import descriptor for {mod}.{field}")
                kind = data[ipos]
                ipos += 1
                if kind == 0:  # func: typeidx
                    _, ipos = read_uleb128(data, ipos, section_end)
                elif kind == 1:  # table: reftype + limits
                    if ipos >= section_end:
                        raise ValueError(f"truncated table import for {mod}.{field}")
                    ipos += 1
                    flags, ipos = read_uleb128(data, ipos, section_end)
                    _, ipos = read_uleb128(data, ipos, section_end)
                    if flags & 0x01:
                        _, ipos = read_uleb128(data, ipos, section_end)
                elif kind == 2:  # mem: limits
                    flags, ipos = read_uleb128(data, ipos, section_end)
                    _, ipos = read_uleb128(data, ipos, section_end)
                    if flags & 0x01:
                        _, ipos = read_uleb128(data, ipos, section_end)
                elif kind == 3:  # global: valtype + mut
                    if ipos + 2 > section_end:
                        raise ValueError(f"truncated global import for {mod}.{field}")
                    ipos += 2
                elif kind == 4:  # tag: attribute + typeidx
                    if ipos >= section_end:
                        raise ValueError(f"truncated tag import for {mod}.{field}")
                    ipos += 1
                    _, ipos = read_uleb128(data, ipos, section_end)
                else:
                    raise ValueError(f"unknown import kind {kind} for {mod}.{field}")
                imports.append((mod, field))
            if ipos != section_end:
                raise ValueError(f"trailing bytes in WASM Import section ({section_end - ipos} bytes)")

        elif section_id == 7:
            if seen_export_section:
                raise ValueError("duplicate WASM Export section")
            seen_export_section = True
            count, epos = read_uleb128(data, pos, section_end)
            for _ in range(count):
                name, epos = read_name(data, epos, section_end)
                if epos >= section_end:
                    raise ValueError(f"truncated export descriptor for {name}")
                kind = data[epos]
                epos += 1
                if kind > 4:
                    raise ValueError(f"unknown export kind {kind} for {name}")
                _, epos = read_uleb128(data, epos, section_end)
                if name in exports:
                    raise ValueError(f"duplicate WASM export name: {name}")
                exports[name] = kind
            if epos != section_end:
                raise ValueError(f"trailing bytes in WASM Export section ({section_end - epos} bytes)")

        elif section_id == 10:
            if seen_code_section:
                raise ValueError("duplicate WASM Code section")
            seen_code_section = True
            code_count, cpos = read_uleb128(data, pos, section_end)
            for i in range(code_count):
                body_size, cpos = read_uleb128(data, cpos, section_end)
                if cpos + body_size > section_end:
                    raise ValueError(f"truncated WASM code body {i}")
                cpos += body_size
            if cpos != section_end:
                raise ValueError(f"trailing bytes in WASM Code section ({section_end - cpos} bytes)")

        pos = section_end

    if not seen_code_section or code_count == 0:
        raise ValueError("WASM module contains no code bodies (empty module)")

    return imports, exports, code_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify a WASM binary is valid, has code, declares 0 imports, and exports required functions."
    )
    parser.add_argument("wasm_path", type=Path, help="Path to .wasm file")
    parser.add_argument(
        "--require-export",
        action="append",
        default=[],
        help="Function export name (kind=0x00) that must be present (repeatable).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    wasm_path = args.wasm_path
    if not wasm_path.is_file():
        print(f"FAIL: file not found: {wasm_path}", file=sys.stderr)
        return 2

    data = wasm_path.read_bytes()
    try:
        imports, exports, code_count = inspect_wasm(data)
    except ValueError as exc:
        print(f"FAIL: invalid WASM {wasm_path}: {exc}", file=sys.stderr)
        return 1

    raw_size = len(data)
    gzip_size = len(gzip.compress(data, compresslevel=9))

    if imports:
        listed = ", ".join(f"{mod}.{field}" for mod, field in imports)
        print(
            f"FAIL: {wasm_path} declares {len(imports)} import(s): {listed} "
            f"(raw={raw_size} B, gzip-9={gzip_size} B)",
            file=sys.stderr,
        )
        return 1

    missing_exports = [name for name in args.require_export if exports.get(name) != 0x00]
    if missing_exports:
        print(
            f"FAIL: {wasm_path} missing required function export(s): {', '.join(missing_exports)} "
            f"(found={sorted(exports.keys())})",
            file=sys.stderr,
        )
        return 1

    exp_note = f", verified exports={args.require_export}" if args.require_export else ""
    print(
        f"OK: {wasm_path} has 0 imports, {code_count} code bodies{exp_note} "
        f"(raw={raw_size} B, gzip-9={gzip_size} B)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
