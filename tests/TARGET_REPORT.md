# TARGET REPORT — copy back from the real Mint machine

This file is the landing zone for results from the actual Linux Mint hardware.

## How to fill it in

Run on the **Linux Mint / ext4 machine** (not the dev box):

```fish
chmod +x tests/target_validate.sh
./tests/target_validate.sh > tests/TARGET_REPORT.md 2>&1
```

Then copy `tests/TARGET_REPORT.md` back to the dev machine.

## What only the target hardware can prove

| # | Claim | Why the dev box cannot test it |
| --- | --- | --- |
| 1 | Path → `physical_device_id` resolution via udev/sysfs | Dev box has 1 physical disk; needs real device/propartition topology |
| 2 | Two independent copies satisfy deletion eligibility | Requires two **separate physical HDDs** |
| 3 | Two partitions on one disk do **not** count as independent | Requires one disk with ≥2 mounted partitions |
| 4 | Disconnect/reconnect marks replicas missing, re-verifies on remount | Requires removable media that can be physically ejected |
| 5 | ext4-specific behavior (permissions, hardlinks, case sensitivity) | Project lives on NTFS via `/mnt/d` |
| 6 | Optical media direct extraction + ddrescue fallback | Needs a real CD/DVD drive |
| 7 | Cloud provider verification via rclone | Needs user-configured credentials |

## Checklist to fill in by hand

- [ ] 1.physical disk count: ____ (deletion independence needs ≥2)
- [ ] 2.lsblk output attached below
- [ ] 3.ext4 confirmed for storage spaces
- [ ] 4.PySide6 GUI launches on target
- [ ] 5.`pytest tests/` exit code: ____
- [ ] 6.end-to-end ingest + verify result
- [ ] 7.optical media test (if drive present)
- [ ] 8.rclone provider verified (if used)

## Result summary

```
(paste the TARGET VALIDATION: PASS/FAIL line and `tests/target-report/summary.txt`)
```

## Deviations from dev box

Note anything that behaved differently on Mint than on Arch:

```

```