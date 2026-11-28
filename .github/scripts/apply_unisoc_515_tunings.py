#!/usr/bin/env python3
"""Apply KMI/ABI-safe kernel source tunings for Unisoc GKI 5.15 (Balanced + Gaming).

Every transformation in this script is strictly ABI-neutral (zero struct layout
changes, zero symbol prototype changes, zero KMI CRC drift under genksyms) and
targets real bottlenecks of Unisoc Tiger / T-series GKI 5.15 platforms
(2x Cortex-A75 + 6x Cortex-A55 / 4x Cortex-A76 + 4x Cortex-A55 with ARM DynamIQ
Shared Unit, 3GB-8GB LPDDR4X + ZRAM, eMMC 5.1 / UFS 2.2 F2FS storage, and s2idle):

  1. VFS dentry/inode cache retention (`sysctl_vfs_cache_pressure`: 100 -> 50)
  2. MGLRU + ZRAM swap balance (`vm_swappiness`: 60 -> 100)
  3. Zero-seek ZRAM single-page fault-in (`page_cluster`: 2/3 -> 0 in `swap_setup`)
  4. Disable proactive background `kcompactd` frame-drop spikes
     (`sysctl_compaction_proactiveness`: 20 -> 0)
  5. Upstream EAS big.LITTLE CPU scan fix (`select_idle_capacity`: `target` -> `target + 1`,
     mainline commit 20e508d375c0)
  6. ARM DynamIQ Shared Unit intra-cluster migration (`CACHE_HOT_BUDDY`: true -> false)
  7. F2FS UI frame-budget uncongestion timeout (`DEFAULT_IO_TIMEOUT`: 20ms -> 6ms)
  8. F2FS urgent idle GC sleep interval (`DEF_GC_THREAD_URGENT_SLEEP_TIME`: 500ms -> 50ms)
  9. F2FS SQLite WAL In-Place-Update threshold (`DEF_MIN_FSYNC_BLOCKS`: 8 -> 20)
 10. EXT4 JBD2 commit batching (`JBD2_DEFAULT_MAX_COMMIT_AGE`: 5s -> 30s)
 11. Avoid redundant `s2idle` wakeup IPI storms (`pm_system_wakeup`)
 12. Cap Android suspend task-freeze timeout to 1s (`freeze_timeout_msecs`: 20s -> 1s)
     — leaves `/sys/power/wake_lock` 100% untouched so push notifications, audio,
     and Unisoc RIL/VoLTE never drop!
 13. Tight `alarmtimer_suspend` wakeup margin (`min + 1ms` instead of hardcoded `2000ms`)
 14. Silence hotplug IRQ affinity logspam + double default socket buffer packets (`256` -> `512`)
"""

import re
import sys
from pathlib import Path


def patch_regex(
    root: Path,
    rel_path: str,
    pattern: str,
    replacement: str,
    already_marker: str,
    label: str,
    flags: int = 0,
) -> bool:
    path = root / rel_path
    if not path.is_file():
        print(f"  [skip] {label}: {rel_path} not present")
        return False

    src = path.read_text(encoding="utf-8", errors="surrogateescape")
    if already_marker and already_marker in src:
        print(f"  [ok]   {label}: already applied ({rel_path})")
        return True

    new_src, count = re.subn(pattern, replacement, src, count=1, flags=flags)
    if count == 0:
        print(f"  [warn] {label}: anchor did not match in {rel_path} (skipped)")
        return False

    path.write_text(new_src, encoding="utf-8", errors="surrogateescape")
    print(f"  [+]    {label} ({rel_path})")
    return True


def patch_select_idle_capacity(root: Path) -> bool:
    rel_path = "kernel/sched/fair.c"
    path = root / rel_path
    if not path.is_file():
        return False

    src = path.read_text(encoding="utf-8", errors="surrogateescape")
    fn_idx = src.find("select_idle_capacity(")
    if fn_idx == -1:
        print(f"  [warn] EAS CPU scan order: select_idle_capacity not found in {rel_path}")
        return False

    window = src[fn_idx : fn_idx + 1200]
    if "for_each_cpu_wrap(cpu, cpus, target + 1)" in window:
        print(f"  [ok]   EAS CPU scan order: already applied ({rel_path})")
        return True

    target_str = "for_each_cpu_wrap(cpu, cpus, target)"
    if target_str not in window:
        print(f"  [warn] EAS CPU scan order: loop anchor not found in {rel_path}")
        return False

    new_window = window.replace(target_str, "for_each_cpu_wrap(cpu, cpus, target + 1)", 1)
    src = src[:fn_idx] + new_window + src[fn_idx + 1200 :]
    path.write_text(src, encoding="utf-8", errors="surrogateescape")
    print(f"  [+]    EAS select_idle_capacity scan order target -> target + 1 ({rel_path})")
    return True


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: apply_unisoc_515_tunings.py <kernel/common>", file=sys.stderr)
        return 2

    root = Path(sys.argv[1])
    if not root.is_dir():
        print(f"ERROR: {root} is not a directory", file=sys.stderr)
        return 1

    print("[*] Applying Unisoc GKI 5.15 Balanced+Gaming source tunings (ABI zero-drift)...")
    applied = 0

    # 1. VFS dentry/inode cache retention
    applied += patch_regex(
        root,
        "fs/dcache.c",
        r"int sysctl_vfs_cache_pressure __read_mostly = 100;",
        "int sysctl_vfs_cache_pressure __read_mostly = 50;",
        "int sysctl_vfs_cache_pressure __read_mostly = 50;",
        "VFS cache pressure 100 -> 50",
    )

    # 2. MGLRU + ZRAM balanced swappiness
    applied += patch_regex(
        root,
        "mm/vmscan.c",
        r"^int vm_swappiness = 60;$",
        "int vm_swappiness = 100;",
        "int vm_swappiness = 100;",
        "VM swappiness 60 -> 100 for ZRAM + MGLRU",
        flags=re.MULTILINE,
    )

    # 3. Single-page ZRAM fault-in (disable 8-page spinning-disk swap readahead)
    applied += patch_regex(
        root,
        "mm/swap.c",
        r"if \(megs < 16\)\n\t\tpage_cluster = 2;\n\telse\n\t\tpage_cluster = 3;",
        "/* Unisoc GKI ZRAM optimization: 0-seek RAM swap needs single-page fault-in */\n"
        "\t(void)megs;\n\tpage_cluster = 0;",
        "Unisoc GKI ZRAM optimization",
        "ZRAM swap page_cluster -> 0",
    )

    # 4. Disable proactive background kcompactd CPU stutters
    applied += patch_regex(
        root,
        "mm/compaction.c",
        r"unsigned int __read_mostly sysctl_compaction_proactiveness = 20;",
        "unsigned int __read_mostly sysctl_compaction_proactiveness = 0;",
        "unsigned int __read_mostly sysctl_compaction_proactiveness = 0;",
        "Compaction proactiveness 20 -> 0",
    )

    # 5. EAS asymmetric CPU scan order (Cortex-A75/A76 + Cortex-A55)
    applied += patch_select_idle_capacity(root)

    # 6. ARM DynamIQ Shared Unit (DSU) intra-cluster task migration
    applied += patch_regex(
        root,
        "kernel/sched/features.h",
        r"SCHED_FEAT\(CACHE_HOT_BUDDY,\s*true\)",
        "SCHED_FEAT(CACHE_HOT_BUDDY, false)",
        "SCHED_FEAT(CACHE_HOT_BUDDY, false)",
        "Disable CACHE_HOT_BUDDY for ARM DynamIQ Shared Unit",
    )

    # 7. F2FS uncongestion timeout (20ms -> 6ms, inside 60/90/120Hz frame budget)
    applied += patch_regex(
        root,
        "fs/f2fs/f2fs.h",
        r"#define\s+DEFAULT_IO_TIMEOUT\s+\(msecs_to_jiffies\(20\)\)",
        "#define\tDEFAULT_IO_TIMEOUT\t(msecs_to_jiffies(6))",
        "DEFAULT_IO_TIMEOUT\t(msecs_to_jiffies(6))",
        "F2FS DEFAULT_IO_TIMEOUT 20ms -> 6ms",
    )

    # 8. F2FS urgent GC sleep time (500ms -> 50ms)
    applied += patch_regex(
        root,
        "fs/f2fs/gc.h",
        r"#define\s+DEF_GC_THREAD_URGENT_SLEEP_TIME\s+500\b",
        "#define DEF_GC_THREAD_URGENT_SLEEP_TIME\t50",
        "#define DEF_GC_THREAD_URGENT_SLEEP_TIME\t50",
        "F2FS urgent GC sleep 500ms -> 50ms",
    )

    # 9. F2FS SQLite fsync In-Place-Update threshold (8 -> 20 blocks)
    applied += patch_regex(
        root,
        "fs/f2fs/segment.h",
        r"#define\s+DEF_MIN_FSYNC_BLOCKS\s+8\b",
        "#define DEF_MIN_FSYNC_BLOCKS\t20",
        "#define DEF_MIN_FSYNC_BLOCKS\t20",
        "F2FS DEF_MIN_FSYNC_BLOCKS 8 -> 20",
    )

    # 10. EXT4 journal commit age (5s -> 30s)
    applied += patch_regex(
        root,
        "include/linux/jbd2.h",
        r"#define\s+JBD2_DEFAULT_MAX_COMMIT_AGE\s+5\b",
        "#define JBD2_DEFAULT_MAX_COMMIT_AGE 30",
        "#define JBD2_DEFAULT_MAX_COMMIT_AGE 30",
        "EXT4 JBD2 max commit age 5s -> 30s",
    )

    # 11. Avoid redundant s2idle wake attempts on suspend abort
    applied += patch_regex(
        root,
        "drivers/base/power/wakeup.c",
        r"void pm_system_wakeup\(void\)\n\{\n(?:\tsuspend_abort_fs_sync\(\);\n)?"
        r"\tatomic_inc\(&pm_abort_suspend\);\n\ts2idle_wake\(\);\n\}",
        "void pm_system_wakeup(void)\n{\n"
        "\tif (atomic_inc_return_relaxed(&pm_abort_suspend) == 1)\n"
        "\t\ts2idle_wake();\n}",
        "atomic_inc_return_relaxed(&pm_abort_suspend) == 1",
        "Avoid redundant s2idle_wake() IPIs",
    )

    # 12. Cap Android suspend task-freeze timeout to 1 second (20s -> 1s)
    applied += patch_regex(
        root,
        "kernel/power/process.c",
        r"unsigned int __read_mostly freeze_timeout_msecs = 20 \* MSEC_PER_SEC;",
        "unsigned int __read_mostly freeze_timeout_msecs = MSEC_PER_SEC;",
        "unsigned int __read_mostly freeze_timeout_msecs = MSEC_PER_SEC;",
        "PM task freeze timeout 20s -> 1s",
    )

    # 13. Minimize alarmtimer wakeup hold duration (2000ms -> min + 1ms)
    applied += patch_regex(
        root,
        "kernel/time/alarmtimer.c",
        r"pm_wakeup_event\(dev,\s*2 \* MSEC_PER_SEC\);",
        "pm_wakeup_event(dev, ktime_to_ms(min) + 1);",
        "pm_wakeup_event(dev, ktime_to_ms(min) + 1);",
        "Alarmtimer wakeup hold 2000ms -> min + 1ms",
    )

    # 14. Silence CPU hotplug IRQ affinity warning spam & double socket packet buffer
    applied += patch_regex(
        root,
        "kernel/irq/cpuhotplug.c",
        r'pr_warn_ratelimited\("IRQ%u: set affinity failed\(%d\)\.\\n",',
        r'pr_debug_ratelimited("IRQ%u: set affinity failed(%d).\\n",',
        r'pr_debug_ratelimited("IRQ%u: set affinity failed(%d).\n",',
        "Demote CPU hotplug IRQ affinity logspam to debug",
    )
    applied += patch_regex(
        root,
        "include/net/sock.h",
        r"#define\s+_SK_MEM_PACKETS\s+256\b",
        "#define _SK_MEM_PACKETS\t\t512",
        "#define _SK_MEM_PACKETS\t\t512",
        "Default socket buffer packets 256 -> 512",
    )

    if applied == 0:
        print("ERROR: zero Unisoc 5.15 source tunings matched — check kernel tree!", file=sys.stderr)
        return 1

    print(f"[+] Unisoc GKI 5.15 source tunings complete ({applied} optimization(s) active)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
