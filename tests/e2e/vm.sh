#!/bin/bash
# A second machine on archserver for seethis tests: a virtme-ng QEMU/KVM guest on the host's kernel,
# with its own kernel instance (own PID space, own /run, /dev/shm, netns, mounts) reachable as
# `ssh seethis-vm`. 2.5 GB RAM (VM_MEM; 4G got OOM-killed on archserver at 03:58 with swap full), 4 vCPUs, slirp user networking, ssh forwarded to 127.0.0.1:47422.
#
#   tests/e2e/vm.sh up       boot it (tmux session bg-vm) and prepare it; idempotent
#   tests/e2e/vm.sh status   is it up, ssh works, what it runs
#   tests/e2e/vm.sh ssh ...  run a command in it
#   tests/e2e/vm.sh down     power it off
#
# What it is NOT (say so in results): the guest sees the HOST's files (root is the host fs over virtiofs,
# read-only, with tmpfs overlays on /home, /etc, /var, /tmp). So every binary and library is identical
# and the mover's pre-staging of differing files is never exercised against it; the laptop does that.
# Writes in the guest go to its overlays and vanish at `down`.
# The seethis checkouts and the games dir are mounted read-only and DIRECT (--rodir), not through the
# /home overlay: an overlay over a lower dir that keeps changing showed the guest stale files (the VM ran
# an older proc.py/session.py than the host, 2026-12-21 ~03:55-04:12).
# The data link: the guest cannot reach A's chosen data port directly through slirp in every direction,
# so the mover falls back to tunnelling the data through ssh where direct TCP fails (it says so).
set -u
VNG=${VNG:-/home/bodas/data/seethis/spike/.venv/bin/vng}
BB=${BUSYBOX:-$HOME/.cache/seethis-vm/busybox}
PORT=47422; SESS=bg-vm; LOG=/dev/shm/bg-vm.log
SSHO=(-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5 -p $PORT)
vssh() { ssh "${SSHO[@]}" bodas@127.0.0.1 "$@"; }

host_key() {
  # the guest logs into the host with its own key, accepted only from loopback (slirp connects from there)
  local K=$HOME/.cache/seethis-vm/id_vm
  [ -f $K ] || ssh-keygen -q -t ed25519 -N '' -C seethis-vm-to-archserver -f $K
  grep -q seethis-vm-to-archserver ~/.ssh/authorized_keys || { cp ~/.ssh/authorized_keys ~/.ssh/authorized_keys.bak-seethis-vm-$(date +%Y%m%d%H%M)
    echo "from=\"127.0.0.1,::1\" $(cat $K.pub)" >> ~/.ssh/authorized_keys; }
}

ssh_config() {
  # a stable name for everyone: `ssh seethis-vm` (the block is added once, after a backup of the config)
  grep -q "^Host seethis-vm$" ~/.ssh/config 2>/dev/null && return
  cp ~/.ssh/config ~/.ssh/config.bak-seethis-vm-$(date +%Y%m%d%H%M)
  cat >> ~/.ssh/config <<EOF

# seethis test VM (tests/e2e/vm.sh in BogdanStamenovic/seethis); host keys change at every boot
Host seethis-vm
    HostName 127.0.0.1
    Port $PORT
    User bodas
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
    LogLevel ERROR
EOF
}

hide_secrets() {
  # Operator's rule (2026-12-21): the guest must not SEE secrets. Its root is the host fs, so cover them
  # first thing after boot: empty tmpfs over secret dirs, /dev/null over secret files. Guest-only mounts.
  { find $HOME/data /mnt/offload -maxdepth 5 \( -name node_modules -o -name .git -o -name .venv \) -prune -o \
      \( -name ".env" -o -name ".env.*" -o -name "*.env" -o -name "*.pem" -o -name "*.key" -o -name "credentials*.json" \) -type f -print 2>/dev/null
    for f in $HOME/.ssh/*; do case $f in *.pub|*/known_hosts*|*/config*|*/authorized_keys*) ;; *) [ -f "$f" ] && echo "$f";; esac; done
    for f in .netrc .git-credentials .pgpass .msmtprc .docker/config.json; do [ -f "$HOME/$f" ] && echo "$HOME/$f"; done
  } > /dev/shm/bg-vm-hide.txt
  vssh 'set -e; for d in $HOME/data/hotline $HOME/.config $HOME/.claude $HOME/.local/share/keyrings $HOME/.gnupg $HOME/.password-store $HOME/.aws $HOME/.kube; do
      [ -d "$d" ] && ! mountpoint -q "$d" && sudo -n mount -t tmpfs -o size=1m,mode=0700 seethis-vm-hidden "$d"; done
    n=0; while read -r f; do [ -f "$f" ] || continue; sudo -n mount --bind /dev/null "$f" && n=$((n+1)); done; echo "seethis-vm: hid $n secret files"' < /dev/shm/bg-vm-hide.txt
  rm -f /dev/shm/bg-vm-hide.txt
  vssh 'test ! -s $HOME/data/hotline/.env && test -z "$(ls -A $HOME/.claude 2>/dev/null)"' || { echo "vm.sh: secrets still visible in the guest, powering it off"; vssh 'sudo -n poweroff -f'; exit 1; }
}

prepare() {
  # inside the guest, all into its overlays (never the host's files):
  # - pid_max like the host's, so restored PIDs (archserver hands out ~2.3M) fit
  # - `ssh archserver` from the guest goes to the host (10.0.2.2:2200); /etc/hosts maps archserver to the
  #   guest's own loopback otherwise
  # RIG WORKAROUND, not a fix: a fresh guest hands out low pids that archserver already uses, and CRIU
  # restored identical pids, so guest -> archserver moves collided. VM_PID_OFFSET=3000000 starts the guest's
  # pids there. Off by default since beam-core 76018d8 restores every tree into a fresh pid ns.
  # the /home/bodas overlay shows the dir as 0755 where the host has 0700; CRIU checks a cwd's mode on
  # restore ("File home/bodas has bad mode 040700 (expect 040755)"), so match the host
  vssh "sudo -n chown $(stat -c %u:%g $HOME) $HOME && sudo -n chmod $(stat -c %a $HOME) $HOME"
  vssh 'sudo -n sysctl -qw kernel.pid_max=4194304
    [ "${VM_PID_OFFSET:-0}" != 0 ] && [ $(cat /proc/sys/kernel/ns_last_pid) -lt ${VM_PID_OFFSET:-0} ] && echo ${VM_PID_OFFSET:-0} | sudo -n tee /proc/sys/kernel/ns_last_pid >/dev/null
    sudo -n mkdir -p /run/seethis && sudo -n chmod 755 /run/seethis
    # guest-only, in /etc (an overlay of its own): ~/.ssh/config is the host file seen through the /home
    # overlay, and edits to it there got lost when the host file changed underneath
    printf "Host archserver\n    HostName 10.0.2.2\n    Port 2200\n    IdentityFile ~/.cache/seethis-vm/id_vm\n    StrictHostKeyChecking no\n    UserKnownHostsFile /dev/null\n    LogLevel ERROR\n" | sudo -n tee /etc/ssh/ssh_config.d/00-seethis-vm.conf >/dev/null
    # NO systemd in the guest, on purpose: the root is the host fs, so a --systemd boot starts the HOST'"'"'s
    # enabled units (hotlined, mail and wake watchers, cron) inside the VM with the host'"'"'s tokens (happened
    # 2026-12-21 03:56). seethis restores under `systemd-run --scope`; a guest-only shim runs the command plainly.
    if ! grep -q seethis-vm-shim /usr/bin/systemd-run 2>/dev/null; then
      printf "#!/bin/sh\n# seethis-vm-shim: no systemd here; drop the options, run the command\nwhile [ \$# -gt 0 ]; do case \$1 in -u|--unit|-p|--property|--slice|--uid|--gid) shift 2;; -*) shift;; *) break;; esac; done\nexec \"\$@\"\n" | sudo -n tee /run/systemd-run-shim >/dev/null
      sudo -n chmod 755 /run/systemd-run-shim; sudo -n mount --bind /run/systemd-run-shim /usr/bin/systemd-run
    fi
    sudo -n modprobe -a nf_tables nft_nat nft_masq veth wireguard 2>/dev/null; true'
}

mem_gate() {
  # archserver is shared and was out of memory twice on 2026-12-21: refuse to boot unless the VM fits
  local want=$(( $(numfmt --from=iec ${VM_MEM:-2560M}) / 1024 + 2 * 1024 * 1024 ))   # KiB: VM size + 2 GiB
  local avail=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo) swap=$(awk '/^SwapFree:/{print $2}' /proc/meminfo)
  echo "vm.sh: MemAvailable $((avail / 1024)) MiB (need $((want / 1024))), SwapFree $((swap / 1024)) MiB (need 1024)"
  [ $avail -ge $want ] && [ $swap -ge $((1024 * 1024)) ] || { echo "vm.sh: not enough memory on this box; not booting"; exit 1; }
}

virtiofsd_shim() {
  # vng runs virtiofsd with --cache always: the guest then served stale sources, and the daemon kept deleted
  # host files open (10-14 GB on /mnt/offload). vng finds virtiofsd on PATH, so a shim changes the mode.
  # NOT --cache never: that is FUSE direct I/O, and mmap of files then fails with ENODEV, so every CRIU
  # restore in the guest failed ("Can't restore ... mapping with 0xffffffffffffffed", batch 2026-12-21 04:44).
  # auto revalidates after a timeout; the VM now lives one batch only, which releases held files.
  mkdir -p $HOME/.cache/seethis-vm/bin
  cat > $HOME/.cache/seethis-vm/bin/virtiofsd <<'SH'
#!/bin/sh
# seethis-vm: force --cache auto (see tests/e2e/vm.sh)
n=0; for a in "$@"; do n=$((n+1)); if [ "$a" = always ] && [ "$prev" = --cache ]; then a=auto; fi; set -- "$@" "$a"; prev=$a; done
shift $n; exec /usr/bin/virtiofsd "$@"
SH
  chmod +x $HOME/.cache/seethis-vm/bin/virtiofsd
}

rig_prep() {
  # Standard prelude for every batch job (manager-27): the guest gets a copy of the job's checkout at
  # ~/seethis-dev/<branch> with its own .venv, and both sides must speak the same seethis protocol.
  # Copies the WORKING TREE, not HEAD: archserver runs the working tree, so HEAD could differ from it.
  # Sizes are small (worktrees 2-5 MB, venvs <= 17 MB; measured 2026-12-21). uv's cache is the host's,
  # seen through the /home overlay, so the guest install needs no download.
  local dir=$1 br g a b
  br=$(git -C "$dir" branch --show-current) || { echo "rig: $dir is not a git checkout"; return 1; }
  g=/home/bodas/seethis-dev/$br
  vssh "mkdir -p $g" && rsync -a --delete -e ssh --exclude .venv --exclude .git --exclude __pycache__ --exclude spike/chrome/bin --exclude 'tests/e2e/RESULTS.*' \
    "$dir/" "seethis-vm:$g/" || { echo "rig: rsync of $dir to the guest failed"; return 1; }
  vssh "cd $g && { [ -x .venv/bin/python ] || uv venv -q --python 3.14 .venv; } && \
    { [ ! -f requirements-beam.txt ] || uv pip install -q --python .venv/bin/python -r requirements-beam.txt; }" \
    || { echo "rig: guest .venv setup failed in $g"; return 1; }
  local probe='from seethis.beam import version; print(version.mine()["proto"])'
  a=$(cd "$dir" && PYTHONPATH=src .venv/bin/python -c "$probe" 2>&1 | tail -1)
  b=$(vssh "cd $g && PYTHONPATH=src .venv/bin/python -c '$probe'" 2>&1 | tail -1)
  [[ $a =~ ^[0-9]+$ ]] || { echo "rig: no protocol version on archserver in $dir (merge main): $a"; return 1; }
  [ "$a" = "$b" ] || { echo "rig: protocol differs: archserver $a, guest $b"; return 1; }
  echo "rig: ok, $br copied to the guest, protocol $a on both"
  export E2E_B=seethis-vm E2E_B_DIR=$g E2E_VM_REPO=$g
}

case ${1:-status} in
up)
  if ! tmux has-session -t $SESS 2>/dev/null; then
    mem_gate; virtiofsd_shim
    [ -x "$BB" ] || { mkdir -p "$(dirname "$BB")"; cp /home/bodas/data/seethis/spike/bin/busybox "$BB"; }
    rm -f $LOG
    # --overlay-rwdir: guest writes land in a tmpfs overlay, never in the host's directories
    tmux new-session -d -s $SESS -x 200 -y 50 "PATH=$HOME/.cache/seethis-vm/bin:$(dirname $VNG):\$PATH $VNG --run /boot/vmlinuz-linux --busybox $BB \
      --disable-microvm -m ${VM_MEM:-2560M} -p 4 --name seethis-vm --ssh $PORT --ssh-tcp \
      --overlay-rwdir /home/bodas --overlay-rwdir /var \
      --rodir /home/bodas/data/seethis-wt --rodir /home/bodas/data/seethis --rodir /home/bodas/.cache/seethis-games 2>&1 | tee $LOG"
  fi
  for i in $(seq 90); do vssh true 2>/dev/null && break; sleep 1; done
  vssh true || { echo "vm.sh: guest did not come up"; tail -20 $LOG; exit 1; }
  hide_secrets; host_key; prepare; ssh_config
  echo "seethis-vm up: $(vssh 'echo $(uname -n) kernel $(uname -r), $(nproc) cpus, $(free -m | awk "/Mem/{print \$2}") MB, boot $(cat /proc/sys/kernel/random/boot_id)')" ;;
batch)
  # one boot for everyone's pending VM work (manager-27, 2026-12-21: the box is short on memory, so no VM
  # sits idle between runs). FILE: one job per line, "DIR :: COMMAND"; '#' lines are comments. Jobs run in
  # order, 40 min cap each, logs in /mnt/offload/bg-e2e-logs; the VM goes down at the end even on failure.
  F=${2:?usage: vm.sh batch FILE}; L=/mnt/offload/bg-e2e-logs/batch-$(date +%m%d-%H%M); mkdir -p $L
  # one batch at a time: a second one would share the VM and power it off under the first (06:34)
  exec 9>/dev/shm/bg-vm-batch.lock
  flock -n 9 || { echo "vm.sh: another batch holds the VM (/dev/shm/bg-vm-batch.lock); not starting"; exit 1; }
  tmux has-session -t $SESS 2>/dev/null && { echo "vm.sh: seethis-vm is already up outside a batch; not starting"; exit 1; }
  "$0" up || exit 1
  trap '"$0" down --force' EXIT
  # the job list is read up front: anything in a job or in `vm.sh sync` that uses ssh would otherwise read
  # the remaining lines from stdin (only the first job ran, twice, 04:44 and 04:59)
  mapfile -t JOBS < <(grep -v '^\s*#' "$F" | grep '::')
  SUM=()
  for n in "${!JOBS[@]}"; do
    line=${JOBS[$n]}; n=$((n+1)); dir=${line%%::*}; cmd=${line#*::}; dir=$(echo $dir)
    [ -n "${SKIP_JOBS:-}" ] && [[ ",$SKIP_JOBS," == *",$n,"* ]] && { echo "[batch $n] skipped"; continue; }
    # STOP_AT=HH:MMZ: start no job at or after that UTC time (a poweroff or a memory hand-back is due)
    [ -n "${STOP_AT:-}" ] && [ "$(date -u +%H%M)" -ge "${STOP_AT//[:Z]/}" ] && { echo "[batch $n] not started: past STOP_AT $STOP_AT"; SUM+=("job $n SKIP  not started, past STOP_AT"); continue; }
    "$0" sync < /dev/null
    echo "[batch $n] $(date +%H:%M:%S) in $dir: $cmd"
    unset E2E_B E2E_B_DIR E2E_VM_REPO
    rig_prep "$dir" < /dev/null > $L/rig-$n.log 2>&1; rig=$(tail -1 $L/rig-$n.log)
    if [[ $rig != "rig: ok"* ]]; then
      cp $L/rig-$n.log $L/job-$n.log; echo "[batch $n] RIG FAILURE: $rig"; SUM+=("job $n RIG   $rig"); continue
    fi
    ( builtin cd -- "$dir" && echo "$rig" && timeout 2400 bash -c "$cmd" ) < /dev/null > $L/job-$n.log 2>&1
    rc=$?; echo "[batch $n] exit $rc at $(date +%H:%M:%S); log $L/job-$n.log"
    SUM+=("job $n $([ $rc = 0 ] && echo PASS || echo FAIL)  exit $rc  $dir")
  done
  echo "== batch summary (RIG = the test rig failed, not the code under test)"; printf '%s\n' "${SUM[@]}" ;;
sync)
  # virtiofs caches file contents in the guest: after the host changes a source file, the guest may still
  # run the old one (seen twice on 2026-12-21). Drop the guest's caches before trusting what it runs.
  vssh 'sync; echo 3 | sudo -n tee /proc/sys/vm/drop_caches >/dev/null' ;;
down)
  # the VM is shared by several workers: only bring it down by hand, never at the end of a script
  [ "${2:-}" = --force ] || { echo "vm.sh: seethis-vm is shared; 'vm.sh down --force' if you are sure nobody is using it"; exit 1; }
  vssh 'sudo -n poweroff -f' 2>/dev/null; sleep 2; tmux kill-session -t $SESS 2>/dev/null
  for i in $(seq 20); do pgrep -f "qemu-system-x86_64.*seethis-vm" >/dev/null || pgrep -f "virtiofsd .*--socket-path /tmp/virtme" >/dev/null || break; sleep 0.5; done
  echo "seethis-vm down; qemu left: $(pgrep -fc 'qemu-system-x86_64.*seethis-vm'), virtiofsd left: $(pgrep -fc 'virtiofsd .*--socket-path /tmp/virtme')" ;;
ssh) shift; vssh "$@" ;;
status)
  tmux has-session -t $SESS 2>/dev/null || { echo "seethis-vm: not running"; exit 1; }
  vssh 'echo "seethis-vm: up $(cut -d. -f1 /proc/uptime) s, $(uname -n), sessions: $(ls /run/seethis/sessions 2>/dev/null | tr "\n" " ")"' || { echo "seethis-vm: qemu running but ssh fails"; exit 1; } ;;
*) sed -n 2,14p "$0"; exit 2 ;;
esac
