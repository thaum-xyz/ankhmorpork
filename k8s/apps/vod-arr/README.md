# vod-arr

Replaces the `multimedia` namespace, which had drifted to the point where nobody
could say what was configured in it. Everything that matters is either declared
here or reproducible from a blank config.

| Component     | Role                                | Host                    |
| ------------- | ----------------------------------- | ----------------------- |
| prowlarr      | indexer manager, feeds the others   | `prowlarr`              |
| sonarr        | TV                                  | `sonarr`                |
| radarr        | movies                              | `radarr`                |
| bazarr        | subtitles for both                  | `bazarr`                |
| qbittorrent   | download client, behind NordVPN     | `downloader`            |
| seerr         | requests, backed by Plex            | `seek.krupa.net.pl`     |
| flaresolverr  | Cloudflare solver for prowlarr      | cluster-internal only   |
| recyclarr     | nightly TRaSH profile sync (CronJob)| —                       |
| boxarr        | weekly box office chart into radarr | `boxarr`                |

All hosts are `<name>.ankhmorpork.thaum.xyz` on the `private` ingress class,
except seerr: it is `seek.krupa.net.pl` on `public` plus a `cloudflare` twin, so
people outside the house can request things. Both ingresses are needed —
external-dns publishes only the tunnel CNAME from the cloudflare one, and
`*.cfargotunnel.com` resolves nowhere internally, so the internal resolver would
hand out a name with no address.

Access control there is Seerr's own Plex sign-in. It has no OIDC of its own
(upstream issue #183 and PR #2715 are still open), so there is no pocket-id in
front; anyone with a Plex account on the server gets in.

## Images

`ghcr.io/home-operations/*` rather than linuxserver. Same upstream binaries, but
no s6 and no PUID/PGID: the process runs as whatever UID the pod securityContext
names, so every app container here can be `runAsNonRoot` with all capabilities
dropped. UID 1000 is kept because that is what the NFS exports already accept.

gluetun is the one exception — it has to be root to create the tunnel and program
iptables, so the qBittorrent pod sets no pod-level `runAsNonRoot` and each of the
other containers names its own UID instead.

Seerr is the renamed Jellyseerr (`seerr-team/seerr`), a major version on from the
last release carrying the old name.

## The VPN kill switch

`qbittorrent` is a three-container pod. gluetun is the only one with
`NET_ADMIN`; it owns the pod's network namespace and its firewall drops
everything that is not the tunnel or one of `FIREWALL_OUTBOUND_SUBNETS` (pod
CIDR, service CIDR, node subnet — where kubelet probes and Traefik arrive from).
qBittorrent therefore has no route to the internet except through the tunnel,
and none at all while the tunnel is down. The guarantee is a property of the
netns, not of the client behaving itself.

Three details that are easy to get wrong and are deliberate here:

- qBittorrent is bound to `tun0`. Unbound, it also sends from the pod address,
  which the firewall drops, and it can end up with no peers. The seed config sets
  this on first run only; an existing claim needs it set in the WebUI.
- `FIREWALL_INPUT_PORTS` is **unset**. It opens the listener on the tunnel
  interface as well, which would publish the WebUI to the VPN network.
- `dnsPolicy: None` with nameserver `127.0.0.1` points both containers at
  gluetun's DNS-over-TLS resolver. Left on cluster DNS, qBittorrent would
  resolve trackers through CoreDNS and out of the node — a plaintext record of
  every download, outside the tunnel the rest of the traffic uses.

NordVPN offers no port forwarding, so there are no inbound peers. Every indexer
in use is a public tracker with no ratio requirement, so this costs nothing; it
would matter immediately on a private tracker.

### Moving to WireGuard

OpenVPN is used because the service credentials already in Doppler work as-is.
WireGuard is faster and needs a NordLynx private key:

```bash
curl -s -u token:<NORDVPN_TOKEN> https://api.nordvpn.com/v1/users/services/credentials
```

Put `nordlynx_private_key` in Doppler, add it to `vpn-credentials.yaml` as
`WIREGUARD_PRIVATE_KEY`, and set `VPN_TYPE: wireguard` in `config.yaml`.

## Storage, and why imports are copies

Three NFS exports, mounted at identical paths in every component that needs
them, so path mappings between the *arrs and Bazarr are the identity:

| Claim           | Export                          | Mounted at       |
| --------------- | ------------------------------- | ---------------- |
| `vod-tv`        | `/var/nfs/shared/tvshows`       | `/media/tv`      |
| `vod-movies`    | `/var/nfs/shared/movies`        | `/media/movies`  |
| `vod-downloads` | `/var/nfs/shared/transmission`  | `/downloads`     |

On the UNAS these are three separate btrfs subvolumes, so a hardlink across them
fails with `EXDEV`. Sonarr and Radarr fall back to copying, which means an
import writes the file a second time and a seeding torrent occupies disk twice.

Fixing that means one share holding both `torrents/` and `media/`. It is cheap
to do — cross-subvolume **reflink** works on this filesystem, so consolidating
the existing ~5.7 TB is a metadata operation, not a copy — but it also moves the
libraries out from under Plex and Jellyfin, so it was deliberately left out of
this change.

Until then, keep qBittorrent's seeding limits and leave "Remove Completed Downloads"
on in both *arrs, or `/downloads` grows without bound.

### Config volumes

`piraeus-r2-roaming`: two DRBD replicas, but the Pod is not pinned to them. It
may schedule onto any satellite node; on the one without a replica it attaches
diskless and its I/O stays remote until it moves. Every volume here is 2Gi.

Which app is on which class follows from what its volume still holds now that
every database is in CNPG:

| Claim                | Class                | Why                                                  |
| -------------------- | -------------------- | ---------------------------------------------------- |
| `config-sonarr-0`    | `piraeus-r2-roaming` | MediaCover, read by the UI a poster at a time         |
| `config-radarr-0`    | `piraeus-r2-roaming` | the same, and the larger library of the two           |
| `cleanuparr-config`  | `piraeus-r2-roaming` | three live SQLite databases                           |
| `bazarr-config`      | `unifi-nas`          | `config.yaml` and caches, no database                 |
| `qbittorrent-config` | `unifi-nas`          | `.conf`, `categories.json`, `BT_backup`, no database  |
| `seerr-config`       | `unifi-nas`          | `settings.json`, no database                          |
| prowlarr             | none                 | nothing that outlives the Pod — see its StatefulSet   |
| `recyclarr-config`   | `unifi-nas`          | a mounted `config.yaml`                               |
| `boxarr-config`      | `unifi-nas`          | `local.yaml`, `auth.json`, weekly JSON, no database   |

Two things decide it. **SQLite keeps a volume on Piraeus**: this class mounts
`nfsvers=3,nolock`, and unhonoured advisory locks are how SQLite corrupts.
cleanuparr's three databases are in WAL mode besides, which wants an mmap of the
`-shm` file that NFS cannot back. **Small-file read latency keeps the two *arrs
there**: MediaCover is served to the browser one file per poster, and radarr's is
the larger.

Everything else gains by leaving. `csi-nfs` runs on all four nodes and
`linstor.csi.linbit.com` on three — master01 loads no DRBD module under Secure
Boot — so a claim on `unifi-nas` is one fewer Pod that cannot be placed there.
K8up goes with it: the UNAS backs up its own shares, so a restic repo written by
the cluster onto that same NAS would be a second copy the NAS then backs up
again.

Not `piraeus-r2`: it pins the Pod to the two nodes holding its replicas, which is
the right trade for something latency-sensitive like plex's `/config`, but these
are small single-replica apps where being able to land anywhere is worth more
than local I/O. Note both classes format xfs rather than ext4, which matters only
in that xfs cannot be shrunk.

The CNPG clusters stay on the chart's `lvm-thin`: they have their own replication
and barman backups, so DRBD underneath would be a second copy of a guarantee
Postgres already gives.

### Logs

Every app here writes its log to stdout, and `alloy` tails `/var/log/pods` on all
four nodes into Loki, which keeps six months. The file copies are a local
convenience for each app's own log viewer, so each log directory is an
`emptyDir` rather than part of the claim:

| App                        | Log directory  |
| -------------------------- | -------------- |
| sonarr / radarr / prowlarr | `/config/logs` |
| bazarr                     | `/config/log`  |
| cleanuparr                 | `/config/logs` |
| boxarr                     | `/config/logs` |

qBittorrent needs no volume: the image symlinks `qbittorrent.log` to
`/proc/self/fd/1`, which is the same idea one layer down.

The three *arrs are why `LogLevel` is now declared. At `debug`, where the UI had
it, they keep a 50 × `logSizeLimit` ring of `*.debug.txt` on top of the info log,
while `ConsoleLogLevel` stays empty and stdout carries Info only. That made the
debug detail the one thing here with no second copy: absent from Loki, on a claim
with no `k8up` annotation, and overwritten as the ring wraps. Raising
`ConsoleLogLevel` for the length of an investigation puts it in Loki instead,
where it can be searched.

`sizeLimit` on each `emptyDir` sits above the app's own rotation ceiling, since
exceeding it evicts the Pod rather than dropping a log line.

## Configuration that is declared

The `render-config` init container rewrites `config.xml` on every start. It
sets the Postgres connection, turns the built-in login **off**
(`AuthenticationMethod: External` — the private ingress is the trust boundary,
and a password nobody has is how the old namespace became unauditable), pins
`LogLevel` to `info`, turns usage analytics **off** (`AnalyticsEnabled: False`),
names the hosts the app answers to (`AllowedHosts`), and pins the API key from
Doppler when the entry exists.

Analytics is the one of those that was never in `config.xml` to begin with. The
apps default it to on and read it without persisting it, so the element has to
be written for the telemetry to stop -- an absent key is not an off one. That is
the difference from `LogLevel`, which was in the file and had drifted to `debug`
from the UI.

`AllowedHosts` is there because the login is off. Left empty, the apps answer
for any `Host` header, and report it through a health check
(`AllowedHostsCheck`) that kept `radarrUnhealthy` and `prowlarrUnhealthy` firing
from the day radarr 6.4.3 and prowlarr 2.6.3 brought it (#1574, #1573). Sonarr
stayed quiet only because the value had been typed into its UI, which put it on
the claim and nowhere else; prowlarr has no claim to keep it on.

Each list is the ingress host, the bare Service name and `localhost` — the
names the callers send:

| Caller                                        | Reaches the app as                         |
| --------------------------------------------- | ------------------------------------------ |
| Traefik, `private` class                      | `<app>.ankhmorpork.thaum.xyz`              |
| prowlarr, to sync indexers into sonarr/radarr | `http://sonarr:8989`, `http://radarr:7878` |
| sonarr and radarr, searching through prowlarr | `http://prowlarr:9696/<id>/`               |
| bazarr, seerr, recyclarr, cleanuparr          | `http://sonarr:8989`, `http://radarr:7878` |
| boxarr                                        | `http://radarr:7878`                       |
| exportarr sidecar                             | `http://localhost:<port>`                  |
| kubelet probes                                | `tcpSocket`, so no `Host` at all           |

Any other name is answered with a 400, `radarr.vod-arr` and the Pod IP
included. So a caller from another namespace has to be added to the list
before it is pointed at the app, and the probes have to stay `tcpSocket` or
send a `Host` header of their own. A refusal is logged at Info, which makes
this the query for a caller the list missed:

```logql
{namespace="vod-arr"} |= "does not match an allowed host"
```

It was called `postgres-setup` while Postgres was all it did.

A declared API key is what lets Prowlarr, Bazarr and Recyclarr be configured
against these apps without reading a generated value back out of a database.

Seerr reads its database connection from `DB_*` environment variables, so it
has no init container: `postgres-seerr-user` goes straight into the pod from
the `seerrdb` release. It moved off SQLite with the one-off load in
[`hack/seerr-sqlite-to-postgres/`](../../../hack/seerr-sqlite-to-postgres/README.md)
(#1370). `settings.json` stays on `seerr-config`, which moved to `unifi-nas` in
the same breath: the UNAS backs up its own shares, so that claim carries no
K8up annotation either.

Bazarr reads `POSTGRES_*` from the environment the same way (`app/database.py`:
`POSTGRES_ENABLED` overrides `settings.postgresql.enabled`, and each field falls
back to `config.yaml` individually), so it needs no init container either. It
was the last app here on SQLite. Its `config.yaml` holds the subtitle provider
credentials and stays on `bazarr-config`, so unlike seerr that claim keeps a
K8up annotation -- it is on Piraeus, not the NAS. `qbittorrent-config` and
`cleanuparr-config` keep theirs for the same reason.

### Doppler entries

Reused: `VPN_USERNAME`, `VPN_PASSWORD`, `{SONARR,RADARR,PROWLARR}_DB_ADMIN_PASS`,
`{SONARR,RADARR,PROWLARR}_DB_PASS`, `POSTGRES_S3_{ACCESS,SECRET}_KEY`.

New, and required: `{SEERR,BAZARR}_DB_ADMIN_PASS`, `{SEERR,BAZARR}_DB_PASS`. The
`postgres-seerr` and `postgres-bazarr` releases render them into
`postgres-<app>-admin` and `postgres-<app>-user`, and neither the cluster nor
the app starts without those Secrets.

New, and optional — absent, each app generates its own key and only the
automated integrations suffer: `SONARR_API_KEY`, `RADARR_API_KEY`,
`PROWLARR_API_KEY`.

## Configuration that is not

These live in each app's database and have to be clicked once:

1. **Prowlarr** — add indexers; add Sonarr and Radarr under Settings → Apps
   (`http://sonarr:8989`, `http://radarr:7878`, sync level Full Sync); add
   FlareSolverr as an indexer proxy at `http://flaresolverr:8191`.
2. **Sonarr / Radarr** — root folder `/media/tv` and `/media/movies`; download
   client qBittorrent at host `qbittorrent` port `8080` with **no credentials**
   (the WebUI trusts the pod CIDR), category `tv` and `movies` respectively;
   Remove Completed Downloads on.
3. **Bazarr** — connect both *arrs by API key, mind that its paths already
   match, then pick subtitle providers.
4. **Seerr** — sign in with Plex, select libraries, connect Sonarr/Radarr.
   `applicationUrl` and `network.trustProxy` are seeded on first run: without
   trustProxy the app reads the proxy's address as every client's, which breaks
   rate limiting and the links in its notifications.

Recyclarr syncs the quality profiles and custom formats nightly, so profile
choices belong in `recyclarr/config.yaml`, not in the UI.

## Cutover from multimedia

`k8s/namespaces` has `prune: false`, so deleting the old files does not remove
anything from the cluster — see the app-removal order. The old and new stacks
claim the same ingress hostnames, so the teardown has to happen first:

```bash
kubectl delete kustomization multimedia -n flux-system
kubectl wait --for=delete ns/multimedia --timeout=10m
flux reconcile kustomization apps --with-source
```

The old PVs are `Retain`, so no media is at risk. Nothing in the old namespace
was worth migrating: every indexer was public, and both root folders were
`/multimedia`.
