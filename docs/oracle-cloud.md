# Running Buzzowl on Oracle Cloud (Always Free)

> **Status:** prepared, not yet run on Oracle. The installer, the HTTPS front and
> the copy-to-server script are tested on a Mac; the console clicks and the
> image's firewall below have to be confirmed on the first real run. The
> free-tier numbers were checked against Oracle's documentation on 2026-12-02 —
> Oracle changed them once this year without an announcement, so look at
> [Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
> again before you build on them.

Buzzowl runs well on Oracle's free ARM server. You end up with either

- **a private install** — nothing is reachable from the internet; you open it
  through an SSH tunnel. Right for one person, or for trying it out. Or
- **a team install** — `https://buzzowl.your-domain.example` with an automatic
  certificate. Needs a domain name you control.

Both start the same way.

## 1. Create the server

In the Oracle Cloud console: **Compute → Instances → Create instance**.

| Setting | Choose | Why |
|---|---|---|
| Region | your **home region** | free servers and free disks exist only there |
| Image | **Canonical Ubuntu 24.04** (the aarch64 build is picked with the shape) | the commands below are for Ubuntu |
| Shape | **VM.Standard.A1.Flex** (Ampere, ARM) with exactly **2 OCPU / 12 GB** | that is the whole free allowance (see below); Buzzowl uses about 4 GB of it |
| Boot volume | **100 GB** | images and the page browser take about 15 GB; the default 50 GB is tight. Free disk is 200 GB in total |
| Networking | a public IPv4 address | to reach it at all |
| SSH keys | upload your public key | this is how you log in |

Not the `VM.Standard.E2.1.Micro` shape: 1 GB of memory is too little.

If the console answers **"Out of capacity"**, the free ARM servers in that
region are taken right now. Try another availability domain, or again later.

### What "free" means here

- **The allowance is 2 OCPU and 12 GB of memory in total** (1,500 OCPU-hours and
  9,000 GB-hours a month) across all your ARM servers. Until mid-2026 it was
  4 OCPU / 24 GB; older guides still say so.
- **Do not go over it.** Oracle's documentation says that an Always Free account
  with more ARM capacity than allowed has *all* its ARM servers disabled, and
  deleted after 30 days. Create one server of 2 OCPU / 12 GB and nothing else on
  that shape.
- **The $300 trial ends after 30 days.** Anything you created with trial credit
  beyond the free allowance is taken back then. Check before day 30 that the
  server is 2 OCPU / 12 GB and its disks total at most 200 GB.
- **Idle servers can be taken back.** Oracle may reclaim a free server that,
  over 7 days, stays under 20 % CPU (95th percentile), under 20 % network and
  under 20 % memory. Buzzowl keeps about a third of 12 GB in use, which should
  keep it clear of the memory test — but watch for a warning mail from Oracle,
  and keep a backup off the server ([backup-restore.md](backup-restore.md)).
- **Sign-up needs a phone number and a credit card.** The card is not charged
  unless you upgrade the account. Whether an upgraded (pay-as-you-go) account
  keeps a larger free ARM allowance is not clear from Oracle's documentation;
  assume 2 / 12.
- Also free: 10 TB of outbound traffic a month.

Note the server's **public IP address**.

## 2. Log in and install Docker

```bash
ssh ubuntu@<public-ip>
```

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
newgrp docker
```

The first line is Docker's own install script; the other two let your user run
Docker without `sudo`.

## 3. Get Buzzowl onto the server

**Released version** (once it is on GitHub):

```bash
git clone https://github.com/Lomikukus/buzzowl.git
cd buzzowl
```

**A checkout from your own computer** (to try changes before they are
released) — run this on your computer, not on the server:

```bash
scripts/deploy-to-server.sh ubuntu@<public-ip>
```

It copies the code and runs the installer there. Your local `.env` and `data/`
are **not** copied: the server generates its own secrets and starts empty.
Anything you add after the address is passed on to the installer, so
`scripts/deploy-to-server.sh ubuntu@<public-ip> --domain buzzowl.example.com`
does step 4b in one go.

## 4a. Private install (SSH tunnel)

On the server:

```bash
./install.sh
```

The first run builds everything (10–20 minutes) and prints a one-time link.
Buzzowl listens only on the server itself, so open a tunnel from your computer:

```bash
ssh -L 8000:localhost:8000 ubuntu@<public-ip>
```

and open the printed `http://localhost:8000/login#setup=…` link in your browser.
Create your account; the app then asks for your AI model key.

Nothing has to be opened in Oracle's network rules for this.

## 4b. Team install (HTTPS with your domain)

1. **Point a name at the server.** At your DNS provider, create an `A` record,
   for example `buzzowl.example.com → <public-ip>`.
2. **Open ports 80 and 443 in Oracle's network.** Console: your instance →
   **Virtual cloud network** → **Security Lists** → the default list →
   **Add Ingress Rules**: source `0.0.0.0/0`, protocol TCP, destination port
   `80`; and a second rule for `443`. Do **not** open 8000.
3. **Open them on the server too.** Oracle's Ubuntu images ship a firewall that
   only lets SSH in:

   ```bash
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```

4. **Install with the name:**

   ```bash
   ./install.sh --domain buzzowl.example.com
   ```

The installer adds an HTTPS front (Caddy) that gets and renews a Let's Encrypt
certificate by itself, and prints `https://buzzowl.example.com/login#setup=…`.
The choice is remembered: later `./install.sh` runs keep HTTPS on.
`./install.sh --domain off` goes back to a private install.

No domain? Stay with 4a, or use the bundled Cloudflare tunnel
(`docker compose --profile tunnel up -d` with `CLOUDFLARE_TUNNEL_TOKEN`), which
needs no open ports.

### If the page does not load

```bash
docker compose logs --tail 30 caddy     # what the HTTPS front says
```

- *"no such host" / challenge failed* — the DNS record does not point at this
  server yet (`dig +short buzzowl.example.com` should print the public IP).
- *timeout* — port 80 or 443 is closed in the Security List (step 2) or on the
  server (step 3).
- Let's Encrypt limits failed attempts; after fixing the cause, wait a few
  minutes before trying again.

## 5. Day to day

| Task | Command (in the `buzzowl` folder on the server) |
|---|---|
| Is it running? | `./install.sh status` |
| Stop / start | `./install.sh stop` · `./install.sh` |
| Update | `git pull && ./install.sh` (or run `scripts/deploy-to-server.sh` again from your computer) |
| Print the link again | `./install.sh link` |
| Logs | `docker compose logs --tail 50 server` |
| Backup | see [backup-restore.md](backup-restore.md) |

The containers restart by themselves after a reboot.

**Copy the server's `.env` to a safe place once.** It holds the key that
encrypts the AI keys saved in the app; without it they have to be entered
again after a restore.

## What is reachable from outside

| | Private install | Team install |
|---|---|---|
| SSH (22) | yes | yes |
| HTTPS (80 / 443) | no | yes — the login page |
| The app's own port 8000, the database, the agent service, the page browser | no | no |

On a team install the login page is public. Use a strong password, invite
colleagues from Settings (invite keys), and keep SSH on keys only.

## What leaves the server

The same as on any install — see [privacy.md](privacy.md). A team install adds
one thing: the domain name is sent to Let's Encrypt and appears in public
certificate logs, so pick a name you do not mind being visible.
