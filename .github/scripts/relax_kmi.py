#!/usr/bin/env python3
"""Relax GKI KMI symbol trimming and unsigned-module symbol restrictions.

Why this matters for Unisoc (and other OEM) GKI 5.15 devices:
  - Shipping Unisoc phones load dozens of proprietary/out-of-tree `.ko` vendor
    modules (`sprdwl_ng`, `wcn_bsp_sdio`, `mali_kbase`/`pvrsrvkm`, `sipa_core`,
    `sprd_camera`, `sprd_sensor`, audio/modem drivers) built against the phone's
    original factory sublevel or OEM-extended symbol list.
  - Stock GKI builds set `TRIM_NONLISTED_KMI=1` (`CONFIG_TRIM_UNUSED_KSYMS=y`),
    stripping every `EXPORT_SYMBOL` not named in AOSP's whitelist (`err -2`),
    and enforce `abi_gki_protected_exports_*` / `gki_unprotected_symbols` against
    unsigned vendor modules (`err -13 EACCES`).
  - Crucially, `android13-5.15` builds via `build/build.sh` (which reads
    `build.config.gki.aarch64`), while `android14-5.15`+ builds via Kleaf
    (`BUILD.bazel`) where `abi_gki_aarch64_unisoc` is not even present upstream!

What this script does (across BOTH `build.sh` and `Kleaf` trees):
  1. `build.config.gki.aarch64` (5.10 / 5.15 `build.sh` path):
     - Sets `TRIM_NONLISTED_KMI=0`, `KMI_SYMBOL_LIST_STRICT_MODE=0`, `KMI_ENFORCED=0`
     - Clears `KMI_SYMBOL_LIST=""` and `ADDITIONAL_KMI_SYMBOL_LISTS=""` so
       `abi_gki_kmi_symbols` stays empty (which short-circuits 5.15's
       `gki_is_module_protected_symbol()` check in `kernel/module.c`)
  2. `android/abi_gki_protected_exports_*`: removed on all families so unsigned
     vendor modules are never rejected for protected-export collisions
  3. `BUILD.bazel` & `modules.bzl` (Kleaf path: `android14-5.15`, `6.1`, `6.6`, ...):
     - Flips/injects `trim_nonlisted_kmi` -> `False` and
       `kmi_symbol_list_strict_mode` -> `False`
     - Clears `protected_modules` lists
  4. `kernel/module/gki_module.c` (6.1 / 6.6): applies `CONFIG_APEX_RELAX_GKI_MODULE_KMI`
  5. Appends `# CONFIG_TRIM_UNUSED_KSYMS is not set` to `wild_defconfig.fragment`
     when trimming was disabled so `verify_fragment.py` asserts it post-build.

What this NEVER touches: `CONFIG_MODVERSIONS=y` and `abi-gate` CRC checks. Every
existing symbol keeps its exact stock GKI CRC (0 drift).
"""

import re
import subprocess
import sys
from pathlib import Path

PATCH = (
    Path(__file__).resolve().parent.parent
    / "patches/apex-relax/0001-relax-gki-module-kmi.patch"
)


def die(msg: str) -> None:
    sys.stderr.write(f"ERROR: relax_kmi: {msg}\n")
    sys.exit(1)


def relax_build_config(root: Path) -> tuple[bool, list[str]]:
    """Relax legacy build/build.sh trees (android12-5.10, android13-5.10, android13-5.15)."""
    cfg = root / "build.config.gki.aarch64"
    if not cfg.is_file():
        return False, []

    orig = cfg.read_text(encoding="utf-8", errors="replace")
    text = orig
    notes: list[str] = []

    replacements = [
        (r"^TRIM_NONLISTED_KMI=.*$", "TRIM_NONLISTED_KMI=0"),
        (r"^KMI_SYMBOL_LIST_STRICT_MODE=.*$", "KMI_SYMBOL_LIST_STRICT_MODE=0"),
        (r"^KMI_ENFORCED=.*$", "KMI_ENFORCED=0"),
        (r"^KMI_SYMBOL_LIST_ADD_ONLY=.*$", "KMI_SYMBOL_LIST_ADD_ONLY=0"),
        (r"^KMI_SYMBOL_LIST=.*$", 'KMI_SYMBOL_LIST=""'),
    ]
    for pat, repl in replacements:
        text, count = re.subn(pat, repl, text, flags=re.MULTILINE)
        if count:
            notes.append(f"build.config.gki.aarch64: {repl}")

    # Clear multi-line ADDITIONAL_KMI_SYMBOL_LISTS="..." so abi_gki_kmi_symbols stays empty
    text, count = re.subn(
        r'^ADDITIONAL_KMI_SYMBOL_LISTS="[^"]*"',
        'ADDITIONAL_KMI_SYMBOL_LISTS=""',
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if count:
        notes.append('build.config.gki.aarch64: cleared ADDITIONAL_KMI_SYMBOL_LISTS')

    changed = text != orig
    if changed:
        cfg.write_text(text, encoding="utf-8")
    return changed, notes


def relax_build_bazel(root: Path) -> tuple[bool, list[str]]:
    """Relax Kleaf BUILD.bazel & modules.bzl trees (android14-5.15, 6.1, 6.6, 6.12+)."""
    bzl = root / "BUILD.bazel"
    if not bzl.is_file():
        return False, []

    orig = bzl.read_text(encoding="utf-8", errors="replace")
    text = orig
    notes: list[str] = []

    trim_re = re.compile(r'("trim_nonlisted_kmi"\s*:\s*|\btrim_nonlisted_kmi\s*=\s*)True\b')
    strict_re = re.compile(
        r'("kmi_symbol_list_strict_mode"\s*:\s*|\bkmi_symbol_list_strict_mode\s*=\s*)True\b'
    )

    n_trim = len(trim_re.findall(text))
    if n_trim:
        text = trim_re.sub(lambda m: m.group(1) + "False", text)
        notes.append(f"BUILD.bazel: trim_nonlisted_kmi True -> False ({n_trim} target(s))")

    if n_trim == 0 and "trim_nonlisted_kmi" not in text:
        for anchor, line in (
            ('"kmi_symbol_list_strict_mode": True,', '"trim_nonlisted_kmi": False,'),
            ('"kmi_symbol_list_strict_mode": False,', '"trim_nonlisted_kmi": False,'),
            ("kmi_symbol_list_strict_mode = True,", "trim_nonlisted_kmi = False,"),
            ("kmi_symbol_list_strict_mode = False,", "trim_nonlisted_kmi = False,"),
        ):
            if anchor in text:
                k = text.count(anchor)
                indent = re.search(r"^([ \t]*)" + re.escape(anchor), text, re.MULTILINE)
                pad = indent.group(1) if indent else "        "
                text = text.replace(anchor, anchor + "\n" + pad + line)
                notes.append(f"BUILD.bazel: injected trim_nonlisted_kmi False ({k} target(s))")
                break

    n_strict = len(strict_re.findall(text))
    if n_strict:
        text = strict_re.sub(lambda m: m.group(1) + "False", text)
        notes.append(
            f"BUILD.bazel: kmi_symbol_list_strict_mode True -> False ({n_strict} target(s))"
        )

    for key in ("protected_modules_list", "protected_module_names_list", "protected_exports_list"):
        pat = re.compile(
            r'^\s*(?:"' + key + r'"\s*:\s*"[^"]*"|' + key + r'\s*=\s*"[^"]*")\s*,?\s*$\n?',
            re.MULTILINE,
        )
        removed = len(pat.findall(text))
        if removed:
            text = pat.sub("", text)
            notes.append(f"BUILD.bazel: removed {key} ({removed} occurrence(s))")

    changed = text != orig
    if changed:
        bzl.write_text(text, encoding="utf-8")

    mod_bzl = root / "modules.bzl"
    if mod_bzl.is_file():
        try:
            mt = mod_bzl.read_text(encoding="utf-8")
            morig = mt
            mt = re.sub(r"^protected_modules = \[.*\]", "protected_modules = []", mt, flags=re.MULTILINE)
            mt = re.sub(
                r"^\s*protected_modules = \[mod for mod in all_gki_modules[^\]]*\]",
                "    protected_modules = []",
                mt,
                flags=re.MULTILINE,
            )
            if mt != morig:
                mod_bzl.write_text(mt, encoding="utf-8")
                notes.append("modules.bzl: protected_modules = []")
        except (UnicodeDecodeError, OSError):
            pass

    return changed, notes


def remove_protected_exports_files(root: Path) -> list[str]:
    notes: list[str] = []
    android_dir = root / "android"
    if android_dir.is_dir():
        for p in sorted(android_dir.glob("abi_gki_protected_exports_*")):
            p.unlink()
            notes.append(f"removed {p.relative_to(root)}")
    return notes


def apply_gki_module_patch(root: Path) -> list[str]:
    if not (root / "kernel/module/gki_module.c").is_file():
        return ["gki_module.c: absent (5.10/5.15/6.12+) - whitelist/trim relax handles module imports"]
    if not PATCH.is_file():
        die(f"{PATCH} not found")

    chk = subprocess.run(
        ["patch", "-p1", "--dry-run", "--forward", "-f", "-i", str(PATCH)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if chk.returncode != 0:
        if "Reversed (or previously applied)" in chk.stdout + chk.stderr:
            return ["gki_module.c: relax patch already applied"]
        die("gki_module.c relax patch failed dry-run:\n" + chk.stdout + chk.stderr)

    res = subprocess.run(
        ["patch", "-p1", "--forward", "-f", "-i", str(PATCH)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        die("gki_module.c relax patch failed:\n" + res.stdout + res.stderr)
    return ["gki_module.c: enabled CONFIG_APEX_RELAX_GKI_MODULE_KMI=y"]


def main() -> None:
    if len(sys.argv) != 2:
        die("Usage: relax_kmi.py <kernel/common>")

    root = Path(sys.argv[1])
    if not root.is_dir():
        die(f"{root} is not a directory")

    cfg_changed, cfg_notes = relax_build_config(root)
    bzl_changed, bzl_notes = relax_build_bazel(root)
    exp_notes = remove_protected_exports_files(root)
    mod_notes = apply_gki_module_patch(root)

    for line in cfg_notes + bzl_notes + exp_notes + mod_notes:
        print(f"[+] relax-kmi: {line}")

    if not cfg_changed and not bzl_changed:
        print("[!] relax-kmi: no KMI trim knobs found in this tree; skipping fragment assertion")
        return

    gh_dir = Path(__file__).resolve().parent.parent
    frag = gh_dir / "actions/relax-kmi/kmi.fragment"
    if frag.is_file():
        subprocess.run(
            [
                sys.executable,
                str(gh_dir / "scripts/append_fragment.py"),
                str(frag),
                "--dest",
                "wild_defconfig.fragment",
                "--label",
                "relax-kmi",
            ],
            cwd=root,
            check=True,
        )
    print("[+] relax-kmi: KMI symbol trimming & protected-symbol gates relaxed (MODVERSIONS intact)")


if __name__ == "__main__":
    main()
