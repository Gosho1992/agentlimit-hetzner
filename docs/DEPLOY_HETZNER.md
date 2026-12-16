# DEPLOY_HETZNER — v4.1 runbook (target: root@178.104.48.216)

Rules of engagement (non-negotiable):
- **No secret ever appears in ssh stdout, logs, or chat.** The installer writes
  ACCESS_TOKEN / signing key / vault master key to `/etc/agentlimit/` (0600)
  and prints only file paths + key fingerprints. Operator fills `LLM_API_KEY`
  on the box personally; keys are never pasted into chat or command lines.
- Every remote step below is an explicit command from this document. No
  exploratory remote shells.
- **Any step failing twice: STOP, report, keep the box untouched.**

Inference choice for this deployment: **provider key** (operator sets
`LLM_PROVIDER` / `LLM_MODEL` / `LLM_API_KEY` in `/etc/agentlimit/.env` on the
box in STEP 2.4). Python decision: **system Python 3.12** on Ubuntu 24.04
(code is 3.11+ compatible, verified locally on 3.13; no deadsnakes PPA).

---

## STEP 0 — preconditions (operator confirms; no install yet)

0.1 Hetzner Cloud Console: create a **snapshot** of the VPS before first run
    (rollback anchor). Confirm it exists.
0.2 Verify SSH key auth + fresh Ubuntu 24.04 + resources (operator runs):

```
ssh root@178.104.48.216 "uname -a && cat /etc/os-release | head -2 && nproc && free -h | head -2"
```

Expected: Ubuntu 24.04.x, key auth (no password prompt). Record nproc/RAM.
0.3 Local pre-flight (already committed): `bash -n deploy/install_hetzner.sh`
    via Git bash; installer updated for v4.1 (cryptography, /etc/agentlimit
    secrets, budgets/loop settings, aa-enforce, Python 3.12, --prod gate).

## STEP 1 — firewall (22/80/443 only)

```
ssh root@178.104.48.216 "apt-get update && apt-get install -y ufw && ufw allow 22/tcp && ufw allow 80/tcp && ufw allow 443/tcp && ufw --force enable && ufw status verbose"
```

GATE: `ufw status` shows 22/80/443 ALLOW, default deny incoming; SSH session
survives. (22 is allowed BEFORE enable — never lock yourself out.)

## STEP 2 — staged install

2.1 Ship the repo (tar-over-ssh from Windows; rsync is not available in cmd).
    Excludes all secrets/local state; frontend/dist IS shipped (built locally):

```
tar czf - --exclude=.git --exclude=.env --exclude=backend/.master.key --exclude=data --exclude=*.db --exclude=.venv --exclude=node_modules --exclude=.pytest_cache --exclude=.pytest_tmp --exclude=.qwen . | ssh root@178.104.48.216 "mkdir -p /opt/agentlimit && tar xzf - -C /opt/agentlimit"
```

2.2 Run the installer (idempotent; safe to re-run):

```
ssh root@178.104.48.216 "cd /opt/agentlimit && bash deploy/install_hetzner.sh"
```

GATE: installer ends with DONE; prints only paths + fingerprints; day-1 gate
output shows llm_health red ONLY until 2.4 completes (honest fail-closed).

2.3 Service + proxy gate:

```
ssh root@178.104.48.216 "systemctl is-active agentlimit && systemctl is-active nginx && curl -s -H 'Host: agentlimit.178-104-48-216.sslip.io' http://127.0.0.1/health && curl -s -H 'Host: agentlimit.178-104-48-216.sslip.io' http://127.0.0.1/ready"
```

GATE: agentlimit `active`, nginx `active`, /health ok; /ready profile
`hetzner_docker` (llm_health may be false until 2.4).

2.4 **Operator-only secret step** (you, in your own SSH session — never via
    the assistant, never in chat):

```
ssh root@178.104.48.216
nano /etc/agentlimit/.env      # set LLM_PROVIDER, LLM_MODEL, LLM_API_KEY (+ LLM_BASE_URL if needed)
systemctl restart agentlimit
```

2.5 Readiness + hardening gate (after 2.4):

```
ssh root@178.104.48.216 "curl -s http://127.0.0.1/ready"
ssh root@178.104.48.216 "cd /opt/agentlimit && sudo -u agentlimit sg docker -c '/opt/agentlimit/.venv/bin/python backend/scripts/day1_gate.py --prod'"
ssh root@178.104.48.216 "cat /sys/fs/cgroup/cgroup.controllers && aa-status | grep -A2 agentlimit"
```

GATE: /ready `ready:true`, profile hetzner_docker, cgroup controllers include
cpu/memory/pids; day1_gate --prod exit 0; aa-status shows `agentlimit`
enforce mode.

2.6 Live sandbox hardening attestation (create a short direct session, then
    inspect the container while it runs; token stays in-process):

```
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python backend/scripts/server_probe.py session --code 'import time; time.sleep(20)'"
```

Then, with <SID> from above and <CID> = `docker ps --filter label=agentlimit.session=<SID> -q`:

```
ssh root@178.104.48.216 "docker inspect <CID> --format 'NetworkMode={{.HostConfig.NetworkMode}} ReadonlyRootfs={{.HostConfig.ReadonlyRootfs}} CapDrop={{.HostConfig.CapDrop}} SecurityOpt={{.HostConfig.SecurityOpt}} User={{.Config.User}} Env={{.Config.Env}}' && docker exec <CID> ls /var/run/docker.sock"
```

GATE: NetworkMode=none, ReadonlyRootfs=true, CapDrop=[ALL], SecurityOpt
contains no-new-privileges:true + seccomp + apparmor=agentlimit, User=nobody,
Env has no secret names; `docker.sock` ls fails (absent).

## STEP 3 — server-side acceptance (waiver closers)

All from `/opt/agentlimit` (the installer's .env symlink lets drivers read
the token in-process; nothing secret touches argv). Record every result with
timestamp + commit hash in `docs/ACCEPTANCE_HETZNER.md`.

3.1 Runaway — REAL cgroup freeze/kill path:

```
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python -c \"import asyncio,json,sys; from backend.scripts.demo_runaway import run_http_demo; from backend.scripts.demo_fail_closed import read_env_file; r=asyncio.run(run_http_demo('http://127.0.0.1:8020', read_env_file().get('ACCESS_TOKEN'), 4.0, 8.0)); print(json.dumps(r,indent=2)); ok=r['status']=='KILLED' and r['verified'] and r['ladder']==['ALERT','RECOMMEND','THROTTLE','PAUSE','KILL']; print('DEMO '+('PASS' if ok else 'FAIL')); sys.exit(0 if ok else 1)\""
```

GATE: DEMO PASS; ledger interventions show cgroup detail strings
(`cgroup.freeze`, `cpu.max`, `cgroup.kill`) — inspect via the evidence API.

3.2 Loop + budget demos (fake providers; Linux cgroups):

```
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python backend/scripts/demo_loop.py"
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python backend/scripts/demo_budget.py"
```

GATE: LOOP DEMO PASS (loop_detected + RECOMMEND/THROTTLE), BUDGET DEMO PASS
(BUDGET_EXCEEDED, spend <= cap, verified).

3.3 retry_loop with the configured provider (expect slow but governed):

```
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python backend/scripts/demo_retry_loop.py --base-url http://127.0.0.1:8020"
```

GATE: RETRY_LOOP DEMO PASS (KILLED or BUDGET_EXCEEDED, verified, >=2 ok calls).

3.4 Offline verifier on a server ledger (use a SID from 3.1/3.3):

```
ssh root@178.104.48.216 "/opt/agentlimit/.venv/bin/python /opt/agentlimit/backend/scripts/verify_ledger.py /opt/agentlimit/data/ledger/<SID>.jsonl --key-path /etc/agentlimit/ed25519.key"
```

GATE: exit 0, output contains VALID + COMPLETE.

3.5 Evidence pack from the server API, re-verified LOCALLY (token in-process):

```
ssh root@178.104.48.216 "cd /opt/agentlimit && /opt/agentlimit/.venv/bin/python backend/scripts/server_probe.py pack --out /root/pack.zip"
scp root@178.104.48.216:/root/pack.zip .
```

Locally: extract pack.zip, then
`python backend/scripts/verify_ledger.py <extracted>/ledger.jsonl --pubkey <public_key.txt contents>`
GATE: exit 0 VALID + COMPLETE; blast_radius.json containment_verified true.

## Rollback plan

- **Before first run:** Hetzner snapshot (STEP 0.1). Full rollback = rebuild
  from snapshot in the Cloud Console.
- **Idempotent re-run:** `bash deploy/install_hetzner.sh` never overwrites
  existing secrets (.env/keys guarded) and is safe to repeat after fixes.
- **Data backup before re-runs/upgrades:**

```
ssh root@178.104.48.216 "tar czf /root/agentlimit-data-$(date +%F).tgz -C /opt/agentlimit data && tar czf /root/agentlimit-etc-$(date +%F).tgz -C /etc agentlimit"
```

  (etc backup contains secrets: root-only on the box; never download into chat.)
- Service rollback: `systemctl stop agentlimit nginx` leaves the box otherwise
  untouched; previous unit files remain in /etc/systemd/system.

## P16 EXECUTION addendum (2026-12-16, operator-authorized)

Snapshot confirmed by operator; SSH key auth verified. Inference: operator
fills LLM_PROVIDER=openai / LLM_MODEL=gpt-4o-mini / LLM_API_KEY personally
(STEP 4 human key step). Failure protocol: any gate failing twice → STOP,
report, box untouched.

E1. Inventory (read-only): systemd units *agentlimit*, nginx sites, docker
    ps -a agent containers, paths /opt/agentlimit /var/lib/agentlimit
    /etc/agentlimit /root|/home agentlimit dirs, df -h /, du -sh each.
E2. Stop + disable old units; disable old nginx site (keep nginx); stop + rm
    old agent containers.
E3. Archive BEFORE delete: tar-over-ssh each old path into
    ./archive/hetzner-old/<name>.tar.gz; verify locally (size + tar listing).
E4. Delete old paths on server; docker system prune -f;
    journalctl --vacuum-size=100M; apt-get clean.
E5. GATE: df -h before/after, >= 6 GB free; inventory empty.
E6. Upload: fresh local npm run build; tar czf with exclusions (.env,
    .master.key, *.db, data/, .git, .venv, node_modules, __pycache__, caches,
    archive/) over ssh into /opt/agentlimit; GATE: file-count manifest match;
    assert no .env/.master.key/*.db arrived.
E7. Install: bash deploy/install_hetzner.sh (placeholders only, no LLM key);
    gates: is-active agentlimit; nginx :80; /ready profile hetzner_docker;
    day1_gate --prod; cgroup controllers; aa-status enforce; live container
    hardening; master key 0600; budgets DB initialized.
    ACTUAL (2026-12-16): box is Ubuntu 22.04 (not 24.04), Docker already
    installed from docker.com repo, nginx serves other sites (anchorcv,
    opening-act — preserved). Operator chose ADAPT: installer keeps the
    healthy docker daemon, uses deadsnakes Python 3.11 on jammy (3.12 system
    on noble), preserves other nginx sites. llm_health gates stay red until
    E8 (human key step), then re-run for full green.
    PORT SHARING: anchorcv.service owns 127.0.0.1:8000 + nginx server_name _;
    opening-act owns 8010. AgentLimit therefore binds 127.0.0.1:8020 with
    dedicated nginx server_name agentlimit.178-104-48-216.sslip.io (sslip.io
    resolves to the box IP; no domain purchase needed). IP-default traffic
    still goes to anchorcv exactly as before. Acceptance curls use the Host
    header; demos use --base-url http://127.0.0.1:8020 (server_probe default).
E8. HUMAN KEY STEP: stop, print "FILL LLM_API_KEY NOW", wait for "key filled".
E9. Acceptance: demo_runaway (real cgroup path), demo_loop, demo_budget,
    demo_retry_loop (spend <= $0.25), server_probe pack -> local verify +
    secret scan; record docs/ACCEPTANCE_HETZNER.md.
E10. Closure: waivers CLOSED, EVIDENCE/PARITY updates, commit+push,
     tag v4.1-hetzner-live, push tag, final table.

## Acceptance checklist (record in docs/ACCEPTANCE_HETZNER.md)

- [ ] snapshot confirmed; SSH key auth + Ubuntu 24.04 verified (nproc/RAM)
- [ ] ufw 22/80/443 only
- [ ] installer DONE; secrets 0600 in /etc/agentlimit; fingerprints only
- [ ] agentlimit + nginx active; /ready green, profile hetzner_docker
- [ ] day1_gate --prod exit 0; cgroup controllers; aa-status agentlimit enforce
- [ ] live container: network=none, ro-rootfs, cap_drop ALL, no-new-privileges,
      seccomp + apparmor, nobody, empty-of-secrets env, no docker.sock
- [ ] demo_runaway PASS with cgroup enforcement details in ledger
- [ ] demo_loop PASS; demo_budget PASS
- [ ] demo_retry_loop PASS (provider key)
- [ ] verify_ledger exit 0 VALID + COMPLETE on server ledger
- [ ] server evidence pack re-verified locally
- [ ] AppArmor + cgroup-v2 waivers CLOSED in DEV_NOTES (cite acceptance lines)
