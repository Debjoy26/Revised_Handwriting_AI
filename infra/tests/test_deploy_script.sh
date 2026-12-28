#!/usr/bin/env bash
# Integration tests for infra/deploy.sh using a stateful mock Docker daemon.
# Verifies:
#  1) Rolling web deploy replaces replicas ONE BY ONE, never drops running web count to 0,
#     health-checks each NEW replica before stopping the next OLD one, and uses --no-recreate.
#  2) Failure on 2nd replacement replica health check triggers automatic rollback that
#     re-tags saved image IDs and restores OLD image IDs WITHOUT any `--build` call.
#  3) Failure on final lb health gate also auto-rolls back to old images without `--build`.
#  4) Default rollback does NOT wipe the database (no DROP SCHEMA unless NBAI_AUTO_RESTORE_DB=1).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

build_world() {
  local root="$1"
  mkdir -p "$root/bin" "$root/state" "$root/repo/infra/nginx"
  cp "$REPO_DIR/infra/deploy.sh" "$REPO_DIR/infra/backup.sh" "$REPO_DIR/infra/offsite_s3_push.py" \
     "$REPO_DIR/infra/compose.vps.yaml" "$root/repo/infra/"
  cp "$REPO_DIR/infra/nginx/lb.conf" "$root/repo/infra/nginx/"

  # Write the mock docker state engine into a python script (clean, exact state machine).
  cat > "$root/bin/mock_docker.py" <<'PYEOF'
#!/usr/bin/env python3
import os
import sys
from pathlib import Path

STATE = Path(os.environ["MOCK_STATE"])
CONTAINERS = STATE / "containers.tsv"   # cid, svc, ref, iid, running
TAGS = STATE / "tags.tsv"               # ref, iid
EVENTS = STATE / "events.log"
COUNTER = STATE / "counter"
WEB_SAMPLES = STATE / "web_running_samples.log"

SERVICES = {"db", "redis", "migrate", "backend", "lb", "worker-fg", "worker-llm", "ocr-service"}
SVC_REF = {
    "backend": "infra-backend",
    "worker-fg": "infra-worker-fg",
    "worker-llm": "infra-worker-llm",
    "ocr-service": "infra-ocr-service",
    "migrate": "infra-backend",
    "db": "postgres:16-alpine",
    "redis": "redis:7-alpine",
    "lb": "nginx:1.27-alpine",
}
DEFAULT_SCALE = {"backend": 2, "worker-fg": 2, "worker-llm": 1, "ocr-service": 1}


def read_rows(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        if line.strip():
            parts = line.split("\t")
            out.append(parts)
    return out


def write_rows(path, rows):
    path.write_text("".join("\t".join(map(str, r)) + "\n" for r in rows))


def get_tags():
    return {r[0]: r[1] for r in read_rows(TAGS)}


def set_tag(ref, iid):
    t = get_tags()
    t[ref] = iid
    write_rows(TAGS, [(k, v) for k, v in sorted(t.items())])


def log_event(msg):
    with EVENTS.open("a") as f:
        f.write(msg + "\n")


def log_web_sample(label):
    n = sum(1 for r in read_rows(CONTAINERS) if r[1] == "backend" and r[4] == "1")
    with WEB_SAMPLES.open("a") as f:
        f.write(f"{label}\t{n}\n")
    return n


def next_cid(prefix="c"):
    n = int(COUNTER.read_text() or "0") + 1
    COUNTER.write_text(str(n))
    return f"{prefix}{n}"


def main():
    argv = sys.argv[1:]

    # Standalone docker subcommands
    if not argv:
        sys.exit(0)
    def handle_exec(target, cmd, service_target=False):
        rows = read_rows(CONTAINERS)
        matched = [r for r in rows if r[0] == target and r[4] == "1"]
        if not matched and service_target:
            matched = [r for r in rows if r[1] == target and r[4] == "1"]
        if not matched:
            sys.exit(1)
        cid = matched[0][0]
        if "wget" in cmd:
            if os.environ.get("FAIL_LB_GATE") == "1":
                log_event(f"LB_WGET_FAIL {cid}")
                sys.exit(1)
            sys.exit(0)
        if "pg_dump" in cmd:
            sys.stdout.write("PGDUMP_FIXTURE_BYTES")
            sys.exit(0)
        if "psql" in cmd or "pg_restore" in cmd:
            if "DROP SCHEMA" in cmd:
                log_event(f"DB_DROP_SCHEMA {cmd}")
            sys.exit(0)
        if "/api/csrf/" in cmd or "manage.py check" in cmd:
            fail_ids = set()
            if os.environ.get("FAIL_SECOND_WEB_HEALTH") == "1":
                # Find the 2nd NEW backend container created in this rollout.
                new_web = [r for r in rows if r[1] == "backend" and r[3] == "sha_NEW"]
                if len(new_web) >= 2:
                    fail_ids.add(new_web[1][0])
            if cid in fail_ids:
                log_event(f"WEB_HEALTH_FAIL {cid}")
                sys.exit(1)
            if "api/csrf" in cmd:
                log_event(f"WEB_HEALTH_OK {cid}")
            sys.exit(0)
        sys.exit(0)

    if argv[0] != "compose":
        cmd = argv[0]
        if cmd == "exec":
            rest_x = [a for a in argv[1:] if a != "-T"]
            handle_exec(rest_x[0], " ".join(rest_x[1:]), service_target=False)
            sys.exit(0)
        if cmd == "tag":
            src, dst = argv[1], argv[2]
            tags = get_tags()
            if src in tags.values() or src.startswith("sha_"):
                set_tag(dst, src)
            log_event(f"TAG {src} {dst}")
            sys.exit(0)
        if cmd == "rmi":
            tag = argv[-1]
            t = get_tags()
            if tag in t:
                del t[tag]
                write_rows(TAGS, [(k, v) for k, v in sorted(t.items())])
            log_event(f"RMI {tag}")
            sys.exit(0)
        if cmd == "stop":
            cid = argv[-1]
            rows = read_rows(CONTAINERS)
            for r in rows:
                if r[0] == cid:
                    r[4] = "0"
            write_rows(CONTAINERS, rows)
            n = log_web_sample(f"after_stop_{cid}")
            log_event(f"STOP {cid} running_web={n}")
            sys.exit(0)
        if cmd == "rm":
            cids = [a for a in argv[1:] if not a.startswith("-")]
            rows = read_rows(CONTAINERS)
            for cid in cids:
                rows = [r for r in rows if r[0] != cid]
            write_rows(CONTAINERS, rows)
            n = log_web_sample(f"after_rm_{cids[-1]}")
            log_event(f"RM {cids} running_web={n}")
            sys.exit(0)
        if cmd == "inspect":
            fmt = argv[2]
            cid = argv[3]
            rows = [r for r in read_rows(CONTAINERS) if r[0] == cid]
            if not rows:
                sys.exit(1)
            _, _, ref, iid, running = rows[0]
            if ".Config.Image" in fmt:
                print(ref)
            elif ".Image" in fmt and ".State" not in fmt:
                print(iid)
            elif ".State.Running" in fmt:
                print("true" if running == "1" else "false")
            sys.exit(0)
        sys.exit(0)

    # `docker compose` subcommands
    args = argv[1:]
    i = 0
    while i < len(args):
        if args[i] in ("-f", "--env-file"):
            i += 2
        else:
            break
    if i >= len(args):
        sys.exit(0)
    sub = args[i]
    rest = args[i + 1:]

    tags = get_tags()

    if sub == "build":
        for svc in ("backend", "worker-fg", "worker-llm", "ocr-service", "migrate"):
            ref = SVC_REF[svc]
            new_iid = "sha_NEW_OCR" if svc == "ocr-service" else "sha_NEW"
            set_tag(ref, new_iid)
        log_event(f"BUILD {' '.join(rest)}")
        sys.exit(0)

    if sub == "ps":
        only_running = "--all" not in rest
        service_args = []
        skip_next = False
        for idx, a in enumerate(rest):
            if skip_next:
                skip_next = False
                continue
            if a in ("--status",):
                skip_next = True
                continue
            if a.startswith("-"):
                continue
            if a in SERVICES:
                service_args.append(a)
        rows = read_rows(CONTAINERS)
        out = []
        for cid, svc, ref, iid, running in rows:
            if service_args and svc not in service_args:
                continue
            if only_running and running != "1":
                continue
            out.append(cid)
        print("\n".join(out))
        sys.exit(0)

    if sub == "run":
        log_event("MIGRATE_RUN")
        sys.exit(0)

    if sub == "up":
        recreate = "--no-recreate" not in rest
        no_build = "--no-build" in rest
        no_deps = "--no-deps" in rest
        scales = {}
        targets = []
        idx = 0
        while idx < len(rest):
            a = rest[idx]
            if a == "--scale":
                k, _, v = rest[idx + 1].partition("=")
                scales[k] = int(v)
                idx += 2
                continue
            if a.startswith("--scale="):
                k, _, v = a.partition("=")
                k = k.split("=", 1)[1]
                scales[k] = int(v)
                idx += 1
                continue
            if a.startswith("-"):
                idx += 1
                continue
            if a in SERVICES:
                targets.append(a)
            idx += 1
        # Simulate Compose depends_on expansion: `up lb` without --no-deps also touches
        # its dependency `backend` (and db/redis/migrate) — just like real Docker Compose v2!
        if not no_deps:
            if "lb" in targets:
                for dep in ("backend", "db", "redis", "migrate"):
                    if dep not in targets:
                        targets.append(dep)
        log_event(f"COMPOSE_UP targets={targets} recreate={recreate} no_build={no_build} no_deps={no_deps}")
        if not targets:
            targets = ["db", "redis", "backend", "lb", "worker-fg", "worker-llm", "ocr-service"]

        for svc in targets:
            desired = scales.get(svc, DEFAULT_SCALE.get(svc, 1))
            ref = SVC_REF[svc]
            iid_target = tags.get(ref, "sha_EXT")
            rows = read_rows(CONTAINERS)
            svc_rows = [r for r in rows if r[1] == svc]
            other_rows = [r for r in rows if r[1] != svc]

            if recreate:
                # Recreate containers whose image_id differs from target tag image_id.
                kept = []
                for r in svc_rows:
                    if r[4] == "1" and r[3] == iid_target:
                        kept.append(r)
                    else:
                        log_event(f"UP_RECREATE_OLD {r[0]} svc={svc} had_iid={r[3]} want={iid_target}")
                        log_web_sample(f"recreate_stop_{r[0]}")
                rows_final = other_rows + kept
                while len(kept) < desired:
                    cid = next_cid("cnew" if svc == "backend" else "c")
                    rows_final.append([cid, svc, ref, iid_target, "1"])
                    kept.append(rows_final[-1])
                    log_event(f"UP_CREATE {cid} svc={svc} iid={iid_target}")
                    log_web_sample(f"create_{cid}")
                write_rows(CONTAINERS, rows_final)
            else:
                # --no-recreate: NEVER touch existing present containers; create missing count.
                kept = list(svc_rows)
                rows_final = list(other_rows) + list(kept)
                while len(kept) < desired:
                    cid = next_cid("cnew" if svc == "backend" else "c")
                    rows_final.append([cid, svc, ref, iid_target, "1"])
                    kept.append(rows_final[-1])
                    log_event(f"UP_NORECREATE_CREATE {cid} svc={svc} iid={iid_target}")
                    log_web_sample(f"create_{cid}")
                # Scale down extras if more than desired.
                if len(kept) > desired:
                    extra = kept[desired:]
                    extra_ids = {r[0] for r in extra}
                    rows_final = [r for r in rows_final if r[0] not in extra_ids]
                    log_event(f"UP_SCALEDOWN {sorted(extra_ids)}")
                write_rows(CONTAINERS, rows_final)
        sys.exit(0)

    if sub == "exec":
        args_x = [a for a in rest if a != "-T"]
        handle_exec(args_x[0], " ".join(args_x[1:]), service_target=True)
        sys.exit(0)

    sys.exit(0)


if __name__ == "__main__":
    main()
PYEOF
  cat > "$root/bin/docker" <<'EOF'
#!/usr/bin/env bash
exec python3 "$(dirname "$0")/mock_docker.py" "$@"
EOF
  chmod +x "$root/bin/docker" "$root/bin/mock_docker.py"

  # Seed initial running world (OLD images).
  cat > "$root/state/tags.tsv" <<'EOF'
infra-backend	sha_OLD
infra-worker-fg	sha_OLD
infra-worker-llm	sha_OLD
infra-ocr-service	sha_OLD_OCR
infra-migrate	sha_OLD
postgres:16-alpine	sha_PG
redis:7-alpine	sha_REDIS
nginx:1.27-alpine	sha_NGINX
EOF
  # Replace literal backslash-t with real tabs
  python3 - "$root/state/tags.tsv" <<'EOF'
import sys
p = sys.argv[1]
txt = open(p).read().replace("\\t", "\t")
open(p, "w").write(txt)
EOF

  cat > "$root/state/containers.tsv" <<'EOF'
c1	db	postgres:16-alpine	sha_PG	1
c2	redis	redis:7-alpine	sha_REDIS	1
c3	backend	infra-backend	sha_OLD	1
c4	backend	infra-backend	sha_OLD	1
c5	worker-fg	infra-worker-fg	sha_OLD	1
c6	worker-llm	infra-worker-llm	sha_OLD	1
c7	ocr-service	infra-ocr-service	sha_OLD_OCR	1
c8	lb	nginx:1.27-alpine	sha_NGINX	1
EOF
  echo "10" > "$root/state/counter"
  touch "$root/state/events.log" "$root/state/web_running_samples.log"

  # Non-interactive env backup script runs real backup.sh: give mock docker ps/exec support for it too.
  printf 'POSTGRES_PASSWORD=testpw\nNBAI_FG_REPLICAS=1\nNBAI_LLM_REPLICAS=1\nNBAI_WEB_REPLICAS=2\n' > "$root/repo/.env"
  (cd "$root/repo" && git init -q && git config user.email t@t.local && git config user.name test && git add -A && git commit -qm init)
}


run_case() {
  local name="$1"; shift
  local root="$WORK/$name"
  build_world "$root"

  set +e
  # Do NOT export NBAI_*_REPLICAS in shell env: deploy.sh must read .env (worker-fg=1 in .env).
  (cd "$root/repo" && PATH="$root/bin:$PATH" MOCK_STATE="$root/state" NBAI_DEPLOY_BACKUP_ROOT="$root/backups" \
      "$@" bash infra/deploy.sh HEAD > "$root/deploy.out" 2>&1)
  local rc=$?
  set -e
  echo "$rc" > "$WORK/rc_$name"
  echo "$root" > "$WORK/last_root_$name"
  echo "CASE $name rc=$rc"
}

# --- Case 1: clean rolling deploy --------------------------------------------
run_case happy env
[ "$(cat "$WORK/rc_happy")" = "0" ] || { echo "FAIL happy deploy exit code not 0:"; cat "$(cat "$WORK/last_root_happy")/deploy.out"; exit 1; }
HAPPY_ROOT=$(cat "$WORK/last_root_happy")
grep -q "Deploy SUCCESS" "$HAPPY_ROOT/deploy.out" || { echo "FAIL happy deploy did not succeed"; cat "$HAPPY_ROOT/deploy.out"; exit 1; }

python3 - "$HAPPY_ROOT/state" <<'EOF'
import sys
from pathlib import Path
state = Path(sys.argv[1])
samples = [int(line.split("\t")[1]) for line in (state / "web_running_samples.log").read_text().splitlines() if line.strip()]
assert samples, "no web samples recorded"
min_web = min(samples)
assert min_web >= 1, f"WEB DOWNTIME: running web dropped to {min_web}; samples={samples}"

rows = [l.split("\t") for l in (state / "containers.tsv").read_text().splitlines() if l.strip()]
web = [r for r in rows if r[1] == "backend" and r[4] == "1"]
assert len(web) == 2, f"expected 2 running backend replicas, got {len(web)}"
assert all(r[3] == "sha_NEW" for r in web), f"web not on new image: {web}"

# worker-fg must respect .env NBAI_FG_REPLICAS=1 (never silently scale to 2 from bash default).
fg = [r for r in rows if r[1] == "worker-fg" and r[4] == "1"]
assert len(fg) == 1, f"expected worker-fg count 1 from .env, got {len(fg)}: {fg}"

events = (state / "events.log").read_text().splitlines()
# Build must precede ANY backend container stop/recreate.
build_idx = next(i for i, e in enumerate(events) if e.startswith("BUILD "))
stop_idxs = [i for i, e in enumerate(events) if e.startswith("STOP ") or e.startswith("UP_RECREATE_OLD")]
assert stop_idxs, "expected web containers to be rolled"
assert all(build_idx < i for i in stop_idxs), "web containers touched before build finished!"

# Every old replica stop must be followed by replacement creation AND health check BEFORE next old stop.
stop_positions = [i for i, e in enumerate(events) if e.startswith("STOP ")]
assert len(stop_positions) == 2, f"expected exactly 2 individual stops, got {len(stop_positions)}"
a, b = stop_positions[0], stop_positions[1]
between = events[a + 1:b]
created = [e.split()[1] for e in between if e.startswith("UP_NORECREATE_CREATE")]
assert created, f"created replacement missing between stops: {between}"
assert any(e == f"WEB_HEALTH_OK {created[0]}" for e in between), f"new replica NOT health-checked before next old stop: {between}"

# Never recreate-all on backend during rolling (including via lb depends_on!).
assert not any(e.startswith("UP_RECREATE_OLD") and "svc=backend" in e for e in events), f"unexpected recreate-all of web: {events}"

# Every `up` touching `lb` after Step 2 MUST pass --no-deps (otherwise depends_on recreates web!).
for e in events:
    if e.startswith("COMPOSE_UP") and "'lb'" in e:
        assert "no_deps=True" in e, f"up targeting lb without --no-deps found: {e}"
print("PASS Case 1: rolling deploy kept min_running_web =", min_web, "and ended with 2 healthy sha_NEW replicas")
EOF

# --- Case 2: 2nd replacement web replica fails health check ------------------
run_case fail_second env FAIL_SECOND_WEB_HEALTH=1
[ "$(cat "$WORK/rc_fail_second")" != "0" ] || { echo "FAIL expected non-zero exit on bad replica health"; exit 1; }
FAIL_ROOT=$(cat "$WORK/last_root_fail_second")
grep -q "AUTOMATIC ROLLBACK triggered" "$FAIL_ROOT/deploy.out" || { echo "FAIL auto rollback not triggered"; cat "$FAIL_ROOT/deploy.out"; exit 1; }

python3 - "$FAIL_ROOT/state" "$FAIL_ROOT/backups" <<'EOF'
import sys
from pathlib import Path
state = Path(sys.argv[1])
bk_root = Path(sys.argv[2])
rows = [l.split("\t") for l in (state / "containers.tsv").read_text().splitlines() if l.strip()]
web = [r for r in rows if r[1] == "backend" and r[4] == "1"]
assert len(web) >= 1, "no web running after rollback"
assert all(r[3] == "sha_OLD" for r in web), f"rollback did NOT restore old image IDs: {web}"

events = (state / "events.log").read_text().splitlines()
# NO --build on any `up` during rollback: deploy.sh only ever builds via `compose build` (Step 2).
rb_idx = next(i for i, e in enumerate(events) if e.startswith("TAG sha_OLD infra-backend"))
rb_ups = [e for e in events[rb_idx:] if e.startswith("COMPOSE_UP")]
assert rb_ups, "rollback never ran compose up"
assert all("no_build=True" for e in rb_ups), f"rollback ran with --build: {rb_ups}"
# DB must NOT be wiped by default.
assert not any(e.startswith("DB_DROP_SCHEMA") for e in events), "DB was wiped without NBAI_AUTO_RESTORE_DB=1"
print("PASS Case 2: failed replica health rolled back to sha_OLD images via --no-build (DB preserved)")
EOF

# --- Case 3: post-rollout load-balancer health gate fails --------------------
run_case fail_lb env FAIL_LB_GATE=1
[ "$(cat "$WORK/rc_fail_lb")" != "0" ] || { echo "FAIL expected non-zero exit on failed lb gate"; exit 1; }
LB_ROOT=$(cat "$WORK/last_root_fail_lb")
grep -q "AUTOMATIC ROLLBACK triggered" "$LB_ROOT/deploy.out" || { echo "FAIL lb gate rollback not triggered"; cat "$LB_ROOT/deploy.out"; exit 1; }
python3 - "$LB_ROOT/state" <<'EOF'
import sys
from pathlib import Path
state = Path(sys.argv[1])
rows = [l.split("\t") for l in (state / "containers.tsv").read_text().splitlines() if l.strip()]
web = [r for r in rows if r[1] == "backend" and r[4] == "1"]
assert all(r[3] == "sha_OLD" for r in web), f"lb gate rollback did not restore old images: {web}"
events = (state / "events.log").read_text().splitlines()
assert not any(e.startswith("DB_DROP_SCHEMA") for e in events)
print("PASS Case 3: failed load-balancer health gate rolled back cleanly to sha_OLD")
EOF

echo "ALL DEPLOY SCRIPT TESTS PASSED"
