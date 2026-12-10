# Project Saving Private Adam

Runs on Adam's Raspberry Pi, managed over SSH from your machine.

## Current mode: SELF-MANAGEMENT (since 2026-12-10)

Adam manages himself under **his own rules** (his "Blacklist Filter System —
Spec v3"). The tool observes and tracks; the only blocking is what Adam's
spec asks for. There is no overnight lock, school whitelist, Discord window
or app limit.

The previous strict setup is archived in git tag **`control-v1`**.
`./restore-control-v1.sh` puts it back (commits and deploys it).

### Your scripts

```bash
./award.sh               # his bank, free time running?, today's summary, what's waiting
./award.sh 30            # add 30 min to his free-time bank (he starts it when he chooses)
./award.sh take 30       # remove 30 min from his bank
./award.sh stop          # end his running free time (unused minutes go back to his bank)
./review.sh              # 🚨 alerts, requests, then the weekly hard file — one key per site
./review.sh rules        # list site rules;  ./review.sh rule SITE MODE [N | HH:MM-HH:MM]
./review.sh check SITE   # how the filter scores a site right now
./review.sh sealed       # the sealed adult-suspect log (never shown otherwise)
./alerts.sh --install    # desktop pings here when he presses 🚨 or sends a request
./screens.sh             # screenshots (~every 7 min, last 24 h)
./status.sh web          # his status page, through an SSH tunnel
./deploy.sh              # push code / word-list changes
```

### Adam's rules (what the filter does)

Every site gets a score from 0 to 10 (see [agent/filter_engine.py](agent/filter_engine.py)):

| Score | What | Result |
|---|---|---|
| 0 | CAPTCHA/login infrastructure, any .edu / .gov | allowed |
| 1 | judged fine (allow_exact, or your "allow forever") | allowed |
| 3 | unknown site, school/driving/jobs/coding word, free time, 🚨 pass | allowed; new pages go in the hard file once |
| 5 | blocked ending: .pro .fun .gg (.io off) | blocked outside free time |
| 6 | his own free-time block list; a site rule says "not now" | blocked |
| 7 | game / short-video word (crazygames, poki, twitch, YouTube Shorts…) | blocked outside free time |
| 8–10 | adult (3 ranks) or your "block forever" | always blocked; adult → sealed log only |

**Free time** (from the bank you award): everything opens except adult sites,
sites you blocked forever, and his own self-block list. He chooses when to spend
it; ending early refunds the unused minutes.

**His buttons** (status page, `http://localhost:8765`, panel button "My Computer"):
Start/End free time · 🚨 Hey Brother, look now (10-min pass while you decide;
none for adult-suspect or forever-blocked sites) · Request a rule (N min/day,
time window, free-time-only, always allow) · his free-time self-block list.

**Your review** (`./review.sh`): per site, b block forever · a allow forever ·
f free time only · m N min/day · w time window · s stop asking. Judged sites
never come back.

**Still observed:** screenshots, per-site minutes with categories, app time,
VPN use, the blocked list with "while on". SafeSearch stays forced (it backs
his adult rules and blocks nothing).

**Files:** word lists in [config/lists/self/](config/lists/self/) (edit + deploy).
Runtime state on the Pi in `/var/lib/adam-control/self/` (root-only): rules.txt,
hard_log.txt, sealed_adult_log.txt, bank.json, alerts/requests, passes.

---

## SSH setup (already done)

SSH config at `~/.ssh/config` on your machine:

```
Host adams-pc
    HostName 192.168.1.81
    User parent
    IdentityFile ~/.ssh/patental_control_key
```

Adam's account (`adam`) has no sudo. The `parent` account has sudo.
Adam cannot stop the daemon, proxy, or SSH server.

---

## Installing on his machine (first time)

```bash
# 1. On your machine — push to a private GitHub repo
cd ~/Desktop/parental-controls
git init && git add . && git commit -m "initial"
git remote add origin git@github.com:YOURUSERNAME/REPONAME.git
git push -u origin main

# 2. SSH into Adam's machine
ssh adams-pc

# 3. Set up a read-only deploy key for GitHub
sudo -u parent ssh-keygen -t ed25519 -f /home/parent/.ssh/github_deploy -N ""
cat /home/parent/.ssh/github_deploy.pub
# → Copy this, add it to GitHub: repo → Settings → Deploy keys
#   Read-only, do NOT check write access

# 4. Tell SSH to use this key for GitHub
sudo -u parent bash -c 'cat >> /home/parent/.ssh/config << EOF

Host github.com
    IdentityFile /home/parent/.ssh/github_deploy
    IdentitiesOnly yes
EOF'

# 5. Clone and install
sudo -u parent git clone git@github.com:YOURUSERNAME/REPONAME.git \
    /home/parent/parental-controls
cd /home/parent/parental-controls
sudo bash install/setup.sh adam

# 6. Verify
exit   # back to your machine
./status.sh
```

> **No GitHub?** Use `scp -r ~/Desktop/parental-controls parent@192.168.1.81:~/`
> to copy files directly, then SSH in and run the installer from `~/parental-controls`.

---
