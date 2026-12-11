# Yamtrack on Albert

This fork runs as part of the `isyrr` Dockge stack
(`My_Data/All-jellyfin-media-server-Main/stacks/isyrr/compose.yaml`). The service blocks are copied in
[compose.service.yaml](compose.service.yaml).

- **App:** https://yamtrack.tail7f8b44.ts.net (tailnet only), served by the `ts-yamtrack` sidecar
  using [serve.json](serve.json). On Albert itself it is also at http://127.0.0.1:8102.
- **Data:** the SQLite database lives in the `isyrr_yamtrack-db` Docker volume.
- **Secret:** `YAMTRACK_SECRET` in the stack's `.env`.
- **Jellyfin:** Jellyfin is on the same Docker network, so its webhook destination is
  `http://yamtrack:8000/webhook/jellyfin/<token>`. The token is on Yamtrack's Settings → Integrations page.

## Logging the sidecar in again

If `ts-yamtrack` ever needs a new login (say its state volume was deleted), note that it restarts every
60 seconds until it is logged in, and each restart makes a new link. Use a login container that waits:

```
docker stop ts-yamtrack
docker run -d --name ts-yamtrack-login -v isyrr_ts-yamtrack-state:/var/lib/tailscale tailscale/tailscale:latest tailscaled --tun=userspace-networking --statedir=/var/lib/tailscale --socket=/tmp/tailscaled.sock
docker exec -d ts-yamtrack-login tailscale --socket=/tmp/tailscaled.sock up --hostname=yamtrack
docker exec ts-yamtrack-login tailscale --socket=/tmp/tailscaled.sock status   # prints the login link
# after approving:
docker rm -f ts-yamtrack-login
docker start ts-yamtrack
```

## Changing the code

1. Edit the code on `main` (Django templates are in `src/templates`; static files are in `src/static`).
2. Run `pwsh deploy-albert/build.ps1`. It rebuilds `yamtrack-fork:latest` and recreates the container.

Dockge can't build images, so its "Update" button skips this service (`pull_policy: never`).

## Pulling upstream changes

`main` started from upstream's `release` branch (v0.26.3). To update it:

```
git fetch upstream
git merge upstream/release
pwsh deploy-albert/build.ps1
```

Upstream's `dev` branch is newer but not released yet.
