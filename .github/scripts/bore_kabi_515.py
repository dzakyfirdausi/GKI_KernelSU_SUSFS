#!/usr/bin/env python3
"""Relocate BORE 5.1.0's sched_entity burst_* fields into ANDROID_KABI_RESERVE slots.

On Android GKI 5.10 / 5.15 / 6.1, struct sched_entity reserves four u64 KABI
slots (32 bytes) at the tail of the struct. Leaving BORE's eight burst_* fields
inline shifts every subsequent member in struct sched_entity (and therefore
struct task_struct), breaking thousands of KMI symbol CRCs and causing stock
Unisoc / OEM vendor modules to fail loading or panic at boot.

Using ANDROID_KABI_USE(1..4, ...):
  - Preserves flat member access (`p->se.burst_score`, `se->burst_time`, etc.)
  - Collapses back to `ANDROID_KABI_RESERVE(1..4)` under `__GENKSYMS__`, giving
    0 KMI symbol CRC drift against stock `abi_gki_aarch64.xml` / `.stg`
  - Enforces compile-time `_Static_assert` size & alignment checks per 8B slot

Slot layout (4 x 8 bytes = 32 bytes, zero field narrowing):
  slot 1: u64 burst_time
  slot 2: u64 child_burst_last_cached
  slot 3: struct { u32 child_burst_cnt; u8 prev_burst_penalty; }
  slot 4: struct { u8 curr_burst_penalty; u8 burst_penalty;
                   u8 burst_score; u8 child_burst; }
"""

import sys

MARK = "/* bore-kabi: burst_* fields live in ANDROID_KABI_RESERVE(1..4) */"

SLOT_MACROS = (
    "#ifdef CONFIG_SCHED_BORE\n"
    "#define __BORE_KABI_SLOT3 struct { u32 child_burst_cnt; u8 prev_burst_penalty; }\n"
    "#define __BORE_KABI_SLOT4 struct { u8 curr_burst_penalty; u8 burst_penalty; \\\n"
    "\tu8 burst_score; u8 child_burst; }\n"
    "#endif /* CONFIG_SCHED_BORE */\n\n"
)

BORE_OLD = (
    "#ifdef CONFIG_SCHED_BORE\n"
    "\tu64\t\t\t\tburst_time;\n"
    "\tu8\t\t\t\tprev_burst_penalty;\n"
    "\tu8\t\t\t\tcurr_burst_penalty;\n"
    "\tu8\t\t\t\tburst_penalty;\n"
    "\tu8\t\t\t\tburst_score;\n"
    "\tu8\t\t\t\tchild_burst;\n"
    "\tu32\t\t\t\tchild_burst_cnt;\n"
    "\tu64\t\t\t\tchild_burst_last_cached;\n"
    "#endif // CONFIG_SCHED_BORE\n"
)

RES_OLD = (
    "\tANDROID_KABI_RESERVE(1);\n"
    "\tANDROID_KABI_RESERVE(2);\n"
    "\tANDROID_KABI_RESERVE(3);\n"
    "\tANDROID_KABI_RESERVE(4);\n"
    "};\n"
)

RES_NEW = (
    "#ifdef CONFIG_SCHED_BORE\n"
    "\t" + MARK + "\n"
    "\tANDROID_KABI_USE(1, u64 burst_time);\n"
    "\tANDROID_KABI_USE(2, u64 child_burst_last_cached);\n"
    "\tANDROID_KABI_USE(3, __BORE_KABI_SLOT3);\n"
    "\tANDROID_KABI_USE(4, __BORE_KABI_SLOT4);\n"
    "#else\n"
    "\tANDROID_KABI_RESERVE(1);\n"
    "\tANDROID_KABI_RESERVE(2);\n"
    "\tANDROID_KABI_RESERVE(3);\n"
    "\tANDROID_KABI_RESERVE(4);\n"
    "#endif\n"
    "};\n"
)


def relocate_sched_entity(path: str) -> int:
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        src = fh.read()

    if MARK in src:
        print(f"bore-kabi: {path}: already relocated")
        return 0

    if BORE_OLD not in src:
        print(
            f"ERROR: bore-kabi: inline BORE burst_* block not found in {path}",
            file=sys.stderr,
        )
        return 1

    se_start = src.find("struct sched_entity {")
    if se_start == -1:
        print(f"ERROR: bore-kabi: struct sched_entity not found in {path}", file=sys.stderr)
        return 1

    # Scope the reserve search strictly to struct sched_entity so later structs
    # (e.g. sched_rt_entity) can never be matched by mistake.
    se_end = src.find("\n};\n", se_start)
    if se_end == -1:
        print(
            f"ERROR: bore-kabi: closing '}};' of struct sched_entity not found in {path}",
            file=sys.stderr,
        )
        return 1
    se_end += len("\n};\n")

    se_slice = src[se_start:se_end]
    if se_slice.count(RES_OLD) != 1:
        print(
            f"ERROR: bore-kabi: expected 1 ANDROID_KABI_RESERVE(1..4) block in "
            f"struct sched_entity, found {se_slice.count(RES_OLD)}",
            file=sys.stderr,
        )
        return 1

    se_slice = se_slice.replace(BORE_OLD, "", 1)
    se_slice = se_slice.replace(RES_OLD, RES_NEW, 1)
    out = src[:se_start] + SLOT_MACROS + se_slice + src[se_end:]

    with open(path, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(out)

    print(
        f"bore-kabi: {path}: relocated 8 BORE fields into sched_entity "
        f"ANDROID_KABI_USE(1..4) (zero ABI drift)"
    )
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: bore_kabi_515.py <include/linux/sched.h>", file=sys.stderr)
        return 2
    return relocate_sched_entity(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
