# qbittorrentNoPeers { .quad-howto }

## Meaning

qBittorrent in `vod-arr` has had no DHT nodes for over 6 hours. Its traffic is
not getting through the VPN tunnel, even if gluetun reports the tunnel as
running.

## Impact

No torrent finds peers, so nothing downloads for sonarr or radarr.

It gets worse with time: Cleanuparr removes each stuck torrent after a few
strikes and has the \*arr blocklist the release and search for another. Good
releases stay blocklisted after the fault is fixed.

## Diagnosis

1. Check which interface qBittorrent is bound to. Anything other than `tun0`
   is the cause: unbound, it also sends from the pod address, which gluetun's
   firewall drops.

    ```bash
    kubectl exec -n vod-arr deploy/qbittorrent -c qbittorrent -- \
      grep 'Session.Interface' /config/qBittorrent/qBittorrent.conf
    ```

2. Check that the tunnel carries traffic. No answer means the VPN is the cause.

    ```bash
    kubectl exec -n vod-arr deploy/qbittorrent -c gluetun -- \
      wget -T 10 -qO- https://1.1.1.1/cdn-cgi/trace
    ```

3. Look for VPN restarts and login failures.

    ```bash
    kubectl logs -n vod-arr deploy/qbittorrent -c gluetun | grep -E 'WARN|ERROR' | grep -v 'http server'
    ```

## Mitigation

| Cause | Fix |
| --- | --- |
| qBittorrent is not bound to `tun0` | In the qBittorrent WebUI, set Tools → Options → Advanced → Network interface to `tun0`. Force a reannounce on one torrent; DHT nodes appear within a few minutes. |
| The tunnel is down or carries nothing | Restart the pod with `kubectl rollout restart -n vod-arr deploy/qbittorrent`. If gluetun reports a login failure, renew the NordVPN service credentials in Doppler. |
| Both are fine and DHT is still at 0 | Restart the pod as above. |

Afterwards, delete the blocklist entries added during the fault in sonarr and
radarr (Activity → Blocklist), then search again for what is missing.
