# Hosting LunaScout on a VM

This puts LunaScout on a small Google Cloud server at your own domain, using the free trial credit. It takes about an hour, most of it waiting for downloads.

**What ends up running:** a web server (Caddy) that serves the website over HTTPS and passes `/api` to the API, the API itself, and the simulation worker. The API and worker restart on their own after a reboot.

```mermaid
flowchart LR
    V(["Visitor"]) -- "HTTPS" --> C["Caddy<br/>certificate, static website"]
    C -- "/api" --> A["API<br/>127.0.0.1:8000"]
    A <--> Q[("queue + DATA")]
    W["Worker<br/>lower CPU priority"] <--> Q
    T1(["weekly timer"]) -. "queues reference sites" .-> Q
    T2(["monthly timer"]) -. "SPICE vs Horizons check" .-> L["ephemeris-check.log"]
```

For how these parts work together, see [docs/architecture.md](../docs/architecture.md).

## Before you start

- Push the repository to GitHub and make it public. The server downloads the code from there.
- Have an email address ready for JPL Horizons. The application computes the Sun and Earth itself; once a month a check compares them with Horizons, and JPL asks automated clients to identify themselves. The address is stored only on the server, never in the repository.

## 1. Google Cloud account

1. Sign up at <https://cloud.google.com/free> and claim the $300 trial credit (90 days). It asks for a card to confirm you are a person; it does not charge you unless you upgrade.
2. **Set a budget alert**, so a mistake cannot cost you: Billing, Budgets and alerts, create a budget of $50 with alerts at 50%, 90% and 100%.

## 2. Create the server

Compute Engine, VM instances, **Create instance**:

| Setting | Value |
|---|---|
| Name | `lunascout` |
| Region | The closest one to your judges and you (for example `europe-west3`, Frankfurt) |
| Machine type | `e2-standard-2` (2 vCPU, 8 GB memory). Roughly $50 a month, so the credit lasts the whole trial |
| Boot disk | Ubuntu 24.04 LTS, 50 GB, balanced persistent disk |
| Firewall | Tick **Allow HTTP traffic** and **Allow HTTPS traffic** |

If simulations are too slow later, choose `e2-standard-4` (about twice the cost and speed). To precompute the reference sites faster, resize to a larger E2 type for a few hours (stop the VM, change the machine type, start it), then resize back. Time estimates are learned per CPU count, so they stay honest after a resize. A new Google Cloud account may have no quota for the compute-optimised C2 types; E2 types work.

## 3. Give it a fixed address

By default the address changes when the server restarts. Reserve one:
VPC network, IP addresses, find the server's external address, and change its type from **Ephemeral** to **Static**. Note the address.

## 4. Point your domain at it

In Namecheap: Domain List, `luna-scout.online`, **Manage**, **Advanced DNS**.
Delete the default parking records, then add:

| Type | Host | Value |
|---|---|---|
| A Record | `@` | the server's static address |
| CNAME Record | `www` | `luna-scout.online.` |

The second record makes `www.luna-scout.online` forward to `luna-scout.online`. DNS can take a few minutes to update. HTTPS will not work until it has.

## 5. Install

On the VM page, press **SSH** to open a terminal in the browser, then run:

```sh
git clone https://github.com/SimeonVutov/Luna_Scout.git
sudo ./Luna_Scout/deploy/setup.sh luna-scout.online YOUR_EMAIL
```

Use your own email for `YOUR_EMAIL`. The script installs what is needed, downloads the NASA data (about 2 GB, including a 605 MB table that is cut down and deleted), builds the website, starts the services and sets up HTTPS. It makes its own copy of the code in `/srv/lunascout/app` so that the service account can use it, so you can delete the folder you cloned.

When it finishes, open <https://luna-scout.online>. The site is served over HTTPS with a free certificate that renews itself. Anyone who opens `http://luna-scout.online` or `www.luna-scout.online` is forwarded to `https://luna-scout.online`; keep port 80 open (the **Allow HTTP traffic** box) because that forwarding and the certificate check both use it.

## 6. Check that it works

- The page loads over HTTPS, and the 3D Moon appears.
- Add a reference site and press **Run simulation**. The first run at a new site takes a few minutes on this machine, because it builds the terrain's horizon map once.
- If something is wrong, look at the logs:

```sh
journalctl -u lunascout-api -n 50
journalctl -u lunascout-worker -n 50
journalctl -u caddy -n 50
```

## Security settings

- **The services run in a sandbox.** They can write only to `/srv/lunascout/DATA`; the code and the rest of the server are read-only to them. The API is also capped at 6 GB of memory and restarts if it goes over. If a service fails with "Read-only file system" or "Permission denied" in its log, remove the lines under `# Sandbox:` in its file in `/etc/systemd/system/`, then run `sudo systemctl daemon-reload` and restart it.
- **The `lunascout` user cannot log in.** Run its commands with `sudo -u lunascout …`.
- **Caddy adds browser protections.** These are HTTPS-only, a content policy that allows only the site's own files and NASA Moon Trek photos, and no embedding in other sites. If the browser console reports something blocked by the "Content-Security-Policy", that header in `/etc/caddy/Caddyfile` needs the address added.

## Precomputed reference sites

A weekly timer queues NASA's reference sites, from the first of the current month to the end of the next, with the website's default settings. Past months are kept for six months, for visitors who look back, and then deleted, unless a visitor's own run still uses them. The worker computes them only while no visitor's simulation is waiting, and runs at a lower CPU priority than the API, so the website stays responsive. The first pass builds a terrain horizon map for each of the 15 sites, then computes each day; expect it to take hours on this machine. Progress shows in the Activity menu. To queue it now, or for other dates:

```sh
sudo systemctl start lunascout-precompute
sudo -u lunascout bash -c 'cd /srv/lunascout/app/backend && set -a && . /etc/lunascout.env && .venv/bin/lunascout-science precompute --through 2027-01-31'
```

## Monthly ephemeris check

A timer compares the application's Sun and Earth positions with JPL Horizons once a month. Each run adds one line to `/srv/lunascout/DATA/logs/ephemeris-check.log`, and a difference over 1 km, or a failure to reach Horizons, marks the run as failed. Nothing appears on the website. To read the log, or run the check now:

```sh
sudo tail /srv/lunascout/DATA/logs/ephemeris-check.log
sudo systemctl start lunascout-ephemeris-check
systemctl list-timers lunascout-ephemeris-check.timer
```

## Seeing what the server is doing

`setup.sh` installs `lunascout-admin`, which runs the command-line tool with the server's settings:

```sh
lunascout-admin status                  # the worker and every unfinished run
lunascout-admin status --all            # finished and failed runs as well
watch -n 10 lunascout-admin status      # refreshed every 10 seconds; Ctrl+C to leave
```

Each line shows the run, its site (named when it is a reference site), radius, dates, stage, samples done and the estimated time left, and who wants it: the precompute, visitors' browsers, or both. The run the worker is on is marked with `*`. Visitors' own site names stay in their browsers, so their sites show as coordinates.

## Updating

Push your changes to GitHub, then on the server:

```sh
sudo /srv/lunascout/app/deploy/setup.sh luna-scout.online YOUR_EMAIL
```

It pulls the new code, rebuilds the website and restarts the services. Saved results are kept.

### Once, after the terrain-gap fix

Results computed before the fix are unresolved around a few 5 m tiles, Nobile Rim 2's among them. After updating, delete them and queue the reference sites again:

```sh
sudo systemctl stop lunascout-worker
lunascout-admin purge-terrain-gaps          # only lists what would be deleted
lunascout-admin purge-terrain-gaps --yes    # deletes it
sudo systemctl start lunascout-worker
sudo systemctl restart lunascout-api
lunascout-admin precompute
```

Check the dry run before the `--yes` one. It should list `-83.9540, 58.8221` (Nobile Rim 2) with a run to delete; if it says there is nothing to delete, stop and check that `/etc/lunascout.env` sets `LUNASCOUT_DATA_DIR`. If `--yes` says the worker is running, wait ten seconds after stopping it and run it again. The deleted reference runs compute again, which takes hours on a small server, and their "Ready" labels return when they finish.

### Keeping only the reference sites

To remove everything computed for sites other than NASA's reference sites, such as test sites, use `lunascout-admin`:

```sh
sudo systemctl stop lunascout-worker
lunascout-admin purge-custom-sites          # only lists what would be deleted
lunascout-admin purge-custom-sites --yes    # deletes it
sudo systemctl start lunascout-worker
```

The reference sites keep all their results. Visitors' site lists are kept in their own browsers and are not changed; a removed site computes again if someone runs it.

## What the public setting does

The server runs in public mode (`LUNASCOUT_PUBLIC_MODE=1`, set in `/etc/lunascout.env`), because anyone on the internet can reach it:

- **Each visitor's sites stay in their own browser.** The server-side site list is turned off, so visitors cannot change each other's sites.
- **Deleting saved results is turned off.** Results are shared between visitors.
- **Runs are limited:** at most 35 days, a site radius up to 500 m, a grid spacing of at least 5 m with at most 2,500 grid points per site, a sample every 5 minutes or more and a snapshot every hour or more, and at most 20 visitors' simulations waiting at once. Simulations already covered by stored results do not count, but resuming a paused one does. A busy server answers "try again in a few minutes". The terrain detail, rays and context requests have the same grid limits.
- **Heavy requests are rate limited** per visitor, counting an IPv6 visitor by its /64 network. Caddy always passes the real address, so one written into a request is ignored. Terrain tiles are limited too, and stop being saved to disk when less than 5 GB is free.
- **Each visitor sees only their own simulations** in the Activity menu, for the dates they asked for. Work shared behind the scenes, such as another visitor's overlapping dates or the precomputed reference sites, only makes their runs finish sooner. Finished runs can be cleared from the list in that browser; their results stay on the server.

To run privately, remove the `LUNASCOUT_PUBLIC_MODE` line from `/etc/lunascout.env` and run `sudo systemctl restart lunascout-api`.

## Things to know

- **Memory.** Each site's terrain takes a few hundred megabytes, and the API and worker each load some. If the server runs out of memory, services restart by themselves; check `free -h` and consider the larger machine.
- **After the trial.** The free credit lasts 90 days. When it ends the server stops; nothing is charged unless you upgrade. Download anything you want to keep, or move to a cheap provider and run the same script.
- **Security.** This setup has no sign-in. It limits what a visitor can do, but it is a demo server, not one to put private data on.
- **If a step fails,** read the error and the service logs above first. Setup is safe to run again: it only changes what is missing.
