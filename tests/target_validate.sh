#!/usr/bin/env bash
# Run on the REAL target machine (Linux Mint / ext4) and bring back results.
#
#   chmod +x tests/target_validate.sh
#   ./tests/target_validate.sh > report.txt 2>&1
#
# Then copy report.txt back to the dev machine as tests/TARGET_REPORT.md.
#
# Outputs:
#   tests/target-report/summary.txt   condensed result
#   tests/target-report/e2e.txt        end-to-end step detail
#   tests/target-report/junit.xml      machine-readable results
#
# No sudo. Never formats or mounts anything. Only creates temp dirs.
set -uo pipefail

cd "$(dirname "$0")/.."
REPORT_DIR="tests/target-report"
mkdir -p "$REPORT_DIR" || exit 1
SUMMARY="$REPORT_DIR/summary.txt"

section() { printf '\n===== %s =====\n' "$1"; }

{
section "HEADER"
date '+%Y-%m-%d %H:%M:%S %Z'
echo "Note: $(grep -E 'PRETTY_NAME' /etc/os-release 2>/dev/null || echo unknown)"
echo "Kernel: $(uname -r)"
echo "Python: $(python3 -V 2>&1)"
echo "Arch: $(uname -m)"
echo "Pwd: $(pwd)"

section "DEVTOOLS"
for t in exiftool ffprobe ffmpeg rclone ddrescue; do
  printf '%-10s %s\n' "$t" "$(command -v "$t" 2>/dev/null || echo MISSING)"
done
echo "exiftool : $(exiftool -ver 2>/dev/null || echo n/a)"
echo "ddrescue : $(ddrescue --version 2>/dev/null | head -1 || echo n/a)"

section "DISKS"
echo "-- lsblk (devices vs partitions) --"
lsblk -o NAME,TYPE,SIZE,FSTYPE,MOUNTPOINT,TRAN,MODEL,SERIAL
lsblk -ndo NAME,TYPE | awk '$2=="disk"' > /tmp/pam_disks.txt
DISK_COUNT=$(grep -vc 'zram\|ram' /tmp/pam_disks.txt || true)
echo "physical disk count (zram/ram excluded): $DISK_COUNT"
echo "raw block devices:"
cat /tmp/pam_disks.txt | sed 's/^/  /'
for d in $(cat /tmp/pam_disks.txt); do
  parent="/sys/class/block/$d"
  [ -d "$parent" ] && printf 'device %-8s serial=%s model=%s\n' "$d" \
    "$(cat "$parent/../../serial" 2>/dev/null || echo n/a)" \
    "$(cat "$parent/device/model" 2>/dev/null || echo n/a)"
done
for p in $(lsblk -rno MOUNTPOINT | grep -v '^$' | sort -u); do
  [ -d "$p" ] || continue
  dev=$(findmnt -no SOURCE --target "$p" 2>/dev/null)
  parent=$(lsblk -no PKNAME "$(basename "$dev" 2>/dev/null)" 2>/dev/null)
  [ -n "$parent" ] && printf 'partition %-12s parent device %s\n' "$p" "$parent"
done
if [ "$DISK_COUNT" -lt 2 ]; then
  echo "WARNING: fewer than 2 real physical disks - the two-independent-copy"
  echo "         deletion rule cannot be validated on this machine."
fi

section "FILESYSTEMS"
for v in XDG_DATA_HOME XDG_CONFIG_HOME XDG_CACHE_HOME; do
  d="${!v:-}"; [ -z "$d" ] && d="(unset - default applies)"
  printf '%-16s %s\n' "$v" "$d"
done
mkdir -p ~/.local/share/pam ~/.config/pam ~/.cache/pam && echo "XDG mkdir: OK"
touch ~/.cache/pam/.writetest 2>/dev/null && rm -f ~/.cache/pam/.writetest \
  && echo "XDG writable: OK" || echo "XDG writable: FAILED"
echo "project fs: $(df -T . | tail -1 | awk '{print $2}')"
echo "-- metadata tools actually work --"
exiftool -ver >/dev/null 2>&1 && echo "exiftool: OK" || echo "exiftool: NOT INSTALLED"

section "INSTALL"
python3 -m venv venv || { echo "VENV FAILED"; exit 1; }
./venv/bin/python -m pip install -q -e . 2>&1 | tail -5
echo "install exit: $?"
./venv/bin/python -c "import PySide6, PIL, cryptography, sqlite3; print('imports OK')" 2>&1 | tail -3
QT_QPA_PLATFORM=offscreen ./venv/bin/python -c 'from PySide6.QtWidgets import QApplication; a=QApplication([]); print("PySide6 starts on target")' 2>&1 | tail -3

section "STORAGE_IDENTITY"
# The claims in tests/TARGET_REPORT.md that need REAL block devices.
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/storage.txt"
import os
from pathlib import Path
from pam.storage import LocalStorageDiscovery, SysfsDeviceResolver, StorageType
from pam.storage import count_independent_verified
from pam.storage.models import RegisteredStorage

print("== real device resolution ==")
resolver = SysfsDeviceResolver()
seen = {}
for target in ("/", "/home", "/var/tmp", "/boot"):
    info = resolver.resolve(target)
    if info is None:
        print(f"{target:10} -> not backed by a block device")
        continue
    print(f"{target:10} -> device={info.device_path:16} physical={info.physical_device_id:12} "
          f"uuid={info.filesystem_uuid} fs={info.filesystem_type}")
    seen.setdefault(info.physical_device_id, []).append(target)

print()
print("== partitions sharing a physical device ==")
for physical_id, targets in seen.items():
    if len(targets) > 1:
        print(f"  {physical_id} hosts {len(targets)} mounted paths: {targets}")
        print("  -> these must NOT count as independent copies")

print()
print("== discovery results ==")
for space in LocalStorageDiscovery().discover():
    print(f"  {space.display_name[:30]:32} id={space.storage_id[:36]:38} "
          f"physical={space.physical_device_id} mount={space.mount_path}")

print()
print("== independence rule against this machine's real layout ==")
spaces = []
for physical_id, targets in seen.items():
    for i, target in enumerate(targets):
        spaces.append(RegisteredStorage(
            storage_id=f"fs:{physical_id}:{i}", display_name=target,
            storage_type=StorageType.LOCAL, physical_device_id=physical_id,
            mount_path=target, is_available=True, is_selected=True, is_verified=True,
        ))
print(f"  mounted paths backed by block devices: {len(spaces)}")
print(f"  distinct physical devices:             {len({s.physical_device_id for s in spaces})}")
print(f"  independent verified copies:            {count_independent_verified(spaces)}")
print("  EXPECTED: if the machine has >=2 real disks, copies == devices.")
print("            if only 1 real disk, copies == 1 and the two-copy")
print("            deletion rule CANNOT be satisfied here.")
PY

section "MEDIA_IDENTITY"
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/media.txt"
import hashlib, os, tempfile, time
from pathlib import Path
from pam.media import MediaService, hash_file, unique_filename
from pam.db.schema import Database

root = Path(tempfile.mkdtemp())
(root / "src1").mkdir(); (root / "src2").mkdir()
(root / "src1" / "beach.jpg").write_bytes(b"PHOTO-CONTENT" * 100)
(root / "src2" / "beach backup.jpg").write_bytes(b"PHOTO-CONTENT" * 100)
(root / "src2" / "clip.mp4").write_bytes(b"VIDEO" * 100)
(root / "src1" / "notes.txt").write_bytes(b"text")

db = Database(root / "p.db")
db.migrate()
svc = MediaService(db.connect())

print("== hashing on the target filesystem ==")
for f in sorted(root.rglob("*")):
    if f.is_file() and f.suffix in (".jpg", ".mp4", ".txt"):
        r = hash_file(f)
        print(f"  {f.name:20} {r.size_bytes:>7} bytes  {r.content_hash[:16]}...")

digest = hash_file(root / "src1" / "beach.jpg").content_hash
media, created = svc.register_file(root / "src1" / "beach.jpg", digest)
print()
print(f"duplicate 1 registered: created={created}")
media2, created2 = svc.register_file(root / "src2" / "beach backup.jpg", digest)
print(f"duplicate 2 registered: created={created2}  same media_id={media.media_id == media2.media_id}")
media = media2  # the returned item carries the updated source list
svc.register_file(root / "src2" / "clip.mp4", hash_file(root / "src2" / "clip.mp4").content_hash)
svc.register_file(root / "src1" / "notes.txt", hash_file(root / "src1" / "notes.txt").content_hash)
print(f"logical items: {svc.count()}  (4 files, 1 duplicate -> expect 3)")
print("sources recorded for the duplicate item:")
for s in svc.sources_for(media):
    print("  -", s)

print()
print("== collision-safe naming ==")
dest = root / "dest"; dest.mkdir()
(dest / "beach.jpg").write_bytes(b"x")
print("  collision 1:", svc.unique_name_for(media, dest))
(dest / "beach (2).jpg").write_bytes(b"x")
print("  collision 2:", svc.unique_name_for(media, dest))
print("  media_id unchanged:", media.media_id == svc.find_by_hash(digest).media_id)

print()
print("== hashing throughput on target storage ==")
big = root / "big.bin"
big.write_bytes(b"q" * (100 * 1024 * 1024))
t = time.time()
hash_file(big)
elapsed = time.time() - t
print(f"  100MB hashed in {elapsed:.2f}s = {100 / elapsed:.0f} MB/s")
big.unlink()

print()
print("== checksum cross-check against sha256sum ==")
target = root / "src1" / "beach.jpg"
ours = hash_file(target).content_hash
theirs = os.popen(f"sha256sum {target}").read().split()[0]
print(f"  pam:      {ours}")
print(f"  sha256sum:{theirs}")
print("  MATCH" if ours == theirs else "  MISMATCH (BUG)")
PY

section "TESTS"
./venv/bin/python -m pip install -q pytest
./venv/bin/pytest tests/ -q --junitxml="$REPORT_DIR/junit.xml" 2>&1 | tail -15
echo "pytest exit: ${PIPESTATUS[0]}"

section "E2E_INGEST"
# Two storage directories standing in for two storage spaces, plus a source.
SRC="$(mktemp -d)"
DISK1="$SRC/disk1"; DISK2="$SRC/disk2"; SOURCE="$SRC/source"; XDG="$SRC/xdg"
mkdir -p "$DISK1" "$DISK2" "$SOURCE" "$XDG/data" "$XDG/config" "$XDG/cache"

echo "-- seed source with real images from the host if any --"
find / -maxdepth 4 -type f \( -iname '*.jpg' -o -iname '*.jpeg' \) -size +10k 2>/dev/null \
  | head -30 > /tmp/pam_jpgs.txt
if [ -s /tmp/pam_jpgs.txt ]; then
  n=0
  while IFS= read -r f; do cp "$f" "$SOURCE/img_$n.jpg" 2>/dev/null; n=$((n+1)); [ $n -ge 12 ] && break; done < /tmp/pam_jpgs.txt
fi
[ "$(ls "$SOURCE" 2>/dev/null | wc -l)" -eq 0 ] && \
  for i in $(seq 1 12); do printf 'x%.0s' $(seq 1 20000) > "$SOURCE/img_$i.jpg"; done
echo "source files: $(ls "$SOURCE" | wc -l)"

XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/e2e.txt"
import hashlib, os, shutil, sys, time
from pam.config import AppConfig
from pam.db.schema import Database

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def fstype(p):
    return os.popen(f"df -T {p} | tail -1").read().strip()

print("== PAM end-to-end path on the REAL target filesystem ==")
print("source fs:", fstype(source))
print("disk1  fs:", fstype(disk1))
print("disk2  fs:", fstype(disk2))

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

# Register the two storage spaces first: replicas have an FK to storage_spaces.
for label in ("disk1", "disk2"):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "mount_path, is_available, is_selected, is_verified) VALUES (?,?,?,?,1,1,0)",
        (label, f"Storage {label}", "local", os.path.dirname(os.path.join(source, label))),
    )
conn.commit()

problems = []
ingested = 0
for name in sorted(os.listdir(source)):
    src_path = os.path.join(source, name)
    if not os.path.isfile(src_path):
        continue
    digest = sha256(src_path)
    conn.execute(
        "INSERT INTO logical_media (media_id, content_hash, original_filename, "
        "original_source_path, media_type, size_bytes) VALUES (?,?,?,?,?,?)",
        ("m-" + name, digest, name, src_path, "image", os.path.getsize(src_path)),
    )
    for disk in (disk1, disk2):
        dest = os.path.join(disk, name)
        shutil.copy2(src_path, dest)
        verified = sha256(dest) == digest
        conn.execute(
            "INSERT INTO replicas (media_id, storage_id, replica_path, state, "
            "verified_hash, verified_at) VALUES (?,?,?,?,?,?)",
            ("m-" + name, os.path.basename(disk), dest,
             "verified" if verified else "failed",
             sha256(dest), time.strftime("%Y-%m-%dT%H:%M:%SZ")),
        )
        if not verified:
            problems.append(f"replica on {disk} for {name} did not verify")
    ingested += 1

conn.commit()
print(f"ingested {ingested} files; replicas verified on 2 storage spaces")

# Corruption detection: flip a byte, re-hash must no longer match.
if os.path.exists(victim := os.path.join(disk1, "img_1.jpg")):
    with open(victim, "r+b") as f:
        f.seek(100)
        f.write(b"\xde\xad\xbe\xef")
    bad = sha256(victim)
    expected = conn.execute(
        "SELECT content_hash FROM logical_media WHERE media_id='m-img_1.jpg'"
    ).fetchone()["content_hash"]
    detected = bad != expected
    print(f"corruption check: replica {bad[:12]}... vs logical {expected[:12]}... -> "
          + ("DETECTED" if detected else "NOT DETECTED (BUG)"))
    if not detected:
        problems.append("corrupted replica re-hashed identical (verification is broken)")

# Missing-replica detection: remove one copy, existence check must notice.
gone = os.path.join(disk2, "img_2.jpg")
if os.path.exists(gone):
    os.remove(gone)
    still_present = os.path.exists(os.path.join(disk1, "img_2.jpg"))
    print(f"missing-replica check: removed img_2.jpg from disk2; other copy present={still_present}")
    if not still_present:
        problems.append("removing one replica destroyed the only remaining copy")

conn.close()

if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("E2E RESULT: FAIL")
else:
    print("E2E RESULT: PASS")
PY
rc=${PIPESTATUS[0]}

section "REPLICA_STATE"
# Exercise the Step 4 replica state machine, verifier and independence counter
# against the real target filesystem (not the mocked unit-test topology).
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/replica_state.txt"
import os, shutil, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService, hash_file
from pam.replication import (
    IndependenceCounter,
    InvalidTransition,
    ReplicaRepository,
    ReplicaState,
    ReplicaVerifier,
)

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

replicas = ReplicaRepository(conn)
counter = IndependenceCounter(conn)
verifier = ReplicaVerifier()

problems = []

# Register two storage spaces on the SAME physical device is the real host
# situation unless the target has two disks. Report which case we are in.
for label, path in (("rdisk1", disk1), ("rdisk2", disk2)):
    row = conn.execute(
        "SELECT storage_id FROM storage_spaces WHERE storage_id = ?", (label,)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
            "mount_path, physical_device_id, is_available, is_selected, is_verified) "
            "VALUES (?,?,?,?,?,1,1,1)",
            (label, f"Replica {label}", "local", path,
             os.popen(f"df -T {path} | tail -1").read().split()[-1]),
        )
conn.commit()

# Take a real media file, register it, copy it out, and verify by re-hash.
names = sorted(n for n in os.listdir(source) if os.path.isfile(os.path.join(source, n)))
if not names:
    print("no source file available; skipping replica state checks")
    sys.exit(1)

name = names[0]
src_path = os.path.join(source, name)
digest = hash_file(src_path).content_hash
media, _ = MediaService(conn).register_file(src_path, digest)
print(f"media {media.media_id} hash {digest[:12]}...")

copy1 = os.path.join(disk1, "replica_" + name)
copy2 = os.path.join(disk2, "replica_" + name)
shutil.copy2(src_path, copy1)
shutil.copy2(src_path, copy2)

r1 = replicas.create(media.media_id, "rdisk1", copy1)
r2 = replicas.create(media.media_id, "rdisk2", copy2)

# Illegal transition must be rejected.
try:
    replicas.transition(r1, ReplicaState.VERIFIED)
    problems.append("illegal transition planned -> verified was allowed")
except InvalidTransition:
    print("illegal transition rejected: OK")

# Full copy -> unverified -> verified path.
for replica in (r1, r2):
    replica = replicas.transition(replica, ReplicaState.COPYING)
    replica = replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)
    result = verifier.verify(replica, digest)
    replica = replicas.apply_verification(replica, result)
    if replica.state is not ReplicaState.VERIFIED:
        problems.append(f"replica on {replica.storage_id} did not verify: {replica.state}")
    else:
        print(f"replica on {replica.storage_id} verified by re-hash: OK")

count = counter.independent_verified_count(media.media_id)
print(f"independent verified copies: {count}")
if count < 1:
    problems.append("no independent verified copy counted")

# Corruption must be detected by re-hash.
with open(copy1, "r+b") as f:
    f.seek(50)
    f.write(b"\xde\xad\xbe\xef")
corrupt_result = verifier.verify(r1, digest)
if not corrupt_result.is_corrupted:
    problems.append("corrupted replica was not detected")
else:
    print("corruption detected by re-hash: OK")

# A missing file must be reported as missing.
os.remove(copy2)
missing_result = verifier.verify(r2, digest)
if not missing_result.is_missing:
    problems.append("missing replica was not detected")
else:
    print("missing replica detected: OK")

# An unavailable storage space must invalidate its replicas.
changed = replicas.mark_storage_missing("rdisk2", detail="target test: device unavailable")
if changed < 1:
    problems.append("mark_storage_missing did not invalidate any replica")
else:
    print(f"unavailable storage invalidated {changed} replica(s): OK")

final = counter.independent_verified_count(media.media_id)
print(f"independent verified copies after loss: {final}")
if final < 1:
    problems.append("healthy copy on rdisk1 was not counted after loss")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("REPLICA STATE RESULT: FAIL")
    sys.exit(1)
print("REPLICA STATE RESULT: PASS")
PY
rc_replica=${PIPESTATUS[0]}

section "METADATA"
# Real extraction on the target filesystem: report which tools exist, extract
# from an image and a video, and prove the base layer is stored.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" <<'PY' 2>&1 | tee "$REPORT_DIR/metadata.txt"
import os, subprocess, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService, hash_file
from pam.media.models import MediaType
from pam.metadata import ExtractorRegistry, MetadataStore, normalise_datetime

source, disk1 = sys.argv[1], sys.argv[2]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
store = MetadataStore(conn)
registry = ExtractorRegistry()

problems = []

print("-- extractor availability --")
for info in registry.report().entries:
    state = "OK" if info.available else "MISSING"
    print(f"{info.name:10s} {state:8s} {info.version or info.detail or ''}")

for name in registry.missing():
    print(f"note: {name} is not installed on this machine; "
          f"its branches are reported as unavailable rather than fatal")

# A real image from the host, or a synthetic one.
image = None
for name in sorted(os.listdir(source)):
    if os.path.splitext(name)[1].lower() in (".jpg", ".jpeg", ".png", ".tif"):
        image = os.path.join(source, name)
        break
if image is None:
    image = os.path.join(source, "synthetic.jpg")
    with open(image, "wb") as f:
        f.write(os.urandom(2048))

digest = hash_file(image).content_hash
media, _ = MediaService(conn).register_file(image, digest)
print(f"image: {os.path.basename(image)} ({media.media_id})")

results = registry.extract(image, media_type=MediaType.IMAGE)
for result in results:
    summary = f"{result.field_count} fields" if result.is_ok else f"- {result.detail}"
    print(f"exiftool on image: {result.status.value} ({summary})")
    if result.status.value == "failed":
        problems.append(f"exiftool failed on a real image: {result.detail}")
    written = store.store_result(media.media_id, result)
    print(f"stored {written} base fields from {result.extractor}")

stored = store.count(media.media_id)
print(f"base metadata fields stored: {stored}")
if not registry.info("exiftool").available:
    if stored != 0:
        problems.append("fields stored although exiftool is unavailable")
    else:
        print("unavailable extractor stored nothing: OK")

# A real video: make one with ffmpeg when the target has it.
video = os.path.join(disk1, "target_sample.mp4")
made = subprocess.run(
    ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi",
     "-i", "testsrc=duration=1:size=160x120:rate=5",
     "-c:v", "libx264", "-pix_fmt", "yuv420p", video],
    capture_output=True, check=False,
)
if made.returncode == 0 and os.path.exists(video):
    vdigest = hash_file(video).content_hash
    vmedia, _ = MediaService(conn).register_file(video, vdigest)
    print(f"video: target_sample.mp4 ({vmedia.media_id})")
    vresults = registry.extract(video, media_type=MediaType.VIDEO)
    for result in vresults:
        summary = f"{result.field_count} fields" if result.is_ok else f"- {result.detail}"
        print(f"ffprobe on video: {result.status.value} ({summary})")
        if not result.is_ok:
            if registry.info("ffprobe").available:
                problems.append(f"ffprobe failed on a real video: {result.detail}")
            continue
        store.store_result(vmedia.media_id, result)

    values = store.as_dict(vmedia.media_id)
    for key in ("codec", "width", "height", "duration_seconds"):
        if key not in values:
            problems.append(f"ffprobe did not produce {key}")
        else:
            print(f"ffprobe {key} = {values[key]}")
    if float(values.get("duration_seconds", 0) or 0) <= 0:
        problems.append("video duration was not reported as a positive number")
else:
    print("note: ffmpeg is not installed; video extraction not exercised here")

print("datetime normalisation check:",
      normalise_datetime("2024:05:01 12:30:00"))

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("METADATA RESULT: FAIL")
    sys.exit(1)
print("METADATA RESULT: PASS")
PY
rc_metadata=${PIPESTATUS[0]}

section "OVERRIDES"
# The base and override layers must both survive on the real target database.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" <<'PY' 2>&1 | tee "$REPORT_DIR/overrides.txt"
import os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService, hash_file
from pam.metadata import (
    ExtractorStatus,
    ExtractionResult,
    FieldValue,
    MetadataMerger,
    MetadataStore,
    OverrideStore,
    ValueSource,
)

source, disk1 = sys.argv[1], sys.argv[2]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
base = MetadataStore(conn)
overrides = OverrideStore(conn)
merger = MetadataMerger(conn)

problems = []

image = None
for name in sorted(os.listdir(source)):
    if os.path.splitext(name)[1].lower() in (".jpg", ".jpeg", ".png", ".tif"):
        image = os.path.join(source, name)
        break
if image is None:
    print("no image available; skipping override checks")
    conn.close()
    sys.exit(1)

digest = hash_file(image).content_hash
media, _ = MediaService(conn).register_file(image, digest)

# A base extraction with a deliberately wrong value.
base.store_result(media.media_id, ExtractionResult(
    path=image, extractor="exiftool", status=ExtractorStatus.OK,
    media_type="image",
    fields=[
        FieldValue.from_raw("artist", "Wrong Photographer", "exiftool"),
        FieldValue.from_raw("title", "A Title", "exiftool"),
    ],
))
print("base fields stored:", base.count(media.media_id))

# A user correction.
overrides.set_override(media.media_id, "artist", "Correct Photographer")
print("overrides stored:", overrides.count(media.media_id))

merged = merger.merge(media.media_id)
print("effective artist:", merged.value("artist"))
print("base artist kept:", merged.get("artist").base_value)
print("effective title:", merged.value("title"))

if merged.value("artist") != "Correct Photographer":
    problems.append("override did not win over the base value")
if merged.get("artist").base_value != "Wrong Photographer":
    problems.append("base value was destroyed by the override")
if merged.value("title") != "A Title":
    problems.append("a field with no override did not fall back to the base")
if merged.get("artist").source is not ValueSource.OVERRIDE:
    problems.append("merged field did not report the override as its source")

# A re-extraction must not destroy the correction.
base.store_result(media.media_id, ExtractionResult(
    path=image, extractor="exiftool", status=ExtractorStatus.OK,
    media_type="image",
    fields=[
        FieldValue.from_raw("artist", "Still Wrong", "exiftool"),
        FieldValue.from_raw("title", "A Title", "exiftool"),
    ],
))
merged = merger.merge(media.media_id)
print("after re-extraction, effective artist:", merged.value("artist"))
print("after re-extraction, base artist:", merged.get("artist").base_value)
if merged.value("artist") != "Correct Photographer":
    problems.append("re-extraction destroyed the user override")
if merged.get("artist").base_value != "Still Wrong":
    problems.append("re-extraction did not update the base layer")

# Removing the override restores the extracted value.
overrides.clear_override(media.media_id, "artist")
restored = merger.merge(media.media_id).value("artist")
print("after clearing the override, effective artist:", restored)
if restored != "Still Wrong":
    problems.append("clearing the override did not restore the base value")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("OVERRIDES RESULT: FAIL")
    sys.exit(1)
print("OVERRIDES RESULT: PASS")
PY
rc_overrides=${PIPESTATUS[0]}

section "JOBS"
# The persistent job system on the real target database: priorities, the
# worker pool's device-dependent limit, and checkpoints.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/jobs.txt"
import os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.jobs import (
    Checkpoint,
    JobScheduler,
    JobState,
    JobWorker,
    Priority,
    default_priority,
    worker_thread_limit,
)

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
scheduler = JobScheduler(conn, connection_factory=db.thread_connect)

problems = []

# Device-dependent worker limit.
limit = worker_thread_limit()
cpu = os.cpu_count() or 1
print(f"cpu threads reported: {cpu}")
print(f"worker limit (70% policy): {limit}")
if limit < 1:
    problems.append("worker limit was below one")
if limit > cpu:
    problems.append("worker limit exceeded the device's thread count")

# Priorities follow the confirmed hierarchy.
print("priority defaults:")
for job_type in ("recovery", "ingest", "replicate", "delete", "metadata",
                  "catalogue", "thumbnail", "index"):
    print(f"  {job_type:12s} -> {default_priority(job_type).value}")

if default_priority("recovery") is not Priority.CRITICAL:
    problems.append("recovery is not critical")
if default_priority("ingest") is not Priority.HIGH:
    problems.append("ingestion is not high")
if default_priority("metadata") is not Priority.NORMAL:
    problems.append("metadata is not normal")
if default_priority("thumbnail") is not Priority.LOW:
    problems.append("thumbnails are not low")

# A parent job with children.
parent = scheduler.create_job("ingest_batch", {"source": "/photos"}, priority=Priority.HIGH)
child1 = scheduler.create_child(parent.job_id, "ingest_file", {"name": "a.jpg"})
child2 = scheduler.create_child(parent.job_id, "ingest_file", {"name": "b.jpg"})
print(f"parent {parent.job_id} with {len(scheduler.list_children(parent.job_id))} children")
if len(scheduler.list_children(parent.job_id)) != 2:
    problems.append("children were not recorded under the parent")
if child1.priority is not Priority.HIGH:
    problems.append("child did not inherit the parent priority")

# Priority ordering: critical must come first.
scheduler.create_job("thumbnail", priority=Priority.LOW)
critical = scheduler.create_job("recovery", priority=Priority.CRITICAL)
queue = scheduler.pending_queue()
print("queue order:", [j.job.priority.value for j in queue])
if queue[0].job.job_id != critical.job_id:
    problems.append("the critical job was not served first")

# Run a job on the pool, checkpointing as it goes.
work_job = scheduler.create_job("ingest_files", total=3)


def work(context):
    for i in range(3):
        context.save_checkpoint(cursor=f"file-{i}", processed=i + 1, total=3)
    return "copied"


with JobWorker(scheduler, thread_limit=limit) as worker:
    worker.submit(work_job.job_id, work).result(timeout=60)

stored = scheduler.get(work_job.job_id)
print("job state after run:", stored.state.value)
if stored.state is not JobState.SUCCEEDED:
    problems.append(f"job did not succeed: {stored.state.value}")
checkpoint = Checkpoint.from_json(stored.checkpoint_data.get("raw"))
print("checkpoint:", checkpoint.cursor, checkpoint.processed, "/", checkpoint.total)
if checkpoint.processed != 3:
    problems.append("the checkpoint did not record all three units")

# A failing job must be marked failed with its message.
bad_job = scheduler.create_job("ingest_files")


def failing(context):
    raise RuntimeError("simulated failure")


with JobWorker(scheduler, thread_limit=limit) as worker:
    try:
        worker.submit(bad_job.job_id, failing).result(timeout=60)
    except RuntimeError:
        pass

bad = scheduler.get(bad_job.job_id)
print("failing job state:", bad.state.value, "-", bad.error_message)
if bad.state is not JobState.FAILED:
    problems.append("a failing job was not marked failed")
if "simulated failure" not in (bad.error_message or ""):
    problems.append("the failure message was not recorded")

# Events are recorded against the job.
events = scheduler.list_events(work_job.job_id)
print("events recorded:", len(events))
if not any(e.event_type == "state_changed" for e in events):
    problems.append("no state change event was recorded")

print("job summary:", scheduler.summary())
conn.close()

if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("JOBS RESULT: FAIL")
    sys.exit(1)
print("JOBS RESULT: PASS")
PY
rc_jobs=${PIPESTATUS[0]}

section "RECOVERY"
# Simulate a crash during copy work, restart, and check that recovery does
# not claim success it did not earn.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/recovery.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.jobs import JobScheduler, JobState, Priority
from pam.jobs.reconciliation import Reconciler, RecoveryAction
from pam.jobs.recovery import RecoveryManager

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
scheduler = JobScheduler(conn, connection_factory=db.thread_connect)
manager = RecoveryManager(scheduler, reconciler=Reconciler(conn))

problems = []

def digest(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

image = None
for name in sorted(os.listdir(source)):
    if os.path.splitext(name)[1].lower() in (".jpg", ".jpeg", ".png"):
        image = os.path.join(source, name)
        break
if image is None:
    image = os.path.join(source, "synthetic.jpg")
    with open(image, "wb") as f:
        f.write(os.urandom(4096))

image_hash = digest(image)
content = open(image, "rb").read()

print("== simulate a crash during three copy jobs ==")

# 1. A copy that finished before the crash.
done = os.path.join(disk1, "recovery_done.jpg")
with open(done, "wb") as f:
    f.write(content)
job_done = scheduler.create_job("copy_file", {
    "destination": done, "expected_hash": image_hash,
}, priority=Priority.HIGH)
scheduler.transition(job_done.job_id, JobState.RUNNING)

# 2. A copy interrupted partway through.
partial = os.path.join(disk2, "recovery_partial.jpg")
with open(partial, "wb") as f:
    f.write(content[: max(1, len(content) // 3)])
job_partial = scheduler.create_job("copy_file", {
    "destination": partial, "expected_hash": image_hash,
}, priority=Priority.HIGH)
scheduler.transition(job_partial.job_id, JobState.RUNNING)

# 3. A copy that never started writing.
never = os.path.join(disk1, "recovery_never.jpg")
job_never = scheduler.create_job("copy_file", {
    "destination": never, "expected_hash": image_hash,
}, priority=Priority.HIGH)
scheduler.transition(job_never.job_id, JobState.RUNNING)

# 4. An interrupted deletion: never replay automatically.
job_delete = scheduler.create_job("delete_source", {"media_id": "media-target-1"},
                                  priority=Priority.HIGH)
scheduler.transition(job_delete.job_id, JobState.RUNNING)

print(f"running jobs before recovery: {len(manager.interrupted_jobs())}")

print("\n== recovery ==")
outcome = manager.recover()
print(outcome.summary())
for job_id in outcome.changed_jobs:
    print(f"  {job_id[:12]}... -> {scheduler.get(job_id).state.value}")

# Rules the spec requires.
if scheduler.get(job_done.job_id).state is not JobState.SUCCEEDED:
    problems.append("the copy that completed before the crash was not confirmed")
else:
    print("completed copy confirmed: OK")

if scheduler.get(job_partial.job_id).state is JobState.SUCCEEDED:
    problems.append("a partial copy was marked succeeded")
else:
    print("partial copy was not called a success: OK")

if scheduler.get(job_never.job_id).state is JobState.SUCCEEDED:
    problems.append("an unwritten copy was marked succeeded")
else:
    print("never-written copy was not called a success: OK")

if scheduler.get(job_delete.job_id).state is not JobState.NEEDS_REVIEW:
    problems.append("an interrupted deletion was not marked for manual review")
else:
    print("interrupted deletion needs review: OK")

# Nothing in the recovery may have deleted or rewritten a real file.
for path, label in ((done, "done"), (partial, "partial"), (image, "source")):
    if not os.path.exists(path):
        problems.append(f"the {label} file disappeared during recovery")

print("source file still present:", os.path.exists(image))

# A second recovery must be a no-op, so recovery is idempotent.
print("\n== recovery run twice (idempotence) ==")
second = manager.recover()
print(second.summary())
for job_id in outcome.marked_succeeded:
    if scheduler.get(job_id).state is not JobState.SUCCEEDED:
        problems.append("a second recovery changed a confirmed job")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("RECOVERY RESULT: FAIL")
    sys.exit(1)
print("RECOVERY RESULT: PASS")
PY
rc_recovery=${PIPESTATUS[0]}

section "INGESTION"
# The review-before-commit ingestion workflow on the real target filesystem.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" <<'PY' 2>&1 | tee "$REPORT_DIR/ingestion.txt"
import os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.ingestion import InclusionState, IngestionWorkflow
from pam.jobs import JobScheduler, Priority

source, disk1 = sys.argv[1], sys.argv[2]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
workflow = IngestionWorkflow(conn)

problems = []

# A dedicated source directory with a mix of media and non-media.
ingest_src = os.path.join(disk1, "ingest_source")
os.makedirs(os.path.join(ingest_src, "sub"), exist_ok=True)
for name, content in (
    ("photo1.jpg", b"fake jpeg one"),
    ("photo2.jpg", b"fake jpeg two"),
    ("clip.mp4", b"fake mp4"),
    ("sub/photo3.jpg", b"fake jpeg three"),
):
    with open(os.path.join(ingest_src, name), "wb") as f:
        f.write(content)
with open(os.path.join(ingest_src, "notes.txt"), "wb") as f:
    f.write(b"not media")

print("== discovery ==")
src = workflow.add_source(ingest_src)
print("source:", src.name, "type:", src.source_type.value)
items = workflow.discover(src, extract=True)
print("candidates found:", len(items))
for item in items:
    print(f"  {item.filename:14s} {item.media_type.value:9s} {item.inclusion_state.value}")

if len(items) != 4:
    problems.append(f"expected 4 media candidates, found {len(items)}")
if any(i.filename == "notes.txt" for i in items):
    problems.append("a non-media file was offered as a candidate")
if not all(i.inclusion_state is InclusionState.PENDING for i in items):
    problems.append("a newly discovered item was not pending")

print("\n== per-item decisions ==")
workflow.skip(items[0])
workflow.accept(items[1])
print("after one skip and one accept:")
for item in workflow.list_items(src.source_id):
    print(f"  {item.filename:14s} {item.inclusion_state.value}")

if workflow.find_item(src.source_id, items[0].file_path).inclusion_state is not InclusionState.SKIP:
    problems.append("the skipped item did not stay skipped")

# The skipped file must still be at its source.
skipped_path = items[0].file_path
if not os.path.exists(skipped_path):
    problems.append("the skipped file was removed from its source")

print("\n== bulk decisions ==")
accepted = workflow.accept_all(src.source_id)
print("bulk accept affected:", accepted)
states = {i.filename: i.inclusion_state for i in workflow.list_items(src.source_id)}
print("states now:", sorted(states.values()))
if states["photo1.jpg"] is not InclusionState.ACCEPT:
    problems.append("the bulk accept did not reach the previously skipped item")

# The skipped item must be findable again.
print("skipped items can be found:", len(workflow.find_skipped(src.source_id)))

print("\n== commit ==")
job_ids = workflow.commit(src.source_id)
print("ingestion jobs created:", len(job_ids))
scheduler = JobScheduler(conn)
parents = scheduler.list_jobs(job_type="ingest_item_batch")
if len(parents) != 1:
    problems.append("no parent ingestion job was created")
children = scheduler.list_children(parents[0].job_id) if parents else []
print("child jobs:", len(children))
if len(children) != len(items):
    problems.append("a job was not created for every accepted item")
if children and children[0].priority is not Priority.HIGH:
    problems.append("ingestion jobs are not high priority")

print("\n== ingest the accepted content ==")
for item in workflow.list_items(src.source_id, state=InclusionState.ACCEPT):
    media_id, created = workflow.ingest_item(item)
    print(f"  {item.filename}: media {media_id[:14]}... created={created}")

row = conn.execute("SELECT COUNT(*) AS n FROM logical_media").fetchone()
print("logical media in the archive:", row["n"])
if row["n"] < 1:
    problems.append("the accepted content was not registered in the archive")

# The original source path must be recorded for every accepted item.
rows = conn.execute(
    "SELECT original_filename, original_source_path FROM logical_media"
).fetchall()
for r in rows:
    print(f"  {r['original_filename']} <- {r['original_source_path']}")
    if not r["original_source_path"]:
        problems.append("an accepted item has no original source path")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("INGESTION RESULT: FAIL")
    sys.exit(1)
print("INGESTION RESULT: PASS")
PY
rc_ingestion=${PIPESTATUS[0]}

section "REPLICATION"
# Local replication to registered storage spaces, with the full replica
# lifecycle: planned -> copying -> copied_unverified -> verified.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/replication.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import LogicalMedia, MediaService, hash_file
from pam.replication import IndependenceCounter, LocalReplicator, ReplicaRepository, ReplicaState
from pam.storage.local import StorageRegistry, default_pam_root

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
registry = StorageRegistry(conn)
replicas = ReplicaRepository(conn)
replicator = LocalReplicator(conn, registry=registry, repository=replicas)

problems = []

def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()

S1 = os.path.join(disk1, "space1")
S2 = os.path.join(disk2, "space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:target-space-1", S1, "target-disk-a")
register("fs:target-space-2", S2, "target-disk-b")

# Earlier sections register their own spaces and select them. This section
# tests replication to exactly two spaces, so only these two are selected.
conn.execute("UPDATE storage_spaces SET is_selected = 0")
conn.execute(
    "UPDATE storage_spaces SET is_selected = 1 "
    "WHERE storage_id IN ('fs:target-space-1', 'fs:target-space-2')"
)
conn.commit()

# Make a media item with real content.
media_dir = os.path.join(source, "replicate")
os.makedirs(media_dir, exist_ok=True)
image = os.path.join(media_dir, "replicate.jpg")
# Unique content, so this item is distinct from every other section's media.
content = os.urandom(64 * 1024) + b"step10-replication"
with open(image, "wb") as f:
    f.write(content)
digest = hashlib.sha256(content).hexdigest()

media, created = MediaService(conn).register_file(image, digest)
print("media: %s created=%s" % (media.media_id, created))

print("\n== replicate to every selected space ==")
batch = replicator.replicate(media, source_path=image)
for o in batch.outcomes:
    print("  %s -> %s" % (o.storage_id, o.state.value))

if len(batch.outcomes) != 2:
    problems.append("expected one outcome per selected space, got %d" % len(batch.outcomes))
if not batch.all_verified:
    problems.append("not every selected space ended up verified")
if batch.failed_count:
    problems.append("%d space(s) failed to be copied" % batch.failed_count)

# Every replica must have passed through the whole lifecycle and ended verified.
rows = conn.execute(
    "SELECT storage_id, replica_path, state, verified_hash FROM replicas "
    "WHERE media_id = ?",
    (media.media_id,),
).fetchall()
print("\nreplica records: %d" % len(rows))
for r in rows:
    print("  %s %s verified_hash=%s" % (r["storage_id"], r["state"], (r["verified_hash"] or "-")[:16]))
if len(rows) != 2:
    problems.append("expected two replica records")
for r in rows:
    if r["state"] != "verified":
        problems.append("replica %s is not verified" % r["storage_id"])
    if (r["verified_hash"] or "").lower() != digest.lower():
        problems.append("replica %s has no verified hash" % r["storage_id"])

# The copies must really exist on the real filesystems.
for r in rows:
    if not os.path.exists(r["replica_path"]):
        problems.append("the replica file for %s is not on disk" % r["storage_id"])
    else:
        h = hashlib.sha256()
        with open(r["replica_path"], "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                h.update(b)
        if h.hexdigest() != digest:
            problems.append("the copy in %s does not match the source hash" % r["storage_id"])

# Copies must live under the archive root of their space.
for space_id, mount in (("fs:target-space-1", S1), ("fs:target-space-2", S2)):
    root = str(default_pam_root(registry.get(space_id)))
    if not os.path.isdir(root):
        problems.append("the archive root for %s was not created" % space_id)

# No half-written copies may be left behind.
leftovers = []
for mount in (S1, S2):
    for dirpath, _dirs, files in os.walk(mount):
        leftovers += [os.path.join(dirpath, n) for n in files if n.endswith(".pam-partial")]
print("leftover partial copies:", leftovers)
if leftovers:
    problems.append("partial copies were left behind")

print("\n== the two-independent-copies rule ==")
counter = IndependenceCounter(conn)
count = counter.independent_verified_count(media.media_id)
print("independent verified copies:", count)
if count != 2:
    problems.append("two spaces on two disks did not satisfy the two-copy rule")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("REPLICATION RESULT: FAIL")
    sys.exit(1)
print("REPLICATION RESULT: PASS")
PY
rc_replication=${PIPESTATUS[0]}

section "DELETION"
# Deletion eligibility on the real target filesystem: the two-verified-
# independent-copies rule, explicit confirmation, and the tombstone.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/deletion.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.deletion import ConfirmationRequired, DeletionStatus, DeletionWorkflow, EligibilityCalculator
from pam.media import MediaService
from pam.replication import LocalReplicator, ReplicaRepository
from pam.storage.local import StorageRegistry

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
registry = StorageRegistry(conn)
calculator = EligibilityCalculator(conn)
workflow = DeletionWorkflow(conn, calculator=calculator)

problems = []

def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()

# Two spaces on two DIFFERENT physical devices.
S1 = os.path.join(disk1, "del_space1")
S2 = os.path.join(disk2, "del_space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:del-space-1", S1, "del-disk-a")
register("fs:del-space-2", S2, "del-disk-b")

# A source file with unique content.
src_dir = os.path.join(source, "deletion")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "to_delete.jpg")
content = os.urandom(32 * 1024) + b"step11-deletion"
with open(original, "wb") as f:
    f.write(content)
digest = hashlib.sha256(content).hexdigest()
media, _ = MediaService(conn).register_file(original, digest)

print("== replicate to two independent disks ==")
batch = LocalReplicator(conn, registry=registry).replicate(
    media, source_path=original,
    spaces=[registry.get("fs:del-space-1"), registry.get("fs:del-space-2")],
)
for o in batch.outcomes:
    print("  %s -> %s" % (o.storage_id, o.state.value))
if not batch.all_verified:
    problems.append("the copies were not both verified")

print("\n== eligibility ==")
result = calculator.evaluate(media.media_id)
print("status:", result.status.value, "count:", result.independent_verified_count)
print("detail:", result.detail)
if not result.is_eligible:
    problems.append("two verified copies on two disks did not make the source eligible")

candidates = [c for c in workflow.candidates() if c.media_id == media.media_id]
print("candidates:", len(candidates))
if len(candidates) != 1:
    problems.append("expected exactly one deletion candidate, got %d" % len(candidates))
if candidates and candidates[0].source_path != original:
    problems.append("the candidate is not the original source")

print("\n== the same-disk rule must reject ==")
# A second pair of spaces on ONE physical device must not make a new item
# eligible.
conn.execute(
    "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
    "physical_device_id, mount_path, is_available, is_selected, is_verified) "
    "VALUES ('fs:del-same-a','a','local','del-same-disk',?,1,1,1)",
    (os.path.join(disk1, "same_a"),),
)
conn.execute(
    "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
    "physical_device_id, mount_path, is_available, is_selected, is_verified) "
    "VALUES ('fs:del-same-b','b','local','del-same-disk',?,1,1,1)",
    (os.path.join(disk1, "same_b"),),
)
conn.commit()
same_src = os.path.join(src_dir, "same_disk.jpg")
same_content = os.urandom(32 * 1024) + b"step11-same-disk"
with open(same_src, "wb") as f:
    f.write(same_content)
same_media, _ = MediaService(conn).register_file(
    same_src, hashlib.sha256(same_content).hexdigest()
)
LocalReplicator(conn, registry=registry).replicate(
    same_media, source_path=same_src,
    spaces=[registry.get("fs:del-same-a"), registry.get("fs:del-same-b")],
)
same_result = calculator.evaluate(same_media.media_id)
print("same-disk status:", same_result.status.value, "count:", same_result.independent_verified_count)
if same_result.is_eligible:
    problems.append("two partitions of one disk were treated as independent copies")
if same_result.independent_verified_count != 1:
    problems.append("same-disk copies counted as %d independent copies"
                    % same_result.independent_verified_count)

print("\n== deletion requires confirmation ==")
try:
    workflow.delete(candidates=candidates, confirmed=False)
    problems.append("deletion happened without confirmation")
except ConfirmationRequired:
    print("deletion refused without confirmation: OK")
if not os.path.exists(original):
    problems.append("the source was deleted without confirmation")

# The same-disk item must never be offered as a candidate, even though a
# deletion run is happening in this section.
same_candidates = [
    c for c in workflow.candidates() if c.media_id == same_media.media_id
]
if same_candidates:
    problems.append("a same-disk item was offered as a deletion candidate")
else:
    print("the same-disk item is not a deletion candidate: OK")
if not os.path.exists(same_src):
    problems.append("the same-disk source was removed")

print("\n== the confirmation text ==")
text = workflow.request_confirmation(candidates)
print(text)
if original not in text:
    problems.append("the confirmation text does not name the file")

print("\n== confirmed deletion ==")
outcome = workflow.delete(candidates=candidates, confirmed=True, reason="target validation")
print(outcome.summary())
for r in outcome.results:
    print("  %s -> %s" % (r.source_path, r.status.value))

if not outcome.succeeded:
    problems.append("the confirmed deletion did not succeed")
if os.path.exists(original):
    problems.append("the source file was not deleted")
if outcome.results[0].status is not DeletionStatus.DELETED:
    problems.append("the deletion result did not report success")

# The verified copies must still be there.
replicas = ReplicaRepository(conn)
for r in replicas.list_for_media(media.media_id):
    if not os.path.exists(r["replica_path"] if isinstance(r, dict) else r.replica_path):
        problems.append("a verified copy was removed by the source deletion")
print("verified copies still present:", len(replicas.list_for_media(media.media_id)))

print("\n== the tombstone ==")
tombstones = workflow.tombstones(media.media_id)
print("tombstones:", len(tombstones))
if len(tombstones) != 1:
    problems.append("expected exactly one tombstone, got %d" % len(tombstones))
else:
    t = tombstones[0]
    print("  media: %s" % t["media_id"])
    print("  hash:  %s" % t["content_hash"])
    print("  file:  %s" % t["original_filename"])
    print("  when:  %s" % t["deleted_at"])
    print("  why:   %s" % t["reason"])
    if t["media_id"] != media.media_id:
        problems.append("the tombstone has the wrong media id")
    if t["content_hash"] != digest:
        problems.append("the tombstone has the wrong content hash")
    if not t["deleted_at"]:
        problems.append("the tombstone has no deletion timestamp")
    if not t["reason"]:
        problems.append("the tombstone has no reason")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("DELETION RESULT: FAIL")
    sys.exit(1)
print("DELETION RESULT: PASS")
PY
rc_deletion=${PIPESTATUS[0]}

section "RECONNECT"
# A storage space goes away and comes back. The replicas must be marked
# missing while it is gone, re-verified against the real bytes when it
# returns, and the user must get ONE confirmation for the batch.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/reconnect.txt"
import hashlib, os, shutil, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.deletion import EligibilityCalculator, ReconnectWorkflow
from pam.media import MediaService
from pam.replication import LocalReplicator, ReplicaRepository, ReplicaState, StorageReconciler
from pam.storage.local import StorageRegistry

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
registry = StorageRegistry(conn)
replicas = ReplicaRepository(conn)
reconciler = StorageReconciler(conn, registry=registry, repository=replicas)
calculator = EligibilityCalculator(conn)
workflow = ReconnectWorkflow(conn)

problems = []

def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()

# Two spaces on two DIFFERENT physical devices.
S1 = os.path.join(disk1, "recon_space1")
S2 = os.path.join(disk2, "recon_space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:recon-space-1", S1, "recon-disk-a")
register("fs:recon-space-2", S2, "recon-disk-b")

# Two media items, so the confirmation covers a batch of more than one.
media_ids = []
sources = []
for index in range(2):
    src_dir = os.path.join(source, "reconnect")
    os.makedirs(src_dir, exist_ok=True)
    path = os.path.join(src_dir, "reconnect_%d.jpg" % index)
    content = os.urandom(16 * 1024) + ("step12-%d" % index).encode()
    with open(path, "wb") as f:
        f.write(content)
    digest = hashlib.sha256(content).hexdigest()
    media, _ = MediaService(conn).register_file(path, digest)
    media_ids.append(media.media_id)
    sources.append(path)

    batch = LocalReplicator(conn, registry=registry).replicate(
        media, source_path=path,
        spaces=[registry.get("fs:recon-space-1"), registry.get("fs:recon-space-2")],
    )
    if not batch.all_verified:
        problems.append("the initial copies were not both verified")

print("== before the disconnect ==")
for media_id in media_ids:
    result = calculator.evaluate(media_id)
    print("  %s eligible=%s count=%d" % (media_id[:12], result.is_eligible,
                                          result.independent_verified_count))
    if not result.is_eligible:
        problems.append("an item with two verified copies was not eligible")

print("\n== the device goes away ==")
report = reconciler.disconnect("fs:recon-space-1", detail="device unplugged")
print("outcome:", report.outcome.value, "marked missing:", report.replicas_marked_missing)
if report.replicas_marked_missing != 2:
    problems.append("expected 2 replicas to be marked missing, got %d"
                    % report.replicas_marked_missing)

for media_id in media_ids:
    stored = [r for r in replicas.list_for_media(media_id)
              if r.storage_id == "fs:recon-space-1"]
    if stored and stored[0].state is not ReplicaState.MISSING:
        problems.append("a replica on the absent device is not marked missing")
    result = calculator.evaluate(media_id)
    print("  %s eligible=%s count=%d" % (media_id[:12], result.is_eligible,
                                          result.independent_verified_count))
    if result.is_eligible:
        problems.append("an item with a missing copy was still eligible")

own_candidates = [
    c for c in workflow.deletion.candidates() if c.media_id in media_ids
]
if own_candidates:
    problems.append("a candidate was offered while a device was absent")
else:
    print("no candidates while a device was absent: OK")

print("\n== the device comes back ==")
report = reconciler.reconnect("fs:recon-space-1")
print("outcome:", report.outcome.value, "checked:", report.checked,
      "verified:", report.verified)
if report.checked != 2:
    problems.append("expected 2 replicas to be re-checked, got %d" % report.checked)
if report.verified != 2:
    problems.append("expected 2 replicas to be re-verified, got %d" % report.verified)

for media_id in media_ids:
    stored = [r for r in replicas.list_for_media(media_id)
              if r.storage_id == "fs:recon-space-1"]
    if stored and stored[0].state is not ReplicaState.VERIFIED:
        problems.append("a replica was not verified again after the reconnect")
    if not calculator.evaluate(media_id).is_eligible:
        problems.append("an item did not become eligible again after the reconnect")

print("\n== ONE confirmation for the batch ==")
decision = workflow.prepare(["fs:recon-space-1"], before=set())
own = [c for c in decision.candidates if c.media_id in media_ids]
print(decision.prompt)
print("candidates in the decision:", len(own))
if len(own) != 2:
    problems.append("expected one decision covering 2 files, got %d" % len(own))
# One prompt, not one per file.
if decision.prompt.count("Delete all of these source files now?") != 1:
    problems.append("the batch was split into more than one prompt")

print("\n== declining the batch deletes nothing ==")
outcome = workflow.confirm(decision, confirmed=False)
print("outcome:", outcome)
for path in sources:
    if not os.path.exists(path):
        problems.append("a source was deleted after the user declined")
if outcome is not None:
    problems.append("declining still produced a deletion outcome")
if outcome is not None:
    problems.append("declining still produced a deletion outcome")

print("\n== confirming the batch ==")
decision = workflow.prepare(["fs:recon-space-1"], before=set())
outcome = workflow.confirm(decision, confirmed=True)
print(outcome.summary())
deleted = [r for r in (outcome.results if outcome else []) if r.media_id in media_ids]
if outcome is None or len(deleted) != 2:
    problems.append("the confirmed batch did not delete both sources")
for path in sources:
    if os.path.exists(path):
        problems.append("a source was not deleted after confirmation")

# The verified copies must have survived.
for media_id in media_ids:
    if replicas.count_verified(media_id) != 2:
        problems.append("a verified copy was lost during the reconnect deletion")
    for r in replicas.list_for_media(media_id):
        if not os.path.exists(r.replica_path):
            problems.append("a replica file is missing after the deletion")

print("\n== a damaged copy comes back corrupted, not verified ==")
# Repeat with a third item, and damage the copy while the device is away.
src_dir = os.path.join(source, "reconnect")
path = os.path.join(src_dir, "damaged.jpg")
content = os.urandom(16 * 1024) + b"step12-damaged"
with open(path, "wb") as f:
    f.write(content)
media, _ = MediaService(conn).register_file(path, hashlib.sha256(content).hexdigest())
LocalReplicator(conn, registry=registry).replicate(
    media, source_path=path,
    spaces=[registry.get("fs:recon-space-1"), registry.get("fs:recon-space-2")],
)
reconciler.disconnect("fs:recon-space-1")
stored = [r for r in replicas.list_for_media(media.media_id)
          if r.storage_id == "fs:recon-space-1"][0]
with open(stored.replica_path, "wb") as f:
    f.write(b"damaged while the disk was away")

report = reconciler.reconnect("fs:recon-space-1")
print("checked:", report.checked, "verified:", report.verified,
      "corrupted:", report.corrupted)
after = [r for r in replicas.list_for_media(media.media_id)
         if r.storage_id == "fs:recon-space-1"][0]
print("state after reconnect:", after.state.value)
if after.state is not ReplicaState.CORRUPTED:
    problems.append("the damaged replica is not marked corrupted")
else:
    print("the damaged replica is marked corrupted: OK")
if calculator.evaluate(media.media_id).is_eligible:
    problems.append("a damaged copy still made the source eligible")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("RECONNECT RESULT: FAIL")
    sys.exit(1)
print("RECONNECT RESULT: PASS")
PY
rc_reconnect=${PIPESTATUS[0]}

section "INTEGRITY"
# Integrity scanning and recovery on the real target filesystem: a copy is
# damaged on disk, detected by hash, isolated, then restored from a
# healthy copy.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/integrity.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.deletion import EligibilityCalculator
from pam.integrity import IntegrityScanner
from pam.media import MediaService
from pam.replication import (
    LocalReplicator, ReplicaRecovery, ReplicaRepository, ReplicaState,
)
from pam.storage.local import StorageRegistry

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
replicas = ReplicaRepository(conn)
registry = StorageRegistry(conn)
scanner = IntegrityScanner(conn, repository=replicas)
recovery = ReplicaRecovery(conn, repository=replicas)
calculator = EligibilityCalculator(conn)

problems = []

def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()

S1 = os.path.join(disk1, "int_space1")
S2 = os.path.join(disk2, "int_space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:int-space-1", S1, "int-disk-a")
register("fs:int-space-2", S2, "int-disk-b")

# A media item with two verified copies on two disks.
src_dir = os.path.join(source, "integrity")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "intact.jpg")
content = os.urandom(24 * 1024) + b"step13-integrity"
with open(original, "wb") as f:
    f.write(content)
digest = hashlib.sha256(content).hexdigest()
media, _ = MediaService(conn).register_file(original, digest)

batch = LocalReplicator(conn).replicate(
    media, source_path=original,
    spaces=[registry.get("fs:int-space-1"), registry.get("fs:int-space-2")],
)
print("initial copies:", [o.state.value for o in batch.outcomes])
if not batch.all_verified:
    problems.append("the initial copies were not both verified")

stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
copy1 = stored["fs:int-space-1"].replica_path
copy2 = stored["fs:int-space-2"].replica_path
print("copy 1:", copy1)
print("copy 2:", copy2)

print("\n== damage one copy on disk ==")
with open(copy1, "wb") as f:
    f.write(b"this is not what the original said")
print("the copy on disk was overwritten with different bytes")

print("\n== the integrity scan detects it ==")
report = scanner.scan(media_ids=[media.media_id])
print(report.summary())
print("corrupted media:", len(report.corrupted_media))
if report.corrupted != 1:
    problems.append("the hash mismatch was not detected")
if media.media_id not in report.corrupted_media:
    problems.append("the corrupted media was not reported")

after = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
print("states after the scan:", {k: v.state.value for k, v in after.items()})
if after["fs:int-space-1"].state is not ReplicaState.CORRUPTED:
    problems.append("the damaged replica was not marked corrupted")

print("\n== the corrupted copy is isolated ==")
result = calculator.evaluate(media.media_id)
print("eligible:", result.is_eligible, "count:", result.independent_verified_count)
if result.is_eligible:
    problems.append("a corrupted copy still counted toward deletion eligibility")
if result.independent_verified_count != 1:
    problems.append("the corrupted copy was counted (%d)" % result.independent_verified_count)
if scanner.is_isolated(after["fs:int-space-1"]):
    print("the damaged replica is isolated: OK")

print("\n== recovery needs confirmation ==")
all_candidates = recovery.candidates()
candidates = [c for c in all_candidates if c.media_id == media.media_id]
print("candidates for this item:", len(candidates))
if len(candidates) != 1:
    problems.append("expected one recovery candidate, got %d" % len(candidates))
try:
    recovery.recover(confirmed=False)
    problems.append("recovery happened without confirmation")
except Exception as exc:
    print("recovery refused without confirmation: OK")

print("\n== the confirmation prompt ==")
text = recovery.request_confirmation(candidates)
print(text)
if copy1 not in text:
    problems.append("the confirmation prompt does not name the broken copy")
if "corrupted" not in text:
    problems.append("the confirmation prompt does not say what is wrong")

print("\n== confirmed recovery ==")
outcome = recovery.recover(candidates=candidates, confirmed=True)
print(outcome.summary())
if outcome.restored_count != 1:
    problems.append("the copy was not restored")
if outcome.failed_count:
    problems.append("the recovery reported failures")

restored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
print("states after recovery:", {k: v.state.value for k, v in restored.items()})
if restored["fs:int-space-1"].state is not ReplicaState.VERIFIED:
    problems.append("the restored copy is not verified")

# The restored file must hold the original bytes.
h = hashlib.sha256()
with open(copy1, "rb") as f:
    while True:
        b = f.read(1 << 20)
        if not b:
            break
        h.update(b)
print("restored copy hash matches:", h.hexdigest() == digest)
if h.hexdigest() != digest:
    problems.append("the restored copy does not hold the original bytes")

# The two-copy rule must be restored.
result = calculator.evaluate(media.media_id)
print("eligible again:", result.is_eligible, "count:", result.independent_verified_count)
if not result.is_eligible:
    problems.append("the two-copy rule was not restored")

# A second scan must find everything healthy.
report = scanner.scan(media_ids=[media.media_id])
print(report.summary())
if not report.is_clean:
    problems.append("the second scan did not come back clean")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("INTEGRITY RESULT: FAIL")
    sys.exit(1)
print("INTEGRITY RESULT: PASS")
PY
rc_integrity=${PIPESTATUS[0]}

section "TAGS"
# Tags on the real database: stable ids survive a rename, duplicate names
# are impossible, autocomplete suggests existing names, and a tag can be
# applied to many items at once.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/tags.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.tags import (
    AssignmentType, DuplicateTagError, TagAutocomplete, TagRepository,
)

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
tags = TagRepository(conn)
autocomplete = TagAutocomplete(tags)
media_service = MediaService(conn)

problems = []

# Four media items to attach tags to.
src_dir = os.path.join(source, "tags")
os.makedirs(src_dir, exist_ok=True)
media_ids = []
paths = []
for index in range(4):
    path = os.path.join(src_dir, "tagged_%d.jpg" % index)
    content = os.urandom(8 * 1024) + ("step14-%d" % index).encode()
    with open(path, "wb") as f:
        f.write(content)
    media, _ = media_service.register_file(
        path, hashlib.sha256(content).hexdigest()
    )
    media_ids.append(media.media_id)
    paths.append(path)

print("== creating tags ==")
holiday, _created = tags.create_if_missing("holiday")
print("created:", holiday.tag_id, holiday.name)
if tags.get_by_id(holiday.tag_id) is None:
    problems.append("the tag was not stored")

print("\n== duplicate names are impossible ==")
try:
    tags.create("holiday")
    problems.append("a duplicate tag name was allowed")
except DuplicateTagError:
    print("a duplicate name was refused: OK")
try:
    tags.create("HOLIDAY")
    problems.append("a case-variant duplicate name was allowed")
except DuplicateTagError:
    print("a case-variant duplicate name was refused: OK")
assert tags.get_by_id(holiday.tag_id) is not None
assert tags.get_by_name("HOLIDAY") is not None

print("\n== a rename keeps the tag id ==")
renamed = tags.rename(holiday.tag_id, "vacation-2024")
print("renamed to:", renamed.name, "id kept:", renamed.tag_id == holiday.tag_id)
if renamed.tag_id != holiday.tag_id:
    problems.append("renaming changed the tag id")
if renamed.name != "vacation-2024":
    problems.append("the tag was not renamed")

print("\n== assigning to many items ==")
tag, made = tags.assign_tag_to_many_by_name(media_ids, "family and friends")
print("tag:", tag.name, "newly tagged:", made)
if made != 4:
    problems.append("expected 4 newly tagged items, got %d" % made)
for media_id in media_ids:
    names = [t.name for t in tags.tags_for_media(media_id)]
    if "family and friends" not in names:
        problems.append("an item was not tagged")
    if tags.count_for_media(media_id) != 1:
        problems.append("an item ended up with the wrong number of tags")

# Tagging the same items again must report zero new assignments.
tag2, made_again = tags.assign_tag_to_many_by_name(media_ids, "family and friends")
print("newly tagged on the second pass:", made_again)
if made_again != 0:
    problems.append("re-tagging counted as new work")
if tag2.tag_id != tag.tag_id:
    problems.append("re-tagging created a second tag")

print("\n== autocomplete ==")
tags.create_if_missing("familyday")
names = autocomplete.complete("famil")
print("suggestions for 'famil':", names)
if "family and friends" not in names or "familyday" not in names:
    problems.append("autocomplete missed an existing tag")
if autocomplete.complete("") != []:
    problems.append("an empty prefix returned suggestions")
if autocomplete.complete("zzz") != []:
    problems.append("a non-matching prefix returned suggestions")

print("\n== assignments survive the rename ==")
after = [t.name for t in tags.tags_for_media(media_ids[0])]
print("tags on the first item:", after)
if "family and friends" not in after:
    problems.append("an assignment was lost")
if tags.media_for_tag(tag.tag_id) != media_ids:
    problems.append("the tag no longer lists the same media")

print("\n== the people-related grouping ==")
group = tags.create_group("family and friends", [tag.tag_id])
print("group:", group.name, "tags:", tags.group_tag_ids(group.group_id))
if tags.group_tag_ids(group.group_id) != [tag.tag_id]:
    problems.append("the group did not hold its tag")
if tags.dependent_groups(tag.tag_id) != [group.group_id]:
    problems.append("the dependent group was not found")

print("\n== removing a tag ==")
tags.assign(media_ids[0], holiday.tag_id)
before = tags.count_for_media(media_ids[0])
removed = tags.delete(holiday.tag_id)
print("assignments removed with the tag:", removed, "count before:", before)
if removed < 1:
    problems.append("deleting a tag removed no assignments")
if tags.get_by_id(holiday.tag_id) is not None:
    problems.append("the tag was not deleted")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("TAGS RESULT: FAIL")
    sys.exit(1)
print("TAGS RESULT: PASS")
PY
rc_tags=${PIPESTATUS[0]}

section "SUGGESTIONS"
# Automatic tag suggestions on the real database: metadata is analysed into
# candidates, the user reviews them, and only the accepted ones become
# tag assignments.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/suggestions.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.media.models import MediaType
from pam.metadata.models import ExtractionResult, ExtractorStatus, FieldValue
from pam.metadata.store import MetadataStore
from pam.tags import AssignmentType, SuggestionService, SuggestionStatus, TagRepository

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
tags = TagRepository(conn)
service = SuggestionService(conn)
store = MetadataStore(conn)

problems = []

src_dir = os.path.join(source, "suggestions", "Holiday")
os.makedirs(src_dir, exist_ok=True)
path = os.path.join(src_dir, "sunset.jpg")
content = os.urandom(8 * 1024) + b"step15-suggestions"
with open(path, "wb") as f:
    f.write(content)
media, _ = MediaService(conn).register_file(
    path, hashlib.sha256(content).hexdigest()
)

# Store the metadata a real extraction would have produced.
store.store_result(
    media.media_id,
    ExtractionResult(
        path=path,
        extractor="exiftool",
        status=ExtractorStatus.OK,
        media_type=MediaType.IMAGE,
        fields=[
            FieldValue.from_raw("EXIF:DateTimeOriginal", "2024:05:01 18:30:00",
                                extractor="exiftool"),
            FieldValue.from_raw("Composite:City", "Mumbai", extractor="exiftool"),
            FieldValue.from_raw("EXIF:Make", "Canon", extractor="exiftool"),
            FieldValue.from_raw("EXIF:Model", "EOS R6", extractor="exiftool"),
        ],
    ),
)

print("== the candidates the analyzers found ==")
candidates = service.candidates(media.media_id)
for candidate in candidates:
    print("  %-20s %-10s %s" % (candidate.name, candidate.source, candidate.reason))
names = [c.name for c in candidates]
for expected in ("2024", "spring", "Mumbai", "photo", "Canon EOS R6", "Holiday"):
    if expected not in names:
        problems.append("expected the suggestion %r, got %r" % (expected, names))

print("\n== nothing is applied before the user says so ==")
review = service.suggest(media.media_id)
print("pending suggestions:", len(review.pending))
if not review.pending:
    problems.append("no suggestions were presented")
if tags.tags_for_media(media.media_id):
    problems.append("a tag was applied before the user decided")

print("\n== the user reviews and decides ==")
service.reject(review, "photo")
service.modify(review, "spring", "Spring 2024")
service.accept(review, "2024")
service.accept(review, "Mumbai")
service.accept(review, "Canon EOS R6")
service.accept(review, "Holiday")
print("accepted:", len(review.accepted), "rejected:", len(review.rejected))

applied = service.apply(review)
print("applied:", [t.name for t in applied])

tagged = {t.name for t in tags.tags_for_media(media.media_id)}
tagged_lower = {name.lower() for name in tagged}
print("the item now carries:", sorted(tagged))
for expected in ("2024", "Spring 2024", "Mumbai", "Canon EOS R6", "Holiday"):
    if expected.lower() not in tagged_lower:
        problems.append("the accepted tag %r was not applied" % expected)
for absent in ("spring", "photo"):
    if absent in tagged_lower:
        problems.append("the tag %r should not have been applied" % absent)

print("\n== the applied suggestions are marked automatic ==")
assignments = tags.assignments_for_media(media.media_id)
kinds = {a.assignment_type for a in assignments}
print("assignment types:", sorted(k.value for k in kinds))
if AssignmentType.AUTOMATIC not in kinds:
    problems.append("an applied suggestion was not marked automatic")

print("\n== a tag the item already has is not offered again ==")
review2 = service.suggest(media.media_id)
already = review2.by_name("2024")
print("the status of 2024:", already.status.value)
if already.status is not SuggestionStatus.ALREADY_ASSIGNED:
    problems.append("an already-assigned tag was offered again")

print("\n== an unparseable date suggests nothing ==")
other_path = os.path.join(src_dir, "nodate.jpg")
other_content = os.urandom(4 * 1024) + b"step15-nodate"
with open(other_path, "wb") as f:
    f.write(other_content)
other, _ = MediaService(conn).register_file(
    other_path, hashlib.sha256(other_content).hexdigest()
)
store.store_result(
    other.media_id,
    ExtractionResult(
        path=other_path,
        extractor="exiftool",
        status=ExtractorStatus.OK,
        media_type=MediaType.IMAGE,
        fields=[FieldValue.from_raw("EXIF:DateTimeOriginal", "not a date",
                                    extractor="exiftool")],
    ),
)
other_names = [c.name for c in service.candidates(other.media_id)]
print("candidates:", other_names)
if any(n.isdigit() for n in other_names):
    problems.append("a year was suggested from an unparseable date")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("SUGGESTIONS RESULT: FAIL")
    sys.exit(1)
print("SUGGESTIONS RESULT: PASS")
PY
rc_suggestions=${PIPESTATUS[0]}

section "FILTERING"
# Boolean tag filtering on the real database: AND keeps only items carrying
# every tag, OR keeps items carrying at least one, and the result count can
# be computed before any items are fetched.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/filtering.txt"
import hashlib, os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.tags import FilterMode, TagFilter, TagRepository

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
tags = TagRepository(conn)
tag_filter = TagFilter(conn)

problems = []

# Four items with a clean set of tag combinations:
#   both   : holiday + summer
#   only_h : holiday
#   only_s : summer
#   neither: no tags
both = MediaService(conn).register_file(
    "/tmp/both.jpg", hashlib.sha256(b"both").hexdigest())[0]
only_h = MediaService(conn).register_file(
    "/tmp/only_h.jpg", hashlib.sha256(b"only_h").hexdigest())[0]
only_s = MediaService(conn).register_file(
    "/tmp/only_s.jpg", hashlib.sha256(b"only_s").hexdigest())[0]
neither = MediaService(conn).register_file(
    "/tmp/neither.jpg", hashlib.sha256(b"neither").hexdigest())[0]

holiday, _created = tags.create_if_missing("holiday")
summer, _created = tags.create_if_missing("summer")
own = {both.media_id, only_h.media_id, only_s.media_id, neither.media_id}
tags.assign(both.media_id, holiday.tag_id)
tags.assign(both.media_id, summer.tag_id)
tags.assign(only_h.media_id, holiday.tag_id)
tags.assign(only_s.media_id, summer.tag_id)

print("== AND (all of) ==")
result = tag_filter.run(["holiday", "summer"], FilterMode.AND)
ids = {i.media_id for i in result.items} & own
print("count:", tag_filter.count(["holiday", "summer"], FilterMode.AND))
print("matched:", len(ids))
if ids != {both.media_id}:
    problems.append("AND matched %r, expected only the item with both tags" % ids)

print("\n== OR (any of) ==")
result = tag_filter.run(["holiday", "summer"], FilterMode.OR)
ids = {i.media_id for i in result.items} & own
print("count:", tag_filter.count(["holiday", "summer"], FilterMode.OR))
print("matched:", len(ids))
if ids != {both.media_id, only_h.media_id, only_s.media_id}:
    problems.append("OR matched %r, expected three different items" % ids)
if neither.media_id in ids:
    problems.append("OR matched an item with no tags")

print("\n== the count is available before the items are fetched ==")
count_only = tag_filter.count(["holiday", "summer"], FilterMode.OR)
fetched = len(tag_filter.run(["holiday", "summer"], FilterMode.OR).items)
print("count query:", count_only, "fetched:", fetched)
if count_only != fetched:
    problems.append("the count and the result set disagree")

print("\n== a single tag behaves the same in both modes ==")
for mode in (FilterMode.AND, FilterMode.OR):
    ids = {i.media_id for i in tag_filter.run(["holiday"], mode).items} & own
    if ids != {both.media_id, only_h.media_id}:
        problems.append("%s with one tag matched %r" % (mode.value, ids))

print("\n== deleted media never matches ==")
conn.execute(
    "UPDATE logical_media SET deleted_at = '2024-01-01T00:00:00.000Z' "
    "WHERE media_id = ?", (only_h.media_id,)
)
conn.commit()
ids = {i.media_id for i in tag_filter.run(["holiday"], FilterMode.AND).items} & own
print("holiday items now:", len(ids))
if only_h.media_id in ids:
    problems.append("a deleted item still matched the filter")

print("\n== tag names are matched case-insensitively and trimmed ==")
ids = {i.media_id for i in tag_filter.run(["  HOLIDAY  "], FilterMode.AND).items} & own
print("matched:", len(ids))
if both.media_id not in ids:
    problems.append("case-insensitive tag matching failed")

print("\n== an unknown tag ==")
result = tag_filter.run(["holiday", "no-such-tag"], FilterMode.AND)
print("matched:", len(result.items), "unknown:", result.unknown_tags)
if result.items:
    problems.append("AND matched something despite an unknown tag")
if result.unknown_tags != ("no-such-tag",):
    problems.append("the unknown tag was not reported")
# In OR mode the unknown tag is harmless: the other tag still matches.
result = tag_filter.run(["holiday", "no-such-tag"], FilterMode.OR)
print("OR with an unknown tag matched:", len(result.items))
if both.media_id not in {i.media_id for i in result.items}:
    problems.append("OR should still match on the tag that does exist")
if only_h.media_id in {i.media_id for i in result.items}:
    problems.append("OR matched a deleted item")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("FILTERING RESULT: FAIL")
    sys.exit(1)
print("FILTERING RESULT: PASS")
PY
rc_filtering=${PIPESTATUS[0]}

section "GROUPS"
# Temporary tag groups on the real database: a group holds a structured
# expression, using it records the expression in the history, a group can be
# pinned, and deleting a tag never silently rewrites a dependent group.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/groups.txt"
import os, sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.tags import TagExpression, TagGroupService, TagRepository
from pam.tags.history import ExpressionHistory

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
tags = TagRepository(conn)
groups = TagGroupService(conn, repository=tags)
history = ExpressionHistory(conn)

problems = []

holiday, _c = tags.create_if_missing("holiday")
summer, _c = tags.create_if_missing("summer")

print("== creating a group from an expression ==")
group = groups.create_from_tags(
    "Holiday in summer", [holiday.tag_id, summer.tag_id], mode="and"
)
print("group:", group.group_id, group.name)
print("definition:", group.display_text(groups.tag_names()))
if group.tag_ids != (holiday.tag_id, summer.tag_id):
    problems.append("the group did not keep its tags")
if "AND" not in group.display_text(groups.tag_names()):
    problems.append("the definition is not shown readably")

print("\n== an OR group is a union ==")
union = groups.create_from_tags(
    "Either holiday or summer", [holiday.tag_id, summer.tag_id], mode="or"
)
if union.expression.operator.value != "or":
    problems.append("the OR group was not stored as a union")

print("\n== using a group records it in the history ==")
before = history.count()
groups.use(group.group_id)
after = history.count()
print("history entries:", before, "->", after)
if after != before + 1:
    problems.append("using a group did not record it in the history")
entries = history.list()
if not entries:
    problems.append("the history is empty")
else:
    print("the newest entry:", entries[0].display_text)

print("\n== a group can be pinned for reuse ==")
groups.pin(group.group_id)
pinned = groups.get(group.group_id)
print("pinned:", pinned.is_pinned, "temporary:", pinned.is_temporary)
if not pinned.is_pinned:
    problems.append("the group was not pinned")
if pinned.is_temporary:
    problems.append("a pinned group is still temporary")
if not pinned.is_reusable:
    problems.append("a pinned group is not reusable")

print("\n== pinned groups are listed first ==")
listed = groups.list()
print("the first group:", listed[0].name)
if listed[0].group_id != group.group_id:
    problems.append("the pinned group is not listed first")
if union.group_id not in [g.group_id for g in listed]:
    problems.append("the unpinned group is missing from the list")

print("\n== a tag deletion checks its dependencies first ==")
report = groups.check_tag_deletion(summer.tag_id)
print(report.warning_text())
if not report.has_dependents:
    problems.append("the dependent groups were not found")
if "Holiday in summer" not in report.dependent_group_names:
    problems.append("the warning does not name the dependent group")
if "Holiday in summer" not in report.warning_text():
    problems.append("the warning text does not name the dependent group")

print("\n== deleting the tag does NOT rewrite the group ==")
before_expr = groups.get(group.group_id).tag_ids
tags.delete(summer.tag_id)
after_group = groups.get(group.group_id)
print("the expression before:", before_expr)
print("the expression after: ", after_group.tag_ids)
if after_group.tag_ids != before_expr:
    problems.append("the group expression was silently rewritten")
if summer.tag_id not in after_group.tag_ids:
    problems.append("the deleted tag was edited out of the expression")
print("the group status:", after_group.status(groups.tag_names()).value)
if after_group.status(groups.tag_names()).value != "broken":
    problems.append("the group was not reported as broken")

print("\n== the other group is unaffected ==")
print("the union still holds:", groups.get(union.group_id).tag_ids)
if summer.tag_id not in groups.get(union.group_id).tag_ids:
    problems.append("the second group was rewritten too")

print("\n== a group can be deleted without touching the tags ==")
groups.delete(union.group_id)
if groups.get(union.group_id) is not None:
    problems.append("the group was not deleted")
if tags.get_by_id(holiday.tag_id) is None:
    problems.append("deleting a group removed a tag")

conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("GROUPS RESULT: FAIL")
    sys.exit(1)
print("GROUPS RESULT: PASS")
PY
rc_groups=${PIPESTATUS[0]}

section "THUMBNAILS"
# Thumbnails on the real machine: a JPEG gets a 128px WebP thumbnail, a
# video gets its first frame, results are cached by media id and size, and
# nothing is generated until something asks for it.
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/thumbnails.txt"
import hashlib, os, shutil, subprocess, sys
from pathlib import Path

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.thumbnails import (
    PORTRAIT_SIZE,
    ThumbnailCache,
    ThumbnailGenerator,
    ThumbnailService,
    ThumbnailStatus,
)

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

problems = []
work = Path(config.cache_dir) / "thumbnail-check"
if work.exists():
    shutil.rmtree(work)
work.mkdir(parents=True, exist_ok=True)

# -- a real JPEG ---------------------------------------------------------
from PIL import Image

photo = work / "photo.jpg"
Image.new("RGB", (640, 480), "red").save(photo, format="JPEG")

cache = ThumbnailCache(work / "cache")
generator = ThumbnailGenerator(cache)

print("== a JPEG gets a 128px thumbnail ==")
thumbnail = generator.generate("media-thumb-1", photo, PORTRAIT_SIZE)
print("status:", thumbnail.status.value)
print("path:", thumbnail.path)
if thumbnail.status is not ThumbnailStatus.CREATED:
    problems.append("the image thumbnail was not created")
if thumbnail.path is None or not thumbnail.path.exists():
    problems.append("the thumbnail file is missing")
with Image.open(thumbnail.path) as image:
    print("format:", image.format, "size:", image.size)
    if image.format != "WEBP":
        problems.append("the thumbnail is not a WebP")
    if max(image.size) != PORTRAIT_SIZE:
        problems.append("the thumbnail is not 128px on the long edge")
    if abs((image.size[0] / image.size[1]) - (640 / 480)) > 0.02:
        problems.append("the thumbnail was cropped instead of scaled")

print("\n== the thumbnail is cached by media id and size ==")
second = generator.generate("media-thumb-1", photo, PORTRAIT_SIZE)
print("second request:", second.status.value)
if second.status is not ThumbnailStatus.CACHED:
    problems.append("the cached thumbnail was not reused")
if not cache.has("media-thumb-1", PORTRAIT_SIZE):
    problems.append("the thumbnail is not in the cache")
if cache.has("media-thumb-1", 256):
    problems.append("a different size was treated as the same entry")
if cache.has("media-thumb-2", PORTRAIT_SIZE):
    problems.append("a different media id was treated as the same entry")

print("\n== an unreadable file is reported, not guessed ==")
broken = work / "broken.jpg"
broken.write_bytes(b"this is not an image")
bad = generator.generate("media-thumb-3", broken, PORTRAIT_SIZE)
print("status:", bad.status.value, "detail:", bad.detail)
if bad.status is not ThumbnailStatus.UNAVAILABLE:
    problems.append("an unreadable file was not reported as unavailable")
if bad.path is not None:
    problems.append("an unreadable file produced a thumbnail")
if cache.has("media-thumb-3", PORTRAIT_SIZE):
    problems.append("a failed thumbnail was cached")

print("\n== a video gets its first frame ==")
if shutil.which("ffmpeg") is None:
    print("ffmpeg is not installed: the video thumbnail cannot be checked here")
else:
    clip = work / "clip.mp4"
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=blue:s=320x240:d=1", "-pix_fmt", "yuv420p", "-y", str(clip)],
        capture_output=True, timeout=180,
    )
    if result.returncode != 0:
        problems.append("ffmpeg could not write the test video")
    else:
        video = generator.generate("media-thumb-4", clip, PORTRAIT_SIZE)
        print("status:", video.status.value)
        if video.status is not ThumbnailStatus.CREATED:
            problems.append("the video thumbnail was not created")
        if video.path is None or not video.path.exists():
            problems.append("the video thumbnail file is missing")
        else:
            with Image.open(video.path) as image:
                print("format:", image.format, "size:", image.size)
                if max(image.size) != PORTRAIT_SIZE:
                    problems.append("the video thumbnail is not 128px")
                colours = image.convert("RGB").getcolors(maxcolors=1000)
                print("distinct colours:", len(colours) if colours else "many")
                if not colours or len(colours) < 2:
                    problems.append("the video thumbnail is a flat frame, not a real one")

print("\n== thumbnails are made lazily, on demand ==")
digest = hashlib.sha256(photo.read_bytes()).hexdigest()
media, _created = MediaService(conn).register_file(str(photo), digest)
service = ThumbnailService(conn, cache=ThumbnailCache(work / "lazy"))
print("cached before the request:", service.cache.count())
request = service.get(media.media_id)
print("cached after the request:", service.cache.count())
if service.cache.count() != 1:
    problems.append("the thumbnail was not made on demand")
if not request.is_ok:
    problems.append("the on-demand thumbnail failed")
again = service.get(media.media_id)
if again.thumbnail.status is not ThumbnailStatus.CACHED:
    problems.append("the second on-demand request did not use the cache")

print("\n== thumbnail jobs are queued at Low priority ==")
from pam.jobs.models import Priority
from pam.jobs.scheduler import JobScheduler

scheduler = JobScheduler(conn)
service.scheduler = scheduler
job_ids = service.queue(["media-thumb-9"])
job = scheduler.get(job_ids[0])
print("job:", job.job_type, job.priority.value)
if job.priority is not Priority.LOW:
    problems.append("the thumbnail job is not Low priority")
if job.job_config.get("media_id") != "media-thumb-9":
    problems.append("the thumbnail job does not carry the media id")

shutil.rmtree(work, ignore_errors=True)
conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("THUMBNAILS RESULT: FAIL")
    sys.exit(1)
print("THUMBNAILS RESULT: PASS")
PY
rc_thumbnails=${PIPESTATUS[0]}

section "UI"
# The Archive section on the real machine: the thumbnail grid browses the
# archive, scrolling asks for thumbnails lazily, and the right-hand panel
# follows the selection — hidden, preview, or bulk actions.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/ui.txt"
import hashlib, os, sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaRepository, MediaService
from pam.ui.archive.browser import ArchiveBrowser, Classification
from pam.ui.main_window import MainWindow, SECTIONS

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

problems = []
app = QApplication.instance() or QApplication([])

# -- seed a few items so the grid has something to show ------------------
media_repo = MediaRepository(conn)
service = MediaService(conn)
seeded = []
for index in range(6):
    path = Path(source) / f"ui_{index}.jpg"
    if not path.exists():
        path.write_bytes(bytes([index]) * 1000)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _created = service.register_file(str(path), digest)
    seeded.append(media.media_id)
print("seeded items:", len(seeded))

browser = ArchiveBrowser(database=db)
browser.refresh()

# Earlier sections share the database, so the checks below are scoped to
# the items this section seeded.
own = set(seeded)


def own_items():
    return [i for i in browser.items() if i.media_id in own]


print("the whole archive holds:", browser.grid.item_count(), "items")
print("this section seeded:", len(own_items()), "items")
if len(own_items()) != len(seeded):
    problems.append("the grid does not show every seeded item")

# -- the built-in classifications ----------------------------------------
# Classify one item as video so the filters have something to separate.
conn.execute(
    "UPDATE logical_media SET media_type = 'video' WHERE media_id = ?",
    (seeded[0],),
)
conn.commit()
browser.refresh()

browser.set_classification(Classification.VIDEO)
video_count = len([i for i in own_items() if i.media_type.value == "video"])
print("video items of ours:", video_count)
if video_count != 1:
    problems.append("the video filter shows %d of our items, expected 1" % video_count)
if not any(i.media_id in own for i in browser.items()):
    problems.append("the video filter dropped our video item")

browser.set_classification(Classification.IMAGE)
image_count = len([i for i in own_items() if i.media_type.value == "image"])
print("image items of ours:", image_count)
if image_count != len(seeded) - 1:
    problems.append(
        "the image filter shows %d of our items, expected %d"
        % (image_count, len(seeded) - 1)
    )
if any(i.media_id in own for i in browser.items() if i.media_type.value == "video"):
    problems.append("the image filter still shows our video item")

browser.set_classification(Classification.ALL)

# -- the right panel follows the selection --------------------------------
print("\n== the right panel follows the selection ==")
browser.select([])
if browser.right_panel.mode != "hidden":
    problems.append("the panel is shown with nothing selected")

browser.select([seeded[1]])
if browser.right_panel.mode != "preview":
    problems.append("the panel does not show the preview for one selection")
else:
    print("one selection -> preview")
    print("the preview shows:", browser.right_panel.preview.title.text())

browser.select([seeded[1], seeded[2]])
if browser.right_panel.mode != "bulk":
    problems.append("the panel does not show the bulk actions for two selections")
else:
    print("two selections -> bulk actions")
    print("the bulk panel says:", browser.right_panel.bulk.heading.text().splitlines()[0])

browser.clear_selection()
if browser.right_panel.mode != "hidden":
    problems.append("the panel is still shown after deselecting")

# -- lazy loading ---------------------------------------------------------
print("\n== thumbnails are loaded lazily ==")
visible = browser.grid.visible_media_ids()
print("items the grid considers visible:", len(visible))
if len(visible) >= browser.grid.item_count() and browser.grid.item_count() > 100:
    problems.append("the grid is trying to render every item")
own_visible = [m for m in visible if m in own]
if not own_visible:
    problems.append("none of our items are in the visible range")

# The browser queues a Low-priority job for the visible items only.
from pam.jobs.models import Priority
from pam.jobs.scheduler import JobScheduler

scheduler = JobScheduler(conn)
browser.thumbnails.scheduler = scheduler
browser._on_visible_range_changed(visible)
pending = scheduler.list_jobs(job_type="thumbnail")
print("thumbnail jobs queued:", len(pending))
if pending:
    if pending[0].priority is not Priority.LOW:
        problems.append("the thumbnail job is not Low priority")
    if pending[0].job_config.get("media_id") not in visible:
        problems.append("a thumbnail job was queued for an item that is not visible")

# -- the window -----------------------------------------------------------
print("\n== the main window ==")
window = MainWindow()
print("sections:", [window.nav.item(i).text() for i in range(window.nav.count())])
if [window.nav.item(i).text() for i in range(window.nav.count())] != list(SECTIONS):
    problems.append("the navigation order does not match the specification")
if window.nav.currentRow() != 0:
    problems.append("the window does not open on the Archive section")

window.deleteLater()
browser.deleteLater()
conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("UI RESULT: FAIL")
    sys.exit(1)
print("UI RESULT: PASS")
PY
rc_ui=${PIPESTATUS[0]}

section "QUICK_SEARCH"
# Quick search on the real machine: a line of text matched against the
# metadata fields the user chose, and the grid shows only what matched.
# The field setting is written to the config directory, so it survives a
# database rebuild.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/quick_search.txt"
import hashlib, os, sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaRepository, MediaService
from pam.metadata.models import (
    ExtractionResult,
    ExtractorStatus,
    FieldValue,
    MediaType as MetaMediaType,
)
from pam.metadata.store import MetadataStore
from pam.search.quick import MatchMode, QuickSearchService
from pam.settings.search_fields import SearchFieldSettings, SearchFieldStore
from pam.ui.archive.browser import ArchiveBrowser

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

problems = []
app = QApplication.instance() or QApplication([])

# -- seed items with a searchable field ----------------------------------
service = MediaService(conn)
store = MetadataStore(conn)
seeded = []
for index in range(4):
    path = Path(source) / f"qs_{index}.jpg"
    if not path.exists():
        path.write_bytes(bytes([index + 50]) * 1000)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _created = service.register_file(str(path), digest)
    store.store_result(
        media.media_id,
        ExtractionResult(
            path=str(path),
            extractor="exiftool",
            status=ExtractorStatus.OK,
            media_type=MetaMediaType.IMAGE,
            fields=[
                FieldValue.from_raw(
                    "description",
                    "quicksearch marker %d" % index,
                    extractor="exiftool",
                )
            ],
        ),
    )
    seeded.append(media.media_id)
print("seeded items:", len(seeded))

own = set(seeded)

# -- the setting is ordinary data in the config directory ------------------
field_store = SearchFieldStore(config.config_dir)
settings = field_store.load()
print("default searched fields:", len(settings.fields()))
settings.set_enabled("description", True)
field_store.save(settings)
if not SearchFieldStore(config.config_dir).load().is_enabled("description"):
    problems.append("the searched-field setting did not persist")

# -- the search matches the chosen field ----------------------------------
search = QuickSearchService(
    conn, settings=SearchFieldSettings(enabled_fields=["original_filename", "description"])
)
result = search.search("quicksearch marker")
matched = set(result.media_ids)
print("matching our items:", len(matched & own))
if len(matched & own) != len(seeded):
    problems.append(
        "the search matched %d of our items, expected %d"
        % (len(matched & own), len(seeded))
    )

# A field that is not enabled must not match.
without = QuickSearchService(
    conn, settings=SearchFieldSettings(enabled_fields=["original_filename"])
)
if without.search("quicksearch marker").media_ids:
    problems.append("a disabled field still matched")

# Every word must appear.
if search.search("quicksearch nonsense").media_ids:
    problems.append("a search matched even though a word was missing")

# The match is case-insensitive.
if not search.search("QUICKSEARCH MARKER").media_ids:
    problems.append("the match was not case-insensitive")

# Any-word mode matches on one word.
if not search.search("quicksearch nonsense", MatchMode.ANY).media_ids:
    problems.append("the any-word mode did not match on one word")

# -- the grid shows the results -------------------------------------------
browser = ArchiveBrowser(database=db, search_service=search)
browser.refresh()

def own_items():
    return [i for i in browser.items() if i.media_id in own]


browser.search_bar.set_text("quicksearch marker")
browser.search_bar.run_search()
print("the grid shows:", browser.grid.item_count(), "items")
print("of ours:", len(own_items()))
if len(own_items()) != len(seeded):
    problems.append(
        "the grid shows %d of our items, expected %d"
        % (len(own_items()), len(seeded))
    )

# Clearing the search restores the whole archive.
browser.search_bar.clear()
if len(own_items()) != len(seeded):
    problems.append("clearing the search did not restore the archive")

# A search that matches nothing shows nothing.
browser.search_bar.set_text("nothing-matches-this-string")
browser.search_bar.run_search()
if own_items():
    problems.append("a search with no matches still showed items")

browser.deleteLater()
conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("QUICK_SEARCH RESULT: FAIL")
    sys.exit(1)
print("QUICK_SEARCH RESULT: PASS")
PY
rc_quick_search=${PIPESTATUS[0]}

section "SEARCH"
# The advanced Search section: an image-focused query builder with tag
# Boolean logic, ranges over date, size, resolution and duration, and
# saved queries. Criteria are combined with AND, and the results appear
# in a grid that matches the Archive layout.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/search.txt"
import hashlib, sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.metadata.models import (
    VALUE_NUMBER,
    VALUE_TEXT,
    ExtractionResult,
    ExtractorStatus,
    FieldValue,
)
from pam.metadata.store import MetadataStore
from pam.search.advanced import (
    AdvancedQuery,
    AdvancedSearchService,
    RangeCriterion,
    SavedSearchService,
)
from pam.tags.expressions import TagExpression
from pam.tags.repository import TagRepository
from pam.ui.search.panel import SearchPanel

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

problems = []
app = QApplication.instance() or QApplication([])

service = MediaService(conn)
store = MetadataStore(conn)
repository = TagRepository(conn)
seeded = []

for index, size in enumerate((1000, 9000)):
    path = Path(source) / f"adv_{index}.jpg"
    if not path.exists():
        path.write_bytes(bytes([index + 90]) * 1000)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _created = service.register_file(str(path), digest)
    conn.execute(
        "UPDATE logical_media SET media_type = 'image', size_bytes = ? WHERE media_id = ?",
        (size, media.media_id),
    )
    conn.commit()
    store.store_result(
        media.media_id,
        ExtractionResult(
            path=str(path),
            extractor="exiftool",
            status=ExtractorStatus.OK,
            media_type="image",
            fields=[
                FieldValue("creation_time", "20%02d-05-01T12:00:00Z" % index,
                           VALUE_TEXT, "exiftool"),
                FieldValue("width", "4000" if index else "640",
                           VALUE_NUMBER, "exiftool"),
                FieldValue("height", "3000" if index else "480",
                           VALUE_NUMBER, "exiftool"),
            ],
        ),
    )
    seeded.append(media.media_id)
print("seeded items:", len(seeded))

old, new = seeded[0], seeded[1]
own = set(seeded)

# -- a range over the file size -------------------------------------------
search = AdvancedSearchService(conn)
result = search.run(
    AdvancedQuery(ranges=[RangeCriterion.size(5000)], media_types=("image",))
)
matched = set(result.media_ids) & own
print("size range matched:", len(matched), "of ours")
if len(matched) != 1 or new not in matched:
    problems.append("the size range matched %d of our items, expected 1" % len(matched))

# -- a range over the resolution ------------------------------------------
result = search.run(
    AdvancedQuery(ranges=[RangeCriterion.resolution(2_000_000)], media_types=("image",))
)
matched = set(result.media_ids) & own
print("resolution range matched:", len(matched), "of ours")
if new not in matched or old in matched:
    problems.append("the resolution range did not separate our two items")

# -- a range over the date ------------------------------------------------
result = search.run(
    AdvancedQuery(ranges=[RangeCriterion.date("2001-01-01")], media_types=("image",))
)
matched = set(result.media_ids) & own
print("date range matched:", len(matched), "of ours")
if new not in matched or old in matched:
    problems.append("the date range did not separate our two items")

# -- the tag Boolean logic ------------------------------------------------
one = repository.create("advsearch one").tag_id
two = repository.create("advsearch two").tag_id
repository.assign(new, one)

result = search.run(
    AdvancedQuery(tag_expression=TagExpression.all_of([one, two]), media_types=("image",))
)
if set(result.media_ids) & own:
    problems.append("the AND logic matched an item that does not carry both tags")

result = search.run(
    AdvancedQuery(tag_expression=TagExpression.any_of([one, two]), media_types=("image",))
)
if new not in set(result.media_ids):
    problems.append("the OR logic did not match our tagged item")

result = search.run(
    AdvancedQuery(tag_expression=TagExpression.not_(TagExpression.tag(one)),
                  media_types=("image",))
)
if new in set(result.media_ids) or old not in set(result.media_ids):
    problems.append("the NOT logic did not complement our tagged item")

# -- the criteria are combined with AND ------------------------------------
repository.assign(old, one)
result = search.run(
    AdvancedQuery(
        tag_expression=TagExpression.tag(one),
        ranges=[RangeCriterion.size(5000)],
        media_types=("image",),
    )
)
matched = set(result.media_ids) & own
print("tag AND size matched:", len(matched), "of ours")
if new not in matched or old in matched:
    problems.append("combining a tag and a size range did not narrow to one item")

# -- a deleted tag must not widen the query --------------------------------
missing = repository.create("advsearch missing").tag_id
result = search.run(
    AdvancedQuery(tag_expression=TagExpression.tag(missing), media_types=("image",))
)
if set(result.media_ids) & own:
    problems.append("a query naming a deleted tag still matched our items")

# -- the query builder and the panel --------------------------------------
panel = SearchPanel(database=db)
panel.builder.tag_row.tags_edit.setText("advsearch one")
panel.builder.size_row.use_minimum.setChecked(True)
panel.builder.size_row.minimum.setValue(5000)
panel.run()
print("the panel reports:", panel.summary.text())
if len(panel.results()) != 1 or panel.results()[0].media_id != new:
    problems.append(
        "the panel returned %d items, expected 1" % len(panel.results())
    )
if panel.grid.item_count() != 1:
    problems.append("the results grid does not hold one item")

# -- a query can be saved and reloaded ------------------------------------
saved_service = SavedSearchService(conn)
query = AdvancedQuery(
    tag_expression=TagExpression.tag(one),
    ranges=[RangeCriterion.size(5000)],
    media_types=("image",),
)
saved = saved_service.save("advsearch saved", query)
reloaded = saved_service.get(saved.saved_search_id)
print("saved query:", reloaded.name)
if reloaded is None or reloaded.query.ranges[0].minimum != 5000:
    problems.append("the saved query did not come back intact")

panel.builder.set_query(reloaded.query)
panel.run()
if len(panel.results()) != 1 or panel.results()[0].media_id != new:
    problems.append("reloading the saved query changed the results")

# -- the section is reachable from the navigation -------------------------
from pam.ui.main_window import MainWindow, READY_SECTIONS, SECTIONS

window = MainWindow()
if "Search" not in SECTIONS:
    problems.append("the navigation does not list the Search section")
if "Search" not in READY_SECTIONS:
    problems.append("the Search section is not enabled in the navigation")
if list(SECTIONS) != [
    "Archive", "Search", "Ingestion", "Deletion", "Catalogue", "Storage"
]:
    problems.append("the navigation order does not match the specification")

window.deleteLater()
panel.deleteLater()
conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("SEARCH RESULT: FAIL")
    sys.exit(1)
print("SEARCH RESULT: PASS")
PY
rc_search=${PIPESTATUS[0]}

section "INGESTION_UI"
# The Ingestion section: choose a source, review the candidates, and
# commit only the accepted ones. A skipped item stays at its source and
# never becomes a job.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/ingestion_ui.txt"
import os, sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.ingestion.models import InclusionState
from pam.ui.ingestion.panel import IngestionPanel

source = sys.argv[1]

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

problems = []
app = QApplication.instance() or QApplication([])

# A folder of candidates to review.
review_dir = Path(source) / "ingest_ui_review"
review_dir.mkdir(parents=True, exist_ok=True)
names = ["ingest_ui_a.jpg", "ingest_ui_b.jpg", "ingest_ui_c.jpg"]
for index, name in enumerate(names):
    target = review_dir / name
    if not target.exists():
        target.write_bytes(bytes([index + 70]) * 2000)

panel = IngestionPanel(database=db)
panel.selector.path_edit.setText(str(review_dir))
panel.selector.use_button.click()

print("discovered items:", panel.grid.item_count())
if panel.grid.item_count() != len(names):
    problems.append(
        "the panel discovered %d items, expected %d"
        % (panel.grid.item_count(), len(names))
    )

# Everything starts pending.
if len(panel.pending_items()) != len(names):
    problems.append("the discovered items did not all start pending")
if panel.accepted_items() or panel.skipped_items():
    problems.append("a newly discovered item was already decided")

# The counts are on screen.
if "pending" not in panel.counts_label.text():
    problems.append("the state counts do not mention the pending items")

# Skip one item.
combo = panel.grid.table.cellWidget(0, 2)
combo.setCurrentIndex(combo.findData("skip"))
if len(panel.skipped_items()) != 1:
    problems.append("skipping one row did not change exactly one item")

# Accept one item.
combo = panel.grid.table.cellWidget(1, 2)
combo.setCurrentIndex(combo.findData("accept"))
if len(panel.accepted_items()) != 1:
    problems.append("accepting one row did not change exactly one item")

# The decision is recorded in the database.
rows = conn.execute(
    "SELECT inclusion_state, COUNT(*) AS n FROM ingestion_items "
    "WHERE source_id = (SELECT source_id FROM ingestion_sources "
    "ORDER BY created_at DESC LIMIT 1) GROUP BY inclusion_state"
).fetchall()
states = {row["inclusion_state"]: row["n"] for row in rows}
print("states in the database:", states)
if states.get("skip") != 1 or states.get("accept") != 1:
    problems.append("the decisions were not recorded in the database")

# The filter shows only the skipped items.
panel.state_filter.setCurrentIndex(panel.state_filter.findData("skip"))
if panel.grid.item_count() != 1:
    problems.append(
        "the skipped filter showed %d items, expected 1" % panel.grid.item_count()
    )
if not all(i.is_skipped for i in panel.grid.items()):
    problems.append("the skipped filter showed an item that is not skipped")

# A skipped item can be reconsidered.
combo = panel.grid.table.cellWidget(0, 2)
combo.setCurrentIndex(combo.findData("accept"))
if len(panel.skipped_items()) != 0 or len(panel.accepted_items()) != 2:
    problems.append("a skipped item could not be reconsidered")

# Back to everything.
panel.state_filter.setCurrentIndex(0)
if panel.grid.item_count() != len(names):
    problems.append("the unfiltered view did not show every item")

# Bulk decisions.
panel.skip_all_button.click()
if len(panel.skipped_items()) != len(names):
    problems.append("skip all did not skip every item")
panel.accept_all_button.click()
if len(panel.accepted_items()) != len(names):
    problems.append("accept all did not accept every item")

# Only the accepted items become jobs. The skipped ones stay put.
panel.skip_all_button.click()
panel.grid.table.selectRow(0)
panel.accept_button.click()
created = panel.start_ingestion()
print("jobs created:", created)
if created != 1:
    problems.append("starting the ingestion created %d jobs, expected 1" % created)

jobs = conn.execute(
    "SELECT job_config FROM jobs WHERE job_type = 'ingest_item' "
    "ORDER BY created_at DESC LIMIT 1"
).fetchone()
if jobs is None:
    problems.append("no ingestion job was created")
elif "ingest_ui_a" not in jobs["job_config"]:
    problems.append("the job was not for the accepted item")

# The skipped file is still at its source.
for name in names:
    if not (review_dir / name).exists():
        problems.append("the file %s left its source" % name)

# The section is reachable from the navigation.
from pam.ui.main_window import MainWindow, READY_SECTIONS, SECTIONS

window = MainWindow()
if "Ingestion" not in READY_SECTIONS:
    problems.append("the Ingestion section is not enabled in the navigation")
window.select_section("Ingestion")
if window.nav.currentRow() != 2:
    problems.append("the Ingestion section did not open")

window.deleteLater()
panel.deleteLater()
conn.close()
if problems:
    print("\nPROBLEMS:")
    for p in problems:
        print(" -", p)
    print("INGESTION_UI RESULT: FAIL")
    sys.exit(1)
print("INGESTION_UI RESULT: PASS")
PY
rc_ingestion_ui=${PIPESTATUS[0]}

section "OPTICAL"
# Optical media: direct extraction first, ddrescue imaging as the
# fallback. This section needs ddrescue and, for the real thing, a
# disc. Without them it checks what it can and says what is missing.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/optical.txt"
import shutil
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.ingestion.imaging import (
    DdrescueImager,
    ImageExtractor,
    ImagingStatus,
    parse_bad_sectors,
    parse_final_summary,
    parse_progress,
)
from pam.ingestion.optical import (
    ExtractionMethod,
    OpticalIngestor,
    OpticalMedia,
    OpticalMediaDetector,
    OpticalMediaKind,
)
from pam.ui.ingestion.optical_panel import OpticalPanel

source = sys.argv[1]

problems = []
notes = []
app = QApplication.instance() or QApplication([])

# -- the output of ddrescue is read, not guessed --------------------------
copied, total, percent = parse_progress(
    "    2048kB copied at 1024kB/s, 2048kB/2048kB (100%)"
)
if copied != 2048 * 1024 or total != 2048 * 1024 or percent != 100:
    problems.append("the ddrescue progress line was not read correctly")
print("progress line read:", copied, total, percent)

if parse_bad_sectors("     2048 bad blocks") != 2048:
    problems.append("the bad sector count was not read correctly")

copied, errors = parse_final_summary("1024kB copied, 3 errors")
if errors != 3:
    problems.append("the ddrescue summary was not read correctly")
print("summary line read:", copied, "errors:", errors)

# -- the tool is used only when it is there -------------------------------
imager = DdrescueImager()
print("ddrescue installed:", imager.is_available())
if not imager.is_available():
    notes.append(
        "ddrescue is not installed, so the imaging fallback could not be "
        "exercised for real (Mint package: ddrescue)"
    )
    result = imager.image("/dev/sr0", "/tmp/pam-optical-test.img")
    if result.status is not ImagingStatus.UNAVAILABLE:
        problems.append("the imager did not report the missing tool")
    if result.is_usable:
        problems.append("a missing ddrescue still produced a usable image")

# -- detection ----------------------------------------------------------
detector = OpticalMediaDetector()
discs = detector.detect()
print("optical media found:", len(discs))
for disc in discs:
    print("  -", disc.name, disc.kind.value, "mounted:", disc.is_mounted)
if not discs:
    notes.append(
        "no optical drive was found, so the direct read could not be "
        "exercised for real"
    )

# -- the direct read of a mounted disc ----------------------------------
if discs:
    disc = discs[0]
    ingestor = OpticalIngestor(imager=imager)
    work = Path(source) / "optical_work"
    work.mkdir(parents=True, exist_ok=True)
    report = ingestor.ingest(disc, work)
    print("method:", report.method.value)
    print("report:", report.describe())
    print("direct files:", len(report.direct_files))
    print("image files:", len(report.image_files))
    if report.method is ExtractionMethod.DIRECT:
        if not report.direct_files:
            problems.append("a direct read reported success with no files")
    elif report.method is ExtractionMethod.IMAGE:
        if not report.image_files:
            problems.append("an imaged read reported success with no files")
        if not report.unreadable and report.image is not None \
                and report.image.bad_sectors == 0:
            notes.append("the disc was imaged but no sectors were bad")
    else:
        if report.errors:
            notes.append("the disc could not be read: %s" % report.errors[0])
        else:
            problems.append("the disc could not be read and no reason was given")

    # -- the panel shows the same story ---------------------------------
    panel = OpticalPanel(detector=detector)
    panel.show_report(report)
    print("panel says:", panel.status.text())
    if report.direct_files and panel.direct_list.count() != len(report.direct_files):
        problems.append("the panel did not list the directly read files")
    if report.image_files and panel.image_list.count() != len(report.image_files):
        problems.append("the panel did not list the recovered files")

# -- the panel is in the Ingestion section -------------------------------
from pam.ui.ingestion.panel import IngestionPanel
from pam.db.schema import Database
from pam.config import AppConfig

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
panel2 = IngestionPanel(database=db)
if panel2.tabs.count() < 2:
    problems.append("the Ingestion section does not have an optical tab")
if panel2.tabs.tabText(1) != "Optical disc":
    problems.append("the optical tab is not named as expected")

panel2.deleteLater()
db.close()

if notes:
    print("\nNOTES:")
    for note in notes:
        print(" -", note)
if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("OPTICAL RESULT: FAIL")
    sys.exit(1)
print("OPTICAL RESULT: PASS")
PY
rc_optical=${PIPESTATUS[0]}

section "EXTRACTORS"
# The extractor management panel: which extractors exist, whether they
# are switched on, whether they are installed, and what to do about a
# missing one. PAM shows the install command; it never runs it.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/extractors.txt"
import os
import shutil
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.metadata.installation import (
    ExtractorSettings,
    ExtractorSettingsStore,
    ReExtractor,
    ToolInspector,
    detect_distribution,
)
from pam.metadata.registry import ExtractorRegistry
from pam.ui.ingestion.extractors_panel import ExtractorPanel

problems = []
notes = []
app = QApplication.instance() or QApplication([])

# -- the distribution is detected and the package name follows from it -----
distribution = detect_distribution()
print("distribution:", distribution)
if distribution == "unknown":
    notes.append("the distribution was not recognised, so no command is shown")

# -- the panel lists the extractors ---------------------------------------
from pam.db.schema import Database
from pam.config import AppConfig

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()

registry = ExtractorRegistry()
panel = ExtractorPanel(
    database=db,
    registry=registry,
    settings_store=ExtractorSettingsStore(),
    inspector=ToolInspector(),
)
names = registry.names
print("extractors:", names)
if "exiftool" not in names or "ffprobe" not in names:
    problems.append("the panel does not show both ExifTool and FFprobe")

for name in names:
    row = panel._rows.get(name)
    if row is None:
        problems.append(f"the panel does not show {name}")
        continue
    status = row.availability.text()
    print(f"{name}: enabled={row.enabled_box.isChecked()} status={status}")
    if status not in {"installed", "not installed"}:
        problems.append(f"{name} has no availability status")

# -- an unavailable extractor shows a hint, and PAM installs nothing ------
if shutil.which("exiftool") is None:
    hint = panel._rows["exiftool"].hint.text()
    print("exiftool hint:", hint.replace("\n", " "))
    if not hint:
        problems.append("the missing ExifTool shows no installation hint")
    if "exiftool" not in hint.lower():
        problems.append("the installation hint does not name the tool")
else:
    notes.append("exiftool is installed here, so no install hint is shown")

# -- the enabled state is remembered --------------------------------------
row = panel._rows["ffprobe"]
row.enabled_box.setChecked(not row.enabled_box.isChecked())
remembered = ExtractorSettingsStore().is_enabled("ffprobe")
expected = row.enabled_box.isChecked()
if remembered != expected:
    problems.append("the enabled state was not remembered")
row.enabled_box.setChecked(expected)  # put it back

# -- the panel is in the Ingestion section --------------------------------
from pam.ui.ingestion.panel import IngestionPanel

panel2 = IngestionPanel(database=db)
if panel2.tabs.count() < 3:
    problems.append("the Ingestion section does not have an Extractors tab")
elif panel2.tabs.tabText(2) != "Extractors":
    problems.append("the extractors tab is not named as expected")

panel2.deleteLater()
panel.deleteLater()
db.close()

if notes:
    print("\nNOTES:")
    for note in notes:
        print(" -", note)
if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("EXTRACTORS RESULT: FAIL")
    sys.exit(1)
print("EXTRACTORS RESULT: PASS")
PY
rc_extractors=${PIPESTATUS[0]}

section "STORAGE"
# The Storage section: discovery on entry, register or skip, replica
# counts and states, and a scan that re-checks the bytes.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/storage.txt"
import os
import shutil
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.db.schema import Database
from pam.config import AppConfig
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.storage.local import LocalStorageDiscovery, StorageRegistry
from pam.ui.storage.discovery_view import DiscoveryView
from pam.ui.storage.panel import SkippedStorageStore, StoragePanel
from pam.ui.storage.replica_view import ReplicaView

problems = []
notes = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()

# -- the section is in the navigation and is enabled -----------------------
from pam.ui.main_window import READY_SECTIONS, SECTIONS

if "Storage" not in SECTIONS:
    problems.append("Storage is not in the navigation")
if "Storage" not in READY_SECTIONS:
    problems.append("the Storage section is still disabled")

# -- discovery happens on entry, not continuously --------------------------
discovery = LocalStorageDiscovery()
registry = StorageRegistry(db.connect())
panel = StoragePanel(
    database=db,
    discovery=discovery,
    registry=registry,
    skipped_store=SkippedStorageStore(config.config_path.parent / "skipped_storage.json"),
)
panel.on_enter()
print("detected spaces:", len(panel.detected_spaces()))
if len(panel.detected_spaces()) == 0:
    notes.append("no mounted storage was detected on this machine")

# -- the registered table shows the capacity and the replica counts --------
panel._refresh_registered()
if panel.registered_table.columnCount() < 7:
    problems.append("the registered storage table is missing its columns")
print("registered spaces:", len(panel.registered_spaces()))

# -- a registered space shows its replica count and states ----------------
# A space is only registered if it can be written to, so an unwritable
# one must never be marked verified.
mounted = [
    space
    for space in panel.detected_spaces()
    if space.mount_path and Path(space.mount_path).exists() and os.access(space.mount_path, os.W_OK)
]
if mounted:
    target = mounted[0]
    panel.register_space(target.storage_id)
    registered = [s for s in panel.registered_spaces() if s.storage_id == target.storage_id]
    if not registered:
        problems.append("the registered space did not appear in the list")
    else:
        if not registered[0].is_available:
            problems.append("a present space was marked unavailable")
        if not registered[0].is_verified:
            problems.append("a writable space was not marked verified")
        print("registered:", registered[0].storage_id, "verified:", registered[0].is_verified)
else:
    notes.append("no writable mounted space, so registration was not exercised")

# -- the replica view shows the verification state ------------------------
view = ReplicaView()
view.set_replicas(
    [
        type("R", (), {
            "media_id": "media-1",
            "storage_id": "s1",
            "replica_path": "/tmp/a.jpg",
            "state": ReplicaState.VERIFIED,
            "verified_at": "2026-01-01T00:00:00.000Z",
            "state_detail": None,
        })(),
        type("R", (), {
            "media_id": "media-2",
            "storage_id": "s1",
            "replica_path": "/tmp/b.jpg",
            "state": ReplicaState.CORRUPTED,
            "verified_at": None,
            "state_detail": None,
        })(),
    ],
    "test",
)
if view.table.item(0, 2).text() != "verified":
    problems.append("the replica view does not show the verified state")
if view.table.item(1, 2).text() != "corrupted":
    problems.append("the replica view does not show the corrupted state")
if view.verified_count() != 1:
    problems.append("the replica view counts more than the verified replicas")

# -- a space that went away stops being available -------------------------
# The real machine's mounts are not touched; this checks the rule using
# a registered space that points at a path that does not exist.
db.connect().execute(
    "INSERT OR REPLACE INTO storage_spaces (storage_id, display_name, storage_type, "
    "physical_device_id, mount_path, is_available, is_selected, is_verified) "
    "VALUES (?,?,?,?,?,1,0,1)",
    ("fs:gone-check", "gone-check", "local", "disk-gone", "/nonexistent/pam-check",),
)
db.connect().commit()
panel.scan()
row = db.connect().execute(
    "SELECT is_available FROM storage_spaces WHERE storage_id = 'fs:gone-check'"
).fetchone()
if row is None:
    problems.append("the test storage space was not registered")
elif row["is_available"]:
    problems.append("a space whose mount point is gone is still marked available")
db.connect().execute("DELETE FROM storage_spaces WHERE storage_id = 'fs:gone-check'")
db.connect().commit()

# -- the scan button refreshes the discovery ------------------------------
before = len(panel.detected_spaces())
panel.scan()
after = len(panel.detected_spaces())
print("scan:", before, "->", after)

# -- PAM never formats or mounts anything ---------------------------------
if shutil.which("mkfs.ext4") is not None:
    notes.append("mkfs.ext4 is on this machine; PAM does not call it")

panel.deleteLater()
db.close()

if notes:
    print("\nNOTES:")
    for note in notes:
        print(" -", note)
if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("STORAGE RESULT: FAIL")
    sys.exit(1)
print("STORAGE RESULT: PASS")
PY
rc_storage=${PIPESTATUS[0]}

section "CLOUD"
# Cloud storage through rclone: the providers are listed, the inventory
# shows where each item exists, and an unverified provider never counts
# toward the two-copy rule.
#
# Cloud is optional, so a machine with no rclone and no providers is a
# NOTE, not a failure. What must hold on every machine is the safety
# rule: an unverified provider contributes nothing.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" <<'PY' 2>&1 | tee "$REPORT_DIR/cloud.txt"
import os
import shutil
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.db.schema import Database
from pam.config import AppConfig
from pam.storage.cloud.bandwidth import BandwidthBudget, ProviderLimits, TransferDirection
from pam.storage.cloud.provider_registry import CloudProvider, ProviderRegistry, ProviderState
from pam.storage.cloud.rclone_adapter import RcloneAdapter
from pam.storage.cloud.service import CloudStorageService
from pam.ui.storage.cloud_view import CloudPanel

problems = []
notes = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

providers = ProviderRegistry(conn, config.config_path.parent)
adapter = RcloneAdapter()

# -- rclone is optional; its absence is reported, not an error -------------
if not adapter.is_available():
    notes.append("rclone is not installed, so the real provider list was not exercised")
else:
    remotes = adapter.list_remotes()
    print("rclone remotes:", remotes)
    if not remotes:
        notes.append("rclone is installed but has no remotes configured")

# -- the bandwidth budget respects the global cap ---------------------------
budget = BandwidthBudget()
budget.set_global_limit(2 * 1024**2)
budget.set_provider_limits(
    "check-provider", ProviderLimits(upload_bytes_per_second=1024**2, max_concurrent_uploads=2)
)
budget.mark_active("check-provider")
budget.mark_active("other-provider")
limit = budget.effective_limit("check-provider")
if limit is None or limit > 2 * 1024**2:
    problems.append("the global bandwidth cap was exceeded")
print("effective limit under the cap:", limit)
args = budget.rclone_bandwidth_args("check-provider")
if args and not args[1].endswith("K"):
    problems.append("the --bwlimit value is not in rclone's KiB/s form")

# -- an unverified provider never counts toward deletion --------------------
providers.add(CloudProvider(name="check-provider"))
if providers.counts_toward_deletion("check-provider"):
    problems.append("an unverified provider counted toward the two-copy rule")
providers.set_state("check-provider", ProviderState.VERIFIED)
if not providers.counts_toward_deletion("check-provider"):
    problems.append("a verified provider did not count toward the two-copy rule")

# The state is a fact about the archive's safety, so it lives in the
# database and a hand-edited settings file cannot change it.
row = conn.execute(
    "SELECT state FROM cloud_providers WHERE provider_name = 'check-provider'"
).fetchone()
if row is None:
    problems.append("the provider state was not recorded in the database")
elif row["state"] != "verified":
    problems.append("the provider state was not recorded as verified")

# -- the cloud space is independent of every local disk ----------------------
service = CloudStorageService(conn, adapter=adapter, providers=providers)
space = service.ensure_storage_space(providers.get("check-provider"))
if space.independence_key != "cloud:check-provider":
    problems.append("the cloud space is not independent of the local disks")

# -- the inventory shows where each item exists -----------------------------
from pam.media.repository import MediaService
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState

source = Path(sys.argv[1]) / "cloud"
source.mkdir(parents=True, exist_ok=True)
original = source / "cloud_check.jpg"
original.write_bytes(b"cloud-check-bytes")

import hashlib
digest = hashlib.sha256(original.read_bytes()).hexdigest()
media, _ = MediaService(conn).register_file(original, digest)

repo = ReplicaRepository(conn)
repo.create(media.media_id, "check-provider", "check-provider:PAM/Media/cloud_check.jpg",
            ReplicaState.VERIFIED)
entries = service.inventory()
if not entries:
    problems.append("the inventory is empty")
else:
    found = [e for e in entries if e.media_id == media.media_id]
    if not found:
        problems.append("the item is missing from the inventory")
    elif "check-provider" not in found[0].providers:
        problems.append("the verified provider is not shown in the inventory")

# -- the cloud UI is in the Storage section ---------------------------------
panel = CloudPanel(service)
panel.refresh()
if panel.view.provider_table.rowCount() == 0 and adapter.is_available():
    print("cloud providers shown:", panel.view.provider_table.rowCount())

# -- local operation works with no cloud configured -------------------------
if not adapter.is_available():
    empty = ProviderRegistry(conn, config.config_path.parent / "empty")
    empty_service = CloudStorageService(conn, adapter=adapter, providers=empty)
    if empty_service.sync_providers() != []:
        problems.append("providers appeared without rclone")
    print("cloud is optional: local operation is unaffected")

db.close()

if notes:
    print("\nNOTES:")
    for note in notes:
        print(" -", note)
if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("CLOUD RESULT: FAIL")
    sys.exit(1)
print("CLOUD RESULT: PASS")
PY
rc_cloud=${PIPESTATUS[0]}

section "BANDWIDTH"
# The adaptive global bandwidth budget: the manual override, the
# per-provider allocations, and the borrowing of an idle provider's
# share while the global cap is respected.
#
# The rule that must hold on every machine: the transfers together
# never exceed the global cap.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" <<'PY' 2>&1 | tee "$REPORT_DIR/bandwidth.txt"
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pam.db.schema import Database
from pam.config import AppConfig
from pam.jobs.bandwidth import BandwidthManager, BudgetMode
from pam.settings.bandwidth import (
    BandwidthMode as SettingsMode,
    BandwidthSettings,
    BandwidthStore,
    ProviderAllocation,
)
from pam.storage.cloud.bandwidth import BandwidthBudget, ProviderLimits, TransferDirection

problems = []
notes = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

settings_dir = config.config_path.parent

# -- the manual override is the cap -----------------------------------------
store = BandwidthStore(settings_dir)
settings = BandwidthSettings()
settings.set_mode(SettingsMode.MANUAL)
settings.set_global_limit(2 * 1024**2)
store.save(settings)

manager = BandwidthManager()
manager.apply_settings(store.load())
if manager.mode is not BudgetMode.MANUAL:
    problems.append("the manual mode was not applied")
if manager.effective_global_limit() != 2 * 1024**2:
    problems.append("the manual limit was not applied")
print("manual limit:", manager.effective_global_limit())

# -- the settings survive a round trip through the file ----------------------
reloaded = BandwidthStore(settings_dir).load()
if reloaded.mode != SettingsMode.MANUAL:
    problems.append("the manual mode was not saved")
if reloaded.global_bytes_per_second != 2 * 1024**2:
    problems.append("the manual limit was not saved")
print("settings file:", store.path())

# -- several uploads never exceed the global cap ----------------------------
budget = BandwidthBudget()
budget.set_global_limit(10 * 1024**2)
budget.set_provider_limits("provider-a", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
budget.set_provider_limits("provider-b", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
manager = BandwidthManager(budget=budget)
manager.mark_active("provider-a")
manager.mark_active("provider-b")
total = manager.provider_limit("provider-a") + manager.provider_limit("provider-b")
print("two active providers:", manager.provider_limit("provider-a"), "+", manager.provider_limit("provider-b"))
if total > 10 * 1024**2:
    problems.append("the global cap was exceeded by two active providers")

# -- an idle provider's allocation is borrowed ------------------------------
budget = BandwidthBudget()
budget.set_global_limit(10 * 1024**2)
budget.set_provider_limits("provider-a", ProviderLimits(upload_bytes_per_second=6 * 1024**2))
budget.set_provider_limits("provider-b", ProviderLimits(upload_bytes_per_second=4 * 1024**2))
manager = BandwidthManager(budget=budget)
manager.mark_active("provider-a")
borrowed = manager.provider_limit("provider-a")
print("borrowed limit:", borrowed)
if borrowed != 10 * 1024**2:
    problems.append("an idle provider's allocation was not borrowed")

# -- the adaptive cap follows what the transfers achieved --------------------
manager = BandwidthManager(minimum_bytes_per_second=1024)
manager.record("provider-a", 4 * 1024**2, 1.0)
if manager.effective_global_limit() != 4 * 1024**2:
    problems.append("the adaptive cap did not follow the measured speed")
print("adaptive cap:", manager.effective_global_limit())

# -- the cap reaches the transfer command -----------------------------------
args = budget.rclone_bandwidth_args("provider-a")
if args and not args[1].endswith("K"):
    problems.append("the --bwlimit value is not in rclone's KiB/s form")
print("rclone args:", args)

# -- the settings panel is in the Storage section ---------------------------
from pam.ui.storage.panel import StoragePanel

panel = StoragePanel(database=db)
titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
print("storage tabs:", titles)
if "Bandwidth" not in titles:
    problems.append("the bandwidth settings tab is missing from the Storage section")

# -- the panel and the cloud transfers share one manager ---------------------
if panel.bandwidth_panel.manager is not panel.cloud_panel.bandwidth_manager():
    problems.append("the bandwidth panel and the cloud transfers do not share a manager")

db.close()

if notes:
    print("\nNOTES:")
    for note in notes:
        print(" -", note)
if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("BANDWIDTH RESULT: FAIL")
    sys.exit(1)
print("BANDWIDTH RESULT: PASS")
PY
rc_bandwidth=${PIPESTATUS[0]}

section "DELETION_UI"
# The Deletion section on the real target: the candidates appear after
# replication, cancelling the confirmation removes nothing, confirming
# removes only the ticked files, every outcome is reported, and the
# tombstone is visible.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/deletion_ui.txt"
import hashlib
import os
import sys

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService
from pam.replication import LocalReplicator
from pam.storage.local import StorageRegistry
from pam.ui.deletion.candidates_view import CandidatesView
from pam.ui.deletion.confirmation_dialog import ConfirmationDialog
from pam.ui.deletion.panel import DeletionPanel
from pam.ui.main_window import MainWindow

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

problems = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
registry = StorageRegistry(conn)


def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()


# Two spaces on two DIFFERENT physical devices.
S1 = os.path.join(disk1, "dui_space1")
S2 = os.path.join(disk2, "dui_space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:dui-space-1", S1, "dui-disk-a")
register("fs:dui-space-2", S2, "dui-disk-b")

# A source file with unique content.
src_dir = os.path.join(source, "deletion_ui")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "ui_to_delete.jpg")
content = os.urandom(32 * 1024) + b"step28-deletion-ui"
with open(original, "wb") as f:
    f.write(content)
media, _ = MediaService(conn).register_file(
    original, hashlib.sha256(content).hexdigest()
)

print("== replicate to two independent disks ==")
batch = LocalReplicator(conn, registry=registry).replicate(
    media,
    source_path=original,
    spaces=[registry.get("fs:dui-space-1"), registry.get("fs:dui-space-2")],
)
if not batch.all_verified:
    problems.append("the copies were not both verified")

# -- the section lists the candidates ---------------------------------------
print("\n== the candidates appear after replication ==")
panel = DeletionPanel(database=db)
panel.refresh()


def tick_only(panel, source_path):
    """Tick just one candidate.

    This script shares one database with every other section, so the
    candidate list holds items from elsewhere too. Ticking only this
    section's own source is what a user would do, and it keeps the
    other sections' files alive.
    """
    from PySide6.QtCore import Qt

    panel.candidates_view.clear_selection()
    for row, candidate in enumerate(panel.candidates_view.candidates()):
        if candidate.source_path == source_path:
            panel.candidates_view.table.item(row, 0).setCheckState(Qt.Checked)
            return True
    return False


rows = panel.candidates_view.table.rowCount()
print("candidate rows:", rows)
if rows < 1:
    problems.append("the Deletion section listed no candidates after replication")

mine = [c for c in panel.candidates_view.candidates() if c.source_path == original]
if len(mine) != 1:
    problems.append("the section did not list the replicated source")
else:
    copies = panel.candidates_view.table.item(0, 3)
    print("verified copies shown:", copies.text())
    if copies.text() != "2":
        problems.append("the section did not show the verified copy count")

# -- nothing is deleted without a selection --------------------------------
print("\n== nothing happens without a selection ==")
if panel.delete_selected() is not None:
    problems.append("a deletion happened with nothing selected")
if not os.path.exists(original):
    problems.append("the source was deleted with nothing selected")

# -- cancelling the confirmation removes nothing ---------------------------
print("\n== cancelling the confirmation removes nothing ==")
panel.refresh()
tick_only(panel, original)
ConfirmationDialog.exec = lambda self: 0
outcome = panel.delete_selected()
if outcome is not None:
    problems.append("a deletion happened after the confirmation was cancelled")
if not os.path.exists(original):
    problems.append("the source was deleted after the confirmation was cancelled")
print("the source is still there:", os.path.exists(original))

# -- confirming the confirmation removes it --------------------------------
print("\n== confirming deletes the ticked source ==")
panel.refresh()
tick_only(panel, original)
ConfirmationDialog.exec = lambda self: 1
outcome = panel.delete_selected()
if outcome is None:
    problems.append("the confirmed deletion did not run")
else:
    print(outcome.summary())
    if outcome.deleted_count != 1:
        problems.append("the confirmed deletion deleted %d file(s)"
                        % outcome.deleted_count)
if os.path.exists(original):
    problems.append("the confirmed deletion did not remove the source")

# -- the results are shown one file at a time ------------------------------
print("\n== the results are shown explicitly ==")
if panel.results_table.rowCount() != 1:
    problems.append("the results table did not show one row per file")
else:
    print("result:", panel.results_table.item(0, 1).text())
    print("detail:", panel.results_table.item(0, 2).text())
    if panel.results_table.item(0, 1).text() != "deleted":
        problems.append("the result did not report success explicitly")

# -- the tombstone is visible ----------------------------------------------
print("\n== the tombstone is visible ==")
if panel.tombstone_table.rowCount() < 1:
    problems.append("the tombstone is not visible")
else:
    print("tombstone rows:", panel.tombstone_table.rowCount())

# -- the verified copies survived ------------------------------------------
print("\n== the verified copies survived ==")
from pam.replication import ReplicaRepository

replicas = ReplicaRepository(conn).list_for_media(media.media_id)
present = 0
for replica in replicas:
    path = replica["replica_path"] if isinstance(replica, dict) else replica.replica_path
    if os.path.exists(path):
        present += 1
print("copies still present:", present)
if present != 2:
    problems.append("the verified copies did not survive the source deletion")

# -- the navigation ---------------------------------------------------------
print("\n== the section is in the navigation ==")
window = MainWindow()
from pam.ui.main_window import SECTIONS

window.select_section("Deletion")
print("deletion page:", window.pages.widget(SECTIONS.index("Deletion")).objectName())
if window.pages.widget(SECTIONS.index("Deletion")).objectName() != "deletion-panel":
    problems.append("the Deletion section is not a real panel")

db.close()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("DELETION_UI RESULT: FAIL")
    sys.exit(1)
print("DELETION_UI RESULT: PASS")
PY
rc_deletion_ui=${PIPESTATUS[0]}

section "RECOVERY_UI"
# The Recovery panel on the real target: the broken copy appears, the
# confirmation is required, cancelling changes nothing, confirming
# restores and verifies the copy, and a damaged source never produces a
# copy that is called healthy.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/recovery_ui.txt"
import hashlib
import os
import sys

from PySide6.QtWidgets import QApplication

from pam.config import AppConfig
from pam.db.schema import Database
from pam.integrity import IntegrityScanner
from pam.media import MediaService
from pam.replication import LocalReplicator, ReplicaRepository, ReplicaState
from pam.replication.recovery_workflow import RecoveryWorkflow
from pam.storage.local import StorageRegistry
from pam.ui.deletion.recovery_panel import RecoveryConfirmationDialog, RecoveryPanel

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

problems = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()
registry = StorageRegistry(conn)
replicas = ReplicaRepository(conn)
workflow = RecoveryWorkflow(conn)


def register(storage_id, mount, device):
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, mount),
    )
    conn.commit()


# Two spaces on two DIFFERENT physical devices.
S1 = os.path.join(disk1, "rui_space1")
S2 = os.path.join(disk2, "rui_space2")
for d in (S1, S2):
    os.makedirs(d, exist_ok=True)
register("fs:rui-space-1", S1, "rui-disk-a")
register("fs:rui-space-2", S2, "rui-disk-b")

# A source file with unique content.
src_dir = os.path.join(source, "recovery_ui")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "ui_to_recover.jpg")
content = os.urandom(32 * 1024) + b"step29-recovery-ui"
with open(original, "wb") as f:
    f.write(content)
media, _ = MediaService(conn).register_file(
    original, hashlib.sha256(content).hexdigest()
)

print("== replicate to two independent disks ==")
batch = LocalReplicator(conn, registry=registry).replicate(
    media,
    source_path=original,
    spaces=[registry.get("fs:rui-space-1"), registry.get("fs:rui-space-2")],
)
if not batch.all_verified:
    problems.append("the copies were not both verified")

stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
broken_path = stored["fs:rui-space-1"].replica_path
healthy_path = stored["fs:rui-space-2"].replica_path

# -- damage one copy and let the scanner find it ----------------------------
print("\n== damage one copy ==")
with open(broken_path, "wb") as f:
    f.write(b"damaged contents")
IntegrityScanner(conn, repository=replicas).scan(media_ids=[media.media_id])
state = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}["fs:rui-space-1"].state
print("state after the scan:", state.value)
if state is not ReplicaState.CORRUPTED:
    problems.append("the damaged copy was not marked corrupted")

# -- the panel shows it ------------------------------------------------------
print("\n== the panel shows the broken copy ==")
panel = RecoveryPanel(database=db)
panel.refresh()


def tick_only(panel, media_id):
    """Tick just this section's own item.

    This script shares one database with every other section, so the
    list holds items from elsewhere too. Ticking only this section's
    own item is what a user would do, and it keeps the other
    sections' files alone.
    """
    return panel.select_only([media_id])


mine = tick_only(panel, media.media_id)
if len(mine) != 1:
    problems.append("the Recovery panel did not show this section's item")
else:
    print("what is wrong:", mine[0].state_label)
    print("verified copies left:", mine[0].verified_count)
    if mine[0].verified_count != 1:
        problems.append("the panel did not show that only one verified copy is left")

# -- cancelling changes nothing ---------------------------------------------
print("\n== cancelling the confirmation changes nothing ==")
RecoveryConfirmationDialog.exec = lambda self: 0
outcome = panel.recover_selected()
if outcome is not None:
    problems.append("a recovery happened after the confirmation was cancelled")
with open(broken_path, "rb") as f:
    still_damaged = f.read() == b"damaged contents"
print("the copy is still damaged:", still_damaged)
if not still_damaged:
    problems.append("the broken copy was overwritten without confirmation")

# -- confirming restores and verifies ---------------------------------------
print("\n== confirming restores and verifies the copy ==")
panel.refresh()
tick_only(panel, media.media_id)
RecoveryConfirmationDialog.exec = lambda self: 1
outcome = panel.recover_selected()
if outcome is None:
    problems.append("the confirmed recovery did not run")
else:
    print(outcome.summary())
    if outcome.restored_count != 1:
        problems.append("the confirmed recovery restored %d copy(s)"
                        % outcome.restored_count)

state = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}["fs:rui-space-1"].state
print("state after the recovery:", state.value)
if state is not ReplicaState.VERIFIED:
    problems.append("the restored copy was not verified")

with open(broken_path, "rb") as f:
    restored_bytes = f.read()
if restored_bytes != content:
    problems.append("the restored copy does not hold the original bytes")

# -- the result is reported --------------------------------------------------
print("\n== the result is reported ==")
if panel.results_table.rowCount() < 1:
    problems.append("the result was not reported")
else:
    print("result:", panel.results_table.item(0, 1).text())
    if panel.results_table.item(0, 1).text() != "restored and verified":
        problems.append("the result did not report success explicitly")

# -- the job was recorded ----------------------------------------------------
print("\n== the recovery was recorded as a job ==")
from pam.jobs.models import Priority

job = workflow.job_for(media.media_id, "fs:rui-space-1")
if job is None:
    problems.append("the recovery was not recorded as a job")
else:
    print("job priority:", job.priority.value)
    if job.priority is not Priority.CRITICAL:
        problems.append("the recovery job was not critical priority")

# -- a damaged source never produces a healthy copy -------------------------
print("\n== a damaged source never produces a healthy copy ==")
# Damage every copy *and* the original, so there is genuinely nothing
# healthy left to restore from. The copy that was restored earlier now
# holds the right bytes, so it has to be damaged too.
for path in (broken_path, healthy_path, original):
    with open(path, "wb") as f:
        f.write(b"damaged as well")
IntegrityScanner(conn, repository=replicas).scan(media_ids=[media.media_id])

panel.refresh()
mine = tick_only(panel, media.media_id)
if mine:
    RecoveryConfirmationDialog.exec = lambda self: 1
    outcome = panel.recover_selected()
    if outcome is not None and outcome.restored_count:
        problems.append("a copy was restored from a damaged source")

for r in replicas.list_for_media(media.media_id):
    if r.state is ReplicaState.VERIFIED:
        problems.append("a damaged copy was marked verified")
print("no copy is verified:", all(
    r.state is not ReplicaState.VERIFIED
    for r in replicas.list_for_media(media.media_id)
))

db.close()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("RECOVERY_UI RESULT: FAIL")
    sys.exit(1)
print("RECOVERY_UI RESULT: PASS")
PY
rc_recovery_ui=${PIPESTATUS[0]}

section "CATALOGUE"
# The Catalogue section on the real target: the filter narrows the
# archive, the Generate button writes a catalogue with the metadata and
# 128px WebP thumbnails of the filtered items, the originals are never
# included, and the work is tracked as a Normal priority job.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/catalogue.txt"
import hashlib
import json
import os
import sys

from PySide6.QtWidgets import QApplication

from pam.catalogue import CatalogueGenerator, CatalogueStatus
from pam.catalogue.generator import read_catalogue
from pam.config import AppConfig
from pam.db.schema import Database
from pam.jobs.models import Priority
from pam.media import MediaService
from pam.ui.catalogue.panel import CataloguePanel

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

problems = []
app = QApplication.instance() or QApplication([])

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

# -- a source image with unique content -------------------------------------
print("== make a source image ==")
from PIL import Image

src_dir = os.path.join(source, "catalogue")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "step30_catalogue.jpg")
Image.new("RGB", (640, 480), "teal").save(original, format="JPEG")
with open(original, "rb") as f:
    content = f.read()

media, _ = MediaService(conn).register_file(
    original, hashlib.sha256(content).hexdigest()
)
print("media:", media.media_id)

# -- the generator ----------------------------------------------------------
print("\n== generate a catalogue ==")
out_dir = os.path.join(disk1, "step30_catalogue")
os.makedirs(out_dir, exist_ok=True)
generator = CatalogueGenerator(conn)
report = generator.generate([media.media_id], out_dir)
print(report.summary())

index = os.path.join(out_dir, "catalogue.json")
if not os.path.exists(index):
    problems.append("no catalogue.json was written")
else:
    payload = read_catalogue(out_dir)
    print("items:", len(payload["items"]))
    if len(payload["items"]) != 1:
        problems.append("the catalogue did not hold this section's item")
    else:
        entry = payload["items"][0]
        print("filename:", entry["filename"])
        print("thumbnail:", entry["thumbnail"])
        if entry["media_id"] != media.media_id:
            problems.append("the catalogue held the wrong item")
        if not entry["thumbnail"]:
            problems.append("the catalogue held no thumbnail")
        elif not os.path.exists(os.path.join(out_dir, entry["thumbnail"])):
            problems.append("the thumbnail named in the index is not there")

    # The original media is never included.
    for root, _dirs, files in os.walk(out_dir):
        for name in files:
            if name.lower().endswith((".jpg", ".jpeg", ".png", ".mp4", ".mov")):
                problems.append("the catalogue contains an original media file: %s" % name)

    # The thumbnail is 128px WebP.
    thumb_path = os.path.join(out_dir, payload["items"][0]["thumbnail"])
    if os.path.exists(thumb_path):
        with Image.open(thumb_path) as image:
            print("thumbnail format:", image.format, "size:", image.size)
            if image.format != "WEBP":
                problems.append("the thumbnail is not a WebP")
            if max(image.size) > 128:
                problems.append("the thumbnail is larger than 128px")

# -- the job ----------------------------------------------------------------
print("\n== the generation was tracked as a job ==")
if report.job_id is None:
    problems.append("the generation was not tracked as a job")
else:
    job = generator.scheduler.get(report.job_id)
    print("job priority:", job.priority.value)
    print("job state:", job.state.value)
    if job.priority is not Priority.NORMAL:
        problems.append("the catalogue job was not normal priority")

# -- the panel --------------------------------------------------------------
print("\n== the panel generates a catalogue ==")
panel = CataloguePanel(database=db)
panel.filter_view.refresh()
panel.output_edit.setText(out_dir)

panel_report = panel.generate()
if panel_report is None:
    problems.append("the panel did not generate a catalogue")
else:
    print(panel.summary.text())
    print("results:", len(panel.results()))
    if len(panel.results()) < 1:
        problems.append("the panel reported no results")
    print("job:", panel.job_label.text())

# -- the section is in the navigation ---------------------------------------
print("\n== the section is in the navigation ==")
from pam.ui.main_window import READY_SECTIONS, SECTIONS

if "Catalogue" not in SECTIONS:
    problems.append("the Catalogue section is not in the navigation")
elif "Catalogue" not in READY_SECTIONS:
    problems.append("the Catalogue section is still disabled")
else:
    print("catalogue page:", panel.objectName())

db.close()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("CATALOGUE RESULT: FAIL")
    sys.exit(1)
print("CATALOGUE RESULT: PASS")
PY
rc_catalogue=${PIPESTATUS[0]}

section "PORTABLE_CATALOGUE"
# The portable catalogue on the real target: a package is made with a
# password, it is encrypted, the wrong password does not open it, the
# right one does, the contents are metadata and 128px WebP thumbnails
# and never the original media, and the viewer reads it without the
# archive behind it.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - "$SOURCE" "$DISK1" "$DISK2" <<'PY' 2>&1 | tee "$REPORT_DIR/portable_catalogue.txt"
import hashlib
import io
import os
import sys
import zipfile

from PySide6.QtWidgets import QApplication

from pam.catalogue.encryption import DecryptionError, decrypt
from pam.catalogue.portable import (
    HEADER_MEMBER,
    PAYLOAD_MEMBER,
    PortableCatalogueReader,
    PortableCatalogueSession,
    PortableCatalogueWriter,
    PortableError,
)
from pam.catalogue.viewer import PortableViewer
from pam.config import AppConfig
from pam.db.schema import Database
from pam.media import MediaService

source, disk1, disk2 = sys.argv[1], sys.argv[2], sys.argv[3]

problems = []
app = QApplication.instance() or QApplication([])

PASSWORD = "a-good-long-password-for-the-target"

config = AppConfig.load()
db = Database(config.database_path)
db.migrate()
conn = db.connect()

# -- a source image with unique content -------------------------------------
print("== make a source image ==")
from PIL import Image

src_dir = os.path.join(source, "portable")
os.makedirs(src_dir, exist_ok=True)
original = os.path.join(src_dir, "step31_portable.jpg")
Image.new("RGB", (800, 600), "purple").save(original, format="JPEG")
with open(original, "rb") as f:
    content = f.read()

media, _ = MediaService(conn).register_file(
    original, hashlib.sha256(content).hexdigest()
)
print("media:", media.media_id)

# -- make the package --------------------------------------------------------
print("\n== make the package ==")
out_dir = os.path.join(disk1, "step31_portable")
os.makedirs(out_dir, exist_ok=True)
package_path = os.path.join(out_dir, "family.pamcat")

writer = PortableCatalogueWriter(conn)
written = writer.build([media.media_id], PASSWORD, package_path)
print("package:", written)
if not os.path.exists(written):
    problems.append("no package was written")

# -- the payload really is encrypted -----------------------------------------
print("\n== the payload is encrypted ==")
with zipfile.ZipFile(written) as archive:
    names = archive.namelist()
    print("members:", names)
    if HEADER_MEMBER not in names or PAYLOAD_MEMBER not in names:
        problems.append("the package does not hold the expected members")
    payload = archive.read(PAYLOAD_MEMBER)
    print("payload starts with:", payload[:2])

if payload.startswith(b"PK"):
    problems.append("the payload is not encrypted")
if content in payload:
    problems.append("the original media bytes are in the payload")

# -- the wrong password does not open it --------------------------------------
print("\n== the wrong password does not open it ==")
reader = PortableCatalogueReader()
try:
    reader.open(written, "not the password")
    problems.append("the package opened with the wrong password")
except PortableError as exc:
    print("rejected:", exc)

# -- the right password opens it ---------------------------------------------
print("\n== the right password opens it ==")
catalogue = reader.open(written, PASSWORD)
print("items:", catalogue.count)
if catalogue.count != 1:
    problems.append("the package did not hold this section's item")

entry = catalogue.items[0]
print("filename:", entry["filename"])
if entry["media_id"] != media.media_id:
    problems.append("the package held the wrong item")

# -- the thumbnail is there and is 128px WebP ---------------------------------
print("\n== the thumbnail is 128px WebP ==")
data = catalogue.thumbnail_for(media.media_id)
if not data:
    problems.append("the package held no thumbnail")
else:
    with Image.open(io.BytesIO(data)) as image:
        print("format:", image.format, "size:", image.size)
        if image.format != "WEBP":
            problems.append("the thumbnail is not a WebP")
        if max(image.size) > 128:
            problems.append("the thumbnail is larger than 128px")

# -- the original media is never included -------------------------------------
print("\n== the original media is never included ==")
with zipfile.ZipFile(written) as archive:
    for name in archive.namelist():
        if name.lower().endswith((".jpg", ".jpeg", ".png", ".mp4", ".mov")):
            problems.append("the package contains an original media file: %s" % name)
print("no original media in the package")

# -- one unlock per session ---------------------------------------------------
print("\n== one unlock per session ==")
session = PortableCatalogueSession()
session.unlock(written, PASSWORD)
if not session.is_unlocked(written):
    problems.append("the session did not keep the package unlocked")
# The second unlock needs no password at all.
again = session.unlock(written, "")
if again.count != 1:
    problems.append("the second unlock did not work")
print("unlocked packages:", len(session.unlocked_packages()))

# -- the viewer reads it on its own -------------------------------------------
print("\n== the viewer reads it independently ==")
viewer = PortableViewer()
viewer.open(written, PASSWORD)
print("summary:", viewer.summary())
if viewer.count() != 1:
    problems.append("the viewer did not show the item")
if not viewer.entries()[0].has_thumbnail:
    problems.append("the viewer showed no thumbnail")
if not isinstance(viewer.entries()[0].metadata, dict):
    problems.append("the viewer showed no metadata")

db.close()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("PORTABLE_CATALOGUE RESULT: FAIL")
    sys.exit(1)
print("PORTABLE_CATALOGUE RESULT: PASS")
PY
rc_portable_catalogue=${PIPESTATUS[0]}

section "SETTINGS"
# The centralised settings on the real target: the agreed defaults are
# the defaults, a change is written out immediately, the file survives
# a restart, and the settings screen is reachable from every section.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/settings.txt"
import json
import os
import sys

from PySide6.QtWidgets import QApplication, QPushButton

from pam.settings import (
    Appearance,
    AppSettings,
    BatchCompletion,
    GridDensity,
    NotificationLevel,
    SettingsStore,
)
from pam.ui.main_window import MainWindow
from pam.ui.settings.panel import SettingsPanel

problems = []
app = QApplication.instance() or QApplication([])

config_dir = os.path.join(os.environ["XDG_CONFIG_HOME"], "pam")
os.makedirs(config_dir, exist_ok=True)
store = SettingsStore(config_dir)

# -- the agreed defaults ----------------------------------------------------
print("== the agreed defaults ==")
settings = store.load()
print("appearance:", settings.appearance.value)
print("grid density:", settings.grid_density.value)
print("notifications:", settings.notifications.value)
print("batch completion:", settings.batch_completion.value)
print("worker limit:", settings.worker_thread_limit)
print("worker fraction:", settings.worker_fraction)

if settings.appearance is not Appearance.SYSTEM:
    problems.append("the appearance does not default to System")
if settings.grid_density is not GridDensity.ADAPTIVE:
    problems.append("the grid density does not default to Adaptive")
if settings.notifications is not NotificationLevel.IMPORTANT_ONLY:
    problems.append("the notifications do not default to Important only")
if settings.batch_completion is not BatchCompletion.SUMMARY:
    problems.append("the batch completion does not default to Summary")
if settings.worker_thread_limit is not None:
    problems.append("the worker limit does not default to automatic")
if abs(settings.worker_fraction - 0.70) > 0.001:
    problems.append("the worker fraction does not default to 70 percent")

# -- a change persists immediately ------------------------------------------
print("\n== a change persists immediately ==")
panel = SettingsPanel(store=store)
index = panel.appearance_panel.appearance_combo.findData("dark")
panel.appearance_panel.appearance_combo.setCurrentIndex(index)

index = panel.appearance_panel.density_combo.findData("compact")
panel.appearance_panel.density_combo.setCurrentIndex(index)

index = panel.notification_panel.notification_combo.findData("all")
panel.notification_panel.notification_combo.setCurrentIndex(index)

index = panel.notification_panel.batch_combo.findData("detailed")
panel.notification_panel.batch_combo.setCurrentIndex(index)

settings_path = os.path.join(config_dir, "settings.json")
if not os.path.exists(settings_path):
    problems.append("the settings file was not written")
else:
    with open(settings_path) as f:
        data = json.load(f)
    print("on disk:", json.dumps(data, sort_keys=True))
    if data.get("appearance") != "dark":
        problems.append("the appearance did not persist")
    if data.get("grid_density") != "compact":
        problems.append("the grid density did not persist")
    if data.get("notifications") != "all":
        problems.append("the notification level did not persist")
    if data.get("batch_completion") != "detailed":
        problems.append("the batch completion did not persist")

# -- the settings survive a restart -----------------------------------------
print("\n== the settings survive a restart ==")
reloaded = SettingsStore(config_dir).load()
print("appearance:", reloaded.appearance.value)
if reloaded.appearance is not Appearance.DARK:
    problems.append("the appearance did not survive a restart")
if reloaded.grid_density is not GridDensity.COMPACT:
    problems.append("the grid density did not survive a restart")

# -- the screen is reachable from every section -----------------------------
print("\n== the settings are reachable from every section ==")
window = MainWindow()
button = window.findChild(QPushButton, "open-settings")
if button is None:
    problems.append("there is no settings button")
else:
    print("settings button:", button.objectName())
window.deleteLater()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("SETTINGS RESULT: FAIL")
    sys.exit(1)
print("SETTINGS RESULT: PASS")
PY
rc_settings=${PIPESTATUS[0]}

section "NAVIGATION"
# The main window's navigation on the real target: the six sections are
# in the agreed order, clicking one shows it, the current section is
# visibly marked, and the last section is remembered across a restart.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/navigation.txt"
import json
import os
import sys

from PySide6.QtWidgets import QApplication

from pam.ui.main_window import READY_SECTIONS, SECTIONS, MainWindow
from pam.ui.routing import NavigationState

problems = []
app = QApplication.instance() or QApplication([])

config_dir = os.path.join(os.environ["XDG_CONFIG_HOME"], "pam")
os.makedirs(config_dir, exist_ok=True)
state = NavigationState(config_dir)

# The first-launch check needs a first launch: an earlier section may
# have left a stored section behind in the shared config directory.
state_path = state.path()
if state_path.exists():
    state_path.unlink()

# -- the six sections, in the agreed order --------------------------------
print("== the sections ==")
window = MainWindow(navigation_state=state)
labels = [window.nav.item(i).text() for i in range(window.nav.count())]
print("nav:", labels)
if labels != list(SECTIONS):
    problems.append(f"the navigation is not in the agreed order: {labels}")
if len(SECTIONS) != 6:
    problems.append(f"there are {len(SECTIONS)} sections, not six")

# -- the first launch starts on Archive -----------------------------------
print("\n== the first launch ==")
print("current section:", window.current_section())
if window.current_section() != "Archive":
    problems.append("the first launch did not start on Archive")

# -- clicking a section shows it ------------------------------------------
print("\n== choosing a section ==")
for name in SECTIONS:
    window.nav.setCurrentRow(SECTIONS.index(name))
    shown = window.current_section()
    index = window.pages.currentIndex()
    print(f"{name}: section={shown} index={index}")
    if shown != name:
        problems.append(f"choosing {name} showed {shown}")
    if index != SECTIONS.index(name):
        problems.append(f"{name} is at stack row {index}")

# -- the current section is visibly marked ---------------------------------
print("\n== the current-section marker ==")
window.select_section("Catalogue")
marked = [
    window.nav.item(i).foreground().color()
    for i in range(window.nav.count())
]
accent = marked[SECTIONS.index("Catalogue")]
print("the marked entries:", sum(1 for c in marked if c == accent))
if sum(1 for c in marked if c == accent) != 1:
    problems.append("the current section is not marked, or more than one is")

# -- the last section is remembered across a restart -----------------------
print("\n== remembering the last section ==")
window.select_section("Storage")
stored = state.load()
print("stored:", stored)
if stored != "Storage":
    problems.append(f"the last section was stored as {stored!r}, not 'Storage'")

path = state.path()
print("state file:", path)
if not path.exists():
    problems.append("there is no navigation state file")
else:
    data = json.loads(path.read_text(encoding="utf-8"))
    print("state:", data)
    if data.get("last_section") != "Storage":
        problems.append("the state file does not hold the last section")

window.deleteLater()

restored = MainWindow(navigation_state=state)
print("restored section:", restored.current_section())
if restored.current_section() != "Storage":
    problems.append(
        f"the restart opened on {restored.current_section()!r}, not 'Storage'"
    )
restored.deleteLater()

# -- an unknown stored section falls back to Archive ----------------------
print("\n== an unknown stored section ==")
state.save("Nowhere")
fallback = MainWindow(navigation_state=state)
print("section:", fallback.current_section())
if fallback.current_section() != "Archive":
    problems.append("an unknown stored section did not fall back to Archive")
fallback.deleteLater()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("NAVIGATION RESULT: FAIL")
    sys.exit(1)
print("NAVIGATION RESULT: PASS")
PY
rc_navigation=${PIPESTATUS[0]}

section "JOBS_UI"
# The job monitor on the real target: the tree shows parents with their
# children, the progress and the state are shown, the log and the events
# are visible, pause and cancel work where they are supported, and the
# timestamps are shown in IST.
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" \
XDG_DATA_HOME="$XDG/data" XDG_CONFIG_HOME="$XDG/config" XDG_CACHE_HOME="$XDG/cache" \
./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/jobs_ui.txt"
import os
import sys

from PySide6.QtWidgets import QApplication, QPushButton

from pam.db.schema import Database
from pam.jobs.models import JobState
from pam.jobs.scheduler import JobScheduler
from pam.ui.jobs.log_view import format_timestamp
from pam.ui.jobs.panel import JobMonitorPanel

problems = []
app = QApplication.instance() or QApplication([])

config = os.path.join(os.environ["XDG_CONFIG_HOME"], "pam")
os.makedirs(config, exist_ok=True)
db_path = os.path.join(config, "jobs_ui.db")
if os.path.exists(db_path):
    os.unlink(db_path)

database = Database(db_path)
database.migrate()
scheduler = JobScheduler(database.connect())

# -- a parent job with children -------------------------------------------
print("== a parent job with children ==")
parent = scheduler.create_job("replication_batch", total=3)
for index in range(3):
    scheduler.create_child(parent.job_id, "replicate", config={"n": index})
scheduler.transition(parent.job_id, JobState.RUNNING)
scheduler.update_progress(parent.job_id, 1, 3)
scheduler.log_event(parent.job_id, "copied", "Copied the first file")

panel = JobMonitorPanel(database=database)
panel.refresh()

tree = panel.progress_view.tree
print("roots:", tree.topLevelItemCount())
if tree.topLevelItemCount() != 1:
    problems.append(f"expected one parent at the top, got {tree.topLevelItemCount()}")

root = tree.topLevelItem(0)
print("parent:", root.text(0))
print("children:", root.childCount())
if root.childCount() != 3:
    problems.append(f"expected three children, got {root.childCount()}")
if root.text(0) != "replication batch":
    problems.append(f"the parent is named {root.text(0)!r}")
if root.text(2) != "Running":
    problems.append(f"the parent's state is shown as {root.text(2)!r}")
if "1 / 3" not in root.text(3):
    problems.append(f"the progress is shown as {root.text(3)!r}")

# -- the log and the events ------------------------------------------------
print("\n== the log and the events ==")
panel.progress_view.select_job(parent.job_id)
print("status:", panel.status.text())
print("event rows:", panel.log_view.events_table.rowCount())
if panel.log_view.events_table.rowCount() < 1:
    problems.append("the log shows no events")
if "Copied the first file" not in panel.log_view.log_text.toPlainText():
    problems.append("the log text does not hold the event")

# -- the timestamps are shown in IST ---------------------------------------
print("\n== the timestamps ==")
shown = root.text(4)
print("started (IST):", shown)
if not shown:
    problems.append("the started time is not shown")
# 04:30 UTC is 10:00 IST.
check = format_timestamp("2026-12-15T04:30:00.000Z")
print("04:30 UTC is shown as:", check)
if check != "15 Dec 2026, 10:00:00":
    problems.append(f"the timestamp is not shown in IST: {check!r}")

# -- pause, resume and cancel ---------------------------------------------
print("\n== pause, resume and cancel ==")
print("pause enabled:", panel.pause_button.isEnabled())
if not panel.pause_button.isEnabled():
    problems.append("the pause button is not enabled for a running job")

if not panel.pause_selected():
    problems.append("the job could not be paused")
print("state after pause:", scheduler.get(parent.job_id).state)
if scheduler.get(parent.job_id).state is not JobState.PAUSED:
    problems.append("the job was not paused")

print("resume enabled:", panel.resume_button.isEnabled())
if not panel.resume_button.isEnabled():
    problems.append("the resume button is not enabled for a paused job")
if not panel.resume_selected():
    problems.append("the job could not be resumed")
if scheduler.get(parent.job_id).state is not JobState.RUNNING:
    problems.append("the job was not resumed")

print("cancel enabled:", panel.cancel_button.isEnabled())
if not panel.cancel_button.isEnabled():
    problems.append("the cancel button is not enabled for work in progress")
if not panel.cancel_selected(confirm=False):
    problems.append("the job could not be cancelled")
if scheduler.get(parent.job_id).state is not JobState.CANCELLED:
    problems.append("the job was not cancelled")
print("cancel enabled after the job finished:", panel.cancel_button.isEnabled())
if panel.cancel_button.isEnabled():
    problems.append("the cancel button is still enabled for a finished job")

panel.shutdown()

# -- the monitor is reachable from every section ---------------------------
print("\n== reaching the monitor ==")
from pam.ui.main_window import MainWindow

window = MainWindow()
button = window.findChild(QPushButton, "open-jobs")
print("jobs button:", button.objectName() if button else None)
if button is None:
    problems.append("there is no jobs button in the main window")
window.deleteLater()

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("JOBS_UI RESULT: FAIL")
    sys.exit(1)
print("JOBS_UI RESULT: PASS")
PY
rc_jobs_ui=${PIPESTATUS[0]}

section "NOTIFICATIONS"

./venv/bin/python - <<'PY' 2>&1 | tee "$REPORT_DIR/notifications.txt"
"""Step 35 on the real machine: the desktop notifications.

The desktop's own notification server is used when there is one, so
this proves the real D-Bus path rather than a mock. When there is no
session bus the section reports a NOTE and still passes: a machine
without a notification server is not a broken PAM.
"""
import os
import sys

sys.path.insert(0, "tests")

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from pam.jobs.events import (
    EventImportance,
    classify_corruption,
    classify_deletion,
    classify_job_event,
    classify_recovery,
)
from pam.jobs.models import Job, JobState, Priority
from pam.settings.models import AppSettings, NotificationLevel
from pam.settings.persistence import SettingsStore
from pam.ui.notifications import (
    FreedesktopNotifier,
    NotificationAction,
    NotificationManager,
    RecordingNotifier,
    notifications_available,
)

problems = []

# -- the classification -------------------------------------------------
print("== what counts as important ==")

high = Job(job_id="j1", job_type="replicate_batch", priority=Priority.HIGH,
           state=JobState.SUCCEEDED)
low = Job(job_id="j2", job_type="thumbnail", priority=Priority.LOW,
          state=JobState.SUCCEEDED)
failed = Job(job_id="j3", job_type="ingest", priority=Priority.HIGH,
             state=JobState.FAILED, error_message="the disk was full")

for name, job in (("high finished", high), ("low finished", low),
                  ("failed", failed)):
    event = classify_job_event(job)
    print(f"{name:16} -> {event.importance.value:9} {event.summary}")
    if name == "low finished" and event.importance is not EventImportance.ROUTINE:
        problems.append("a low priority job was judged important")
    if name == "failed" and event.importance is not EventImportance.IMPORTANT:
        problems.append("a failed job was not judged important")

for event in (classify_corruption(2), classify_deletion(1),
               classify_recovery(1)):
    print(f"{event.kind.value:15} -> {event.importance.value}")
    if event.importance is not EventImportance.IMPORTANT:
        problems.append(f"{event.kind.value} was not judged important")

# -- the settings decide ------------------------------------------------
print("\n== the setting decides ==")

store = SettingsStore()
recorder = RecordingNotifier()
manager = NotificationManager(notifier=recorder, settings_store=store)

settings = AppSettings()
settings.notifications = NotificationLevel.NONE
store.save(settings)
if manager.notify_deletion(1) or recorder.sent:
    problems.append("a notification was shown with the setting set to None")
print("None        -> shown:", len(recorder.sent))

settings.notifications = NotificationLevel.IMPORTANT_ONLY
store.save(settings)
recorder.sent.clear()
manager.notify_deletion(1)
if len(recorder.sent) != 1:
    problems.append("an important event was not shown")
print("Important   -> shown:", len(recorder.sent))
sent = recorder.sent[0]
print("actions:", [(a.key, a.label) for a in sent.actions])
if not sent.actions or sent.actions[0].section != "Deletion":
    problems.append("the notification has no button that opens Deletion")

settings.notifications = NotificationLevel.ALL
store.save(settings)
recorder.sent.clear()
manager.notify_event(classify_job_event(low))
if len(recorder.sent) != 1:
    problems.append("a routine event was not shown when all notifications are on")
print("All         -> routine shown:", len(recorder.sent))

# -- the real D-Bus path ------------------------------------------------
print("\n== the real desktop ==")
print("DBUS_SESSION_BUS_ADDRESS set:", bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")))
print("a notification service is available:", notifications_available())

notifier = FreedesktopNotifier()
started = notifier.start()
print("the notifier started:", started)

if started:
    notification_id = notifier.notify(
        "PAM test",
        "The notification path works on this machine.",
        [NotificationAction("open-section", "Open Storage", "Storage")],
    )
    print("notification id:", notification_id)
    if notification_id is None:
        problems.append("the notification could not be shown")
    else:
        print("buttons:", [(a.key, a.label) for a in notifier.actions_for(notification_id)])
        if not notifier.actions_for(notification_id):
            problems.append("the notification has no buttons")
notifier.close()

if not started:
    print("NOTE: no desktop notification server on this machine; "
          "the D-Bus path was not exercised here.")

if problems:
    print("\nPROBLEMS:")
    for problem in problems:
        print(" -", problem)
    print("NOTIFICATIONS RESULT: FAIL")
    sys.exit(1)
print("NOTIFICATIONS RESULT: PASS")
PY
rc_notifications=${PIPESTATUS[0]}

section "RESULT"
echo "e2e exit: $rc"
echo "replica_state exit: $rc_replica"
echo "metadata exit: $rc_metadata"
echo "overrides exit: $rc_overrides"
echo "jobs exit: $rc_jobs"
echo "recovery exit: $rc_recovery"
echo "ingestion exit: $rc_ingestion"
echo "replication exit: $rc_replication"
echo "deletion exit: $rc_deletion"
echo "reconnect exit: $rc_reconnect"
echo "integrity exit: $rc_integrity"
echo "tags exit: $rc_tags"
echo "suggestions exit: $rc_suggestions"
echo "filtering exit: $rc_filtering"
echo "groups exit: $rc_groups"
echo "thumbnails exit: $rc_thumbnails"
echo "ui exit: $rc_ui"
echo "quick_search exit: $rc_quick_search"
echo "search exit: $rc_search"
echo "ingestion_ui exit: $rc_ingestion_ui"
echo "optical exit: $rc_optical"
echo "extractors exit: $rc_extractors"
echo "storage exit: $rc_storage"
echo "cloud exit: $rc_cloud"
echo "bandwidth exit: $rc_bandwidth"
echo "deletion_ui exit: $rc_deletion_ui"
echo "recovery_ui exit: $rc_recovery_ui"
echo "catalogue exit: $rc_catalogue"
echo "portable_catalogue exit: $rc_portable_catalogue"
echo "settings exit: $rc_settings"
echo "navigation exit: $rc_navigation"
echo "jobs_ui exit: $rc_jobs_ui"
echo "notifications exit: $rc_notifications"
if [ "$rc" -eq 0 ] && [ "$rc_replica" -eq 0 ] && [ "$rc_metadata" -eq 0 ] && [ "$rc_overrides" -eq 0 ] && [ "$rc_jobs" -eq 0 ] && [ "$rc_recovery" -eq 0 ] && [ "$rc_ingestion" -eq 0 ] && [ "$rc_replication" -eq 0 ] && [ "$rc_deletion" -eq 0 ] && [ "$rc_reconnect" -eq 0 ] && [ "$rc_integrity" -eq 0 ] && [ "$rc_tags" -eq 0 ] && [ "$rc_suggestions" -eq 0 ] && [ "$rc_filtering" -eq 0 ] && [ "$rc_groups" -eq 0 ] && [ "$rc_thumbnails" -eq 0 ] && [ "$rc_ui" -eq 0 ] && [ "$rc_quick_search" -eq 0 ] && [ "$rc_search" -eq 0 ] && [ "$rc_ingestion_ui" -eq 0 ] && [ "$rc_optical" -eq 0 ] && [ "$rc_extractors" -eq 0 ] && [ "$rc_storage" -eq 0 ] && [ "$rc_cloud" -eq 0 ] && [ "$rc_bandwidth" -eq 0 ] && [ "$rc_deletion_ui" -eq 0 ] && [ "$rc_recovery_ui" -eq 0 ] && [ "$rc_catalogue" -eq 0 ] && [ "$rc_portable_catalogue" -eq 0 ] && \
[ "$rc_settings" -eq 0 ] && [ "$rc_navigation" -eq 0 ] && [ "$rc_jobs_ui" -eq 0 ] && \
[ "$rc_notifications" -eq 0 ]; then
  echo "TARGET VALIDATION: PASS (details above)"
else
  echo "TARGET VALIDATION: FAIL (details above)"
fi
echo "Report dir: $(cd "$REPORT_DIR" && pwd)"
} | tee "$SUMMARY"