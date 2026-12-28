# UNAS ↔ banacha over Tailscale (stopgap)

Lets the ankhmorpork UNAS and UNAS-Banacha (`192.168.110.3`) reach each other
until UniFi site-to-site exists. Banacha's `192.168.110.0/24` comes from HA's
Tailscale subnet router (`ephebe`).

| Piece | Where | Applied |
|---|---|---|
| Masquerade LAN → `192.168.110.0/24` behind the node's `100.x` IP | beelink01, beelink02: `systemd/banacha-stopgap-masquerade.service` | 2026-12-28 |
| Static route "banacha LAN via Tailscale (stopgap)": `192.168.110.0/24` via `192.168.50.35` | ankhmorpork UDM, Settings → Routing → Static Routes (UI only: no API key, SSH is password-only) | 2026-12-28; UNAS → `192.168.110.3:445` open 4 of 4 |
| Static routes `192.168.40.0/24`, `192.168.50.0/24` via `192.168.110.2` | banacha UCG Max, `rest/routing` | before 2026-12-28 |

The masquerade is why the UDM's next hop may be either beelink. HA only
accepts a subnet-sourced packet from the peer that is Tailscale primary for that
subnet, and the primary does not fail back. Measured 2026-12-28: from beelink02
(not primary), `192.168.50.37 → 192.168.110.3:445` timed out without the rule and
connected with it. A UDM static route has no health check, so it still breaks
while `192.168.50.35` is down; repoint it at `192.168.50.37` by hand if that lasts.
A second route via `.37` at a higher distance does not help: it stays shadowed while
VLAN50 is up. Equal-distance ECMP would black-hole about half the flows. `192.168.50.30` is
kube-vip's control-plane VIP and never lands on beelink02. Automatic failover would
need a keepalived VIP shared by the two beelinks (not built).

paperless' `groat` Deployment pulls scans from `192.168.110.3` over this path;
site-to-site must route pod traffic there before the stopgap goes.

A UniFi Drive remote backup is opened by the source NAS (SMB to the
destination). A banacha → ankhmorpork job must target `192.168.40.10`, which the
UCG Max already routes; `192.168.1.48` has no route there.

## Installing on a beelink

```bash
sudo install -m 0644 banacha-stopgap-masquerade.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now banacha-stopgap-masquerade
```

## Checking

```bash
sudo iptables -t nat -S POSTROUTING | grep banacha-stopgap        # on each beelink
ssh unas "ip route get 192.168.110.3; timeout 4 bash -c '</dev/tcp/192.168.110.3/445' && echo open"
```

## Removing (after site-to-site works)

1. UDM: delete the static route "banacha LAN via Tailscale (stopgap)".
2. UCG Max: delete both "via HA Tailscale" static routes.
3. Each beelink: `sudo systemctl disable --now banacha-stopgap-masquerade && sudo rm /etc/systemd/system/banacha-stopgap-masquerade.service`.
4. Delete this file and `systemd/banacha-stopgap-masquerade.service`.
