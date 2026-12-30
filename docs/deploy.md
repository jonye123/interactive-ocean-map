# Going live on Hetzner

One small server runs everything: the web server, the API, the database and the nightly job. Allow about 30 minutes,
plus a first download that runs by itself for an hour or more. Your Mac setup keeps working as it is.

**Cost:** a CX23 (2 vCPU, 4 GB memory, 40 GB disk) was €5.99 a month before tax in December 2026. Billing is by the hour
and starts when you create the server. It stops when you *delete* the server, not when you switch it off.

**Domain name:** optional. The map works at `https://<server IP>` with a real certificate, and you can add a name later.

## 1. Create the server

1. Make sure you have an SSH key, which is how you will log in. In Terminal on your Mac:
   ```bash
   ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519
   cat ~/.ssh/id_ed25519.pub        # copy the line this prints
   ```
   This is the public half, so it is fine to paste it elsewhere. The file without `.pub` never leaves your Mac.
2. Create an account at [console.hetzner.com](https://console.hetzner.com), add a project, and choose **Add server**:

   | Setting | Choose |
   |---|---|
   | Location | any that has the server type below |
   | Image | the **Apps** tab, then **Docker CE** (Ubuntu with Docker already installed) |
   | Type | Shared, x86: **CX23**. Sold out? Any x86 type with 4 GB of memory or more. Not Arm (CAX): the database image is x86 only |
   | Networking | public IPv4 on |
   | SSH key | paste the line from step 1 |
   | Firewall | a new one that lets in TCP ports **22**, **80** and **443**, and nothing else |
   | Backups | optional, about 20% extra. See "If the server is lost" below |

3. Note the server's IPv4 address. The steps below use `203.0.113.7` as an example.

## 2. Check that the server can reach the data

Do this first, because some data providers block hosting companies. This asks NOAA, where most layers come from. This hasn't been tried from Hetzner yet.

```bash
ssh root@203.0.113.7
curl -sL -o /dev/null -w '%{http_code}\n' https://coastwatch.pfeg.noaa.gov/erddap/index.html
```

`200` is good. If you keep getting `403` or `000`, stop here: the nightly job would need to keep running on your
Mac and send its results to the server, which this setup doesn't do yet.

## 3. Start the map

Still on the server:

```bash
git clone https://github.com/jonye123/interactive-ocean-map /opt/ocean-map
cd /opt/ocean-map
deploy/setup.sh 203.0.113.7
```

That makes a random database password, builds and starts everything, and switches on the nightly job. Open
`https://203.0.113.7`. The page appears but has no data yet.

## 4. Load the data

```bash
docker compose run --rm pipeline copernicusmarine login   # type your Copernicus username and password
systemctl start --no-block ocean-map-nightly              # first run: 13 months of every layer
journalctl -fu ocean-map-nightly                          # watch it work; Ctrl-C stops watching, not the job
```

Your login is saved on the server only, for the job to use. If the login itself fails with a connection error, only the four chemistry layers are affected. Layers show up on the map one by one as they load.
When you're happy with the server, `python pipeline/schedule.py uninstall` stops the nightly job on your Mac.

## Later

| I want to | On the server, in `/opt/ocean-map` |
|---|---|
| update to the newest code | `git pull && deploy/setup.sh` |
| use a domain name | point an **A record** at the server's IP, wait until `ping map.example.com` shows it, then `deploy/setup.sh map.example.com` |
| see if all layers are fresh | `docker compose run --rm pipeline python pipeline/status.py` |
| see when the job runs next | `systemctl list-timers ocean-map-nightly` |
| read last night's log | `journalctl -u ocean-map-nightly --since yesterday` |
| see what is running | `docker compose ps` |
| find out why HTTPS fails | `docker compose logs caddy` (usual causes: port 80 closed, or the domain points elsewhere) |
| look inside the database | `docker compose exec db psql -U ocean` |
| check the disk | `df -h /` and `docker system df` |

Security updates for Ubuntu install themselves, and the server reboots at 05:30 (its clock is UTC) when one needs it. Docker itself is updated with
`apt update && apt upgrade`, and the web server and database with `docker compose pull --ignore-buildable && docker compose up -d`. Do both every month or two.

**If the server is lost,** follow this page again. The job downloads the last 13 months afresh. Older history, once you
have some, exists only on the server. That is the part Hetzner's backup option protects.
